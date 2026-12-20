# -*- coding: utf-8 -*-
"""「三套名单共用同一份 team」+「不许有隐藏不报的子智能体」回归测试（2026-12-21 用户要求）

用户报：左侧「子智能体名单」7 个（质量监督员·1/2/3组、质检员·1/2/3组、质检员（终检）），
        右侧「智能体」tab 只有 4 个（主智能体 + 3 位员工），名字对不上。
根因：
  ① 左侧 renderSubs 直接读 tl.subs（本轮事件流），没走 team 对齐 → 跟另外两处各说各话；
  ② team() 只取 active_members —— 自动派生的质量把关员工在 prune_active 时被当「无关」撤下
     （task 只有「自动派生（本轮质量把关）」，跟新任务词面对不上）→ team 里没有它们；
  ③ 没有「正在跑」的登记表 → 在跑但不在 active 的员工 = 隐藏不报。

覆盖：
  ① subagent.live_subs / live_add / live_clear 登记表；
  ② team() = active_members ∪ 正在跑的子智能体（不多不少，一个不漏）；
  ③ prune_active / sweep_active 绝不撤「还在跑」的员工；
  ④ 前端三处（左侧 renderSubs / 右侧 renderSubsDock / 协作室成员条）都只认 team；
  ⑤ 用 node 真跑 _teamAlign：subs 有 8 张卡、team 4 个人 → 输出恰好 4 个名字，不多不少。
"""
import os
import re
import sys
import json
import shutil
import tempfile
import subprocess

_ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
sys.path.insert(0, _ROOT)

from backend import collab_room as cr  # noqa: E402
from backend import subagent as sa  # noqa: E402

_TMP = tempfile.mkdtemp()
cr._data_dir = lambda: _TMP
_R = []


def check(name, cond, detail=""):
    _R.append(bool(cond))
    print(("PASS " if cond else "FAIL ") + name + ((" | " + str(detail)) if detail else ""))


def reset():
    shutil.rmtree(_TMP, ignore_errors=True)
    os.makedirs(_TMP, exist_ok=True)
    cr._LAST_MENTION.update({"text": "", "names": [], "t": 0.0})
    sa._LIVE_BY_TID.clear()


def read(rel):
    with open(os.path.join(_ROOT, rel), "r", encoding="utf-8", errors="ignore") as f:
        return f.read()


def team_names():
    return [x["name"] for x in cr.team()]


# ---------------- ① live 登记表 ----------------
reset()
check("① 初始 live_subs 为空", sa.live_subs() == [], sa.live_subs())
sa.live_add(["质量监督员·1组", "质检员·1组"])
check("① live_add 后能取到", set(sa.live_subs()) == {"质量监督员·1组", "质检员·1组"}, sa.live_subs())
sa.live_clear()
check("① live_clear 后清空", sa.live_subs() == [], sa.live_subs())

# ---------------- ② team() = active ∪ live（不多不少）----------------
reset()
g = cr.room_gen()
for nm, role in (("复核撤下机制", "代码复核员"), ("实测中断待机", "行为实测员"), ("回归检查", "回归测试员")):
    cr.upsert_member(nm, role=role, task="验证名单机制", deliverable="结论", gen=g)
    cr.add_active(nm, gen=g)
base = team_names()
check("② 只有 active 时 team = 主智能体 + 3 位员工",
      base == ["主智能体", "复核撤下机制", "实测中断待机", "回归检查"], base)

sa.live_add(["质量监督员·1组", "质检员·1组", "质检员（终检）"])
t = team_names()
check("② 正在跑的自动派生员工 一定在 team 里（不许隐藏不报）",
      all(x in t for x in ["质量监督员·1组", "质检员·1组", "质检员（终检）"]), t)
check("② 不多不少：team = active ∪ live（无重复）",
      set(t) == set(base) | {"质量监督员·1组", "质检员·1组", "质检员（终检）"}
      and len(t) == len(set(t)), t)

# ---------------- ③ prune_active / sweep_active 不撤「还在跑」的 ----------------
sa.live_add(["实测中断待机"])          # 这位在 active 里、而且还在跑
r = cr.prune_active("今天天气怎么样")
check("③ prune_active 不撤正在跑的员工（实测中断待机）",
      "实测中断待机" in r["kept"], r)
check("③ prune_active 照常撤掉无关且没在跑的（复核撤下机制 / 回归检查）",
      "复核撤下机制" in r["dropped"] and "回归检查" in r["dropped"], r)
t2 = team_names()
check("③ prune 之后 team 里正在跑的仍在（质量监督员·1组 走 live 并集）",
      "质量监督员·1组" in t2 and "实测中断待机" in t2, t2)
r2 = cr.sweep_active("继续改一下名单机制的代码")
check("③ sweep_active 不撤正在跑的员工", "实测中断待机" in r2["kept"], r2)

sa.live_clear()
t3 = team_names()
check("③ 收工（live_clear）后：不在 active 的自动派生员工从 team 消失（不多留）",
      "质量监督员·1组" not in t3, t3)
check("③ 收工后 team 与 active_members 完全一致",
      t3 == [n for n in cr.active_members() if n != "老板"], t3)

# ---------------- ④ 前端三处都只认 team ----------------
_s = read("frontend/sandbox.js")
i0 = _s.find("function renderSubs(tl)")
i1 = _s.find("function ", i0 + 10)
blk = _s[i0:i1]
check("④ 左侧 renderSubs 走 team 对齐", "_teamAlign(subs, _teamCache)" in blk, blk[:120])
check("④ 右侧 renderDock 走 team 对齐",
      re.search(r"if \(_teamCache\) subs = _teamAlign\(subs, _teamCache\);", _s) is not None)
check("④ 右侧 renderSubsDock 走 team 对齐",
      "_teamCache ? _teamAlign((tl && tl.subs) || [], _teamCache)" in _s)
check("④ 协作室成员条读 team（d.team.map）",
      "d.team ? d.team.map(function (x) { return x.name; })" in _s)
check("④ team 变化时左侧名单也重绘",
      "if (S.ov && !S.ov.mask.hidden) renderSubs(S.ovTl || S.tl);" in _s)
check("④ 左侧标题已同步为「智能体名单」（含主智能体，与 team 一致）",
      "👥 智能体名单 <b class=\"sbx-slcnt\"></b> 人" in _s)

# ---------------- ⑤ node 真跑 _teamAlign：不多不少 ----------------
try:
    j0 = _s.find("function _teamAlign")
    j1 = _s.find("function _teamPull")
    fn = _s[j0:j1]
    js = fn + """
var subs = [];
for (var i=0;i<7;i++){ subs.push({id:"auto-"+i, name:"自动派生"+i, state:"run", steps:[{text:"x"}]}); }
subs.push({id:"main-coord", name:"主智能体", state:"idle", steps:[]});
var team = [{name:"主智能体"},{name:"复核撤下机制"},{name:"实测中断待机"},{name:"回归检查"}];
var out = _teamAlign(subs, team).map(function(x){return x.name;});
console.log(JSON.stringify(out));
"""
    p = subprocess.run(["node", "-e", js], capture_output=True, timeout=30)
    out = p.stdout.decode("utf-8", "replace").strip()
    names = json.loads(out) if out.startswith("[") else []
    check("⑤ node 实跑 _teamAlign：7 张旧卡 + team 4 人 → 输出恰好 team 的 4 个名字（不多不少）",
          names == ["主智能体", "复核撤下机制", "实测中断待机", "回归检查"],
          out or p.stderr.decode("utf-8", "replace")[:200])
except Exception as e:                                       # noqa: BLE001
    check("⑤ node 实跑 _teamAlign", False, repr(e))

print("\n=== 结果：通过 %d / 失败 %d ===" % (sum(1 for x in _R if x), sum(1 for x in _R if not x)))
sys.exit(0 if all(_R) else 1)
