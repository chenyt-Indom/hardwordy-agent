# -*- coding: utf-8 -*-
"""「跟任务有关的都留岗待机，只有完全没关系的才撤下」回归测试（2026-12-20 用户要求）

用户原话：多轮中只要是跟一个任务有关的都得留，而且要处于待机状态，
只有和任务完全没关系的才可以撤下从名单去掉。

覆盖：
  ① _served_this_round 在世代号=0 时也生效（原来 `served_gen or -1` 把 0 当假值 → 保护失效）
  ② 延续时 sweep_active：本轮干过活的员工哪怕这句话没提他 → 不撤、留岗待机；完全无关的才撤
  ③ 待机员工重新被派活 → 待机标记清掉
  ④ prune_active：有关的留下并待机；完全无关的撤下（无待机标记）
"""
import os
import sys
import tempfile

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__)))))

from backend import collab_room as cr  # noqa: E402

_TMP = tempfile.mkdtemp()
cr._data_dir = lambda: _TMP
_R = []


def check(name, cond, detail=""):
    _R.append(bool(cond))
    print(("PASS " if cond else "FAIL ") + name + ((" | " + str(detail)) if detail else ""))


def reset():
    import shutil
    shutil.rmtree(_TMP, ignore_errors=True)
    os.makedirs(_TMP, exist_ok=True)
    cr._LAST_MENTION.update({"text": "", "names": [], "t": 0.0})


def hire(name, task, role="研究员", gen=None):
    g = cr.room_gen() if gen is None else gen
    cr.upsert_member(name, role=role, task=task, deliverable="一份结果", gen=g)
    cr.add_active(name, gen=cr.room_gen())


def by_name(nm):
    return next((m for m in cr.roster() if m.get("name") == nm), {})


# ---------------- ① gen=0 时保护也生效
reset()
g0 = cr.room_gen()
hire("复核员", "复核撤下机制")
check("① 世代号=0 时本轮干过活 → _served_this_round 为真",
      cr._served_this_round(by_name("复核员")) is True,
      {"gen": g0, "served_gen": by_name("复核员").get("served_gen")})

# ---------------- ② sweep：有关留岗待机，无关才撤
reset()
hire("复核员", "复核撤下机制")
hire("回归检查", "跑回归测试")
cr.add_active("查交通")            # 在岗但跟这句话完全无关
# ★ 2026-12-21（用户口径）：待机员工留不留 = 主智能体判定（之前类似任务用过 / 已经用过 /
#   未来可能要用）→ 主智能体 keep 时盖 kept_gen 印记；没被判定的、又对不上的 → 及时清理。
cr.prune_members(keep=["复核员", "回归检查"], reason="本轮复核还要用")
r = cr.sweep_active("同样，多轮中只要是跟一个任务有关的都得留，而且要处于待机状态")
check("② 主智能体判定要留的两位都没被撤", {"复核员", "回归检查"} <= set(r.get("kept") or []), r)
check("② 完全无关的 查交通 被撤下", "查交通" in (r.get("dropped") or []), r)
check("② 留岗的两位都打上待机标记",
      by_name("复核员").get("standby") is True and by_name("回归检查").get("standby") is True)
check("② 待机员工仍在在岗名单里",
      "复核员" in cr.active_members() and "回归检查" in cr.active_members(), cr.active_members())
_b = cr.active_brief()
check("② 清单里标出（待机）", "（待机）" in _b and "复核员" in _b, _b)
check("② 被撤下的不在名单", "查交通" not in cr.active_members(), cr.active_members())

# ---------------- ③ 重新派活 → 待机清掉
cr.upsert_member("复核员", role="复核员", task="复核新一轮改动", deliverable="一份结论",
                 gen=cr.room_gen())
check("③ 重新派活 → 待机标记清掉", not by_name("复核员").get("standby"), by_name("复核员"))

# ---------------- ④ prune_active：有关留下待机 / 无关撤下
reset()
g = cr.room_gen()
hire("查价格", "查三家供应商的报价", gen=g - 1)
cr.add_active("查价格", gen=g)
res = cr.prune_active("帮我查三家供应商的报价")
check("④ 有关 → 留下且待机",
      "查价格" in (res.get("kept") or []) and by_name("查价格").get("standby") is True, res)

reset()
g = cr.room_gen()
hire("查价格", "查三家供应商的报价", gen=g - 1)
cr.add_active("查价格", gen=g)
res = cr.prune_active("今天天气怎么样")
check("④ 完全无关 → 撤下", res.get("dropped") == ["查价格"], res)
check("④ 撤下的不在名单、也没有待机标记",
      "查价格" not in cr.active_members() and not by_name("查价格").get("standby"))

# ---------------- ⑤ 主智能体没判定要留、词面也对不上 → 及时清理
reset()
hire("查景点", "查 广州塔 门票价格和开放时间")
r5 = cr.sweep_active("把 backend/collab_room.py 的回归测试跑一遍")
check("⑤ 干过活但没被主智能体判定要留、又对不上 → 及时清理",
      "查景点" in (r5.get("dropped") or []) and "查景点" not in cr.active_members(), r5)

print("\n=== 结果：通过 %d / 失败 %d ===" % (sum(1 for x in _R if x), sum(1 for x in _R if not x)))
sys.exit(0 if all(_R) else 1)
