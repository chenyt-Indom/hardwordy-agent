# -*- coding: utf-8 -*-
"""回归测试：子智能体「协同班组」（2026-12-20 用户要求）

覆盖：
  · DAG 依赖：B depends_on A → B 必须等 A 结束才开始；互不依赖的并行
  · 定向传话 send_to：A 的结论进入 B 的收件箱（B 的 system_prompt 里能看到）
  · 角色 / 交付物：写进子智能体的 system_prompt
  · 质量监督员：不通过 → 打回给对应子智能体重做 → 复核通过
  · 失败重试 1 次
  · 循环依赖不死锁
  · 只有 1 个任务被拒
  · 事件里带 role / deps / send_to（前端画连线用）
"""
import os
import re
import sys
import tempfile
import time

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__)))))

from backend import subagent, sandbox_ledger  # noqa: E402
from backend import deepseek_client as ds  # noqa: E402
from backend import collab_room  # noqa: E402

_TMP = tempfile.mkdtemp()
sandbox_ledger._data_dir = lambda: _TMP
collab_room._data_dir = lambda: _TMP       # 测试别写进真实协作室
from backend import self_iterate as _si, lessonloop as _ll  # noqa: E402
_si._actlog = lambda e: None
_ll.record = lambda *a, **k: {"ok": True}


def _nm(sysp):
    m = re.search(r"子智能体「(.+?)」", sysp or "")
    return m.group(1) if m else "?"


def make_fake(calls, review_replies=None, fail_once=None, delay_names=None):
    """假云端模型：记录每次调用（子智能体 / 审核员），可控制延迟与失败。"""
    rq = list(review_replies or [])
    failed = set()
    delay_names = delay_names or {}

    def fake(messages, model, api_key, tool_sch, tool_executor, **kw):
        sysp = kw.get("system_prompt") or ""
        t0 = time.time()
        if sysp == subagent._REVIEW_SYS:
            calls.append({"kind": "review", "t0": t0, "t1": time.time()})
            yield ("content", rq.pop(0) if rq else '{"pass": true, "score": 9, "issues": []}')
            return
        nm = _nm(sysp)
        if fail_once and nm in fail_once and nm not in failed:
            failed.add(nm)
            raise RuntimeError("模拟云端抖动")
        if delay_names.get(nm):
            time.sleep(delay_names[nm])
        calls.append({"kind": "sub", "name": nm, "t0": t0, "t1": time.time(),
                      "sys": sysp, "msg": str(messages[-1].get("content") or "")})
        yield ("content", "结论-" + nm)

    return fake


def _ctx(evs):
    return {"ds_key": "sk-test-not-real", "history": [], "emit_ui": evs.append,
            "subagent_board": {}}


def test_dag_dep_and_send_to():
    calls = []
    orig = ds.chat_stream_with_tools
    ds.chat_stream_with_tools = make_fake(calls, delay_names={"甲": 0.35})
    try:
        evs = []
        r = subagent.run({
            "tasks": [
                {"name": "甲", "role": "研究员", "task": "查数据",
                 "deliverable": "3 条要点", "send_to": ["乙"]},
                {"name": "乙", "role": "撰稿人", "task": "写稿",
                 "deliverable": "一份 300 字文稿", "depends_on": ["甲"]},
            ],
            "shared": "行程 12-20 一日游",
            "review": False,
        }, _ctx(evs), [])
    finally:
        ds.chat_stream_with_tools = orig

    a = [c for c in calls if c.get("name") == "甲"][0]
    b = [c for c in calls if c.get("name") == "乙"][0]
    assert b["t0"] >= a["t1"] - 0.02, (a, b)            # 乙等甲结束才开工
    assert "结论-甲" in b["sys"], b["sys"][-400:]       # 定向传话进了乙的收件箱
    assert "研究员" in a["sys"] and "3 条要点" in a["sys"]
    assert "行程 12-20 一日游" in a["msg"]              # shared 附在任务里
    assert "并行子智能体结果" in r and "甲" in r and "乙" in r

    subs = [e for e in evs if isinstance(e, dict) and e.get("type") == "subagent"]
    jia = [e for e in subs if e.get("name") == "甲"]
    yi = [e for e in subs if e.get("name") == "乙"]
    assert jia and jia[0].get("role") == "研究员", jia[:1]
    assert yi and yi[0].get("deps") == ["甲"], yi[:1]
    assert jia[0].get("send_to") == ["乙"], jia[:1]


def test_review_rework():
    calls = []
    orig = ds.chat_stream_with_tools
    ds.chat_stream_with_tools = make_fake(calls, review_replies=[
        '{"pass": false, "score": 5, "issues": '
        '[{"who": "甲", "problem": "少了价格", "fix": "补上价格"}]}',
        '{"pass": true, "score": 9, "issues": []}',
    ])
    try:
        evs = []
        r = subagent.run({"tasks": [
            {"name": "甲", "task": "查价格"},
            {"name": "乙", "task": "查路线"},
        ], "review": {"max_rounds": 1}}, _ctx(evs), [])
    finally:
        ds.chat_stream_with_tools = orig

    jia = [c for c in calls if c.get("name") == "甲"]
    assert len(jia) == 2, jia                            # 被打回重做一次
    assert "质量监督员打回" in jia[1]["msg"]
    assert "少了价格" in jia[1]["msg"]
    rvs = [c for c in calls if c["kind"] == "review"]
    assert len(rvs) == 2, rvs
    assert "质量监督员审核" in r and "通过" in r
    assert "审核打回重做 1" in r


def test_review_pass_no_rework():
    calls = []
    orig = ds.chat_stream_with_tools
    ds.chat_stream_with_tools = make_fake(calls)
    try:
        evs = []
        subagent.run({"tasks": [
            {"name": "甲", "task": "查价格"},
            {"name": "乙", "task": "查路线"},
        ]}, _ctx(evs), [])
    finally:
        ds.chat_stream_with_tools = orig
    assert len([c for c in calls if c["kind"] == "review"]) == 1
    assert len([c for c in calls if c.get("name") == "甲"]) == 1


def test_retry_once():
    calls = []
    orig = ds.chat_stream_with_tools
    ds.chat_stream_with_tools = make_fake(calls, fail_once={"甲"})
    try:
        evs = []
        r = subagent.run({"tasks": [{"name": "甲", "task": "a"},
                                   {"name": "乙", "task": "b"}],
                          "review": False}, _ctx(evs), [])
    finally:
        ds.chat_stream_with_tools = orig
    assert "重试 1" in r, r[:300]
    assert "成功 2 / 失败 0" in r, r[:300]
    assert any(e.get("state") == "retry" for e in evs if isinstance(e, dict))


def test_cycle_no_deadlock():
    calls = []
    orig = ds.chat_stream_with_tools
    ds.chat_stream_with_tools = make_fake(calls)
    try:
        evs = []
        r = subagent.run({"tasks": [
            {"name": "甲", "task": "a", "depends_on": ["乙"]},
            {"name": "乙", "task": "b", "depends_on": ["甲"]},
        ], "review": False}, _ctx(evs), [])
    finally:
        ds.chat_stream_with_tools = orig
    assert "循环依赖" in r
    assert "成功 2 / 失败 0" in r


def test_review_rework_by_role():
    """审核员 who 填的是角色（「研究员」）而不是名字 → 也要能打回到对应子智能体。"""
    calls = []
    orig = ds.chat_stream_with_tools
    ds.chat_stream_with_tools = make_fake(calls, review_replies=[
        '{"pass": false, "score": 5, "issues": '
        '[{"who": "研究员", "problem": "x", "fix": "y"}]}',
        '{"pass": true, "score": 9, "issues": []}',
    ])
    try:
        evs = []
        subagent.run({"tasks": [
            {"name": "查景点", "role": "研究员", "task": "a"},
            {"name": "查交通", "role": "路线规划师", "task": "b"},
        ], "review": {"max_rounds": 1}}, _ctx(evs), [])
    finally:
        ds.chat_stream_with_tools = orig
    assert len([c for c in calls if c.get("name") == "查景点"]) == 2
    assert len([c for c in calls if c.get("name") == "查交通"]) == 1


def test_single_task_rejected():
    r = subagent.run({"tasks": [{"name": "甲", "task": "a"}]}, {"ds_key": "sk-x"}, [])
    assert "只给了 1 个子任务" in r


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
