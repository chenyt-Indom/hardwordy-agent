# -*- coding: utf-8 -*-
"""协同机制 v3 回归测试（2026-12-25）

覆盖 7 项改造（用户要求 · 省钱版 / 效率版）：
  ① auto_leads 默认不自动加中层领导（须显式 auto_leads=True，且 eco 模式下强制关）
  ② 同 role（规范化后相同）且互不依赖的 specs 被合并成一条
  ③ 质检不过关时的【问题清单】完整（problem + fix 都进上级研判 prompt；研判可亲自操刀 / 打回）
  ④ 子智能体共享上下文被收紧：history_msgs(limit=3, per=300)
  ⑤ _SUB_MAX_ROUNDS >= 80（不被 40 轮截断）
  ⑥ evolve_budget.check_collab_budget() 存在且返回 dict 带 ok
  ⑦ hwa_bench 跑分会话不往协作室写消息（不刷房间）

运行：python backend/_feature_tests/test_collab_v3_20261225.py
（退出码 0 = 全过，1 = 有失败）
"""
import ast
import inspect
import os
import shutil
import sys
import tempfile
import textwrap

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(os.path.dirname(HERE))
if ROOT not in sys.path:
    sys.path.insert(0, ROOT)

from backend import subagent, collab_room, evolve_budget  # noqa: E402

_P = 0
_F = 0
_FAILS = []


def ck(name, cond, detail=""):
    global _P, _F
    if cond:
        _P += 1
        print("  [PASS] %s" % name)
    else:
        _F += 1
        _FAILS.append("%s | %s" % (name, detail))
        print("  [FAIL] %s  %s" % (name, detail))


# ---------------------------------------------------------------- ①
def t_auto_leads():
    print("\n① auto_leads 默认不自动加中层领导")
    src = inspect.getsource(subagent._run_impl)
    cond_lines = [l.strip() for l in src.splitlines()
                  if "auto_leads" in l and "is True" in l]
    ck("① 建组条件要求 auto_leads 显式为 True", len(cond_lines) >= 1, str(cond_lines[:2]))
    ck("① 建组条件同时要求「不是省钱版」",
       bool(cond_lines) and "not collab_eco_mode()" in cond_lines[0], str(cond_lines[:1]))
    ck("① 没有「默认打开」的反向写法（auto_leads != False / is not False）",
       ('auto_leads") != False' not in src) and ('auto_leads") is not False' not in src))
    ck("① 源码注释明确「默认不再自动收编中层领导」", "默认不再自动收编中层领导" in src)

    # collab_eco_mode 读 config.collab_mode（每次现读 → 前端切换立即生效）
    from backend import config as _cfg
    orig = _cfg.load_config
    try:
        _cfg.load_config = lambda: {"collab_mode": "eco"}
        ck("① collab_mode=eco → collab_eco_mode() 为 True", subagent.collab_eco_mode() is True)
        _cfg.load_config = lambda: {"collab_mode": "full"}
        ck("① collab_mode=full → collab_eco_mode() 为 False", subagent.collab_eco_mode() is False)
    finally:
        _cfg.load_config = orig


# ---------------------------------------------------------------- ②
def _extract_dedupe():
    """_dedupe_specs 是 spawn_subagents 里的局部函数 → 用 AST 原样抠出来单测。"""
    src = textwrap.dedent(inspect.getsource(subagent._run_impl))
    tree = ast.parse(src)
    fn = None
    for node in ast.walk(tree):
        if isinstance(node, ast.FunctionDef) and node.name == "_dedupe_specs":
            fn = node
            break
    assert fn is not None, "spawn_subagents 里没找到 _dedupe_specs"
    mod = ast.Module(body=[fn], type_ignores=[])
    ast.fix_missing_locations(mod)
    ns = {"clip_text": subagent.clip_text, "logger": subagent.logger}
    exec(compile(mod, "<_dedupe_specs>", "exec"), ns)  # noqa: S102
    return ns["_dedupe_specs"]


def t_dedupe():
    print("\n② 同 role 的 specs 被合并")
    try:
        dedupe = _extract_dedupe()
    except Exception as e:  # noqa: BLE001
        ck("② 能抠出 _dedupe_specs 局部函数", False, repr(e))
        return

    # 2a. 同 role（含空格 / 全角括号差异）→ 合并成 1 条
    specs = [
        {"name": "甲", "role": "研究员", "task": "查 A 数据", "deliverable": "A 表"},
        {"name": "乙", "role": " 研究员 ", "task": "查 B 数据", "deliverable": "B 表"},
    ]
    out, n = dedupe(specs)
    ck("② 同 role 两条 → 合并成 1 条", len(out) == 1 and n == 1, "len=%d n=%s" % (len(out), n))
    if out:
        ck("② task 用换行拼接两条", "查 A 数据" in out[0]["task"] and "查 B 数据" in out[0]["task"],
           repr(out[0].get("task")))
        ck("② deliverable 合并（；连接）",
           "A 表" in out[0]["deliverable"] and "B 表" in out[0]["deliverable"],
           repr(out[0].get("deliverable")))
        ck("② name 保留第一条", out[0].get("name") == "甲", repr(out[0].get("name")))

    # 2b. 全角/半角括号归一化后也合并
    out2, n2 = dedupe([
        {"name": "a", "role": "审校员（中文）", "task": "t1"},
        {"name": "b", "role": "审校员(中文)", "task": "t2"},
    ])
    ck("② 全角/半角括号归一化后同 role 也合并", len(out2) == 1 and n2 == 1,
       "len=%d n=%s" % (len(out2), n2))

    # 2c. 不同 role 不合并
    out3, n3 = dedupe([
        {"name": "a", "role": "研究员", "task": "t1"},
        {"name": "b", "role": "排版员", "task": "t2"},
    ])
    ck("② 不同 role 不合并", len(out3) == 2 and n3 == 0, "len=%d n=%s" % (len(out3), n3))

    # 2d. 有依赖的不合并；且被合并者的名字在 deps 里被改指到基准
    out4, n4 = dedupe([
        {"name": "甲", "role": "研究员", "task": "t1"},
        {"name": "乙", "role": "研究员", "task": "t2"},
        {"name": "丙", "role": "排版员", "task": "t3", "deps": ["乙"]},
    ])
    ck("② 有依赖的 spec 不参与合并", len(out4) == 2 and n4 == 1,
       "len=%d n=%s" % (len(out4), n4))
    dep_spec = [s for s in out4 if s.get("name") == "丙"]
    ck("② 被合并者名字在 deps 里改指到基准（乙→甲）",
       bool(dep_spec) and dep_spec[0].get("deps") == ["甲"],
       repr(dep_spec[0].get("deps") if dep_spec else None))


# ---------------------------------------------------------------- ③
def t_review_issues():
    print("\n③ review 不过关时问题清单完整 + 可亲自操刀 / 打回")
    ck("③ 研判 system 里写明可「亲自操刀」且不必再激活中层领导",
       "ACTION: self_fix" in subagent._TRIAGE_SYS and "不必再激活中层领导" in subagent._TRIAGE_SYS)

    orig = subagent._llm_full
    prompts = []

    def _fake(sys_p, user_p, **kw):
        prompts.append(user_p)
        return "ACTION: self_fix\n" + ("改好的正文。" * 30)

    subagent._llm_full = _fake
    try:
        iss = [
            {"who": "k1", "problem": "第 2 段数据与来源不符", "fix": "改成 2025 年口径"},
            {"who": "k1", "problem": "缺少结论段", "fix": "补 3 句结论"},
            {"who": "k1", "problem": "标题层级乱", "fix": ""},
        ]
        hit_issues = {"k1": [dict(x) for x in iss]}
        results = {"k1": {"answer": "原文内容。" * 40}}  # 240 字 ≥120
        room_msgs, coord_msgs = [], []
        left = subagent._leader_triage(
            {"k1"}, hit_issues, results, {"k1": {"name": "撰写员"}}, "主智能体",
            lambda *a, **k: room_msgs.append(a),
            lambda *a, **k: coord_msgs.append(a))
        p = prompts[0] if prompts else ""
        ck("③ 研判 prompt 带【问题清单】", "【问题清单】" in p, p[:120])
        for x in iss:
            ck("③ 问题进了清单：%s" % x["problem"], x["problem"] in p)
        ck("③ fix 建议进了清单", "→ 建议：改成 2025 年口径" in p and "→ 建议：补 3 句结论" in p)
        ck("③ 无 fix 的问题不硬塞「→ 建议」", "→ 建议：\n" not in p and "→ 建议：\n" not in p)

        # self_fix：小改成功 → 不打回，答案被上级改好，协调室留痕
        ck("③ self_fix 成功 → 不打回（left 为空）", left == [], repr(left))
        ck("③ self_fix 成功 → 答案被替换为上级改好的内容",
           str(results["k1"].get("answer", "")).startswith("改好的正文。"))
        ck("③ self_fix 成功 → 标 leader_fixed=True", results["k1"].get("leader_fixed") is True)
        ck("③ self_fix 成功 → 协作室有「上级亲自操刀」记录",
           any("亲自操刀" in str(a) for a in room_msgs), repr(room_msgs[:1]))

        # rework：救不回来 → 进 left，并把上级具体要求补进问题清单
        prompts.clear()

        def _fake2(sys_p, user_p, **kw):
            prompts.append(user_p)
            return "ACTION: rework\n把第 2 段数据改对\n补上结论段"

        subagent._llm_full = _fake2
        hit_issues2 = {"k2": [dict(x) for x in iss]}
        results2 = {"k2": {"answer": "原文内容。" * 40}}
        left2 = subagent._leader_triage(
            {"k2"}, hit_issues2, results2, {"k2": {"name": "撰写员"}}, "主智能体",
            lambda *a, **k: None, lambda *a, **k: None)
        ck("③ rework → 打回（left 含 k2）", left2 == ["k2"], repr(left2))
        tail = (hit_issues2["k2"] or [])[-1] if hit_issues2["k2"] else {}
        ck("③ rework → 上级具体要求写入问题清单（fix）",
           "把第 2 段数据改对" in str(tail.get("fix")) and "打回" in str(tail.get("problem")),
           repr(tail))

        # 内容过短（<120 字）→ 没法研判，直接打回
        short_res = {"k3": {"answer": "太短"}}
        left3 = subagent._leader_triage(
            {"k3"}, {"k3": []}, short_res, {"k3": {"name": "撰写员"}}, "主智能体",
            lambda *a, **k: None, lambda *a, **k: None)
        ck("③ 内容过短 → 直接打回（不浪费一次研判）", left3 == ["k3"], repr(left3))
    finally:
        subagent._llm_full = orig


# ---------------------------------------------------------------- ④
def t_history():
    print("\n④ 子智能体共享上下文 ≤3 条 × 300 字")
    hist = []
    for i in range(20):
        hist.append({"role": "user" if i % 2 == 0 else "assistant", "content": ("长" * 1000) + str(i)})
    msgs = subagent.history_msgs(hist, limit=3, per=300)
    ck("④ limit=3 生效（最多 3 条）", len(msgs) <= 3, "len=%d" % len(msgs))
    ck("④ 每条 content ≤ 300 字",
       all(len(str(m.get("content") or "")) <= 300 for m in msgs),
       str([len(str(m.get("content") or "")) for m in msgs]))
    ck("④ 返回的是 user/assistant 纯文本消息",
       all(m.get("role") in ("user", "assistant") for m in msgs))
    src = inspect.getsource(subagent._run_impl)
    ck("④ spawn 流程里用 history_msgs(ctx.get(\"history\"), limit=3, per=300)",
       'history_msgs(ctx.get("history"), limit=3, per=300)' in src)


# ---------------------------------------------------------------- ⑤
def t_max_rounds():
    print("\n⑤ _SUB_MAX_ROUNDS ≥ 80")
    ck("⑤ _SUB_MAX_ROUNDS ≥ 80", int(subagent._SUB_MAX_ROUNDS) >= 80,
       "=%s" % getattr(subagent, "_SUB_MAX_ROUNDS", None))
    src = inspect.getsource(subagent)
    ck("⑤ 默认值取自 80（不是 40）", "or 80" in src or "= 80" in src)


# ---------------------------------------------------------------- ⑥
def t_budget():
    print("\n⑥ evolve_budget.check_collab_budget()")
    fn = getattr(evolve_budget, "check_collab_budget", None)
    ck("⑥ 存在 check_collab_budget", callable(fn))
    if not callable(fn):
        return
    r = fn()
    ck("⑥ 返回 dict", isinstance(r, dict), type(r).__name__)
    ck("⑥ dict 带 ok 字段（bool）", isinstance(r, dict) and isinstance(r.get("ok"), bool),
       repr(r)[:200])


# ---------------------------------------------------------------- ⑦
def t_bench_room():
    print("\n⑦ hwa_bench 会话不写协作室")
    tmpd = tempfile.mkdtemp(prefix="collab_room_v3_")
    tmpf = os.path.join(tmpd, "room.jsonl")
    orig_path = collab_room.room_path
    orig_bench = getattr(collab_room, "_BENCH_ON", False)
    try:
        collab_room.room_path = lambda: tmpf
        collab_room._BENCH_ON = False
        r1 = collab_room.post("hwa_bench_20261225", "评测", "bench 消息", kind="msg")
        ck("⑦ hwa_bench 会话 post 被拦（返回空 / falsy）", not r1, repr(r1))
        ck("⑦ 没有往房间文件写入",
           (not os.path.exists(tmpf)) or os.path.getsize(tmpf) == 0,
           "size=%s" % (os.path.getsize(tmpf) if os.path.exists(tmpf) else "no-file"))
        r2 = collab_room.post("普通同事", "协调", "正常消息", kind="msg")
        ck("⑦ 正常会话仍可写入房间", os.path.exists(tmpf) and os.path.getsize(tmpf) > 0, repr(r2))
    finally:
        collab_room.room_path = orig_path
        collab_room._BENCH_ON = orig_bench
        shutil.rmtree(tmpd, ignore_errors=True)


def main():
    global _F
    print("=" * 64)
    print("协同机制 v3 回归测试（test_collab_v3_20261225.py）")
    print("=" * 64)
    for t in (t_auto_leads, t_dedupe, t_review_issues, t_history,
              t_max_rounds, t_budget, t_bench_room):
        try:
            t()
        except Exception as e:  # noqa: BLE001
            import traceback
            _F += 1
            _FAILS.append("%s 抛异常 | %r" % (t.__name__, e))
            print("  [FAIL] %s 抛异常：%r" % (t.__name__, e))
            traceback.print_exc()
    print("\n" + "=" * 64)
    print("通过 %d / 失败 %d" % (_P, _F))
    if _FAILS:
        print("失败清单：")
        for x in _FAILS:
            print("  - " + x)
    return 1 if _F else 0


if __name__ == "__main__":
    sys.exit(main())
