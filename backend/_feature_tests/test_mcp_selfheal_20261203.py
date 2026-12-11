# -*- coding: utf-8 -*-
"""回归：旧配置里「CLI 客户端型 npm 包按 stdio 存」的自动纠正。

2026-12-03 用户实测：worldmonitor 接入失败（读流已关闭）。包本身是 CLI
客户端，配置已经按 stdio 存进 servers.json —— 光改安装逻辑救不回来，
load_servers() 读到时就地改成 http 并落盘。

本测试用临时目录，不碰真实 servers.json、不启动进程、不联网。
"""
import json
import os
import sys
import tempfile

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(os.path.dirname(HERE))
if ROOT not in sys.path:
    sys.path.insert(0, ROOT)

from backend import mcp as M           # noqa: E402

FAILS = []


def check(cond, msg):
    print(("  ok   " if cond else "  FAIL ") + msg)
    if not cond:
        FAILS.append(msg)


tmp = tempfile.mkdtemp(prefix="mcpheal_")
servers_path = os.path.join(tmp, "servers.json")
M._servers_path = lambda: servers_path          # noqa: SLF001

bad = {
    "servers": [
        {"id": "npm_worldmonitor", "name": "worldmonitor", "transport": "stdio",
         "command": "E:\\nodejs\\node.EXE",
         "args": [M.npm_local_entry("worldmonitor") or ""],
         "env": {}, "timeout": 60, "enabled": True, "auto": True,
         "hub_key": "npm:worldmonitor", "pkg": "worldmonitor", "runtime": "npm"},
        {"id": "time", "name": "时间与时区", "transport": "stdio",
         "command": "python", "args": ["-m", "mcp_server_time"], "env": {},
         "timeout": 60, "enabled": True, "auto": True,
         "hub_key": "time", "pkg": "mcp-server-time", "runtime": "pypi"},
    ]
}
with open(servers_path, "w", encoding="utf-8") as f:
    json.dump(bad, f, ensure_ascii=False)

print("== 第一次读配置：worldmonitor 应被纠正成 http ==")
got = {s["id"]: s for s in M.load_servers()}
wm = got.get("npm_worldmonitor") or {}
print("  worldmonitor ->", {k: wm.get(k) for k in ("transport", "url", "command")})
check(wm.get("transport") == "http", "transport 改成 http")
check(wm.get("url") == "https://worldmonitor.app/mcp", "url 指向远端 MCP 端点")
check(not wm.get("command"), "去掉 command（不再去起进程）")
check(not wm.get("args"), "去掉 args")

print("== 落盘后再读：结果必须已持久化且幂等 ==")
with open(servers_path, encoding="utf-8") as f:
    disk = {s["id"]: s for s in json.load(f)["servers"]}
check(disk.get("npm_worldmonitor", {}).get("transport") == "http",
      "文件里已经是 http（重启后不会退回 stdio）")
again = {s["id"]: s for s in M.load_servers()}
check(again.get("npm_worldmonitor", {}).get("url") == "https://worldmonitor.app/mcp",
      "再读一次仍是同一个 url（幂等）")

print("== 别的插件不能被误伤 ==")
t = got.get("time") or {}
check(t.get("transport") == "stdio", "pypi 插件 time 仍是 stdio")
check(bool(t.get("command")) and "windowsapps" not in str(t.get("command")).lower(),
      "time 的启动命令仍是可用的 python 解释器（原有自愈，未被改成 http）")

print("\n结果：%s" % ("全部通过" if not FAILS else "失败 %d 项：%s" % (len(FAILS), FAILS)))
sys.exit(1 if FAILS else 0)
