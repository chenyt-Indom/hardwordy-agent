# -*- coding: utf-8 -*-
"""回归测试（2026-12-20 用户报 bug）：

  「明明是一个和代码有关的任务，和旅行计划没有任何关系，为什么还有查景点查交通这些智能体」

  根因：员工 task 开头统一带着「【所有子任务共同约束（主智能体统一给定，必须一致遵守）】」，
  里面的样板词（任务 / 智能体 / 主智能体…）让每位员工对任何一句话都拿 4 分（≥1 就留下）
  → prune_active 永远「撤下 无」。

  覆盖：
  ① _member_score 不再被【共同约束】样板词抬高（无关员工 = 0 分）；
  ② prune_active：新任务时把无关员工撤下、有关的留下；
  ③ sweep_active：判成「延续 / 中途调整」时也清一次（0 分的撤下）；
  ④ 纯应答（「继续啊」）不清人；被 @ 到的员工绝不被撤。
"""
import os
import sys
import json
import tempfile

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__)))))

from backend import collab_room  # noqa: E402

_TMP = tempfile.mkdtemp()
collab_room._data_dir = lambda: _TMP

_SHARED = "【所有子任务共同约束（主智能体统一给定，必须一致遵守）】"


def reset_files():
    import shutil
    shutil.rmtree(_TMP, ignore_errors=True)
    os.makedirs(os.path.join(_TMP, "sandbox"), exist_ok=True)
    collab_room._LAST_MENTION.update({"text": "", "names": [], "t": 0.0})


def hire(name, task, role="研究员", deliverable="一份结果", gen=None):
    """gen 给了就用它（gen-1 = 上一轮的员工，本轮没干过活 → 跟当前任务无关可撤）。"""
    g = collab_room.room_gen() if gen is None else gen
    collab_room.upsert_member(name, role=role, task=task, deliverable=deliverable, gen=g)
    collab_room.add_active(name, gen=collab_room.room_gen())


def boss_msg(text):
    """往 room.jsonl 里写一条老板消息（_last_boss_text 的基准）。"""
    p = collab_room.room_path()
    os.makedirs(os.path.dirname(p), exist_ok=True)
    with open(p, "a", encoding="utf-8") as f:
        f.write(json.dumps({"id": 1, "sender": "老板", "role": "老板",
                            "text": text, "kind": "user", "t": 1}, ensure_ascii=False) + "\n")


def test_boilerplate_not_counted():
    reset_files()
    hire("查景点", _SHARED + "出发地：广州；日期：一日游。 用 web_search 查 广州塔 门票价格和开放时间",
         role="研究员")
    t = "怎么还有这个bug，不是让你一开始就要重新清点人数以及智能体关联度吗，主智能体可以在任务过程中调整安排任务"
    m = [x for x in collab_room.roster() if x.get("name") == "查景点"][0]
    assert collab_room._member_score(t, m) == 0, collab_room._member_score(t, m)


def test_prune_active_drops_travel_keeps_code():
    reset_files()
    hire("查景点", _SHARED + "出发地：广州；日期：一日游。 查 广州塔 门票价格和开放时间", role="研究员")
    hire("功能核查", _SHARED + "本次验证对象：backend/collab_room.py 的 prune_active 逻辑",
         role="功能验证工程师", deliverable="三条改动逐条结论")
    r = collab_room.prune_active("全面验证一下，包括验证环节也可以多智能体协同以保证质量")
    assert "查景点" in r["dropped"], r
    assert "功能核查" in r["kept"], r
    act = collab_room.active_members()
    assert "查景点" not in act and "功能核查" in act, act


def test_sweep_active_on_continuation():
    reset_files()
    boss_msg("全面验证一下，包括验证环节也可以多智能体协同以保证质量")
    hire("查景点", _SHARED + "出发地：广州；日期：一日游。 查 广州塔 门票价格和开放时间",
         role="研究员", gen=collab_room.room_gen() - 1)   # 上一轮（旅行任务）的员工
    hire("功能核查", _SHARED + "本次验证对象：backend/collab_room.py 的 prune_active 逻辑",
         role="功能验证工程师", deliverable="三条改动逐条结论")
    r = collab_room.sweep_active("继续刚才的活，再补充一条要求：把验证结论写成表格")
    assert "查景点" in r["dropped"], r
    assert "功能核查" in r["kept"], r


def test_sweep_ack_is_noop():
    reset_files()
    hire("查景点", _SHARED + "出发地：广州；日期：一日游。 查 广州塔 门票价格", role="研究员")
    r = collab_room.sweep_active("继续啊")
    assert r["dropped"] == [], r
    assert "查景点" in collab_room.active_members()


def test_sweep_never_drops_mentioned():
    reset_files()
    hire("查景点", _SHARED + "出发地：广州；日期：一日游。 查 广州塔 门票价格", role="研究员")
    r = collab_room.sweep_active("@查景点 你把门票价格和开放时间再核一遍，别错")
    assert r["dropped"] == [], r
    assert "查景点" in collab_room.active_members()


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
