# -*- coding: utf-8 -*-
"""意图路由边界/退化/并发验证（2026-11-27）。

主脚本验的是"准不准"，这个验的是"会不会崩、退化时还能不能用"：
  · 空消息 / 超长消息
  · 没有 embedding 模型（退化成纯词面）
  · 技能全被禁用
  · 8 线程并发（缓存竞态）
  · 缓存失效后重建
  · 指代消解的判定规则
"""
import os
import sys
import time
import threading

try:
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")
except Exception:
    pass
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__)))))

from backend import intent_router as R, skills, embed  # noqa: E402

FAIL = []


def check(cond, msg):
    print(("  [OK]   " if cond else "  [FAIL] ") + msg)
    if not cond:
        FAIL.append(msg)


print("=" * 66)
print("1. 空 / 异常输入")
for t in ("", "   ", "\n\n", None):
    try:
        r = R.route_skills(t or "")
        check(not r["hit"], "输入 %r 不路由且不崩" % (t,))
    except Exception as e:
        check(False, "输入 %r 抛异常：%s" % (t, e))
try:
    ctx, meta = R.build_skill_ctx("")
    check(ctx == "", "空消息不注入")
except Exception as e:
    check(False, "build_skill_ctx('') 抛异常：%s" % e)

print("=" * 66)
print("2. 超长消息（5000 字）")
long_txt = ("帮我把这周干的事整理一下，给领导看看。" * 280)[:5000]
# 冷启动单独量（服务启动时有后台预热线程，见 main._warm_intent_router）
t0 = time.time()
R.route_skills("预热")
cold = (time.time() - t0) * 1000
print("  冷启动（加载模型+画像）%.0f ms —— 由 startup 预热线程提前吃掉" % cold)
check(cold < 15000, "冷启动 <15s（实得 %.0fms）" % cold)
t0 = time.time()
try:
    r = R.route_skills(long_txt)
    ms = (time.time() - t0) * 1000
    check(True, "5000 字不崩，命中 %d 个，热态耗时 %.0f ms" % (len(r["hit"]), ms))
    check(ms < 1500, "超长消息路由 <1.5s（热态实得 %.0fms）" % ms)
except Exception as e:
    check(False, "超长消息抛异常：%s" % e)

print("=" * 66)
print("3. 退化：没有 embedding 模型（纯词面也要能用）")
_o_avail, _o_embed = embed.available, embed.embed_texts
try:
    embed.available = lambda: False
    embed.embed_texts = lambda *a, **k: None
    R.invalidate()
    r = R.route_skills("帮我出个会议纪要")
    names = [h["name"] for h in r["hit"]]
    check("会议纪要" in names, "无向量时点名仍命中（%s）" % names)
    r2 = R.route_skills("帮我把这周干的事整理一下，给领导看看")
    check(isinstance(r2["hit"], list), "无向量时换说法不崩（命中 %d 个）" % len(r2["hit"]))
    t0 = time.time()
    for _ in range(3):
        R.route_skills("帮我看看这段代码")
    ms = (time.time() - t0) / 3 * 1000
    check(ms < 200, "无向量时不会每轮重建画像（%.0fms/次）" % ms)
finally:
    embed.available, embed.embed_texts = _o_avail, _o_embed
    R.invalidate()

print("=" * 66)
print("4. 技能全部禁用")
_o_load = skills.load
try:
    skills.load = lambda: []
    R.invalidate()
    r = R.route_skills("帮我把这周干的事整理一下")
    check(r["hit"] == [], "无技能时不崩、不命中")
    ctx, meta = R.build_skill_ctx("帮我把这周干的事整理一下")
    check(ctx == "", "无技能时不注入")
finally:
    skills.load = _o_load
    R.invalidate()

print("=" * 66)
print("5. 并发（8 线程 × 20 次）")
errs, results = [], []
lock = threading.Lock()


def worker(n):
    for _ in range(20):
        try:
            r = R.route_skills("帮我把这周干的事整理一下，给领导看看")
            with lock:
                results.append(tuple(h["name"] for h in r["hit"]))
        except Exception as e:
            with lock:
                errs.append("%s: %s" % (n, e))


ths = [threading.Thread(target=worker, args=(i,)) for i in range(8)]
t0 = time.time()
for t in ths:
    t.start()
for t in ths:
    t.join()
print("  160 次并发耗时 %.1fs，异常 %d 个" % (time.time() - t0, len(errs)))
check(not errs, "并发无异常" + ("（%s）" % errs[0] if errs else ""))
check(len(set(results)) == 1, "并发结果一致（%s）" % (set(results) or "空"))

print("=" * 66)
print("6. 缓存失效后重建")
R.invalidate()
r1 = R.route_skills("把会上大家说的整理成纪要")
R.invalidate()
r2 = R.route_skills("把会上大家说的整理成纪要")
check([h["name"] for h in r1["hit"]] == [h["name"] for h in r2["hit"]],
      "重建前后结果一致（%s）" % [h["name"] for h in r1["hit"]])

print("=" * 66)
print("7. 指代消解规则")
cases = [
    ("这个再改改", "滤网怎么洗", True),
    ("继续", "报销流程是怎样的", True),
    ("展开说说", "付款条款", True),
    ("帮我把这周干的事整理一下，给领导看看", "滤网怎么洗", False),
    ("这个再改改", "", False),
]
for text, prev, should_merge in cases:
    q = R.kb_query(text, prev)
    merged = (prev in q) if prev else False
    check(merged == should_merge, "%r + 上文 %r → %r" % (text, prev[:10], q[:40]))

print("=" * 66)
if FAIL:
    print("未通过 %d 项：" % len(FAIL))
    for f in FAIL:
        print("  - " + f)
    sys.exit(1)
print("全部通过")
