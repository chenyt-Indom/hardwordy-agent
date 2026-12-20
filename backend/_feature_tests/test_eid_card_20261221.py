# -*- coding: utf-8 -*-
"""员工工号（ID 卡）实测验证 —— 2026-12-21

背景（用户原话）：
  「给员工发 ID 卡（标识清楚、不重复堆叠、明确分工、主智能体能快速定位并能安排/改工作、
    裁撤时知道撤的是谁）」

覆盖 6 组断言：
  ① team() 每项含 eid/task/deliverable；主智能体 eid=EMP-00；upsert 两人 → EMP-01 / EMP-02
  ② 工号稳定：同名重新 upsert、撤下后再加回，工号不变；新员工取下一个号（不复用）
  ③ active_brief(include_main=True) 每行末尾有「工号 EMP-xx」，原「1) 主智能体 —— 角色：协调员」仍成立
  ④ mention_names('@EMP-02 帮我看下') → 对应员工名；mention_names('@张三 看一下') 照旧能用
  ⑤ prune_members(drop=[...]) 回执文本里撤下的名字带 [EMP-xx]；同名员工不在 team() 重复出现
  ⑥ tools.dispatch('prune_subagents', ...) 返回里「撤下」带工号

跑法：py -3 backend/_feature_tests/test_eid_card_20261221.py
用 tempfile 作 _data_dir，不碰真实 data 目录、不联网。
"""
import os
import re
import sys
import shutil
import tempfile

# 强制 UTF-8 输出：控制台 + 落盘日志都写 UTF-8，避免 GBK 乱码（质检要求可人工核对断言文本）
try:
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    sys.stderr.reconfigure(encoding="utf-8", errors="replace")
except Exception:
    pass

_ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
sys.path.insert(0, _ROOT)

_LOG_PATH = os.path.join(os.path.dirname(os.path.abspath(__file__)), "_eid_card_out_utf8.txt")
_LOG = open(_LOG_PATH, "w", encoding="utf-8")


def _emit(s):
    try:
        print(s)
    except Exception:
        pass
    _LOG.write(s + "\n")
    _LOG.flush()

_TMP = tempfile.mkdtemp(prefix="hw_eid_test_")
os.environ["HARWORDY_SANDBOX_DATA"] = _TMP

from backend import collab_room as cr   # noqa: E402
from backend import subagent as sa      # noqa: E402
from backend import tools as tl         # noqa: E402

cr._data_dir = lambda: _TMP             # 临时目录作 _data_dir（不碰真实 data）
_R = []


def check(name, cond, detail=""):
    _R.append(bool(cond))
    _emit(("PASS " if cond else "FAIL ") + name + ((" | " + str(detail)) if detail else ""))


def reset():
    shutil.rmtree(_TMP, ignore_errors=True)
    os.makedirs(_TMP, exist_ok=True)
    cr._SEQ.update({"id": 0, "loaded": False})
    sa._LIVE_BY_TID.clear()


def team_names():
    return [x["name"] for x in cr.team()]


def team_by():
    return {x["name"]: x for x in cr.team()}


def max_msg_id():
    return max([int(m.get("id") or 0) for m in cr.recent(limit=1000)] or [0])


# ============================================================ ① 工号发放
reset()
tm = cr.team()
check("① team() 首项是主智能体，eid=EMP-00",
      bool(tm) and tm[0]["name"] == "主智能体" and tm[0]["eid"] == "EMP-00", tm)
check("① team() 每项都含 eid / task / deliverable 三个字段",
      all(all(k in x for k in ("eid", "task", "deliverable")) for x in tm),
      [sorted(x.keys()) for x in tm])

g = cr.room_gen()
m1 = cr.upsert_member("张三", role="测试员", task="验证工号", deliverable="结论A", gen=g)
m2 = cr.upsert_member("李四", role="复核员", task="复核清单", deliverable="结论B", gen=g)
cr.add_active("张三", gen=g)
cr.add_active("李四", gen=g)
check("① upsert 两个人 → EMP-01 / EMP-02",
      (m1.get("eid"), m2.get("eid")) == ("EMP-01", "EMP-02"), (m1.get("eid"), m2.get("eid")))
tb = team_by()
check("① team 里张三 EMP-01 / 李四 EMP-02，且带分工 / 交付物",
      tb.get("张三", {}).get("eid") == "EMP-01" and tb.get("李四", {}).get("eid") == "EMP-02"
      and tb["张三"].get("task") == "验证工号" and tb["李四"].get("deliverable") == "结论B", tb)

# ============================================================ ② 工号稳定
m1b = cr.upsert_member("张三", role="测试员", task="换了个新任务", deliverable="新结论", gen=g)
check("② 同名重新 upsert → 工号仍 EMP-01（角色/分工照常更新）",
      m1b.get("eid") == "EMP-01" and team_by().get("张三", {}).get("task") == "换了个新任务", m1b)

cr.prune_members(drop=["张三"], keep=["李四"], reason="工号稳定性测试")
check("② 撤下张三后 team 里没有他", "张三" not in team_names(), team_names())

m1c = cr.upsert_member("张三", role="测试员", task="再招回来", deliverable="结论A2", gen=g)
cr.add_active("张三", gen=g)
check("② 撤下后再加回 → 工号仍 EMP-01",
      m1c.get("eid") == "EMP-01" and team_by().get("张三", {}).get("eid") == "EMP-01", m1c.get("eid"))
check("② 李四工号没变 EMP-02", team_by().get("李四", {}).get("eid") == "EMP-02")
m3 = cr.upsert_member("王五", role="复核员", task="新员工", deliverable="结论C", gen=g)
check("② 新员工王五取下一个号 EMP-03（不复用撤下的号）", m3.get("eid") == "EMP-03", m3.get("eid"))
check("② team() 里张三只出现一次（不重复堆叠）", team_names().count("张三") == 1, team_names())

# ============================================================ ③ active_brief 带工号
brief = cr.active_brief(include_main=True)
blines = [ln for ln in brief.splitlines() if ln.strip()]
body = blines[1:]
check("③ 清单首行「共 3 位：」", blines and blines[0].strip() == "共 3 位：", blines[:1])
check("③ 清单每一行末尾都是「；工号 EMP-xx」",
      len(body) >= 2 and all(re.search(r"；工号 EMP-\d{2}$", ln) for ln in body), body)
check("③ 原有「1) 主智能体 —— 角色：协调员」仍成立，且带工号 EMP-00",
      any(ln.startswith("1) 主智能体 —— 角色：协调员") and ln.endswith("工号 EMP-00") for ln in body),
      body[:1])
check("③ 清单行数与 team() 一致、每位都在",
      len(body) == len(cr.team()) and all(any(n in ln for ln in body) for n in team_names()),
      (team_names(), body))

# ============================================================ ④ @工号 / @名字
g1 = cr.mention_names("@EMP-02 帮我看下")
check("④ mention_names('@EMP-02 帮我看下') → 解析成李四", g1 == ["李四"], g1)
g1b = cr.mention_names("@EMP-01 你也看一下")
check("④ mention_names('@EMP-01 你也看一下') → 解析成张三", g1b == ["张三"], g1b)
g2 = cr.mention_names("@张三 看一下")
check("④ mention_names('@张三 看一下') 照旧能用 → 张三", g2 == ["张三"], g2)

# ============================================================ ⑤ prune_members 回执带工号
prev = max_msg_id()
out = cr.prune_members(drop=["张三"], keep=["李四"], reason="测试撤下")
new_msgs = cr.recent(since=prev, limit=1000)
texts = [str(m.get("text") or "") for m in new_msgs]
hit = [t for t in texts if "撤下" in t and "张三" in t]
check("⑤ prune_members 回执：撤下的名字带工号「张三[EMP-01]」",
      bool(hit) and "张三[EMP-01]" in hit[0], hit[0][:200] if hit else texts)
check("⑤ 回执里留下的员工也带工号「李四[EMP-02]」",
      bool(hit) and "李四[EMP-02]" in hit[0], hit[0][:200] if hit else "")
check("⑤ 返回 dropped=['张三']", out.get("dropped") == ["张三"], out.get("dropped"))

# 同名重复上岗：team() 里仍只出现一次
cr.add_active("张三")
cr.add_active("张三")
cr.upsert_member("张三", role="测试员", task="", deliverable="", gen=g)
names = team_names()
check("⑤ 同名员工不在 team() 重复出现（张三只 1 条）",
      len(names) == len(set(names)) and names.count("张三") == 1, names)
_ros = [x for x in cr.roster() if x.get("name") == "张三"]
check("⑤ 名册里张三也只有一条", len(_ros) == 1, len(_ros))

# ============================================================ ⑥ tools.dispatch('prune_subagents')
cr.add_active("王五", gen=g)
res = tl.dispatch("prune_subagents",
                  {"drop": ["王五"], "keep": ["李四"], "reason": "工号回执测试"}, [], {})
check("⑥ dispatch 返回里「撤下 王五[EMP-03]」带工号", "撤下 王五[EMP-03]" in res, res[:260])
check("⑥ dispatch 返回的当前在岗清单带工号（张三 EMP-01 / 李四 EMP-02）",
      "已清点" in res and "工号 EMP-01" in res and "工号 EMP-02" in res, res[:400])

_emit("\n=== 结果：通过 %d / 失败 %d ===" % (sum(1 for x in _R if x), sum(1 for x in _R if not x)))
_emit("LOG_PATH=" + _LOG_PATH)
_LOG.close()
sys.exit(0 if all(_R) else 1)
