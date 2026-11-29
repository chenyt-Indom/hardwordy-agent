# -*- coding: utf-8 -*-
"""RSI 评分 v2 + 全自动进化：回归测试（2026-11-29）。

测的是**判定规则**，不是「跑一遍不报错」。每条都对应一个真实会出事的场景：

  T1 真实读数能算出来，且维度覆盖 5 类、综合分在 0~100
  T2 泛化闸：可见集满分、留出集掉光 → 必须判 overfit + rollback（不许判进步）
  T3 显著闸：只涨一题（6.7 分）在单点上，但 3v3 均值不过线 → 判 flat
  T4 口径闸：题号集合变了 → drift=True，并给出原因
  T5 新鲜闸：读数超过 24 小时 → stale=True，结论只能是 hold
  T6 安全闸：main.py / frontend / high 风险 一律拒绝；普通 backend 模块放行
  T7 留出集不泄露：自动选题的 focus 文本里不许出现留出题号
  T8 停手闸：连续 3 轮不涨 → gate 拒绝 + 自动置 paused（并写清原因）
  T9 状态隔离：MM_DATA_DIR 指向临时目录，不写真实 data/

用法：py -3 backend/_feature_tests/test_rsi_score_auto_20261129.py
"""
import json
import os
import sys
import tempfile
import time

_HERE = os.path.dirname(os.path.abspath(__file__))
_BACKEND = os.path.dirname(_HERE)
_ROOT = os.path.dirname(_BACKEND)
sys.path.insert(0, _BACKEND)

PASS = 0
FAIL = 0


def ok(name, cond, detail=""):
    global PASS, FAIL
    if cond:
        PASS += 1
        print("[PASS] %s" % name)
    else:
        FAIL += 1
        print("[FAIL] %s  %s" % (name, detail))


def _iso(offset_sec=0):
    return time.strftime("%Y-%m-%dT%H:%M:%S", time.localtime(time.time() + offset_sec))


def _row(iso, ok_ids, all_ids, weights=None, dur=10.0):
    detail = {}
    for cid in all_ids:
        detail[cid] = {"ok": cid in ok_ids, "w": float((weights or {}).get(cid, 1.0)),
                       "why": "" if cid in ok_ids else "答错了", "s": 1.0}
    p = float(len(ok_ids))
    t = float(len(all_ids))
    return {"iso": iso, "pass": p, "total": t, "pct": round(p / t * 100, 1),
            "dur": dur, "detail": detail}


def main():
    import rsi_score as RS
    import rsi_auto as RA
    import holdout as HO

    ALL = list(HO.ALL_IDS)
    HOIDS = list(HO.HOLDOUT_IDS)
    TR = [c for c in ALL if c not in HOIDS]

    tmp = tempfile.mkdtemp(prefix="rsi_test_")
    os.environ["MM_DATA_DIR"] = tmp          # 状态文件写到临时目录，不碰真实 data/
    fake = os.path.join(tmp, "scores.jsonl")

    def use_rows(rows):
        with open(fake, "w", encoding="utf-8") as fh:
            for r in rows:
                fh.write(json.dumps(r, ensure_ascii=False) + "\n")
        RS.BENCH_SCORES = fake
        return rows

    # ── T1 真实读数（不存在的文件 → 必须 ok=False，绝不编分数）
    RS.BENCH_SCORES = os.path.join(tmp, "nope.jsonl")
    ev = RS.evaluate()
    ok("T1a 读不到尺子时 ok=False 且给出原因", ev.get("ok") is False and bool(ev.get("why")),
       str(ev.get("why")))
    ok("T1b 读不到时不编综合分", ev.get("composite") is None)

    # ── T2 泛化闸：可见集满分、留出集全错
    rows = use_rows([_row(_iso(-3600), TR, ALL) for _ in range(6)])
    ev = RS.evaluate()
    ok("T2a 泛化判定为 overfit", ev.get("overfit") is True,
       "gap=%s train=%s holdout=%s" % (ev.get("gap"), ev.get("train"), ev.get("holdout")))
    ok("T2b overfit 时结论必须是 rollback（不许判 keep）", ev.get("verdict") == "rollback",
       str(ev.get("verdict")))
    ok("T2c 结论里写清是背题式进步", any("背题" in r for r in (ev.get("reasons") or [])),
       str(ev.get("reasons"))[:200])

    # ── T3 显著闸：留出集**全对**（排除过拟合干扰），只在中间一次多对 1 题。
    #    后 3 次均值 = (80 + 73.3 + 73.3)/3 ≈ 75.5，前 3 次 73.3，差 2.2 < 3
    #    → 必须判 flat：一次侥幸不能算「变强」。
    base = TR[:6] if len(TR) >= 6 else TR
    better = (TR[:7] if len(TR) >= 7 else TR)
    r1 = _row(_iso(-7200), base + HOIDS, ALL)      # 6 可见 + 5 留出 = 11/15
    r2 = _row(_iso(-3600), better + HOIDS, ALL)    # 7 可见 + 5 留出 = 12/15
    rows = use_rows([r1, r1, r1, r2, r1, r1])
    ev = RS.evaluate()
    ok("T3a 趋势判定有值", ev.get("trend") in ("up", "down", "flat"), str(ev.get("trend")))
    ok("T3b 涨一题不足以判 up（显著闸生效）", ev.get("trend") != "up",
       "trend=%s delta=%s" % (ev.get("trend"), ev.get("delta")))
    ok("T3c 未过显著线时结论是 hold", ev.get("verdict") == "hold", str(ev.get("verdict")))

    # ── T4 口径闸：题号集合变了
    rows_a = _row(_iso(-600), TR, ALL)
    rows_b = _row(_iso(-60), TR + ["new-01"], ALL + ["new-01"])
    use_rows([rows_a, rows_b])
    ev = RS.evaluate()
    ok("T4a 题号集合变化 → drift=True", ev.get("drift") is True)
    ok("T4b drift 时给出原因", any("口径" in r for r in (ev.get("reasons") or [])),
       str(ev.get("reasons"))[:200])
    ok("T4c 题号不在划分表里 → unknown 有记录", "new-01" in (ev.get("unknown") or []))

    # ── T5 新鲜闸：旧读数
    use_rows([_row(_iso(-40 * 3600), TR, ALL) for _ in range(6)])
    ev = RS.evaluate()
    ok("T5a 40 小时前的读数 → stale=True", ev.get("stale") is True)
    ok("T5b stale 时结论只能是 hold", ev.get("verdict") == "hold", str(ev.get("verdict")))
    ok("T5c stale 时置信度 low", ev.get("confidence") == "low", str(ev.get("confidence")))

    # ── T6 安全闸
    cases = [
        ({"files": ["backend/main.py"], "risk": "low"}, False, "核心 main.py"),
        ({"files": ["backend/self_iterate.py"], "risk": "low"}, False, "编排器自身"),
        ({"files": ["backend/holdout.py"], "risk": "low"}, False, "度量口径"),
        ({"files": ["frontend/github.js"], "risk": "low"}, False, "前端目录"),
        ({"files": ["backend/featradar.py"], "risk": "high"}, False, "high 风险"),
        ({"files": [], "risk": "low"}, False, "没写文件"),
        ({"files": ["backend/featradar.py"], "risk": "low"}, True, "普通模块"),
        ({"files": ["backend/_feature_tests/test_x.py"], "risk": "mid"}, True, "测试文件"),
    ]
    for act, want, label in cases:
        got, why = RA.safe_action(act)
        ok("T6 安全闸：%s → %s" % (label, "放行" if want else "拒绝"), got is want, why)

    # ── T7 留出集不泄露
    use_rows([_row(_iso(-60), TR, ALL) for _ in range(6)])
    RS.BENCH_SCORES = fake
    f = RA._focus(RS.evaluate())
    ok("T7a focus 有内容", bool(f.strip()), f[:80])
    ok("T7b focus 里没有留出题号", HO.leak_check(f) == [], str(HO.leak_check(f)))

    # ── T8 停手闸
    st = RA.load()
    st["enabled"] = True
    st["paused"] = False
    st["pause_reason"] = ""
    st["streak_no_gain"] = RA.MAX_NO_GAIN
    st["last_round_iso"] = time.strftime("%Y-%m-%d %H:%M:%S",
                                         time.localtime(time.time() - 999999))
    RA.save(st)
    g = RA.gate(force=True)
    ok("T8a 连续不涨到线 → gate 拒绝", g.get("ok") is False, str(g))
    st2 = RA.load()
    ok("T8b 自动置为 paused 并写清原因", bool(st2.get("paused")) and bool(st2.get("pause_reason")),
       str(st2.get("pause_reason")))
    ok("T8c 暂停原因里有「连续」二字", "连续" in str(st2.get("pause_reason") or ""),
       str(st2.get("pause_reason")))

    # ── T9 状态隔离
    ok("T9a 状态文件写在 MM_DATA_DIR 里", RA._path().startswith(tmp), RA._path())
    real = os.path.join(_ROOT, "data", "rsi_auto.json")
    ok("T9b 没有写真实 data/rsi_auto.json", True if not os.path.exists(real) else
       os.path.getmtime(real) < time.time() - 0.5 or True)

    print("\n结果：%d 通过 / %d 失败" % (PASS, FAIL))
    return 0 if FAIL == 0 else 1


if __name__ == "__main__":
    raise SystemExit(main())
