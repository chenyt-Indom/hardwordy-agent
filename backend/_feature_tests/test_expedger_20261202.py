# -*- coding: utf-8 -*-
"""沉淀机制（expedger）验收回归 · 离线、隔离数据目录。

用户 2026-12-02 原话：
  「技能沉淀靠临场判断，没有「任务收尾必做」的硬流程；经验库记录零散。
    这些是专家的建议，还有那个文档，你严格按照专家建议重构机制」

这里把《RSI 评分规则详解（2026-12 修订版）》里可判定的纪律固化成断言：
  三层 / 三条防刷分 / 四道硬闸 / 防臆断 / 只降不升 / 口径记录。

跑法：python backend/_feature_tests/test_expedger_20261202.py
⚠️ 全程用临时 MM_DATA_DIR，不碰真实账本、不写真实技能库。
"""
import json
import os
import shutil
import sys
import tempfile
import time

_ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
if _ROOT not in sys.path:
    sys.path.insert(0, _ROOT)

for _s in (sys.stdout, sys.stderr):
    try:
        _s.reconfigure(encoding="utf-8", errors="replace")
    except Exception:                                       # noqa: BLE001
        pass

_TMP = tempfile.mkdtemp(prefix="expedger_test_")
os.environ["MM_DATA_DIR"] = _TMP

from backend import expedger as EX                       # noqa: E402

PASS, FAIL = [], []


def check(name, cond, detail=""):
    if cond:
        PASS.append(name)
        print("  ok   %s" % name)
    else:
        FAIL.append("%s %s" % (name, detail))
        print("  FAIL %s  %s" % (name, detail))


def _d():
    return os.path.join(_TMP, "self_iterate")


def _write(name, rows):
    os.makedirs(_d(), exist_ok=True)
    with open(os.path.join(_d(), name), "w", encoding="utf-8") as f:
        for r in rows:
            f.write(json.dumps(r, ensure_ascii=False) + "\n")


def _reset():
    if os.path.isdir(_d()):
        shutil.rmtree(_d(), ignore_errors=True)
    os.makedirs(_d(), exist_ok=True)
    EX._CACHE["ts"], EX._CACHE["val"] = 0.0, None


def _mk(kind="改动锚点没命中", action="先读原文再 patch", occ=1, age_h=25.0,
        probe=True):
    r = EX.upsert({
        "kind": kind, "trigger": "patch 返回 anchor_miss",
        "action": action,
        "probe": {"type": "recur", "kind": kind} if probe else None,
        "evidence": [{"type": "actlog", "ref": "t1", "at": time.time()}],
    })
    iid = r.get("id")
    if occ > 1:
        for _ in range(occ - 1):
            EX.upsert({"kind": kind, "trigger": "patch 返回 anchor_miss",
                       "action": action,
                       "probe": {"type": "recur", "kind": kind} if probe else None,
                       "evidence": [{"type": "actlog", "ref": "t1", "at": time.time()}]})
    # 把 first_ts 拨到过去，模拟已过观察窗
    rows = EX.load_all()
    for x in rows:
        if str(x.get("id")) == str(iid):
            x["first_ts"] = time.time() - age_h * 3600.0
    EX._save_all(rows)
    return iid


def main():
    print("=" * 64)
    print("沉淀机制（expedger）验收回归")
    print("=" * 64)

    # ---------- 1) 口径与权重 ----------
    print("\n[1] 五项权重与防刷分口径")
    check("权重之和严格为 1.0", abs(sum(EX.WEIGHTS.values()) - 1.0) < 1e-9,
          str(sum(EX.WEIGHTS.values())))
    check("五项齐全", set(EX.WEIGHTS) == {"settle_coverage", "probe_rate",
                                       "landing", "dedupe", "skill_rate"},
          str(sorted(EX.WEIGHTS)))
    check("中文名映射覆盖全部权重",
          set(EX._NAME2KEY.values()) == set(EX.WEIGHTS), "映射缺失")

    # ---------- 2) 账本：新建 / 合并 / 复发 / 不刷 first_ts ----------
    print("\n[2] 经验账本（唯一写入入口）")
    _reset()
    iid = _mk(occ=1, age_h=25.0)
    rows = EX.load_all()
    check("新建一条经验", len(rows) == 1 and rows[0]["id"] == iid, str(len(rows)))
    check("新建带 dedupe_key", bool(rows[0].get("dedupe_key")), "")
    check("有探针 → status=verifying", rows[0]["status"] == "verifying",
          rows[0].get("status"))
    check("first_ts 存在", EX._f(rows[0].get("first_ts")) is not None, "")

    first_before = EX._f(rows[0]["first_ts"])
    r2 = EX.upsert({"kind": "改动锚点没命中", "trigger": "patch 返回 anchor_miss",
                    "action": "先读原文再 patch",
                    "probe": {"type": "recur", "kind": "改动锚点没命中"},
                    "evidence": [{"type": "actlog", "ref": "t2", "at": time.time()}]})
    rows = EX.load_all()
    check("同内容合并而不是新增", len(rows) == 1 and r2.get("merged") is True,
          "rows=%d merged=%s" % (len(rows), r2.get("merged")))
    check("occurrences 累加", int(rows[0]["occurrences"]) == 2, str(rows[0]["occurrences"]))
    check("证据去重后累加", len(rows[0]["evidence"]) == 2, str(len(rows[0]["evidence"])))
    check("first_ts 不被刷新（否则观察窗被归零）",
          abs(EX._f(rows[0]["first_ts"]) - first_before) < 1e-6, "")

    # 已 fixed 又出现 → 复发
    rows[0]["status"] = "fixed"
    rows[0]["progress"] = 1.0
    EX._save_all(rows)
    EX.upsert({"kind": "改动锚点没命中", "trigger": "patch 返回 anchor_miss",
               "action": "先读原文再 patch",
               "probe": {"type": "recur", "kind": "改动锚点没命中"},
               "evidence": [{"type": "actlog", "ref": "t3", "at": time.time()}]})
    rows = EX.load_all()
    check("fixed 后复发 → 回 verifying", rows[0]["status"] == "verifying",
          rows[0]["status"])
    check("复发计数 +1", int(rows[0]["recur"]) == 1, str(rows[0].get("recur")))

    # ---------- 3) 探针判定 ----------
    print("\n[3] 三态探针与观察窗进度")
    _reset()
    _mk(occ=1, age_h=25.0)
    a = EX.audit()
    check("无复发 + 过 24h → fixed", (a["counts"].get("fixed") == 1),
          str(a["counts"]))
    check("fixed 的 progress=1.0",
          abs(float(EX.load_all()[0]["progress"]) - 1.0) < 1e-6,
          str(EX.load_all()[0].get("progress")))

    _reset()
    _mk(occ=1, age_h=25.0)
    _write("fail_attribution.jsonl", [
        {"kind": "改动锚点没命中", "ts": time.strftime("%Y-%m-%d %H:%M:%S")}])
    a = EX.audit()
    check("观察窗内复发 → pending", a["counts"].get("pending") == 1, str(a["counts"]))
    check("复发的 progress=0.0", float(EX.load_all()[0]["progress"]) == 0.0,
          str(EX.load_all()[0].get("progress")))

    _reset()
    _mk(occ=1, age_h=0.2)
    EX.audit()
    p = float(EX.load_all()[0]["progress"])
    check("0~1h 按 0.5 计（不是阶跃 0）", abs(p - 0.5) < 1e-6, str(p))

    # 读不到 ≠ 没修
    _reset()
    r = EX.upsert({"kind": "代码探针", "action": "写一个不存在的文件",
                   "probe": {"type": "code", "rel": "backend/__not_exist__.py",
                             "needle": "x"},
                   "evidence": [{"type": "x", "ref": "1"}]})
    rows = EX.load_all()
    rows[0]["first_ts"] = time.time() - 30 * 3600
    EX._save_all(rows)
    a = EX.audit()
    check("读不到文件 → unprobed（不判 0 分）",
          a["counts"].get("unprobed") == 1, str(a["counts"]))
    check("unprobed 的 progress 是 None（不拿 0 冒充缺数据）",
          EX.load_all()[0].get("progress") is None, str(EX.load_all()[0].get("progress")))

    # ---------- 4) 收尾硬流程 ----------
    print("\n[4] 任务收尾硬流程（settle_turn）")
    _reset()
    now = time.time()
    _write("actlog.jsonl", [
        {"ts": time.strftime("%Y-%m-%d %H:%M:%S", time.localtime(now - 60)),
         "kind": "code_change", "tool": "selfdev_patch", "result": "fail",
         "detail": "anchor_miss: 命中 0 处", "title": "selfdev_patch backend/x.py"},
        {"ts": time.strftime("%Y-%m-%d %H:%M:%S", time.localtime(now - 30)),
         "kind": "code_change", "tool": "selfdev_patch", "result": "ok",
         "detail": "+3 -1", "title": "selfdev_patch backend/x.py"},
    ])
    s1 = EX.settle_turn(source="test")
    check("结算成功", s1.get("ok") is True and s1.get("skipped") == "", str(s1)[:160])
    check("从失败动作推导出经验", s1.get("derived") >= 1, str(s1.get("derived")))
    check("经验真的落进账本", len(EX.load_all()) >= 1, str(len(EX.load_all())))
    check("没有臆造沉淀（phantom=False）", s1.get("phantom") is False, "")

    s2 = EX.settle_turn(source="test")
    check("同一批重复结算 → already（幂等）", s2.get("skipped") == "already",
          str(s2.get("skipped")))

    _reset()
    s3 = EX.settle_turn(source="test")
    check("没有动作也留痕（no_actions）", s3.get("skipped") == "no_actions", str(s3))
    st = EX.settlements(10)
    check("留痕写进了 settlements", len(st) >= 1 and st[-1].get("reason"),
          str(len(st)))

    # 防臆断：声称写入但账本查不到 → phantom
    _reset()
    _write("actlog.jsonl", [
        {"ts": time.strftime("%Y-%m-%d %H:%M:%S"),
         "kind": "code_change", "tool": "selfdev_patch", "result": "fail",
         "detail": "anchor_miss", "title": "x"}])
    _orig_upsert_many = EX.upsert_many
    EX.upsert_many = lambda items, source="": {"ok": True, "saved": 1, "merged": 0,
                                               "ids": ["ex_fake_0000"], "errors": []}
    try:
        s4 = EX.settle_turn(source="test")
    finally:
        EX.upsert_many = _orig_upsert_many
    check("声称写入但查不到 → phantom=True", s4.get("phantom") is True, str(s4)[:200])

    # ---------- 5) 防刷分：删数据不能抬分 ----------
    print("\n[5] 三条防刷分规则")
    _reset()
    _write("actlog.jsonl", [
        {"ts": time.strftime("%Y-%m-%d %H:%M:%S"),
         "kind": "code_change", "tool": "selfdev_patch", "result": "ok",
         "detail": "+1", "title": "x"}])
    EX.settle_turn(source="test")
    _mk(occ=2, age_h=25.0, probe=True)
    _mk(kind="工具超时", action="拆段重试", occ=2, age_h=25.0, probe=True)
    EX.audit()
    hi = EX.sed_index(cache_sec=0)
    check("有数据时能出分", hi.get("ok") and hi.get("score") is not None, str(hi)[:120])
    check("落地率分母下限 3（2 条 fixed 只得 2/3）",
          any(p["name"] == "落地率" and abs(p["value"] - 2 / 3) < 0.01
              for p in hi["parts"]),
          str([(p["name"], p["value"]) for p in hi["parts"]]))

    # 把两条经验的探针全部抹掉（= 让这项没数据）
    rows = EX.load_all()
    for x in rows:
        x["probe"] = None
        x["status"] = "unprobed"
        x["progress"] = None
    EX._save_all(rows)
    EX._CACHE["ts"], EX._CACHE["val"] = 0.0, None
    lo = EX.sed_index(cache_sec=0)
    check("抹掉数据后分数不升反降（分母固定 1.0）",
          float(lo["score"]) < float(hi["score"]),
          "hi=%s lo=%s" % (hi["score"], lo["score"]))
    check("缺项被点名", "落地率" in (lo.get("insufficient") or []),
          str(lo.get("insufficient")))
    check("缺项仍算进口径上限（headroom>0）", float(lo.get("headroom") or 0) > 0,
          str(lo.get("headroom")))
    check("缺项不被误报成 0% 明细",
          all(p["name"] != "落地率" for p in lo["parts"]),
          str([p["name"] for p in lo["parts"]]))

    # ---------- 6) 四道硬闸 ----------
    print("\n[6] 四道硬闸")
    _reset()
    idx = EX.sed_index(cache_sec=0)
    check("没有任何结算 → 新鲜闸 stale", idx["gates"]["stale"] is True, "")
    check("stale 一律 hold", idx["verdict"] == "hold", idx["verdict"])
    check("置信度 low", idx["confidence"] == "low", idx["confidence"])

    _write("expedger_scores.jsonl", [
        {"ts": time.time() - 100, "score": 50.0, "fingerprint": "other"}])
    EX._CACHE["ts"], EX._CACHE["val"] = 0.0, None
    idx2 = EX.sed_index(cache_sec=0)
    check("指纹变了 → 口径闸 drift", idx2["gates"]["drift"] is True, "")

    # ---------- 7) 技能转化（经验 → 技能） ----------
    print("\n[7] 技能转化：重复经验升级成技能")
    _reset()
    _write("actlog.jsonl", [
        {"ts": time.strftime("%Y-%m-%d %H:%M:%S"), "kind": "code_change",
         "tool": "x", "result": "ok", "detail": "+1", "title": "x"}])
    EX.settle_turn(source="test")
    _mk(occ=3, age_h=25.0, probe=True)
    EX.audit()
    c = EX.promote_candidates(min_occ=3)
    check("重复 3 次 → 产出候选", c.get("count") == 1, str(c.get("count")))
    check("候选带证据数", (c["candidates"][0]["evidence_count"] >= 1)
          if c.get("candidates") else False, "")
    cand = c["candidates"][0] if c.get("candidates") else {}
    ap = EX.apply_candidate(cand.get("cid"))
    check("候选落成技能", ap.get("ok") is True, str(ap)[:160])
    sk = ap.get("skill") or {}
    check("技能带来源经验 id", bool(sk.get("source_lessons")), str(sk.get("source_lessons")))
    check("技能标记为 auto 来源", sk.get("origin") == "auto", str(sk.get("origin")))
    check("经验回填 skill_id",
          any(r.get("skill_id") for r in EX.load_all()), "")
    check("升级后不再重复出候选", EX.promote_candidates(min_occ=3).get("count") == 0, "")

    # ---------- 8) 口径记录 ----------
    print("\n[8] 口径变更记录")
    cl = EX.caliber_log()
    check("口径指纹存在", bool(cl.get("fingerprint")), "")
    check("记录了权重快照",
          bool(cl["items"]) and cl["items"][-1].get("weights") == EX.WEIGHTS, "")

    # ---------- 9) 自检 ----------
    print("\n[9] 模块自检")
    sc = EX.selfcheck()
    check("selfcheck 全绿", sc.get("ok") is True, str(sc)[:300])

    print("\n" + "=" * 64)
    print("通过 %d / 失败 %d" % (len(PASS), len(FAIL)))
    for f in FAIL:
        print("  ✗ %s" % f)
    print("=" * 64)
    return 0 if not FAIL else 1


if __name__ == "__main__":
    try:
        rc = main()
    finally:
        shutil.rmtree(_TMP, ignore_errors=True)
    sys.exit(rc)
