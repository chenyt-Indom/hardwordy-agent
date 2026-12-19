# -*- coding: utf-8 -*-
"""回归测试：主智能体实时协调事件流 + 子智能体思考过程（2026-12-21 用户要求）

覆盖：
  · 派活时先发一条「主智能体 · 协调」的方案事件（带 plan：谁并行 / 谁等谁）
  · 每个子任务结束时发协调事件（谁交差 / 解锁了谁）
  · 收尾发一条汇总协调事件
  · 子智能体开思考：thinking 流以 state="think" 的事件推给前端（不改进度板状态）
"""
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__)))))

from backend import subagent  # noqa: E402
from backend import deepseek_client as ds  # noqa: E402
import tempfile  # noqa: E402
from backend import collab_room, sandbox_ledger  # noqa: E402
_TMP = tempfile.mkdtemp()
collab_room._data_dir = lambda: _TMP      # 测试别写进真实协作室
sandbox_ledger._data_dir = lambda: _TMP


def _fake(messages, model, api_key, tool_sch, tool_executor, **kw):
    sysp = kw.get("system_prompt") or ""
    if sysp == subagent._REVIEW_SYS:
        yield ("content", '{"pass": true, "score": 9, "issues": []}')
        return
    name = "甲" if "「甲」" in sysp else "乙"
    assert kw.get("thinking") is True, "子智能体没有开启思考"
    yield ("thinking", "先想想怎么做" + name)
    yield ("content", "结论-" + name)


def test_coord_and_think_events():
    orig = ds.chat_stream_with_tools
    ds.chat_stream_with_tools = _fake
    try:
        evs = []
        subagent.run({"tasks": [
            {"name": "甲", "role": "研究员", "task": "查数据"},
            {"name": "乙", "role": "撰稿人", "task": "写稿", "depends_on": ["甲"]},
        ]}, {"ds_key": "sk-test", "history": [], "emit_ui": evs.append,
             "subagent_board": {}}, [])
    finally:
        ds.chat_stream_with_tools = orig

    subs = [e for e in evs if isinstance(e, dict) and e.get("type") == "subagent"]
    coords = [e for e in subs if e.get("id") == "main-coord"]
    assert coords, "没有主智能体协调事件"
    plan_ev = coords[0]
    assert plan_ev.get("name") == "主智能体 · 协调" and plan_ev.get("role") == "协调员"
    assert "甲" in (plan_ev.get("plan") or "") and "等 甲" in (plan_ev.get("plan") or ""), plan_ev
    texts = " || ".join(e.get("text") or "" for e in coords)
    assert "甲" in texts and "交差" in texts, texts          # 完成时协调
    assert "解锁下游" in texts, texts                        # 甲完成 → 解锁乙
    assert "收尾" in texts, texts                            # 收尾汇总

    thinks = [e for e in subs if e.get("state") == "think"]
    assert thinks, "没有思考事件"
    assert any("先想想怎么做甲" in (e.get("text") or "") for e in thinks), thinks
    print("coord events:", len(coords), "think events:", len(thinks))


if __name__ == "__main__":
    test_coord_and_think_events()
    print("RESULT PASS")
