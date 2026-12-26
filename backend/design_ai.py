# -*- coding: utf-8 -*-
"""设计台 Design Studio —— AI 能力模块（纯函数，不依赖 FastAPI）。

对外只导出 5 个固定签名的函数（契约见 backend/_feature_tests/test_design_studio_20261226.py）：
    ai_generate(prompt, width, height) -> {"nodes": [...], "note": str}
    to_code(doc)                       -> {"html": str, "css": str}
    palette(doc)                       -> {"colors": [5 个 #RRGGBB]}
    auto_layout(doc)                   -> {"nodes": [...]}
    templates()                        -> [{"name","width","height","nodes"}]

设计原则：
  * 任何情况下都不抛异常（LLM 不可用 / 超时 / 返回非法 JSON → 自动降级本地规则引擎）；
  * node 字段严格按契约：
      {id,type,name,x,y,w,h,fill,stroke,strokeWidth,radius,opacity,text,fontSize,fontWeight,
       color,align,points,children}
    type 只用 rect|text|ellipse|line|polygon（小写，与 design_studio.norm_node 的 _ALIAS 对齐）；
  * 所有坐标保证落在画布内（0<=x, x+w<=W, 0<=y, y+h<=H）。
"""
from __future__ import annotations

import hashlib
import html as _html
import json
import math
import re
import uuid

# 系统统一口径 8 种节点类型（对外一律大写）。design_ai 的「生成类」输出（ai_generate / templates）
# 只产出前 5 种基础图形（GEN_TYPES）；而 to_code / auto_layout / palette 处理的是设计台已有文档，
# 必须原样保留 FRAME / GROUP / IMAGE（含 src / children / hidden），不能降级成 RECT —— 否则图片会丢。
NODE_TYPES = ("rect", "text", "ellipse", "line", "polygon", "frame", "group", "image")
GEN_TYPES = ("rect", "text", "ellipse", "line", "polygon")
_ALIAS = {
    "rectangle": "rect", "box": "rect", "square": "rect", "card": "rect",
    "frame": "frame", "artboard": "frame", "board": "frame", "section": "frame",
    "画板": "frame", "画框": "frame",
    "group": "group", "组合": "group", "分组": "group",
    "image": "image", "img": "image", "pic": "image", "picture": "image",
    "photo": "image", "图片": "image", "照片": "image",
    "label": "text", "title": "text", "paragraph": "text", "txt": "text",
    "circle": "ellipse", "oval": "ellipse", "dot": "ellipse", "椭圆": "ellipse", "圆形": "ellipse",
    "polyline": "line", "path": "line", "arrow": "line",
    "triangle": "polygon", "star": "polygon", "shape": "polygon", "多边形": "polygon", "三角": "polygon",
}
_FONT = "'Segoe UI','Microsoft YaHei',system-ui,-apple-system,sans-serif"
_HEX_RE = re.compile(r"^#(?:[0-9a-fA-F]{3}|[0-9a-fA-F]{6})$")


def _nid() -> str:
    return "n" + uuid.uuid4().hex[:10]


def _num(v, default=0.0):
    try:
        f = float(v)
        if math.isnan(f) or math.isinf(f):
            return float(default)
        return f
    except (TypeError, ValueError):
        return float(default)


def _clip(v, lo, hi, default):
    f = _num(v, default)
    return max(lo, min(hi, f))


def _r(v):
    return int(round(_num(v)))


def _esc(s) -> str:
    return _html.escape(str(s if s is not None else ""), quote=True)


def _norm_type(t, gen=False) -> str:
    """归一化节点类型（内部小写）。gen=True 表示「AI 生成 / 模板」场景 → 只允许 5 种基础图形。"""
    raw = str(t or "rect").strip().lower()
    raw = _ALIAS.get(raw, raw)
    if gen and raw not in GEN_TYPES:
        raw = "rect"
    return raw if raw in NODE_TYPES else "rect"


def _norm_color(c, default="#000000") -> str:
    s = str(c or "").strip()
    if _HEX_RE.match(s):
        if len(s) == 4:
            s = "#" + "".join(ch * 2 for ch in s[1:])
        return s.upper()
    m = re.match(r"^rgba?\(\s*(\d+)\s*,\s*(\d+)\s*,\s*(\d+)", s)
    if m:
        return "#%02X%02X%02X" % tuple(max(0, min(255, int(x))) for x in m.groups())
    named = {"white": "#FFFFFF", "black": "#000000", "red": "#E5484D", "green": "#2E7D5B",
             "blue": "#2F6FED", "gray": "#8A8F98", "grey": "#8A8F98", "yellow": "#F5C518",
             "orange": "#F08A24", "purple": "#7C5CFC", "pink": "#F06292", "transparent": ""}
    return named.get(s.lower(), default)


def _hex_to_rgb(h):
    h = _norm_color(h, "#000000")
    return int(h[1:3], 16), int(h[3:5], 16), int(h[5:7], 16)


def _rgb_to_hex(r, g, b):
    return "#%02X%02X%02X" % tuple(max(0, min(255, int(round(x)))) for x in (r, g, b))


def _mix(c1, c2, t):
    a, b = _hex_to_rgb(c1), _hex_to_rgb(c2)
    return _rgb_to_hex(*(a[i] + (b[i] - a[i]) * t for i in range(3)))


def _luma(h):
    r, g, b = _hex_to_rgb(h)
    return (0.299 * r + 0.587 * g + 0.114 * b) / 255.0


def _is_dark(h):
    return _luma(h) < 0.55


def _contrast_text(bg):
    return "#FFFFFF" if _is_dark(bg) else "#1F2A24"


def _hsl(h):
    r, g, b = [x / 255.0 for x in _hex_to_rgb(h)]
    mx, mn = max(r, g, b), min(r, g, b)
    l = (mx + mn) / 2.0
    if mx == mn:
        return 0.0, 0.0, l
    d = mx - mn
    s = d / (2 - mx - mn) if l > 0.5 else d / (mx + mn)
    if mx == r:
        hh = (g - b) / d + (6 if g < b else 0)
    elif mx == g:
        hh = (b - r) / d + 2
    else:
        hh = (r - g) / d + 4
    return hh * 60.0, s, l


def _from_hsl(hh, s, l):
    hh = (hh % 360) / 360.0
    s = max(0.0, min(1.0, s))
    l = max(0.0, min(1.0, l))

    def f(p, q, t):
        t = t % 1.0
        if t < 1 / 6.0:
            return p + (q - p) * 6 * t
        if t < 0.5:
            return q
        if t < 2 / 3.0:
            return p + (q - p) * (2 / 3.0 - t) * 6
        return p

    if s == 0:
        v = int(round(l * 255))
        return _rgb_to_hex(v, v, v)
    q = l * (1 + s) if l < 0.5 else l + s - l * s
    p = 2 * l - q
    return _rgb_to_hex(f(p, q, hh + 1 / 3.0) * 255, f(p, q, hh) * 255, f(p, q, hh - 1 / 3.0) * 255)


def _seed(text) -> int:
    return int(hashlib.md5(str(text or "").encode("utf-8", "ignore")).hexdigest()[:8], 16)


# ---------------------------------------------------------------------------
# 节点归一化（严格 19 键）
# ---------------------------------------------------------------------------
def _node(d, W, H, i=0, gen=False):
    d = d if isinstance(d, dict) else {}
    t = _norm_type(d.get("type"), gen)
    w = max(1.0, _clip(d.get("w", d.get("width", 120)), 1, max(1, W), 120))
    h = max(1.0, _clip(d.get("h", d.get("height", 48)), 1, max(1, H), 48))
    x = _clip(d.get("x", 0), 0, max(0, W - w), 0)
    y = _clip(d.get("y", 0), 0, max(0, H - h), 0)
    pts = []
    raw_pts = d.get("points")
    if isinstance(raw_pts, list):
        for p in raw_pts[:200]:
            if isinstance(p, (list, tuple)) and len(p) >= 2:
                pts.append([_r(_clip(p[0], 0, W, 0)), _r(_clip(p[1], 0, H, 0))])
            elif isinstance(p, dict):
                pts.append([_r(_clip(p.get("x", 0), 0, W, 0)), _r(_clip(p.get("y", 0), 0, H, 0))])
    if t == "line" and not pts:
        pts = [[_r(x), _r(y)], [_r(x + w), _r(y + h)]]
    if t == "polygon" and len(pts) < 3:
        pts = [[_r(x + w / 2), _r(y)], [_r(x + w), _r(y + h)], [_r(x), _r(y + h)]]
    align = str(d.get("align") or "left").lower()
    if align not in ("left", "center", "right"):
        align = "left"
    kids = d.get("children")
    children = [_node(c, W, H, j, gen) for j, c in enumerate(kids)] if isinstance(kids, list) else []
    return {
        "id": str(d.get("id") or _nid()),
        "type": t,
        "name": str(d.get("name") or ("节点 %d" % (i + 1))),
        "x": _r(x), "y": _r(y), "w": _r(w), "h": _r(h),
        "fill": str(d.get("fill") if d.get("fill") is not None else "transparent"),
        "stroke": str(d.get("stroke") or ""),
        "strokeWidth": _r(_clip(d.get("strokeWidth", 0), 0, 40, 0)),
        "radius": _r(_clip(d.get("radius", 0), 0, 400, 0)),
        "opacity": round(_clip(d.get("opacity", 1), 0, 1, 1), 3),
        "text": str(d.get("text") or ""),
        "fontSize": _r(_clip(d.get("fontSize", 14), 1, 400, 14)),
        "fontWeight": str(d.get("fontWeight") or "normal"),
        "color": str(d.get("color") or "#1F2A24"),
        "align": align,
        "points": pts,
        "children": children,
        "src": str(d.get("src") or d.get("href") or d.get("image") or ""),
        "hidden": bool(d.get("hidden")) or d.get("visible") is False,
    }


def _doc_dims(doc):
    doc = doc if isinstance(doc, dict) else {}
    W = int(_clip(doc.get("width", doc.get("w", 800)), 200, 4000, 800))
    H = int(_clip(doc.get("height", doc.get("h", 600)), 200, 4000, 600))
    return W, H


def _doc_nodes(doc, W, H):
    doc = doc if isinstance(doc, dict) else {}
    raw = doc.get("nodes")
    if not isinstance(raw, list):
        raw = []
    return [_node(n, W, H, i) for i, n in enumerate(raw) if isinstance(n, dict)]


# ---------------------------------------------------------------------------
# 1) palette
# ---------------------------------------------------------------------------
def _collect_colors(doc):
    doc = doc if isinstance(doc, dict) else {}
    cnt = {}

    def add(c):
        h = _norm_color(c, "")
        if h:
            cnt[h] = cnt.get(h, 0) + 1

    add(doc.get("background"))
    for n in (doc.get("nodes") or []):
        if isinstance(n, dict):
            add(n.get("fill"))
            add(n.get("stroke"))
            add(n.get("color"))
    return [c for c, _ in sorted(cnt.items(), key=lambda kv: (-kv[1], kv[0]))]


def _harmony(base_hex):
    base = _norm_color(base_hex, "#2E7D5B")
    hh, ss, ll = _hsl(base)
    ss = max(0.18, min(0.85, ss))
    ll = max(0.22, min(0.72, ll))
    main = _from_hsl(hh, ss, ll)
    dark = _from_hsl(hh, min(0.9, ss * 0.95), max(0.12, ll * 0.42))
    light = _from_hsl(hh, max(0.12, ss * 0.45), min(0.95, 0.90 + (ll - 0.5) * 0.05))
    accent = _from_hsl(hh + 150, min(0.9, max(0.45, ss * 1.05)), max(0.38, min(0.60, ll + 0.06)))
    ink = _from_hsl(hh, 0.10, 0.16)
    return [main, dark, light, accent, ink]


def palette(doc: dict) -> dict:
    """从 doc 主色生成 5 色和谐配色。永远返回 5 个合法 #RRGGBB。"""
    try:
        doc = doc if isinstance(doc, dict) else {}
        cols = _collect_colors(doc)
        base = None
        for c in cols:
            hh, ss, ll = _hsl(c)
            if ss >= 0.15 and 0.18 < ll < 0.80:
                base = c
                break
        if base is None:
            for c in cols:
                hh, ss, ll = _hsl(c)
                if ss >= 0.15 and 0.12 < ll < 0.92:
                    base = c
                    break
        if base is None:
            for c in cols:
                if _luma(c) < 0.92:
                    base = c
                    break
        if base is None:
            base = "#2E7D5B"
        out = _harmony(base)
        seen, fixed = set(), []
        for i, c in enumerate(out):
            c = _norm_color(c, "#2E7D5B")
            while c in seen:
                c = _from_hsl((_hsl(c)[0] + 17 * (i + 1)) % 360, 0.45, 0.45 + 0.05 * i)
            seen.add(c)
            fixed.append(c)
        return {"colors": fixed[:5]}
    except Exception:  # noqa: BLE001
        return {"colors": ["#2E7D5B", "#1B4A36", "#E8F3EC", "#E08A3C", "#1F2A24"]}


# ---------------------------------------------------------------------------
# 2) to_code
# ---------------------------------------------------------------------------
def _css_paint(v, default="transparent"):
    s = str(v or "").strip()
    if not s:
        return default
    if _HEX_RE.match(s) or s.startswith("rgb") or s.startswith("hsl"):
        return s
    if s.lower() == "transparent":
        return "transparent"
    return default


def _flatten_nodes(nodes, depth=0):
    """把 children（GROUP / FRAME 的子节点）展开成同级绝对定位序列 —— 子节点坐标本就是画布绝对值，
    直接平铺到 .ds-page 下才不会因嵌套定位被二次偏移；hidden 的节点（含子节点）一律不输出。"""
    out = []
    for n in (nodes or []):
        if not isinstance(n, dict) or n.get("hidden"):
            continue
        out.append(n)
        kids = n.get("children")
        if isinstance(kids, list) and kids and depth < 4:
            out.extend(_flatten_nodes(kids, depth + 1))
    return out


def _node_html(n, idx):
    t = n["type"]
    x, y, w, h = n["x"], n["y"], n["w"], n["h"]
    fill = _css_paint(n.get("fill"), "transparent")
    stroke = _css_paint(n.get("stroke"), "transparent")
    sw = n.get("strokeWidth") or 0
    op = n.get("opacity", 1)
    cls = "ds-node ds-%s" % t
    style = ["left:%dpx" % x, "top:%dpx" % y, "width:%dpx" % w, "height:%dpx" % h]
    if op < 1:
        style.append("opacity:%s" % op)
    if t == "text":
        style.append("color:%s" % _css_paint(n.get("color"), "#1F2A24"))
        style.append("font-size:%dpx" % (n.get("fontSize") or 14))
        style.append("font-weight:%s" % (n.get("fontWeight") or "normal"))
        style.append("text-align:%s" % (n.get("align") or "left"))
        style.append("justify-content:%s" % {"left": "flex-start", "center": "center",
                                             "right": "flex-end"}.get(n.get("align") or "left", "flex-start"))
        inner = _esc(n.get("text") or "")
    elif t == "ellipse":
        style.append("background:%s" % fill)
        style.append("border-radius:50%")
        if stroke != "transparent" and sw:
            style.append("border:%dpx solid %s" % (sw, stroke))
        inner = ""
    elif t == "line":
        pts = n.get("points") or []
        if len(pts) >= 2:
            xs = [p[0] for p in pts]
            ys = [p[1] for p in pts]
            bx, by = min(xs), min(ys)
            bw, bh = max(1, max(xs) - bx), max(1, max(ys) - by)
            style = ["left:%dpx" % bx, "top:%dpx" % by, "width:%dpx" % bw, "height:%dpx" % bh]
            if op < 1:
                style.append("opacity:%s" % op)
            pstr = " ".join("%d,%d" % (p[0] - bx, p[1] - by) for p in pts)
            inner = ('<svg width="%d" height="%d" viewBox="0 0 %d %d" style="overflow:visible">'
                     '<polyline points="%s" fill="none" stroke="%s" stroke-width="%d" '
                     'stroke-linecap="round" stroke-linejoin="round"/></svg>'
                     % (bw, bh, bw, bh, pstr, stroke if stroke != "transparent" else "#2E7D5B", sw or 2))
        else:
            inner = ""
    elif t == "polygon":
        pts = n.get("points") or []
        if len(pts) >= 3:
            xs = [p[0] for p in pts]
            ys = [p[1] for p in pts]
            bx, by = min(xs), min(ys)
            bw, bh = max(1, max(xs) - bx), max(1, max(ys) - by)
            style = ["left:%dpx" % bx, "top:%dpx" % by, "width:%dpx" % bw, "height:%dpx" % bh]
            if op < 1:
                style.append("opacity:%s" % op)
            pstr = " ".join("%d,%d" % (p[0] - bx, p[1] - by) for p in pts)
            inner = ('<svg width="%d" height="%d" viewBox="0 0 %d %d" style="overflow:visible">'
                     '<polygon points="%s" fill="%s" stroke="%s" stroke-width="%d"/></svg>'
                     % (bw, bh, bw, bh, pstr, fill if fill != "transparent" else "none",
                        stroke if stroke != "transparent" else "none", sw or 0))
        else:
            inner = ""
    elif t == "image":
        style.append("background:%s" % fill)
        if n.get("radius"):
            style.append("border-radius:%dpx" % n["radius"])
        if stroke != "transparent" and sw:
            style.append("border:%dpx solid %s" % (sw, stroke))
        src = str(n.get("src") or "")
        if src:
            safe = src
            for _ch, _rep in (("'", "%27"), ('"', "%22"), ("(", "%28"), (")", "%29"),
                              ("<", "%3C"), (">", "%3E"), (" ", "%20"),
                              ("\n", ""), ("\r", ""), ("\t", "")):
                safe = safe.replace(_ch, _rep)
            style.append("background-image:url('%s')" % safe)
            style.append("background-size:cover")
            style.append("background-position:center")
            style.append("background-repeat:no-repeat")
        inner = ""
    else:
        style.append("background:%s" % fill)
        if n.get("radius"):
            style.append("border-radius:%dpx" % n["radius"])
        if stroke != "transparent" and sw:
            style.append("border:%dpx solid %s" % (sw, stroke))
        inner = ""
    return '  <div class="%s" data-id="%s" data-name="%s" style="%s">%s</div>' % (
        cls, _esc(n.get("id")), _esc(n.get("name")), ";".join(style), inner)


def to_code(doc: dict) -> dict:
    """把 doc 转成可直接打开的完整 HTML + CSS（绝对定位、语义 class、转义特殊字符）。"""
    try:
        doc = doc if isinstance(doc, dict) else {}
        W, H = _doc_dims(doc)
        nodes = [n for n in _doc_nodes(doc, W, H) if not n.get("hidden")]
        bg = _css_paint(doc.get("background"), "#FFFFFF")
        name = str(doc.get("name") or "设计稿")
        css = "\n".join([
            "*,*::before,*::after{box-sizing:border-box;margin:0;padding:0}",
            "html,body{min-height:100%}",
            "body{background:#F3F6F4;font-family:%s;padding:32px 16px;display:flex;"
            "justify-content:center;align-items:flex-start}" % _FONT,
            ".ds-page{position:relative;width:%dpx;height:%dpx;background:%s;overflow:hidden;"
            "border-radius:12px;box-shadow:0 10px 30px rgba(31,42,36,.12);flex:0 0 auto}" % (W, H, bg),
            ".ds-node{position:absolute}",
            ".ds-text{display:flex;align-items:center;white-space:pre-wrap;line-height:1.3;"
            "overflow:hidden;word-break:break-word}",
            ".ds-line,.ds-polygon{overflow:visible}",
            "@media print{body{background:#fff;padding:0}.ds-page{box-shadow:none;border-radius:0}}",
        ])
        body = "\n".join(_node_html(n, i) for i, n in enumerate(_flatten_nodes(nodes)))
        html = "\n".join([
            "<!doctype html>",
            '<html lang="zh-CN">',
            "<head>",
            '  <meta charset="utf-8">',
            '  <meta name="viewport" content="width=device-width,initial-scale=1">',
            "  <title>%s</title>" % _esc(name),
            "  <style>",
            css,
            "  </style>",
            "</head>",
            "<body>",
            '  <main class="ds-page" data-design-studio="1" data-name="%s" aria-label="%s">' % (
                _esc(name), _esc(name)),
            body,
            "  </main>",
            "</body>",
            "</html>",
        ])
        return {"html": html, "css": css}
    except Exception:  # noqa: BLE001
        return {"html": '<!doctype html><html><body><div class="ds-page"></div></body></html>',
                "css": ".ds-page{position:relative}"}


# ---------------------------------------------------------------------------
# 3) auto_layout
# ---------------------------------------------------------------------------
def _overlap(a, b, pad=0):
    return not (a["x"] + a["w"] + pad <= b["x"] or b["x"] + b["w"] + pad <= a["x"]
                or a["y"] + a["h"] + pad <= b["y"] or b["y"] + b["h"] + pad <= a["y"])


def _resolve_overlaps(nodes, W, H, gap=12):
    for i in range(len(nodes)):
        for j in range(i):
            a, b = nodes[j], nodes[i]
            if not _overlap(a, b, 0):
                continue
            ny = a["y"] + a["h"] + gap
            if ny + b["h"] <= H:
                b["y"] = ny
            else:
                nx = a["x"] + a["w"] + gap
                if nx + b["w"] <= W:
                    b["x"] = nx
                else:
                    b["x"] = max(0, min(W - b["w"], a["x"]))
                    b["y"] = max(0, min(H - b["h"], a["y"] + a["h"] + gap))
    return nodes


def _shrink_nodes(nodes, k):
    """等比缩小节点尺寸（只在原尺寸实在放不下时才用）。"""
    k = max(0.05, min(1.0, float(k)))
    for x in nodes:
        x["w"] = max(1, int(x["w"] * k))
        x["h"] = max(1, int(x["h"] * k))
    return nodes


def _pack_columns(nodes, avail_h, gap):
    """按顺序把节点分列：每列高度不超过 avail_h（保持节点原尺寸）。"""
    cols, cur, cur_h = [], [], 0.0
    for x in nodes:
        add = x["h"] if not cur else x["h"] + gap
        if cur and cur_h + add > avail_h:
            cols.append(cur)
            cur, cur_h = [x], x["h"]
        else:
            cur.append(x)
            cur_h += add
    if cur:
        cols.append(cur)
    return cols


def _pack_rows(nodes, avail_w, gap):
    """按顺序把节点分行：每行宽度不超过 avail_w（保持节点原尺寸）。"""
    rows, cur, cur_w = [], [], 0.0
    for x in nodes:
        add = x["w"] if not cur else x["w"] + gap
        if cur and cur_w + add > avail_w:
            rows.append(cur)
            cur, cur_w = [x], x["w"]
        else:
            cur.append(x)
            cur_w += add
    if cur:
        rows.append(cur)
    return rows


def _layout_column(nodes, W, H, pad, gap):
    """竖排：保持节点原尺寸，水平居中、等距排列；一列放不下自动分列；仍放不下才等比缩小。

    修复：旧版一列放不下时把 gap 归 0 就算了，y 直接越出画布，被 auto_layout 末尾的
    钳位统一压到画布底 → 模板实测叠出 45~66 对重叠。
    """
    n = len(nodes)
    if not n:
        return nodes
    pad, gap = int(pad), int(gap)
    avail_w, avail_h = max(1, W - 2 * pad), max(1, H - 2 * pad)
    sum_h = sum(x["h"] for x in nodes)
    total_h = sum_h + gap * (n - 1)
    if total_h <= avail_h:
        y = pad + (avail_h - total_h) // 2
        for x in nodes:
            x["x"] = pad + (avail_w - x["w"]) // 2
            x["y"] = y
            y += x["h"] + gap
        return nodes
    # gap 太大但收小就放得下 → 只收 gap（不改节点尺寸）
    if sum_h <= avail_h:
        g = (avail_h - sum_h) // max(1, n - 1)
        y = pad + (avail_h - sum_h - g * (n - 1)) // 2
        for x in nodes:
            x["x"] = pad + (avail_w - x["w"]) // 2
            x["y"] = y
            y += x["h"] + g
        return nodes
    # 一列放不下 → 按顺序分成多列（保持尺寸），整组在画布里居中
    for g in (gap, max(0, gap // 2), 0):
        cols = _pack_columns(nodes, avail_h, g)
        col_ws = [max(c["w"] for c in col) for col in cols]
        total_w = sum(col_ws) + g * (len(cols) - 1)
        if total_w <= avail_w:
            x0 = pad + (avail_w - total_w) // 2
            for col, cw in zip(cols, col_ws):
                col_h = sum(c["h"] for c in col) + g * (len(col) - 1)
                y = pad + (avail_h - col_h) // 2
                for c in col:
                    c["x"] = x0 + (cw - c["w"]) // 2
                    c["y"] = y
                    y += c["h"] + g
                x0 += cw + g
            return nodes
    # 还是放不下（节点普遍过大）→ 等比缩小后重排（保证不重叠、不出画布）
    sum_h = sum(x["h"] for x in nodes)
    max_w = max(x["w"] for x in nodes)
    kh = (avail_h - gap * (n - 1)) / float(sum_h) if sum_h else 1.0
    if kh <= 0:
        gap, kh = 0, avail_h / float(sum_h or 1)
    kw = avail_w / float(max_w) if max_w else 1.0
    _shrink_nodes(nodes, min(kh, kw) * 0.99)
    return _layout_column(nodes, W, H, pad, gap)


def _layout_row(nodes, W, H, pad, gap):
    """横排：保持节点原尺寸，垂直居中、等距排列；一行放不下自动换行；仍放不下才等比缩小。"""
    n = len(nodes)
    if not n:
        return nodes
    pad, gap = int(pad), int(gap)
    avail_w, avail_h = max(1, W - 2 * pad), max(1, H - 2 * pad)
    sum_w = sum(x["w"] for x in nodes)
    total_w = sum_w + gap * (n - 1)
    if total_w <= avail_w:
        x = pad + (avail_w - total_w) // 2
        for nd in nodes:
            nd["x"] = x
            nd["y"] = pad + (avail_h - nd["h"]) // 2
            x += nd["w"] + gap
        return nodes
    # gap 太大但收小就放得下 → 只收 gap（不改节点尺寸）
    if sum_w <= avail_w:
        g = (avail_w - sum_w) // max(1, n - 1)
        x = pad + (avail_w - sum_w - g * (n - 1)) // 2
        for nd in nodes:
            nd["x"] = x
            nd["y"] = pad + (avail_h - nd["h"]) // 2
            x += nd["w"] + g
        return nodes
    # 一行放不下 → 按顺序换行（保持尺寸），整组在画布里居中
    for g in (gap, max(0, gap // 2), 0):
        rows = _pack_rows(nodes, avail_w, g)
        row_hs = [max(r["h"] for r in row) for row in rows]
        total_h = sum(row_hs) + g * (len(rows) - 1)
        if total_h <= avail_h:
            y = pad + (avail_h - total_h) // 2
            for row, rh in zip(rows, row_hs):
                row_w = sum(r["w"] for r in row) + g * (len(row) - 1)
                x = pad + (avail_w - row_w) // 2
                for r in row:
                    r["x"] = x
                    r["y"] = y + (rh - r["h"]) // 2
                    x += r["w"] + g
                y += rh + g
            return nodes
    # 还是放不下 → 等比缩小后重排
    sum_w = sum(x["w"] for x in nodes)
    max_h = max(x["h"] for x in nodes)
    kw = (avail_w - gap * (n - 1)) / float(sum_w) if sum_w else 1.0
    if kw <= 0:
        gap, kw = 0, avail_w / float(sum_w or 1)
    kh = avail_h / float(max_h) if max_h else 1.0
    _shrink_nodes(nodes, min(kw, kh) * 0.99)
    return _layout_row(nodes, W, H, pad, gap)


def _grid_metrics(nodes, cols):
    """每列宽 / 每行高 = 该列(行)节点里的最大值（保持节点原尺寸，不再把节点拉成格子大小）。"""
    rows = int(math.ceil(len(nodes) / float(cols)))
    col_w = [0] * cols
    row_h = [0] * rows
    for i, x in enumerate(nodes):
        r, c = divmod(i, cols)
        col_w[c] = max(col_w[c], int(x["w"]))
        row_h[r] = max(row_h[r], int(x["h"]))
    return rows, col_w, row_h


def _place_grid(nodes, cols, col_w, row_h, gap, pad, avail_w, avail_h):
    tw = sum(col_w) + gap * (cols - 1)
    th = sum(row_h) + gap * (len(row_h) - 1)
    col_x, cx = [], pad + (avail_w - tw) // 2
    for cw in col_w:
        col_x.append(cx)
        cx += cw + gap
    row_y, cy = [], pad + (avail_h - th) // 2
    for rh in row_h:
        row_y.append(cy)
        cy += rh + gap
    for i, x in enumerate(nodes):
        r, c = divmod(i, cols)
        x["x"] = col_x[c] + (col_w[c] - x["w"]) // 2
        x["y"] = row_y[r] + (row_h[r] - x["h"]) // 2
    return nodes


def _layout_grid(nodes, W, H, pad, gap, cols=None):
    """网格：按行列对齐，节点保持原尺寸、在自己的格子里居中；放不下才缩 gap → 等比缩小。"""
    n = len(nodes)
    if not n:
        return nodes
    pad, gap = int(pad), int(gap)
    if not cols:
        cols = max(1, int(math.ceil(math.sqrt(n))))
    cols = max(1, min(int(cols), n))
    avail_w, avail_h = max(1, W - 2 * pad), max(1, H - 2 * pad)
    for g in (gap, max(0, gap // 2), 0):
        _rows, col_w, row_h = _grid_metrics(nodes, cols)
        if (sum(col_w) + g * (cols - 1) <= avail_w
                and sum(row_h) + g * (len(row_h) - 1) <= avail_h):
            return _place_grid(nodes, cols, col_w, row_h, g, pad, avail_w, avail_h)
    _rows, col_w, row_h = _grid_metrics(nodes, cols)
    kw = avail_w / float(max(1, sum(col_w)))
    kh = avail_h / float(max(1, sum(row_h)))
    _shrink_nodes(nodes, min(kw, kh) * 0.99)
    return _layout_grid(nodes, W, H, pad, 0, cols)


def _layout_smart(nodes, W, H, pad, gap):
    """自动选型：一列/一行放得下就竖排/横排，否则三种排布里挑「缩得最少」的那种。"""
    if len(nodes) <= 1:
        return _layout_column(nodes, W, H, pad, gap)
    avail_w, avail_h = max(1, W - 2 * pad), max(1, H - 2 * pad)
    sum_w = sum(x["w"] for x in nodes) + gap * (len(nodes) - 1)
    sum_h = sum(x["h"] for x in nodes) + gap * (len(nodes) - 1)
    if sum_h <= avail_h:
        return _layout_column(nodes, W, H, pad, gap)
    if sum_w <= avail_w:
        return _layout_row(nodes, W, H, pad, gap)
    cols = max(1, int(math.ceil(math.sqrt(len(nodes)))))
    _rows, col_w, row_h = _grid_metrics(nodes, cols)
    k_col = min(avail_h / float(max(1, sum_h)), avail_w / float(max(1, max(x["w"] for x in nodes))))
    k_row = min(avail_w / float(max(1, sum_w)), avail_h / float(max(1, max(x["h"] for x in nodes))))
    k_grid = min(avail_w / float(max(1, sum(col_w))), avail_h / float(max(1, sum(row_h))))
    best = max((k_col, "column"), (k_row, "row"), (k_grid, "grid"))[1]
    if best == "column":
        return _layout_column(nodes, W, H, pad, gap)
    if best == "row":
        return _layout_row(nodes, W, H, pad, gap)
    return _layout_grid(nodes, W, H, pad, gap, cols)


def auto_layout(doc: dict) -> dict:
    """智能排版：网格对齐、等间距分布、按行/列整理，不重叠、在画布内。"""
    try:
        doc = doc if isinstance(doc, dict) else {}
        W, H = _doc_dims(doc)
        nodes = _doc_nodes(doc, W, H)
        if not nodes:
            return {"nodes": []}
        mode = str(doc.get("mode") or doc.get("layout") or "auto").lower()
        pad = int(_clip(doc.get("padding", doc.get("pad", 24)), 0, min(W, H) // 2, 24))
        gap = int(_clip(doc.get("gap", 16), 0, 200, 16))
        cols = doc.get("cols")
        try:
            cols = int(cols) if cols else None
        except (TypeError, ValueError):
            cols = None
        # 整幅背景（覆盖 ≥90% 画布，如「画布底」）不参与重排、保持原位——
        # 否则它会被当成普通块参与堆叠，把整张稿子拆散。
        bg_ids = set(id(x) for x in nodes if x["w"] >= W * 0.9 and x["h"] >= H * 0.9)
        flow = [x for x in nodes if id(x) not in bg_ids]
        if flow:
            if mode in ("column", "col", "vertical", "stack"):
                flow = _layout_column(flow, W, H, pad, gap)
            elif mode in ("row", "horizontal"):
                flow = _layout_row(flow, W, H, pad, gap)
            elif mode in ("grid", "tile"):
                flow = _layout_grid(flow, W, H, pad, gap, cols)
            else:
                flow = _layout_smart(flow, W, H, pad, gap)
            flow = _resolve_overlaps(flow, W, H, max(4, gap // 2))
            # 兜底：仍有重叠（极端拥挤）→ 退化为网格排布，保证「不重叠」
            if any(_overlap(flow[i], flow[j], 0) for i in range(len(flow)) for j in range(i)):
                flow = _layout_grid(flow, W, H, pad, max(0, gap // 2))
        for x in nodes:
            x["w"] = int(max(1, min(x["w"], W)))
            x["h"] = int(max(1, min(x["h"], H)))
            x["x"] = int(max(0, min(x["x"], W - x["w"])))
            x["y"] = int(max(0, min(x["y"], H - x["h"])))
        return {"nodes": _public_nodes(nodes)}
    except Exception:  # noqa: BLE001
        return {"nodes": []}


# ---------------------------------------------------------------------------
# 4) 本地规则引擎 —— 关键词 → 主题 / 配色 / 版式
# ---------------------------------------------------------------------------
_THEMES = {
    "coffee": {"kw": ("咖啡", "coffee", "cafe", "拿铁", "烘焙", "奶茶", "茶饮", "饮品", "甜品", "面包"),
               "base": "#8B5E3C", "accent": "#E0A458", "paper": "#FBF6EF", "ink": "#2B1D14",
               "tag": "COFFEE & BAKERY", "title": "咖啡店开业", "sub": "手冲 · 拿铁 · 现烤面包",
               "cta": "到店尝鲜", "info": "12月28日 10:00 · 城南路 88 号"},
    "tech": {"kw": ("科技", "tech", "ai", "人工智能", "发布会", "数码", "未来", "智能", "芯片", "云", "数据"),
             "base": "#2F6FED", "accent": "#00C2A8", "paper": "#F4F8FF", "ink": "#0E1B33",
             "tag": "TECH SUMMIT 2026", "title": "未来科技发布会", "sub": "AI · 云计算 · 智能硬件",
             "cta": "立即报名", "info": "2027年1月8日 14:00 · 国际会展中心"},
    "event": {"kw": ("活动", "event", "市集", "讲座", "沙龙", "分享会", "展览", "演出", "party", "聚会", "开业"),
              "base": "#E0533D", "accent": "#F5B841", "paper": "#FFF7F2", "ink": "#2A1A16",
              "tag": "EVENT · 2026", "title": "城市生活市集", "sub": "手作 · 咖啡 · 现场音乐",
              "cta": "免费入场", "info": "本周六 10:00-20:00 · 滨江公园"},
    "minimal": {"kw": ("简约", "minimal", "极简", "清新", "清爽", "文艺", "素雅", "留白"),
                "base": "#2E7D5B", "accent": "#C9A227", "paper": "#FAFBF9", "ink": "#1F2A24",
                "tag": "LESS IS MORE", "title": "简约之美", "sub": "少即是多 · 留白的力量",
                "cta": "了解更多", "info": "2026 · 设计工作室"},
    "sale": {"kw": ("促销", "sale", "折扣", "优惠", "双十一", "秒杀", "清仓", "特价", "满减"),
             "base": "#D7263D", "accent": "#FFC300", "paper": "#FFF5F5", "ink": "#2B0B10",
             "tag": "LIMITED OFFER", "title": "限时特惠", "sub": "全场低至 5 折 · 满 300 减 50",
             "cta": "立即抢购", "info": "活动截止 12月31日 24:00"},
    "nature": {"kw": ("自然", "环保", "绿色", "森林", "户外", "露营", "植物", "花", "生态", "健康"),
               "base": "#3F7D4E", "accent": "#D9A441", "paper": "#F5FAF4", "ink": "#16281C",
               "tag": "GREEN LIFE", "title": "自然生活节", "sub": "露营 · 徒步 · 有机市集",
               "cta": "一起出发", "info": "2027年4月12日 · 青山营地"},
    "education": {"kw": ("课程", "培训", "教育", "学习", "讲座", "考试", "学校", "大学", "招生", "读书"),
                  "base": "#4A5BD4", "accent": "#F2A93B", "paper": "#F6F7FF", "ink": "#161B3A",
                  "tag": "OPEN CLASS", "title": "公开课报名中", "sub": "系统学习 · 实战案例 · 导师答疑",
                  "cta": "预约试听", "info": "每周三 19:30 · 线上直播"},
    "finance": {"kw": ("金融", "理财", "投资", "基金", "银行", "财报", "股票", "保险", "经济"),
                "base": "#1F4E79", "accent": "#C9A227", "paper": "#F5F8FB", "ink": "#0F1B2A",
                "tag": "QUARTERLY REPORT", "title": "季度经营简报", "sub": "营收增长 · 成本优化 · 现金流稳健",
                "cta": "查看详情", "info": "2026 Q4 · 财务部"},
    "travel": {"kw": ("旅行", "旅游", "出行", "机票", "酒店", "度假", "海岛", "攻略", "自驾"),
               "base": "#0E8FA8", "accent": "#F2A93B", "paper": "#F2FBFD", "ink": "#0B2430",
               "tag": "TRAVEL GUIDE", "title": "海岛度假攻略", "sub": "机票 · 酒店 · 行程一键搞定",
               "cta": "查看行程", "info": "5 天 4 晚 · 人均 2999 起"},
    "default": {"kw": (),
                "base": "#2E7D5B", "accent": "#E08A3C", "paper": "#F7FAF8", "ink": "#1F2A24",
                "tag": "DESIGN STUDIO", "title": "设计稿", "sub": "一句话生成 · 可编辑 · 可导出",
                "cta": "开始编辑", "info": "Design Studio · 2026"},
}


def _pick_theme(prompt):
    p = str(prompt or "").lower()
    best, best_hits = "default", 0
    for key, th in _THEMES.items():
        hits = sum(1 for k in th["kw"] if k and k.lower() in p)
        if hits > best_hits:
            best, best_hits = key, hits
    return best, _THEMES[best]


def _short_title(prompt, n=12):
    s = re.sub(r"\s+", " ", str(prompt or "").strip())
    s = re.sub(r"^(请|帮我|给我|做|生成|设计|画|来)+", "", s).strip()
    return (s[:n] + "…") if len(s) > n else (s or "未命名主题")


def _fit_text(text, w, base_size, min_size=12):
    """按宽度估算字号，避免文字溢出框。"""
    n = max(1, len(str(text or "")))
    size = int(min(base_size, max(min_size, (w * 1.05) / n)))
    return size


def _poster_nodes(W, H, th, prompt):
    """竖版海报布局（也适配其它比例：按比例缩放）。"""
    accent, paper, ink = th["base"], th["paper"], th["ink"]
    m = int(round(W * 0.08))
    cw = W - 2 * m
    title = _short_title(prompt, 10) if prompt else th["title"]
    nodes = [
        {"type": "rect", "name": "画布底", "x": 0, "y": 0, "w": W, "h": H, "fill": paper, "radius": 0},
        {"type": "rect", "name": "顶部色带", "x": 0, "y": 0, "w": W, "h": int(H * 0.085), "fill": accent,
         "radius": 0},
        {"type": "text", "name": "栏目名", "x": m, "y": int(H * 0.022), "w": cw, "h": int(H * 0.045),
         "text": th["tag"], "fontSize": _fit_text(th["tag"], cw, int(H * 0.026)), "fontWeight": "600",
         "color": _contrast_text(accent), "align": "left"},
        {"type": "ellipse", "name": "装饰圆", "x": int(W * 0.80), "y": int(H * 0.42), "w": int(W * 0.10),
         "h": int(W * 0.10), "fill": _mix(accent, paper, 0.72), "opacity": 0.9},
        {"type": "text", "name": "主标题", "x": m, "y": int(H * 0.20), "w": cw, "h": int(H * 0.16),
         "text": title, "fontSize": _fit_text(title, cw, int(H * 0.085)), "fontWeight": "700",
         "color": ink, "align": "left"},
        {"type": "rect", "name": "标题下划线", "x": m, "y": int(H * 0.375), "w": int(cw * 0.22),
         "h": max(4, int(H * 0.008)), "fill": accent, "radius": 4},
        {"type": "text", "name": "副标题", "x": m, "y": int(H * 0.40), "w": cw, "h": int(H * 0.07),
         "text": th["sub"], "fontSize": _fit_text(th["sub"], cw, int(H * 0.032)), "fontWeight": "normal",
         "color": _mix(ink, paper, 0.25), "align": "left"},
        {"type": "rect", "name": "信息卡", "x": m, "y": int(H * 0.56), "w": cw, "h": int(H * 0.16),
         "fill": "#FFFFFF", "stroke": _mix(accent, paper, 0.55), "strokeWidth": 1, "radius": 14},
        {"type": "text", "name": "活动信息", "x": m + 20, "y": int(H * 0.585), "w": cw - 40,
         "h": int(H * 0.11), "text": th["info"], "fontSize": _fit_text(th["info"], cw - 40, int(H * 0.028)),
         "fontWeight": "normal", "color": ink, "align": "left"},
        {"type": "rect", "name": "行动按钮", "x": m, "y": int(H * 0.78), "w": int(cw * 0.46),
         "h": int(H * 0.075), "fill": accent, "radius": int(H * 0.0375)},
        {"type": "text", "name": "按钮文字", "x": m, "y": int(H * 0.78), "w": int(cw * 0.46),
         "h": int(H * 0.075), "text": th["cta"], "fontSize": int(H * 0.03), "fontWeight": "600",
         "color": _contrast_text(accent), "align": "center"},
        {"type": "line", "name": "底部分隔线", "x": m, "y": int(H * 0.93), "w": cw, "h": 1,
         "stroke": _mix(ink, paper, 0.7), "strokeWidth": 1,
         "points": [[m, int(H * 0.93)], [m + cw, int(H * 0.93)]]},
    ]
    return nodes


def _banner_nodes(W, H, th, prompt):
    """横版封面 / 横幅布局。"""
    accent, paper, ink = th["base"], th["paper"], th["ink"]
    m = int(round(W * 0.06))
    title = _short_title(prompt, 12) if prompt else th["title"]
    nodes = [
        {"type": "rect", "name": "画布底", "x": 0, "y": 0, "w": W, "h": H, "fill": paper, "radius": 0},
        {"type": "rect", "name": "左侧色块", "x": 0, "y": 0, "w": int(W * 0.36), "h": H, "fill": accent,
         "radius": 0},
        {"type": "ellipse", "name": "装饰圆", "x": int(W * 0.015), "y": int(H * 0.60), "w": int(H * 0.36),
         "h": int(H * 0.36), "fill": _mix(accent, "#FFFFFF", 0.25), "opacity": 0.55},
        {"type": "text", "name": "栏目名", "x": m, "y": int(H * 0.14), "w": int(W * 0.30),
         "h": int(H * 0.12), "text": th["tag"], "fontSize": _fit_text(th["tag"], int(W * 0.30), int(H * 0.075)),
         "fontWeight": "700", "color": _contrast_text(accent), "align": "left"},
        {"type": "text", "name": "主标题", "x": int(W * 0.42), "y": int(H * 0.16), "w": int(W * 0.52),
         "h": int(H * 0.30), "text": title, "fontSize": _fit_text(title, int(W * 0.52), int(H * 0.20)),
         "fontWeight": "700", "color": ink, "align": "left"},
        {"type": "text", "name": "副标题", "x": int(W * 0.42), "y": int(H * 0.50), "w": int(W * 0.52),
         "h": int(H * 0.16), "text": th["sub"], "fontSize": _fit_text(th["sub"], int(W * 0.52), int(H * 0.085)),
         "fontWeight": "normal", "color": _mix(ink, paper, 0.3), "align": "left"},
        {"type": "rect", "name": "行动按钮", "x": int(W * 0.42), "y": int(H * 0.72), "w": int(W * 0.18),
         "h": int(H * 0.16), "fill": accent, "radius": int(H * 0.08)},
        {"type": "text", "name": "按钮文字", "x": int(W * 0.42), "y": int(H * 0.72), "w": int(W * 0.18),
         "h": int(H * 0.16), "text": th["cta"], "fontSize": int(H * 0.075), "fontWeight": "600",
         "color": _contrast_text(accent), "align": "center"},
        {"type": "text", "name": "活动信息", "x": int(W * 0.62), "y": int(H * 0.74), "w": int(W * 0.32),
         "h": int(H * 0.12), "text": th["info"], "fontSize": _fit_text(th["info"], int(W * 0.32), int(H * 0.06)),
         "fontWeight": "normal", "color": _mix(ink, paper, 0.35), "align": "left"},
    ]
    return nodes


def _card_nodes(W, H, th, prompt):
    """方形 / 卡片布局。"""
    accent, paper, ink = th["base"], th["paper"], th["ink"]
    m = int(round(W * 0.08))
    cw = W - 2 * m
    title = _short_title(prompt, 8) if prompt else th["title"]
    nodes = [
        {"type": "rect", "name": "画布底", "x": 0, "y": 0, "w": W, "h": H, "fill": paper, "radius": 0},
        {"type": "rect", "name": "卡片", "x": m, "y": int(H * 0.10), "w": cw, "h": int(H * 0.80),
         "fill": "#FFFFFF", "stroke": _mix(accent, paper, 0.6), "strokeWidth": 1, "radius": 18},
        {"type": "rect", "name": "卡片顶条", "x": m, "y": int(H * 0.10), "w": cw, "h": int(H * 0.035),
         "fill": accent, "radius": 18},
        {"type": "text", "name": "栏目名", "x": m + 24, "y": int(H * 0.18), "w": cw - 48, "h": int(H * 0.07),
         "text": th["tag"], "fontSize": _fit_text(th["tag"], cw - 48, int(H * 0.045)), "fontWeight": "600",
         "color": accent, "align": "left"},
        {"type": "text", "name": "主标题", "x": m + 24, "y": int(H * 0.27), "w": cw - 48, "h": int(H * 0.18),
         "text": title, "fontSize": _fit_text(title, cw - 48, int(H * 0.10)), "fontWeight": "700",
         "color": ink, "align": "left"},
        {"type": "text", "name": "副标题", "x": m + 24, "y": int(H * 0.47), "w": cw - 48, "h": int(H * 0.12),
         "text": th["sub"], "fontSize": _fit_text(th["sub"], cw - 48, int(H * 0.05)), "fontWeight": "normal",
         "color": _mix(ink, paper, 0.3), "align": "left"},
        {"type": "line", "name": "分隔线", "x": m + 24, "y": int(H * 0.63), "w": cw - 48, "h": 1,
         "stroke": _mix(ink, paper, 0.75), "strokeWidth": 1,
         "points": [[m + 24, int(H * 0.63)], [m + cw - 24, int(H * 0.63)]]},
        {"type": "text", "name": "活动信息", "x": m + 24, "y": int(H * 0.66), "w": cw - 48, "h": int(H * 0.10),
         "text": th["info"], "fontSize": _fit_text(th["info"], cw - 48, int(H * 0.045)), "fontWeight": "normal",
         "color": ink, "align": "left"},
        {"type": "rect", "name": "行动按钮", "x": m + 24, "y": int(H * 0.78), "w": int(cw * 0.42),
         "h": int(H * 0.08), "fill": accent, "radius": int(H * 0.04)},
        {"type": "text", "name": "按钮文字", "x": m + 24, "y": int(H * 0.78), "w": int(cw * 0.42),
         "h": int(H * 0.08), "text": th["cta"], "fontSize": int(H * 0.04), "fontWeight": "600",
         "color": _contrast_text(accent), "align": "center"},
    ]
    return nodes


def _local_generate(prompt, W, H):
    """本地规则引擎：按关键词 + 画布比例生成一套完整版式（永远成功）。"""
    _key, th = _pick_theme(prompt)
    ratio = W / float(H) if H else 1.0
    if ratio >= 1.35:
        nodes = _banner_nodes(W, H, th, prompt)
    elif ratio <= 0.85:
        nodes = _poster_nodes(W, H, th, prompt)
    else:
        nodes = _card_nodes(W, H, th, prompt)
    return nodes


# ---------------------------------------------------------------------------
# 5) ai_generate —— LLM 优先，失败自动降级本地规则引擎
# ---------------------------------------------------------------------------
_AI_SYSTEM = (
    "你是资深平面设计师。根据用户描述，输出一个 JSON 对象：{\"nodes\":[...]}。"
    "每个 node 必须包含字段：type(只能是 RECT|TEXT|ELLIPSE|LINE|POLYGON 之一，大写), name, x, y, w, h, "
    "fill(#RRGGBB 或 transparent), stroke(#RRGGBB 或空), strokeWidth, radius, opacity(0~1), "
    "text, fontSize, fontWeight(normal|600|700), color(#RRGGBB), align(left|center|right), "
    "points([[x,y],...] 仅 LINE/POLYGON 用), children([])。"
    "要求：所有节点坐标在画布内(0<=x, x+w<=W, 0<=y, y+h<=H)，节点互不重叠，"
    "至少 6 个节点（含背景 RECT、标题 TEXT、副标题 TEXT、按钮 RECT+TEXT、装饰元素），"
    "层次清楚：主标题字号最大、副标题次之、正文最小；文字不要超出自己的框(字形宽 × 字数 <= 框宽)；"
    "文字色与底色对比要强(浅底深字 / 深底浅字)；整稿配色 <=3 个主色且协调；"
    "装饰优先用 RECT/ELLIPSE/LINE，POLYGON 只作少量点缀。"
    "文字必须是中文且与主题相关。只输出 JSON，不要解释。"
)


def _extract_json(text):
    """从 LLM 文本里抠出第一个 JSON 对象。"""
    s = str(text or "").strip()
    if not s:
        return None
    s = re.sub(r"^```(?:json)?\s*", "", s)
    s = re.sub(r"\s*```$", "", s)
    try:
        return json.loads(s)
    except Exception:  # noqa: BLE001
        pass
    i, j = s.find("{"), s.rfind("}")
    if i >= 0 and j > i:
        try:
            return json.loads(s[i:j + 1])
        except Exception:  # noqa: BLE001
            return None
    return None


def _llm_generate(prompt, W, H):
    """尝试用项目已有 LLM 客户端生成 nodes；任何失败返回 None（由调用方降级）。"""
    try:
        from . import keyvault  # type: ignore
        from .deepseek_client import chat_stream  # type: ignore
    except Exception:  # noqa: BLE001
        try:
            import keyvault  # type: ignore
            from deepseek_client import chat_stream  # type: ignore
        except Exception:  # noqa: BLE001
            return None
    try:
        api_key = keyvault.get_key()
    except Exception:  # noqa: BLE001
        return None
    if not api_key:
        return None
    try:
        msgs = [
            {"role": "system", "content": _AI_SYSTEM},
            {"role": "user", "content": "画布 %dx%d。需求：%s" % (W, H, str(prompt or "")[:500])},
        ]
        buf = []
        for _kind, piece in chat_stream(msgs, model="deepseek-chat", api_key=api_key,
                                        temperature=0.4, max_tokens=2400):
            if piece:
                buf.append(str(piece))
            if sum(len(x) for x in buf) > 20000:
                break
        data = _extract_json("".join(buf))
        if not isinstance(data, dict):
            return None
        raw = data.get("nodes")
        if not isinstance(raw, list) or len(raw) < 3:
            return None
        nodes = [_node(n, W, H, i, True) for i, n in enumerate(raw) if isinstance(n, dict)]
        nodes = [n for n in nodes if n["w"] > 0 and n["h"] > 0]
        # 清理 ①：TEXT 节点文字为空 → 丢掉（空文字框既没用又挡视线）
        nodes = [n for n in nodes if n["type"] != "text" or str(n.get("text") or "").strip()]
        # 清理 ②：文字超出自己的框 → 自动缩字号（CJK 按 1 字宽、ASCII 按 0.55 字宽估算最长行）
        for n in nodes:
            if n["type"] != "text":
                continue
            widths = [sum(1.0 if ord(ch) > 0x2E80 else 0.55 for ch in ln)
                      for ln in str(n.get("text") or "").split("\n")]
            widest = max(widths) if widths else 1.0
            if widest > 0:
                n["fontSize"] = int(min(n["fontSize"], max(12, n["w"] * 1.02 / widest)))
        if len(nodes) < 3:
            return None
        return nodes
    except Exception:  # noqa: BLE001
        return None


def ai_generate(prompt: str, width: int, height: int) -> dict:
    """按 prompt 生成一套版式。LLM 优先，失败自动降级本地规则引擎；永不抛异常。"""
    try:
        W = int(_clip(width, 200, 4000, 800))
        H = int(_clip(height, 200, 4000, 600))
        prompt = str(prompt or "").strip() or "简约设计稿"
        nodes = _llm_generate(prompt, W, H)
        if nodes:
            return {"nodes": _public_nodes(nodes), "note": "AI 生成（DeepSeek）"}
        nodes = _local_generate(prompt, W, H)
        nodes = [_node(n, W, H, i, True) for i, n in enumerate(nodes)]
        return {"nodes": _public_nodes(nodes), "note": "本地规则引擎生成（LLM 不可用，已自动降级）"}
    except Exception:  # noqa: BLE001
        try:
            W = int(_clip(width, 200, 4000, 800))
            H = int(_clip(height, 200, 4000, 600))
            nodes = [_node(n, W, H, i, True) for i, n in enumerate(_local_generate("设计稿", W, H))]
            return {"nodes": _public_nodes(nodes), "note": "本地规则引擎生成（兜底）"}
        except Exception:  # noqa: BLE001
            return {"nodes": [], "note": "生成失败"}


# ---------------------------------------------------------------------------
# 5b) ai_generate_stream —— 直播式生成（2026-12-26 用户要求）
#     「边生成边画」：每解析出一个节点就立刻吐一个事件，前端收到一个就画一个。
#        {"type": "start", "total": N}
#        {"type": "node",  "i": k, "node": {...}}
#        {"type": "done",  "nodes": [...], "note": "..."}
#     LLM 走 chat_stream 逐块解析（真直播）；不可用 → 本地规则引擎逐条带节奏发。
# ---------------------------------------------------------------------------
def _take_json_objects(buf):
    """从残缺的 JSON 文本里取出**已经闭合**的顶层 {...} 对象。

    返回 (对象字符串列表, 还没闭合的尾巴)。字符串里的括号不算深度。
    """
    objs = []
    depth = 0
    in_str = False
    esc = False
    start = -1
    consumed = 0
    for i, ch in enumerate(buf):
        if in_str:
            if esc:
                esc = False
            elif ch == "\\":
                esc = True
            elif ch == '"':
                in_str = False
        else:
            if ch == '"':
                in_str = True
            elif ch == "{":
                if depth == 0:
                    start = i
                depth += 1
            elif ch == "}" and depth > 0:
                depth -= 1
                if depth == 0 and start >= 0:
                    objs.append(buf[start:i + 1])
                    start = -1
                    consumed = i + 1
    return objs, buf[consumed:]


def _tidy_live_nodes(nodes):
    """对已经 _node() 过的节点做那两步清洗（空文字丢掉 / 字号自适应）——幂等。"""
    out = [n for n in nodes if n.get("type") != "text" or str(n.get("text") or "").strip()]
    for n in out:
        if n.get("type") != "text":
            continue
        widths = [sum(1.0 if ord(ch) > 0x2E80 else 0.55 for ch in ln)
                  for ln in str(n.get("text") or "").split("\n")]
        widest = max(widths) if widths else 1.0
        if widest > 0:
            n["fontSize"] = int(min(n["fontSize"], max(12, n["w"] * 1.02 / widest)))
    return out


def ai_generate_stream(prompt, width, height):
    """直播式生成：yield 事件字典。永不抛异常。"""
    import time as _time
    W = int(_clip(width, 200, 4000, 800))
    H = int(_clip(height, 200, 4000, 600))
    prompt = str(prompt or "").strip() or "简约设计稿"

    # ① LLM 流式：边收边解析，解析出一个节点就 yield 一个
    live = []
    chat_stream = None
    api_key = ""
    try:
        from . import keyvault  # type: ignore
        from .deepseek_client import chat_stream  # type: ignore
    except Exception:  # noqa: BLE001
        try:
            import keyvault  # type: ignore
            from deepseek_client import chat_stream  # type: ignore
        except Exception:  # noqa: BLE001
            chat_stream = None
    try:
        if chat_stream is not None:
            api_key = keyvault.get_key()
    except Exception:  # noqa: BLE001
        api_key = ""
    if chat_stream is not None and api_key:
        try:
            msgs = [
                {"role": "system", "content": _AI_SYSTEM},
                {"role": "user", "content": "画布 %dx%d。需求：%s" % (W, H, prompt[:500])},
            ]
            tail = ""
            for _kind, piece in chat_stream(msgs, model="deepseek-chat", api_key=api_key,
                                            temperature=0.6, max_tokens=4096, thinking=False):
                if _kind != "content" or not piece:
                    continue
                tail += piece
                objs, tail = _take_json_objects(tail)
                for s in objs:
                    try:
                        o = json.loads(s)
                    except Exception:  # noqa: BLE001
                        continue
                    kids = o.get("nodes") if isinstance(o, dict) else None
                    cand = kids if isinstance(kids, list) else ([o] if isinstance(o, dict) else [])
                    for c in cand:
                        if not isinstance(c, dict):
                            continue
                        nd = _node(c, W, H, len(live), True)
                        if nd["w"] <= 0 or nd["h"] <= 0:
                            continue
                        if nd["type"] == "text" and not str(nd.get("text") or "").strip():
                            continue
                        live.append(nd)
                        yield {"type": "node", "i": len(live), "node": _public_nodes([nd])[0]}
        except Exception:  # noqa: BLE001
            pass

    if live:
        final = _tidy_live_nodes(live)
        yield {"type": "done", "nodes": _public_nodes(final), "note": "AI 生成（DeepSeek）· 直播"}
        return

    # ② 本地规则引擎：逐条带节奏发（同样是「一笔一笔出来」）
    try:
        nodes = _local_generate(prompt, W, H)
        nodes = [_node(n, W, H, i, True) for i, n in enumerate(nodes)]
    except Exception:  # noqa: BLE001
        nodes = []
    yield {"type": "start", "total": len(nodes)}
    for k, nd in enumerate(nodes):
        yield {"type": "node", "i": k + 1, "node": _public_nodes([nd])[0]}
        _time.sleep(0.05)
    yield {"type": "done", "nodes": _public_nodes(nodes), "note": "本地规则引擎 · 直播"}


# ---------------------------------------------------------------------------
# 6) templates —— 至少 6 套模板，每套 nodes >= 6，坐标合理、不重叠、在画布内
# ---------------------------------------------------------------------------
def _public_nodes(nodes):
    """对外输出口径：契约要求 node.type 一律大写（RECT/TEXT/ELLIPSE/LINE/POLYGON…）。
    内部计算与 CSS 类名（.ds-text 等）仍用小写，只在返回给调用方之前转大写。"""
    out = []
    for n in nodes or []:
        if not isinstance(n, dict):
            continue
        m = dict(n)
        m["type"] = str(n.get("type") or "rect").upper()
        kids = n.get("children")
        if isinstance(kids, list) and kids:
            m["children"] = _public_nodes(kids)
        out.append(m)
    return out


def _tpl(name, W, H, theme_key, prompt, builder):
    th = _THEMES[theme_key]
    raw = builder(W, H, th, prompt)
    nodes = [_node(n, W, H, i, True) for i, n in enumerate(raw)]
    return {"name": name, "width": W, "height": H, "nodes": _public_nodes(nodes)}


def templates() -> list:
    """返回 6+ 套可直接使用的模板（海报 / 社媒封面 / 名片 / 图表卡 / 简历头图 / 活动横幅）。"""
    try:
        out = [
            _tpl("活动海报 · 咖啡店开业", 600, 800, "coffee", "咖啡店开业", _poster_nodes),
            _tpl("科技发布会海报", 600, 800, "tech", "未来科技发布会", _poster_nodes),
            _tpl("社媒封面 · 公众号头图", 900, 383, "minimal", "简约之美", _banner_nodes),
            _tpl("社媒封面 · 活动横幅", 1200, 400, "event", "城市生活市集", _banner_nodes),
            _tpl("名片 · 极简商务", 420, 260, "minimal", "设计工作室", _card_nodes),
            _tpl("图表卡 · 季度简报", 480, 480, "finance", "季度经营简报", _card_nodes),
            _tpl("简历头图 · 求职封面", 900, 300, "education", "公开课报名中", _banner_nodes),
            _tpl("促销卡片 · 限时特惠", 480, 480, "sale", "限时特惠", _card_nodes),
        ]
        return out
    except Exception:  # noqa: BLE001
        return []


__all__ = ["ai_generate", "to_code", "palette", "auto_layout", "templates"]
