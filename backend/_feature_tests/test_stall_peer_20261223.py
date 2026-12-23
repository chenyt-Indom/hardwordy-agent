# -*- coding: utf-8 -*-
"""2026-12-23 卡死判定旁证 + 软处理 + token 压缩 —— 自测脚本。

跑法：python backend/_feature_tests/test_stall_peer_20261223.py
"""
import os
import sys
import time

ROOT = os.path.abspath(os.path.join(os.path.dirname(__file__), "..", ".."))
if ROOT not in sys.path:
    sys.path.insert(0, ROOT)

from backend import subagent as sa          # noqa: E402
from backend import collab_room as cr       # noqa: E402
from backend import deepseek_client as ds   # noqa: E402


def mkw(now, sub_state="run", sub_t=None):
    """搭一个假世界：一位中层领导 + 一位组员。"""
    orig = {
        "roster": cr.roster, "team": cr.team, "post": cr.post,
        "push": sa.push_directive, "abort": sa.abort_subagent,
        "mas": sa.member_activity_set,
        "board": dict(sa._STAFF.get("board") or {}),
    }
    cr.roster = lambda: [
        {"name": "主智能体", "lead": ""},
        {"name": "中层领导·1组", "lead": "主智能体", "task": "带组"},
        {"name": "组员A", "lead": "中层领导·1组", "task": "干活"},
    ]
    cr.team = lambda: [
        {"name": "组员A", "state": sub_state,
         "doing_at": (sub_t if sub_t is not None else now - 5)},
    ]
    posts = []
    cr.post = lambda *a, **k: posts.append((a, k))
    calls = {"push": [], "abort": []}
    sa.push_directive = lambda nm, tx: calls["push"].append((nm, tx))
    sa.abort_subagent = lambda nm, why: calls["abort"].append((nm, why))
    sa.member_activity_set = lambda *a, **k: {}
    sa._STAFF["board"] = {
        "s1": {"id": "s1", "name": "中层领导·1组", "state": "run",
               "t": now - 700, "last": "等组员"},
    }
    sa._PATROL["helped"].clear()
    sa._PATROL["seen"].clear()
    sa._STALL_SOFT.clear()
    return orig, calls, posts


def restore(orig):
    cr.roster, cr.team, cr.post = orig["roster"], orig["team"], orig["post"]
    sa.push_directive, sa.abort_subagent = orig["push"], orig["abort"]
    sa.member_activity_set = orig["mas"]
    sa._STAFF["board"] = orig["board"]


def test_peer_waiting():
    now = time.time()
    orig, calls, _ = mkw(now, sub_state="run")
    try:
        ev = sa._stall_peer_check("中层领导·1组", now)
        assert ev["verdict"] == "waiting", ev
        assert ev["busy"] == ["组员A"], ev
        sa._patrol_once()
        assert not calls["abort"], "组员还在干 → 不该中止"
        assert not calls["push"], "组员还在干 → 不该发软处理指令"
        t2 = sa._STAFF["board"]["s1"]["t"]
        assert t2 > now - 5, "继续等时应该刷新它的时间戳，t=%s" % t2
        print("PASS test_peer_waiting")
    finally:
        restore(orig)


def test_peer_idle_soft_then_reassign():
    """没人还在干 → 软处理 → 60 秒后重排（最多 2 次）→ 只告警，**全程不中止**。"""
    now = time.time()
    orig, calls, _ = mkw(now, sub_state="done")
    try:
        ev = sa._stall_peer_check("中层领导·1组", now)
        assert ev["verdict"] == "idle", ev
        sa._patrol_once()
        assert len(calls["push"]) == 1, calls
        assert "停止当前步骤" in calls["push"][0][1]
        assert not calls["abort"], "第一次应该先软处理，不直接中止"
        # 60 秒后仍无进展 → 发「停止当前任务 + 重新安排」指令（最多 2 次，不中止）
        for _ in range(2):
            sa._STALL_SOFT["中层领导·1组"] = time.time() - 200
            sa._PATROL["helped"]["stall:中层领导·1组"] = time.time() - 200
            sa._patrol_once()
        assert len(calls["push"]) == 3, calls
        assert "你没有被中止" in calls["push"][1][1], calls["push"][1][1]
        assert not calls["abort"], "重排时也不该中止"
        # 重排 2 次后仍不动 → 只发告警，**不中止**
        sa._STALL_SOFT["中层领导·1组"] = time.time() - 200
        sa._PATROL["helped"]["stall:中层领导·1组"] = time.time() - 200
        sa._patrol_once()
        assert len(calls["push"]) == 3, calls
        assert not calls["abort"], "重排 2 次后也不该中止"
        _al = [a for a in sa._ALERTS if "未中止" in str(a.get("text") or "")]
        assert _al, "重排 2 次后应发告警"
        print("PASS test_peer_idle_soft_then_reassign")
    finally:
        restore(orig)


def test_no_subs_is_idle():
    now = time.time()
    ev = sa._stall_peer_check("某个普通组员", now)
    assert ev["verdict"] == "idle" and ev["busy"] == [] and ev["subs"] == [], ev
    print("PASS test_no_subs_is_idle")


def test_slim_tool_msgs():
    msgs = [{"role": "system", "content": "x" * 20000},
            {"role": "user", "content": "y" * 2000}]
    for i in range(20):
        msgs.append({"role": "assistant", "content": "", "tool_calls": [{"id": "c%d" % i}]})
        msgs.append({"role": "tool", "tool_call_id": "c%d" % i, "content": "z" * 12000})
    before = sum(len(str(m.get("content") or "")) for m in msgs)
    cut = ds.slim_tool_msgs(msgs, _budget=70000, _keep_tail=4)
    after = sum(len(str(m.get("content") or "")) for m in msgs)
    assert cut > 0 and after < before, (cut, before, after)
    assert after < before * 0.5, after   # 20 条里能压的 16 条全压了
    # 最近 4 条工具结果保持原样
    tool_idxs = [i for i, m in enumerate(msgs) if m.get("role") == "tool"]
    for i in tool_idxs[-4:]:
        assert len(msgs[i]["content"]) == 12000, "最近 4 条不该被压"
    # 早期被压的带说明
    assert "已压缩" in msgs[tool_idxs[0]]["content"]
    # 预算内不动
    small = [{"role": "tool", "content": "a" * 100}]
    assert ds.slim_tool_msgs(small) == 0
    print("PASS test_slim_tool_msgs  before=%d after=%d cut=%d" % (before, after, cut))


if __name__ == "__main__":
    test_peer_waiting()
    test_peer_idle_soft_then_reassign()
    test_no_subs_is_idle()
    test_slim_tool_msgs()
    print("ALL PASS")
