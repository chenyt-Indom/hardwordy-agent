# -*- coding: utf-8 -*-
"""回归测试：并行子智能体调度（2026-12-19 用户要求）

覆盖：
  · spawn_subagents 已在工具 schema 里
  · tasks 为空 / 没有 DeepSeek Key → 给出明确提示（不崩）
  · 并行跑 N 个子智能体（假模型，不联网）：结论汇总、ui 事件、工具白名单
  · 子智能体不许用 spawn_subagents / ask_user
  · 子智能体失败 → 记进账本（red_count）且不抛异常
  · record_subagents 落盘 tasks.jsonl（用临时目录，不污染真实数据）
"""
import json
import os
import sys
import tempfile

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__)))))

from backend import subagent, tools, sandbox_ledger  # noqa: E402
from backend import deepseek_client as ds  # noqa: E402

# 测试一律写临时目录 / 不写真实 RSI 账本（否则每跑一次测试都往账本里塞假数据）
_TMP = tempfile.mkdtemp()
sandbox_ledger._data_dir = lambda: _TMP
from backend import collab_room as _cr_t  # noqa: E402
_cr_t._data_dir = lambda: _TMP      # 协作室也写临时目录（2026-12-20：原来没隔离，会污染真实在岗名单/协作室）
from backend import self_iterate as _si, lessonloop as _ll  # noqa: E402
_si._actlog = lambda e: None
_ll.record = lambda *a, **k: {"ok": True}


def test_schema_present():
    sch = tools.make_schemas(True, True, True)
    names = {(s.get("function") or {}).get("name") for s in sch}
    assert "spawn_subagents" in names, "spawn_subagents 没进工具 schema"


def test_empty_tasks():
    r = subagent.run({"tasks": []}, {}, [])
    assert "tasks" in r, r


def test_no_key():
    r = subagent.run({"tasks": [{"task": "x"}]}, {"ds_key": ""}, [])
    assert "Key" in r, r


def test_sub_tool_schemas_filter():
    sch = subagent.sub_tool_schemas([{"task": "查一下资料"}])
    names = {(s.get("function") or {}).get("name") for s in sch}
    assert "spawn_subagents" not in names, "子智能体不该再拿到 spawn_subagents（禁止嵌套）"
    # ★ 2026-12-25（用户要求）：沙箱里的子智能体缺信息时也能问老板 —— ask_user 放开了，
    #   走主通道弹「询问卡片」（主界面 + 协作室都看得到），不再是「直接回空」。
    assert "ask_user" in names, "子智能体应该能调 ask_user（走主通道弹询问卡片）"


def test_parallel_fake():
    orig = ds.chat_stream_with_tools
    seen_models = []

    def fake(messages, model, api_key, tool_sch, tool_executor, **kw):
        seen_models.append(model)
        # 子智能体 A/B 都先调 get_time；B 有白名单，越权调 web_search 应被拒
        yield ("tool_start", "get_time")
        out = tool_executor("get_time", {})
        yield ("tool_result", ("get_time", True, str(out)[:40]))
        if "白名单测试" in str(messages[-1].get("content")):
            bad = tool_executor("web_search", {"query": "x"})
            yield ("tool_result", ("web_search", True, str(bad)[:80]))
            yield ("content", "越权返回：" + str(bad)[:60])
            return
        yield ("content", "结论：完成 " + str(kw.get("system_prompt", ""))[:10])

    ds.chat_stream_with_tools = fake
    try:
        evs = []
        ctx = {"ds_key": "sk-test-not-real",
               "history": [{"role": "user", "content": "帮我查两件事"}],
               "emit_ui": evs.append, "subagent_board": {}}
        r = subagent.run({"tasks": [
            {"name": "甲", "task": "查第一件事"},
            {"name": "乙", "task": "白名单测试：查第二件事", "tools": ["get_time"]},
        ]}, ctx, [])
    finally:
        ds.chat_stream_with_tools = orig

    assert "并行子智能体结果" in r and "共 2 个" in r, r[:200]
    assert "甲" in r and "乙" in r
    # 2 个子智能体 + 1 次质量监督员审核（2026-12-20 协同升级后默认带审核）
    assert len(seen_models) >= 2, seen_models
    subs = [e for e in evs if isinstance(e, dict) and e.get("type") == "subagent"]
    states = [e.get("state") for e in subs]
    assert "start" in states and "done" in states, states
    assert any(e.get("name") == "甲" for e in subs)
    # 白名单越权：结果里应出现拒绝提示
    assert "不在这个子任务允许的工具清单里" in r, r


def test_failure_recorded():
    orig = ds.chat_stream_with_tools

    def boom(messages, model, api_key, tool_sch, tool_executor, **kw):
        yield ("note", "准备失败")
        raise RuntimeError("模拟云端失败")

    ds.chat_stream_with_tools = boom
    try:
        evs = []
        ctx = {"ds_key": "sk-test-not-real", "history": [], "emit_ui": evs.append,
               "subagent_board": {}}
        r = subagent.run({"tasks": [{"name": "丙", "task": "会失败的任务"},
                                   {"name": "丁", "task": "也会失败的任务"}]}, ctx, [])
    finally:
        ds.chat_stream_with_tools = orig
    assert "失败" in r, r
    errs = [e for e in evs if isinstance(e, dict) and e.get("state") == "error"]
    assert any(e.get("name") == "丙" for e in errs), evs


def test_record_subagents_ledger():
    from backend import self_iterate, lessonloop
    tmp = tempfile.mkdtemp()
    orig_dir = sandbox_ledger._data_dir
    orig_act = self_iterate._actlog
    orig_les = lessonloop.record
    sandbox_ledger._data_dir = lambda: tmp
    self_iterate._actlog = lambda e: None
    lessonloop.record = lambda *a, **k: {"ok": True}
    try:
        r = sandbox_ledger.record_subagents({
            "prompt": "并行子智能体 × 2：甲；乙",
            "duration_ms": 1234,
            "subagents": [
                {"id": "a", "name": "甲", "state": "done", "task": "t1",
                 "answer": "结论1", "error": "", "tools": ["get_time"], "ms": 100},
                {"id": "b", "name": "乙", "state": "error", "task": "t2",
                 "answer": "", "error": "boom", "tools": [], "ms": 200},
            ],
        })
        assert r.get("ok"), r
        assert r.get("red") == 1, r
        rows = sandbox_ledger.recent_tasks(5)
        assert rows and rows[0].get("kind") == "subagent", rows[:1]
        assert rows[0]["red_count"] == 1
        assert rows[0]["red_steps"][0]["label"] == "乙"
        p = os.path.join(tmp, "sandbox", "tasks.jsonl")
        assert os.path.isfile(p)
        with open(p, "r", encoding="utf-8") as f:
            o = json.loads(f.readline())
        assert len(o.get("subagents") or []) == 2
    finally:
        sandbox_ledger._data_dir = orig_dir
        self_iterate._actlog = orig_act
        lessonloop.record = orig_les


if __name__ == "__main__":
    fns = [v for k, v in sorted(globals().items()) if k.startswith("test_")]
    ok = 0
    for fn in fns:
        try:
            fn()
            print("PASS", fn.__name__)
            ok += 1
        except Exception as e:  # noqa: BLE001
            import traceback
            print("FAIL", fn.__name__, "->", e)
            traceback.print_exc()
    print("RESULT %d/%d passed" % (ok, len(fns)))
    sys.exit(0 if ok == len(fns) else 1)
