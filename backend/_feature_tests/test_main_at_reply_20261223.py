# -*- coding: utf-8 -*-
"""2026-12-23 老板 @ 主智能体 → 必须给出实质回应（不只是「收到！这条我接下。」）自测。"""
import os
import sys

ROOT = os.path.abspath(os.path.join(os.path.dirname(__file__), "..", ".."))
if ROOT not in sys.path:
    sys.path.insert(0, ROOT)

from backend import collab_room as cr          # noqa: E402
from backend import subagent as sa             # noqa: E402


def test_respond_triggers_main_reply():
    """@ 主智能体 → 必须派生 main_boss_reply_async（不能只发一条 ack）。"""
    posts = []
    called = []
    o_post, o_roster = cr.post, cr.roster
    o_async = sa.main_boss_reply_async
    o_sub = sa.boss_reply_async
    cr.post = lambda *a, **k: posts.append((a, k))
    cr.roster = lambda: [{"name": "主智能体"}]
    sa.main_boss_reply_async = lambda t: called.append(t)
    sa.boss_reply_async = lambda *a, **k: None
    try:
        out = cr.respond("@主智能体 你这个机制还是没回答我的内容", mentions=["主智能体"])
        assert "主智能体" in out, out
        assert called and "没回答我的内容" in called[0], called
        print("PASS test_respond_triggers_main_reply")
    finally:
        cr.post, cr.roster = o_post, o_roster
        sa.main_boss_reply_async, sa.boss_reply_async = o_async, o_sub


def test_main_reply_llm():
    """LLM 正常 → 原样写进协作室，kind=reply，sender=主智能体。"""
    posts = []
    o_post, o_team, o_say = cr.post, cr.team, sa._llm_say
    cr.post = lambda *a, **k: posts.append((a, k))
    cr.team = lambda: [{"name": "主智能体"}, {"name": "中层领导·1组", "role": "中层领导",
                                              "doing": "复核卡死判定"}]
    sa._llm_say = lambda s, u, **k: "我理解你要的是 @ 后当场回话；接下来我会在协作室直接答复，并把改动落盘。"
    try:
        rep = sa._main_boss_reply("@主智能体 你还是没回答我的内容")
        assert rep and "接下来" in rep, rep
        assert posts, "没写进协作室"
        a, k = posts[-1]
        assert a[0] == "主智能体" and k.get("kind") == "reply" and k.get("to") == "老板", (a, k)
        print("PASS test_main_reply_llm ->", rep[:40])
    finally:
        cr.post, cr.team, sa._llm_say = o_post, o_team, o_say


def test_main_reply_fallback():
    """LLM 失败 → 也不能只回「收到」：要带上老板原话 + 接下来怎么做。"""
    posts = []
    o_post, o_team, o_say = cr.post, cr.team, sa._llm_say
    cr.post = lambda *a, **k: posts.append((a, k))
    cr.team = lambda: [{"name": "主智能体"}]
    sa._llm_say = lambda *a, **k: ""
    try:
        rep = sa._main_boss_reply("@主智能体 你这个机制还是没回答我的内容")
        assert rep and "没回答我的内容" in rep and "收到！这条我接下。" != rep, rep
        assert posts and posts[-1][1].get("kind") == "reply"
        print("PASS test_main_reply_fallback ->", rep[:50])
    finally:
        cr.post, cr.team, sa._llm_say = o_post, o_team, o_say


def test_empty_text_noop():
    assert sa._main_boss_reply("") == ""
    print("PASS test_empty_text_noop")


if __name__ == "__main__":
    test_respond_triggers_main_reply()
    test_main_reply_llm()
    test_main_reply_fallback()
    test_empty_text_noop()
    print("ALL PASS")
