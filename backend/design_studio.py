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
# ---------------------------------------------------------------------------
# 画风质感引擎（style engine）—— 与前端 design_studio.js 同一口径
#   · doc.style ∈ STYLE_IDS（默认 plain）；doc.styleStrength 0~1（默认 0.6）
#   · 节点可覆盖：n.style（"" = 跟随画布；"plain" = 该节点不挂质感）、n.styleStrength
#   · 滤镜 id：文档级 dsfx-<style>；节点覆盖 dsfx-<style>-<nodeid>
#   · defs 容器 id=ds-style-defs；纹理叠加层 id/class=ds-tex-overlay
#   · 滤镜一律 filterUnits="userSpaceOnUse" 大区域（细线 h=2 用 bbox 会被裁掉）
# ---------------------------------------------------------------------------
STYLE_IDS = ("plain", "sketch", "charcoal", "oil", "ink", "watercolor", "pastel", "woodcut")
STYLE_LABELS = {
    "plain": "原图（无质感）", "sketch": "铅笔素描", "charcoal": "炭笔", "oil": "油画",
    "ink": "水墨", "watercolor": "水彩", "pastel": "彩铅", "woodcut": "版画",
}
STYLE_DEFAULT_STRENGTH = 0.6


def _style_id(v):
    """合法画风 id；非法 / 空 → ""。"""
    s = str(v or "").strip().lower()
    return s if s in STYLE_IDS else ""


def _style_strength(v, default=STYLE_DEFAULT_STRENGTH):
    """强度 0~1；None / "" → default。"""
    if v is None or v == "":
        return float(default)
    return max(0.0, min(1.0, _num(v, default)))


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
        "strokeWidth": max(0.0, _clip(n.get("strokeWidth", 1 if str(n.get("type") or "").upper() == "LINE" else 0), 0, 40, 0)),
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
        "style": _style_id(n.get("style")),
        "styleStrength": (None if n.get("styleStrength") in (None, "") else _style_strength(n.get("styleStrength"))),
    }


def _strokes_path(doc_id):
    """被位图盖住的笔触存在 assets/<doc_id>_strokes.json（文档瘦身用）。"""
    return os.path.join(ASSETS_DIR, _safe_id(doc_id) + "_strokes.json")


def _load_strokes(doc_id):
    """读回瘦身时存下的 LINE 笔触；没有就返回 []。"""
    pth = _strokes_path(doc_id)
    if not os.path.exists(pth):
        return []
    try:
        raw = json.loads(open(pth, encoding="utf-8").read())
    except (OSError, ValueError):
        return []
    if isinstance(raw, dict):
        ns = raw.get("nodes")
        return ns if isinstance(ns, list) else []
    return raw if isinstance(raw, list) else []


def _slim_covered_lines(doc):
    """文档末尾有覆盖全画布的湿墨位图时，把它盖住的 LINE 笔触挪到 assets/<id>_strokes.json，
    文档里只留纸底 + 位图（46MB → 2MB 量级）。笔触不丢：重渲染时 _ink_wet_png 会回读。"""
    nodes = doc.get("nodes") or []
    if len(nodes) < 600:
        return doc
    W = float(doc.get("width") or 0)
    H = float(doc.get("height") or 0)
    if W <= 0 or H <= 0:
        return doc
    img_i = -1
    for i in range(len(nodes) - 1, -1, -1):
        n = nodes[i]
        if not isinstance(n, dict) or n.get("type") != "IMAGE":
            continue
        if "_ink_wet" not in str(n.get("src") or ""):
            continue
        try:
            x = float(n.get("x") or 0)
            y = float(n.get("y") or 0)
            w = float(n.get("w") or 0)
            h = float(n.get("h") or 0)
        except (TypeError, ValueError):
            continue
        if w >= W * 0.95 and h >= H * 0.95 and x <= W * 0.05 and y <= H * 0.05:
            img_i = i
            break
    if img_i < 0:
        return doc
    covered = [n for n in nodes[:img_i] if isinstance(n, dict) and n.get("type") == "LINE"]
    if len(covered) < 500:
        return doc
    pth = _strokes_path(doc.get("id"))
    try:
        if not os.path.exists(pth):
            _atomic_write(pth, json.dumps({"id": doc.get("id"), "width": W, "height": H, "nodes": covered}, ensure_ascii=False))
    except OSError:
        return doc
    doc["nodes"] = [n for i, n in enumerate(nodes) if i >= img_i or not (isinstance(n, dict) and n.get("type") == "LINE")]
    return doc


def norm_doc(d, prev=None):
    d = d if isinstance(d, dict) else {}
    prev = prev if isinstance(prev, dict) else {}
    doc_id = _safe_id(d.get("id") or prev.get("id") or ("ds" + uuid.uuid4().hex[:10]))
    nodes_in = d.get("nodes")
    if not isinstance(nodes_in, list):
        nodes_in = prev.get("nodes") if isinstance(prev.get("nodes"), list) else []
    nodes = [norm_node(n, i) for i, n in enumerate(nodes_in)]
    now = _now()
    _doc_style = _style_id(d.get("style")) or _style_id(prev.get("style")) or "plain"
    _ss_raw = d.get("styleStrength")
    if _ss_raw in (None, ""):
        _ss_raw = prev.get("styleStrength")
    _out = {
        "id": doc_id,
        "name": str(d.get("name") or prev.get("name") or "未命名设计")[:80],
        "width": max(16.0, _clip(d.get("width", prev.get("width", 800)), 16, 20000, 800)),
        "height": max(16.0, _clip(d.get("height", prev.get("height", 600)), 16, 20000, 600)),
        "background": str(d.get("background") or prev.get("background") or "#ffffff"),
        "style": _doc_style,
        "styleStrength": _style_strength(_ss_raw, STYLE_DEFAULT_STRENGTH),
        "nodes": nodes,
        "created": str(prev.get("created") or now),
        "updated": now,
        "version": max(1, int(_num(d.get("version", prev.get("version", 1)), 1))),
    }
    try:
        _out = _slim_covered_lines(_out)
    except (OSError, ValueError, KeyError, TypeError):
        pass
    return _out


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
    live_note_write(doc.get("id"))   # 自己写的盘先记签名，落盘监视线程不会重复播一遍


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


# ---------------------------------------------------------------------------
# 画风滤镜原语（逐参数对齐前端 fxLevel / fxMottle / fxMul / fxTooth / fxGrainHoles）
# ---------------------------------------------------------------------------
def _fx2(v):
    """两位小数、去尾零（写进 SVG 属性用）。"""
    t = "%.2f" % float(v)
    t = t.rstrip("0").rstrip(".")
    return t if t not in ("", "-0") else "0"


def _fx_level(in_name, out_name, slope, inter):
    f = '<feFunc%%s type="linear" slope="%s" intercept="%s"/>' % (_fx2(slope), _fx2(inter))
    return ('<feComponentTransfer in="%s" result="%s">%s%s%s</feComponentTransfer>'
            % (in_name, out_name, f % "R", f % "G", f % "B"))


def _fx_mottle(tag, bf, octv, seed, slope, inter):
    f = '<feFunc%%s type="linear" slope="%s" intercept="%s"/>' % (_fx2(slope), _fx2(inter))
    return ('<feTurbulence type="fractalNoise" baseFrequency="%s" numOctaves="%s" seed="%s" result="%sz"/>'
            '<feColorMatrix in="%sz" type="matrix" values="1 0 0 0 0  1 0 0 0 0  1 0 0 0 0  0 0 0 0 1" result="%sg"/>'
            '<feComponentTransfer in="%sg" result="%sm">%s%s%s</feComponentTransfer>'
            % (bf, octv, seed, tag, tag, tag, tag, tag, f % "R", f % "G", f % "B"))


def _fx_mul(tag, in_name, out_name):
    return ('<feComposite in="%s" in2="%sm" operator="arithmetic" k1="1" k2="0" k3="0" k4="0" result="%s"/>'
            % (in_name, tag, out_name))


def _fx_tooth(seed, bf, octv, slope, inter):
    return ('<feTurbulence type="fractalNoise" baseFrequency="%s" numOctaves="%s" seed="%s" result="tz"/>'
            '<feComponentTransfer in="tz" result="tooth"><feFuncA type="linear" slope="%s" intercept="%s"/></feComponentTransfer>'
            % (bf, octv, seed, _fx2(slope), _fx2(inter)))


def _fx_grain_holes(in_name, out_name, amount):
    return ('<feComposite in="%s" in2="tooth" operator="in" result="gh"/>'
            '<feComposite in="%s" in2="gh" operator="arithmetic" k2="%s" k3="%s" k4="0" result="%s"/>'
            % (in_name, in_name, _fx2(1.0 - amount), _fx2(amount), out_name))


def _dsfx_filter(fid, style, s, W):
    """一套画风滤镜（id=dsfx-<style>[-<nodeid>]）。s=0~1 驱动全部参数；W=画布长边。

    filterUnits=userSpaceOnUse 且区域盖住全画布（细线 h=2 用 bbox 会被裁没）。
    """
    s = max(0.0, min(1.0, _num(s, 0.6)))
    R = max(360, int(round(_num(W, 800))) + 240)
    reg = ('filterUnits="userSpaceOnUse" x="-120" y="-120" width="%d" height="%d" '
           'color-interpolation-filters="sRGB"' % (R, R))
    b = ""
    if style == "sketch":
        # 铅笔：细抖位移 → 去色压成石墨灰度 → 纸齿蒙版打出“没着上的纸点” + 颗粒扩散
        b = ('<feTurbulence type="fractalNoise" baseFrequency="0.026 0.038" numOctaves="2" seed="11" result="wob"/>'
             '<feDisplacementMap in="SourceGraphic" in2="wob" scale="%s" xChannelSelector="R" yChannelSelector="G" result="d"/>'
             '<feColorMatrix in="d" type="matrix" values="0.32 0.58 0.10 0 0  0.32 0.58 0.10 0 0  0.32 0.58 0.10 0 0  0 0 0 1 0" result="g"/>'
             % _fx2(0.8 + 4.6 * s)
             + _fx_level("g", "pale", 0.92 + 0.36 * s, -(0.06 + 0.06 * s))
             + _fx_mottle("m1", "0.05 0.05", 3, 41, 0.36 + 0.20 * s, 0.86 - 0.06 * s) + _fx_mul("m1", "pale", "p1")
             + _fx_level("p1", "p2", 1.08, -0.04)
             + _fx_tooth(5, "0.82", 3, 0.7 + 1.5 * s, 0.55 - 0.45 * s) + _fx_grain_holes("p2", "out", 0.55 * s))
    elif style == "charcoal":
        # 炭笔：大抖位移 → 炭黑灰度 → 粗颗粒（0.012 0.3）→ 大纸齿打孔 → 轻虚化
        b = ('<feTurbulence type="fractalNoise" baseFrequency="0.018 0.03" numOctaves="2" seed="17" result="wob"/>'
             '<feDisplacementMap in="SourceGraphic" in2="wob" scale="%s" xChannelSelector="R" yChannelSelector="G" result="d"/>'
             '<feColorMatrix in="d" type="matrix" values="0.34 0.56 0.10 0 0  0.34 0.56 0.10 0 0  0.34 0.56 0.10 0 0  0 0 0 1 0" result="g"/>'
             % _fx2(1.6 + 7.5 * s)
             + _fx_level("g", "dk", 0.55 + 0.5 * s, 0.0)
             + _fx_mottle("m1", "0.05 0.05", 3, 43, 0.45 + 0.30 * s, 0.72 - 0.2 * s) + _fx_mul("m1", "dk", "d1")
             + _fx_level("d1", "d2", 1.04, 0.0)
             + _fx_tooth(23, "0.55 0.6", 4, 1.6 + 2.2 * s, 0.35 - 0.42 * s) + _fx_grain_holes("d2", "g2", 0.62 * s)
             + '<feGaussianBlur in="g2" stdDeviation="%s"/>' % _fx2(0.2 + 0.5 * s))
    elif style == "oil":
        # 油画：长笔触位移 → 提饱和 → 颜料斑驳乘性 → feDiffuseLighting 厚涂浮雕
        #       + feSpecularLighting 镜面油光 + feMorphology 刮刀脊（与前端 design_studio.js oil 分支逐项同参）
        oSS = 12 * (0.4 + 0.6 * s)
        oEr = 1.5 * s
        oRk = 0.7 * s
        b = ('<feTurbulence type="fractalNoise" baseFrequency="0.02 0.045" numOctaves="3" seed="21" result="brush"/>'
             '<feDisplacementMap in="SourceGraphic" in2="brush" scale="%s" xChannelSelector="R" yChannelSelector="G" result="d"/>'
             '<feColorMatrix in="d" type="saturate" values="%s" result="sat"/>'
             % (_fx2(18 * s), _fx2(1.15 + 0.55 * s))
             + _fx_level("sat", "con", 1.03 + 0.16 * s, -0.02 * s)
             + '<feTurbulence type="fractalNoise" baseFrequency="0.012 0.04" numOctaves="3" seed="29" result="pig"/>'
             + '<feColorMatrix in="pig" type="matrix" values="0.34 0 0 0 0.83  0 0.34 0 0 0.83  0 0 0.34 0 0.83  0 0 0 0 1" result="pigC"/>'
             + '<feComposite in="con" in2="pigC" operator="arithmetic" k1="1" k2="0" k3="0" k4="0" result="m1b"/>'
             + '<feTurbulence type="fractalNoise" baseFrequency="0.004 0.026" numOctaves="4" seed="37" result="paintA"/>'
             + '<feTurbulence type="fractalNoise" baseFrequency="0.046 0.052" numOctaves="3" seed="53" result="paintB"/>'
             + '<feTurbulence type="fractalNoise" baseFrequency="0.005 0.007" numOctaves="2" seed="71" result="warp"/>'
             + '<feDisplacementMap in="paintA" in2="warp" scale="70" xChannelSelector="R" yChannelSelector="G" result="paintA2"/>'
             + '<feDisplacementMap in="paintB" in2="warp" scale="40" xChannelSelector="R" yChannelSelector="G" result="paintB2"/>'
             + '<feComposite in="paintA2" in2="paintB2" operator="arithmetic" k1="0" k2="0.70" k3="0.30" k4="0" result="paint"/>'
             + '<feDiffuseLighting in="paint" surfaceScale="%s" diffuseConstant="1" lighting-color="#ffffff" result="light">'
               '<feDistantLight azimuth="135" elevation="55"/></feDiffuseLighting>' % _fx2(1.6 + 4.2 * s)
             + '<feComposite in="m1b" in2="light" operator="arithmetic" k1="1" k2="0" k3="0" k4="0" result="lit0"/>'
             + _fx_level("lit0", "lit1", 1.18, 0.01)
             + '<feSpecularLighting in="paint" surfaceScale="%s" specularConstant="0.9" specularExponent="30" lighting-color="#fffbe8" result="spec0">'
               '<feDistantLight azimuth="135" elevation="52"/></feSpecularLighting>' % _fx2(oSS)
             + '<feGaussianBlur in="spec0" stdDeviation="%s" result="spec1"/>' % _fx2(0.3 + 0.7 * s)
             + '<feComponentTransfer in="spec1" result="specG"><feFuncA type="linear" slope="%s"/></feComponentTransfer>' % _fx2(s)
             + '<feComposite in="specG" in2="d" operator="in" result="specM"/>'
             + '<feBlend in="specM" in2="lit1" mode="screen" result="lit2"/>'
             + '<feMorphology in="light" operator="erode" radius="%s" result="erR"/>' % _fx2(oEr)
             + '<feBlend in="light" in2="erR" mode="difference" result="ridge0"/>'
             + '<feColorMatrix in="ridge0" type="matrix" values="0.34 0.56 0.10 0 0  0.34 0.56 0.10 0 0  0.34 0.56 0.10 0 0  0 0 0 0 1" result="ridgeW"/>'
             + '<feComponentTransfer in="ridgeW" result="ridgeK"><feFuncR type="linear" slope="%s"/><feFuncG type="linear" slope="%s"/><feFuncB type="linear" slope="%s"/></feComponentTransfer>'
               % (_fx2(oRk), _fx2(oRk), _fx2(oRk))
             + '<feComposite in="ridgeK" in2="d" operator="in" result="ridgeM"/>'
             + '<feBlend in="ridgeM" in2="lit2" mode="screen" result="lit3"/>'
             + '<feComposite in="lit3" in2="d" operator="in" result="out"/>')
    elif style == "ink":
        # 水墨：大晕散位移（各向同性，0.006 0.018 会出横向百叶窗条纹）→ 去色提对比 →
        #       墨晕（blur 扩散）→ 边缘积墨（erode+out 的 rim）→ 宣纸纤维飞白
        b = ('<feTurbulence type="fractalNoise" baseFrequency="0.010 0.012" numOctaves="2" seed="7" result="wash"/>'
             '<feDisplacementMap in="SourceGraphic" in2="wash" scale="%s" xChannelSelector="R" yChannelSelector="G" result="d"/>'
             '<feGaussianBlur in="d" stdDeviation="%s" result="soft"/>'
             '<feColorMatrix in="soft" type="saturate" values="%s" result="tone0"/>'
             % (_fx2(1.5 + 8 * s), _fx2(0.25 + 0.45 * s), _fx2(1 - 0.7 * s))
             + _fx_level("tone0", "tone1", 1.12 + 0.3 * s, -0.08 * s)
             + _fx_mottle("m1", "0.03 0.03", 3, 3, 0.5 + 0.28 * s, 0.7 - 0.2 * s) + _fx_mul("m1", "tone1", "tone2")
             + _fx_level("tone2", "tone2b", 1.06, 0.0)
             + '<feMorphology in="tone2b" operator="erode" radius="%s" result="er"/>' % _fx2(0.4 + 0.8 * s)
             + '<feComposite in="tone2b" in2="er" operator="out" result="rim"/>'
             + '<feColorMatrix in="rim" type="matrix" values="0.35 0 0 0 0  0 0.35 0 0 0  0 0 0.36 0 0  0 0 0 1 0" result="rimD"/>'
             + '<feGaussianBlur in="tone2b" stdDeviation="%s" result="b0"/>' % _fx2(2 + 5 * s)
             + '<feComponentTransfer in="b0" result="bleed"><feFuncA type="linear" slope="%s"/></feComponentTransfer>' % _fx2(0.35 + 0.35 * s)
             + '<feMerge result="mg"><feMergeNode in="bleed"/><feMergeNode in="tone2b"/><feMergeNode in="rimD"/></feMerge>'
             + _fx_tooth(4, "0.05 0.9", 2, 0.5 + 1.6 * s, 0.55 - 0.45 * s) + _fx_grain_holes("mg", "out", 0.35 * s))
    elif style == "watercolor":
        # 水彩：湿位移 → 柔化提饱和 → 斑驳水渍 → 湿边积色（rim）+ 外晕（halo）+ 纸齿飞白
        b = ('<feTurbulence type="fractalNoise" baseFrequency="0.013 0.02" numOctaves="2" seed="9" result="wc"/>'
             '<feDisplacementMap in="SourceGraphic" in2="wc" scale="%s" xChannelSelector="R" yChannelSelector="G" result="d"/>'
             '<feGaussianBlur in="d" stdDeviation="%s" result="soft"/>'
             '<feColorMatrix in="soft" type="saturate" values="%s" result="sat"/>'
             % (_fx2(2 + 8 * s), _fx2(0.25 + 0.5 * s), _fx2(1 + 0.3 * s))
             + _fx_level("sat", "wash", 0.92, 0.06)
             + _fx_mottle("m1", "0.03 0.032", 4, 14, 0.5 + 0.3 * s, 0.72 - 0.22 * s) + _fx_mul("m1", "wash", "w1")
             + _fx_level("w1", "wc3", 1.08, 0.0)
             + '<feGaussianBlur in="wc3" stdDeviation="%s" result="halo0"/>' % _fx2(2 + 5 * s)
             + '<feComponentTransfer in="halo0" result="halo"><feFuncA type="linear" slope="%s"/></feComponentTransfer>' % _fx2(0.18 + 0.22 * s)
             + '<feMorphology in="wc3" operator="erode" radius="%s" result="er"/>' % _fx2(0.6 + 1.2 * s)
             + '<feComposite in="wc3" in2="er" operator="out" result="rim"/>'
             + '<feColorMatrix in="rim" type="matrix" values="0.40 0 0 0 0  0 0.40 0 0 0  0 0 0.45 0 0  0 0 0 1 0" result="rimD"/>'
             + '<feGaussianBlur in="rimD" stdDeviation="%s" result="rimB"/>' % _fx2(0.25 + 0.35 * s)
             + '<feMerge result="mg"><feMergeNode in="halo"/><feMergeNode in="wc3"/><feMergeNode in="rimB"/></feMerge>'
             + _fx_tooth(6, "0.75", 3, 0.5 + 1.2 * s, 0.6 - 0.42 * s) + _fx_grain_holes("mg", "out", 0.3 * s))
    elif style == "pastel":
        # 彩铅：短碎抖位移 → 粉感提亮 → 纸齿颗粒 → 彩铅排线颗粒
        b = ('<feTurbulence type="fractalNoise" baseFrequency="0.05 0.07" numOctaves="2" seed="23" result="ch"/>'
             '<feDisplacementMap in="SourceGraphic" in2="ch" scale="%s" xChannelSelector="R" yChannelSelector="G" result="d"/>'
             '<feGaussianBlur in="d" stdDeviation="%s" result="soft"/>'
             '<feColorMatrix in="soft" type="saturate" values="%s" result="sat"/>'
             % (_fx2(1 + 5 * s), _fx2(0.25 + 0.5 * s), _fx2(1.05 + 0.32 * s))
             + _fx_level("sat", "pale", 0.9, 0.09)
             + _fx_mottle("m1", "0.05 0.055", 3, 47, 0.32 + 0.25 * s, 0.78 - 0.14 * s) + _fx_mul("m1", "pale", "p1")
             + _fx_level("p1", "p1b", 1.06, 0.0)
             + _fx_tooth(31, "0.55", 2, 0.5 + 1.0 * s, 0.7 - 0.45 * s) + _fx_grain_holes("p1b", "out", 0.3 * s))
    elif style == "woodcut":
        # 版画：刻刀位移 → 去色提对比 → 刻痕/毛边（ring）→ 压印斑驳 → 墨色缺口
        b = ('<feTurbulence type="fractalNoise" baseFrequency="0.024 0.05" numOctaves="2" seed="13" result="carve"/>'
             '<feDisplacementMap in="SourceGraphic" in2="carve" scale="%s" xChannelSelector="R" yChannelSelector="G" result="d"/>'
             '<feColorMatrix in="d" type="saturate" values="%s" result="g"/>'
             % (_fx2(2.2 + 7 * s), _fx2(1 - 0.22 * s))
             + _fx_level("g", "con", 1 + 0.16 * s, -0.02 * s)
             + '<feMorphology in="con" operator="erode" radius="%s" result="er"/>' % _fx2(0.5 + 0.8 * s)
             + '<feComposite in="con" in2="er" operator="out" result="ring"/>'
             + '<feColorMatrix in="ring" type="matrix" values="0.2 0 0 0 0  0 0.2 0 0 0  0 0 0.22 0 0  0 0 0 1 0" result="ringD"/>'
             + '<feMerge result="inked"><feMergeNode in="con"/><feMergeNode in="ringD"/></feMerge>'
             + _fx_mottle("m1", "0.05 0.055", 3, 17, 0.42 + 0.25 * s, 0.76 - 0.18 * s) + _fx_mul("m1", "inked", "c2")
             + _fx_level("c2", "c3", 1.05, 0.0)
             + _fx_tooth(19, "0.42 0.55", 3, 0.8 + 1.6 * s, 0.62 - 0.45 * s) + _fx_grain_holes("c3", "out", 0.25 * s))
    if not b:
        return ""
    return '<filter id="%s" %s>%s</filter>' % (_esc(fid), reg, b)


# ---------------------------------------------------------------------------
# 纹理叠加层（背景 rect 之上、节点之下）：纸色渐变 / 颗粒 / 布纹·排线 / 暗角
#   tone=(亮,中,暗) 三段纸色；grain=(类型, 强度)；weave=(类型, 强度)；shade=(强度, "r,g,b", 浓度)
# ---------------------------------------------------------------------------
_TEX_SPECS = {
    "sketch":     {"tone": ("#FDFBF6", "#F8F5EC", "#F1ECDF"), "tone_op": 0.95,
                   "grain": ("fine", 0.42), "weave": ("linen", 0.10), "shade": (0.50, "84,72,50", 0.18)},
    "charcoal":   {"tone": ("#F6F2E8", "#EEEAE0", "#E4DECD"), "tone_op": 0.96,
                   "grain": ("coarse", 0.48), "weave": ("blotch", 0.14), "shade": (0.70, "40,36,30", 0.28)},
    "oil":        {"tone": ("#EDE2C9", "#E2D3B4", "#D5C39E"), "tone_op": 0.95,
                   "grain": ("coarse", 0.16), "weave": ("linen", 0.30), "shade": (0.40, "60,44,20", 0.22)},
    "ink":        {"tone": ("#FBF7EE", "#F7F2E7", "#EFE8D8"), "tone_op": 0.95,
                   "grain": ("fine", 0.42), "weave": ("blotch", 0.26), "shade": (0.45, "50,44,32", 0.20)},
    "watercolor": {"tone": ("#FCFAF4", "#F8F4EA", "#F1EADC"), "tone_op": 0.92,
                   "grain": ("fine", 0.42), "weave": ("blotch", 0.28), "shade": (0.28, "80,70,50", 0.16)},
    "pastel":     {"tone": ("#FBF7F0", "#F6F0E4", "#EFE6D4"), "tone_op": 0.92,
                   "grain": ("fine", 0.46), "weave": ("blotch", 0.22), "shade": (0.30, "70,60,44", 0.16)},
    "woodcut":    {"tone": ("#F7EFE0", "#F0E4CE", "#E6D6B8"), "tone_op": 0.95,
                   "grain": ("coarse", 0.30), "weave": None, "shade": (0.55, "40,34,26", 0.24)},
}
# 颗粒类型 → (baseFrequency, numOctaves, 线性拉伸 slope, intercept)
_TEX_GRAIN = {"fine": ("0.9", 3, 0.45, 0.62), "coarse": ("0.42", 4, 0.5, 0.6), "blotch": ("0.014", 4, 0.5, 0.62)}


def _tex_defs(style, w, h):
    """纹理层的渐变 / 图案 / 颗粒滤镜（放进 ds-style-defs）。"""
    spec = _TEX_SPECS.get(style)
    if not spec:
        return ""
    t0, t1, t2 = spec["tone"]
    out = ['<radialGradient id="dstex-tone-%s" cx="0.3" cy="0.2" r="1.3">'
           '<stop offset="0" stop-color="%s"/><stop offset="0.55" stop-color="%s"/>'
           '<stop offset="1" stop-color="%s"/></radialGradient>' % (style, t0, t1, t2)]
    sh_op, sh_rgb, sh_a = spec["shade"]
    out.append('<radialGradient id="dstex-shade-%s" cx="0.5" cy="0.45" r="0.75">'
               '<stop offset="0.55" stop-color="rgb(%s)" stop-opacity="0"/>'
               '<stop offset="1" stop-color="rgb(%s)" stop-opacity="%s"/></radialGradient>'
               % (style, sh_rgb, sh_rgb, _fx2(sh_a)))
    gbf, goct, gslope, ginter = _TEX_GRAIN[spec["grain"][0]]
    out.append('<filter id="dstex-grain-%s" filterUnits="userSpaceOnUse" x="0" y="0" width="%d" height="%d" '
               'color-interpolation-filters="sRGB">'
               '<feTurbulence type="fractalNoise" baseFrequency="%s" numOctaves="%d" seed="3" stitchTiles="stitch" result="t"/>'
               '<feColorMatrix in="t" type="saturate" values="0" result="g"/>%s</filter>'
               % (style, int(w), int(h), gbf, goct, _fx_level("g", "gg", gslope, ginter)))
    wv = spec.get("weave")
    if wv:
        wtype = wv[0]
        if wtype == "hatch":
            out.append('<pattern id="dstex-weave-%s" width="6" height="6" patternUnits="userSpaceOnUse" '
                       'patternTransform="rotate(-45)"><line x1="0" y1="0" x2="0" y2="6" stroke="rgb(72,66,54)" '
                       'stroke-opacity="0.28" stroke-width="1"/></pattern>' % style)
        elif wtype == "linen":
            out.append('<pattern id="dstex-weave-%s" width="5" height="5" patternUnits="userSpaceOnUse">'
                       '<path d="M0.5 0V5" stroke="rgb(70,54,26)" stroke-opacity="0.16" stroke-width="1"/>'
                       '<path d="M0 0.5H5" stroke="rgb(70,54,26)" stroke-opacity="0.11" stroke-width="1"/></pattern>' % style)
        elif wtype == "blotch":
            bbf, boct, bslope, binter = _TEX_GRAIN["blotch"]
            out.append('<filter id="dstex-weave-%s" filterUnits="userSpaceOnUse" x="0" y="0" width="%d" height="%d" '
                       'color-interpolation-filters="sRGB">'
                       '<feTurbulence type="fractalNoise" baseFrequency="%s" numOctaves="%d" seed="9" stitchTiles="stitch" result="t"/>'
                       '<feColorMatrix in="t" type="saturate" values="0" result="g"/>%s</filter>'
                       % (style, int(w), int(h), bbf, boct, _fx_level("g", "gg", bslope, binter)))
    return "".join(out)


def _tex_overlay(doc):
    """画布纹理叠加层：<g id="ds-tex-overlay" class="ds-tex-overlay">（背景之上、节点之下）。"""
    style = _style_id(doc.get("style")) or "plain"
    spec = _TEX_SPECS.get(style)
    if not spec:
        return ""
    s = _style_strength(doc.get("styleStrength"))
    k = max(0.0, min(1.4, s / 0.6))          # 与前端 --ds-k = styleStrength/0.6 同口径
    if k <= 0.01:
        return ""
    w = int(_num(doc.get("width"), 800))
    h = int(_num(doc.get("height"), 600))

    def _op(v):
        return _fx2(max(0.0, min(1.0, k * v)))

    out = ['  <g id="ds-tex-overlay" class="ds-tex-overlay" pointer-events="none">']
    out.append('    <rect x="0" y="0" width="%d" height="%d" fill="url(#dstex-tone-%s)" opacity="%s" '
               'style="mix-blend-mode:multiply"/>' % (w, h, style, _op(spec["tone_op"])))
    out.append('    <rect x="0" y="0" width="%d" height="%d" fill="#ffffff" filter="url(#dstex-grain-%s)" opacity="%s" '
               'style="mix-blend-mode:multiply"/>' % (w, h, style, _op(spec["grain"][1])))
    wv = spec.get("weave")
    if wv:
        out.append('    <rect x="0" y="0" width="%d" height="%d" fill="url(#dstex-weave-%s)" opacity="%s" '
                   'style="mix-blend-mode:multiply"/>' % (w, h, style, _op(wv[1])))
    out.append('    <rect x="0" y="0" width="%d" height="%d" fill="url(#dstex-shade-%s)" opacity="%s" '
               'style="mix-blend-mode:multiply"/>' % (w, h, style, _op(spec["shade"][0])))
    out.append('  </g>')
    return "\n".join(out)


def _walk_nodes(nodes):
    """深度优先遍历节点（含 GROUP 子节点）。"""
    for n in (nodes or []):
        if not isinstance(n, dict):
            continue
        yield n
        for c in _walk_nodes(n.get("children") or []):
            yield c


def _node_fx_id(n, doc_style):
    """节点最终挂的滤镜 id；"" = 不挂（画布 plain 且没覆盖，或该节点显式 plain）。"""
    ns = _style_id(n.get("style"))
    if ns == "plain":
        return ""
    if ns:
        return "dsfx-%s-%s" % (ns, _esc(n.get("id") or ""))
    return ("dsfx-%s" % doc_style) if doc_style != "plain" else ""


def _node_style_strength(n, doc_s):
    if _style_id(n.get("style")) and n.get("styleStrength") not in (None, ""):
        return _style_strength(n.get("styleStrength"), doc_s)
    return doc_s


def _style_defs(doc):
    """<defs id="ds-style-defs">：文档级 dsfx-<style> + 节点覆盖 dsfx-<style>-<nodeid> + 纹理贴图。"""
    style = _style_id(doc.get("style")) or "plain"
    s = _style_strength(doc.get("styleStrength"))
    w = _num(doc.get("width"), 800)
    h = _num(doc.get("height"), 600)
    W = max(320.0, w, h)
    parts = []
    if style != "plain":
        parts.append(_dsfx_filter("dsfx-" + style, style, s, W))
        parts.append(_tex_defs(style, w, h))
    for n in _walk_nodes(doc.get("nodes") or []):
        ns = _style_id(n.get("style"))
        if not ns or ns == "plain":
            continue
        parts.append(_dsfx_filter("dsfx-%s-%s" % (ns, _esc(n.get("id") or "")), ns,
                                  _node_style_strength(n, s), W))
    if not parts:
        return ""
    return '  <defs id="ds-style-defs">' + "".join(parts) + "</defs>"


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
            cns = _style_id(c.get("style")) if isinstance(c, dict) else ""
            if cns and cns != "plain":
                out.append('%s<g filter="url(#dsfx-%s-%s)">' % (pad + "  ", cns, _esc(c.get("id") or "")))
                out.append(_node_svg(c, pad + "    "))
                out.append('%s</g>' % (pad + "  "))
            else:
                out.append(_node_svg(c, pad + "  "))
    else:
        out.append('%s<rect x="%s" y="%s" width="%s" height="%s" fill="%s"%s%s/>'
                   % (pad, x, y, w, h, fill, sattr, opa))
    return "\n".join(out)


def build_svg(doc):
    w = int(_num(doc.get("width"), 800))
    h = int(_num(doc.get("height"), 600))
    bg = _paint(doc.get("background"), "#ffffff")
    style = _style_id(doc.get("style")) or "plain"
    lines = [
        '<svg xmlns="http://www.w3.org/2000/svg" width="%d" height="%d" viewBox="0 0 %d %d" '
        'data-design-studio="1">' % (w, h, w, h),
        "  <title>%s</title>" % _esc(doc.get("name") or "设计稿"),
    ]
    # 画风：<defs id="ds-style-defs"> 滤镜 + 纹理贴图（plain 且无节点覆盖时不出）
    sdefs = _style_defs(doc)
    if sdefs:
        lines.append(sdefs)
    lines.append('  <rect x="0" y="0" width="%d" height="%d" fill="%s"/>' % (w, h, bg))
    tex = _tex_overlay(doc)
    if tex:
        lines.append(tex)
    # 节点：相邻且挂同一滤镜的合并进一个 <g filter>（z 序不变；几百个节点也只跑 1~2 次滤镜）
    nodes = doc.get("nodes") or []
    i = 0
    while i < len(nodes):
        fid = _node_fx_id(nodes[i], style)
        j = i + 1
        while j < len(nodes) and _node_fx_id(nodes[j], style) == fid:
            j += 1
        if fid:
            lines.append('  <g filter="url(#%s)">' % fid)
            for k in range(i, j):
                lines.append(_node_svg(nodes[k], "    "))
            lines.append('  </g>')
        else:
            for k in range(i, j):
                lines.append(_node_svg(nodes[k], "  "))
        i = j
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


# ---------------------------------------------------------------------------
# 落盘监视：任何写盘路径（API / 脚本直写 JSON / 外部工具）都会触发直播
# ---------------------------------------------------------------------------
_LIVE_SEEN = {}          # doc_id -> (mtime_ns, size)
_LIVE_WATCH_LOCK = _threading.Lock()
_LIVE_WATCH_STARTED = [False]


def _doc_sig(path):
    try:
        st = os.stat(path)
        return (st.st_mtime_ns, st.st_size)
    except OSError:
        return None


def _doc_version(path):
    try:
        with open(path, "r", encoding="utf-8") as f:
            return (json.load(f) or {}).get("version")
    except Exception:
        return None


def live_note_write(doc_id):
    """API 自己刚写完盘 → 记下签名，监视线程就不会把它当外部改动再播一次。"""
    sig = _doc_sig(_doc_path(doc_id))
    if sig:
        _LIVE_SEEN[str(doc_id)] = sig


def _live_scan_once():
    if not os.path.isdir(DOCS_DIR):
        return
    for fn in os.listdir(DOCS_DIR):
        if not fn.endswith(".json"):
            continue
        did = fn[:-5]
        path = os.path.join(DOCS_DIR, fn)
        sig = _doc_sig(path)
        if not sig or _LIVE_SEEN.get(did) == sig:
            continue
        _LIVE_SEEN[did] = sig
        ev = {"type": "doc_saved", "doc_id": did, "version": _doc_version(path), "src": "disk"}
        live_pub_all(ev)
        _live_pub(did, ev)


def _live_watch_loop():
    while True:
        try:
            _live_scan_once()
        except Exception:
            time.sleep(0.5)
            continue
        time.sleep(0.5)


def live_watch_start():
    with _LIVE_WATCH_LOCK:
        if _LIVE_WATCH_STARTED[0]:
            return
        _LIVE_WATCH_STARTED[0] = True
    if os.path.isdir(DOCS_DIR):
        for fn in os.listdir(DOCS_DIR):
            if fn.endswith(".json"):
                _LIVE_SEEN[fn[:-5]] = _doc_sig(os.path.join(DOCS_DIR, fn))
    t = _threading.Thread(target=_live_watch_loop, name="design-live-watch", daemon=True)
    t.start()


live_watch_start()      # 模块加载即开始盯盘（daemon 线程）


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
            d = _load_doc(doc_id)
            if not d:
                return
            dirty = 0
            for n in incoming:
                node = norm_node(n, len(d["nodes"]))
                d["nodes"].append(node)
                d["updated"] = _now()
                _live_pub(doc_id, {"type": "nodes", "nodes": [node]})
                live_pub_all({"type": "nodes", "doc_id": doc_id, "nodes": [node]})
                dirty += 1
                if dirty >= 20:
                    _write_doc(d)
                    dirty = 0
                if pace > 0:
                    time.sleep(pace)
            if dirty:
                _write_doc(d)
            if d:
                _snapshot(d)

    _threading.Thread(target=run, daemon=True).start()
    return _ok(started=True, count=len(incoming), pace=pace)


# ---------------------------------------------------------------------------
# 6.5) 局部修补（多轮修改不重来）：删 / 改 / 加 / 按区域擦
# ---------------------------------------------------------------------------
def _bbox_of(n):
    x, y = _num(n.get("x")), _num(n.get("y"))
    w, h = _num(n.get("w")), _num(n.get("h"))
    return min(x, x + w), min(y, y + h), max(x, x + w), max(y, y + h)


def _hit_box(n, box, pad=0.0):
    x0, y0, x1, y1 = _bbox_of(n)
    bx0, by0, bx1, by1 = box
    return (x1 >= bx0 - pad) and (x0 <= bx1 + pad) and (y1 >= by0 - pad) and (y0 <= by1 + pad)


def design_patch_doc(doc_id: str, body: dict = Body(default=None)):
    """局部修补：一次请求里做 删 / 改 / 加 / 按区域擦，不用重来整份文档。"""
    doc = _load_doc(doc_id)
    if not doc:
        return _err("文档不存在：%s" % doc_id, 404)
    b = body if isinstance(body, dict) else {}
    ops = b.get("ops") if isinstance(b.get("ops"), list) else []
    if not ops:
        return _err("ops 不能为空（支持 delete / erase / update / add）")
    nodes = list(doc.get("nodes") or [])
    _before = {str(n.get("id")): n for n in nodes if isinstance(n, dict)}
    stat = {"deleted": 0, "updated": 0, "added": 0}
    for op in ops:
        if not isinstance(op, dict):
            continue
        kind = str(op.get("op") or "").strip().lower()
        if kind in ("delete", "del", "remove"):
            ids = op.get("ids") or ([op.get("id")] if op.get("id") else [])
            ids = set(str(i) for i in ids if i)
            if ids:
                before = len(nodes)
                nodes = [n for n in nodes if str(n.get("id")) not in ids]
                stat["deleted"] += before - len(nodes)
        elif kind in ("erase", "erase_box", "clear"):
            bx = op.get("box")
            if not isinstance(bx, (list, tuple)) or len(bx) < 4:
                x = _num(op.get("x")); y = _num(op.get("y"))
                w = _num(op.get("w")); h = _num(op.get("h"))
                bx = [x, y, x + w, y + h]
            box = (_num(bx[0]), _num(bx[1]), _num(bx[2]), _num(bx[3]))
            if box[0] > box[2]:
                box = (box[2], box[1], box[0], box[3])
            if box[1] > box[3]:
                box = (box[0], box[3], box[2], box[1])
            pad = _num(op.get("pad"), 0.0)
            types = op.get("types")
            tset = set(str(x).upper() for x in types) if isinstance(types, list) and types else None
            keep = []
            gone = 0
            for n in nodes:
                if (tset is None) or (str(n.get("type") or "").upper() in tset):
                    if _hit_box(n, box, pad):
                        gone += 1
                        continue
                keep.append(n)
            nodes = keep
            stat["deleted"] += gone
        elif kind in ("update", "modify", "set"):
            ids = op.get("ids") or ([op.get("id")] if op.get("id") else [])
            patch = op.get("set") if isinstance(op.get("set"), dict) else (op.get("patch") if isinstance(op.get("patch"), dict) else {})
            ids = set(str(i) for i in ids if i)
            if ids and patch:
                for i, n in enumerate(nodes):
                    if str(n.get("id")) in ids:
                        merged = dict(n)
                        merged.update(patch)
                        nodes[i] = norm_node(merged, i)
                        stat["updated"] += 1
        elif kind in ("add", "append"):
            inc = op.get("nodes") if isinstance(op.get("nodes"), list) else ([op.get("node")] if isinstance(op.get("node"), dict) else [])
            for n in inc:
                nodes.append(norm_node(n, len(nodes)))
                stat["added"] += 1
    doc["nodes"] = nodes
    doc["version"] = int(doc.get("version") or 1) + 1
    _write_doc(doc)
    _snapshot(doc)
    # 增量事件：把这次改了哪些节点直接推给前端，前端就地打补丁，不用整份重载
    _after = {str(n.get("id")): n for n in nodes if isinstance(n, dict)}
    _added = [n for k, n in _after.items() if k not in _before]
    _upd = [n for k, n in _after.items() if k in _before and n != _before.get(k)]
    _del = [k for k in _before if k not in _after]
    _big = len(_added) > 200
    ev = {"type": "patch", "doc_id": doc["id"], "version": doc.get("version"),
          "added": ([] if _big else _added), "updated": ([] if _big else _upd),
          "deleted": _del, "big": _big}
    live_pub_all(ev)
    _live_pub(doc["id"], ev)
    live_pub_all({"type": "doc_saved", "doc_id": doc["id"], "version": doc.get("version")})
    _live_pub(doc["id"], {"type": "doc_saved", "doc_id": doc["id"], "version": doc.get("version")})
    return _ok(doc=doc, stats=stat, version=doc["version"], count=len(nodes))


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
    app.add_api_route("/api/design/docs/{doc_id}/patch", design_patch_doc, methods=["POST"])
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
    app.add_api_route("/api/design/docs/{doc_id}/ink_render", design_ink_render, methods=["POST"])
    app.add_api_route("/api/design/asset/{name}", design_asset, methods=["GET"])
    app._design_studio_registered = True
    return app



# ---------------------------------------------------------------------------
# 水墨湿渲染（ink wet render）—— 位图节点
#   POST /api/design/docs/{doc_id}/ink_render  body {strength, hide_lines}
#        → 把文档的 LINE 笔触栅格化成墨度图 → 渗化 / 边缘积墨 / 纸纹颗粒 / 飞白
#        → 存 PNG（data/design_studio/assets/）→ 插一个 IMAGE 节点（最上层）
#   GET  /api/design/asset/{name}   → 取渲染出的位图
# ---------------------------------------------------------------------------
ASSETS_DIR = os.path.join(DATA_DIR, "assets")


def _ink_wet_png(doc, strength=1.0):
    """doc → PNG bytes（湿墨渲染）。strength 0.4~1.8 控制渗化范围。"""
    import numpy as _np
    import cv2 as _cv2

    W = max(1, int(doc.get("width") or 900))
    H = max(1, int(doc.get("height") or 600))
    acc = _np.zeros((H, W), _np.float32)
    _src_nodes = doc.get("nodes") or []
    if not any(isinstance(n, dict) and n.get("type") == "LINE" for n in _src_nodes):
        _src_nodes = _load_strokes(doc.get("id"))   # 文档已瘦身：笔触回读 assets/<id>_strokes.json
    for n in _src_nodes:
        if not isinstance(n, dict) or n.get("type") != "LINE":
            continue
        pts = n.get("points") or []
        if len(pts) < 2:
            continue
        a = float(n.get("strokeOpacity") or 1.0) * float(n.get("opacity") or 1.0)
        if a <= 0:
            continue
        w = float(n.get("strokeWidth") or 1.0)
        xs = [p[0] for p in pts]
        ys = [p[1] for p in pts]
        x0 = max(0, int(min(xs) - w - 2))
        x1 = min(W, int(max(xs) + w + 3))
        y0 = max(0, int(min(ys) - w - 2))
        y1 = min(H, int(max(ys) + w + 3))
        if x1 <= x0 or y1 <= y0:
            continue
        m = _np.zeros((y1 - y0, x1 - x0), _np.uint8)
        arr = _np.array([[p[0] - x0, p[1] - y0] for p in pts], _np.int32).reshape(-1, 1, 2)
        _cv2.polylines(m, [arr], False, 255, thickness=max(1, int(round(w))), lineType=_cv2.LINE_AA)
        al = m.astype(_np.float32) / 255.0 * a
        roi = acc[y0:y1, x0:x1]
        roi[:] = 1.0 - (1.0 - roi) * (1.0 - al)

    s = max(0.4, min(1.8, float(strength or 1.0)))
    rng = _np.random.default_rng(7)
    # 1 融线 + 多尺度渗化（水晕）
    D1 = _cv2.GaussianBlur(acc, (0, 0), 1.4 * s)
    D2 = D1.copy()
    for sig, k in ((4, 0.85), (12, 0.55), (28, 0.30)):
        D2 = _np.maximum(D2, _cv2.GaussianBlur(acc, (0, 0), sig * s) * k)
    # 2 墨阶拉开
    D3 = _np.clip((D2 - 0.10) * 1.35, 0, 1) ** 0.85
    # 3 边缘积墨（水渍边）
    edge = D3 - _cv2.GaussianBlur(D3, (0, 0), 2.5)
    D4 = _np.clip(D3 + 0.7 * _np.clip(edge, 0, None), 0, 1)
    # 4 纸纹颗粒
    n1 = _cv2.GaussianBlur(rng.random((H, W)).astype(_np.float32), (0, 0), 1.2)
    n2 = _cv2.GaussianBlur(rng.random((H, W)).astype(_np.float32), (0, 0), 6)
    F = _np.clip(0.5 + 0.25 * ((n1 - n1.mean()) / (n1.std() + 1e-6) * 0.5
                               + (n2 - n2.mean()) / (n2.std() + 1e-6) * 0.5), 0, 1)
    D5 = D4 * (0.86 + 0.26 * F)
    # 5 飞白
    streak = _cv2.GaussianBlur(rng.random((H, W)).astype(_np.float32), (0, 0), 0.8)
    streak = _np.clip((streak - streak.mean()) / (streak.std() + 1e-6) * 0.5 + 0.5, 0, 1)
    D5 = _np.clip(D5 - 0.22 * streak * _np.clip(D5 - 0.45, 0, 1), 0, 0.90)
    # 6 上色（纸 #F6F2E7 + 墨 #1B1D20）
    paper = _np.array([0xF6, 0xF2, 0xE7], _np.float32)
    ink = _np.array([0x1B, 0x1D, 0x20], _np.float32)
    tex = (0.97 + 0.05 * F)[..., None]
    out = paper[None, None, :] * tex * (1 - D5[..., None]) + ink[None, None, :] * D5[..., None]
    img = _np.clip(out, 0, 255).astype(_np.uint8)
    ok, buf = _cv2.imencode(".png", _cv2.cvtColor(img, _cv2.COLOR_RGB2BGR))
    return buf.tobytes() if ok else b""


def design_ink_render(doc_id: str, body: dict = Body(default=None)):
    """把文档笔触做湿墨渲染，插一个 IMAGE 位图节点（最上层）；hide_lines=true 时把原 LINE 隐藏。"""
    doc = _load_doc(doc_id)
    if not doc:
        return _err("文档不存在：%s" % doc_id, 404)
    b = body or {}
    strength = float(b.get("strength") or 1.0)
    hide_lines = bool(b.get("hide_lines"))
    png = _ink_wet_png(doc, strength)
    if not png:
        return _err("水墨渲染失败（文档里没有可渲染的 LINE 笔触）", 400)
    os.makedirs(ASSETS_DIR, exist_ok=True)
    name = "%s_ink_wet.png" % doc_id
    with open(os.path.join(ASSETS_DIR, name), "wb") as f:
        f.write(png)
    nodes = list(doc.get("nodes") or [])
    if hide_lines:
        for n in nodes:
            if isinstance(n, dict) and n.get("type") == "LINE":
                n["hidden"] = True
    exist = None
    for n in nodes:
        if isinstance(n, dict) and str(n.get("id") or "").startswith("inkwet_"):
            exist = n
            break
    if exist is not None:
        exist["src"] = "/api/design/asset/%s" % name
        exist["w"] = doc.get("width") or 900
        exist["h"] = doc.get("height") or 600
        exist["hidden"] = False
        nid = exist.get("id")
    else:
        nid = "inkwet_%s" % uuid.uuid4().hex[:8]
        nodes.append(norm_node({
            "id": nid, "type": "IMAGE", "name": "水墨 · 湿渲染",
            "x": 0, "y": 0, "w": doc.get("width") or 900, "h": doc.get("height") or 600,
            "src": "/api/design/asset/%s" % name,
        }))
    doc["nodes"] = nodes
    doc["version"] = int(doc.get("version") or 1) + 1
    _write_doc(doc)
    _snapshot(doc)
    ev = {"type": "doc_saved", "doc_id": doc["id"], "version": doc.get("version")}
    live_pub_all(ev)
    _live_pub(doc["id"], ev)
    return _ok(version=doc["version"], node_id=nid, url="/api/design/asset/%s" % name,
               asset=name, count=len(nodes), hidden_lines=hide_lines)


def design_asset(name: str):
    """取湿墨渲染产出的位图（只允许 assets 目录内的文件名）。"""
    fn = os.path.basename(str(name or ""))
    p = os.path.join(ASSETS_DIR, fn)
    if not fn or not os.path.isfile(p):
        return _err("资源不存在：%s" % fn, 404)
    with open(p, "rb") as f:
        data = f.read()
    return Response(content=data, media_type="image/png", headers={"Cache-Control": "no-store"})
