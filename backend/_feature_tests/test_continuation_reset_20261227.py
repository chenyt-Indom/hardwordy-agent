# -*- coding: utf-8 -*-
"""回归测试：多轮对话「先判断是不是上一轮的延续，再决定清不清空员工」（2026-12-27 用户要求）

覆盖：
  1. 上一轮是厦门行程 → 本轮「把行程表改紧凑一点」→ 判为延续 → 在岗员工保留、世代号不变；
  2. 上一轮是厦门行程 → 本轮「帮我写一份新能源汽车市场报告」→ 判为无关 → 立刻清空
     （在岗只剩主智能体，世代号 +1）；
  3. 没有上一轮记录 → 按新任务处理（continued=False）；
  4. 确认语「好的」/ 指代「这个再改改」→ 延续。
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


def hire(name, task):
    g = collab_room.room_gen()
    collab_room.upsert_member(name, role="研究员", task=task, deliverable="一份结果", gen=g)
    collab_room.add_active(name, gen=g)


def test_continuation_keeps_staff():
    reset_files()
    collab_room.on_user_task("帮我规划厦门4天3晚行程，12月31日晚上从广州民航职业技术学院花都校区出发")
    hire("查景点", "查厦门景点门票和开放时间")
    g0 = collab_room.room_gen()
    assert collab_room.active_members() == ["主智能体", "查景点"]
    collab_room.on_user_task("把行程表改紧凑一点")
    assert collab_room.room_gen() == g0, "延续不该 bump 世代号"
    assert collab_room.active_members() == ["主智能体", "查景点"], collab_room.active_members()


def test_unrelated_clears_staff():
    reset_files()
    collab_room.on_user_task("帮我规划厦门4天3晚行程，12月31日晚上从广州民航职业技术学院花都校区出发")
    hire("查景点", "查厦门景点门票和开放时间")
    g0 = collab_room.room_gen()
    collab_room.on_user_task("帮我写一份新能源汽车市场分析报告")
    assert collab_room.room_gen() == g0 + 1, "无关任务应立刻清空（世代号 +1）"
    assert collab_room.active_members() == ["主智能体"], collab_room.active_members()


def test_no_prev_is_new_task():
    reset_files()
    v = collab_room.continuation_verdict("帮我写一份年度总结")
    assert v["continued"] is False, v


def test_short_ack_and_pronoun_are_continuation():
    reset_files()
    collab_room.on_user_task("帮我规划厦门4天3晚行程，12月31日晚上从广州出发")
    assert collab_room.continuation_verdict("好的")["continued"] is True
    assert collab_room.continuation_verdict("这个再改改")["continued"] is True


def test_empty_text_is_not_continuation():
    reset_files()
    v = collab_room.continuation_verdict("   ")
    assert v["continued"] is False, v
    assert v["reason"] == "空消息", v


def test_explicit_prev_and_result_fields():
    reset_files()
    v = collab_room.continuation_verdict("把行程表改紧凑一点", prev="帮我规划厦门4天3晚行程")
    for k in ("continued", "reason", "score", "vec", "cov", "prev"):
        assert k in v, "结果缺字段 %s" % k
    assert v["prev"] == "帮我规划厦门4天3晚行程"
    assert v["continued"] is True, v


def _with_stub_sim(sim, fn):
    orig_sim, orig_rt = collab_room._text_sim, collab_room._round_task_text
    try:
        collab_room._text_sim = lambda a, b: sim
        collab_room._round_task_text = lambda: ""
        return fn()
    finally:
        collab_room._text_sim = orig_sim
        collab_room._round_task_text = orig_rt


def test_threshold_boundary():
    """阈值边界：语义 ≥0.48 / 融合 ≥0.45 / 词面 ≥0.34，任一路达标才算延续。"""
    reset_files()
    probe = "随便一句不带指代词的话"
    prev = "上一轮的话题"
    assert _with_stub_sim((0.47, 0.33), lambda: collab_room.continuation_verdict(probe, prev=prev))["continued"] is False
    assert _with_stub_sim((0.48, 0.0), lambda: collab_room.continuation_verdict(probe, prev=prev))["continued"] is True
    assert _with_stub_sim((0.10, 0.34), lambda: collab_room.continuation_verdict(probe, prev=prev))["continued"] is True


def test_long_text_pronoun_not_auto_continuation():
    """指代词只在 ≤60 字的短句里才算延续信号；长文里出现「这个」不算。"""
    reset_files()
    long_txt = "这个" + "请帮我把新能源行业的产业链上中下游以及主要公司做一个完整梳理和对比分析并给出投资建议" * 2
    assert len(long_txt) > 60
    v = _with_stub_sim((0.0, 0.0), lambda: collab_room.continuation_verdict(long_txt, prev="上一轮的话题"))
    assert v["continued"] is False, v


if __name__ == "__main__":
    _tests = [test_continuation_keeps_staff, test_unrelated_clears_staff,
              test_no_prev_is_new_task, test_short_ack_and_pronoun_are_continuation,
              test_empty_text_is_not_continuation, test_explicit_prev_and_result_fields,
              test_threshold_boundary, test_long_text_pronoun_not_auto_continuation]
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
