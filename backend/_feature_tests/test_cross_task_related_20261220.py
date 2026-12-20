# -*- coding: utf-8 -*-
"""回归测试（2026-12-20 用户口径补充）：

  「跨任务也不一定要撤下 —— 如果该任务需要的某个业务跟某个智能体有关，也要留下；
    只有完全没关系的才撤下，有一点关系的留下备用也行；具体工作还可以由主智能体改。」

覆盖：
  ① _member_related：跨任务但业务有关（语义相近）→ 有关；完全无关 → 无关；
  ② prune_active（换新任务）：上一世代的「代码复核员」跟本次写代码任务有关 → 留岗待机；
     「查景点」跟写代码完全无关 → 撤下；
  ③ sweep_active（延续清点）：跨任务但有关的员工 → 留岗 + 待机，不撤；
  ④ 留下员工的具体工作可由主智能体改（同名 upsert_member 覆盖 role/task）。
"""
import os
import sys
import json
import shutil
import tempfile

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__)))))

from backend import collab_room  # noqa: E402

_TMP = tempfile.mkdtemp()
collab_room._data_dir = lambda: _TMP

_CODE_TASK = "复核 backend/collab_room.py 的撤下逻辑"
_TRAVEL_TASK = "查 广州塔 门票价格和开放时间"
_CODE_MSG = "把这段代码的回归测试跑一遍，看看有没有改坏"
_UI_MSG = "修一下前端页面样式"


def reset_files():
    shutil.rmtree(_TMP, ignore_errors=True)
    os.makedirs(os.path.join(_TMP, "sandbox"), exist_ok=True)
    collab_room._LAST_MENTION.update({"text": "", "names": [], "t": 0.0})


def hire(name, role, task, deliverable="一份结果", gen=None):
    g = collab_room.room_gen() if gen is None else gen
    collab_room.upsert_member(name, role=role, task=task, deliverable=deliverable, gen=g)
    collab_room.add_active(name, gen=collab_room.room_gen())


def mem(name):
    return next(x for x in collab_room.roster() if x.get("name") == name)


def test_related_semantic_true():
    """跨任务 + 词面完全对不上，但业务相关（语义相近）→ 也算有关，留岗。"""
    reset_files()
    m = {"name": "行程规划师", "role": "行程规划师",
         "task": "规划广州三日游路线", "deliverable": "一份行程单"}
    ok, sc, vec = collab_room._member_related("帮我安排一下周末两天的出游", m)
    assert ok and sc == 0, (ok, sc, vec)
    assert vec >= collab_room._REL_VEC_MIN, (ok, sc, vec)


def test_related_unrelated_false():
    reset_files()
    m = {"name": "查景点", "role": "研究员", "task": _TRAVEL_TASK,
         "deliverable": "一份结果"}
    ok, sc, vec = collab_room._member_related(_UI_MSG, m)
    assert not ok, (ok, sc, vec)


def test_prune_active_keeps_cross_task_related():
    reset_files()
    g0 = collab_room.room_gen()
    hire("代码复核员", "代码复核员", _CODE_TASK, "结论", gen=g0)
    hire("查景点", "研究员", _TRAVEL_TASK, "一份结果", gen=g0)
    collab_room._bump_gen()          # 换任务：两人都成了「上一世代」
    r = collab_room.prune_active(_CODE_MSG)
    assert "代码复核员" in r["kept"], r
    assert "查景点" in r["dropped"], r
    assert "代码复核员" in collab_room.active_members(), r
    assert "查景点" not in collab_room.active_members(), r
    assert mem("代码复核员").get("standby") is True, mem("代码复核员")


def test_sweep_keeps_cross_task_related_as_standby():
    reset_files()
    g0 = collab_room.room_gen()
    hire("代码复核员", "代码复核员", _CODE_TASK, "结论", gen=g0)
    hire("查景点", "研究员", _TRAVEL_TASK, "一份结果", gen=g0)
    collab_room._bump_gen()          # 上一轮（旅行任务）的员工，本轮没干过活
    r = collab_room.sweep_active("继续刚才的活，再补充一条：把这段代码的回归测试跑一遍")
    assert "代码复核员" in r["kept"], r
    assert "查景点" in r["dropped"], r
    assert mem("代码复核员").get("standby") is True, mem("代码复核员")


def test_main_agent_can_reassign_kept_member():
    reset_files()
    g0 = collab_room.room_gen()
    hire("代码复核员", "代码复核员", _CODE_TASK, "结论", gen=g0)
    collab_room._bump_gen()
    collab_room.prune_active(_CODE_MSG)
    assert "代码复核员" in collab_room.active_members()
    # 主智能体改派工作：同名 upsert 覆盖角色 / 分工 / 交付物
    collab_room.upsert_member("代码复核员", role="回归测试员",
                              task="跑 backend/_feature_tests 下的全部测试",
                              deliverable="每个文件一行结果", gen=collab_room.room_gen())
    m = mem("代码复核员")
    assert m["role"] == "回归测试员" and "全部测试" in m["task"], m
    assert m.get("standby") is None, m


if __name__ == "__main__":
    ok = fail = 0
    for nm, fn in list(globals().items()):
        if nm.startswith("test_") and callable(fn):
            try:
                fn()
                print("PASS", nm)
                ok += 1
            except Exception as e:                          # noqa: BLE001
                print("FAIL", nm, "->", repr(e))
                fail += 1
    print("通过 %d / 失败 %d" % (ok, fail))
