# -*- coding: utf-8 -*-
"""自动派生员工进在岗名单 回归测试（2026-12-20）

背景（用户报）：面板「智能体(8)」有质检员/质量监督员，协作室在岗名单和分工报告却只有 3 个。
根因：spawn 只给主智能体派的 specs 调 add_active，自动派生的 质检员 / 质量监督员 / 质检员（终检）没登记。

覆盖：
  1) spawn（review 开）后，在岗名单含 质检员 / 质量监督员 / 质检员（终检）
  2) 面板 emit 事件里有同名员工卡（面板与名单一致）
  3) 质检员历史上被撤下过（cancel seq > 0）→ 本轮重新登记后仍能正常跑（_seq0 基线没漏）
跑法：python backend/_feature_tests/test_auto_derived_active_20261220.py
"""
import os, sys, tempfile
try:                       # ★ 2026-12-20：Windows 控制台 GBK 打不出「⊆」→ 统一 UTF-8 输出
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")
except Exception:
    pass
ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
sys.path.insert(0, ROOT)
_TMP = tempfile.mkdtemp(prefix="hw_autoderived_test_")
os.environ["HARWORDY_SANDBOX_DATA"] = _TMP

from backend import collab_room as cr
from backend import subagent as sa
from backend import deepseek_client as ds

_R = []
def check(name, cond, detail=""):
    _R.append(bool(cond))
    print(("PASS " if cond else "FAIL ") + name + ((" | " + str(detail)) if detail else ""))

# 先把「质检员」历史撤下过（模拟老数据：cancel seq > 0）
cr.cancel_members(["质检员", "质量监督员"])

_seen_during = set()

def fake(messages, model, api_key, tools, executor, **kw):
    _seen_during.update(cr.active_members())   # 记录 spawn 过程中的在岗名单
    txt = str((messages or [{}])[-1].get("content") or "")
    if "任务甲" in txt:
        yield ("content", "甲的结论：3 条要点")
        return
    if "任务乙" in txt:
        yield ("content", "乙的结论：3 条要点")
        return
    if "质检" in txt or "终检" in txt or "审查" in txt or "审核" in txt or "监督" in txt:
        yield ("content", '{"pass": true, "score": 9, "issues": []}')
        return
    yield ("content", '{"pass": true, "score": 9, "issues": []}')

ds.chat_stream_with_tools = fake
evs = []
ctx = {"ds_key": "sk-test", "history": [], "emit_ui": evs.append, "subagent_board": {}}
out = sa.run({"tasks": [
    {"name": "甲", "role": "研究员", "task": "任务甲：查一件事", "deliverable": "3 条要点"},
    {"name": "乙", "role": "研究员", "task": "任务乙：查另一件事", "deliverable": "3 条要点"},
], "review": {"max_rounds": 1, "criteria": "要点齐全"}}, ctx, [])

act = cr.active_members()
print("active =", act)
check("① spawn 过程中在岗名单含 质检员", "质检员" in _seen_during, sorted(_seen_during))
check("① spawn 过程中在岗名单含 质量监督员", "质量监督员" in _seen_during)
check("① spawn 过程中在岗名单含 质检员（终检）", "质检员（终检）" in _seen_during)
check("① 主智能体派的 甲/乙 也在", "甲" in act and "乙" in act)
# ★ 2026-12-21（用户要求）：监督员/质检员每轮收尾撤下，下一轮按需重新派
check("① 收尾后自动派生员工已撤下（不占名单）",
      not ({"质检员", "质量监督员", "质检员（终检）"} & set(act)), act)

names = {e.get("name") for e in evs if isinstance(e, dict) and e.get("type") == "subagent"}
check("② 面板 emit 里有 质检员", "质检员" in names, sorted(n for n in names if n))
check("② 面板 emit 里有 质量监督员", "质量监督员" in names, sorted(n for n in names if n))
check("② 面板 emit 里有 质检员（终检）", "质检员（终检）" in names)
check("② 名单 ⊆ 面板（名单里的都在面板上）",
      set(act) - {"主智能体"} <= names | {"甲", "乙"}, (set(act) - {"主智能体"}) - names)

check("③ 质检员跑出了结论（没被历史 seq 判死）", "质检" in out or "通过" in out, out[:120])

print("\n=== 结果：通过 %d / 失败 %d ===" % (sum(_R), len(_R) - sum(_R)))
sys.exit(0 if all(_R) else 1)
