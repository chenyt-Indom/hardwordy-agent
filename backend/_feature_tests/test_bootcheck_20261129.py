# -*- coding: utf-8 -*-
"""启动自检 + 召回率的回归测试（用户 2026-11-29 要求的功能）。

锁住五件事：
  ① 报告结构完整、四项检查都在（MCP / 向量 / 知识库索引 / 对话模型）；
  ② 红黄判定：关键项失败=red、非关键项失败=yellow、检查自己抛异常也要被兜成一条失败；
  ③ 召回率真算出来（MCP 工具走生产路由 mcp.route、技能走 intent_router、知识库标 proxy）；
  ④ 异步不阻塞：start() 立刻返回，结果落盘后 latest() 读得到，日志有一行；
  ⑤ **测试隔离**：整轮测试只在临时目录落盘，跑完生产 bootcheck/latest.json 与
     bootcheck.log 一个字节都没变（用户 2026-11-29 报「自检未通过」，根因就是
     之前这里把替身检查项的假报告写进了生产目录）。

跑法：python backend/_feature_tests/test_bootcheck_20261129.py
"""
from __future__ import annotations

import io
import os
import shutil
import sys
import tempfile
import time

sys.path.insert(0, __file__.rsplit("backend", 1)[0])
sys.stdout = io.TextIOWrapper(sys.stdout.buffer, encoding="utf-8", errors="replace")

from backend import bootcheck as B  # noqa: E402

PASS = 0
FAIL = 0


def ok(cond, msg):
    global PASS, FAIL
    if cond:
        PASS += 1
        print("  ok   %s" % msg)
    else:
        FAIL += 1
        print("  FAIL %s" % msg)


def _fingerprint(path):
    """文件指纹：不存在=('none',0)；存在=(mtime,size)。用来证明没被写过。"""
    if not os.path.exists(path):
        return ("none", 0)
    st = os.stat(path)
    return (round(st.st_mtime, 3), st.st_size)


# ---------------------------------------------------------------- 隔离准备
PROD_LATEST = B._latest_path()          # 生产路径（覆盖前先记下来）
PROD_LOG = B._log_path()
PROD_RECALL = B._recall_path()
FP_BEFORE = {p: _fingerprint(p) for p in (PROD_LATEST, PROD_LOG, PROD_RECALL)}

TMP = tempfile.mkdtemp(prefix="bootcheck_test_")
OLD = B.set_output_dir(TMP)
print("隔离目录：%s" % TMP)
print("生产目录：%s（本轮只读，不写）" % os.path.dirname(PROD_LATEST))
print("")


def _main():
    print("[1] 全量自检：结构与四项检查")
    r = B.run(retry=1, with_recall=True, force_recall=True, source="test")
    ids = [c.get("id") for c in r.get("checks") or []]
    ok(set(ids) == {"mcp", "vector", "kb", "llm"}, "四项检查齐全（%s）" % ids)
    ok(r.get("status") in ("green", "yellow", "red"), "status 合法（%s）" % r.get("status"))
    ok("/" in str(r.get("summary")), "summary 形如 3/4 项通过（%s）" % r.get("summary"))
    ok(isinstance(r.get("elapsed_ms"), int) and r["elapsed_ms"] >= 0, "有耗时（%sms）" % r.get("elapsed_ms"))
    ok(r.get("source") == "test", "报告标了 source=test（可识别，不进生产）")
    for c in r.get("checks") or []:
        ok(bool(c.get("name")) and bool(c.get("detail")), "%s 有名称和说明" % c.get("id"))

    print("")
    print("[2] 召回率：三份数字都要真算出来")
    rec = r.get("recall") or {}
    ok(isinstance(rec.get("skill"), dict), "技能召回有结果")
    ok((rec.get("skill") or {}).get("rate", 0) >= 0.9,
       "技能召回率 ≥90%%（实测 %s）" % (rec.get("skill") or {}).get("rate"))
    m = rec.get("mcp") or {}
    if m.get("n"):
        ok(m.get("rate", 0) >= 0.8, "MCP 工具召回率 ≥80%%（实测 %s，n=%s）" % (m.get("rate"), m.get("n")))
    else:
        ok(True, "MCP 未配置 fetch/memory，跳过（%s）" % (m.get("note") or ""))
    kb = rec.get("kb") or {}
    ok(kb.get("proxy") is True, "知识库召回标注了 proxy（知识库无人工标注，用标题构造代理指标）")
    ok(isinstance(rec.get("skill_kb"), (int, float)), "技能+知识库合并数字存在（%s）" % rec.get("skill_kb"))

    print("")
    print("[3] 红黄判定 + 重试标记（用替身检查项，落盘在隔离目录）")
    real = B.CHECKS
    try:
        def bad_vector():
            return {"id": "vector", "name": "向量", "ok": False, "level": "fail",
                    "detail": "模拟失败", "ms": 1}

        def boom():
            raise RuntimeError("模拟检查自己崩了")

        B.CHECKS = (("mcp", B._chk_mcp), ("vector", bad_vector), ("kb", boom), ("llm", B._chk_llm))
        r2 = B.run(retry=1, with_recall=False, source="test")
        ok(r2["status"] == "red", "关键项（vector）失败 → red（%s）" % r2["status"])
        ok(all(c.get("retried") for c in r2["checks"] if not c.get("ok")),
           "失败项都标了 retried（重试过一次）")
        ok(any("模拟检查自己崩了" in str(c.get("detail")) for c in r2["checks"]),
           "检查项抛异常被兜成一条失败，没把整轮带崩")

        def bad_kb():
            return {"id": "kb", "name": "知识库索引", "ok": False, "level": "fail",
                    "detail": "模拟：索引没建", "ms": 1}

        B.CHECKS = (("mcp", B._chk_mcp), ("vector", B._chk_vector),
                    ("kb", bad_kb), ("llm", B._chk_llm))
        r3 = B.run(retry=0, with_recall=False, source="test")
        ok(r3["status"] == "yellow", "只有非关键项（kb）失败 → yellow（%s）" % r3["status"])
    finally:
        B.CHECKS = real

    print("")
    print("[4] 落盘 + 日志 + 异步不阻塞（都在隔离目录里）")
    B.start(delay=0)
    ok(B.latest().get("running") is True, "start() 立刻返回，后台在跑（不阻塞启动）")
    t0 = time.time()
    while B.latest().get("running") and time.time() - t0 < 60:
        time.sleep(0.4)
    lat = B.latest()
    ok(lat.get("running") is False, "跑完了（%.1fs）" % (time.time() - t0))
    ok(bool((lat.get("report") or {}).get("at")), "latest() 读得到落盘的报告（%s）" % (lat.get("report") or {}).get("at"))
    ok(os.path.exists(B._latest_path()), "latest.json 在隔离目录里（%s）" % B._latest_path())
    ok(os.path.exists(B._log_path()), "bootcheck.log 在隔离目录里")
    try:
        tail = open(B._log_path(), encoding="utf-8").read().strip().splitlines()[-1]
        ok("status" in tail, "日志最后一行是 JSONL（%s…）" % tail[:60])
    except Exception as e:                                  # noqa: BLE001
        ok(False, "日志读不出来：%s" % e)


try:
    _main()
finally:
    # ------------------------------------------------------------ ⑤ 隔离断言
    print("")
    print("[5] 隔离验证：生产记录零改动")
    FP_AFTER = {p: _fingerprint(p) for p in (PROD_LATEST, PROD_LOG, PROD_RECALL)}
    for p in (PROD_LATEST, PROD_LOG, PROD_RECALL):
        ok(FP_BEFORE[p] == FP_AFTER[p], "没写过 %s（%s）" % (os.path.basename(p), FP_AFTER[p]))
    B.set_output_dir(OLD)
    ok(B._latest_path() == PROD_LATEST, "还原后回到生产路径（%s）" % B._latest_path())
    shutil.rmtree(TMP, ignore_errors=True)
    ok(not os.path.exists(TMP), "临时目录已清理")

    print("")
    print("%d 项，失败 %d" % (PASS + FAIL, FAIL))
    sys.exit(1 if FAIL else 0)
