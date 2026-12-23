# -*- coding: utf-8 -*-
"""自测：DeepSeek 写超时（The write operation timed out）→ 压上下文 + 重试。

复现 2026-12-24 中层领导·2组 的报错：
  DeepSeekError: 连接 DeepSeek 失败：('Connection aborted.',
  TimeoutError('The write operation timed out'))
期望：前 2 次 post 抛该异常 → 走「压上下文 + 退避」重试 → 第 3 次成功。
"""
import sys
import os

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__)))))

import requests

from backend import deepseek_client as dc


class FakeResp:
    status_code = 200

    def iter_lines(self, decode_unicode=False):
        yield 'data: {"choices":[{"delta":{"content":"ok"}}]}'
        yield 'data: [DONE]'

    def close(self):
        pass


class FakeSession:
    def __init__(self, fail_times=2):
        self.calls = 0
        self.fail_times = fail_times

    def post(self, *a, **kw):
        self.calls += 1
        if self.calls <= self.fail_times:
            raise requests.exceptions.ConnectionError(
                TimeoutError("The write operation timed out"))
        return FakeResp()


def main():
    fs = FakeSession(fail_times=2)
    dc._session = lambda: fs
    dc.time.sleep = lambda *_: None      # 别真等

    # 造一段超预算的长工具输出，验证「压上下文」真的生效
    big = "x" * 30000
    msgs = [
        {"role": "system", "content": "sys"},
        {"role": "assistant", "content": "", "tool_calls": [
            {"id": "c1", "type": "function",
             "function": {"name": "read_file", "arguments": "{}"}}]},
        {"role": "tool", "tool_call_id": "c1", "content": big},
        {"role": "user", "content": "继续"},
    ]

    out = []
    for kind, txt in dc.chat_stream_with_tools(
            msgs, "deepseek-flash", "sk-test", [], lambda n, a: "",
            max_rounds=1, guard=None, should_stop=None, steer=None):
        out.append((kind, txt))

    assert fs.calls == 3, f"应当重试到第 3 次才成功，实际 post 了 {fs.calls} 次"
    assert len(msgs[2]["content"]) < 30000, "超时重试时应压过上下文"
    print("PASS: 写超时重试成功，post 次数 =", fs.calls,
          "｜工具输出被压到", len(msgs[2]["content"]), "字")
    print("流式输出:", out)


if __name__ == "__main__":
    main()
