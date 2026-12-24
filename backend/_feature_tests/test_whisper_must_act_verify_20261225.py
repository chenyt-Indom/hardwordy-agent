# -*- coding: utf-8 -*-
"""验证员独立验证脚本 —— 老板中途指令「只回话、不动手 → 退回一轮」兜底（2026-12-25）

和已有回归测试 test_whisper_must_act_20261225.py 互相独立（不 import 它、不复用它的假流）。
全部用假 SSE：resp.iter_lines 逐条吐 "data: {...}" 行，走
backend/deepseek_client.py 的 chat_stream_with_tools() 真实解析/轮次代码。

场景：
  A  收到 steer 后模型只回正文、不调工具 → 必须再发 1 次请求；第 2 次请求的 messages
     里带「没调用任何工具」的系统提示；且只兜 1 次（总请求数 = 2）。
  A2 「只兜一次」压力测试：steer 反复有内容时，兜底提示在历史里也只出现 1 次。
  B  收到 steer 后模型调了工具 → 不退回兜底轮：第 2 次请求是「工具结果回填后的正常续轮」
     （messages 里有 role=tool，绝不是兜底提示）。
  C  对照组：没有 steer、模型只回正文 → 只发 1 次请求（不误触发）。
  D  本地通道 /api/chat（main.py）的兜底代码结构静态检查（在位的条件 / 只兜一次 / 撤回正文）。

跑法：python backend/_feature_tests/test_whisper_must_act_verify_20261225.py
"""
import json
import os
import re
import sys

ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
sys.path.insert(0, ROOT)

from backend import deepseek_client as DS  # noqa: E402

NUDGE_KEY = "没调用任何工具"          # 兜底提示里必带的一句
NUDGE_KEY2 = "只回了一句话"           # 原话「只回了一句话、没调用任何工具」
STEER_TEXT = "【老板中途指令】立刻派 add_work 去做"


class _FakeResp:
    status_code = 200

    def __init__(self, lines):
        self._lines = lines
        self.closed = False

    def iter_lines(self, decode_unicode=True):
        for x in self._lines:
            yield x

    def close(self):
        self.closed = True


def _sse_text(text, finish="stop"):
    """纯正文的 SSE 流（无 tool_calls）。"""
    return [
        "data: " + json.dumps({"choices": [{"delta": {"content": text}}]}, ensure_ascii=False),
        "data: " + json.dumps({"choices": [{"delta": {}, "finish_reason": finish}]}, ensure_ascii=False),
        "data: [DONE]",
    ]


def _sse_tool_call(call_id, name, args_obj, finish="tool_calls"):
    """OpenAI/DeepSeek 流式 tool_calls：name 在首片，arguments 分 2 片拼。"""
    a = json.dumps(args_obj, ensure_ascii=False)
    half = max(1, len(a) // 2)
    return [
        "data: " + json.dumps({"choices": [{"delta": {"tool_calls": [{
            "index": 0, "id": call_id, "type": "function",
            "function": {"name": name, "arguments": ""}}]}}]}, ensure_ascii=False),
        "data: " + json.dumps({"choices": [{"delta": {"tool_calls": [{
            "index": 0, "function": {"arguments": a[:half]}}]}}]}, ensure_ascii=False),
        "data: " + json.dumps({"choices": [{"delta": {"tool_calls": [{
            "index": 0, "function": {"arguments": a[half:]}}]}}]}, ensure_ascii=False),
        "data: " + json.dumps({"choices": [{"delta": {}, "finish_reason": finish}]}, ensure_ascii=False),
        "data: [DONE]",
    ]


class _FakeSession:
    """按脚本逐个 POST 回放：responses = [[line, ...], [line, ...]]；
    请求次数超出脚本就重复最后一条。payloads 记每次 POST 的 JSON body。"""

    def __init__(self, responses):
        self._responses = responses
        self.payloads = []

    def post(self, url, headers=None, data=None, stream=None, timeout=None, proxies=None):
        self.payloads.append(json.loads(data))
        i = len(self.payloads) - 1
        return _FakeResp(self._responses[min(i, len(self._responses) - 1)])


def _blob(payload):
    return json.dumps(payload.get("messages") or [], ensure_ascii=False)


def _run(fake, steer, max_rounds=6, tool_executor=None):
    old = DS._session
    DS._session = lambda: fake
    try:
        ev = list(DS.chat_stream_with_tools(
            messages=[{"role": "user", "content": "（系统提示）老板刚在协作室发来中途指令"}],
            model="deepseek-chat", api_key="sk-test",
            tools=[{"type": "function", "function": {
                "name": "web_search", "description": "搜一下",
                "parameters": {"type": "object", "properties": {"query": {"type": "string"}}}}}],
            tool_executor=tool_executor or (lambda *a, **k: "{}"),
            max_rounds=max_rounds, temperature=0.2, max_tokens=256,
            steer=steer,
        ))
    finally:
        DS._session = old
    return ev


def scene_a_text_only_gets_nudged():
    """A：steer 注入后模型只回正文、不调工具 → 必须退回 1 轮（且只 1 轮）。"""
    fake = _FakeSession([_sse_text("收到！这条我接下了。"), _sse_text("收到！这条我接下了。")])
    seen = {"n": 0}

    def steer():
        seen["n"] += 1
        return STEER_TEXT if seen["n"] == 1 else ""

    ev = _run(fake, steer=steer)

    assert len(fake.payloads) == 2, (
        "A 失败：期望恰好 2 次请求（原轮 + 兜底 1 轮），实际 %d 次" % len(fake.payloads))
    blob0 = _blob(fake.payloads[0])
    blob1 = _blob(fake.payloads[1])
    assert NUDGE_KEY in blob1, "A 失败：第 2 次请求 messages 里没有「%s」提示" % NUDGE_KEY
    assert NUDGE_KEY2 in blob1, "A 失败：第 2 次请求里没带原话「只回了一句话、没调用任何工具」"
    assert NUDGE_KEY not in blob0, "A 失败：第 1 次请求不该带兜底提示"
    assert blob1.count(NUDGE_KEY) == 1, (
        "A 失败：第 2 次请求里兜底提示出现了 %d 次" % blob1.count(NUDGE_KEY))

    m1 = fake.payloads[1]["messages"]
    assert any(m.get("role") == "assistant" and "收到！这条我接下了。" in (m.get("content") or "")
               for m in m1), "A 失败：第 2 次请求里没把第 1 轮 assistant 正文补进历史"
    assert STEER_TEXT in blob1, "A 失败：第 2 次请求丢了 steer 注入的指令正文"

    notes = [str(v) for k, v in ev if k == "note"]
    assert any("动手办" in n for n in notes), "A 失败：没吐「动手办」note，实际 notes=%r" % notes
    print("PASS A：只回话不动手 → 退回 1 轮，第 2 次请求带「没调用任何工具」提示（共 2 次请求）")


def scene_a2_nudge_only_once():
    """A2：steer 每轮都有内容（持续有指令）时，兜底提示也只能出现 1 次。"""
    fake = _FakeSession([_sse_text("收到！这条我接下了。")])
    ev = _run(fake, steer=lambda: STEER_TEXT, max_rounds=3)

    assert len(fake.payloads) == 3, (
        "A2 失败：max_rounds=3 应发 3 次请求，实际 %d 次" % len(fake.payloads))

    # 历史会累积，不能逐 payload 累加字符串 —— 数「每条 payload 的 messages 里有几条兜底消息」
    def _nudge_in(p):
        return sum(1 for m in p["messages"]
                   if m.get("role") == "user" and NUDGE_KEY in (m.get("content") or ""))

    counts = [_nudge_in(p) for p in fake.payloads]
    assert counts == [0, 1, 1], (
        "A2 失败：各请求历史里兜底消息条数应为 [0, 1, 1]，实际 %r（>1 说明兜底重复了）" % (counts,))
    msgs = fake.payloads[-1]["messages"]
    nudge_msgs = [m for m in msgs
                  if m.get("role") == "user" and NUDGE_KEY in (m.get("content") or "")]
    assert len(nudge_msgs) == 1, "A2 失败：最后一轮历史里兜底提示有 %d 条" % len(nudge_msgs)
    print("PASS A2：steer 持续有内容时，兜底提示也只推 1 次（各请求历史条数=%r，_steer_nudged 上限生效）"
          % (counts,))


def scene_b_tool_call_no_nudge():
    """B：收到 steer 后调了工具 → 不该多退回一轮兜底。"""
    tool_calls_seen = []

    def execu(name, args):
        tool_calls_seen.append((name, args))
        return json.dumps({"ok": True, "data": "晴 22℃"}, ensure_ascii=False)

    fake = _FakeSession([
        _sse_tool_call("call_001", "web_search", {"query": "广州 天气"}),
        _sse_text("查好了：广州今天晴，22℃。"),
    ])
    seen = {"n": 0}

    def steer():
        seen["n"] += 1
        return "【老板中途指令】查一下广州天气" if seen["n"] == 1 else ""

    ev = _run(fake, steer=steer, tool_executor=execu)

    assert len(tool_calls_seen) == 1, "B 失败：工具应执行 1 次，实际 %d 次" % len(tool_calls_seen)
    assert tool_calls_seen[0] == ("web_search", {"query": "广州 天气"}), (
        "B 失败：executor 收到的 name/args 不对：%r" % (tool_calls_seen[0],))
    assert len(fake.payloads) == 2, (
        "B 失败：期望 2 次请求（调工具那轮 + 回填结果后的正常续轮），实际 %d 次" % len(fake.payloads))

    m1 = fake.payloads[1]["messages"]
    assert any(m.get("role") == "tool" and "ok" in (m.get("content") or "") for m in m1), \
        "B 失败：第 2 次请求里没有 role=tool 的工具结果回填"
    assert any(m.get("role") == "assistant" and m.get("tool_calls") for m in m1), \
        "B 失败：第 2 次请求里没补 assistant.tool_calls 消息"
    assert all(NUDGE_KEY not in _blob(p) for p in fake.payloads), \
        "B 失败：模型调了工具，历史里却出现了「没调用任何工具」兜底提示"
    notes = [str(v) for k, v in ev if k == "note"]
    assert not any("动手办" in n for n in notes), "B 失败：调了工具还吐了兜底 note：%r" % notes
    print("PASS B：收到 steer 后调了工具 → 不退回兜底轮（2 次请求 = 工具轮 + 正常续轮）")


def scene_c_no_steer_no_nudge():
    """C：对照组 —— 没有 steer 的纯文本回复，只 1 次请求。"""
    fake = _FakeSession([_sse_text("这是普通回答。")])
    _run(fake, steer=lambda: "", max_rounds=6)
    assert len(fake.payloads) == 1, "C 失败：没有 steer 却发了 %d 次请求" % len(fake.payloads)
    assert NUDGE_KEY not in _blob(fake.payloads[0]), "C 失败：没有 steer 却带了兜底提示"
    print("PASS C：无 steer 的纯文本回复 → 只 1 次请求，不误触发")


def scene_d_local_channel_static():
    """D：本地通道 /api/chat（main.py）的兜底代码结构在位（静态检查）。"""
    src = open(os.path.join(ROOT, "backend", "main.py"), encoding="utf-8").read()
    need = [
        "_whisper_armed = False",          # 每轮开头重置
        "_whisper_nudge_done = False",     # 只兜一次
        "_whisper_armed = True",           # 注入中途指令时打标
        "if (_whisper_armed and not _whisper_nudge_done",
        'round_msg["content"].strip()',    # 确实回了正文才兜
        "len(used_tools) == _tools_before_round",   # 本轮确实没调工具才兜
        "_whisper_nudge_done = True",
        "没调用任何工具",
        '"content_reset": True',           # 撤回上一轮「只回话」正文
    ]
    missing = [k for k in need if k not in src]
    assert not missing, "D 失败：main.py 缺以下片段：%r" % missing

    m = re.search(r"if \(_whisper_armed and not _whisper_nudge_done[\s\S]{0,1800}?continue\n", src)
    assert m, "D 失败：没找到本地通道兜底块（_whisper_armed ... continue）"
    block = m.group(0)
    for k in ("_whisper_nudge_done = True", "content_reset", "没调用任何工具",
              "只回了一句话"):
        assert k in block, "D 失败：本地通道兜底块里缺 %r" % k
    print("PASS D：本地通道 /api/chat 兜底块结构在位（条件齐全 + 只兜一次 + 撤回正文）")


if __name__ == "__main__":
    scene_a_text_only_gets_nudged()
    scene_a2_nudge_only_once()
    scene_b_tool_call_no_nudge()
    scene_c_no_steer_no_nudge()
    scene_d_local_channel_static()
    print("ALL PASS (verify 20261225)")
