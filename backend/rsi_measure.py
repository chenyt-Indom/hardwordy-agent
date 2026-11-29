# -*- coding: utf-8 -*-
"""RSI 测量内核 v3 —— 把「通过率」换成「能力估计 θ」，让尺子满分后仍能测出进步。

为什么必须重写（认真想过的部分）
==============================

v2 的主指标是「加权通过率」。它在 2026-11-26 撞墙了：15 题连续 5 次 15/15，
于是 bench.py 触发饱和冻结，之后只写 kind=recheck；而 recheck 按设计不进斜率
（rsi_score.py:302），composite 恒定 → 趋势永远 flat → 判定永远 hold →
账本永远 +0.00。这不是显示 bug，是**测量工具饱和**。

测量学上的根因有三条，逐条对应三个修法：

1. **题目难度全一样** → 满分时信息量归零。
   修法：给每题一个难度 b，用 Rasch 模型估能力 θ。
   满分只说明「θ 高于本档所有题」，θ 仍可继续上升，只要存在更难的题。
   （这是「难度阶梯」能成立的前提 —— 没有难度参数，阶梯就是空话。）

2. **二值判定丢掉部分信息** → 15 题里一题就是 6.7 个百分点。
   修法：每题允许 0~1 的部分分（多判据加权），通过率不再是唯一来源。

3. **判定只看均值差** → 3 分线是拍的，没有统计含义，也无法说明置信度。
   修法：bootstrap 置信区间 + SPRT 序贯检验 + 多重比较校正（BH）。

本模块**纯函数、只读、不写盘、不联网**，可单独 import 与单测。
不改变任何现有调用方：rsi_score.evaluate 内部改用它，对外字段保持兼容并新增。
"""
from __future__ import annotations

import json
import math
import os
import random
import statistics

# ── 可调口径（改这里 = 改测量口径，历史不可直接比，必须记 note）──────────
PRIOR_SD = 2.0          # θ 的先验标准差（MAP 正则）。太小→满分时 θ 顶不上去；太大→早期读数噪声大
DIFF_STEP = 0.8         # 难度每高 1 档对应的 logit 位移
DIFF_DEFAULT = 3.0      # 题库没标难度时的默认档（中位）
BOOT_N = 2000           # bootstrap 重采样次数
BOOT_SEED = 20261129    # 固定种子 → 结果可复现（判定不能每次跑出不同结论）
TREND_WIN = 3           # 趋势窗口：最近 3 次 vs 前 3 次
ALPHA = 0.05            # 单次检验显著性
SPRT_A = 2.94           # SPRT 上边界（≈ alpha 0.05 / beta 0.05 的经典值）
SPRT_B = -2.94          # SPRT 下边界
LEVEL_PROMOTE_STREAK = 3  # 同档连续几次满分且 θ 下界越过档位阈值 → 建议晋级


# ══════════════════════════════════════════════════ 基础数学

def _sigmoid(x):
    if x >= 0:
        return 1.0 / (1.0 + math.exp(-x))
    z = math.exp(x)
    return z / (1.0 + z)


def _f(x, d=None):
    """转 float；转不了返回默认值（绝不拿 0 冒充缺数据）。"""
    try:
        if x is None or x == "":
            return d
        v = float(x)
        if v != v:                     # NaN
            return d
        return v
    except (TypeError, ValueError):
        return d


# ══════════════════════════════════════════════════ 单题：分数与难度

def item_score(v):
    """把一条逐题明细压成 0~1 的部分分。拿不到就返回 None（不补 0）。

    优先级（从最细到最粗）：
      1. partial：调用方直接给的部分分（0~1）
      2. checks：多判据列表，按各自权重加权平均
      3. ok：二值，1.0 / 0.0
    """
    if not isinstance(v, dict):
        return None
    p = _f(v.get("partial"))
    if p is not None:
        return max(0.0, min(1.0, p))
    checks = v.get("checks")
    if isinstance(checks, list) and checks:
        acc = wsum = 0.0
        for c in checks:
            if not isinstance(c, dict):
                continue
            w = _f(c.get("w"), 1.0) or 1.0
            if w <= 0:
                w = 1.0
            s = _f(c.get("s"))
            if s is None:
                s = 1.0 if c.get("ok") else 0.0
            acc += w * max(0.0, min(1.0, s))
            wsum += w
        if wsum > 0:
            return acc / wsum
    if "ok" in v:
        return 1.0 if v.get("ok") else 0.0
    return None


def item_difficulty(v, fallback=DIFF_DEFAULT):
    """题目难度档（1~5）。明细里没有就查题库表，再没有用默认档。"""
    d = _f(v.get("d") if isinstance(v, dict) else None)
    if d is None:
        d = _f(v.get("difficulty") if isinstance(v, dict) else None)
    if d is None:
        d = _f(fallback, DIFF_DEFAULT)
    return max(1.0, min(5.0, d))


def difficulty_from_cases(path):
    """从题库文件读 {题号: 难度}。题库没标就按结构特征确定性推断（可解释，不编造）。

    推断依据（写死、可复现）：
      基础档 3；steps 里每多一次 send +0.4（多轮更难过）；每多一个 judge +0.3；
      单题满分封顶 5、下限 1。
    """
    out = {}
    try:
        with open(path, encoding="utf-8") as fh:
            data = json.load(fh)
    except (OSError, ValueError):
        return out
    cases = data.get("cases") if isinstance(data, dict) else data
    if not isinstance(cases, list):
        return out
    for c in cases:
        if not isinstance(c, dict) or not c.get("id"):
            continue
        cid = str(c["id"])
        explicit = _f(c.get("difficulty"))
        if explicit is not None:
            out[cid] = max(1.0, min(5.0, explicit))
            continue
        steps = c.get("steps") or []
        sends = judges = 0
        for st in steps if isinstance(steps, list) else []:
            if not isinstance(st, dict):
                continue
            if "send" in st:
                sends += 1
            if st.get("judge"):
                judges += 1
        d = 3.0 + 0.4 * max(0, sends - 1) + 0.3 * judges
        out[cid] = max(1.0, min(5.0, round(d, 2)))
    return out


# ══════════════════════════════════════════════════ Rasch 能力估计

def rasch_theta(items, prior_sd=PRIOR_SD, max_iter=60, tol=1e-7):
    """由 [(部分分, 难度档)] 用 MAP 估计能力 θ，返回 (theta, se)。

    模型：p_i = sigmoid(θ - b_i)，b_i = (难度档 - 3) * DIFF_STEP
    目标：Σ[s_i·log p_i + (1-s_i)·log(1-p_i)] - θ²/(2·prior_sd²)

    为什么用 MAP 而不是 MLE：全对时 MLE 会发散到 +∞，θ 变成 inf，
    「满分后还能不能涨」就又没答案了。加先验后 θ 有限、单调、可比较。

    se 由 Fisher 信息逆给出，用于「θ 的 95% 下界」——晋级判定要用它，
    否则一次侥幸就能把档位顶上去。
    """
    pts = []
    for it in items or []:
        if isinstance(it, dict):
            s = _f(it.get("score"))
            d = _f(it.get("difficulty"), DIFF_DEFAULT)
        elif isinstance(it, (tuple, list)) and len(it) >= 2:
            s, d = _f(it[0]), _f(it[1], DIFF_DEFAULT)
        else:
            continue
        if s is None:
            continue
        pts.append((max(0.0, min(1.0, s)), (max(1.0, min(5.0, d or DIFF_DEFAULT)) - 3.0) * DIFF_STEP))
    if not pts:
        return None, None

    psd = max(0.3, float(prior_sd or PRIOR_SD))
    theta = 0.0
    for _ in range(max_iter):
        grad = -theta / (psd * psd)
        info = 1.0 / (psd * psd)
        for s, b in pts:
            p = _sigmoid(theta - b)
            grad += (s - p)
            info += p * (1.0 - p)
        if info <= 0:
            break
        step = grad / info
        theta += step
        if abs(step) < tol:
            break
    theta = max(-12.0, min(12.0, theta))
    info = 1.0 / (psd * psd)
    for s, b in pts:
        p = _sigmoid(theta - b)
        info += p * (1.0 - p)
    se = math.sqrt(1.0 / info) if info > 0 else None
    return round(theta, 4), (round(se, 4) if se else None)


def theta_to_scale(theta):
    """把 θ 映射到 0~100 的可读刻度（单调、不封顶截断，便于曲线继续爬）。

    θ=0 → 50 分；每 1 个 logit = 10 分，θ=5（很难）才到 100。
    故意**不在 100 处截断**：截断就等于又造一个天花板，这是 v2 的老毛病。
    上限 200 只防溢出（θ=15 这种病态值）。
    """
    if theta is None:
        return None
    v = 50.0 + 10.0 * float(theta)
    return round(max(0.0, min(200.0, v)), 1)


# ══════════════════════════════════════════════════ 统计判定

def bootstrap_ci(xs, n=BOOT_N, alpha=ALPHA, seed=BOOT_SEED, stat="mean"):
    """对一组数做 bootstrap 均值/中位数的置信区间。样本 <2 返回 (None, None)。"""
    vals = [_f(x) for x in (xs or [])]
    vals = [v for v in vals if v is not None]
    if len(vals) < 2:
        return None, None
    rnd = random.Random(seed)
    k = len(vals)
    acc = []
    for _ in range(max(200, int(n))):
        s = 0.0
        for _ in range(k):
            s += vals[rnd.randrange(k)]
        acc.append(s / k)
    acc.sort()
    lo_i = int((alpha / 2.0) * len(acc))
    hi_i = min(len(acc) - 1, int((1.0 - alpha / 2.0) * len(acc)))
    return round(acc[lo_i], 2), round(acc[hi_i], 2)


def bootstrap_diff(a, b, n=BOOT_N, alpha=ALPHA, seed=BOOT_SEED):
    """两组独立样本均值差的 bootstrap CI，返回 (diff, lo, hi, p_two_sided)。

    p 值用「重采样差值越过 0 的比例」估计（双侧），比只看均值差严谨：
    它能回答「这点差有没有可能纯属波动」。
    """
    xs = [x for x in (_f(v) for v in (a or [])) if x is not None]
    ys = [y for y in (_f(v) for v in (b or [])) if y is not None]
    if len(xs) < 2 or len(ys) < 2:
        return None, None, None, None
    diff = round(statistics.fmean(xs) - statistics.fmean(ys), 2)
    rnd = random.Random(seed)
    acc = []
    for _ in range(max(200, int(n))):
        sa = sum(xs[rnd.randrange(len(xs))] for _ in range(len(xs))) / len(xs)
        sb = sum(ys[rnd.randrange(len(ys))] for _ in range(len(ys))) / len(ys)
        acc.append(sa - sb)
    acc.sort()
    lo = acc[int((alpha / 2.0) * len(acc))]
    hi = acc[min(len(acc) - 1, int((1.0 - alpha / 2.0) * len(acc)))]
    left = sum(1 for v in acc if v <= 0) / float(len(acc))
    right = sum(1 for v in acc if v >= 0) / float(len(acc))
    p = round(min(1.0, 2.0 * min(left, right)), 4)
    return diff, round(lo, 2), round(hi, 2), p


def bh_correct(pvals, alpha=ALPHA):
    """Benjamini-Hochberg 校正。返回 (是否显著列表, 校正后阈值列表)。

    为什么要它：一轮里同时判「总分 / 5 个维度 / 泛化」等 7 个假设，
    每个都用 0.05 判，假阳性率会膨胀到 30% 左右 —— 正是「频繁误判」的来源。
    """
    idx = [(p, i) for i, p in enumerate(pvals or []) if _f(p) is not None]
    m = len(idx)
    sig = [False] * len(pvals or [])
    thr = [None] * len(pvals or [])
    if not m:
        return sig, thr
    idx.sort()
    passed_max = -1
    for rank, (p, i) in enumerate(idx, start=1):
        t = alpha * rank / m
        thr[i] = round(t, 4)
        if p <= t:
            passed_max = rank
    for rank, (p, i) in enumerate(idx, start=1):
        sig[i] = rank <= passed_max
    return sig, thr


def sprt_llr(samples, mu0, mu1, sigma, decision_a=SPRT_A, decision_b=SPRT_B):
    """SPRT：逐样本累积对数似然比，返回 (llr, decision)。

    H0: 均值 = mu0（没变）；H1: 均值 = mu1（变强/变弱）
    越过 A 判 H1，越过 B 判 H0，否则 continue —— 够显著就早停，省样本。
    """
    sd = float(sigma or 0)
    if sd <= 0:
        return 0.0, "continue"
    llr = 0.0
    for x in samples or []:
        v = _f(x)
        if v is None:
            continue
        llr += ((v - mu0) ** 2 - (v - mu1) ** 2) / (2.0 * sd * sd)
        if llr >= decision_a:
            return round(llr, 3), "h1"
        if llr <= decision_b:
            return round(llr, 3), "h0"
    return round(llr, 3), "continue"


# ══════════════════════════════════════════════════ 难度阶梯

def level_threshold(level):
    """第 level 档的「通关线」= 该档最难题的难度 logit + 0.5 的把握余量。

    为什么要有余量（实测抓到的）：没有余量时，第 1 档的通关线只有 -0.8，
    一个 θ=1.2、se=0.9（下界 -0.56）的读数也能越线 —— 等于「题少噪声大」
    反而更容易晋级。加 0.5 后要求「有把握答对更高一档的题」才放行。
    """
    hardest = min(5.0, 1.0 + float(level))
    return (hardest - 3.0) * DIFF_STEP + 0.5


def promote_check(thetas, level=1, streak_need=LEVEL_PROMOTE_STREAK):
    """判断要不要晋级到下一难度档。返回 {promote, why, streak, need, lb}。

    条件（两条同时满足，缺一不可）：
      1. 同档最近连续 streak_need 次都是满分（saturated）
      2. 最近一次 θ 的 95% 下界 > 该档通关线 —— 用下界而不是点估计，
         避免「一次侥幸」把档位顶上去（这是 v2 误判回滚的主要来源）。
    """
    out = {"promote": False, "why": "", "streak": 0, "need": streak_need, "lb": None}
    rows = [r for r in (thetas or []) if isinstance(r, dict)]
    if not rows:
        out["why"] = "没有读数"
        return out
    streak = 0
    for r in reversed(rows):
        if r.get("saturated"):
            streak += 1
        else:
            break
    out["streak"] = streak
    last = rows[-1]
    theta = _f(last.get("theta"))
    se = _f(last.get("se"))
    thr = level_threshold(level)
    if theta is None or se is None:
        out["why"] = "能力估计不可用（缺 θ 或 se）"
        return out
    lb = round(theta - 1.96 * se, 3)
    out["lb"] = lb
    out["threshold"] = round(thr, 3)
    if streak < streak_need:
        out["why"] = "同档连续满分 %d 次，未到 %d 次" % (streak, streak_need)
        return out
    if lb <= thr:
        out["why"] = ("已连续 %d 次满分，但能力下界 %.2f 未越过本档通关线 %.2f"
                      " —— 可能是一次侥幸，不晋级" % (streak, lb, thr))
        return out
    out["promote"] = True
    out["why"] = ("连续 %d 次满分且能力下界 %.2f > 通关线 %.2f，建议晋级到第 %d 档"
                  % (streak, lb, thr, level + 1))
    return out


# ══════════════════════════════════════════════════ 主入口

def measure(rows, diff_table=None, level=1):
    """把尺子读数算成测量结果。rows 按时间正序。

    返回字段（与 rsi_score.evaluate 对齐，另加 theta/level/ci/p 等）：
      theta / theta_se / theta_scale  能力估计与可读刻度（主指标）
      overall / holdout / train       通过率（兼容旧口径，降为辅助）
      saturated                       本次是否满分（满分不再等于「测不出来」）
      trend / delta / p_value / ci    统计判定
      promote                         {promote, why, ...} 难度阶梯建议
    """
    diff_table = diff_table or {}
    out = {"ok": False, "why": "", "n": 0, "series": [], "theta": None,
           "theta_se": None, "theta_scale": None, "level": level,
           "saturated": False, "trend": "unknown", "delta": None,
           "p_value": None, "ci": [None, None], "promote": {},
           "dims": {}, "overall": None, "holdout": None, "train": None,
           "difficulty_used": {}, "reasons": []}
    rows = [r for r in (rows or []) if isinstance(r, dict)]
    if not rows:
        out["why"] = "没有读数"
        return out

    series = []
    for r in rows:
        detail = r.get("detail") if isinstance(r.get("detail"), dict) else {}
        items = []
        diff_used = {}
        for cid, v in detail.items():
            s = item_score(v)
            if s is None:
                continue
            d = item_difficulty(v, diff_table.get(str(cid), DIFF_DEFAULT))
            items.append({"score": s, "difficulty": d})
            diff_used[str(cid)] = d
        theta, se = rasch_theta(items)
        raw_pct = _f(r.get("pct"))
        sat = bool(items and all(it["score"] >= 0.999 for it in items))
        series.append({
            "iso": str(r.get("iso") or ""),
            "kind": str(r.get("kind") or "full"),
            "theta": theta, "se": se,
            "scale": theta_to_scale(theta),
            "pct": raw_pct,
            "saturated": sat,
            "n_items": len(items),
            "partial_avg": round(statistics.fmean([it["score"] for it in items]), 4) if items else None,
            "difficulty_avg": round(statistics.fmean([it["difficulty"] for it in items]), 2) if items else None,
        })

    out["ok"] = True
    out["n"] = len(series)
    out["series"] = series
    last = series[-1]
    out["theta"] = last["theta"]
    out["theta_se"] = last["se"]
    out["theta_scale"] = last["scale"]
    out["saturated"] = last["saturated"]
    out["overall"] = last["pct"]
    out["partial_avg"] = last["partial_avg"]
    out["difficulty_avg"] = last["difficulty_avg"]

    # 只用「有 θ」的点做趋势（recheck 照常参与 —— 它是真实读数，
    # 在难度阶梯下不再需要靠排除它来防刷平：满分不会把 θ 拉平）
    pts = [s for s in series if s.get("theta") is not None]
    thetas = [s["theta"] for s in pts]
    out["promote"] = promote_check(pts, level=level)

    if len(thetas) >= 2 * TREND_WIN:
        cur, prev = thetas[-TREND_WIN:], thetas[-2 * TREND_WIN:-TREND_WIN]
        diff, lo, hi, p = bootstrap_diff(cur, prev)
        out["delta"] = diff
        out["ci"] = [lo, hi]
        out["p_value"] = p
        sd = statistics.pstdev(prev) if len(prev) > 1 else 0.0
        llr, dec = sprt_llr(cur, statistics.fmean(prev), statistics.fmean(prev) + 0.25,
                            sd if sd > 0 else 0.3)
        out["sprt_llr"], out["sprt"] = llr, dec
        if p is not None and p <= ALPHA and (diff or 0) > 0:
            out["trend"] = "up"
        elif p is not None and p <= ALPHA and (diff or 0) < 0:
            out["trend"] = "down"
        else:
            out["trend"] = "flat"
            out["reasons"].append(
                "变化 %+.3f logit（95%% CI [%s, %s]，p=%s）未过显著线，按波动处理"
                % (diff or 0, lo, hi, p))
    elif len(thetas) >= 2:
        d = round(thetas[-1] - thetas[-2], 3)
        out["delta"] = d
        out["trend"] = "flat"
        out["reasons"].append("读数只有 %d 次，样本不足，不下涨跌结论" % len(thetas))

    if out["saturated"]:
        out["reasons"].append(
            "本次满分（θ=%.2f，下界 %.2f）—— 满分不再等于「测不出来」："
            "θ 仍可随难度上升，是否晋级见 promote" % (
                out["theta"] or 0, (out["theta"] or 0) - 1.96 * (out["theta_se"] or 0)))
    return out


def brief(m, max_reason=3):
    """压成一段中文，给提示词/面板用。"""
    if not m or not m.get("ok"):
        return ""
    lines = ["## 📐 测量 v3（能力估计 θ，主指标）"]
    lines.append("- 能力 θ=%.2f（±%.2f，刻度 %.1f）｜第 %d 档｜通过率 %s%%" % (
        float(m.get("theta") or 0), float(m.get("theta_se") or 0),
        float(m.get("theta_scale") or 0), int(m.get("level") or 1),
        m.get("overall")))
    lines.append("- 趋势：%s（Δ=%s logit，p=%s，CI=%s）" % (
        {"up": "涨", "down": "跌", "flat": "基本没动", "unknown": "未知"}.get(
            m.get("trend") or "", "未知"),
        m.get("delta"), m.get("p_value"), m.get("ci")))
    pr = m.get("promote") or {}
    if pr:
        lines.append("- 难度阶梯：%s" % ("**建议晋级** —— " if pr.get("promote") else "") + str(pr.get("why") or ""))
    for r in (m.get("reasons") or [])[:max_reason]:
        lines.append("- " + r)
    return "\n".join(lines)


def main():
    import sys
    try:                       # Windows 控制台默认 GBK，打不出 emoji 会直接崩
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    except Exception:          # noqa: BLE001
        pass
    base = os.path.dirname(os.path.abspath(__file__))
    scores = os.environ.get("HWA_BENCH_SCORES", r"D:\hwa_bench\scores.jsonl")
    cases = os.environ.get("HWA_BENCH_CASES", r"D:\hwa_bench\cases_v3.json")
    rows = []
    try:
        with open(scores, encoding="utf-8") as fh:
            for ln in fh:
                ln = ln.strip()
                if ln:
                    try:
                        rows.append(json.loads(ln))
                    except ValueError:
                        pass
    except OSError as e:
        print("读不到尺子：%s" % e)
        return 1
    m = measure(rows, difficulty_from_cases(cases))
    print(brief(m) or "无结果")
    if "--json" in sys.argv:
        print(json.dumps(m, ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
