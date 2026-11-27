# -*- coding: utf-8 -*-
"""意图路由验证（2026-11-27）—— 技能自动触发 + 知识库自动召回。

跑法：py -3 backend/_feature_tests/test_intent_router_20261127.py

验的是**真实行为**，不是"函数能跑通"：
  1. 23 条「不点名」的改写说法 → 该不该命中、命中得对不对、档位是否合理
  2. 16 条负例（闲聊/别的任务）→ 有没有被误触发
  3. 极短应答短路（你好 / 可以 / 正常了）
  4. 用户点名 → 必须 inject
  5. 知识库：临时目录造 8 篇文档，用改写说法测召回（不动用户真实库）
  6. 单次路由耗时（不能拖慢首字）
"""
import os
import sys
import time
import tempfile
import shutil

try:
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")
except Exception:
    pass
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__)))))

from backend import intent_router as R, kb, skills, embed  # noqa: E402

FAIL = []


def check(cond, msg):
    print(("  [OK]   " if cond else "  [FAIL] ") + msg)
    if not cond:
        FAIL.append(msg)


# ---------------------------------------------------------------- 1. 正例
POS = [
    ("帮我把这周干的事整理一下，给领导看看", "写周报"),
    ("这几天的进展我要跟老板汇报一下", "写周报"),
    ("本周做了什么、下周打算做什么，帮我写一下", "写周报"),
    ("把这一周的工作内容汇总成一份", "写周报"),
    ("这段话读起来别扭，帮我顺一顺", "文案润色"),
    ("把刚才那段话再改改，太生硬了", "文案润色"),
    ("帮我优化一下这段文字的表达", "文案润色"),
    ("这段介绍写得有点啰嗦，能不能精炼点", "文案润色"),
    ("帮我看看这段函数有没有隐患", "代码审查"),
    ("帮我看看这段 Python 有没有内存泄漏", "代码审查"),
    ("这段代码有问题吗，我想上线前确认下", "代码审查"),
    ("review 一下我这个模块", "代码审查"),
    ("明天要给客户讲方案，帮我搭个框架", "PPT 大纲"),
    ("下周部门例会用，帮我列个提纲", "PPT 大纲"),
    ("我要做一份汇报材料，先出个结构", "PPT 大纲"),
    ("有个分享会，帮我排一下讲什么", "PPT 大纲"),
    ("刚才开会的内容帮我记下来重点", "会议纪要"),
    ("我们上午讨论的那些事，帮我出个记录", "会议纪要"),
    ("把会上大家说的整理成纪要", "会议纪要"),
    ("这场会谁说了什么，帮我归置一下", "会议纪要"),
    ("这张手绘的摊位草图，帮我出个规整的平面图", "手绘图纸重绘"),
    ("我画的草图能变成正规图纸吗", "手绘图纸重绘"),
    ("把手绘布局图重画成清晰版", "手绘图纸重绘"),
]

NEG = [
    "这个需求你直接做，做完告诉我",
    "今天天气怎么样",
    "你好",
    "我电脑上那个文件在哪",
    "正常了",
    "可以",
    "帮我查一下北京到上海的高铁",
    "这张照片帮我抠掉背景",
    "给我画一只猫",
    "解释一下什么是向量数据库",
    "刚才那个方案还有问题吗",
    "嗯，就这样",
    "把这个 PDF 读一下",
    "帮我把这几张图拼起来",
    "现在几点了",
    "谢谢",
]

print("=" * 70)
print("1. 正例（不点名，换个说法）—— 要求：命中且正确")
hit = correct = inject = 0
for text, want in POS:
    r = R.route_skills(text)
    names = [h["name"] for h in r["hit"]]
    lv = r["hit"][0]["level"] if r["hit"] else "-"
    ok = bool(names) and names[0] == want
    if names:
        hit += 1
    if ok:
        correct += 1
    if lv == "inject":
        inject += 1
    flag = "[OK]" if ok else ("[WARN]" if names else "[MISS]")
    print("  %s %-38s → %-10s %s" % (flag, text, names[0] if names else "（无）", lv))
print("  命中率 %d/%d  正确率 %d/%d  强注入 %d" % (hit, len(POS), correct, len(POS), inject))
check(correct >= int(len(POS) * 0.85), "正例正确率 >=85%%（实得 %d/%d）" % (correct, len(POS)))

print("=" * 70)
print("2. 负例 —— 要求：不误触发强注入")
bad_inject = 0
for text in NEG:
    r = R.route_skills(text)
    lv = r["hit"][0]["level"] if r["hit"] else "-"
    if lv == "inject":
        bad_inject += 1
    print("  %-38s → %-10s %s" % (text, (r["hit"][0]["name"] if r["hit"] else "（无）"), lv))
print("  误强注入 %d/%d" % (bad_inject, len(NEG)))
check(bad_inject <= 1, "负例误强注入 <=1（实得 %d）" % bad_inject)

print("=" * 70)
print("3. 极短应答短路")
for t in ("你好", "可以", "正常了", "谢谢", "嗯，就这样", "继续"):
    r = R.route_skills(t)
    print("  %-8s trivial=%s hits=%d" % (t, r["trivial"], len(r["hit"])))
    check(r["trivial"] and not r["hit"], "「%s」不路由" % t)

print("=" * 70)
print("4. 用户点名 → 必须 inject")
for t, want in (("用代码审查技能看看这个文件", "代码审查"),
                ("帮我出个会议纪要", "会议纪要"),
                ("按写周报那套来", "写周报")):
    r = R.route_skills(t)
    names = [h["name"] for h in r["hit"]]
    lv = r["hit"][0]["level"] if r["hit"] else "-"
    print("  %-28s → %s %s" % (t, names, lv))
    check(want in names and lv == "inject", "「%s」点名命中 %s 且 inject" % (t, want))

print("=" * 70)
print("5. 渲染成注入文本")
ctx, meta = R.build_skill_ctx("帮我把这周干的事整理一下，给领导看看")
print("  长度 %d 字，命中 %s" % (len(ctx), [(h["name"], h["level"]) for h in meta["hit"]]))
check(len(ctx) > 100 and "写周报" in ctx, "高置信时注入技能正文")
ctx2, meta2 = R.build_skill_ctx("你好")
check(ctx2 == "", "闲聊不注入任何内容")

print("=" * 70)
print("6. 知识库召回（临时库，不动真实数据）")
tmp = tempfile.mkdtemp(prefix="kb_test_")
DOCS = {
    "产品手册/规格.md": "# 设备规格\n\n额定功率 2200 瓦，水箱容量 1.8 升，连续工作 40 分钟后需冷却 10 分钟。",
    "产品手册/保养.md": "# 日常保养\n\n每使用 20 小时清理一次滤网，滤网可用温水冲洗，晾干后再装回。",
    "流程/报销.md": "# 报销流程\n\n差旅费需在返回后 7 个工作日内提交，附发票原件与行程单，超过 2000 元需部门经理审批。",
    "流程/请假.md": "# 请假制度\n\n事假需提前 3 天申请，病假需提供医院证明，年假按入职年限计算，满一年 5 天。",
    "技术/部署.md": "# 部署说明\n\n生产环境使用蓝绿部署，切换前先在预发环境跑完整回归，回滚窗口 30 分钟。",
    "技术/监控.md": "# 监控指标\n\n核心接口 P99 延迟需低于 300 毫秒，错误率超过 1% 触发告警，告警推送到值班群。",
    "合同/付款.md": "# 付款条款\n\n签订后支付 30% 预付款，验收通过后支付 60%，质保期满支付 10% 尾款。",
    "合同/违约.md": "# 违约责任\n\n逾期交付每日按合同总额的千分之三支付违约金，累计不超过合同总额的 20%。",
}
for rel, txt in DOCS.items():
    p = os.path.join(tmp, rel.replace("/", os.sep))
    os.makedirs(os.path.dirname(p), exist_ok=True)
    with open(p, "w", encoding="utf-8") as f:
        f.write(txt)

_orig = (kb.KB_DIR, kb.INDEX_FILE, kb._INDEX_META, kb._INDEX_VEC)
kb.KB_DIR = tmp
kb.INDEX_FILE = os.path.join(tmp, "_index.json")
kb._INDEX_META = os.path.join(tmp, "_vec_meta.json")
kb._INDEX_VEC = os.path.join(tmp, "_vec.npy")
try:
    st = kb.reindex(force=True)
    print("  临时索引：%s" % st)
    check(st.get("chunks", 0) >= 8, "临时库建索引成功（%s 块）" % st.get("chunks"))
    RECALL = [
        ("机器功率多大", "规格"),
        ("滤网怎么洗", "保养"),
        ("出差花的钱怎么报", "报销"),
        ("请假的规矩是什么", "请假"),
        ("上线之前要走哪些步骤", "部署"),
        ("接口慢了会报警吗", "监控"),
        ("尾款什么时候给", "付款"),
        ("晚交货要赔多少钱", "违约"),
        ("这个设备多少瓦", "规格"),
        ("预付款比例", "付款"),
    ]
    ok = 0
    for q, want in RECALL:
        hits = kb.search(q, 4) or []
        docs = [h.get("rel", "") for h in hits]
        got = any(want in d for d in docs)
        if got:
            ok += 1
        print("  %s %-24s -> %s" % ("[OK]" if got else "[MISS]", q, docs[:2]))
    print("  召回 %d/%d" % (ok, len(RECALL)))
    check(ok >= int(len(RECALL) * 0.8), "知识库改写说法召回 >=80%%（实得 %d/%d）" % (ok, len(RECALL)))

    # 指代消解：原句「这个再改改」单独查不到，拼上上文才查得到
    q_plain = R.kb_query("这个再改改")
    q_ctx = R.kb_query("这个再改改", "滤网怎么洗")
    n1 = len(kb.search(q_plain, 4) or [])
    n2 = len(kb.search(q_ctx, 4) or [])
    print("  指代：单句命中 %d 条 → 拼上文 %d 条（query=%r）" % (n1, n2, q_ctx))
    check(n2 > 0 and "滤网" in q_ctx, "短指代能拼上文做检索")
finally:
    kb.KB_DIR, kb.INDEX_FILE, kb._INDEX_META, kb._INDEX_VEC = _orig
    try:
        kb.reindex(force=True)      # 恢复真实库索引
    except Exception:
        pass
    shutil.rmtree(tmp, ignore_errors=True)

print("=" * 70)
print("7. 性能（不能拖慢首字）")
t0 = time.time()
for _ in range(5):
    R.route_skills("帮我看看这段代码有没有问题")
ms = (time.time() - t0) / 5 * 1000
print("  单次路由平均 %.0f ms（含查询向量化，画像已缓存）" % ms)
check(ms < 400, "单次路由 <400ms（实得 %.0fms）" % ms)

print("=" * 70)
if FAIL:
    print("未通过 %d 项：" % len(FAIL))
    for f in FAIL:
        print("  - " + f)
    sys.exit(1)
print("全部通过")
