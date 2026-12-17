# -*- coding: utf-8 -*-
"""回归：http 连接层的 WinError 10061「积极拒绝」要翻成能照做的一句话。

背景（2026-12-18）：用户看到「由于目标计算机积极拒绝」不知所以 ——
其实只是本机 27420（KuroCat 本地服务）没程序在监听。
"""
from __future__ import annotations

import os
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__)))))
import backend.mcp as mcp  # noqa: E402


class _Refused(Exception):
    winerror = 10061

    def __str__(self):
        return "[WinError 10061] 由于目标计算机积极拒绝，无法连接。"


class _Timeout(Exception):
    winerror = 10060

    def __str__(self):
        return "timed out"


def run():
    m = mcp._http_conn_hint("http://127.0.0.1:27420/mcp", _Refused())
    assert "10061" in m and "127.0.0.1:27420" in m and "没有程序在监听" in m, m
    assert "本地应用" in m, m

    m2 = mcp._http_conn_hint("https://example.com/mcp", _Refused())
    assert "example.com:443" in m2 and "端口" in m2, m2

    m3 = mcp._http_conn_hint("https://worldmonitor.app/mcp", _Timeout())
    assert "10060" in m3 and "超时" in m3, m3

    print("ok: 10061/10060 提示文案正确")


if __name__ == "__main__":
    run()
