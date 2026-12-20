# -*- coding: utf-8 -*-
"""回归测试：新任务强制清零 + 员工必须由主模型按本次任务重新定（2026-12-22 用户要求）

覆盖：
  1. 名册里有旧员工（查景点/查交通/行程规划/写Word）→ 新任务一来在岗名单只剩「主智能体」，
     旧员工不会被自动拉上岗，也不会抢着回「收到！」；
  2. session_reset() 会把「任务世代号」+1 → 上一轮线程 add_active(gen=旧号) 被忽略；
     重新调用同名老员工时 role/task/deliverable 以本次为准（覆盖旧配置）；
  3. 子智能体跑到一半来了新任务（世代号变了）→ 旧线程立刻作废：
     不再往协作室写消息、不把自己加回在岗名单、返回「已被新任务取代」。
"""
import os
import sys
import tempfile

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__)))))

from backend import collab_room, subagent, sandbox_ledger  # noqa: E402
from backend import deepseek_client as ds  # noqa: E402

_TMP = tempfile.mkdtemp()
collab_room._data_dir = lambda: _TMP
sandbox_ledger._data_dir = lambda: _TMP
from backend import self_iterate as _si, lessonloop as _ll  # noqa: E402
_si._actlog = lambda e: None
_ll.record = lambda *a, **k: {"ok": True}


def seed_roster():
    for nm, role, task in [
        ("查景点", "研究员", "查广州塔门票"),
        ("查交通", "路线规划师", "查广州地铁"),
        ("行程规划", "规划师", "排广州一日游行程"),
        ("写Word", "撰稿人", "写广州一日游 Word"),
    ]:
        collab_room.upsert_member(nm, role=role, task=task, deliverable="交付物")


def test_new_task_clears_and_no_auto_hire():
    seed_roster()
    collab_room.session_reset()
    collab_room.on_user_task("帮我做广州一日游行程规划，并写成 Word 文档，查一下景点和交通")
    act = collab_room.active_members()
    assert act == ["主智能体"], act
    # 旧员工不许抢着回「收到！」
    acks = [x for x in collab_room.recent(limit=200) if x.get("kind") == "ack"]
    assert all(x.get("sender") == "主智能体" for x in acks[-5:]), acks[-5:]
    # 名册还在（记忆保留），只是不在岗
    names = {m.get("name") for m in collab_room.roster()}
    assert {"查景点", "查交通", "行程规划", "写Word"} <= names, names


def test_gen_bump_and_reassign():
    seed_roster()
    old_gen = collab_room.room_gen()
    collab_room.session_reset()
    new_gen = collab_room.room_gen()
    assert new_gen == old_gen + 1, (old_gen, new_gen)
    assert collab_room.active_members() == ["主智能体"]
    # 旧线程拿着旧世代号加人 → 被忽略
    collab_room.add_active("查景点", gen=old_gen)
    assert collab_room.active_members() == ["主智能体"], collab_room.active_members()
    # 本轮线程可以加人
    collab_room.add_active("查景点", gen=new_gen)
    assert collab_room.active_members() == ["主智能体", "查景点"]
    # 重新调用同名老员工：分工按本次覆盖
    collab_room.upsert_member("查景点", role="新角色", task="这次只查长隆",
                              deliverable="一张表", gen=new_gen)
    m = next(x for x in collab_room.roster() if x.get("name") == "查景点")
    assert m["role"] == "新角色" and m["task"] == "这次只查长隆" and m["deliverable"] == "一张表", m
    assert m.get("gen") == new_gen, m
    # 颜色（身份）还是同一个人
    assert m.get("color"), m


def test_stale_run_goes_silent():
    subagent._WHISPERS.clear()
    subagent._RUNS["active"] = 0
    collab_room.session_reset()
    orig = ds.chat_stream_with_tools
    state = {"bumped": False, "n_after_bump": -1}

    def fake(messages, model, api_key, tools, tool_executor, **kw):
        sysp = kw.get("system_prompt") or ""
        if sysp == subagent._REVIEW_SYS:
            yield ("content", '{"pass": true, "score": 9, "issues": []}')
            return
        if "正在主持开工会议" in sysp:
            yield ("content", "主智能体：按分工执行。")
            return
        if not state["bumped"]:
            # 模拟：子智能体正在跑时用户发来新任务 → 在岗清零 + 世代号 +1
            state["bumped"] = True
            collab_room.session_reset()
            state["n_after_bump"] = len(collab_room.recent(limit=500))
        yield ("content", "结论-旧任务")

    ds.chat_stream_with_tools = fake
    try:
        out = subagent.run({"tasks": [
            {"name": "查景点", "role": "研究员", "task": "查门票"},
            {"name": "查交通", "role": "规划师", "task": "查交通"},
        ], "review": True}, {"ds_key": "sk-test", "history": [], "emit_ui": None,
                             "subagent_board": {}}, [])
    finally:
        ds.chat_stream_with_tools = orig

    # ★ 2026-12-20：中止提示文案改成了「已中止（用户点了停止 / 本轮被新任务取代）」——
    #   断言跟着对齐（行为没变：旧线程不写协作室、结论里标明被中止）
    assert ("本轮被新任务取代" in (out or "")) or ("已中止" in (out or "")), out
    # 世代号变了之后，旧线程一个字都不许再写进协作室
    items = collab_room.recent(limit=500)
    assert len(items) == state["n_after_bump"], (len(items), state["n_after_bump"],
                                                items[state["n_after_bump"]:])
    # 在岗名单仍然是清零后的样子
    assert collab_room.active_members() == ["主智能体"], collab_room.active_members()
    assert subagent.active_runs() == 0


if __name__ == "__main__":
    _tests = [test_new_task_clears_and_no_auto_hire, test_gen_bump_and_reassign,
              test_stale_run_goes_silent]
    _ok = 0
    for _t in _tests:
        try:
            _t()
            print("PASS", _t.__name__)
            _ok += 1
        except Exception as _e:                             # noqa: BLE001
            import traceback
            traceback.print_exc()
            print("FAIL", _t.__name__, _e)
    print("通过 %d / 失败 %d" % (_ok, len(_tests) - _ok))
    sys.exit(0 if _ok == len(_tests) else 1)
