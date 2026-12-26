# -*- coding: utf-8 -*-
"""「协作室名单 = 智能体清单」共用同一套数据源 回归测试（2026-12-20 用户要求）

用户原话：为什么协作室和智能体清单不一致？协作室名单必须和智能体清单共用同一套啊，
而且为什么协作室里那些质检监督都没有？

覆盖：
  ① collab_room.team() = 本轮在岗名单（主智能体第一）+ 角色 / 颜色 / 待机标记
  ② team() 与 active_members() 永远同一套（撤下后两边一起少）
  ③ /api/sandbox/room 返回 team 字段（唯一数据源）
  ④ 前端：协作室成员条读 team；智能体清单按 team 对齐（_teamAlign），不再只读 tl.subs
  ⑤ 自动派生的 质检员 / 监督员 在 spawn 时登记进在岗名单（add_active）
"""
import os
import re
import sys
import tempfile

_ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
sys.path.insert(0, _ROOT)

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


def read(rel):
    with open(os.path.join(_ROOT, rel), "r", encoding="utf-8", errors="ignore") as f:
        return f.read()


# ---------------- ① team() 形状
reset()
t = cr.team()
check("① 空名单时 team 只有主智能体", [x["name"] for x in t] == ["主智能体"], t)
check("① 主智能体 role=协调员、main=True",
      t[0]["role"] == "协调员" and t[0].get("main") is True, t[0])

# ---------------- ② 加人 / 待机 / 撤下 → team 与 active 同一套
reset()
g = cr.room_gen()
cr.upsert_member("复核撤下机制", role="代码复核员", task="复核", deliverable="结论", gen=g)
cr.add_active("复核撤下机制", gen=g)
cr.upsert_member("质检员·1组", role="质检员", task="查产物", deliverable="质检结论", gen=g)
cr.add_active("质检员·1组", gen=g)
cr.upsert_member("监督员", role="监督员", task="监督", deliverable="审核结论", gen=g)
cr.add_active("监督员", gen=g)
t = cr.team()
names = [x["name"] for x in t]
check("② team 与 active_members 完全同一套（顺序也一致）", names == cr.active_members(), names)
check("② 质检员 / 监督员 都在 team 里",
      "质检员·1组" in names and "监督员" in names, names)
check("② 角色/颜色带出来",
      next(x for x in t if x["name"] == "质检员·1组")["role"] == "质检员"
      and next(x for x in t if x["name"] == "监督员")["role"] == "监督员", t)
cr.set_standby(["质检员·1组"], True)
check("② 待机标记同步到 team",
      next(x for x in cr.team() if x["name"] == "质检员·1组")["standby"] is True)
cr.add_active("临时工")            # 没干过活（无 served_gen）→ 可被撤下
cr.prune_members(drop=["临时工"])
t2 = cr.team()
check("② 撤下后 team 和 active 一起少（不留孤儿）",
      "临时工" not in [x["name"] for x in t2] and "临时工" not in cr.active_members(), t2)
check("② 本轮干过活的仍受保护（不在 team 里消失）",
      "质检员·1组" in [x["name"] for x in t2], t2)

# ---------------- ③ 接口返回 team
_m = read("backend/main.py")
check("③ /api/sandbox/room 返回 team 字段", '"team": collab_room.team()' in _m)
check("③ collab_room 有 team()", "def team() -> list:" in read("backend/collab_room.py"))

# ---------------- ④ 前端两处共用 team
_s = read("frontend/sandbox.js")
check("④ 协作室成员条读 team（d.team.map）", "d.team ? d.team.map(function (x) { return x.name; })" in _s)
check("④ 智能体清单按 team 对齐（renderDock 里 _teamAlign）",
      re.search(r"if \(_teamCache\) subs = _teamAlign\(subs, _teamCache\);", _s) is not None)
check("④ renderSubsDock 也走 team 对齐",
      "_teamCache ? _teamAlign((tl && tl.subs) || [], _teamCache)" in _s)
check("④ 有 _teamPull 拉同一份 /api/sandbox/room",
      re.search(r"function _teamPull\(\)[\s\S]{0,600}?fetch\(\"/api/sandbox/room\?limit=1\"[^)]*no-store", _s) is not None)

# ---------------- ⑤ 自动派生的质检 / 监督要进在岗名单
_sa = read("backend/subagent.py")
# ★ 2026-12-26：实现已从「_auto_gs = list(_RVG) ... += list(_QCG)」改成 for 循环逐个 append
#   （监督员 / 质检员各自要挂 targets），旧正则失配 → 改成定位 _auto_gs 块再查 add_active 调用。
_i = _sa.find("_auto_gs = []")
blk = _sa[_i:_i + 2600] if _i >= 0 else ""
check("⑤ spawn 时把 监督员 / 质检员 一并 add_active",
      bool(blk) and "add_active(_an, gen=run_gen)" in blk, bool(blk))

print("\n=== 结果：通过 %d / 失败 %d ===" % (sum(1 for x in _R if x), sum(1 for x in _R if not x)))
sys.exit(0 if all(_R) else 1)
