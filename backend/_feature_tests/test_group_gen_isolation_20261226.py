# -*- coding: utf-8 -*-
"""回归：上一轮的旧组员不得混进本轮的同号组（2026-12-26 用户报「往返交通」突然冒出来）

用户原话：「有一个致命问题，为什么会突然冒出一个往返交通的智能体出来？这个是哪里来的？」
根因（查过 roster.json / room.jsonl 实证）：
  · roster 里的 group / lead 是上一轮建组写下的，跨轮一直留着；
  · auto_wrap_leads 每次建组都从 G1 重新编号（"G%d" % (k+1)），与昨天的 G1 撞名；
  · lead_group_members 只按 group + lead 两个字段筛，不看 gen、不看是否在岗
    → 昨天的 甲·往返交通 / 乙·市内交通 / 丙·古迹门票 被今天「中层领导·1组」算成本组组员。

验的东西：
  ① lead_group_members 只认「本轮 gen + 在岗名单」
  ② clear_stale_groups：旧 gen 成员的 group / lead 清空，lead 降回 member；本轮成员不动
  ③ prune_active：换新任务时，留下的员工分组归属也清空；被撤下的同样清空
  ④ auto_wrap_leads：建组前调 clear_stale_groups；组号用 next_group_gid 顺延（不再写死 G1）
"""
import os
import shutil
import sys
import tempfile

_ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
if _ROOT not in sys.path:
    sys.path.insert(0, _ROOT)

from backend import collab_room as cr  # noqa: E402
from backend import subagent as sa  # noqa: E402

_TMP = tempfile.mkdtemp()
cr._data_dir = lambda: _TMP
_R = []


def check(name, cond, detail=""):
    _R.append(bool(cond))
    print(("PASS " if cond else "FAIL ") + name + ((" | " + str(detail)) if detail else ""))


def reset(gen=100):
    shutil.rmtree(_TMP, ignore_errors=True)
    os.makedirs(_TMP, exist_ok=True)
    cr._write_gen(gen)


def _entry(name):
    for m in cr.roster():
        if str(m.get("name") or "") == name:
            return m
    return {}


def t_lead_group_members():
    print("\n① lead_group_members 只认本轮 gen + 在岗")
    reset(100)
    cr.upsert_member("甲·往返交通", role="后端工程师", task="t", deliverable="d",
                     gen=99, group="G1", lead="中层领导·1组", tier="member")
    cr.upsert_member("复核", role="复核员", task="t", deliverable="d",
                     gen=100, group="G1", lead="中层领导·1组", tier="member")
    cr.add_active("复核", gen=100)
    got = sa.lead_group_members("中层领导·1组", "G1")
    check("① 旧 gen 的「甲·往返交通」不算本组", "甲·往返交通" not in got, got)
    check("① 本轮在岗的「复核」算本组", "复核" in got, got)
    # 不在岗（本轮 gen 但已撤下）的也不算
    cr._save_active(["主智能体"])
    got2 = sa.lead_group_members("中层领导·1组", "G1")
    check("① 不在岗的成员不算本组", got2 == [], got2)


def t_clear_stale():
    print("\n② clear_stale_groups 清旧分组归属")
    reset(100)
    cr.upsert_member("甲·往返交通", role="x", task="t", deliverable="d",
                     gen=99, group="G1", lead="中层领导·1组", tier="member")
    cr.upsert_member("中层领导·1组", role="中层领导", task="t", deliverable="d",
                     gen=99, group="G1", lead="主智能体", tier="lead")
    cr.upsert_member("复核", role="复核员", task="t", deliverable="d",
                     gen=100, group="G1", lead="中层领导·1组", tier="member")
    n = cr.clear_stale_groups()
    check("② 清掉了 2 条旧分组", n == 2, n)
    a = _entry("甲·往返交通")
    check("② 旧组员 group / lead 清空", a.get("group") == "" and a.get("lead") == "", a)
    ld = _entry("中层领导·1组")
    check("② 旧领导的 tier 降回 member", ld.get("tier") == "member", ld.get("tier"))
    b = _entry("复核")
    check("② 本轮成员的分组不动", b.get("group") == "G1" and b.get("lead") == "中层领导·1组", b)


def t_prune():
    print("\n③ prune_active 换新任务时清分组归属")
    reset(100)
    cr.upsert_member("复核", role="复核员", task="复核代码", deliverable="d",
                     gen=100, group="G1", lead="中层领导·1组", tier="member")
    cr.add_active("复核", gen=100)
    cr.upsert_member("甲·往返交通", role="x", task="y", deliverable="d",
                     gen=99, group="G1", lead="中层领导·1组", tier="member")
    r = cr.prune_active("请复核一下这段代码，再看看排版")
    check("③ 复核 留下", "复核" in (r or {}).get("kept", []), r)
    b = _entry("复核")
    check("③ 留下的员工分组归属也清空（新轮重建）",
          b.get("group") == "" and b.get("lead") == "", b)
    check("③ 留下的员工 gen 跟上本轮", int(b.get("gen") or 0) == cr.room_gen(), b.get("gen"))
    a = _entry("甲·往返交通")
    check("③ 旧组员分组也被清空", a.get("group") == "" and a.get("lead") == "", a)


def t_wrap():
    print("\n④ auto_wrap_leads：先清旧分组 + 组号顺延")
    reset(100)
    cr.upsert_member("甲·往返交通", role="x", task="t", deliverable="d",
                     gen=99, group="G1", lead="中层领导·1组", tier="member")
    specs = [{"name": "组员%d" % i, "role": "组员", "task": "任务%d：写一段说明" % i,
              "deliverable": "交付%d" % i} for i in range(1, 4)]
    out = sa.auto_wrap_leads(specs, size="medium")
    check("④ 收编成 1 位中层领导", len(out) == 1 and out[0].get("tier") == "lead", out)
    check("④ 领导 spec 带 group", bool(str(out[0].get("group") or "").strip()), out[0].get("group"))
    a = _entry("甲·往返交通")
    check("④ 建组前已清掉旧组员的分组归属", a.get("group") == "" and a.get("lead") == "", a)
    check("④ 旧组员不算本组", sa.lead_group_members(out[0].get("name"), out[0].get("group")) == [])
    src = open(os.path.join(_ROOT, "backend", "subagent.py"), encoding="utf-8").read()
    check("④ 组号用 next_group_gid 顺延", "gid = next_group_gid(_used_gid)" in src)
    check("④ 不再写死 G%d 从 1 重来", 'gid = "G%d" % (k + 1)' not in src)
    check("④ 建组前调 clear_stale_groups", "clear_stale_groups()" in src)


if __name__ == "__main__":
    t_lead_group_members()
    t_clear_stale()
    t_prune()
    t_wrap()
    print("\n通过 %d / 失败 %d" % (sum(1 for x in _R if x), sum(1 for x in _R if not x)))
    sys.exit(1 if any(not x for x in _R) else 0)
