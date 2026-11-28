# -*- coding: utf-8 -*-
"""真实接入冒烟：从 npm 拉官方的 MCP 服务器，走完整链路（npx → 握手 → 列工具 → 调用）。

⚠️ 这是**真联网**的脚本，只在手动排查时跑，不进回归集。
   首次运行 npx 要下载包，可能慢；跑完进程会被 stop_all 收掉。
"""
import os
import sys
import tempfile
import time

_HERE = os.path.dirname(os.path.abspath(__file__))
_ROOT = os.path.dirname(os.path.dirname(_HERE))
if _ROOT not in sys.path:
    sys.path.insert(0, _ROOT)

os.environ["MM_DATA_DIR"] = tempfile.mkdtemp(prefix="mm_mcp_real_")

from backend import mcp                                  # noqa: E402

t0 = time.time()
spec = mcp.upsert_server({
    "name": "everything",
    "transport": "stdio",
    "command": "npx",
    "args": ["-y", "@modelcontextprotocol/server-everything"],
    "timeout": 40,
})
sid = spec["id"]
print("注册:", sid)
try:
    tools = mcp.list_tools(sid, refresh=True, timeout=40)
    print("工具数: %d  耗时 %.1fs" % (len(tools), time.time() - t0))
    print("工具名:", [t["name"] for t in tools][:14])
    if any(t["name"] == "echo" for t in tools):
        r = mcp.call_tool(sid, "echo", {"message": "你好，MCP"}, timeout=30)
        print("echo 返回:", str(r)[:300])
    # 顺便验一下 schema 转换
    sch = mcp.schemas_for_round("给我回显一句话")
    print("注入 schema:", [s["function"]["name"] for s in sch][:6])
except Exception as e:                                   # noqa: BLE001
    print("失败:", type(e).__name__, e)
finally:
    mcp.stop_all()
