# -*- coding: utf-8 -*-
"""2026-12-23 上级亲自操刀（先自己改，救不回来才打回）+ 上级决策卡片 自测。"""
import os
import sys

ROOT = os.path.abspath(os.path.join(os.path.dirname(__file__), "..", ".."))
if ROOT not in sys.path:
    sys.path.insert(0, ROOT)

from backend import subagent as sa             # noqa: E402


def _mk():
    k = "k1"
    spec_by_key = {k: {"name": "模式策划A", "key": k}}
    results = {k: {"name": "模式策划A", "state": "done",
                   "answer": "模式A说明：" + "这是一段够长的交付内容。" * 20}}
    hit_issues = {k: [{"who": "模式策划A", "problem": "缺数据来源", "fix": "补上出处"}]}
    rooms, coords = [], []
    room_fn = lambda *a, **kw: rooms.append((a, kw))
    coord_fn = lambda *a, **kw: coords.append((a, kw))
    return k, spec_by_key, results, hit_issues, rooms, coords, room_fn, coord_fn


def test_self_fix():
    k, sbk, results, hi, rooms, coords, room_fn, coord_fn = _mk()
    old = sa._llm_full
    sa._llm_full = lambda s, u, **kw: "ACTION: self_fix\n" + "改好的完整内容：" + "内容。" * 60
    try:
        left = sa._leader_triage([k], hi, results, sbk, "监督员", room_fn, coord_fn)
        assert left == [], left
        assert results[k].get("leader_fixed") is True
        assert "改好的完整内容" in results[k]["answer"]
        assert rooms and "上级亲自操刀" in rooms[-1][0][2]
        assert coords and "上级亲自操刀" in coords[-1][0][0]
        print("PASS test_self_fix")
    finally:
        sa._llm_full = old


def test_rework():
    k, sbk, results, hi, rooms, coords, room_fn, coord_fn = _mk()
    old = sa._llm_full
    sa._llm_full = lambda s, u, **kw: "ACTION: rework\n1) 第2段数据要给出处\n2) 结尾补一句结论"
    try:
        left = sa._leader_triage([k], hi, results, sbk, "监督员", room_fn, coord_fn)
        assert left == [k], left
        assert any("上级研判" in (x.get("problem") or "") for x in hi[k]), hi[k]
        print("PASS test_rework")
    finally:
        sa._llm_full = old


def test_llm_empty_goes_rework():
    k, sbk, results, hi, rooms, coords, room_fn, coord_fn = _mk()
    old = sa._llm_full
    sa._llm_full = lambda s, u, **kw: ""
    try:
        left = sa._leader_triage([k], hi, results, sbk, "监督员", room_fn, coord_fn)
        assert left == [k]
        assert not results[k].get("leader_fixed")
        print("PASS test_llm_empty_goes_rework")
    finally:
        sa._llm_full = old


def test_short_answer_goes_rework():
    """底稿太空（<120 字）→ 没法改，直接打回。"""
    k, sbk, results, hi, rooms, coords, room_fn, coord_fn = _mk()
    results[k]["answer"] = "太短"
    old = sa._llm_full
    sa._llm_full = lambda s, u, **kw: "ACTION: self_fix\n" + "x" * 200
    try:
        left = sa._leader_triage([k], hi, results, sbk, "监督员", room_fn, coord_fn)
        assert left == [k], left
        print("PASS test_short_answer_goes_rework")
    finally:
        sa._llm_full = old


def test_decide_card():
    evs = []
    old = dict(sa._STAFF)
    sa._STAFF["board"] = {"sid-1": {"id": "sid-1", "name": "中层领导·1组", "state": "error"}}
    try:
        sa._decide_card(["中层领导·1组"], "上级决策：已置待机（任务完成，待机中）", evs)
        assert evs and evs[0]["resolved"] is True and evs[0]["state"] == "wait", evs
        assert evs[0]["id"] == "sid-1" and "已置待机" in evs[0]["text"]
        print("PASS test_decide_card")
    finally:
        sa._STAFF.clear(); sa._STAFF.update(old)


if __name__ == "__main__":
    test_self_fix()
    test_rework()
    test_llm_empty_goes_rework()
    test_short_answer_goes_rework()
    test_decide_card()
    print("ALL PASS")
