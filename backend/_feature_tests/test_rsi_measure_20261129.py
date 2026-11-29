# -*- coding: utf-8 -*-
"""测量内核 v3 的严谨性测试（2026-11-29）。

覆盖八件事，每件都对应一个「会骗人」的具体风险：
  T1 部分分：多判据必须加权，不能退化成二值
  T2 满分可测：全对时 θ 有限、且**题目更难时 θ 更高**（难度阶梯成立的前提）
  T3 刻度单调：θ 越大刻度越大，且不在 100 处截断（不能造新天花板）
  T4 bootstrap：同分布不显著、真差异显著（防「把噪声当进步」）
  T5 多重比较：BH 校正后假阳性下降（防「一轮判 7 个假设必然有一个显著」）
  T6 SPRT：够显著就早停，不硬等样本
  T7 晋级闸：连续满分 + 下界过线才晋级；一次侥幸不晋级
  T8 真实尺子：能跑出 θ，且不因满分而崩溃
"""
import json
import os
import sys
import unittest

_HERE = os.path.dirname(os.path.abspath(__file__))
_ROOT = os.path.dirname(os.path.dirname(_HERE))
if _ROOT not in sys.path:
    sys.path.insert(0, _ROOT)

from backend import rsi_measure as M  # noqa: E402


def _row(iso, detail, pct=None, kind="full"):
    return {"iso": iso, "kind": kind, "detail": detail,
            "pct": pct if pct is not None else 100.0 * sum(
                1 for v in detail.values() if v.get("ok")) / max(1, len(detail))}


class T1Partial(unittest.TestCase):
    def test_checks_weighted(self):
        v = {"checks": [{"ok": True, "w": 1}, {"ok": False, "w": 3}]}
        self.assertAlmostEqual(M.item_score(v), 0.25, places=4)

    def test_partial_priority(self):
        v = {"partial": 0.6, "ok": False}
        self.assertAlmostEqual(M.item_score(v), 0.6, places=4)

    def test_binary_fallback(self):
        self.assertEqual(M.item_score({"ok": True}), 1.0)
        self.assertEqual(M.item_score({"ok": False}), 0.0)

    def test_missing_is_none_not_zero(self):
        # 缺数据绝不能补 0 —— 补 0 会被读成「退化」
        self.assertIsNone(M.item_score({}))
        self.assertIsNone(M.item_score(None))


class T2Saturation(unittest.TestCase):
    def test_all_correct_is_finite(self):
        items = [{"score": 1.0, "difficulty": 3.0}] * 15
        th, se = M.rasch_theta(items)
        self.assertIsNotNone(th)
        self.assertTrue(-12 < th < 12, "全对时 θ 必须有限，否则满分后又没有答案了")
        self.assertGreater(th, 0)
        self.assertIsNotNone(se)

    def test_harder_items_give_higher_theta(self):
        # ★ 这条是整个重构的命门：同样全对，题更难 → 能力更高
        easy = [{"score": 1.0, "difficulty": 2.0}] * 15
        hard = [{"score": 1.0, "difficulty": 4.5}] * 15
        th_e, _ = M.rasch_theta(easy)
        th_h, _ = M.rasch_theta(hard)
        self.assertGreater(th_h, th_e + 0.5,
                           "难题全对必须给出显著更高的 θ，否则难度阶梯是空话")

    def test_mixed_partial_between(self):
        half = [{"score": 0.5, "difficulty": 3.0}] * 15
        th_half, _ = M.rasch_theta(half)
        th_all, _ = M.rasch_theta([{"score": 1.0, "difficulty": 3.0}] * 15)
        th_none, _ = M.rasch_theta([{"score": 0.0, "difficulty": 3.0}] * 15)
        self.assertLess(th_none, th_half)
        self.assertLess(th_half, th_all)

    def test_empty_returns_none(self):
        th, se = M.rasch_theta([])
        self.assertIsNone(th)
        self.assertIsNone(se)


class T3Scale(unittest.TestCase):
    def test_monotonic(self):
        xs = [M.theta_to_scale(t) for t in (-4, -2, 0, 2, 4, 6)]
        self.assertEqual(xs, sorted(xs))

    def test_no_ceiling_at_100(self):
        # 口径：50 + 10*θ，θ=5 恰好 100；θ=6 必须继续涨，不能截断
        self.assertEqual(M.theta_to_scale(5.0), 100.0)
        self.assertGreater(M.theta_to_scale(6.0), 100.0,
                           "超过 100 就截断 = 又造一个天花板，v2 的老毛病")

    def test_none(self):
        self.assertIsNone(M.theta_to_scale(None))


class T4Bootstrap(unittest.TestCase):
    def test_same_distribution_not_significant(self):
        a = [3.0, 3.1, 2.9, 3.05, 2.95, 3.0]
        b = [3.0, 2.9, 3.1, 3.0, 3.05, 2.95]
        diff, lo, hi, p = M.bootstrap_diff(a, b)
        self.assertLess(abs(diff), 0.2)
        self.assertGreater(p, 0.05, "同分布被judged显著 = 会把噪声当进步")

    def test_real_difference_significant(self):
        a = [4.0, 4.2, 3.9, 4.1, 4.05, 4.15]
        b = [2.0, 2.1, 1.9, 2.05, 2.0, 1.95]
        diff, lo, hi, p = M.bootstrap_diff(a, b)
        self.assertGreater(diff, 1.5)
        self.assertLess(p, 0.05, "真实提升必须显著")
        self.assertGreater(lo, 0, "95% CI 不含 0 才叫显著")

    def test_reproducible(self):
        a = [1.0, 2.0, 3.0, 4.0]
        b = [1.0, 2.0, 2.5, 3.0]
        self.assertEqual(M.bootstrap_diff(a, b), M.bootstrap_diff(a, b),
                         "同输入必须同结论，否则判定会抖动")

    def test_too_few(self):
        self.assertEqual(M.bootstrap_diff([1.0], [2.0]), (None, None, None, None))


class T5MultipleComparison(unittest.TestCase):
    def test_bh_kills_false_positive(self):
        # 7 个假设里 6 个是真无差异（p≈0.6），1 个 p=0.04
        pvals = [0.6, 0.55, 0.62, 0.58, 0.61, 0.59, 0.04]
        sig, thr = M.bh_correct(pvals, alpha=0.05)
        self.assertFalse(sig[-1], "7 个假设里单独 p=0.04 不该过 BH 校正")
        self.assertFalse(any(sig))

    def test_bh_keeps_strong(self):
        pvals = [0.001, 0.7, 0.8, 0.9]
        sig, _ = M.bh_correct(pvals, alpha=0.05)
        self.assertTrue(sig[0], "真正显著的必须留下")


class T6SPRT(unittest.TestCase):
    def test_early_stop_h1(self):
        llr, dec = M.sprt_llr([1.0, 1.1, 0.9, 1.0, 1.05] * 5, mu0=0.0, mu1=1.0, sigma=0.15)
        self.assertEqual(dec, "h1")

    def test_early_stop_h0(self):
        llr, dec = M.sprt_llr([0.0, 0.02, -0.01, 0.01] * 5, mu0=0.0, mu1=1.0, sigma=0.15)
        self.assertEqual(dec, "h0")

    def test_continue(self):
        llr, dec = M.sprt_llr([0.2], mu0=0.0, mu1=1.0, sigma=1.0)
        self.assertEqual(dec, "continue")


class T7Promote(unittest.TestCase):
    def test_promote_when_saturated_and_above(self):
        # 连续 3 次满分，θ 高、se 小 → 应晋级
        rows = [{"theta": 4.0, "se": 0.2, "saturated": True} for _ in range(3)]
        r = M.promote_check(rows, level=1, streak_need=3)
        self.assertTrue(r["promote"], r.get("why"))
        self.assertGreater(r["lb"], r["threshold"])

    def test_no_promote_on_one_lucky_run(self):
        rows = [{"theta": 3.0, "se": 0.2, "saturated": False},
                {"theta": 4.0, "se": 0.2, "saturated": True}]
        r = M.promote_check(rows, level=1, streak_need=3)
        self.assertFalse(r["promote"], "一次侥幸不能晋级")
        self.assertIn("未到", r["why"])

    def test_no_promote_when_lower_bound_low(self):
        # 连续满分但 se 很大（题少/噪声大）→ 下界不够，不晋级
        rows = [{"theta": 1.2, "se": 0.9, "saturated": True} for _ in range(3)]
        r = M.promote_check(rows, level=1, streak_need=3)
        self.assertFalse(r["promote"])
        self.assertIn("未越过", r["why"])

    def test_empty(self):
        self.assertFalse(M.promote_check([], 1)["promote"])


class T8RealBench(unittest.TestCase):
    def test_real_scores_do_not_crash(self):
        p = os.environ.get("HWA_BENCH_SCORES", r"D:\hwa_bench\scores.jsonl")
        if not os.path.exists(p):
            self.skipTest("本机没有尺子文件")
        rows = []
        with open(p, encoding="utf-8") as fh:
            for ln in fh:
                ln = ln.strip()
                if ln:
                    try:
                        rows.append(json.loads(ln))
                    except ValueError:
                        pass
        if not rows:
            self.skipTest("尺子为空")
        diff = M.difficulty_from_cases(os.environ.get("HWA_BENCH_CASES",
                                                      r"D:\hwa_bench\cases.json"))
        m = M.measure(rows, diff, level=1)
        self.assertTrue(m["ok"], m.get("why"))
        self.assertIsNotNone(m["theta"])
        self.assertGreater(m["n"], 0)
        self.assertIn(m["trend"], ("up", "down", "flat", "unknown"))
        # 真实数据里 v1 题没有难度梯度 → 满分点 θ 相同，这属于预期；
        # 但必须能识别出「本次满分」并给出晋级建议字段
        self.assertIn("promote", m)

    def test_difficulty_inference_deterministic(self):
        p = r"D:\hwa_bench\cases.json"
        if not os.path.exists(p):
            self.skipTest("没有题库")
        a = M.difficulty_from_cases(p)
        b = M.difficulty_from_cases(p)
        self.assertEqual(a, b, "难度推断必须确定性可复现")
        self.assertEqual(len(a), 15)
        for k, v in a.items():
            self.assertTrue(1.0 <= v <= 5.0, k)


class T9StaleNoPromote(unittest.TestCase):
    """实测抓到的漏洞：读数过期 85.7 小时，promote 仍把 hold 覆盖成晋级。

    过期读数说明尺子没在跑，拿它晋级等于用旧证据下新结论。
    新鲜闸必须优先于晋级闸。
    """

    def test_stale_blocks_promote(self):
        import tempfile
        from backend import rsi_score as RS
        tmp = tempfile.mkdtemp(prefix="stale_")
        p = os.path.join(tmp, "scores.jsonl")
        detail = {cid: {"ok": True, "w": 1.0} for cid in M.__dict__.get("_x", [])} or {
            "mem-01": {"ok": True, "w": 1.0}, "mem-02": {"ok": True, "w": 1.0},
            "fail-01": {"ok": True, "w": 1.0}, "tool-01": {"ok": True, "w": 1.0},
            "bnd-01": {"ok": True, "w": 1.0}, "ctx-01": {"ok": True, "w": 1.0},
        }
        rows = [{"iso": "2026-11-20 10:00:00", "pct": 100.0, "dur": 100,
                 "detail": detail} for _ in range(6)]
        with open(p, "w", encoding="utf-8") as fh:
            for r in rows:
                fh.write(json.dumps(r, ensure_ascii=False) + "\n")
        old = RS.BENCH_SCORES
        RS.BENCH_SCORES = p
        try:
            ev = RS.evaluate()
        finally:
            RS.BENCH_SCORES = old
        self.assertTrue(ev.get("stale"), "构造的数据必须被判过期")
        self.assertNotEqual(ev.get("verdict"), "promote",
                            "过期读数绝不能晋级 —— 新鲜闸优先于晋级闸")
        self.assertEqual(ev.get("verdict"), "hold")


if __name__ == "__main__":
    unittest.main(verbosity=2)
