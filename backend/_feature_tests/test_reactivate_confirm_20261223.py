# -*- coding: utf-8 -*-
"""子智能体「停下之后再确认是否重新激活」回归测试（2026-12-23 用户要求）

规则：子智能体停下（置待机 / 被中止 / 卡死被中止 / 停止·暂停）之后，主智能体必须再确认一次：
  · 需要重新激活 → 立刻 add_work（重新派活会清掉「停下待确认」标记）；
  · 不需要 → 明确标注「当前任务已完成，不需要再次激活」+ patrol_subagents(no_reactivate=[名字]) 留痕。

跑法：python backend/_feature_tests/test_reactivate_confirm_20261223.py
用临时数据目录（HARWORDY_SANDBOX_DATA），不碰真实协作室数据、不联网。
"""
import os
import sys
import tempfile

ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
sys.path.insert(0, ROOT)
_TMP = tempfile.mkdtemp(prefix="hw_react_confirm_test_")
os.environ["HARWORDY_SANDBOX_DATA"] = _TMP

from backend import collab_room as cr          # noqa: E402
from backend import subagent as sa             # noqa: E402
from backend import deepseek_client as ds      # noqa: E402

_R = []
try:
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")
except Exception:
    pass


def check(name, cond, detail=""):
    _R.append(bool(cond))
    print(("PASS " if cond else "FAIL ") + name + ((" | " + str(detail)) if detail else ""))


def _seed(name, role="研究员"):
    cr.upsert_member(name, role=role, task="查一件事", deliverable="3 条要点",
                     gen=cr.room_gen())
    cr.add_active(name)
    return name


_seed("甲")
_seed("乙")

# ---------------------------------------------------------------- 1. 登记 / 读取 / 清除
sa._react_pending_clear(["甲", "乙"])
sa._react_pending_add(["甲"], "已置待机")
rp = sa.react_pending()
check("① 停下后记入「待确认」名单", "甲" in rp and rp["甲"].get("why") == "已置待机", rp)
sa._react_pending_clear(["甲"])
check("① 清除后名单为空", "甲" not in sa.react_pending())

# ---------------------------------------------------------------- 2. patrol_subagents(standby)
out_sb = sa.patrol_subagents({"standby": ["甲"]})
check("② standby 输出要求「再确认一次」", "停下后必须再确认一次" in out_sb, out_sb[:160].replace("\n", " "))
check("② standby 输出提示「停下后待确认」", "停下后待确认" in out_sb)
check("② standby 后 甲 在待确认名单里", "甲" in sa.react_pending(), list(sa.react_pending()))
_m = next((x for x in cr.roster() if x.get("name") == "甲"), {})
check("② standby 后 甲 状态是 standby", str(_m.get("state")) == "standby", _m.get("state"))

# ---------------------------------------------------------------- 3. 在岗清单里标 ⚠
brief = cr.active_brief(include_main=True)
check("③ 在岗清单标出「⚠ 已停下待确认」", "已停下待确认" in brief and "甲" in brief, brief[:200].replace("\n", " "))

# ---------------------------------------------------------------- 4. no_reactivate 标注
out_nr = sa.patrol_subagents({"no_reactivate": ["甲"]})
check("④ no_reactivate 输出标注「当前任务已完成，不需要再次激活」",
      "已标注「当前任务已完成，不需要再次激活」" in out_nr, out_nr[:160].replace("\n", " "))
check("④ 标注后 甲 从待确认名单移除", "甲" not in sa.react_pending(), list(sa.react_pending()))
_m2 = next((x for x in cr.roster() if x.get("name") == "甲"), {})
check("④ 甲 的 doing 写成「当前任务已完成，不需要再次激活」",
      str(_m2.get("doing")) == "当前任务已完成，不需要再次激活", _m2.get("doing"))
brief2 = cr.active_brief(include_main=True)
check("④ 标注后在岗清单不再标 ⚠", "已停下待确认" not in brief2)

# ---------------------------------------------------------------- 5. abort 也记待确认 + 输出要求
out_ab = sa.patrol_subagents({"abort": ["乙"], "reason": "测试"})
check("⑤ abort 输出要求「再确认一次」", "停下后必须再确认一次" in out_ab, out_ab[:160].replace("\n", " "))
check("⑤ abort 后 乙 在待确认名单里", "乙" in sa.react_pending(), list(sa.react_pending()))

# ---------------------------------------------------------------- 6. 自动巡视会催
sa._PATROL["helped"].clear()
act = sa._patrol_once()
check("⑥ 自动巡视提醒未确认的员工", "还没确认是否重新激活" in act and "乙" in act, act[:200].replace("\n", " "))

# ---------------------------------------------------------------- 7. 重新派活 = 重新激活 → 清掉待确认
def fake_stream(messages, model, api_key, tools, executor, **kw):
    txt = str((messages or [{}])[-1].get("content") or "")
    if "任务" in txt:
        yield ("content", "结论：做完了")
        return
    yield ("content", '{"pass": true, "score": 9, "issues": []}')


_orig = ds.chat_stream_with_tools
ds.chat_stream_with_tools = fake_stream
try:
    ctx = {"ds_key": "sk-test", "history": [], "emit_ui": (lambda _m: None), "subagent_board": {}}
    sa.run({"tasks": [{"name": "乙", "role": "研究员", "task": "任务：再查一件事",
                       "deliverable": "要点"}],
            "review": {"enabled": False}}, ctx, [])
finally:
    ds.chat_stream_with_tools = _orig
check("⑦ 重新派活（add_work/spawn）后 乙 不再待确认", "乙" not in sa.react_pending(),
      list(sa.react_pending()))

# ---------------------------------------------------------------- 8. 源码接线检查
_here = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
with open(os.path.join(_here, "main.py"), "r", encoding="utf-8") as f:
    _mp = f.read()
check("⑧ 系统提示含「子智能体停下之后必须再确认一次」", "子智能体停下之后必须再确认一次" in _mp)
check("⑧ 终止/暂停转待机时记入待确认", _mp.count("_react_pending_add(") >= 2, _mp.count("_react_pending_add("))
with open(os.path.join(_here, "tools.py"), "r", encoding="utf-8") as f:
    _tp = f.read()
check("⑧ patrol_subagents schema 有 no_reactivate", '"no_reactivate"' in _tp)
check("⑧ patrol 描述含「必须再确认一次」", "必须再确认一次" in _tp)

print("\n=== 结果：通过 %d / 失败 %d ===" % (sum(1 for x in _R if x), sum(1 for x in _R if not x)))
sys.exit(0 if all(_R) else 1)
