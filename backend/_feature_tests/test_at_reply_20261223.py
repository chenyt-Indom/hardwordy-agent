# -*- coding: utf-8 -*-
"""2026-12-23 @ 必须正面回复 —— 自测。"""
import os
import sys

ROOT = os.path.abspath(os.path.join(os.path.dirname(__file__), "..", ".."))
if ROOT not in sys.path:
    sys.path.insert(0, ROOT)

from backend import collab_room as cr          # noqa: E402
from backend import subagent as sa             # noqa: E402


def test_mention_unknown_name():
    posts = []
    orig_post, orig_roster = cr.post, cr.roster
    cr.post = lambda *a, **k: posts.append((a, k))
    cr.roster = lambda: [{"name": "主智能体"}, {"name": "张三"}]
    try:
        out = cr.respond("@李四 你这个怎么做的", mentions=["李四"])
        assert "主智能体" in out, out
        assert any("不在员工名册" in str(p[0]) for p in posts), posts
        print("PASS test_mention_unknown_name")
    finally:
        cr.post, cr.roster = orig_post, orig_roster


def test_boss_reply_fallback():
    posts = []
    orig_post, orig_roster = cr.post, cr.roster
    orig_say = sa._llm_say
    cr.post = lambda *a, **k: posts.append((a, k))
    cr.roster = lambda: [{"name": "张三", "role": "研究员", "task": "查资料",
                          "deliverable": "要点", "color": ""}]
    sa._llm_say = lambda *a, **k: ""      # 模拟 LLM 失败
    try:
        rep = sa.boss_reply("张三", "你那份数据核对完了吗？")
        assert rep and "老板" in rep and "核对" in rep, rep
        assert "收到，我按老板这条要求调整做法" not in rep
        print("PASS test_boss_reply_fallback ->", rep[:60])
    finally:
        cr.post, cr.roster = orig_post, orig_roster
        sa._llm_say = orig_say


if __name__ == "__main__":
    test_mention_unknown_name()
    test_boss_reply_fallback()
    print("ALL PASS")
