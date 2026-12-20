# -*- coding: utf-8 -*-
"""「撤下即停」+「复读旧派活拦截」回归测试（2026-12-20）

背景（用户报的 bug）：
  在岗名单只剩 1 位，协作室上却有好几个「查景点 / 查交通 / 写Word」还在跑。
  根因：sweep_active 撤下员工时只改名单、不喊停 → 旧线程继续跑继续发消息；
        另外 spawn_subagents 把「上一轮已撤下的旧员工 + 一模一样的旧任务」整包重派了。

覆盖：
  1) cancel_members / is_cancelled / 重新上岗清掉取消记录
  2) sweep_active 撤下 → 该员工被标记取消
  3) prune_members 撤下 → 该员工被标记取消
  4) 端到端：子智能体被撤下 → should_stop 立刻为 True、不再产出、不再写协作室
  5) 复读旧派活（全是已撤下的旧员工 + 同任务）→ 被 spawn_subagents 拦下

跑法：python backend/_feature_tests/test_cancel_on_prune_20261220.py
用临时数据目录（HARWORDY_SANDBOX_DATA），不碰真实协作室数据、不联网。
"""
import os
import sys
import tempfile
import threading
import time

ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
sys.path.insert(0, ROOT)
_TMP = tempfile.mkdtemp(prefix="hw_cancel_test_")
os.environ["HARWORDY_SANDBOX_DATA"] = _TMP

from backend import collab_room as cr          # noqa: E402
from backend import subagent as sa             # noqa: E402
from backend import deepseek_client as ds      # noqa: E402

_R = []


def check(name, cond, detail=""):
    _R.append(bool(cond))
    print(("PASS " if cond else "FAIL ") + name + ((" | " + str(detail)) if detail else ""))


# ---------------------------------------------------------------- 1. 基础语义
t0 = time.time() - 1
cr.cancel_members(["查景点", "查交通"])
check("① 取消后 is_cancelled 为真", cr.is_cancelled("查景点", since=t0) and cr.is_cancelled("查交通", since=t0))
check("① 没取消的人不受影响", not cr.is_cancelled("其他人", since=t0))
time.sleep(0.05)
check("① 取消之后才开工的（since 更晚）不算被取消", not cr.is_cancelled("查景点", since=time.time()))
cr.add_active("查景点")
check("① 重新上岗 → 清掉取消记录", not cr.is_cancelled("查景点", since=t0))

# ---------------------------------------------------------------- 2. sweep_active 撤下
cr._save_active(["主智能体", "查交通", "写Word"])
r = cr.sweep_active("帮我看一下这段 Python 代码的报错堆栈，修掉递归 bug")
check("② sweep 撤下了无关员工", set(r["dropped"]) == {"查交通", "写Word"}, r)
check("② sweep 撤下的员工被标记取消", cr.is_cancelled("查交通", since=t0) and cr.is_cancelled("写Word", since=t0))
check("② sweep 后名单只剩主智能体", cr.active_members() == ["主智能体"], cr.active_members())

# ---------------------------------------------------------------- 3. prune_members 撤下
cr.add_active("审代码")
cr.add_active("查景点")
out = cr.prune_members(drop=["查景点"], keep=["审代码"], reason="测试")
check("③ prune_members 撤下并标记取消", "查景点" in out["dropped"] and cr.is_cancelled("查景点", since=t0), out["dropped"])

# ---------------------------------------------------------------- 假流函数
_orig_stream = ds.chat_stream_with_tools


def _mk_ctx(events, **kw):
    c = {"ds_key": "sk-test", "history": [], "emit_ui": events.append,
         "subagent_board": {}}
    c.update(kw)
    return c


def _mk_args(tasks, extra=None):
    a = {"tasks": tasks, "review": {"max_rounds": 1, "criteria": "要点齐全"}}
    if extra:
        a.update(extra)
    return a


# ------------------------------------------------- 4. 端到端：被撤下的员工立刻停
ev_jia = threading.Event()
ev_yi = threading.Event()
calls = {"yi": 0, "review": 0}


def fake_cancel(messages, model, api_key, tools, executor, **kw):
    txt = str((messages or [{}])[-1].get("content") or "")
    should_stop = kw.get("should_stop")
    if "任务甲" in txt:
        yield ("content", "甲的结论：3 条要点")
        ev_jia.set()
        return
    if "任务乙" in txt:
        calls["yi"] += 1
        ev_yi.set()
        ev_jia.wait(5)
        # 模拟主智能体清点：乙 被撤下
        cr.cancel_members(["乙"])
        for i in range(3):
            if should_stop and should_stop():
                return
            yield ("content", "乙片段%d；" % i)
        return
    calls["review"] += 1
    yield ("content", '{"pass": true, "score": 9, "issues": []}')


ds.chat_stream_with_tools = fake_cancel
evs = []
out4 = sa.run(_mk_args([
    {"name": "甲", "role": "研究员", "task": "任务甲：查一件事", "deliverable": "3 条要点"},
    {"name": "乙", "role": "研究员", "task": "任务乙：查另一件事", "deliverable": "3 条要点"},
]), _mk_ctx(evs), [])
check("④ 乙 真的起跑过", calls["yi"] >= 1, "调用 %d 次" % calls["yi"])
check("④ 乙 被撤下后不再产出内容", "乙片段" not in out4, out4[:100].replace("\n", " "))
check("④ 乙 记成失败（不是「完成」）", "（失败" in out4)
check("④ 甲 的结论仍交回", "甲的结论：3 条要点" in out4)
# 被撤下后不再往协作室写它的消息
_after = [m for m in cr.recent(limit=400) if m.get("sender") == "乙"
          and float(m.get("t") or 0) > float(cr._rec_of(cr._load_cancelled().get("乙")).get("t") or 0) + 0.01]
check("④ 乙 被撤下后不再往协作室写消息", len(_after) == 0, "仍有 %d 条" % len(_after))

# ------------------------------------------------- 5. 复读旧派活 → 拦截
for nm in ("丙", "丁"):
    cr.upsert_member(nm, role="研究员", task="任务%s：查一件事" % nm,
                     deliverable="3 条要点", gen=cr.room_gen())
    cr.cancel_members([nm])
out5 = sa.run(_mk_args([
    {"name": "丙", "role": "研究员", "task": "任务丙：查一件事", "deliverable": "3 条要点"},
    {"name": "丁", "role": "研究员", "task": "任务丁：查一件事", "deliverable": "3 条要点"},
]), _mk_ctx([]), [])
check("⑤ 复读上一轮已撤下的旧派活 → 被拦下", "拦下" in out5, out5[:120])

# ------------------------------------------------- 6. seq 机制：重新上岗不复活老线程
s0 = cr.cancel_seq("戊")
cr.cancel_members(["戊"])
s1 = cr.cancel_seq("戊")
cr.add_active("戊")
check("⑥ 撤下 → seq +1", s1 == s0 + 1, (s0, s1))
check("⑥ 重新上岗后 seq 不回退（老线程仍然停）", cr.cancel_seq("戊") == s1)

# ------------------------------------------------- 7. 复读拦截不误拦：shared 很长但任务不同
long_shared = "共同约束：" + "背景说明" * 30
for nm in ("己", "庚"):
    cr.upsert_member(nm, role="研究员",
                     task="【所有子任务共同约束（主智能体统一给定，必须一致遵守）】" + long_shared
                          + "\n\n旧任务：查一件事",
                     deliverable="3 条要点", gen=cr.room_gen())
    cr.cancel_members([nm])


def fake_ok(messages, model, api_key, tools, executor, **kw):
    yield ("content", "结论：做完了")


ds.chat_stream_with_tools = fake_ok
out7 = sa.run(_mk_args([
    {"name": "己", "role": "研究员", "task": "全新任务：写一份测试报告", "deliverable": "3 条要点"},
    {"name": "庚", "role": "研究员", "task": "全新任务：做一次数据核对", "deliverable": "3 条要点"},
], extra={"shared": long_shared}), _mk_ctx([]), [])
check("⑦ shared 很长但任务不同 → 不误拦", "拦下" not in out7, out7[:80])

ds.chat_stream_with_tools = _orig_stream

print("\n=== 结果：通过 %d / 失败 %d ===" % (sum(1 for x in _R if x), sum(1 for x in _R if not x)))
sys.exit(0 if all(_R) else 1)
