# -*- coding: utf-8 -*-
"""老板中途指令「只回话、不动手」兜底 —— 回归测试（2026-12-25 用户报）

现象（协作室截图）：老板 @主智能体 发中途指令 → 主智能体只回「收到！这条我接下。」
+ 反问一句就收工，一个工具都没调（add_work / web_search 全没动）。

修法：中途指令注入后打 _whisper_armed / _steer_armed 标记；这一轮模型只输出正文、
      没调任何工具 → 代码层退回一轮，推一条「立刻调用工具」的系统提示（只兜一次）。
      本地通道（main.py /api/chat）和云端通道（deepseek_client.chat_stream_with_tools）都接。

跑法：python backend/_feature_tests/test_whisper_must_act_20261225.py
"""
import json
import os
import sys

ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
sys.path.insert(0, ROOT)

from backend import deepseek_client as DS  # noqa: E402


class _FakeResp:
    status_code = 200

    def __init__(self, lines):
        self._lines = lines

    def iter_lines(self, decode_unicode=True):
        for x in self._lines:
            yield x

    def close(self):
        pass


class _FakeSession:
    """每次 POST 都回「纯文本、无 tool_calls」的一段流 —— 复现「只回话不动手」。"""

    def __init__(self):
        self.payloads = []

    def post(self, url, headers=None, data=None, stream=None, timeout=None, proxies=None):
        self.payloads.append(json.loads(data))
        return _FakeResp([
            "data: " + json.dumps({"choices": [{"delta": {"content": "收到！这条我接下。"}}]}),
            "data: " + json.dumps({"choices": [{"delta": {}, "finish_reason": "stop"}]}),
            "data: [DONE]",
        ])


def test_cloud_channel_nudges_when_whisper_ignored():
    fake = _FakeSession()
    old = DS._session
    DS._session = lambda: fake
    try:
        calls = {"n": 0}

        def steer():
            calls["n"] += 1
            return "立刻进行，马上 @主智能体" if calls["n"] == 1 else ""

        events = list(DS.chat_stream_with_tools(
            messages=[{"role": "user", "content": "（系统提示）老板刚在协作室发来中途指令"}],
            model="deepseek-chat", api_key="sk-test",
            tools=[], tool_executor=lambda *a, **k: "{}",
            max_rounds=6, temperature=0.2, max_tokens=256,
            steer=steer,
        ))
    finally:
        DS._session = old

    assert len(fake.payloads) >= 2, "只发了 %d 次请求 —— 没退回一轮" % len(fake.payloads)
    blob = json.dumps(fake.payloads[1].get("messages") or [], ensure_ascii=False)
    assert "只回了一句话、没调用任何工具" in blob, "第 2 轮没看到「立刻调工具」的系统提示"
    assert any("动手办" in str(e) for e in events), events
    print("PASS 云端通道：中途指令只回话 → 退回一轮逼它调工具")


def test_cloud_channel_no_whisper_no_nudge():
    """没收到中途指令 → 不该凭空多退回一轮。"""
    fake = _FakeSession()
    old = DS._session
    DS._session = lambda: fake
    try:
        list(DS.chat_stream_with_tools(
            messages=[{"role": "user", "content": "普通问题"}],
            model="deepseek-chat", api_key="sk-test",
            tools=[], tool_executor=lambda *a, **k: "{}",
            max_rounds=6, temperature=0.2, max_tokens=256,
            steer=lambda: "",
        ))
    finally:
        DS._session = old
    assert len(fake.payloads) == 1, "没中途指令却多跑了 %d 轮" % len(fake.payloads)
    print("PASS 云端通道：没中途指令不误触发")


def test_local_channel_has_whisper_nudge():
    """本地通道（/api/chat）的兜底代码在位。"""
    src = open(os.path.join(ROOT, "backend", "main.py"), encoding="utf-8").read()
    for key in ("_whisper_armed = True", "_whisper_nudge_done",
                "len(used_tools) == _tools_before_round",
                "只回了一句话、没调用任何工具"):
        assert key in src, "main.py 缺 %r" % key
    print("PASS 本地通道：兜底代码在位")


if __name__ == "__main__":
    test_cloud_channel_nudges_when_whisper_ignored()
    test_cloud_channel_no_whisper_no_nudge()
    test_local_channel_has_whisper_nudge()
    print("ALL PASS")
