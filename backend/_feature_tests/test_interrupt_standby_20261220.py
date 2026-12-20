# -*- coding: utf-8 -*-
"""回归测试（2026-12-20 用户要求）：

  ① 中断（/api/chat/stop、/api/chat/pause）→ 子智能体**停下并待机**，不撤下、不删名单；
  ② 「干过活」的保护只认同一个任务（同一任务世代）：上一件事（如旅行）的员工不算本任务的人。
"""
import os
import sys
import tempfile

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__)))))

from backend import collab_room  # noqa: E402

_TMP = tempfile.mkdtemp()
collab_room._data_dir = lambda: _TMP


def reset_files():
    import shutil
    shutil.rmtree(_TMP, ignore_errors=True)
    os.makedirs(_TMP, exist_ok=True)


def hire(name, task, role="研究员", this_round=True):
    g = collab_room.room_gen()
    collab_room.upsert_member(name, role=role, task=task, deliverable="一份结果",
                              gen=(g if this_round else g - 1))
    collab_room.add_active(name, gen=g)


def test_interrupt_sets_standby_keeps_roster():
    reset_files()
    hire("查景点", "查广州一日游景点")
    hire("写Word", "写一份 docx")
    before = list(collab_room.active_members())
    ns = collab_room.standby_all()
    assert sorted(ns) == sorted(["查景点", "写Word"]), ns
    # ① 名单一个都没少（不撤下）
    assert collab_room.active_members() == before, collab_room.active_members()
    # ② 全部标成待机
    by = {m["name"]: m for m in collab_room.roster()}
    for nm in ("查景点", "写Word"):
        assert by[nm].get("standby") is True, by[nm]
    assert "待机" in collab_room.active_brief(), collab_room.active_brief()


def test_stop_epoch_bumps():
    reset_files()
    a = collab_room.stop_epoch()
    b = collab_room.bump_stop_epoch()
    assert b == a + 1, (a, b)
    assert collab_room.stop_epoch() == b
    c = collab_room.bump_stop_epoch()
    assert c == b + 1, (b, c)


def test_served_protection_is_task_scoped():
    """上一个任务干过活的员工 → 不算本任务的人（可以撤）；本任务干过活的 → 受保护。"""
    reset_files()
    hire("查景点", "查广州一日游景点", this_round=False)   # 上一个任务（旅行）
    hire("回归检查", "跑回归测试", this_round=True)         # 本任务（写代码）
    by = {m["name"]: m for m in collab_room.roster()}
    assert collab_room._served_this_round(by["查景点"]) is False, by["查景点"]
    assert collab_room._served_this_round(by["回归检查"]) is True, by["回归检查"]


if __name__ == "__main__":
    _tests = [test_interrupt_sets_standby_keeps_roster, test_stop_epoch_bumps,
              test_served_protection_is_task_scoped]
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
