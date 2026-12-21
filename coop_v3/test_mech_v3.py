# -*- coding: utf-8 -*-
"""2026-12-22 机制验证（mock 云端模型，不联网）：
  T1 把关编制不 1:1（3 个重任务 → 监督员 ≤ 2 组，不出现 3 组）
  T2 主智能体可定编（review.supervisors / qc → 方案里写「主智能体定编 N 名」）
  T3 计划环节监督（开工前审计划 → 协作室「📋 计划提醒」）
  T4 主智能体 + 质检员 联合终检（协作室「🤝 联合终检」）
  T5 meet_subagents 多轮（rounds=2 → 会议发言有第 1、2 轮）
  T6 meet_subagents 加入进行中的会（meeting_id）
  T7 会议间转达（forward_to → 另一场会的 history 有「来自会议」）
  T8 patrol_subagents（看告警 / resolve）+ adjust_staff（增派）
"""
import os
import re
import sys
import tempfile
import time

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from backend import collab_room, subagent, sandbox_ledger  # noqa: E402
from backend import deepseek_client as ds  # noqa: E402

_TMP = tempfile.mkdtemp()
collab_room._data_dir = lambda: _TMP
sandbox_ledger._data_dir = lambda: _TMP
from backend import self_iterate as _si, lessonloop as _ll  # noqa: E402

_si._actlog = lambda e: None
_ll.record = lambda *a, **k: {"ok": True}
_ll.hint = lambda *a, **k: ""

_PLAN = {"on": True}


def _reset():
    for p in (collab_room.roster_path(), collab_room.room_path(),
              collab_room.active_path()):
        try:
            if os.path.exists(p):
                os.remove(p)
        except Exception:                                   # noqa: BLE001
            pass
    collab_room.session_reset()
    collab_room._SEQ["loaded"] = False
    collab_room._SEQ["id"] = 0
    subagent._STAFF.clear()
    subagent._LOADS.clear()
    subagent._ALERTS.clear()
    subagent._STAFF_CFG.clear()
    subagent._RUNS["active"] = 0


def _fake(messages, model, api_key, tool_sch, tool_executor, **kw):
    sysp = kw.get("system_prompt") or ""
    if "计划环节" in sysp:
        if _PLAN["on"]:
            yield ("content", '{"issues":[{"who":"甲","problem":"交付物没写验收标准","fix":"补上"}]}')
        else:
            yield ("content", '{"issues":[]}')
        return
    if "正在中途巡检" in sysp:
        yield ("content", '{"ok": true}')
        return
    if "联合终检" in sysp:
        yield ("content", '{"agree": true, "note": "没意见", "action": "pass"}')
        return
    if "质检员" in sysp:
        yield ("content", '{"pass": true, "score": 9, "issues": []}')
        return
    if "监督员" in sysp:
        yield ("content", '{"pass": true, "score": 9, "confidence": 0.8, '
                          '"cannot_verify": [], "rigor": "x", "issues": []}')
        return
    if "主持开工会议" in sysp:
        yield ("content", "主智能体：按计划执行。")
        return
    m = re.search(r"子智能体「(.+?)」", sysp)
    nm = m.group(1) if m else "?"
    yield ("content", "详细结论-" + nm + "：" + "这是一段足够长的详细交付内容。" * 30)


def _run(tasks, review=None, shared=""):
    orig = ds.chat_stream_with_tools
    ds.chat_stream_with_tools = _fake
    try:
        evs = []
        subagent.run({"tasks": tasks, "review": review or {"criteria": "齐全"},
                      "shared": shared or "统一交付"},
                     {"ds_key": "sk-test", "history": [], "emit_ui": evs.append,
                      "subagent_board": {}}, [])
        time.sleep(0.8)
    finally:
        ds.chat_stream_with_tools = orig
    return collab_room.recent(limit=800)


def _heavy(n=3):
    return [{"name": nm, "role": "研究员", "task": "很长的任务描述" * 40,
             "deliverable": "很长的交付物要求" * 40} for nm in ["甲", "乙", "丙"][:n]]


def t1_no_one_to_one():
    _reset()
    items = _run(_heavy(3))
    senders = {x["sender"] for x in items}
    groups = {s for s in senders if s.startswith("监督员·")}
    assert len(groups) <= 2, "3 个重任务不该派 3 个监督员（1:1）：%s" % groups
    assert "监督员·3组" not in senders


def t2_spec_staff():
    _reset()
    items = _run(_heavy(3), {"criteria": "x", "supervisors": 2, "qc": 2})
    txt = " ".join(str(x.get("text") or "") for x in items)
    assert "主智能体定编 2 名" in txt, txt[:300]


def t3_plan_check():
    _reset()
    _PLAN["on"] = True
    items = _run(_heavy(2))
    assert any("计划提醒" in str(x.get("text") or "") for x in items), "没有计划环节监督的提醒"


def t4_joint_final():
    _reset()
    _PLAN["on"] = False
    items = _run(_heavy(2))
    assert any("联合终检" in str(x.get("text") or "") for x in items), "没有主智能体+质检员联合终检"


def t5_meet_multiround():
    _reset()
    collab_room.upsert_member("甲", role="研究员", task="查资料", deliverable="3 条")
    collab_room.add_active("甲")
    mid = collab_room.meeting_start("议题X", ["甲"], max_rounds=3)
    orig = ds.chat_stream_with_tools
    ds.chat_stream_with_tools = _fake
    try:
        out = subagent.main_meet({"topic": "议题X", "with": ["甲"], "rounds": 2,
                                  "meeting_id": mid},
                                 {"ds_key": "sk-test"}, [])
    finally:
        ds.chat_stream_with_tools = orig
    says = [x for x in collab_room.recent(limit=300)
            if x.get("kind") == "meeting_say"
            and (x.get("meta") or {}).get("meeting_id") == mid]
    rds = {(x.get("meta") or {}).get("round") for x in says}
    assert {1, 2} <= rds, "多轮会议没跑出第 1、2 轮：%s（%s）" % (rds, out[:120])


def t6_join_and_forward():
    _reset()
    collab_room.upsert_member("甲", role="研究员", task="查资料", deliverable="3 条")
    collab_room.add_active("甲")
    mid_a = collab_room.meeting_start("会A", ["甲"])
    mid_b = collab_room.meeting_start("会B", ["甲"])
    orig = ds.chat_stream_with_tools
    ds.chat_stream_with_tools = _fake
    try:
        out = subagent.main_meet({"topic": "会A", "with": ["甲"], "meeting_id": mid_a,
                                  "forward_to": mid_b, "message": "主智能体来了"},
                                 {"ds_key": "sk-test"}, [])
    finally:
        ds.chat_stream_with_tools = orig
    recs = collab_room.recent(limit=300)
    assert any("加入会议" in str(x.get("text") or "") for x in recs), out[:200]
    assert mid_a in out, "返回里的会议 id 不是被加入的那场：%s" % out[:120]
    hist_b = collab_room.meeting_history(mid_b)
    assert "来自会议" in hist_b, hist_b[:200]


def t7_patrol_and_staff():
    _reset()
    subagent._ALERTS.append({"t": time.time(), "who": "监督员", "text": "忙不过来",
                             "handled": False})
    out = subagent.patrol_subagents({}, {})
    assert "未处理告警 1" in out, out
    out2 = subagent.patrol_subagents({"resolve": True}, {})
    assert "已把未处理告警" in out2, out2
    out3 = subagent.adjust_staff({"add_supervisors": 1}, {})
    assert "增派" in out3, out3
    out4 = subagent.patrol_subagents({}, {})
    assert "增派" in out4, out4


if __name__ == "__main__":
    tests = [t1_no_one_to_one, t2_spec_staff, t3_plan_check, t4_joint_final,
             t5_meet_multiround, t6_join_and_forward, t7_patrol_and_staff]
    ok = 0
    for t in tests:
        try:
            t()
            print("PASS", t.__name__)
            ok += 1
        except Exception as e:                              # noqa: BLE001
            print("FAIL", t.__name__, "|", type(e).__name__, str(e)[:300])
    print("通过 %d / %d" % (ok, len(tests)))
    sys.exit(0 if ok == len(tests) else 1)
