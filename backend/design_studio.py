# -*- coding: utf-8 -*-
"""设计台 Design Studio —— 后端路由（全部 /api/design/ 前缀）。

契约（主智能体统一给定，只认这一版）：
  doc  = {"id","name","width","height","background","nodes":[...],"created","updated","version"}
  node = {"id","type","name","x","y","w","h","fill","stroke","strokeWidth","radius","opacity",
          "text","fontSize","fontWeight","color","align","points":[[x,y],...],"children":[...]}
  存储 = data/design_studio/docs/{id}.json
  快照 = data/design_studio/history/{id}/{version}.json（最多 20 版）
  路由 = 全部 /api/design/ 前缀

设计要点：
  * 所有接口统一返回 {"ok": True, ...}；出错返回 {"ok": False, "error": "..."}（不 5xx）；
  * 不依赖 LLM：AI 接口都有确定性本地降级（按 prompt 哈希选模板），永远 200；
  * 写盘一律「临时文件 + os.replace」原子写；
  * 快照最多保留 20 版（超出删最旧）；
  * 节点 type 一律大写归一化：FRAME / RECT / ELLIPSE / TEXT / LINE / GROUP / IMAGE；
  * 兼容三种入参写法：裸 doc、{"doc": doc}、{"nodes": [...]}。
"""
from __future__ import annotations

import hashlib
import json
import os
import re
import time
import uuid
from xml.sax.saxutils import escape as _xml_escape

from fastapi import Body
from fastapi.responses import JSONResponse, Response

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
DATA_DIR = os.path.join(ROOT, "data", "design_studio")
DOCS_DIR = os.path.join(DATA_DIR, "docs")
HIST_DIR = os.path.join(DATA_DIR, "history")
MAX_HISTORY = 20

NODE_TYPES = ("FRAME", "RECT", "ELLIPSE", "TEXT", "LINE", "GROUP", "IMAGE")
_ALIAS = {
    "RECTANGLE": "RECT", "BOX": "RECT", "SQUARE": "RECT", "CARD": "RECT",
    "CIRCLE": "ELLIPSE", "OVAL": "ELLIPSE", "DOT": "ELLIPSE",
    "TXT": "TEXT", "LABEL": "TEXT", "TITLE": "TEXT",
    "RULE": "LINE", "DIVIDER": "LINE", "ARROW": "LINE",
    "SECTION": "FRAME", "ARTBOARD": "FRAME", "BOARD": "FRAME",
    "PIC": "IMAGE", "PICTURE": "IMAGE", "PHOTO": "IMAGE", "IMG": "IMAGE",
}


# ---------------------------------------------------------------------------
# 小工具
# ---------------------------------------------------------------------------
def _now():
    return time.strftime("%Y-%m-%d %H:%M:%S")


def _num(v, default=0.0):
    try:
        f = float(v)
    except (TypeError, ValueError):
        return float(default)
    if f != f or f in (float("inf"), float("-inf")):
        return float(default)
    return f


def _clip(v, lo, hi, default=0.0):
    f = _num(v, default)
    return max(lo, min(hi, f))


def _nid(prefix="n"):
    return prefix + uuid.uuid4().hex[:8]


def _safe_id(doc_id):
    """文档 id 只允许 [A-Za-z0-9_-]，防目录穿越。"""
    return re.sub(r"[^A-Za-z0-9_-]", "", str(doc_id or ""))[:64]


def _doc_path(doc_id):
    return os.path.join(DOCS_DIR, "%s.json" % doc_id)


def _hist_dir(doc_id):
    return os.path.join(HIST_DIR, doc_id)


def _hist_path(doc_id, ver):
    return os.path.join(_hist_dir(doc_id), "%s.json" % ver)


def _atomic_write(path, text):
    os.makedirs(os.path.dirname(path), exist_ok=True)
    tmp = path + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        f.write(text)
    os.replace(tmp, path)


def _ok(**kw):
    d = {"ok": True}
    d.update(kw)
    return d


def _err(msg, code=400):
    return JSONResponse({"ok": False, "error": str(msg)}, status_code=code)


def _node_type(t):
    raw = str(t or "RECT").strip().upper()
    s = _ALIAS.get(raw, raw)
    return s if s in NODE_TYPES else "RECT"


# ---------------------------------------------------------------------------
# 节点 / 文档 归一化
# ---------------------------------------------------------------------------
def norm_node(n, i=0):
    """按契约把节点补齐全部键（一个都不少）。"""
    n = n if isinstance(n, dict) else {}
    w = max(0.0, _clip(n.get("w", n.get("width", 120)), 0, 200000, 120))
    h = max(0.0, _clip(n.get("h", n.get("height", 48)), 0, 200000, 48))
    pts = n.get("points")
    points = []
    if isinstance(pts, list):
        for pt in pts[:200]:
            if isinstance(pt, (list, tuple)) and len(pt) >= 2:
                points.append([_num(pt[0]), _num(pt[1])])
            elif isinstance(pt, dict):
                points.append([_num(pt.get("x")), _num(pt.get("y"))])
    kids = n.get("children")
    children = [norm_node(c, j) for j, c in enumerate(kids)] if isinstance(kids, list) else []
    align = str(n.get("align") or "left").lower()
    if align not in ("left", "center", "right"):
        align = "left"
    return {
        "id": str(n.get("id") or _nid()),
        "type": _node_type(n.get("type")),
        "name": str(n.get("name") or ("节点 %d" % (i + 1))),
        "x": _num(n.get("x")),
        "y": _num(n.get("y")),
        "w": w,
        "h": h,
        "fill": str(n.get("fill") or "transparent"),
        "stroke": str(n.get("stroke") or ""),
        "strokeWidth": max(0.0, _clip(n.get("strokeWidth", 0), 0, 40, 0)),
        "radius": max(0.0, _clip(n.get("radius", 0), 0, 400, 0)),
        "opacity": _clip(n.get("opacity", 1), 0, 1, 1),
        "lineStyle": str(n.get("lineStyle") or ""),
        "dash": str(n.get("dash") or ""),
        "linecap": str(n.get("linecap") or ""),
        "linejoin": str(n.get("linejoin") or ""),
        "rough": ("" if n.get("rough") in (None, "") else max(0.0, _clip(n.get("rough"), 0, 20, 0))),
        "grad": str(n.get("grad") or ""),
        "strokeOpacity": ("" if n.get("strokeOpacity") in (None, "") else _clip(n.get("strokeOpacity"), 0, 1, 1)),
        "seed": int(_clip(n.get("seed", 7), 0, 999, 7)),
        "text": str(n.get("text") or ""),
        "fontSize": max(1.0, _clip(n.get("fontSize", 14), 1, 400, 14)),
        "fontWeight": str(n.get("fontWeight") or "normal"),
        "color": str(n.get("color") or "#1f2a24"),
        "align": align,
        "points": points,
        "children": children,
        "src": str(n.get("src") or ""),
        "hidden": bool(n.get("hidden")),
    }


def norm_doc(d, prev=None):
    d = d if isinstance(d, dict) else {}
    prev = prev if isinstance(prev, dict) else {}
    doc_id = _safe_id(d.get("id") or prev.get("id") or ("ds" + uuid.uuid4().hex[:10]))
    nodes_in = d.get("nodes")
    if not isinstance(nodes_in, list):
        nodes_in = prev.get("nodes") if isinstance(prev.get("nodes"), list) else []
    nodes = [norm_node(n, i) for i, n in enumerate(nodes_in)]
    now = _now()
    return {
        "id": doc_id,
        "name": str(d.get("name") or prev.get("name") or "未命名设计")[:80],
        "width": max(16.0, _clip(d.get("width", prev.get("width", 800)), 16, 20000, 800)),
        "height": max(16.0, _clip(d.get("height", prev.get("height", 600)), 16, 20000, 600)),
        "background": str(d.get("background") or prev.get("background") or "#ffffff"),
        "nodes": nodes,
        "created": str(prev.get("created") or now),
        "updated": now,
        "version": max(1, int(_num(d.get("version", prev.get("version", 1)), 1))),
    }


# ---------------------------------------------------------------------------
# 存取
# ---------------------------------------------------------------------------
def _load_doc(doc_id):
    doc_id = _safe_id(doc_id)
    if not doc_id:
        return None
    p = _doc_path(doc_id)
    if not os.path.exists(p):
        return None
    try:
        with open(p, encoding="utf-8") as f:
            raw = json.loads(f.read())
    except (OSError, ValueError):
        return None
    if not isinstance(raw, dict):
        return None
    raw.setdefault("id", doc_id)
    return norm_doc(raw, raw)


def _write_doc(doc):
    _atomic_write(_doc_path(doc["id"]), json.dumps(doc, ensure_ascii=False, indent=1))


def _prune_history(doc_id):
    d = _hist_dir(doc_id)
    if not os.path.isdir(d):
        return
    items = []
    for fn in os.listdir(d):
        m = re.match(r"^(\d+)\.json$", fn)
        if m:
            items.append((int(m.group(1)), fn))
    items.sort()
    excess = items[:-MAX_HISTORY] if len(items) > MAX_HISTORY else []
    for _ver, fn in excess:
        try:
            os.remove(os.path.join(d, fn))
        except OSError:  # noqa: BLE001
            pass


def _snapshot(doc):
    """写一份版本快照，返回版本号；超出 20 版删最旧。"""
    ver = int(doc.get("version") or 1)
    _atomic_write(_hist_path(doc["id"], ver), json.dumps(doc, ensure_ascii=False, indent=1))
    _prune_history(doc["id"])
    return ver


def _list_docs():
    if not os.path.isdir(DOCS_DIR):
        return []
    out = []
    for fn in os.listdir(DOCS_DIR):
        if not fn.endswith(".json"):
            continue
        try:
            with open(os.path.join(DOCS_DIR, fn), encoding="utf-8") as f:
                d = json.loads(f.read())
        except (OSError, ValueError):
            continue
        if not isinstance(d, dict):
            continue
        out.append({
            "id": str(d.get("id") or fn[:-5]),
            "name": str(d.get("name") or "未命名设计"),
            "width": _num(d.get("width"), 800),
            "height": _num(d.get("height"), 600),
            "nodes": len(d.get("nodes") or []) if isinstance(d.get("nodes"), list) else 0,
            "version": int(_num(d.get("version"), 1)),
            "created": str(d.get("created") or ""),
            "updated": str(d.get("updated") or ""),
        })
    out.sort(key=lambda x: x.get("updated") or "", reverse=True)
    return out


def _body(raw):
    """兼容裸 doc / {"doc": doc} / None。"""
    if isinstance(raw, dict):
        if isinstance(raw.get("doc"), dict):
            return raw["doc"]
        return raw
    return {}


# ---------------------------------------------------------------------------
# 1) docs：建 / 列 / 读 / 存 / 删
# ---------------------------------------------------------------------------
def design_create_doc(body: dict = Body(default=None)):
    doc = norm_doc(_body(body))
    doc["version"] = 1
    _write_doc(doc)
    _snapshot(doc)
    # 全站直播：设计台前端收到后立刻跳转到这份新文档（空白画布），再看它一笔一笔长出来
    live_pub_all({"type": "doc_created", "doc_id": doc["id"], "name": doc.get("name") or "",
                  "width": doc.get("width"), "height": doc.get("height")})
    return _ok(doc=doc, id=doc["id"], version=doc["version"])


def design_list_docs():
    docs = _list_docs()
    latest = _load_doc(docs[0]["id"]) if docs else None
    # doc：最近一次改动的文档（方便调用方一次拿到；不影响 docs 列表语义）
    return _ok(docs=docs, total=len(docs), doc=latest)


def design_get_doc(doc_id: str):
    doc = _load_doc(doc_id)
    if not doc:
        return _err("文档不存在：%s" % doc_id, 404)
    return _ok(doc=doc)


def design_save_doc(doc_id: str, body: dict = Body(default=None)):
    old = _load_doc(doc_id)
    if not old:
        return _err("文档不存在：%s" % doc_id, 404)
    b = dict(_body(body))
    b["id"] = old["id"]
    new = norm_doc(b, old)
    new["version"] = int(old.get("version") or 1) + 1
    new["created"] = old.get("created") or new["created"]
    _write_doc(new)
    _snapshot(new)
    # 整份保存也要直播：别的窗口 / AI 用 PUT 改了这份文档，正在看它的浏览器立刻刷新
    live_pub_all({"type": "doc_saved", "doc_id": new["id"], "version": new.get("version")})
    _live_pub(new["id"], {"type": "doc_saved", "doc_id": new["id"], "version": new.get("version")})
    return _ok(doc=new, id=new["id"], version=new["version"])


def design_delete_doc(doc_id: str):
    did = _safe_id(doc_id)
    p = _doc_path(did)
    if os.path.exists(p):
        try:
            os.remove(p)
        except OSError as e:
            return _err("删除失败：%s" % e, 500)
    hd = _hist_dir(did)
    if os.path.isdir(hd):
        for fn in os.listdir(hd):
            try:
                os.remove(os.path.join(hd, fn))
            except OSError:  # noqa: BLE001
                pass
        try:
            os.rmdir(hd)
        except OSError:  # noqa: BLE001
            pass
    live_pub_all({"type": "doc_deleted", "doc_id": did})
    return _ok(deleted=did)


# ---------------------------------------------------------------------------
# 2) 批量加节点
# ---------------------------------------------------------------------------
def design_batch_nodes(doc_id: str, body: dict = Body(default=None)):
    doc = _load_doc(doc_id)
    if not doc:
        return _err("文档不存在：%s" % doc_id, 404)
    b = body if isinstance(body, dict) else {}
    incoming = None
    for k in ("nodes", "items", "list"):
        if isinstance(b.get(k), list):
            incoming = b[k]
            break
    if incoming is None:
        one = b.get("node") if isinstance(b.get("node"), dict) else None
        incoming = [one] if one else []
    added = [norm_node(n, len(doc["nodes"]) + i) for i, n in enumerate(incoming)]
    doc["nodes"] = list(doc["nodes"]) + added
    # 批量加节点不改版本号（版本号只在「保存」时递增），但刷新当前版本的快照
    doc["updated"] = _now()
    _write_doc(doc)
    _snapshot(doc)
    _live_pub(doc_id, {"type": "nodes", "nodes": added})  # 直播：正在看这份文档的浏览器立刻收到
    live_pub_all({"type": "nodes", "doc_id": doc_id, "nodes": added})  # 全站频道：没开着这份文档也能自动跳过来
    return _ok(doc=doc, added=added, count=len(added), version=doc["version"])


# ---------------------------------------------------------------------------
# 3) SVG / 代码 导出
# ---------------------------------------------------------------------------
def _esc(t):
    return _xml_escape(str(t if t is not None else ""), {'"': "&quot;"})


def _paint(v, default="none"):
    s = str(v or "").strip()
    if not s or s in ("transparent", "none"):
        return "none"
    if re.match(r"^#[0-9a-fA-F]{3,8}$", s):
        return s
    if re.match(r"^(rgb|rgba|hsl|hsla)\(", s):
        return s
    if re.match(r"^[a-zA-Z]+$", s):
        return s
    return default


def _node_svg(n, pad=""):
    t = n.get("type")
    x, y, w, h = n.get("x", 0), n.get("y", 0), n.get("w", 0), n.get("h", 0)
    op = n.get("opacity", 1)
    opa = "" if abs(op - 1) < 1e-6 else (' opacity="%.3f"' % op)
    fill = _paint(n.get("fill"), "none")
    stroke = _paint(n.get("stroke"), "none")
    sw = n.get("strokeWidth") or 0
    sattr = "" if stroke == "none" else (' stroke="%s" stroke-width="%s"' % (stroke, sw))
    out = []
    if t in ("RECT", "FRAME"):
        rx = n.get("radius") or 0
        out.append('%s<rect x="%s" y="%s" width="%s" height="%s" rx="%s" fill="%s"%s%s/>'
                   % (pad, x, y, w, h, rx, fill, sattr, opa))
    elif t == "ELLIPSE":
        out.append('%s<ellipse cx="%s" cy="%s" rx="%s" ry="%s" fill="%s"%s%s/>'
                   % (pad, x + w / 2.0, y + h / 2.0, w / 2.0, h / 2.0, fill, sattr, opa))
    elif t == "TEXT":
        fs = n.get("fontSize") or 14
        fw = n.get("fontWeight") or "normal"
        anchor = {"center": "middle", "right": "end"}.get(n.get("align") or "left", "start")
        tx = x if anchor == "start" else (x + w / 2.0 if anchor == "middle" else x + w)
        ty = y + h / 2.0 + fs * 0.35
        color = _paint(n.get("color"), "#1f2a24")
        out.append('%s<text x="%s" y="%s" font-size="%s" font-weight="%s" fill="%s" '
                   'text-anchor="%s" font-family="Segoe UI, Microsoft YaHei, sans-serif"%s>%s</text>'
                   % (pad, tx, ty, fs, _esc(fw), color, anchor, opa, _esc(n.get("text") or "")))
    elif t == "LINE":
        pts = n.get("points") or []
        if not pts:
            pts = [[x, y], [x + w, y + h]]
        pstr = " ".join("%s,%s" % (p[0], p[1]) for p in pts if isinstance(p, (list, tuple)) and len(p) >= 2)
        # 线型预设（与前端 LINE_PRESETS 同口径）：dash, cap, rough, alpha, wmul
        _lp = {"solid": ("", "round", 0, 1.0, 1.0), "pencil": ("", "round", 2.2, 0.8, 0.9),
               "ink": ("", "round", 0.7, 1.0, 1.0), "brush": ("", "round", 1.6, 0.95, 1.7),
               "chalk": ("7 3", "round", 3.0, 0.78, 1.0), "marker": ("", "square", 0, 0.45, 2.4),
               "dash": ("10 6", "butt", 0, 1.0, 1.0), "dot": ("1 7", "round", 0, 1.0, 1.0),
               "dashdot": ("12 5 2 5", "butt", 0, 1.0, 1.0)}
        _p = _lp.get(str(n.get("lineStyle") or "solid"), _lp["solid"])

        def _f(v, d):
            try:
                return float(v) if v not in (None, "") else d
            except Exception:
                return d

        _sw = max(0.5, _f(n.get("strokeWidth"), 2) * _p[4])
        _dash = n.get("dash") if n.get("dash") not in (None, "") else _p[0]
        _cap = n.get("linecap") or _p[1]
        _join = n.get("linejoin") or "round"
        _alpha = _p[3] * (_f(n.get("strokeOpacity"), 1) if n.get("strokeOpacity") is not None else 1)
        _rough = _f(n.get("rough"), 0) if n.get("rough") not in (None, "") else _p[2]
        _stroke = stroke if stroke != "none" else "#2E7D5B"
        _uid = "l" + re.sub(r"[^A-Za-z0-9]", "", str(n.get("id") or ""))
        _defs = ""
        _bxs = [float(q[0]) for q in pts if isinstance(q, (list, tuple)) and len(q) >= 2] or [x]
        _bys = [float(q[1]) for q in pts if isinstance(q, (list, tuple)) and len(q) >= 2] or [y]
        _g = [s.strip() for s in str(n.get("grad") or "").split(",") if s.strip()]
        if len(_g) >= 2:
            _defs += ('<linearGradient id="%sg" gradientUnits="userSpaceOnUse" x1="%s" y1="%s" x2="%s" y2="%s">'
                      '<stop offset="0" stop-color="%s"/><stop offset="1" stop-color="%s"/></linearGradient>'
                      % (_uid, min(_bxs), min(_bys), max(_bxs), max(_bys), _esc(_g[0]), _esc(_g[1])))
            _stroke = "url(#%sg)" % _uid
        _flt = ""
        if _rough > 0:
            _bx = [float(q[0]) for q in pts if isinstance(q, (list, tuple)) and len(q) >= 2] or [x]
            _by = [float(q[1]) for q in pts if isinstance(q, (list, tuple)) and len(q) >= 2] or [y]
            _bw = max(1.0, max(_bx) - min(_bx)) + 28
            _bh = max(1.0, max(_by) - min(_by)) + 28
            _defs += ('<filter id="%sf" filterUnits="userSpaceOnUse" x="%s" y="%s" width="%s" height="%s">'
                      '<feTurbulence type="fractalNoise" baseFrequency="0.035" numOctaves="2" seed="%s" result="t"/>'
                      '<feDisplacementMap in="SourceGraphic" in2="t" scale="%s" xChannelSelector="R" yChannelSelector="G"/></filter>'
                      % (_uid, min(_bx) - 14, min(_by) - 14, _bw, _bh, int(_f(n.get("seed"), 7)), _rough))
            _flt = ' filter="url(#%sf)"' % _uid
        _a = (' fill="none" stroke="%s" stroke-width="%s" stroke-linecap="%s" stroke-linejoin="%s"'
              % (_stroke, _sw, _cap, _join))
        if _dash:
            _a += ' stroke-dasharray="%s"' % _esc(_dash)
        if _alpha < 0.999:
            _a += ' stroke-opacity="%.2f"' % _alpha
        _a += _flt
        if _defs:
            out.append('%s<defs>%s</defs>' % (pad, _defs))
        out.append('%s<polyline points="%s"%s%s/>' % (pad, pstr, _a, opa))
    elif t == "IMAGE":
        out.append('%s<rect x="%s" y="%s" width="%s" height="%s" fill="%s"%s%s/>'
                   % (pad, x, y, w, h, fill if fill != "none" else "#eef2ef", sattr, opa))
        if n.get("src"):
            out.append('%s<image x="%s" y="%s" width="%s" height="%s" href="%s" '
                       'preserveAspectRatio="xMidYMid slice"/>'
                       % (pad, x, y, w, h, _esc(n.get("src"))))
    elif t == "GROUP":
        if fill != "none" or stroke != "none":
            out.append('%s<rect x="%s" y="%s" width="%s" height="%s" fill="%s"%s%s/>'
                       % (pad, x, y, w, h, fill, sattr, opa))
        for c in (n.get("children") or []):
            out.append(_node_svg(c, pad + "  "))
    else:
        out.append('%s<rect x="%s" y="%s" width="%s" height="%s" fill="%s"%s%s/>'
                   % (pad, x, y, w, h, fill, sattr, opa))
    return "\n".join(out)


def build_svg(doc):
    w = int(_num(doc.get("width"), 800))
    h = int(_num(doc.get("height"), 600))
    bg = _paint(doc.get("background"), "#ffffff")
    lines = [
        '<svg xmlns="http://www.w3.org/2000/svg" width="%d" height="%d" viewBox="0 0 %d %d" '
        'data-design-studio="1">' % (w, h, w, h),
        "  <title>%s</title>" % _esc(doc.get("name") or "设计稿"),
        '  <rect x="0" y="0" width="%d" height="%d" fill="%s"/>' % (w, h, bg),
    ]
    for n in (doc.get("nodes") or []):
        lines.append(_node_svg(n, "  "))
    lines.append("</svg>")
    return "\n".join(lines)


def design_export_svg(doc_id: str):
    doc = _load_doc(doc_id)
    if not doc:
        return _err("文档不存在：%s" % doc_id, 404)
    return Response(content=build_svg(doc).encode("utf-8"), media_type="image/svg+xml; charset=utf-8")


def _code_for_doc(doc):
    """doc → (html, css, source)。优先 design_ai.to_code（带超时），失败走本地 doc_to_code。"""
    if _ai_timeout() > 0:
        _code = _ai_call("to_code", (doc,), timeout=min(_ai_timeout(), 0.8))
        if isinstance(_code, dict) and isinstance(_code.get("html"), str) and len(_code["html"]) > 20:
            _css = _code.get("css") if isinstance(_code.get("css"), str) else ""
            return _code["html"], _css, "design-ai"
    h, c = doc_to_code(doc)
    return h, c, "local"


def design_export_code(doc_id: str):
    doc = _load_doc(doc_id)
    if not doc:
        return _err("文档不存在：%s" % doc_id, 404)
    html, css, _src = _code_for_doc(doc)
    return _ok(html=html, css=css, source=_src)


# ---------------------------------------------------------------------------
# 4) 版本历史 / 回滚
# ---------------------------------------------------------------------------
def design_history(doc_id: str):
    did = _safe_id(doc_id)
    doc = _load_doc(did)
    if not doc:
        return _err("文档不存在：%s" % doc_id, 404)
    d = _hist_dir(did)
    items = []
    if os.path.isdir(d):
        for fn in os.listdir(d):
            m = re.match(r"^(\d+)\.json$", fn)
            if not m:
                continue
            ver = int(m.group(1))
            meta = {"version": ver, "created": "", "name": "", "nodes": 0, "label": "v%d" % ver}
            try:
                with open(os.path.join(d, fn), encoding="utf-8") as f:
                    snap = json.loads(f.read())
                if isinstance(snap, dict):
                    meta["created"] = str(snap.get("updated") or snap.get("created") or "")
                    meta["name"] = str(snap.get("name") or "")
                    meta["nodes"] = len(snap.get("nodes") or [])
                    meta["label"] = "v%d · %s" % (ver, meta["name"] or "未命名")
            except (OSError, ValueError):
                meta["broken"] = True
            items.append(meta)
    items.sort(key=lambda x: x["version"], reverse=True)
    return _ok(history=items, versions=[x["version"] for x in items],
               current=doc.get("version"), doc_id=did)


def design_rollback(doc_id: str, body: dict = Body(default=None)):
    did = _safe_id(doc_id)
    doc = _load_doc(did)
    if not doc:
        return _err("文档不存在：%s" % doc_id, 404)
    b = body if isinstance(body, dict) else {}
    try:
        ver = int(b.get("version", b.get("ver", b.get("v"))))
    except (TypeError, ValueError):
        return _err("version 参数缺失或非法")
    p = _hist_path(did, ver)
    if not os.path.exists(p):
        return _err("版本不存在：v%d" % ver, 404)
    try:
        with open(p, encoding="utf-8") as f:
            snap = json.loads(f.read())
    except (OSError, ValueError) as e:
        return _err("快照损坏：%s" % e, 500)
    if not isinstance(snap, dict):
        return _err("快照格式不对", 500)
    cur_ver = int(doc.get("version") or 1)
    restored = norm_doc(snap, doc)
    restored["id"] = did
    restored["version"] = cur_ver + 1
    restored["updated"] = _now()
    restored["created"] = doc.get("created") or restored.get("created") or _now()
    _write_doc(restored)
    _snapshot(restored)
    return _ok(doc=restored, version=restored["version"], rolled_back_to=ver)


# ---------------------------------------------------------------------------
# 5) AI：生成 / 配色 / 自动布局 / 转代码 / 模板
# ---------------------------------------------------------------------------
_PALETTES = [
    ("翠竹晨雾", ["#2E7D5B", "#EAF3EE", "#F7FAF8", "#1F2A24", "#8FBFA6"]),
    ("浅盐海岸", ["#3C6E8F", "#EAF1F6", "#F8FBFC", "#1F2A2E", "#9BB8CC"]),
    ("暖沙米白", ["#8C6A3F", "#F5EFE5", "#FBF8F2", "#2B2620", "#D5C3A5"]),
    ("灰紫薄暮", ["#6B5B8E", "#EFECF6", "#FAF9FC", "#221F2B", "#B3A8CC"]),
    ("松烟墨绿", ["#25443B", "#E6EFEA", "#F6FAF8", "#16211D", "#7FA695"]),
    ("雾石青灰", ["#47606B", "#E9EFF1", "#F7FAFB", "#1B2429", "#9FB3BC"]),
]


def _seed(text):
    return int(hashlib.md5(str(text or "").encode("utf-8")).hexdigest()[:8], 16)


def _pick_palette(prompt):
    return _PALETTES[_seed(prompt) % len(_PALETTES)]


# ---------------------------------------------------------------------------
# 4.5) design_ai 桥接：超时 + 结果缓存 + 自动降级
#   DESIGN_AI_TIMEOUT(秒，默认 1.5)：>0 启用桥接；<=0 全部走本文件内的本地实现
#   任何异常 / 超时 都静默降级到本地实现，接口永远 200 不崩
# ---------------------------------------------------------------------------
import threading as _threading

AI_BRIDGE_DEFAULT_TIMEOUT = 1.5
_AI_LOCK = _threading.RLock()
_AI_CACHE = {}
_AI_PENDING = {}


def _ai_timeout():
    raw = os.environ.get("DESIGN_AI_TIMEOUT", "")
    try:
        return float(raw) if str(raw).strip() != "" else AI_BRIDGE_DEFAULT_TIMEOUT
    except Exception:
        return AI_BRIDGE_DEFAULT_TIMEOUT


def _design_ai():
    """惰性导入 backend/design_ai.py（缺失 / 报错返回 None，绝不抛出）。"""
    mod = None
    try:
        from . import design_ai as _m  # type: ignore
        mod = _m
    except Exception:
        # 包内相对导入失败（测试脚本以脚本方式加载时）→ 退回顶层模块名再试一次
        try:
            import importlib
            mod = importlib.import_module("design_ai")
        except Exception:
            mod = None
    return mod


def _ai_key(fn_name, args):
    try:
        return (fn_name, json.dumps(args, ensure_ascii=False, sort_keys=True, default=str))
    except Exception:
        return None


def _ai_call(fn_name, args, timeout=None):
    """在 timeout 秒内调用 design_ai.<fn_name>(*args)。
    * 超时 / 异常 / 模块缺失 → 返回 None（调用方走本地降级）；
    * 超时的调用留在后台线程继续跑，跑完后结果进缓存，下次同参数直接命中。
    """
    if timeout is None:
        timeout = _ai_timeout()
    if timeout <= 0:
        return None
    mod = _design_ai()
    if mod is None:
        return None
    fn = getattr(mod, fn_name, None)
    if not callable(fn):
        return None
    key = _ai_key(fn_name, args)
    if key is None:
        return None
    with _AI_LOCK:
        if key in _AI_CACHE:
            return _AI_CACHE[key]
        box = _AI_PENDING.get(key)
        if box is None:
            box = {"ev": _threading.Event(), "v": None}

            def _run(_fn=fn, _args=args, _box=box):
                try:
                    _box["v"] = _fn(*_args)
                except Exception:
                    _box["v"] = None
                finally:
                    _box["ev"].set()

            if len(_AI_PENDING) > 64:
                _AI_PENDING.clear()
            _threading.Thread(target=_run, name="design-ai-" + str(fn_name), daemon=True).start()
            _AI_PENDING[key] = box
    if not box["ev"].wait(timeout):
        return None
    with _AI_LOCK:
        _AI_PENDING.pop(key, None)
        val = box.get("v")
        if val is not None:
            if len(_AI_CACHE) >= 64:
                _AI_CACHE.clear()
            _AI_CACHE[key] = val
        return val


def _hex5(res):
    """从 design_ai 的返回里取 5 个合法 #RRGGBB；不合法返回 None。"""
    cols = None
    if isinstance(res, dict):
        cols = res.get("colors") or res.get("palette")
    elif isinstance(res, (list, tuple)):
        cols = res
    if not isinstance(cols, (list, tuple)) or len(cols) != 5:
        return None
    out = []
    for c in cols:
        t = str(c or "").strip()
        if not re.match(r"^#[0-9A-Fa-f]{6}$", t):
            return None
        out.append(t.upper())
    return out


def ai_palette(body: dict = Body(default=None)):
    b = body if isinstance(body, dict) else {}
    prompt = b.get("prompt") or b.get("text") or b.get("q") or ""
    name, cols = _pick_palette(prompt)
    src = "local"
    if _ai_timeout() > 0:
        doc = b.get("doc") if isinstance(b.get("doc"), dict) else None
        if doc is None and isinstance(b.get("nodes"), list):
            doc = {"nodes": b.get("nodes")}
        if doc is None and isinstance(b.get("colors"), list):
            doc = {"palette": b.get("colors")}
        if doc:
            d = dict(doc)
            if not d.get("background"):
                d["background"] = cols[0]
            got = _hex5(_ai_call("palette", (d,), timeout=min(_ai_timeout(), 0.8)))
            if got:
                cols, src = got, "design-ai"
    return _ok(colors=list(cols), palette=list(cols), name=name, prompt=prompt, source=src)


def _short_title(prompt, n=12):
    s = re.sub(r"\s+", " ", str(prompt or "").strip())
    return (s[:n] + "…") if len(s) > n else (s or "未命名主题")


def ai_generate(body: dict = Body(default=None)):
    """按 prompt 生成一套可用版式（确定性降级：无 LLM 也能出稿，永远 200）。"""
    b = body if isinstance(body, dict) else {}
    prompt = str(b.get("prompt") or b.get("text") or b.get("q") or "设计稿")
    W = int(_clip(b.get("width", b.get("w", 800)), 200, 4000, 800))
    H = int(_clip(b.get("height", b.get("h", 600)), 200, 4000, 600))
    # ① 先试 design_ai（带超时；超时/不可用自动降级到下方本地规则引擎）
    if not b.get("_local") and _ai_timeout() > 0:
        _ai_gen = _ai_call("ai_generate", (prompt, W, H))
        if isinstance(_ai_gen, dict) and isinstance(_ai_gen.get("nodes"), list) and _ai_gen["nodes"]:
            _n, _c = _pick_palette(prompt)
            return _ok(
                nodes=[norm_node(n, i) for i, n in enumerate(_ai_gen["nodes"])],
                title=_short_title(prompt, 10), palette=list(_c),
                width=W, height=H, source="design-ai",
                note=str(_ai_gen.get("note") or "design_ai")[:120],
            )
    name, cols = _pick_palette(prompt)
    accent, soft, paper, ink, mid = cols
    title = _short_title(prompt, 10)
    variant = _seed(prompt) % 3
    m = int(round(W * 0.08))
    nodes = [
        {"type": "RECT", "name": "画布底", "x": 0, "y": 0, "w": W, "h": H, "fill": paper, "radius": 0},
        {"type": "RECT", "name": "色带", "x": 0, "y": 0, "w": W, "h": round(H * 0.10), "fill": accent, "radius": 0},
        {"type": "TEXT", "name": "栏目名", "x": m, "y": round(H * 0.028), "w": W - 2 * m, "h": round(H * 0.055),
         "text": "DESIGN · " + name, "fontSize": max(12, round(H * 0.026)), "color": paper},
        {"type": "TEXT", "name": "主标题", "x": m, "y": round(H * 0.20), "w": W - 2 * m, "h": round(H * 0.14),
         "text": title, "fontSize": max(24, round(H * 0.085)), "fontWeight": "700", "color": ink},
        {"type": "TEXT", "name": "副标题", "x": m, "y": round(H * 0.35), "w": W - 2 * m, "h": round(H * 0.08),
         "text": "以 %s 为主色的清爽版式 · 一键可改" % name, "fontSize": max(12, round(H * 0.03)), "color": mid},
        {"type": "RECT", "name": "主卡片", "x": m, "y": round(H * 0.47), "w": round(W * 0.56), "h": round(H * 0.32),
         "fill": soft, "stroke": accent, "strokeWidth": 1.5, "radius": 12},
        {"type": "ELLIPSE", "name": "装饰圆", "x": round(W * 0.70), "y": round(H * 0.49), "w": round(W * 0.20),
         "h": round(W * 0.20), "fill": accent, "opacity": 0.85},
        {"type": "RECT", "name": "按钮底", "x": m, "y": round(H * 0.83), "w": round(W * 0.34), "h": round(H * 0.085),
         "fill": accent, "radius": 8},
        {"type": "TEXT", "name": "按钮字", "x": m, "y": round(H * 0.845), "w": round(W * 0.34), "h": round(H * 0.05),
         "text": "立即了解 →", "fontSize": max(13, round(H * 0.032)), "color": paper, "align": "center"},
    ]
    if variant == 1:
        ly = round(H * 0.44)
        nodes.append({"type": "LINE", "name": "分隔线", "x": m, "y": ly, "w": W - 2 * m, "h": 0,
                      "stroke": mid, "strokeWidth": 1, "points": [[m, ly], [W - m, ly]]})
    elif variant == 2:
        nodes.append({"type": "RECT", "name": "标签底", "x": round(W * 0.62), "y": round(H * 0.21),
                      "w": round(W * 0.30), "h": round(H * 0.10), "fill": accent, "radius": 999, "opacity": 0.9})
        nodes.append({"type": "TEXT", "name": "标签字", "x": round(W * 0.62), "y": round(H * 0.225),
                      "w": round(W * 0.30), "h": round(H * 0.07), "text": name,
                      "fontSize": max(13, round(H * 0.03)), "color": paper, "align": "center"})
    _note = "本地规则引擎生成"
    _pending = False
    if not b.get("_local") and _ai_timeout() > 0:
        try:
            with _AI_LOCK:
                _pending = any(isinstance(k, tuple) and k and k[0] == "ai_generate" for k in _AI_PENDING.keys())
        except Exception:
            _pending = False
        if _pending:
            _note = "本地规则引擎已出稿；AI 正在后台生成，稍后再点一次「AI 生成」即可拿到 AI 稿（命中缓存，秒回）"
    return _ok(nodes=[norm_node(n, i) for i, n in enumerate(nodes)], title=title, palette=cols,
               width=W, height=H, source="local-fallback", note=_note, ai_pending=_pending)


def _sse_line(obj) -> str:
    """SSE 一行：data: {json}\n\n"""
    return "data: " + json.dumps(obj, ensure_ascii=False) + "\n\n"


def ai_generate_stream(body: dict = Body(default=None)):
    """直播式生成（SSE）：边生成边吐节点，前端收到一个就画一个（2026-12-26 用户要求）。

    事件：{"type":"start","total":N} / {"type":"node","i":k,"node":{...}} / {"type":"done","nodes":[...]}
    """
    from fastapi.responses import StreamingResponse
    b = body if isinstance(body, dict) else {}
    prompt = str(b.get("prompt") or b.get("text") or b.get("q") or "设计稿")
    W = int(_clip(b.get("width", b.get("w", 800)), 200, 4000, 800))
    H = int(_clip(b.get("height", b.get("h", 600)), 200, 4000, 600))

    def gen():
        try:
            try:
                from . import design_ai as _dai
            except Exception:  # noqa: BLE001
                import design_ai as _dai  # type: ignore
            for ev in _dai.ai_generate_stream(prompt, W, H):
                yield _sse_line(ev)
        except Exception as e:  # noqa: BLE001
            yield _sse_line({"type": "error", "error": str(e)[:200]})

    return StreamingResponse(gen(), media_type="text/event-stream",
                             headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"})


def ai_auto_layout(body: dict = Body(default=None)):
    """自动布局：竖向堆叠 / 网格排布（保留名字与样式，只改 x/y）。"""
    b = body if isinstance(body, dict) else {}
    raw_nodes = b.get("nodes")
    if not isinstance(raw_nodes, list):
        doc = _body(b)
        raw_nodes = doc.get("nodes") if isinstance(doc.get("nodes"), list) else []
    nodes = [norm_node(n, i) for i, n in enumerate(raw_nodes)]
    if not nodes:
        return _ok(nodes=[], count=0, source="local")
    # ① 先试 design_ai.auto_layout（网格对齐 / 等距分布；失败自动走本地堆叠）
    if _ai_timeout() > 0:
        _lay = _ai_call("auto_layout", ({"width": int(_clip(b.get("width", 800), 200, 4000, 800)),
                                         "height": int(_clip(b.get("height", 600), 200, 4000, 600)),
                                         "background": str(b.get("background") or "#ffffff"),
                                         "nodes": nodes},),
                        timeout=min(_ai_timeout(), 0.8))
        if isinstance(_lay, dict) and isinstance(_lay.get("nodes"), list) and len(_lay["nodes"]) == len(nodes):
            _out = [norm_node(n, i) for i, n in enumerate(_lay["nodes"])]
            return _ok(nodes=_out, mode="ai-grid", count=len(_out), source="design-ai")
    mode = str(b.get("mode") or "column").lower()
    gap = _clip(b.get("gap", 16), 0, 400, 16)
    pad = _clip(b.get("padding", 24), 0, 800, 24)
    if mode in ("grid", "row"):
        cols = max(1, int(_clip(b.get("cols", 3), 1, 12, 3)))
        col_w = max((n["w"] for n in nodes), default=100)
        row_h = max((n["h"] for n in nodes), default=50)
        for i, n in enumerate(nodes):
            r, c = divmod(i, cols)
            n["x"] = pad + c * (col_w + gap)
            n["y"] = pad + r * (row_h + gap)
    else:
        y = pad
        for n in nodes:
            n["x"] = pad
            n["y"] = y
            y += n["h"] + gap
    return _ok(nodes=nodes, mode=mode, count=len(nodes), source="local")


def _css_paint(v, default="transparent"):
    s = str(v or "").strip()
    return default if (not s or s == "none") else s


def doc_to_code(doc):
    """把 doc 转成一段可直接打开的 HTML + CSS（绝对定位 div）。"""
    doc = doc if isinstance(doc, dict) else {}
    W = int(_num(doc.get("width"), 800))
    H = int(_num(doc.get("height"), 600))
    bg = _css_paint(doc.get("background"), "#ffffff")
    name = str(doc.get("name") or "设计稿")
    css = [
        "*{box-sizing:border-box;margin:0;padding:0}",
        "body{background:#f3f6f4;font-family:'Segoe UI','Microsoft YaHei',system-ui,sans-serif;padding:24px}",
        ".ds-page{position:relative;width:%dpx;height:%dpx;background:%s;overflow:hidden;"
        "border-radius:10px;box-shadow:0 6px 24px rgba(31,42,36,.10);margin:0 auto}" % (W, H, bg),
        ".ds-node{position:absolute}",
        ".ds-text{display:flex;align-items:center;white-space:pre-wrap;line-height:1.3}",
    ]
    html = ['<!doctype html>', '<html lang="zh-CN">', "<head>", '<meta charset="utf-8">',
            "<title>%s</title>" % _esc(name), "<style>", "\n".join(css), "</style>", "</head>", "<body>",
            '<div class="ds-page" data-design-studio="1">']
    for i, n in enumerate(doc.get("nodes") or []):
        n = norm_node(n, i)
        x, y, w, h = n["x"], n["y"], n["w"], n["h"]
        pos = "left:%spx;top:%spx;width:%spx;height:%spx;opacity:%s" % (
            _num(x), _num(y), _num(w), _num(h), _num(n.get("opacity"), 1))
        fill = _css_paint(n.get("fill"), "transparent")
        stroke = _css_paint(n.get("stroke"), "transparent")
        sw = n.get("strokeWidth") or 0
        if n["type"] in ("RECT", "FRAME", "IMAGE"):
            style = "%s;background:%s;border-radius:%spx;border:%spx solid %s" % (
                pos, fill, _num(n.get("radius")), _num(sw), stroke)
            if n["type"] == "IMAGE" and n.get("src"):
                style += ";background-image:url('%s');background-size:cover;background-position:center" % n["src"].replace("'", "%27")
            html.append('  <div class="ds-node ds-%s" style="%s"></div>' % (n["type"].lower(), style))
        elif n["type"] == "ELLIPSE":
            style = "%s;background:%s;border-radius:50%%;border:%spx solid %s" % (pos, fill, _num(sw), stroke)
            html.append('  <div class="ds-node ds-ellipse" style="%s"></div>' % style)
        elif n["type"] == "TEXT":
            align = {"center": "center", "right": "flex-end"}.get(n.get("align") or "left", "flex-start")
            style = ("%s;color:%s;font-size:%spx;font-weight:%s;justify-content:%s;text-align:%s" % (
                pos, _css_paint(n.get("color"), "#1f2a24"), _num(n.get("fontSize"), 14),
                n.get("fontWeight") or "normal", align, n.get("align") or "left"))
            html.append('  <div class="ds-node ds-text" style="%s">%s</div>' % (style, _esc(n.get("text") or "")))
        elif n["type"] == "LINE":
            style = "%s;background:%s;height:1px" % (pos, stroke if stroke != "transparent" else "#2E7D5B")
            html.append('  <div class="ds-node ds-line" style="%s"></div>' % style)
        else:
            style = "%s;background:%s;border-radius:%spx" % (pos, fill, _num(n.get("radius")))
            html.append('  <div class="ds-node ds-%s" style="%s"></div>' % (n["type"].lower(), style))
    html += ["</div>", "</body>", "</html>"]
    return "\n".join(html), "\n".join(css)


def ai_to_code(body: dict = Body(default=None)):
    b = body if isinstance(body, dict) else {}
    doc = _body(b)
    if not doc.get("nodes") and isinstance(b.get("nodes"), list):
        doc = dict(b)
    html, css, _src = _code_for_doc(doc)
    return _ok(html=html, css=css, source=_src)


# ---------------------------------------------------------------------------
# 6) 模板库 / 概览
# ---------------------------------------------------------------------------
_TEMPLATES = [
    {"id": "tpl_poster_event", "name": "活动海报", "category": "海报", "width": 600, "height": 800,
     "desc": "竖向海报：标题 + 时间地点 + 按钮，适合开业 / 讲座 / 市集。",
     "prompt": "咖啡店开业海报"},
    {"id": "tpl_cover_wechat", "name": "公众号头图", "category": "封面", "width": 900, "height": 383,
     "desc": "横向封面：大标题 + 副标题 + 装饰色块。", "prompt": "公众号头图 清爽"},
    {"id": "tpl_card_pricing", "name": "价格卡片", "category": "卡片", "width": 420, "height": 560,
     "desc": "单栏卡片：标题、三条卖点、底部按钮。", "prompt": "会员价格卡片"},
    {"id": "tpl_slide_title", "name": "幻灯片封面", "category": "演示", "width": 960, "height": 540,
     "desc": "16:9 封面：主标题 + 副标题 + 页脚署名。", "prompt": "季度复盘 幻灯片封面"},
    {"id": "tpl_resume_head", "name": "简历抬头", "category": "文档", "width": 800, "height": 260,
     "desc": "姓名 + 职位 + 联系方式，一行排版。", "prompt": "产品经理 简历抬头"},
    {"id": "tpl_promo_banner", "name": "促销 Banner", "category": "横幅", "width": 1000, "height": 300,
     "desc": "横幅：主标题 + 行动按钮 + 装饰圆。", "prompt": "限时促销 Banner"},
]


def design_templates():
    """模板库：优先 design_ai.templates()（8 套、每套 9~12 个节点），失败走本地 _TEMPLATES。"""
    out = []
    src = "local"
    if _ai_timeout() > 0:
        _tpls = _ai_call("templates", (), timeout=min(_ai_timeout(), 1.0))
        if isinstance(_tpls, list) and len(_tpls) >= 6:
            for i, t in enumerate(_tpls):
                if not isinstance(t, dict) or not isinstance(t.get("nodes"), list):
                    continue
                nm = str(t.get("name") or ("模板 %d" % (i + 1)))
                meta = _TEMPLATES[i % len(_TEMPLATES)] if _TEMPLATES else {}
                nodes = [norm_node(n, j) for j, n in enumerate(t["nodes"])]
                pal = []
                for n in nodes:
                    c = str(n.get("fill") or "")
                    if re.match(r"^#[0-9A-Fa-f]{6}$", c) and c not in pal:
                        pal.append(c)
                    if len(pal) >= 5:
                        break
                cat = ("海报" if "海报" in nm else "名片" if "名片" in nm else "图表" if "图表" in nm else
                       "横幅" if "横幅" in nm else "封面" if "封面" in nm else
                       "卡片" if "卡片" in nm else
                       "简历" if "简历" in nm else (meta.get("category") or "卡片"))
                out.append({
                    "id": "tpl_ai_%02d" % (i + 1),
                    "name": nm,
                    "category": cat,
                    "width": int(_clip(t.get("width", 800), 100, 4000, 800)),
                    "height": int(_clip(t.get("height", 600), 100, 4000, 600)),
                    "desc": str(t.get("desc") or ("design_ai 模板：%s（%d 个节点）" % (nm, len(nodes)))),
                    "prompt": str(t.get("prompt") or nm),
                    "nodes": nodes,
                    "palette": pal,
                })
            if out:
                src = "design-ai"
    if not out:
        for t in _TEMPLATES:
            item = dict(t)
            gen = ai_generate({"prompt": t.get("prompt") or t["name"], "width": t["width"],
                               "height": t["height"], "_local": 1})
            item["nodes"] = gen.get("nodes") or []
            item["palette"] = gen.get("palette") or []
            out.append(item)
    return _ok(templates=out, count=len(out), source=src)


# ---------------------------------------------------------------------------
# 6.5) 实时直播通道（2026-12-26 用户要求：一笔一笔直播勾勒，不是一上来就是成品）
#   · 任何写入（批量加节点 / 直播落笔）→ _live_pub → 正在看这份文档的浏览器立刻收到
#   · GET  /api/design/docs/{doc_id}/live   （SSE，text/event-stream）
#   · POST /api/design/docs/{doc_id}/draw   {"nodes":[...], "pace":0.06} 服务端按节奏逐笔落盘并广播
# ---------------------------------------------------------------------------
import queue as _queue
import threading as _threading

_LIVE_SUBS = {}
_LIVE_ALL = []          # 全站直播订阅：新建文档 / 任意文档落笔都推 → 设计台自动跳转并直播
_LIVE_LOCK = _threading.Lock()
_DRAW_LOCK = _threading.Lock()


def live_pub_all(ev):
    """把事件推给所有全站订阅者（没有订阅者就静默跳过）。"""
    with _LIVE_LOCK:
        subs = list(_LIVE_ALL)
    for q in subs:
        try:
            q.put_nowait(ev)
        except _queue.Full:
            continue


def _live_pub(doc_id, ev):
    """把事件推给所有订阅该文档的 SSE 队列（没有订阅者就静默跳过）。"""
    with _LIVE_LOCK:
        subs = list(_LIVE_SUBS.get(str(doc_id), []))
    for q in subs:
        try:
            q.put_nowait(ev)
        except _queue.Full:
            continue  # 订阅者队列满了就丢这一条，不拖累其他订阅者


def design_live_stream(doc_id: str):
    """SSE：订阅一份文档的实时落笔事件。事件 {"type":"nodes","nodes":[...]}。"""
    from fastapi.responses import StreamingResponse

    def gen():
        q = _queue.Queue(maxsize=1000)
        with _LIVE_LOCK:
            _LIVE_SUBS.setdefault(str(doc_id), []).append(q)
        try:
            yield _sse_line({"type": "hello", "doc": doc_id})
            while True:
                try:
                    ev = q.get(timeout=12)
                    yield _sse_line(ev)
                except _queue.Empty:
                    yield ": ping\n\n"
        finally:
            with _LIVE_LOCK:
                lst = _LIVE_SUBS.get(str(doc_id), [])
                if q in lst:
                    lst.remove(q)

    return StreamingResponse(gen(), media_type="text/event-stream",
                             headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"})


def design_live_all():
    """SSE（全站频道）：新建文档 / 任意文档落笔 / 文档被替换 都推给设计台前端。

    事件：{"type":"doc_created","doc_id":..,"name":..,"width":..,"height":..}
          {"type":"nodes","doc_id":..,"nodes":[...]}
          {"type":"doc_saved","doc_id":..,"version":..}
          {"type":"doc_deleted","doc_id":..}
    """
    from fastapi.responses import StreamingResponse

    def gen():
        q = _queue.Queue(maxsize=2000)
        with _LIVE_LOCK:
            _LIVE_ALL.append(q)
        try:
            yield _sse_line({"type": "hello", "scope": "all"})
            while True:
                try:
                    ev = q.get(timeout=12)
                    yield _sse_line(ev)
                except _queue.Empty:
                    yield ": ping\n\n"
        finally:
            with _LIVE_LOCK:
                if q in _LIVE_ALL:
                    _LIVE_ALL.remove(q)

    return StreamingResponse(gen(), media_type="text/event-stream",
                             headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"})


def design_draw_live(doc_id: str, body: dict = Body(default=None)):
    """直播落笔：一次调用给全部节点，服务端按 pace 秒/笔逐笔写入并广播（前端就一笔一笔画出来）。"""
    doc = _load_doc(doc_id)
    if not doc:
        return _err("文档不存在：%s" % doc_id, 404)
    b = body if isinstance(body, dict) else {}
    incoming = None
    for k in ("nodes", "items", "list"):
        if isinstance(b.get(k), list):
            incoming = b[k]
            break
    if incoming is None:
        one = b.get("node") if isinstance(b.get("node"), dict) else None
        incoming = [one] if one else []
    try:
        pace = float(b.get("pace", 0.05))
    except Exception:
        pace = 0.05
    pace = max(0.0, min(2.0, pace))

    def run():
        with _DRAW_LOCK:
            for n in incoming:
                d = _load_doc(doc_id)
                if not d:
                    break
                node = norm_node(n, len(d["nodes"]))
                d["nodes"] = list(d["nodes"]) + [node]
                d["updated"] = _now()
                _write_doc(d)
                _live_pub(doc_id, {"type": "nodes", "nodes": [node]})
                live_pub_all({"type": "nodes", "doc_id": doc_id, "nodes": [node]})
                if pace > 0:
                    time.sleep(pace)
            d = _load_doc(doc_id)
            if d:
                _snapshot(d)

    _threading.Thread(target=run, daemon=True).start()
    return _ok(started=True, count=len(incoming), pace=pace)


# ---------------------------------------------------------------------------
# 7) 路由注册
# ---------------------------------------------------------------------------
def _already_registered(app):
    """幂等保护：该 app 是否已经挂过设计台路由（属性标记 或 已有 /api/design/docs 路由）。"""
    if getattr(app, "_design_studio_registered", False):
        return True
    routes = getattr(app, "routes", None) or []
    return any(getattr(r, "path", None) == "/api/design/docs" for r in routes)


def register(app):
    """把设计台全部路由挂到 FastAPI app（全部 /api/design/ 前缀）。幂等：同一 app 重复调用不会重复注册。"""
    if _already_registered(app):
        return app
    app.add_api_route("/api/design/docs", design_create_doc, methods=["POST"])
    app.add_api_route("/api/design/docs", design_list_docs, methods=["GET"])
    app.add_api_route("/api/design/docs_list", design_list_docs, methods=["GET"])
    app.add_api_route("/api/design/docs/{doc_id}", design_get_doc, methods=["GET"])
    app.add_api_route("/api/design/docs/{doc_id}", design_save_doc, methods=["PUT"])
    app.add_api_route("/api/design/docs/{doc_id}", design_save_doc, methods=["POST"])
    app.add_api_route("/api/design/docs/{doc_id}", design_delete_doc, methods=["DELETE"])
    app.add_api_route("/api/design/docs/{doc_id}/nodes/batch", design_batch_nodes, methods=["POST"])
    app.add_api_route("/api/design/docs/{doc_id}/live", design_live_stream, methods=["GET"])
    app.add_api_route("/api/design/live", design_live_all, methods=["GET"])
    app.add_api_route("/api/design/docs/{doc_id}/draw", design_draw_live, methods=["POST"])
    app.add_api_route("/api/design/docs/{doc_id}/export/svg", design_export_svg, methods=["GET"])
    app.add_api_route("/api/design/docs/{doc_id}/export/code", design_export_code, methods=["GET"])
    app.add_api_route("/api/design/docs/{doc_id}/history", design_history, methods=["GET"])
    app.add_api_route("/api/design/docs/{doc_id}/rollback", design_rollback, methods=["POST"])
    app.add_api_route("/api/design/ai/generate", ai_generate, methods=["POST"])
    app.add_api_route("/api/design/ai/generate/stream", ai_generate_stream, methods=["POST"])
    app.add_api_route("/api/design/ai/to-code", ai_to_code, methods=["POST"])
    app.add_api_route("/api/design/ai/palette", ai_palette, methods=["POST"])
    app.add_api_route("/api/design/ai/auto-layout", ai_auto_layout, methods=["POST"])
    app.add_api_route("/api/design/templates", design_templates, methods=["GET"])
    app._design_studio_registered = True
    return app
