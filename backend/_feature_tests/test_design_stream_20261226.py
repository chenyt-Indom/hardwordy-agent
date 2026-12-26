# -*- coding: utf-8 -*-
"""回归测试：设计台「直播式生成」（ai_generate_stream，2026-12-26）

用户 2026-12-26：「我不只是要回放勾勒过程，我还要直播勾勒过程」。
本次新增：
  · backend/design_ai.py  ai_generate_stream(prompt, W, H) —— 增量解析、逐节点 yield
  · backend/design_studio.py   POST /api/design/ai/generate/stream（SSE）
  · frontend/design_studio.js   aiStreamGenerate + liveAppend + 直播条

跑法：python test_design_stream_20261226.py
"""
import io
import os
import sys

sys.stdout = io.TextIOWrapper(sys.stdout.buffer, encoding="utf-8", errors="replace")

ROOT = os.path.dirname(os.path.abspath(__file__))
for _up in range(4):
    if os.path.exists(os.path.join(ROOT, "backend", "main.py")):
        break
    ROOT = os.path.dirname(ROOT)
if ROOT not in sys.path:
    sys.path.insert(0, ROOT)

PASS = 0
FAIL = 0


def ok(name, cond, extra=""):
    global PASS, FAIL
    if cond:
        PASS += 1
        print("PASS  %s  %s" % (name, extra))
    else:
        FAIL += 1
        print("FAIL  %s  %s" % (name, extra))


try:
    from backend import design_ai as DAI
except Exception as _e:  # noqa: BLE001
    print("FAIL  导入 design_ai 失败：%r" % (_e,))
    sys.exit(2)

# ---- A. 增量 JSON 解析器 ----
objs, rest = DAI._take_json_objects('{"a":1}{"b":')
ok("A1 只取已闭合的对象", len(objs) == 1 and objs[0] == '{"a":1}', str(objs))
ok("A2 未闭合的尾巴留着", rest == '{"b":', repr(rest))
objs2, rest2 = DAI._take_json_objects('{"t":"有}括号{的字符串"}{"x":2}')
ok("A3 字符串里的括号不误判", len(objs2) == 2, str(len(objs2)))

# ---- B. 事件流（有 key 走 LLM 直播 / 没 key 走本地逐条发，两条都要通）----
evs = list(DAI.ai_generate_stream("雪山滑雪海报", 900, 1200))
types = [e.get("type") for e in evs]
n_node = types.count("node")
n_done = types.count("done")
ok("B1 至少吐出 3 个 node 事件", n_node >= 3, "n=%d" % n_node)
ok("B2 有且只有一个 done 事件", n_done == 1, "n=%d" % n_done)
ok("B3 done 排在最后", types and types[-1] == "done", str(types[-3:]))
dn = evs[-1].get("nodes") or []
ok("B4 done 带完整节点表", len(dn) >= 3, "n=%d" % len(dn))
ok("B5 节点 type 一律大写（契约）",
   all(str(n.get("type") or "").isupper() for n in dn[:5]), str([n.get("type") for n in dn[:5]]))
ok("B6 node 事件里带 i 序号", all(isinstance(e.get("i"), int) and e["i"] >= 1
                                    for e in evs if e.get("type") == "node"))

# ---- C. 无 key 时的本地降级也要逐条吐 ----
try:
    from backend import keyvault as KV
    _orig = KV.get_key
    KV.get_key = lambda *a, **k: ""
    evs2 = list(DAI.ai_generate_stream("咖啡店开业海报", 600, 800))
    KV.get_key = _orig
    t2 = [e.get("type") for e in evs2]
    ok("C1 降级路径有 start 事件", "start" in t2, str(t2[:3]))
    ok("C2 降级路径逐条 node + done", t2.count("node") >= 3 and t2[-1] == "done",
       "node=%d" % t2.count("node"))
except Exception as _e:  # noqa: BLE001
    ok("C1 降级路径可跑", False, repr(_e))

# ---- D. 路由已注册 ----
try:
    import backend.main as M
    paths = [getattr(r, "path", "") for r in M.app.routes]
    ok("D1 SSE 路由已注册", "/api/design/ai/generate/stream" in paths)
except Exception as _e:  # noqa: BLE001
    ok("D1 SSE 路由已注册", False, repr(_e))

# ---- E. 前端接上了 ----
JS = open(os.path.join(ROOT, "frontend", "design_studio.js"), encoding="utf-8", errors="ignore").read()
ok("E1 前端调 stream 端点", "/ai/generate/stream" in JS)
ok("E2 有逐节点落笔函数", "function liveAppend" in JS and "ds-live-in" in JS)
ok("E3 有直播条", "ds-live-bar" in JS)
ok("E4 流式失败会回退老接口", "apiAiGenerate(prompt, W, H)" in JS)

print("\n==== 汇总 ====\nPASS=%d  FAIL=%d" % (PASS, FAIL))
sys.exit(1 if FAIL else 0)
