# -*- coding: utf-8 -*-
"""Ardot MCP 配置 + MCP 调用过程前端显示 的回归测试（2026-12-26）。

用户要求：
  1) 配好 ardot-remote（http，https://ardot.tencent.com/mcp）并让前端 MCP 面板能看到它；
  2) 调用 MCP（例如用 MCP 生成图片）时，前端要显示生成过程的详情或动画。

跑法：python backend/_feature_tests/test_mcp_live_ui_20261226.py
"""
from __future__ import annotations

import io
import json
import os
import sys

sys.path.insert(0, __file__.rsplit("backend", 1)[0])
sys.stdout = io.TextIOWrapper(sys.stdout.buffer, encoding="utf-8", errors="replace")

from backend import mcp, main

ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
PASS = 0
FAIL = 0


def ok(cond, msg):
    global PASS, FAIL
    if cond:
        PASS += 1
        print("  PASS", msg)
    else:
        FAIL += 1
        print("  FAIL", msg)


print("1. servers.json 里有 ardot-remote（http）")
items = mcp.load_servers()
hit = [s for s in items if s.get("id") == "ardot-remote"]
ok(len(hit) == 1, "找到 ardot-remote 这一条")
s0 = hit[0] if hit else {}
ok(s0.get("transport") == "http", "transport = http")
ok(s0.get("url") == "https://ardot.tencent.com/mcp", "url 正确")
ok(bool(s0.get("enabled")) is True, "enabled = True")

print("2. status()（前端 MCP 面板的数据源）能看到它")
st = mcp.status()
row = [x for x in st.get("servers", []) if x.get("id") == "ardot-remote"]
ok(len(row) == 1, "status 里有 ardot-remote")
ok(row and row[0].get("transport") == "http" and row[0].get("url", "").endswith("/mcp"),
   "status 里的 url/transport 正确")

print("3. mcp_tool_meta：只给 MCP 工具返回展示信息")
ok(main.mcp_tool_meta("generate_image") == {}, "非 MCP 工具返回空")
mm = main.mcp_tool_meta("mcp_fetch__fetch")
ok(isinstance(mm, dict) and mm.get("server") and mm.get("tool") == "fetch",
   "MCP 工具返回 server/tool：%s" % (mm,))

print("4. 前端：MCP 调用过程详情 + 动画已接上")
app = open(os.path.join(ROOT, "frontend", "app.js"), encoding="utf-8", errors="ignore").read()
ok("mcp-live" in app, "app.js 有 .mcp-live 详情行")
ok("finishMcpLives" in app, "app.js 有收尾函数 finishMcpLives")
ok("obj.tool_end" in app, "app.js 处理 tool_end 事件")
css = open(os.path.join(ROOT, "frontend", "style.css"), encoding="utf-8", errors="ignore").read()
ok(".mcp-live" in css and "@keyframes mcpPulse" in css, "style.css 有脉冲动画")
mainpy = open(os.path.join(ROOT, "backend", "main.py"), encoding="utf-8", errors="ignore").read()
ok('"tool_end"' in mainpy, "后端会下发 tool_end")
ok('"mcp": _mm' in mainpy or '_ts["mcp"]' in mainpy, "tool_start 里带 mcp 信息")

print("\n结果：%d 通过 / %d 失败" % (PASS, FAIL))
sys.exit(1 if FAIL else 0)
