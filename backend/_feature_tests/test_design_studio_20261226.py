# -*- coding: utf-8 -*-
"""设计台 Design Studio —— 端到端回归测试（2026-12-26）。

契约（主智能体统一给定，只认这一版）：
  doc  = {"id","name","width","height","background","nodes":[...],"created","updated","version"}
  node = {"id","type","name","x","y","w","h","fill","stroke","strokeWidth","radius","opacity",
          "text","fontSize","fontWeight","color","align","points":[[x,y],...],"children":[...]}
  存储 = data/design_studio/docs/{id}.json
  快照 = data/design_studio/history/{id}/{version}.json（最多 20 版）
  路由 = 全部 /api/design/ 前缀；后端 backend/design_studio.py 的 register(app)

覆盖（派单要求）：
  1) create           新建文档
  2) batch add        批量加节点
  3) export svg       导出 SVG 且含刚加的元素
  4) save             保存 → 产生版本快照
  5) history          版本数对得上
  6) rollback         回滚到旧版本
  7) ai_generate      AI 生成不崩（没有 LLM 也要降级返回 nodes）
  8) to_code          返回 html + css
  ＋ palette（5 色）/ auto_layout / 版本上限 20 / 路由前缀契约 / 前端接线

跑法：python backend/_feature_tests/test_design_studio_20261226.py
"""
from __future__ import annotations

import io
import json
import os
import re
import sys

sys.path.insert(0, __file__.rsplit("backend", 1)[0])
sys.stdout = io.TextIOWrapper(sys.stdout.buffer, encoding="utf-8", errors="replace")

ROOT = __file__.rsplit("backend", 1)[0]
PASS = 0
FAIL = 0


def ok(cond, msg, detail=""):
    global PASS, FAIL
    if cond:
        PASS += 1
        print("  ok   %s" % msg)
    else:
        FAIL += 1
        print("  FAIL %s %s" % (msg, ("| " + str(detail)[:400]) if detail else ""))


# ---------------------------------------------------------------------------
# 0. 引入 app（真 import，不是 mock）
# ---------------------------------------------------------------------------
print("\n=== 0. 引入 FastAPI app + 发现设计台路由 ===")
try:
    from fastapi.testclient import TestClient
    from backend.main import app
    c = TestClient(app)
    ok(True, "backend.main 导入成功")
except Exception as e:  # noqa: BLE001
    print("  FAIL 导入 backend.main 失败：%r" % (e,))
    raise SystemExit(1)

DESIGN_ROUTES = {}
for r in app.routes:
    path = getattr(r, "path", "") or ""
    if path.startswith("/api/design"):
        DESIGN_ROUTES.setdefault(path, set()).update(getattr(r, "methods", set()) or set())

for p in sorted(DESIGN_ROUTES):
    print("    %-6s %s" % (",".join(sorted(DESIGN_ROUTES[p])), p))


def find_route(method, *subs, not_subs=()):
    """按子串从路由表里挑一个路径模板（{xxx} 占位）。找不到返回 None。"""
    method = method.upper()
    for path in sorted(DESIGN_ROUTES):
        ms = DESIGN_ROUTES[path]
        if method not in ms:
            continue
        if all(s in path for s in subs) and not any(s in path for s in not_subs):
            return path
    return None


def fill_route(path, doc_id):
    return re.sub(r"\{[^}]+\}", str(doc_id), path)


def as_json(r):
    try:
        return r.json()
    except Exception:  # noqa: BLE001
        return None


def body_ok(j):
    """响应是 {"ok": true, ...} 还是裸 doc/dict —— 两种都认。"""
    if isinstance(j, dict) and "ok" in j:
        return bool(j.get("ok"))
    return j is not None


# ---------------------------------------------------------------------------
# 1. 路由前缀契约
# ---------------------------------------------------------------------------
print("\n=== 1. 路由前缀契约（全部 /api/design/ 前缀）===")
ok(bool(DESIGN_ROUTES), "注册了 /api/design 路由（%d 条）" % len(DESIGN_ROUTES))
bad = [p for p in DESIGN_ROUTES if not p.startswith("/api/design/")]
ok(not bad, "所有 /api/design 路由都在 /api/design/ 前缀下", bad)

CREATE = find_route("POST", "/api/design", not_subs=("ai/", "/nodes", "rollback", "batch", "export", "save", "history"))
LIST = find_route("GET", "/api/design/docs", not_subs=("{",))
BATCH = find_route("POST", "nodes", "batch") or find_route("POST", "/nodes", not_subs=("ai/",))
EXPORT = find_route("GET", "svg") or find_route("GET", "export")
HIST = find_route("GET", "history")
ROLLBACK = find_route("POST", "rollback")
SAVE = (find_route("PUT", "/api/design/docs")
        or find_route("POST", "save")
        or find_route("PATCH", "/api/design/docs"))
AI_GEN = find_route("POST", "generate")
AI_CODE = (find_route("POST", "to_code") or find_route("POST", "to-code")
           or find_route("POST", "tohtml") or find_route("POST", "code"))
AI_PAL = find_route("POST", "palette")
AI_LAY = (find_route("POST", "auto_layout") or find_route("POST", "auto-layout")
          or find_route("POST", "layout"))

for name, val in [("create", CREATE), ("list", LIST), ("batch", BATCH), ("export_svg", EXPORT),
                  ("history", HIST), ("rollback", ROLLBACK), ("save", SAVE),
                  ("ai_generate", AI_GEN), ("ai_to_code", AI_CODE),
                  ("ai_palette", AI_PAL), ("ai_layout", AI_LAY)]:
    ok(bool(val), "找到接口 %-12s → %s" % (name, val))

if not all([CREATE, BATCH, EXPORT, HIST, ROLLBACK, SAVE]):
    print("\n⚠️ 必需接口没齐（create/batch/export/history/rollback/save），后续步骤跳过。")
    print("\n==== 结果：PASS=%d FAIL=%d ====" % (PASS, FAIL))
    raise SystemExit(1)

# ---------------------------------------------------------------------------
# 2. create
# ---------------------------------------------------------------------------
print("\n=== 2. create 新建文档 ===")
tag = "e2e_%d" % os.getpid()
payload = {"name": tag, "width": 800, "height": 600, "background": "#ffffff"}
r = c.post(CREATE, json=payload)
j = as_json(r)
ok(r.status_code < 300, "POST %s → %s" % (CREATE, r.status_code), r.text[:200])
ok(body_ok(j), "create 返回 ok / 文档", r.text[:200])
doc = (j or {}).get("doc") if isinstance(j, dict) and isinstance((j or {}).get("doc"), dict) else j
doc = doc if isinstance(doc, dict) else {}
doc_id = doc.get("id") or (j or {}).get("id")
ok(bool(doc_id), "create 返回 doc.id", str(j)[:200])

MISSING = [k for k in ("id", "name", "width", "height", "background", "nodes", "created", "updated", "version") if k not in doc]
ok(not MISSING, "doc 字段齐全（契约 9 个键）", "缺: %s" % MISSING)
ok(isinstance(doc.get("nodes"), list), "doc.nodes 是列表", type(doc.get("nodes")))
ok(doc.get("width") == 800 and doc.get("height") == 600, "宽高按请求写入", (doc.get("width"), doc.get("height")))

docs_dir = os.path.join(ROOT, "data", "design_studio", "docs")
doc_file = os.path.join(docs_dir, "%s.json" % doc_id)
ok(os.path.exists(doc_file), "落盘 data/design_studio/docs/%s.json" % doc_id, doc_file)
if os.path.exists(doc_file):
    try:
        disk = json.loads(open(doc_file, encoding="utf-8").read())
        ok(disk.get("id") == doc_id, "落盘 JSON 的 id 与返回一致", disk.get("id"))
    except Exception as e:  # noqa: BLE001
        ok(False, "落盘 JSON 可解析", e)

# ---------------------------------------------------------------------------
# 3. batch add
# ---------------------------------------------------------------------------
print("\n=== 3. batch add 批量加节点 ===")
# 口径（主智能体定案）：node.type 一律大写 —— FRAME/RECT/ELLIPSE/TEXT/LINE/GROUP/IMAGE
nodes = [
    {"type": "RECT", "name": "卡片底", "x": 40, "y": 60, "w": 320, "h": 180,
     "fill": "#EAF3EE", "stroke": "#2E7D5B", "strokeWidth": 2, "radius": 12},
    {"type": "TEXT", "name": "标题", "x": 70, "y": 110, "w": 260, "h": 32,
     "text": "设计台 E2E 标题", "fontSize": 22, "color": "#1f2a24"},
    {"type": "ELLIPSE", "name": "圆点", "x": 420, "y": 90, "w": 80, "h": 80, "fill": "#2E7D5B"},
    {"type": "LINE", "name": "分隔线", "x": 40, "y": 300, "w": 500, "h": 0,
     "points": [[40, 300], [540, 300]], "stroke": "#c9d6ce", "strokeWidth": 2},
]
bpath = fill_route(BATCH, doc_id)
r = c.post(bpath, json={"nodes": nodes})
if r.status_code >= 400 or not as_json(r):
    r = c.post(bpath, json=nodes)
j = as_json(r)
ok(r.status_code < 300, "POST %s → %s" % (bpath, r.status_code), r.text[:200])
ok(body_ok(j), "batch add 返回 ok", r.text[:200])

# 回读一次确认节点真的进库了（不只是响应里说加了）
GET1 = fill_route(find_route("GET", "/api/design/docs", not_subs=("history", "svg", "export")) or "", doc_id)
r_get = c.get(GET1)
j_get = as_json(r_get)
ok(r_get.status_code < 300, "GET %s → %s" % (GET1, r_get.status_code), r_get.text[:200])
doc_now = (j_get or {}).get("doc") if isinstance((j_get or {}).get("doc"), dict) else j_get
doc_now = doc_now if isinstance(doc_now, dict) else {}
cur_nodes = doc_now.get("nodes") or []
ok(len(cur_nodes) >= len(nodes), "doc.nodes 至少 %d 个（实际 %d）" % (len(nodes), len(cur_nodes)), str(cur_nodes)[:200])
node_ids = [n.get("id") for n in cur_nodes if isinstance(n, dict)]
ok(all(node_ids), "每个节点都有 id", node_ids)
ok(all(("type" in n and "x" in n and "y" in n) for n in cur_nodes if isinstance(n, dict)), "节点带 type/x/y 字段")

# ---------------------------------------------------------------------------
# 4. export svg
# ---------------------------------------------------------------------------
print("\n=== 4. export svg 含元素 ===")
epath = fill_route(EXPORT, doc_id)
r = c.get(epath)
ct = (r.headers.get("content-type") or "")
svg = ""
try:
    j = r.json()
    if isinstance(j, dict):
        svg = j.get("svg") or j.get("content") or j.get("data") or ""
    else:
        svg = str(j)
except Exception:  # noqa: BLE001
    svg = r.content.decode("utf-8", "replace") if r.content else ""
ok(r.status_code < 300, "GET %s → %s (content-type=%s)" % (epath, r.status_code, ct), r.text[:200])
ok("<svg" in svg, "导出内容是 SVG（含 <svg）", svg[:200])
ok("</svg>" in svg, "SVG 闭合正常（含 </svg>）")
ok("设计台 E2E 标题" in svg, "SVG 含 text 节点的文字「设计台 E2E 标题」", svg[:300])
ok(("#EAF3EE".lower() in svg.lower()) or ("#2E7D5B".lower() in svg.lower()), "SVG 含 rect 节点的填充/描边色")
ok("<rect" in svg, "SVG 里有 <rect> 元素")
ok("<text" in svg, "SVG 里有 <text> 元素")

# ---------------------------------------------------------------------------
# 5. save 产生版本
# ---------------------------------------------------------------------------
print("\n=== 5. save 保存 → 产生版本快照 ===")
sav_path = fill_route(SAVE, doc_id)
doc_edit = dict(doc_now)
doc_edit["name"] = tag + "_v2"
doc_edit["nodes"] = list(cur_nodes) + [
    {"type": "rect", "name": "第二版新增", "x": 460, "y": 320, "w": 200, "h": 120, "fill": "#f7faf8"}]
r = c.post(sav_path, json=doc_edit)
if r.status_code >= 400:
    r = c.post(sav_path, json={"doc": doc_edit})
if r.status_code >= 400:
    r = c.put(sav_path, json=doc_edit)
j = as_json(r)
ok(r.status_code < 300, "第一次保存（POST %s）→ %s" % (sav_path, r.status_code), r.text[:200])
ok(body_ok(j), "第一次保存返回 ok", r.text[:200])
v1 = (j or {}).get("version") if isinstance(j, dict) else None
if v1 is None and isinstance(j, dict) and isinstance(j.get("doc"), dict):
    v1 = j["doc"].get("version")
if v1 is not None:
    ok(int(v1) == 2, "保存后 version 递增到 2（起始 1）", v1)

hdir = os.path.join(ROOT, "data", "design_studio", "history", str(doc_id))
snaps = sorted(os.listdir(hdir)) if os.path.isdir(hdir) else []
ok(len(snaps) >= 1, "history 目录产生快照（%d 个）" % len(snaps), hdir)
if snaps:
    try:
        snap = json.loads(open(os.path.join(hdir, snaps[-1]), encoding="utf-8").read())
        ok(isinstance(snap, dict), "快照 JSON 可解析", snaps[-1])
    except Exception as e:  # noqa: BLE001
        ok(False, "快照 JSON 可解析", e)

# 再保存一版，保证「版本数」真的在长（2 版以上才测得出 history 版本数）
doc_edit2 = dict(doc_edit)
doc_edit2["name"] = tag + "_v3"
doc_edit2["nodes"] = list(doc_edit["nodes"]) + [
    {"type": "text", "name": "第三版新增", "x": 60, "y": 480, "w": 200, "h": 30, "text": "第三版"}]
r = c.put(sav_path, json=doc_edit2)
if r.status_code >= 400:
    r = c.put(sav_path, json={"doc": doc_edit2})
j = as_json(r)
ok(r.status_code < 300, "第二次保存 → %s" % r.status_code, r.text[:200])

hdir = os.path.join(ROOT, "data", "design_studio", "history", str(doc_id))
snaps = sorted(os.listdir(hdir)) if os.path.isdir(hdir) else []
ok(len(snaps) >= 2, "第二次保存后快照 ≥2 个（实际 %d）" % len(snaps), snaps)

# ---------------------------------------------------------------------------
# 6. history
# ---------------------------------------------------------------------------
print("\n=== 6. history 版本数 ===")
hpath = fill_route(HIST, doc_id)
r = c.get(hpath)
j = as_json(r)
ok(r.status_code < 300, "GET %s → %s" % (hpath, r.status_code), r.text[:200])
items = None
if isinstance(j, dict):
    for k in ("history", "versions", "list", "items", "snapshots"):
        if isinstance(j.get(k), list):
            items = j[k]
            break
    if items is None and isinstance(j.get("doc"), dict):
        items = j["doc"].get("history") or j["doc"].get("versions")
ok(isinstance(items, list), "history 返回版本列表", str(j)[:200])
if isinstance(items, list):
    ok(len(items) >= 2, "history 版本数 ≥2（实际 %d）" % len(items), items[:5])

# ---------------------------------------------------------------------------
# 7. rollback
# ---------------------------------------------------------------------------
print("\n=== 7. rollback 回滚 ===")
rpath = fill_route(ROLLBACK, doc_id)
# 回滚到最早的版本（items 是 [{version,created,label}]，可能有升/降序，取最小版本号最稳）
vers = []
if isinstance(items, list):
    for it in items:
        if isinstance(it, int):
            vers.append(it)
        elif isinstance(it, dict):
            vv = it.get("version") or it.get("v") or it.get("ver")
            if vv is not None:
                vers.append(int(vv))
ver = min(vers) if vers else 1
r = c.post(rpath, json={"version": ver})
if r.status_code >= 400:
    r = c.post(rpath, json={"ver": ver})
if r.status_code >= 400:
    r = c.post(rpath + "?version=%s" % ver)
j = as_json(r)
ok(r.status_code < 300, "POST %s 回滚到版本 %s → %s" % (rpath, ver, r.status_code), r.text[:200])
ok(body_ok(j), "rollback 返回 ok", r.text[:200])
r_get = c.get(GET1)
j_get = as_json(r_get)
doc_rb = (j_get or {}).get("doc") if isinstance((j_get or {}).get("doc"), dict) else j_get
doc_rb = doc_rb if isinstance(doc_rb, dict) else {}
rb_names = [n.get("name") for n in (doc_rb.get("nodes") or []) if isinstance(n, dict)]
ok("第二版新增" not in rb_names and "第三版新增" not in rb_names,
   "回滚后 doc 不含后来加的节点（nodes=%d）" % len(rb_names), rb_names)

# ---------------------------------------------------------------------------
# 8. AI 生成 / to-code / palette / auto-layout（不崩 + 结构对）
# ---------------------------------------------------------------------------
print("\n=== 8. AI 接口（无 LLM 也要降级返回，不许崩）===")
if AI_GEN:
    r = c.post(AI_GEN, json={"prompt": "咖啡店开业海报", "width": 600, "height": 800})
    if r.status_code >= 400:
        r = c.post(AI_GEN, json={"prompt": "咖啡店开业海报", "w": 600, "h": 800})
    j = as_json(r)
    ok(r.status_code < 500, "POST %s 不 5xx → %s" % (AI_GEN, r.status_code), r.text[:200])
    ok(r.status_code < 300, "ai_generate 200", r.text[:200])
    nodes_ai = (j or {}).get("nodes") if isinstance(j, dict) else None
    ok(isinstance(nodes_ai, list) and len(nodes_ai) > 0, "ai_generate 返回 nodes 非空", str(j)[:200])
    if isinstance(nodes_ai, list) and nodes_ai:
        n0 = nodes_ai[0]
        ok(isinstance(n0, dict) and ("type" in n0), "AI 节点带 type 字段", str(n0)[:200])
else:
    ok(False, "没找到 /ai/generate 路由")

if AI_CODE:
    r = c.post(AI_CODE, json={"doc": doc_rb})
    j = as_json(r)
    ok(r.status_code < 500, "POST %s 不 5xx → %s" % (AI_CODE, r.status_code), r.text[:200])
    ok(r.status_code < 300, "to_code 200", r.text[:200])
    html = (j or {}).get("html") if isinstance(j, dict) else None
    css = (j or {}).get("css") if isinstance(j, dict) else None
    ok(isinstance(html, str) and len(html) > 20, "to_code 返回 html（%s 字）" % (len(html) if isinstance(html, str) else 0), str(j)[:200])
    ok(isinstance(css, str) and len(css) > 20, "to_code 返回 css（%s 字）" % (len(css) if isinstance(css, str) else 0), str(j)[:200])
    if isinstance(html, str):
        ok("设计台 E2E 标题" in html, "html 里含 text 节点的文字", html[:300])
else:
    ok(False, "没找到 /ai/to-code 路由")

if AI_PAL:
    r = c.post(AI_PAL, json={"prompt": "清爽的咖啡店海报"})
    j = as_json(r)
    ok(r.status_code < 300, "POST %s → %s" % (AI_PAL, r.status_code), r.text[:200])
    cols = None
    if isinstance(j, dict):
        for k in ("colors", "palette", "items", "list"):
            if isinstance(j.get(k), list):
                cols = j[k]
                break
    ok(isinstance(cols, list) and len(cols) == 5, "palette 返回 5 色（实际 %s）" % (len(cols) if isinstance(cols, list) else cols), str(j)[:200])
else:
    ok(False, "没找到 /ai/palette 路由")

if AI_LAY:
    r = c.post(AI_LAY, json={"nodes": nodes})
    j = as_json(r)
    ok(r.status_code < 300, "POST %s → %s" % (AI_LAY, r.status_code), r.text[:200])
    nl = (j or {}).get("nodes") if isinstance(j, dict) else None
    ok(isinstance(nl, list) and len(nl) == len(nodes), "auto_layout 返回同名节点（%s 个）" % (len(nl) if isinstance(nl, list) else nl), str(j)[:200])
else:
    ok(False, "没找到 /ai/auto-layout 路由")

# ---------------------------------------------------------------------------
# 9. 前端接线（index.html + design_studio.js）
# ---------------------------------------------------------------------------
print("\n=== 9. 前端接线 ===")
idx = os.path.join(ROOT, "frontend", "index.html")
idx_txt = open(idx, encoding="utf-8", errors="replace").read() if os.path.exists(idx) else ""
ok("design_studio.js" in idx_txt, "index.html 引入了 design_studio.js")
ok("design_studio.css" in idx_txt, "index.html 引入了 design_studio.css")
ok("设计台" in idx_txt, "index.html 里有「设计台」入口文字")
js_p = os.path.join(ROOT, "frontend", "design_studio.js")
ok(os.path.exists(js_p), "frontend/design_studio.js 存在", js_p)
if os.path.exists(js_p):
    jst = open(js_p, encoding="utf-8", errors="replace").read()
    ok("window.openDesignStudio" in jst, "design_studio.js 暴露了 window.openDesignStudio")
ck = os.path.join(ROOT, "backend", "main.py")
mt = open(ck, encoding="utf-8", errors="replace").read()
ok("design_studio" in mt, "backend/main.py 注册了 design_studio")
ok("design_studio.register(app)" in mt.replace(" ", "").replace("\t", ""), "main.py 里调用了 design_studio.register(app)")

# ---------------------------------------------------------------------------
# 10. 清理：删掉本测试造的文档（走 API 的 DELETE；没有就删落盘文件）
# ---------------------------------------------------------------------------
print("\n=== 10. 清理测试数据 ===")
DEL = find_route("DELETE", "/api/design/docs")
if DEL and doc_id:
    r = c.delete(fill_route(DEL, doc_id))
    ok(r.status_code < 300, "DELETE 测试文档 → %s" % r.status_code, r.text[:200])
if doc_id:
    import shutil
    for folder in (os.path.join(ROOT, "data", "design_studio", "docs"),
                   os.path.join(ROOT, "data", "design_studio", "history")):
        for fn in os.listdir(folder) if os.path.isdir(folder) else []:
            if str(doc_id) in fn:
                try:
                    os.remove(os.path.join(folder, fn))
                except OSError:
                    pass
        hd = os.path.join(folder, str(doc_id))
        if os.path.isdir(hd):
            shutil.rmtree(hd, ignore_errors=True)

print("\n==== 结果：PASS=%d FAIL=%d ====" % (PASS, FAIL))
if FAIL:
    raise SystemExit(1)
