# -*- coding: utf-8 -*-
"""2026-12-23 回归：一触发新任务 / 开会，绝不能把名册里的老员工又拉回在岗名单。

对应用户反馈：「一触发开会就又把原来生成计划那几个老员工喊出来了」。
验收：
  ① session_reset 后 → 在岗只有主智能体（名册仍保留，不丢人）
  ② on_user_task(新任务) → 在岗仍只有主智能体（不再自动 add_active）
  ③ 旧世代号的 add_active（上一轮还在跑的线程）→ 直接忽略
  ④ 开会参与者只来自「本轮 specs」，不看老名册
"""
import os
import sys
import tempfile

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__)))))

from backend import collab_room as cr  # noqa: E402

_PASS, _FAIL = [], []


def _ok(name, cond):
    (_PASS if cond else _FAIL).append(name)
    print(("PASS " if cond else "FAIL ") + name)


def setup_env():
    d = tempfile.mkdtemp()
    cr.room_path = lambda: os.path.join(d, "room.jsonl")
    cr.active_path = lambda: os.path.join(d, "room_active.json")
    cr.roster_path = lambda: os.path.join(d, "roster.json")
    cr.gen_path = lambda: os.path.join(d, "room_gen.txt")
    cr._SEQ["loaded"] = False
    cr._SEQ["id"] = 0
    # 上一轮的老班子（4 个老员工）
    for nm, role in [("写Word", "撰稿人"), ("查资料", "研究员"),
                     ("做表格", "数据分析"), ("质检员", "质量监督")]:
        cr.upsert_member(nm, role=role, task="上一轮的旧分工")
    cr._save_active(["主智能体", "写Word", "查资料", "做表格", "质检员"])
    return d


def test_reset_leaves_only_main():
    setup_env()
    cr.session_reset()
    _ok("session_reset 后在岗只剩主智能体", cr.active_members() == ["主智能体"])
    _ok("名册（记忆）仍保留 4 个老员工", len([m for m in cr.roster() if m.get("name") != "主智能体"]) >= 4)


def test_new_task_does_not_revive_old_members():
    setup_env()
    cr.session_reset()
    cr.on_user_task("帮我做一份完整的市场调研报告，要有 PPT 和 Excel 对比表", mid=False)
    _ok("新任务不再把老员工拉回在岗", cr.active_members() == ["主智能体"])


def test_stale_gen_add_active_ignored():
    setup_env()
    cr.session_reset()
    old_gen = cr.room_gen()
    cr.session_reset()                       # 新一轮开始 → 世代号 +1，旧线程作废
    cr.add_active("查资料", gen=old_gen)      # 上一轮还在跑的线程想把自己加回来
    _ok("旧世代号的 add_active 被忽略", cr.active_members() == ["主智能体"])
    cr.add_active("新员工", gen=cr.room_gen())
    _ok("当前世代号可以正常招人", "新员工" in cr.active_members())


def test_meeting_uses_current_specs_only():
    p = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "subagent.py")
    src = open(p, "r", encoding="utf-8").read()
    _ok("开会参与者只取本轮 specs", '_parts = [sp["name"] for sp in specs[:6]]' in src)
    _ok("开会不读老名册（不出现 roster( 调用）",
        "roster(" not in src.split("def _auto_meeting")[1][:3000])


if __name__ == "__main__":
    test_reset_leaves_only_main()
    test_new_task_does_not_revive_old_members()
    test_stale_gen_add_active_ignored()
    test_meeting_uses_current_specs_only()
    print("通过 %d / 失败 %d" % (len(_PASS), len(_FAIL)))
    sys.exit(1 if _FAIL else 0)
