# -*- coding: utf-8 -*-
"""回归测试（2026-12-21 用户报）：
「智能体数目对不上，而且报告清单中也不对」

① 注入给主智能体的在岗清单（active_brief(include_main=True)）与界面「智能体名单」(team)
   **同一份、名字人数完全一致**（含主智能体·协调）→ 收尾分工报告自然对齐；
② main.py 三处注入（对话 / 云通道 / 群聊）都传 include_main=True；
③ 画布「并行调度 · N 个子智能体」与 mini 画布的数字也按 team 对齐（不再用 raw tl.subs）；
④ 前端 Markdown 表格：某行单元格比表头多时，多出来的内容移出表格（不再多出一列）。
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


reset()
g = cr.room_gen()
for nm, role in (("复核改动落地", "代码复核员"), ("实测名单一致", "测试员"),
                 ("回归检查", "回归测试员"), ("复杂场景验证", "场景测试员")):
    cr.upsert_member(nm, role=role, task="验证名单机制", deliverable="结论", gen=g)
    cr.add_active(nm, gen=g)
    cr.set_standby([nm], True)

team = [x["name"] for x in cr.team()]
brief = cr.active_brief(include_main=True)
check("① team 5 人（含主智能体）", team == ["主智能体", "复核改动落地", "实测名单一致", "回归检查", "复杂场景验证"], team)
check("① 清单写「共 5 位」", "共 5 位" in brief, brief[:80])
check("① 清单里每一位 team 成员都在（名字原样、不多不少）",
      all(n in brief for n in team) and brief.count("—— 角色：") == 5, brief[:200])
check("① 主智能体角色=协调员（与 team() 一致）", "1) 主智能体 —— 角色：协调员" in brief, brief[:120])
_b0 = cr.active_brief()
# ★ 2026-12-26：每行新增了「上级 主智能体」字段（分组调度），文本里出现「主智能体」三个字是正常的 ——
#   原断言按字面查「主智能体 not in」会误判。改成查「默认清单里没有主智能体这一条」。
check("① 默认 active_brief() 仍是「只列子智能体」4 位（原有口径不变）",
      "共 4 位" in _b0 and "1) 主智能体" not in _b0 and "5) 主智能体" not in _b0, _b0[:80])

_m = read("backend/main.py")
check("② 对话路径传 include_main=True", "_rb0 = _cr_room.active_brief(include_main=True)" in _m)
check("② 云通道路径传 include_main=True", "_rb1 = _cr_room.active_brief(include_main=True)" in _m)
check("② 群聊路径传 include_main=True", "_rbh = _cr_hive.active_brief(include_main=True)" in _m)
check("② 提示里说明清单含主智能体·协调", _m.count("含主智能体·协调") >= 3, _m.count("含主智能体·协调"))
check("② 分工报告模板要求表格后换行+空一行", "必须换行 + 空一行" in _m)

_s = read("frontend/sandbox.js")
i0 = _s.find("function drawBranches(")
i1 = _s.find("function drawMiniSubs(")
blk = _s[i0:i1]
check("③ 画布分支面板按 team 对齐", "_teamAlign(subs, _teamCache)" in blk, blk[:200])
check("③ 分支面板仍读 tl.subs 作底稿", "var subs = tl.subs || [];" in blk)
j0 = _s.find("function drawMiniSubs(")
j1 = _s.find("function paint(")
blk2 = _s[j0:j1]
check("③ mini 画布也按 team 对齐", "_teamAlign(subs, _teamCache)" in blk2, blk2[:200])

_a = read("frontend/app.js")
check("④ 表格渲染：多出的单元格移出表格（extras）",
      "const extras = [];" in _a and "rc.slice(hdr.length)" in _a and "extras[ei]" in _a)
check("④ 表格渲染：列数不足补空格", 'while (rc.length < hdr.length) rc.push("")' in _a)

print("\n=== 结果：通过 %d / 失败 %d ===" % (sum(1 for x in _R if x), sum(1 for x in _R if not x)))
sys.exit(0 if all(_R) else 1)
