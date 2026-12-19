# -*- coding: utf-8 -*-
"""回归测试（2026-12-30 用户要求）：

  ① 老板在协作室 @ 了谁 → 记下来（pending_mentions），主智能体思考里写明「这活交给被 @ 的员工」；
  ② 无关新任务 → **不整张清空在岗名单**：跟这次无关的撤下、还有用的留下（prune_active）；
  ③ 撤下的人名册还在（以后还能再招回来 = 新增）。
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
    collab_room._LAST_MENTION.update({"text": "", "names": [], "t": 0.0})


def hire(name, task):
    g = collab_room.room_gen()
    collab_room.upsert_member(name, role="研究员", task=task, deliverable="一份结果", gen=g)
    collab_room.add_active(name, gen=g)


def test_mention_recorded_and_think_says_dispatch():
    reset_files()
    collab_room.on_user_task("帮我规划潮州两天行程，从广州出发")
    hire("交通住宿", "查潮州到汕头的交通和住宿")
    collab_room.on_user_task("@交通住宿 公交安排了吗")
    assert collab_room.pending_mentions("@交通住宿 公交安排了吗") == ["交通住宿"], \
        collab_room.pending_mentions()
    assert collab_room.pending_mentions("别的一句不相干的话") == [], "别的消息不该带上这次的 @"
    th = [m for m in collab_room.recent(limit=30)
          if m.get("kind") == "think" and "老板这条 @ 了" in str(m.get("text") or "")]
    assert th, "主智能体该写一条「老板这条 @ 了 …」的思考"
    assert "spawn_subagents" in th[-1]["text"], th[-1]["text"]


def test_no_mention_no_constraint():
    reset_files()
    collab_room.on_user_task("帮我规划潮州两天行程，从广州出发")
    assert collab_room.pending_mentions("帮我规划潮州两天行程，从广州出发") == []


def test_prune_keeps_relevant_drops_irrelevant():
    reset_files()
    collab_room.on_user_task("帮我规划潮州两天行程，从广州出发")
    hire("交通住宿", "查潮州到汕头的交通和住宿")
    hire("美食清单", "查潮州美食推荐")
    g0 = collab_room.room_gen()
    res = collab_room.prune_active("换个城市：补充交通和住宿的细节，哈尔滨冰雪大世界怎么玩")
    assert res["kept"] == ["交通住宿"], res
    assert res["dropped"] == ["美食清单"], res
    assert collab_room.active_members() == ["主智能体", "交通住宿"], collab_room.active_members()
    assert collab_room.room_gen() == g0 + 1, "新任务 → 世代号 +1（旧线程停手）"
    names = {m.get("name") for m in collab_room.roster()}
    assert "美食清单" in names, "被撤下的人名册还在（以后还能再招回来）"


def test_prune_all_irrelevant_clears_active():
    reset_files()
    collab_room.on_user_task("帮我规划潮州两天行程，从广州出发")
    hire("交通住宿", "查潮州到汕头的交通和住宿")
    res = collab_room.prune_active("帮我写一份新能源汽车市场分析报告")
    assert res["kept"] == [] and res["dropped"] == ["交通住宿"], res
    assert collab_room.active_members() == ["主智能体"], collab_room.active_members()


def test_unrelated_task_via_on_user_task_uses_prune():
    """on_user_task 走的是「精简」而不是「整张清空」：留的人还在，撤的人不在岗。"""
    reset_files()
    collab_room.on_user_task("帮我规划潮州两天行程，从广州出发")
    hire("交通住宿", "查潮州到汕头的交通和住宿")
    collab_room.on_user_task("帮我写一份新能源汽车市场分析报告")
    # 「交通住宿」跟新能源报告无关 → 被撤下
    assert collab_room.active_members() == ["主智能体"], collab_room.active_members()
    # 但名册里还在 → 还能新增回来
    g = collab_room.room_gen()
    collab_room.add_active("交通住宿", gen=g)
    assert "交通住宿" in collab_room.active_members()


if __name__ == "__main__":
    _tests = [test_mention_recorded_and_think_says_dispatch, test_no_mention_no_constraint,
              test_prune_keeps_relevant_drops_irrelevant, test_prune_all_irrelevant_clears_active,
              test_unrelated_task_via_on_user_task_uses_prune]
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
