# -*- coding: utf-8 -*-
"""MCP 与工具层的接线测试 —— 验证 make_schemas 注入 / dispatch 路由真的通。

与 test_mcp_20261128.py 的分工：
  · 那个测的是 mcp.py 自己的协议实现；
  · 这个测的是"接进 tools.py 之后，模型那边看到的东西对不对"。
"""
import os
import sys
import tempfile

_HERE = os.path.dirname(os.path.abspath(__file__))
_ROOT = os.path.dirname(os.path.dirname(_HERE))
if _ROOT not in sys.path:
    sys.path.insert(0, _ROOT)

os.environ["MM_DATA_DIR"] = tempfile.mkdtemp(prefix="mm_mcp_int_")

from backend import mcp                                  # noqa: E402
from backend import tools                                # noqa: E402

PASS, FAIL = [], []


def ok(name, cond, detail=""):
    (PASS if cond else FAIL).append((name, detail))
    line = ("PASS " if cond else "FAIL ") + name
    if detail and not cond:
        line += " | " + str(detail)
    print(line)


spec = mcp.upsert_server({
    "name": "接线测试",
    "transport": "stdio",
    "command": sys.executable,
    "args": [os.path.join(_HERE, "_fake_mcp_server.py")],
    "enabled": True,
})
sid = spec["id"]
mcp.list_tools(sid)
full_echo = mcp.make_name(sid, "echo")

# ---- 1 内置工具一个都没少 ----
base = tools.make_schemas()
base_names = [s["function"]["name"] for s in base]
builtin = [n for n in base_names if not n.startswith("mcp_")]
ok("内置工具仍在（>30 个）", len(builtin) > 30, str(len(builtin)))

# ---- 2 MCP 工具被注入 ----
mcp_names = [n for n in base_names if n.startswith("mcp_")]
ok("MCP 工具已注入", full_echo in mcp_names, str(mcp_names))

# ---- 3 带 text 时走向量路由 ----
sch2 = tools.make_schemas(mcp_text="帮我把两个数字加起来")
n2 = [s["function"]["name"] for s in sch2]
hit_add = [x for x in n2 if x.endswith("__add")]
ok("向量路由挑中了 add", bool(hit_add), str([x for x in n2 if x.startswith("mcp_")]))

# ---- 4 dispatch 真的转给 mcp ----
r = tools.dispatch(full_echo, {"text": "集成测试"}, [], {})
ok("dispatch 路由到 MCP", r == "echo: 集成测试", r)

# ---- 5 不存在的 mcp 工具不会崩 ----
r = tools.dispatch("mcp_不存在的__tool", {}, [], {})
ok("未知 mcp 工具给可读错误", isinstance(r, str) and "[工具执行失败]" in r, str(r)[:120])

# ---- 6 内置工具没被 MCP 分支抢走 ----
r = tools.dispatch("get_time", {}, [], {})
ok("内置 get_time 正常", ":" in str(r), str(r))

# ---- 7 schema 结构合法（模型能直接吃）----
bad = [s for s in sch2 if not isinstance(s.get("function", {}).get("parameters"), dict)]
ok("schema 结构合法", not bad, str(len(bad)))

mcp.stop_all()
print("\n通过 %d / 失败 %d" % (len(PASS), len(FAIL)))
if FAIL:
    for n, d in FAIL:
        print("  FAIL:", n, "|", d)
    sys.exit(1)
