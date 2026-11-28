# -*- coding: utf-8 -*-
"""一个最小可用的 MCP stdio 服务器 —— **只用于测试**，不参与产品功能。

为什么要它：验证 MCP 接入必须真跑一遍完整协议（initialize → tools/list →
tools/call），而 GitHub 上现成的服务器都要 npx/node、还要联网下包。
本机不一定有 node，也不该让回归测试依赖外网。所以自己写一个纯标准库的
MCP 服务器，协议行为严格按规范来（含 notifications/initialized、错误码）。

用法（就是任何 MCP 客户端的 stdio 配置）：
    command = python
    args    = [<这个文件的绝对路径>]
"""
import json
import sys

TOOLS = [
    {
        "name": "echo",
        "description": "回显一段文字。用来测试连通性和参数传递。",
        "inputSchema": {
            "type": "object",
            "properties": {"text": {"type": "string", "description": "要回显的文字"}},
            "required": ["text"],
        },
    },
    {
        "name": "add",
        "description": "把两个数字相加并返回结果。用来测试结构化参数。",
        "inputSchema": {
            "type": "object",
            "properties": {
                "a": {"type": "number", "description": "第一个数"},
                "b": {"type": "number", "description": "第二个数"},
            },
            "required": ["a", "b"],
        },
    },
    {
        "name": "boom",
        "description": "故意报错的工具，用来验证错误处理路径。",
        "inputSchema": {"type": "object", "properties": {}},
    },
]


def _send(obj):
    sys.stdout.write(json.dumps(obj, ensure_ascii=False) + "\n")
    sys.stdout.flush()


def main():
    for line in sys.stdin:
        line = line.strip()
        if not line:
            continue
        try:
            msg = json.loads(line)
        except Exception:
            continue
        mid = msg.get("id")
        method = msg.get("method")
        params = msg.get("params") or {}

        if method == "initialize":
            _send({"jsonrpc": "2.0", "id": mid, "result": {
                "protocolVersion": "2025-06-18",
                "capabilities": {"tools": {}},
                "serverInfo": {"name": "fake-mcp", "version": "0.1"},
            }})
        elif method == "notifications/initialized":
            continue                      # 通知没有 id，不回
        elif method == "tools/list":
            _send({"jsonrpc": "2.0", "id": mid, "result": {"tools": TOOLS}})
        elif method == "tools/call":
            name = params.get("name")
            args = params.get("arguments") or {}
            if name == "echo":
                _send({"jsonrpc": "2.0", "id": mid, "result": {
                    "content": [{"type": "text", "text": "echo: %s" % args.get("text", "")}]}})
            elif name == "add":
                try:
                    s = float(args.get("a", 0)) + float(args.get("b", 0))
                except Exception:
                    _send({"jsonrpc": "2.0", "id": mid, "result": {
                        "content": [{"type": "text", "text": "参数不是数字"}], "isError": True}})
                    continue
                _send({"jsonrpc": "2.0", "id": mid, "result": {
                    "content": [{"type": "text", "text": "%g" % s}]}})
            elif name == "boom":
                _send({"jsonrpc": "2.0", "id": mid, "result": {
                    "content": [{"type": "text", "text": "我故意炸了"}], "isError": True}})
            else:
                _send({"jsonrpc": "2.0", "id": mid, "error": {
                    "code": -32602, "message": "unknown tool: %s" % name}})
        else:
            if mid is not None:
                _send({"jsonrpc": "2.0", "id": mid, "error": {
                    "code": -32601, "message": "unknown method: %s" % method}})


if __name__ == "__main__":
    main()
