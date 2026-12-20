# -*- coding: utf-8 -*-
"""复杂场景综合验证（2026-12-21）—— 名单机制 8 种复杂情况

① 新一轮完全无关任务 → 待机员工（词面对不上、未被主智能体判定留）被清理
② 主智能体判定留（kept_gen 印记）→ 员工保留
③ 用户 @ 提到某员工 → 绝不撤下
④ spawn 收尾后 质量监督员 / 质检员 / 质检员（终检）被撤下
⑤ 中断（standby_all）→ 员工转待机、不丢名册、在岗名单不变
⑥ 新任务 session_reset → 世代号 +1，旧 add_active 被忽略、旧员工不被拉回
⑦ 延续 / 追问 → 不清空在岗员工
⑧ @主智能体 疑问句不算新任务、不清空在岗
跑法：py -3 backend/_feature_tests/test_complex_roster_20261221.py
"""
import os
import shutil
import sys
import tempfile

try:
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")
except Exception:                                           # noqa: BLE001
    pass

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__)))))

from backend import collab_room as cr                       # noqa: E402
from backend import subagent as sa                          # noqa: E402
from backend import deepseek_client as ds                   # noqa: E402
from backend import sandbox_ledger, self_iterate as _si, lessonloop as _ll  # noqa: E402

_TMP = tempfile.mkdtemp(prefix="hw_complex_roster_")
cr._data_dir = lambda: _TMP
sandbox_ledger._data_dir = lambda: _TMP
_si._actlog = lambda e: None
_ll.record = lambda *a, **k: {"ok": True}

_R = []


def check(name, cond, detail=""):
    _R.append(bool(cond))
    print(("PASS " if cond else "FAIL ") + name + ((" | " + str(detail)) if detail else ""))


def reset():
    shutil.rmtree(_TMP, ignore_errors=True)
    os.makedirs(_TMP, exist_ok=True)
    cr._LAST_MENTION.update({"text": "", "names": [], "t": 0.0})
    cr._LAST_HANDLED.update({"text": "", "t": 0.0, "tr": None})


def hire(name, task, role="研究员", gen=None):
    g = cr.room_gen() if gen is None else gen
    cr.upsert_member(name, role=role, task=task, deliverable="一份结果", gen=g)
    cr.add_active(name, gen=cr.room_gen())


def by_name(nm):
    return next((m for m in cr.roster() if m.get("name") == nm), {})


# ================= ① 新一轮完全无关任务 → 待机员工被清理 =================
reset()
g = cr.room_gen()
hire("查景点", "查广州塔门票价格和开放时间", gen=g - 1)
cr.add_active("查景点", gen=g)
res1 = cr.prune_active("今天天气怎么样")
check("① 完全无关的新任务 → 待机员工被撤下",
      "查景点" in (res1.get("dropped") or []) and "查景点" not in cr.active_members(), res1)
check("① 撤下后 team 里也没有他（不留孤儿）",
      "查景点" not in [x.get("name") for x in cr.team()], [x.get("name") for x in cr.team()])

reset()
hire("查景点", "查广州塔门票价格和开放时间")
cr.on_user_task("今天天气怎么样")
check("① on_user_task 新任务路径同样清理无关员工",
      "查景点" not in cr.active_members(), cr.active_members())

# ================= ② 主智能体判定留（kept_gen）→ 保留 =================
reset()
hire("复核员", "复核撤下机制")
hire("回归检查", "跑回归测试")
cr.prune_members(keep=["复核员", "回归检查"], reason="本轮还要用")
r2 = cr.sweep_active("再跑一遍 backend/collab_room.py 的回归测试")
check("② 主智能体判定留的两位 → 不被撤", {"复核员", "回归检查"} <= set(r2.get("kept") or []), r2)
check("② kept_gen 印记已盖", int(by_name("复核员").get("kept_gen") or -1) == cr.room_gen(),
      by_name("复核员").get("kept_gen"))
check("② 留岗的两位标为待机、仍在名单",
      by_name("复核员").get("standby") is True and "复核员" in cr.active_members())

# ================= ③ 用户 @ 提到某员工 → 绝不撤下 =================
reset()
hire("查价格", "查三家供应商的报价")
cr.add_active("查价格")
r3 = cr.sweep_active("继续，@查价格 把报价发我")
check("③ @查价格 → 词面命中，不撤", "查价格" in (r3.get("kept") or []) and "查价格" in cr.active_members(), r3)

# ================= ④ spawn 收尾后自动派生员工被撤下 =================
reset()


def fake(messages, model, api_key, tools, executor, **kw):
    txt = str((messages or [{}])[-1].get("content") or "")
    if "任务甲" in txt:
        yield ("content", "甲的结论：3 条要点")
        return
    if "质检" in txt or "终检" in txt or "审查" in txt or "审核" in txt or "监督" in txt:
        yield ("content", '{"pass": true, "score": 9, "issues": []}')
        return
    yield ("content", '{"pass": true, "score": 9, "issues": []}')


ds.chat_stream_with_tools = fake
evs = []
ctx = {"ds_key": "sk-test", "history": [], "emit_ui": evs.append, "subagent_board": {}}
sa.run({"tasks": [
    {"name": "甲", "role": "研究员", "task": "任务甲：查一件事", "deliverable": "3 条要点"},
    {"name": "乙", "role": "研究员", "task": "任务乙：查另一件事", "deliverable": "3 条要点"},
], "review": {"max_rounds": 1, "criteria": "要点齐全"}}, ctx, [])
act4 = cr.active_members()
check("④ 收尾后 质检员/质量监督员/质检员（终检）都不在名单",
      not ({"质检员", "质量监督员", "质检员（终检）"} & set(act4)), act4)
check("④ 主智能体派的 甲/乙 还在名单", "甲" in act4 and "乙" in act4, act4)
check("④ 撤下不删名册（下一轮可同名重派）",
      "质检员" in {m.get("name") for m in cr.roster()}, len(cr.roster()))

# ================= ⑤ 中断 → 待机、不丢名册 =================
reset()
hire("复核员", "复核撤下机制")
hire("回归检查", "跑回归测试")
before5 = list(cr.active_members())
cr.standby_all()
check("⑤ 中断后在岗名单不变", cr.active_members() == before5, cr.active_members())
check("⑤ 员工全部转待机",
      by_name("复核员").get("standby") is True and by_name("回归检查").get("standby") is True)
check("⑤ 名册仍在（不丢人）",
      {"复核员", "回归检查"} <= {m.get("name") for m in cr.roster()})

# ================= ⑥ 新任务 session_reset → 世代号 +1 =================
reset()
hire("查景点", "查广州塔门票")
old_gen = cr.room_gen()
cr.session_reset()
new_gen = cr.room_gen()
check("⑥ 世代号 +1", new_gen == old_gen + 1, (old_gen, new_gen))
check("⑥ 清零后在岗只剩主智能体", cr.active_members() == ["主智能体"], cr.active_members())
cr.add_active("查景点", gen=old_gen)
check("⑥ 旧世代 add_active 被忽略", cr.active_members() == ["主智能体"], cr.active_members())
cr.add_active("查景点", gen=new_gen)
check("⑥ 新世代 add_active 正常生效", "查景点" in cr.active_members(), cr.active_members())

# ================= ⑦ 延续 / 追问 → 不清空在岗员工 =================
reset()
cr.post("老板", "老板", "把 backend/collab_room.py 的清理机制改一下", kind="user")
hire("改代码", "改 backend/collab_room.py 清理机制")
before7 = list(cr.active_members())
cv = cr.continuation_verdict("继续改刚才那个文件，再改一下")
cr.on_user_task("继续改刚才那个文件，再改一下")
check("⑦ 延续句被判为延续", bool(cv.get("continued")), cv)
check("⑦ 延续 → 在岗员工不被清空", cr.active_members() == before7, cr.active_members())

# ================= ⑧ @主智能体 疑问句不算新任务 =================
reset()
hire("复核员", "复核撤下机制")
before8 = list(cr.active_members())
check("⑧ @主智能体 疑问句 looks_new_task=False",
      cr.looks_new_task("@主智能体 其他智能体怎么不见了？") is False)
cr.on_user_task("@主智能体 其他智能体怎么不见了？")
check("⑧ @主智能体 疑问句 → 在岗名单不被清空", cr.active_members() == before8, cr.active_members())

print("\n=== 结果：通过 %d / 失败 %d ===" % (sum(1 for x in _R if x), sum(1 for x in _R if not x)))
sys.exit(0 if all(_R) else 1)
