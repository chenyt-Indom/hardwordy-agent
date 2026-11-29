# -*- coding: utf-8 -*-
"""RSI 体系加固的回归测试（2026-11-29 第二轮）。

覆盖三件事，每件都对着一个真实会出错的场景：
  T1 经验库：同一 plan_id 不重复记；方向归并正确；有效/死路能区分
  T2 泛化降噪：单次错一题不再直接判过拟合（但单次值仍被记录）
  T3 keep 二次确认：第一次 keep 只挂起、第二次 keep 才确证，且落进经验库
"""
import json
import os
import shutil
import sys
import tempfile

ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
if ROOT not in sys.path:
    sys.path.insert(0, ROOT)

TMP = tempfile.mkdtemp(prefix="rsi2_")
os.environ["MM_DATA_DIR"] = TMP
SCORES = os.path.join(TMP, "scores.jsonl")
os.environ["HWA_BENCH_SCORES"] = SCORES

from backend import holdout as HO            # noqa: E402
from backend import rsi_auto as RA          # noqa: E402
from backend import rsi_memory as RM        # noqa: E402
from backend import rsi_score as RS         # noqa: E402

RS.BENCH_SCORES = SCORES

PASS = []


def ok(name, cond, detail=""):
    PASS.append(bool(cond))
    print(("[PASS] " if cond else "[FAIL] ") + name + (("  " + detail) if detail else ""))


def detail_row(holdout_bad=0):
    """按**当前**题库划分构造明细：可见集全对，留出集按 holdout_bad 错几题。

    ⚠️ 2026-11-29：题库从 v1(15题/5留出) 切到 v2(25题/8留出)，
    单题错的百分点数随之变化（20pp → 12.5pp）。所以下面的断言必须
    按 len(HO.HOLDOUT_IDS) 自适应，不能再硬编码 20 或 93.3。
    """
    d = {}
    hid = list(HO.HOLDOUT_IDS)
    for cid in HO.ALL_IDS:
        bad = cid in hid[:holdout_bad]
        d[cid] = {"ok": not bad, "w": 1.0, "why": "" if not bad else "答错了"}
    return d


def write_scores(rows):
    with open(SCORES, "w", encoding="utf-8") as fh:
        for r in rows:
            fh.write(json.dumps(r, ensure_ascii=False) + "\n")


# ───────────────────────────── T1 经验库
print("\n== T1 经验库 ==")
RM.save(RM._blank())
ok("空库时 advice 为空", RM.advice() == "")

base = {"kind": "judge", "files": ["backend/agent_loop.py", "backend/tools.py"],
        "focus": "工具维度弱", "composite": 70.0, "reasons": ["涨了"]}
r1 = dict(base, plan_id="p1", verdict="keep", delta=4.2, iso="2026-11-29 10:00:00")
r2 = dict(base, plan_id="p2", verdict="keep", delta=2.0, iso="2026-11-29 11:00:00")
r3 = dict(base, plan_id="p1", verdict="keep", delta=4.2, iso="2026-11-29 10:00:00")  # 重复
ok("首次写入成功", RM.record(r1) is True)
ok("重复 plan_id 被去重", RM.record(r3) is False)
RM.record(r2)
s = RM.stats()
ok("方向归并成一条", len(s["directions"]) == 1, str([x["direction"] for x in s["directions"]]))
ok("keep 计数=2", s["directions"][0]["keep"] == 2)
ok("平均涨幅 3.1", s["directions"][0]["avg_delta"] == 3.1, str(s["directions"][0]["avg_delta"]))
adv = RM.advice()
ok("经验里出现「已验证有效」", "已验证有效" in adv, adv[:80])

# 死路方向
r4 = dict(base, plan_id="p3", verdict="rollback", delta=-3.0,
          files=["backend/bad_idea.py"], iso="2026-11-29 12:00:00")
RM.record(r4)
adv2 = RM.advice()
ok("经验里出现「已知死路」", "已知死路" in adv2, adv2[:120])
ok("死路里点名了那个文件", "bad_idea.py" in adv2)
# 留出集题号绝不能出现在经验里
ok("经验不含留出集题号", not any(x in adv2 for x in list(HO.HOLDOUT_IDS)))

# ───────────────────────────── T2 泛化降噪
print("\n== T2 泛化降噪 ==")
import math as _math
_NHO = len(HO.HOLDOUT_IDS)
# 要凑够 OVERFIT_GAP(20 个百分点) 需要错几题：ceil(0.2 * n)
_K = max(1, int(_math.ceil(RS.OVERFIT_GAP / 100.0 * _NHO)))
_EXP_HO = round((_NHO - _K) / _NHO * 100.0, 1)          # 单次错 K 题时的留出集通过率
_EXP_AVG3 = round((100.0 + 100.0 + _EXP_HO) / 3.0, 1)   # 三次窗口均值

rows = [
    {"iso": "2026-11-29 08:00:00", "pct": 100.0, "dur": 100, "detail": detail_row(0)},
    {"iso": "2026-11-29 09:00:00", "pct": 100.0, "dur": 100, "detail": detail_row(0)},
    {"iso": "2026-11-29 10:00:00", "pct": 100.0, "dur": 100, "detail": detail_row(_K)},
]
write_scores(rows)
ev = RS.evaluate()
ok("单次差 %.0f 个百分点被识别" % (RS.OVERFIT_GAP),
   ev.get("overfit_single") is True, str(ev.get("gap")))
ok("但窗口均值不判过拟合", ev.get("overfit") is False, str(ev.get("gap3")))
ok("窗口泛化均值 %s" % _EXP_AVG3, ev.get("holdout_avg3") == _EXP_AVG3,
   str(ev.get("holdout_avg3")))

# 连续三次都差 → 必须判过拟合（不能因为降噪而漏报）
rows2 = [
    {"iso": "2026-11-29 08:00:00", "pct": 100.0, "dur": 100, "detail": detail_row(2)},
    {"iso": "2026-11-29 09:00:00", "pct": 100.0, "dur": 100, "detail": detail_row(2)},
    {"iso": "2026-11-29 10:00:00", "pct": 100.0, "dur": 100, "detail": detail_row(2)},
]
write_scores(rows2)
ev2 = RS.evaluate()
ok("持续泛化差仍判过拟合", ev2.get("overfit") is True, str(ev2.get("gap3")))

# ───────────────────────────── T3 keep 二次确认
print("\n== T3 keep 二次确认 ==")
RM.save(RM._blank())
d = RA.load()
d["enabled"] = True
d["paused"] = False
d["phase"] = "awaiting_bench"
d["pending"] = {"pid": "pp1", "iso": "2026-11-29 09:30:00",
                "files": ["backend/agent_loop.py"],
                "before_iso": "2026-11-29 09:00:00",
                "before_composite": 60.0, "focus": "工具维度弱", "rounds": 0}
RA.save(d)

_orig_eval = RS.evaluate


def fake_keep(iso, comp):
    return lambda *a, **k: {"ok": True, "last": {"iso": iso}, "verdict": "keep",
                            "composite": comp, "trend": "up",
                            "reasons": ["近 3 次均值更高"]}


RS.evaluate = fake_keep("2026-11-29 11:00:00", 65.0)
j1 = RA.judge_pending()
ok("第一次 keep 只挂起", j1.get("ok") is False and "复核" in str(j1.get("why")), str(j1.get("why")))
d = RA.load()
ok("pending 仍在、且记了 confirm1", bool(d.get("pending")) and bool((d.get("pending") or {}).get("confirm1")))
ok("此时还没计 keep", int(d.get("keeps") or 0) == 0)
ok("此时经验库还是空的", RM.stats()["total"] == 0)

RS.evaluate = fake_keep("2026-11-29 12:00:00", 66.0)
j2 = RA.judge_pending()
ok("第二次 keep 确证", j2.get("ok") is True and (j2.get("rec") or {}).get("verdict") == "keep")
ok("rec 标注 confirmed", (j2.get("rec") or {}).get("confirmed") is True)
d = RA.load()
ok("keep 计数 +1", int(d.get("keeps") or 0) == 1)
ok("pending 已清空", not d.get("pending"))
ok("经验库写入 1 条", RM.stats()["total"] == 1)

# rollback 必须立即生效（不走二次确认）
d = RA.load()
d["pending"] = {"pid": "pp2", "iso": "2026-11-29 13:00:00",
                "files": ["backend/tools.py"], "before_iso": "2026-11-29 12:00:00",
                "before_composite": 66.0, "focus": "x", "rounds": 0}
RA.save(d)
RS.evaluate = lambda *a, **k: {"ok": True, "last": {"iso": "2026-11-29 14:00:00"},
                               "verdict": "rollback", "composite": 60.0, "trend": "down",
                               "reasons": ["跌了"]}
j3 = RA.judge_pending()
ok("rollback 一次就生效", (j3.get("rec") or {}).get("verdict") == "rollback")
ok("rollback 也进经验库", RM.stats()["total"] == 2)

RS.evaluate = _orig_eval

# ───────────────────────────── 汇总
bad = PASS.count(False)
print("\n%d/%d 通过" % (len(PASS) - bad, len(PASS)))
shutil.rmtree(TMP, ignore_errors=True)
raise SystemExit(1 if bad else 0)
