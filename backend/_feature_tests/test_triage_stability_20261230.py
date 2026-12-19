# -*- coding: utf-8 -*-
"""回归测试：子智能体「分诊派活」要稳定且合理（2026-12-30 用户要求）

背景（用户原话）：
  「子智能体调用不稳定啊，我需要每次任务开始之前都思考是否分配子智能体，尽量调用协同智能体」
  「还要反复多次详细验证，确保调用稳定且合理」

覆盖：
  A. 分诊判定 _triage_wanted 的**真假矩阵**（该派的必须认出来，闲聊/单问不能误判）
  B. 两条通道的兜底链路：本地 /api/chat（_triage_nudge_done）与 DeepSeek（_ds_guard_factory）
  C. 修掉的那个真 bug：office 兜底（快去生成文件）会把「分诊兜底」的机会吃光
     —— 现在 guard 按 kind 记账、deepseek_client 允许最多 3 次兜底
  D. 系统提示 + spawn_subagents 工具说明里写着「先分诊、说派就得真派」
  E. 稳定性：同一批输入连跑 5 遍，结论必须完全一致

用法：py -3 backend/_feature_tests/test_triage_stability_20261230.py
"""
import os
import sys
import time

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(os.path.dirname(HERE))
if ROOT not in sys.path:
    sys.path.insert(0, ROOT)


def _read(rel):
    with open(os.path.join(ROOT, rel), "r", encoding="utf-8") as f:
        return f.read()


def _p(*a):
    txt = " ".join(str(x) for x in a)
    try:
        print(txt)
    except UnicodeEncodeError:
        print(txt.encode("gbk", "replace").decode("gbk", "replace"))


# ── A. 分诊判定矩阵 ────────────────────────────────────────────────
# (原话, 期望要不要提醒分诊)
SHOULD_DISPATCH = [
    "元旦假期我要去洛阳，帮我安排三天行程",
    "我元旦假期打算去一趟厦门，12月31日晚上从广州民航职业技术学院花都校区出发，帮我规划一下",
    "我下周三要去上海出差，帮我规划一下路线和住宿",
    "周末想带孩子去珠海长隆玩，帮我安排一下",
    "我需要一份三天两晚的旅游行程",
    "帮我做一份PPT，介绍我们学校",
    "帮我做一份厦门三天行程的Word文档",
    "帮我做一张月度销售报表的Excel",
    "帮我写一个贪吃蛇游戏的网页版代码",
    "帮我写一份简历，顺便准备一下面试问题",
    "帮我做一份活动策划，并且列出预算",
    "帮我做个PPT，讲讲什么是碳中和",
    "调研一下国内新能源汽车市场，然后写份报告",
    "帮我把这份材料整理成周报，还要加上下周计划",
    "帮我设计一个记录每天开销的记账小程序",
    "帮我对比一下这三款手机的参数，再推荐一个",
    "帮我写个爬虫抓取商品价格",
    "帮我做一份竞品分析，同时给出定价建议",
    "帮我写一篇关于城市绿化的演讲稿",
    "帮我做个数据看板，把上个月的销售数据整理出来",
]

SHOULD_NOT_DISPATCH = [
    "你好，在吗",
    "谢谢，辛苦了",
    "哈哈哈哈哈",
    "好的，我明白了",
    "在吗",
    "今天天气怎么样",
    "明天会下雨吗",
    "现在几点了",
    "1+1等于几",
    "帮我算一下 128 乘 36",
    "什么是向量数据库",
    "为什么天空是蓝色的",
    "这个字怎么读",
    "把上面那段话改短一点",
    "帮我翻译这句话：今天天气不错",
    "帮我把这句话翻译成英文",
    "帮我查一下明天的天气",
    "帮我分析一下这段话",
    "你觉得这个方案怎么样",
    "帮我记住我明天要去医院",
]


def test_triage_matrix():
    from backend import main as _main
    bad = []
    for t in SHOULD_DISPATCH:
        if _main._triage_wanted(t) is not True:
            bad.append(("该派却没认出来", t))
    for t in SHOULD_NOT_DISPATCH:
        if _main._triage_wanted(t) is not False:
            bad.append(("闲聊/单问被误判成要派", t))
    assert not bad, "分诊判定错 %d 条：%s" % (len(bad), bad)


def test_triage_matrix_is_deterministic():
    """同一批输入连跑 5 遍，结论必须一字不差（判定里不能有任何随机/时间因素）。"""
    from backend import main as _main
    t0 = time.time()
    runs = []
    for _ in range(5):
        runs.append(tuple(_main._triage_wanted(x) for x in SHOULD_DISPATCH + SHOULD_NOT_DISPATCH))
    assert len(set(runs)) == 1, "同一批输入 5 次跑出不同结论 → 判定不稳定"
    assert time.time() - t0 < 1.0, "判定太慢（5 轮 > 1s）"


# ── B/C. 兜底链路 ──────────────────────────────────────────────────
def test_guard_office_does_not_eat_triage():
    """真 bug：office 兜底先触发 → 以前分诊兜底就永远轮不到。现在必须能连着放。"""
    from backend import main as _main
    g = _main._ds_guard_factory("帮我做一份厦门三天行程的Word文档")
    t1 = g(set(), "我写好了，内容如下……")
    assert t1 and "make_docx" in t1, "要 Word 却没生成文件时，应该先推它去生成（office 兜底）"
    t2 = g({"make_docx"}, "文档做好了，在这里")
    assert t2 and "spawn_subagents" in t2, "office 兜底之后，分诊兜底必须还能触发（以前被吃掉了）"
    t3 = g({"make_docx", "spawn_subagents"}, "已经派了子智能体")
    assert t3 is None, "派过子智能体就不该再推"


def test_guard_each_kind_once():
    from backend import main as _main
    g = _main._ds_guard_factory("元旦假期我要去洛阳，帮我安排三天行程")
    a = g({"web_search"}, "查完了")
    b = g({"web_search"}, "再查一遍")
    assert a and "spawn_subagents" in a, "第一次应该触发分诊兜底"
    assert b is None, "同一类兜底只放一次（否则会跟模型死磕）"
    # 派过就不推
    g2 = _main._ds_guard_factory("元旦假期我要去洛阳，帮我安排三天行程")
    assert g2({"spawn_subagents"}, "已派") is None


def test_guard_loop_terminates():
    """模拟「模型就是不派子智能体」的死磕场景：兜底最多放 2 次（office→分诊），必须收场。"""
    from backend import main as _main
    g = _main._ds_guard_factory("帮我做一份厦门三天行程的Word文档")
    used, tips = set(), []
    for _ in range(6):
        tip = g(set(used), "我做完了")
        if not tip:
            break
        tips.append(tip)
        # 模拟模型照做：第一轮去生成文件，第二轮去派子智能体
        if len(tips) == 1:
            used.add("make_docx")
        else:
            used.add("spawn_subagents")
    assert len(tips) == 2, "兜底次数不对：%d 次（应该是 office→分诊 共 2 次）" % len(tips)
    assert "make_docx" in tips[0] and "spawn_subagents" in tips[1]
    # 模型死活不照做（used 一直是空）→ 最多 office / file / triage 各 1 次，
    # 之后必须收场（<= guard_max=3），不会跟模型无限死磕
    g2 = _main._ds_guard_factory("帮我做一份厦门三天行程的Word文档")
    n = 0
    for _ in range(10):
        if g2(set(), "我还是不做"):
            n += 1
    assert 1 <= n <= 3, "兜底放了 %d 次（应 ≤3，和 guard_max 对齐）" % n
    assert g2(set(), "我还是不做") is None, "兜底用完后还在放 → 会无限死磕"


def test_deepseek_client_allows_multi_guard():
    s = _read("backend/deepseek_client.py")
    # ★ 2026-12-30：guard 现在有 5 类（office/img/file/triage/mention）→ 上限必须 ≥5
    assert "guard_used = 0" in s and "guard_max = 5" in s, "guard 还是「只放一次」的旧逻辑"
    assert "guard_used < guard_max" in s, "guard 判定没改成计数"
    assert "guard_used += 1" in s, "guard 用完没计数"
    assert "guard_used = True" not in s, "旧的布尔写法还在"


def test_both_channels_wired():
    s = _read("backend/main.py")
    # 本地通道
    assert "_triage_nudge_done" in s and "_TRIAGE_NUDGE" in s
    assert "and _triage_wanted(last_user)" in s, "本地通道没接分诊判定"
    # DeepSeek 通道
    assert "_ds_guard_factory(last_user)" in s
    assert "want_triage = _triage_wanted(last_user)" in s
    assert '"triage" not in given' in s, "分诊兜底没按 kind 记账"


def test_nudge_text_is_hard_requirement():
    from backend import main as _main
    t = _main._TRIAGE_NUDGE
    for k in ("必须", "spawn_subagents", "≥2", "depends_on", "shared", "send_to", "review.criteria"):
        assert k in t, "兜底话术缺关键要求：" + k
    assert "二选一" not in t


# ── D. 提示词 / 工具说明 ──────────────────────────────────────────
def test_prompt_and_schema_require_triage():
    from backend import main as _main
    from backend import tools
    prompt = _main._SystemPrompt.build("元旦假期我要去洛阳，帮我安排三天行程")
    if isinstance(prompt, dict):
        prompt = prompt.get("system") or prompt.get("text") or str(prompt)
    prompt = str(prompt)
    for k in ("任务分诊", "spawn_subagents", "动手前先写一行分诊结论", "每轮都要分诊一次"):
        assert k in prompt, "系统提示缺：" + k
    sch = tools.make_schemas(True, True, True)
    sp = [x for x in sch if (x.get("function") or {}).get("name") == "spawn_subagents"][0]
    desc = sp["function"]["description"]
    # ⚠️ 这里是**瘦身后**真正发给模型的说明（_clip_desc 只留硬约束句）——
    #    分诊要求必须扛得住裁剪，否则模型看到的工具说明里根本没有这条
    assert "任务分诊" in desc, "瘦身后工具说明里没有「任务分诊」"
    assert "分诊结论" in desc and "第一行" in desc, "瘦身后分诊结论那句被裁掉了"
    assert "不能只说不做" in desc, "瘦身后「说了就得真派」那句被裁掉了"


_CHECKS = [
    ("triage_matrix", test_triage_matrix),
    ("triage_matrix_is_deterministic", test_triage_matrix_is_deterministic),
    ("guard_office_does_not_eat_triage", test_guard_office_does_not_eat_triage),
    ("guard_each_kind_once", test_guard_each_kind_once),
    ("guard_loop_terminates", test_guard_loop_terminates),
    ("deepseek_client_allows_multi_guard", test_deepseek_client_allows_multi_guard),
    ("both_channels_wired", test_both_channels_wired),
    ("nudge_text_is_hard_requirement", test_nudge_text_is_hard_requirement),
    ("prompt_and_schema_require_triage", test_prompt_and_schema_require_triage),
]


def main():
    ok = bad = 0
    for name, fn in _CHECKS:
        try:
            fn()
            ok += 1
            _p("  PASS", name)
        except Exception as e:                              # noqa: BLE001
            bad += 1
            _p("  FAIL", name, "→", "%s: %s" % (type(e).__name__, e))
    _p("通过 %d / 失败 %d" % (ok, bad))
    return 0 if not bad else 1


if __name__ == "__main__":
    sys.exit(main())
