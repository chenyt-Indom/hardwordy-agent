# -*- coding: utf-8 -*-
"""MCP 接入回归测试 —— 真跑完整协议，不 mock。

隔离：开头把 MM_DATA_DIR 指向临时目录，测试用的服务器/缓存全落在临时盘，
真实 data/mcp/servers.json 一个字都不会被改。

跑法：py -3 backend/_feature_tests/test_mcp_20261128.py
"""
import os
import sys
import tempfile
import time

_HERE = os.path.dirname(os.path.abspath(__file__))
_ROOT = os.path.dirname(os.path.dirname(_HERE))
if _ROOT not in sys.path:
    sys.path.insert(0, _ROOT)

# ⚠️ 必须在 import backend.* 之前设置，否则 config.data_root() 会指到真实目录
os.environ["MM_DATA_DIR"] = tempfile.mkdtemp(prefix="mm_mcp_test_")

from backend import mcp                                  # noqa: E402

PASS, FAIL = [], []


def ok(name, cond, detail=""):
    (PASS if cond else FAIL).append((name, detail))
    line = ("PASS " if cond else "FAIL ") + name
    if detail and not cond:
        line += " | " + str(detail)
    print(line)


FAKE = os.path.join(_HERE, "_fake_mcp_server.py")

# ---- 1 注册 ----
spec = mcp.upsert_server({
    "name": "测试服务器",
    "transport": "stdio",
    "command": sys.executable,
    "args": [FAKE],
    "enabled": True, "auto": True, "timeout": 30,
})
sid = spec["id"]
ok("注册服务器", bool(sid), sid)

# ---- 2 发现工具 ----
tools = mcp.list_tools(sid)
names = [t["name"] for t in tools]
ok("tools/list 返回 3 个工具", names == ["echo", "add", "boom"], str(names))

# ---- 3 调用 ----
r = mcp.call_tool(sid, "echo", {"text": "你好"})
ok("tools/call echo", r == "echo: 你好", r)

r = mcp.call_tool(sid, "add", {"a": 3, "b": 4.5})
ok("tools/call add", r == "7.5", r)

r = mcp.call_tool(sid, "boom", {})
ok("isError 带失败前缀", r.startswith("[工具执行失败]"), r)

r = mcp.call_tool(sid, "nope", {})
ok("未知工具报错", r.startswith("[工具执行失败]"), r)

# ---- 4 名字映射 ----
full = mcp.make_name(sid, "echo")
ok("名字映射可反解", mcp.resolve(full) == (sid, "echo"), str(mcp.resolve(full)))
ok("工具名带 mcp_ 前缀", full.startswith("mcp_"), full)

# ---- 5 schema ----
sch = mcp.schemas_for_round("")
ok("schema 生成", len(sch) >= 3
   and all(s["function"]["name"].startswith("mcp_") for s in sch), str(len(sch)))
ok("schema 参数透传", any(s["function"]["parameters"].get("required") == ["text"]
                          for s in sch), "no required=[text]")

# ---- 6 dispatch ----
txt = mcp.dispatch(full, {"text": "dispatch 测试"}, [], {})
ok("dispatch 调通", txt == "echo: dispatch 测试", txt)

# ---- 7 进程常驻 ----
t0 = time.time(); mcp.call_tool(sid, "echo", {"text": "a"}); d1 = time.time() - t0
t0 = time.time(); mcp.call_tool(sid, "echo", {"text": "b"}); d2 = time.time() - t0
ok("进程常驻（第二次明显更快）", d2 < 0.5, "first=%.3fs second=%.3fs" % (d1, d2))

# ---- 8 向量路由 ----
try:
    from backend import embed
    av = bool(embed.available())
except Exception as e:                                   # noqa: BLE001
    av = False
    print("embed 探测异常：", e)
if av:
    hits = mcp.route("帮我把两个数字加起来")
    ok("向量路由命中 add", any(h["tool"] == "add" for h in hits), str(hits))
    hits2 = mcp.route("回显一段文字")
    ok("向量路由命中 echo", any(h["tool"] == "echo" for h in hits2), str(hits2))
else:
    print("SKIP 向量路由（embedding 后端不可用）")

# ---- 9 停用 / 启用 ----
mcp.upsert_server({"id": sid, "enabled": False})
r = mcp.call_tool(sid, "echo", {"text": "x"})
ok("停用后拒绝调用", "已停用" in r, r)
mcp.upsert_server({"id": sid, "enabled": True})
r = mcp.call_tool(sid, "echo", {"text": "x"})
ok("重新启用后能调", r == "echo: x", r)

# ---- 10 删除 ----
mcp.delete_server(sid)
ok("删除后不可解析", mcp.resolve(full) is None, str(mcp.resolve(full)))
ok("删除后工具缓存清掉", mcp.cached_tools(sid) == [], str(mcp.cached_tools(sid)))

# ---- 11 错误命令要给出可读原因 ----
s2 = mcp.upsert_server({"name": "坏服务器", "transport": "stdio",
                        "command": "这个命令不存在_xyz", "args": []})
try:
    mcp.list_tools(s2["id"], refresh=True)
    ok("错误命令要报错", False, "居然成功了")
except Exception as e:                                   # noqa: BLE001
    ok("错误命令报错清晰", "找不到命令" in str(e), str(e)[:150])
mcp.delete_server(s2["id"])

mcp.stop_all()

print("\n通过 %d / 失败 %d" % (len(PASS), len(FAIL)))
if FAIL:
    for n, d in FAIL:
        print("  FAIL:", n, "|", d)
    sys.exit(1)
