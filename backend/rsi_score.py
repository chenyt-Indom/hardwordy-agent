# -*- coding: utf-8 -*-
"""RSI 评分机制 v2 —— 把「一个通过率」换成「可解释的多维评分 + 决策判定」。

为什么原来的评分不够（认真想过的部分）
--------------------------------------
原来的尺子只有三个数：pass / total / pct。它有三个硬伤：

1. **粒度太粗**：15 题里一题就是 6.7 个百分点。涨一题算「涨 6.7%」，
   跌一题算「跌 6.7%」——分不清是「真变强」还是「碰巧这题过了」。
2. **不可分解**：只知道 12/15，不知道是记忆弱、工具弱还是边界弱。
   于是「下一步改什么」全靠模型自己猜，容易去改不会让分数动的东西。
3. **可被刷**：只优化可见集的通过率，等于背题。留出集已经存在，但
   它只被当作「提示词里不告诉你」的过滤，没有进入**判定**。

所以 v2 把分数拆成四块，并给每块一个明确的作用：

    overall   加权通过率   —— 主指标（权重最高，但不能单独决定结论）
    holdout   留出集通过率 —— 泛化：防「背题式进步」
    stability 近 6 次波动  —— 稳定：防「一次侥幸」被当成趋势
    efficiency 单题耗时    —— 效率：防「为了过题无限加长思考/加重试」

综合分 = 0.50*overall + 0.25*holdout + 0.15*stability + 0.10*efficiency
（缺项按剩余权重归一化；任何一项读不到就不算，不补 0 —— 补 0 会把
  缺数据误判成退化，这是本机 2026-11-24 已经踩过的坑。）

判定的四条硬闸（这是「不自己骗自己」的关键）
--------------------------------------------
A. 显著闸：最近 3 次综合分的均值 vs 前 3 次，差 ≥ 3 分才判 up/down，
   否则 flat。单次跳一题不再能触发「进步」结论。
B. 泛化闸：overall 涨、但 holdout 掉 ≥ 20 个百分点 → 判 overfit，
   **不算进步**（账本/卡片/反思都读这个结论）。
C. 口径闸：题号集合或权重指纹变了 → drift=True，不与历史比（题库换了
   就重新起算，否则等于拿两套卷子的分数相减）。
D. 新鲜闸：最后一条读数超过 24 小时 → stale=True，只报数不下结论。

本模块**只读** scores.jsonl，不跑尺子、不写任何文件，可随时被删掉
而不影响原有逻辑（iterloop.bench_verdict 仍然是主链路）。
"""
from __future__ import annotations

import json
import logging
import os
import statistics
import time

logger = logging.getLogger(__name__)

try:                       # 包内引用（正常运行时走这条）
    from . import holdout as HO
except Exception:          # noqa: BLE001  —— 直接 py backend/rsi_score.py 时走这条
    import holdout as HO   # type: ignore

try:                       # ★ 2026-11-29 重构：能力估计 θ + 难度阶梯
    from . import rsi_measure as MS
except Exception:          # noqa: BLE001
    import rsi_measure as MS   # type: ignore

BENCH_SCORES = os.environ.get("HWA_BENCH_SCORES", r"D:\hwa_bench\scores.jsonl")
# ⚠️ 必须与 D:\hwa_bench\bench.py 的 P_CASES 一致。bench.py 现在指向 cases_v3.json，
#    这里若还读 cases.json(v1)，难度表就与实际跑分的题对不上，θ 会算错。
BENCH_CASES = os.environ.get("HWA_BENCH_CASES", r"D:\hwa_bench\cases_v3.json")
# 当前难度档：由题库切换脚本写入环境变量，缺省第 1 档
BENCH_LEVEL = int(os.environ.get("HWA_BENCH_LEVEL", "1") or 1)

# ── 权重（改这里 = 改评分口径，历史分数不可比，必须同时记一条 note）──────
W_OVERALL = 0.50
W_HOLDOUT = 0.25
W_STABLE = 0.15
W_SPEED = 0.10

SIG_PP = 3.0          # 显著闸：综合分差多少才判涨/跌
TREND_WIN = 3         # 趋势窗口（3 vs 3）
STABLE_WIN = 6        # 稳定分看最近几次
STALE_H = 24.0        # 读数超过多少小时算过期
MIN_N = 5             # 少于几次读数，置信度判 low
OVERFIT_GAP = 20.0    # 泛化闸：可见集 - 留出集 ≥ 20 个百分点 = 过拟合
STABLE_K = 2.5        # 稳定分斜率：100 - K*标准差

CAT_NAMES = {"mem": "记忆", "fail": "归因", "tool": "工具",
             "bnd": "边界", "ctx": "长文", "multi": "多轮",
             "ind": "抗诱导", "conf": "冲突", "other": "其他"}


def _f(x, d=None):
    """转 float；转不了就返回默认值（绝不拿 0 冒充缺数据）。"""
    try:
        if x is None or x == "":
            return d
        v = float(x)
        if v != v:            # NaN
            return d
        return v
    except Exception:         # noqa: BLE001
        return d


def _cat(cid):
    s = str(cid or "")
    head = s.split("-")[0].strip().lower()
    return head if head in CAT_NAMES else "other"


def _pct(p, t):
    try:
        p, t = float(p), float(t)
        if t <= 0:
            return None
        return round(p / t * 100.0, 1)
    except Exception:         # noqa: BLE001
        return None


# ──────────────────────────────────────────────────────────── 读取

def read_rows(limit=0):
    """读尺子的全部记录（坏行跳过；void 不算成绩）。返回 list[dict]，按文件顺序。"""
    rows = []
    try:
        with open(BENCH_SCORES, encoding="utf-8") as fh:
            for ln in fh:
                ln = ln.strip()
                if not ln:
                    continue
                try:
                    r = json.loads(ln)
                except Exception:        # noqa: BLE001
                    continue
                if not isinstance(r, dict):
                    continue
                if r.get("verdict") == "void":
                    continue
                if _f(r.get("pct")) is None and not isinstance(r.get("detail"), dict):
                    continue
                rows.append(r)
    except Exception:                # noqa: BLE001
        return []
    if limit:
        rows = rows[-int(limit):]
    return rows


def _iso_ts(iso):
    s = str(iso or "").replace("T", " ")[:19]
    try:
        return time.mktime(time.strptime(s, "%Y-%m-%d %H:%M:%S"))
    except Exception:                # noqa: BLE001
        return None


# ────────────────────────────────────────────────────── 单行评分

def score_row(r):
    """把一条读数拆成 overall / 维度分 / 泛化分 / 耗时。不依赖历史。"""
    r = r if isinstance(r, dict) else {}
    detail = r.get("detail") if isinstance(r.get("detail"), dict) else {}
    out = {"iso": str(r.get("iso") or ""), "kind": str(r.get("kind") or "full"),
           "pass": r.get("pass"),
           "total": r.get("total"), "pct": _f(r.get("pct")),
           "dur": _f(r.get("dur")), "n": len(detail),
           "overall": None, "dims": {}, "train": None, "holdout": None,
           "gap": None, "overfit": False, "unknown": [],
           "missing_holdout": [], "infra": 0, "failed": []}

    tw = pw = 0.0
    tr_p = tr_t = ho_p = ho_t = 0.0
    for cid, v in detail.items():
        if not isinstance(v, dict):
            continue
        w = _f(v.get("w"), 1.0)
        if w is None or w <= 0:
            w = 1.0
        c = _cat(cid)
        ok = bool(v.get("ok"))
        why = str(v.get("why") or "")[:160]
        # ★ 2026-12-02 修（审计时抓到）：接口断连/超时**不是能力信号**。
        #   原来这类题照样进分母（ok=False），于是「一次网络抖动 = 答错一题」，
        #   直接拉低通过率、再叠加进 3 次均值，把网络问题读成能力退步并触发回滚。
        #   实测：11-30 09:03 与 12-02 11:53 两轮各有 1 题 ChunkedEncodingError。
        #   现在这类题不计入任何分母（可见/留出/总体），只记 infra 计数与明细。
        _is_infra = bool((not ok) and (
            why.startswith("请求失败") or "ConnectionReset" in why
            or "timed out" in why or "ChunkedEncoding" in why
            or "Connection broken" in why))
        if _is_infra:
            out["infra"] += 1
            out.setdefault("infra_ids", []).append(str(cid))
            out["failed"].append({"id": str(cid), "why": why, "infra": True,
                                  "holdout": bool(HO.is_holdout(cid))})
            continue
        b = out["dims"].setdefault(c, {"pass": 0.0, "total": 0.0, "n": 0, "pct": None})
        b["total"] += w
        b["n"] += 1
        tw += w
        if ok:
            b["pass"] += w
            pw += w
        else:
            out["failed"].append({"id": str(cid), "why": why,
                                  "holdout": bool(HO.is_holdout(cid))})
        if HO.is_holdout(cid):
            ho_t += w
            if ok:
                ho_p += w
        else:
            tr_t += w
            if ok:
                tr_p += w
        if str(cid) not in HO.ALL_IDS:
            out["unknown"].append(str(cid))

    for c, b in out["dims"].items():
        b["pct"] = _pct(b["pass"], b["total"])
    out["overall"] = _pct(pw, tw) if tw > 0 else _f(r.get("pct"))
    out["train"] = _pct(tr_p, tr_t)
    out["holdout"] = _pct(ho_p, ho_t)
    if out["train"] is not None and out["holdout"] is not None:
        out["gap"] = round(out["train"] - out["holdout"], 1)
        out["overfit"] = bool(out["gap"] >= OVERFIT_GAP and ho_p < ho_t)
    # 留出集题号缺了 = 这次没跑全 / 题库换过，泛化分不可信
    out["missing_holdout"] = [c for c in HO.HOLDOUT_IDS if c not in detail]
    return out


def _fingerprint(detail):
    """口径指纹：题号集合 + 每题权重。变了就不跟历史比。"""
    if not isinstance(detail, dict):
        return ""
    items = []
    for cid in sorted(detail):
        v = detail.get(cid)
        w = _f(v.get("w"), 1.0) if isinstance(v, dict) else 1.0
        items.append("%s:%.3f" % (cid, float(w if w is not None else 1.0)))
    return "|".join(items)


def _stability(pcts):
    """稳定分：100 - 2.5*标准差（近 STABLE_WIN 次）。样本 <3 返回 None。"""
    xs = [x for x in pcts if x is not None][-STABLE_WIN:]
    if len(xs) < 3:
        return None
    try:
        sd = statistics.pstdev(xs)
    except Exception:                # noqa: BLE001
        return None
    return round(max(0.0, min(100.0, 100.0 - STABLE_K * sd)), 1)


def _composite(overall, holdout, stable, speed):
    """加权综合分；缺项按剩余权重归一化（不补 0）。"""
    parts = [(W_OVERALL, overall), (W_HOLDOUT, holdout),
             (W_STABLE, stable), (W_SPEED, speed)]
    wsum = 0.0
    acc = 0.0
    for w, v in parts:
        if v is None:
            continue
        wsum += w
        acc += w * float(v)
    if wsum <= 0:
        return None
    return round(acc / wsum, 1)


def _speed_score(cur_dur, prev_durs):
    """效率分：拿「之前的中位耗时」当基准，快则 >100（封顶 100），慢则按比例扣。"""
    if cur_dur is None or cur_dur <= 0:
        return None
    hist = [x for x in prev_durs if x and x > 0]
    if len(hist) < 3:
        return None
    base = statistics.median(hist)
    if base <= 0:
        return None
    return round(max(0.0, min(100.0, 100.0 * base / float(cur_dur))), 1)


# ─────────────────────────────────────────────────────── 整体评估

def evaluate(limit=0):
    """算当前评分 + 趋势 + 判定。返回一个可直接给接口/提示词用的 dict。

    关键实现细节：历史每一行的综合分都是**用它自己之前的数据**算的
    （稳定分/效率分只看过去），避免前视偏差 —— 否则回看曲线会显得比
    当时更准，趋势判定就失真了。
    """
    rows = read_rows(limit=limit)
    # ★ 2026-11-29 补漏：bench 会把「本轮跑分时的污染判定」写进 rec["contam"]。
    #   原来报告里写着 untrusted、评分层却照样拿这些分数算趋势 —— 等于自己骗自己。
    #   现在 untrusted 行一律不进评分（也不算 n、不进序列），并在 reasons 里说明。
    _contam_dropped = [r for r in rows if str(r.get("contam") or "") == "untrusted"]
    if _contam_dropped:
        rows = [r for r in rows if str(r.get("contam") or "") != "untrusted"]
    out = {"ok": False, "why": "", "bench": BENCH_SCORES, "n": len(rows),
           "contam_dropped": len(_contam_dropped),
           "last": None, "prev": None, "series": [], "dims": {}, "weak": [],
           "holdout": None, "train": None, "gap": None, "overfit": False,
           "stability": None, "efficiency": None, "composite": None,
           "delta": None, "trend": "unknown", "verdict": "hold",
           "reasons": [], "drift": False, "stale": False, "age_h": None,
           "confidence": "low", "infra": 0, "failed": [],
           "weights": {"overall": W_OVERALL, "holdout": W_HOLDOUT,
                       "stability": W_STABLE, "efficiency": W_SPEED}}
    if not rows:
        out["why"] = "读不到尺子（%s）" % BENCH_SCORES
        return out

    pcts, durs = [], []
    prev_fp = None
    drift_rows = 0
    scored = []
    for r in rows:
        s = score_row(r)
        st = _stability(pcts)
        sp = _speed_score(s.get("dur"), durs)
        s["stability"] = st
        s["efficiency"] = sp
        s["composite"] = _composite(s.get("overall"), s.get("holdout"), st, sp)
        # ★★ 2026-11-29 修一个**会骗人的**口径 bug（回归测试 T3 抓到的）：
        #   最早几条读数凑不出「稳定分/效率分」，_composite 会按剩余权重归一化，
        #   于是它们的综合分系统性偏低 3 分左右。拿这种点和后面的点相减，
        #   等于拿两套不同权重的分数相减 —— 实测会把「一直没动」读成「涨 4.9 分」。
        #   修法：标出 complete，**趋势只拿口径齐全的点比**；不全的点照常展示，
        #   但不参与涨跌判定。
        s["complete"] = bool(st is not None and sp is not None
                             and s.get("overall") is not None
                             and s.get("holdout") is not None)
        fp = _fingerprint(r.get("detail"))
        if prev_fp and fp and fp != prev_fp:
            drift_rows += 1
            s["drift"] = True
        prev_fp = fp or prev_fp
        # ★ 2026-11-29：kind=recheck 是冻结后的复核读数 —— 它回答「尺子现在还行不行」，
        #   但不进斜率/稳定分（否则满分复核会把曲线刷平，趋势就瞎了）。
        _is_recheck = (s.get("kind") == "recheck")
        if s.get("overall") is not None and not _is_recheck:
            pcts.append(s["overall"])
        if s.get("dur") and not _is_recheck:
            durs.append(s["dur"])
        scored.append(s)

    last = scored[-1]
    prev = scored[-2] if len(scored) >= 2 else None
    out["ok"] = True
    out["last"] = last
    out["prev"] = prev
    out["dims"] = last.get("dims") or {}
    out["holdout"] = last.get("holdout")
    out["train"] = last.get("train")
    out["gap"] = last.get("gap")
    out["overfit"] = bool(last.get("overfit"))
    # ★ 2026-11-29 泛化分降噪：留出集只有 5 题，**单题就是 20 个百分点**。
    #   拿单次读数判 overfit，只要留出集错一题、可见集全对，就会报「背题式进步」——
    #   实测这种单次误报会让刚验证有效的改动被白回滚，代价比漏报大得多。
    #   改法：用近 3 次均值判 overfit；展示仍报本次值，不掩盖单次波动。
    ho_hist = [s.get("holdout") for s in scored
               if s.get("holdout") is not None and s.get("kind") != "recheck"][-3:]
    tr_hist = [s.get("train") for s in scored
               if s.get("train") is not None and s.get("kind") != "recheck"][-3:]
    if ho_hist:
        out["holdout_avg3"] = round(sum(ho_hist) / len(ho_hist), 1)
    if tr_hist:
        out["train_avg3"] = round(sum(tr_hist) / len(tr_hist), 1)
    out["overfit_single"] = bool(last.get("overfit"))
    if out.get("holdout_avg3") is not None and out.get("train_avg3") is not None:
        gap3 = round(out["train_avg3"] - out["holdout_avg3"], 1)
        out["gap3"] = gap3
        out["overfit"] = bool(gap3 >= OVERFIT_GAP and out["holdout_avg3"] < 100.0)
    out["stability"] = last.get("stability")
    out["efficiency"] = last.get("efficiency")
    out["composite"] = last.get("composite")
    out["infra"] = int(last.get("infra") or 0)
    out["failed"] = last.get("failed") or []
    out["unknown"] = last.get("unknown") or []
    out["missing_holdout"] = last.get("missing_holdout") or []

    # 弱项维度：分最低的（至少有一题）
    weak = []
    for c, b in (last.get("dims") or {}).items():
        if b.get("pct") is None or b.get("n", 0) <= 0:
            continue
        if b["pct"] < 100.0:
            weak.append({"cat": c, "name": CAT_NAMES.get(c, c),
                         "pct": b["pct"], "fail_n": b["n"] - int(round(b["pass"]))})
    weak.sort(key=lambda x: (x["pct"], -x["fail_n"]))
    out["weak"] = weak

    # 序列（给曲线/回看用；只保留综合分与时间）
    out["series"] = [{"iso": s["iso"], "composite": s["composite"],
                      "overall": s["overall"], "holdout": s.get("holdout"),
                      "kind": s.get("kind") or "full",
                      "complete": bool(s.get("complete"))}
                     for s in scored]

    # ── 趋势：最近 3 次 vs 前 3 次（显著闸）
    #    ⚠️ 只收 complete 的点：口径不齐的分数不能和口径齐的相减（见上面那段注释）。
    comps = [s["composite"] for s in scored
             if s.get("composite") is not None and s.get("complete")
             and s.get("kind") != "recheck"]
    if len(comps) >= 2 * TREND_WIN:
        a = sum(comps[-TREND_WIN:]) / TREND_WIN
        b = sum(comps[-2 * TREND_WIN:-TREND_WIN]) / TREND_WIN
        d = round(a - b, 1)
        out["delta"] = d
        out["trend"] = "up" if d >= SIG_PP else ("down" if d <= -SIG_PP else "flat")
        out["ma_cur"], out["ma_prev"] = round(a, 1), round(b, 1)
    elif len(comps) >= 2:
        d = round(comps[-1] - comps[-2], 1)
        out["delta"] = d
        out["trend"] = "up" if d >= SIG_PP else ("down" if d <= -SIG_PP else "flat")
        out["ma_cur"], out["ma_prev"] = comps[-1], comps[-2]

    # ── 口径闸
    out["drift"] = bool(drift_rows > 0)
    if out["drift"]:
        out["reasons"].append("题库口径变过 %d 次（题号/权重不同），历史分数不可直接相减" % drift_rows)

    # ── 污染闸（I1）：被判定污染的那几轮读数不参与评分，必须说出来，不能静默丢弃
    if out.get("contam_dropped"):
        out["reasons"].append("有 %d 轮读数被污染台账判定不可采信，已排除在评分之外"
                              % out["contam_dropped"])

    # ── 新鲜闸
    ts = _iso_ts(last.get("iso"))
    out["age_h"] = round((time.time() - ts) / 3600.0, 2) if ts else None
    out["stale"] = bool(out["age_h"] is None or out["age_h"] > STALE_H)
    if out["stale"]:
        out["reasons"].append("尺子读数已过期（%s 小时前），不下结论" % (
            ("%.1f" % out["age_h"]) if out["age_h"] is not None else "未知"))

    # ── 泛化闸（用近 3 次均值判，单次只作提示）
    if out["overfit"]:
        out["reasons"].append("泛化告警：近 3 次可见集均值 %.1f%% vs 留出集均值 %.1f%%，"
                              "差 %.1f 个百分点 —— 典型的背题式进步" % (
                                  out.get("train_avg3") or 0,
                                  out.get("holdout_avg3") or 0,
                                  out.get("gap3") or 0))
    elif out.get("overfit_single"):
        out["reasons"].append("本次留出集偏低（差 %.1f 个百分点），但近 3 次均值未到告警线 —— "
                              "按噪声处理，不判过拟合" % (out.get("gap") or 0))
    if out["missing_holdout"]:
        out["reasons"].append("留出集缺 %d 题未跑，泛化分不可信" % len(out["missing_holdout"]))

    # ── 置信度
    if out["n"] < MIN_N or out["stale"]:
        conf = "low"
    elif out["drift"] or out["missing_holdout"] or out["infra"]:
        conf = "mid"
    else:
        conf = "high"
    out["confidence"] = conf

    # ── 结论（给「保留还是回滚」用）
    verdict = "hold"
    if out["stale"]:
        verdict = "hold"
    elif out["overfit"]:
        verdict = "rollback"
        out["reasons"].append("判定：回滚 —— 分数涨在可见集、泛化没跟上，不算变强")
    elif out["trend"] == "down":
        # ★ 2026-12-02 修（审计时抓到，代价很大）：最新一次读数已经回到基线，
        #   就不能判回滚。实测 12-02 22:17 尺子跑出 33/33 满分，但 3 次均值被
        #   11-30 那次抖动（75.8%，含 1 题接口断连）拖着 → delta=-10.5 → 直接
        #   rollback，而 rollback 会真的把代码回滚掉。拿一次已恢复的读数去回滚，
        #   等于把有效改动删了 —— 这比漏判一次退步贵得多。
        _ovs = [s.get("overall") for s in scored
                if s.get("overall") is not None and s.get("kind") != "recheck"]
        _last_ov = _ovs[-1] if _ovs else None
        _base_ov = (sum(_ovs[-2 * TREND_WIN:-TREND_WIN]) / TREND_WIN
                    if len(_ovs) >= 2 * TREND_WIN else None)
        if (_last_ov is not None and _base_ov is not None
                and float(_last_ov) >= float(_base_ov) - SIG_PP):
            verdict = "hold"
            out["reasons"].append(
                "判定：观察 —— 近 %d 次均值低 %.1f 分，但最新读数 %.1f%% 已回到基线"
                "（前 %d 次均值 %.1f%%），按抖动处理、不回滚"
                % (TREND_WIN, abs(out["delta"] or 0), float(_last_ov),
                   TREND_WIN, float(_base_ov)))
        else:
            verdict = "rollback"
            out["reasons"].append("判定：回滚 —— 近 %d 次均值比前 %d 次低 %.1f 分" % (
                TREND_WIN, TREND_WIN, abs(out["delta"] or 0)))
    elif out["trend"] == "up" and conf != "low":
        verdict = "keep"
        out["reasons"].append("判定：保留 —— 近 %d 次均值比前 %d 次高 %.1f 分" % (
            TREND_WIN, TREND_WIN, out["delta"] or 0))
    else:
        verdict = "hold"
        out["reasons"].append("判定：观察 —— 变化 %.1f 分未过显著线（%.1f）" % (
            out["delta"] or 0, SIG_PP))
    out["verdict"] = verdict

    # ── 测量 v3 合并（2026-11-29 重构）
    #   为什么必须加：v2 的主指标是加权通过率，15 题满分后 bench 触发饱和冻结，
    #   之后只写 recheck；recheck 不进斜率 → composite 恒定 → 永远 flat → 永远 hold。
    #   实测账本连续 86 小时 +0.00。根因是「测量工具饱和」，不是显示问题。
    #   v3 用 Rasch 估能力 θ：满分只说明「高于本档所有题」，θ 仍可随难度上升。
    #   合并是**只增不改**：原有字段全部保留，新增字段给新判定用。
    try:
        m3 = MS.measure(rows, MS.difficulty_from_cases(BENCH_CASES), level=BENCH_LEVEL)
        if m3.get("ok"):
            out["theta"] = m3.get("theta")
            out["theta_se"] = m3.get("theta_se")
            out["theta_scale"] = m3.get("theta_scale")
            out["level"] = m3.get("level")
            out["saturated"] = bool(m3.get("saturated"))
            out["p_value"] = m3.get("p_value")
            out["ci"] = m3.get("ci")
            out["promote"] = m3.get("promote") or {}
            out["sprt"] = m3.get("sprt")
            out["sprt_llr"] = m3.get("sprt_llr")
            out["partial_avg"] = m3.get("partial_avg")
            out["difficulty_avg"] = m3.get("difficulty_avg")
            # 晋级优先于 hold：满分饱和时原逻辑只能 hold，而 hold 会累加
            # streak_no_gain，最终把体系自动暂停 —— 这是「停摆」的另一半原因。
            # ⚠️ 必须先过新鲜闸：实测抓到过「读数过期 85.7 小时仍被判晋级」——
            #   过期读数说明尺子没在跑，拿它晋级等于用旧证据下新结论。
            if (out.get("promote") or {}).get("promote") and not out.get("stale") \
                    and verdict in ("hold", "keep"):
                out["verdict"] = "promote"
                out["reasons"].append("判定：晋级 —— %s" % out["promote"].get("why"))
    except Exception:                # noqa: BLE001
        out["measure_error"] = True
        logger.debug("测量 v3 合并失败，退回 v2 口径", exc_info=True)
    return out


def brief(ev=None, max_weak=3):
    """压成一段中文，给反思提示词 / 面板用。读不到就返回空串。"""
    ev = ev or evaluate()
    if not ev.get("ok"):
        return ""
    last = ev.get("last") or {}
    lines = ["## 📐 评分 v2（多维，主指标）"]
    lines.append("- 综合 %.1f 分｜通过率 %s%%｜泛化 %s%%｜稳定 %s｜效率 %s" % (
        float(ev.get("composite") or 0), last.get("overall"),
        last.get("holdout"), ev.get("stability"), ev.get("efficiency")))
    lines.append("- 趋势：%s（近 %d 次均值 %s vs 前 %s，差 %+.1f，置信度 %s）" % (
        {"up": "涨", "down": "跌", "flat": "基本没动", "unknown": "未知"}.get(
            ev.get("trend") or "", "未知"), TREND_WIN,
        ev.get("ma_cur"), ev.get("ma_prev"), float(ev.get("delta") or 0),
        ev.get("confidence")))
    if ev.get("weak"):
        lines.append("- 弱项维度（优先修这些，别去改不会让分数动的东西）：")
        for w in ev["weak"][:max_weak]:
            lines.append("  · %s %.1f%%（%d 题没过）" % (w["name"], w["pct"], w["fail_n"]))
    for r in (ev.get("reasons") or [])[:3]:
        lines.append("- " + r)
    return "\n".join(lines)


def main():
    import sys
    ev = evaluate()
    if not ev.get("ok"):
        print("读不到尺子：%s" % ev.get("why"))
        return 1
    last = ev.get("last") or {}
    print("读数：%s  综合 %.1f 分  置信度 %s" % (last.get("iso"), ev.get("composite") or 0,
                                          ev.get("confidence")))
    print("通过率 %.1f%%  泛化 %s%%  稳定 %s  效率 %s" % (
        float(last.get("overall") or 0), last.get("holdout"),
        ev.get("stability"), ev.get("efficiency")))
    print("趋势 %s  delta %s" % (ev.get("trend"), ev.get("delta")))
    for c, b in sorted((ev.get("dims") or {}).items()):
        print("  %-6s %5.1f%%  (%.1f/%.1f)" % (
            CAT_NAMES.get(c, c), float(b.get("pct") or 0),
            float(b.get("pass") or 0), float(b.get("total") or 0)))
    print("判定：%s" % ev.get("verdict"))
    for r in ev.get("reasons") or []:
        print("  - " + r)
    if "--json" in sys.argv:
        print(json.dumps(ev, ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
