# -*- coding: utf-8 -*-
"""回归：npm 包「是不是 stdio MCP 服务器」的体检 + CLI 客户端改 http 接入。

2026-12-03 用户实测：市场里点 worldmonitor → 「握手失败：MCP 进程读流已关闭
（进程还在但没回话，可能是首次下载依赖太慢）」。真实原因不是下载慢，而是
worldmonitor 是个**命令行客户端**（HTTP 调远端 /mcp），stdio 起它只会打印
帮助文本就退出。

本测试只读文件、不启动任何进程、不联网：
  A. worldmonitor 必须被判成 cli，并提取到 https://worldmonitor.app/mcp
  B. 真正的 stdio 服务器包（memory / fetch / everything）不能被误判成 cli
  C. install() 的 http 兜底分支必须真的产出 transport=http 的配置
"""
import os
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(os.path.dirname(HERE))
if ROOT not in sys.path:
    sys.path.insert(0, ROOT)

from backend import mcp as M           # noqa: E402
from backend import mcp_hub as H       # noqa: E402

FAILS = []


def check(cond, msg):
    print(("  ok   " if cond else "  FAIL ") + msg)
    if not cond:
        FAILS.append(msg)


print("== A. worldmonitor 应被判成 CLI 客户端 ==")
entry = M.npm_local_entry("worldmonitor")
print("  entry:", entry)
check(bool(entry), "worldmonitor 入口文件存在")
if entry:
    kind = H.npm_package_kind("worldmonitor", entry)
    print("  kind:", kind)
    check(kind.get("kind") == "cli", "worldmonitor 判为 cli（不是 stdio 服务器）")
    check(kind.get("mcp_url") == "https://worldmonitor.app/mcp",
          "提取到远端 MCP 端点 https://worldmonitor.app/mcp")
    check(kind.get("auth_header") == "X-WorldMonitor-Key",
          "提取到鉴权头 X-WorldMonitor-Key")

print("== B. 真正的 stdio 服务器不能被误判 ==")
for pkg in ("@modelcontextprotocol/server-memory", "@modelcontextprotocol/server-fetch",
            "@modelcontextprotocol/server-everything"):
    e = M.npm_local_entry(pkg)
    if not e:
        print("  skip（未安装）:", pkg)
        continue
    k = H.npm_package_kind(pkg, e)
    print("  %s -> %s" % (pkg, k.get("kind")))
    check(k.get("kind") == "server", "%s 判为 server" % pkg)

print("== C. install 的 http 兜底必须真的写出 http 配置 ==")
written = {}


def fake_upsert(spec):
    written.update(spec)
    spec = dict(spec)
    spec.setdefault("id", "npm_worldmonitor")
    return spec


_orig_upsert = M.upsert_server
_orig_list = M.list_tools
_orig_install = M.npm_install_local
try:
    M.upsert_server = fake_upsert
    M.list_tools = lambda sid, refresh=False, timeout=0: [
        {"name": "get_sources", "description": "stub"}]
    M.npm_install_local = lambda pkg, timeout=0: entry
    r = H.install("npm:worldmonitor")
finally:
    M.upsert_server = _orig_upsert
    M.list_tools = _orig_list
    M.npm_install_local = _orig_install

print("  install ->", {k: r.get(k) for k in ("ok", "error", "count")})
print("  写入的配置 ->", {k: written.get(k) for k in ("transport", "url", "headers")})
check(bool(r.get("ok")), "install 成功（不再报读流已关闭）")
check(written.get("transport") == "http", "配置写成 transport=http")
check(written.get("url") == "https://worldmonitor.app/mcp", "配置 url 指向远端 MCP")
check(not written.get("command"), "http 配置里不再带 command（不会去起进程）")

print("\n结果：%s" % ("全部通过" if not FAILS else "失败 %d 项：%s" % (len(FAILS), FAILS)))
sys.exit(1 if FAILS else 0)
