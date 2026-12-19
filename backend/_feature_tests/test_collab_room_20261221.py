# -*- coding: utf-8 -*-
"""回归测试：协作室（群聊）+ 任务分诊（2026-12-21 用户要求）

覆盖：
  · triage：寒暄 / 单一事实 → 不派；成体系产出 / 长描述 → 建议派
  · post / recent / since 增量：群消息落盘、id 递增
  · on_user_task：写「老板」消息 + 分诊结论；15 秒内同一条不重复写
  · subagent.run 全流程：协作室里出现 派活 / 接到任务 / 交差 / 传话 / 审核 / 收尾
"""
import os
import re
import sys
import tempfile

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__)))))

from backend import collab_room, subagent, sandbox_ledger  # noqa: E402
from backend import deepseek_client as ds  # noqa: E402

_TMP = tempfile.mkdtemp()
collab_room._data_dir = lambda: _TMP
sandbox_ledger._data_dir = lambda: _TMP
from backend import self_iterate as _si, lessonloop as _ll  # noqa: E402
_si._actlog = lambda e: None
_ll.record = lambda *a, **k: {"ok": True}


def test_triage():
    assert collab_room.triage("你好")["need"] is False
    assert collab_room.triage("谢谢！")["need"] is False
    assert collab_room.triage("现在几点")["need"] is False
    r = collab_room.triage("写一份广州一日游的 Word 旅行计划，包含路线、预算和注意事项")
    assert r["need"] is True, r
    assert ("计划" in r["reason"]) or ("路线" in r["reason"]), r
    assert collab_room.triage("x" * 70)["need"] is True


def test_post_recent():
    a = collab_room.post("主智能体", "协调", "派活：2 个子任务", kind="plan")
    b = collab_room.post("研究员", "研究员", "接到任务：查资料", kind="task")
    assert b["id"] == a["id"] + 1, (a, b)
    items = collab_room.recent(limit=50)
    assert any(x["id"] == a["id"] for x in items)
    newer = collab_room.recent(limit=50, since=a["id"])
    assert newer and all(x["id"] > a["id"] for x in newer)
    assert any(x["id"] == b["id"] for x in newer)


def test_on_user_task():
    tr = collab_room.on_user_task("帮我写一份旅行计划，要有路线和预算")
    assert tr and tr["need"] is True
    items = collab_room.recent(limit=20)
    # ★ 2026-12-22：老板 → 主智能体思考（先想有没有关）→ 分诊 → 相关者收到
    kinds = [x["kind"] for x in items[-6:]]
    assert "think" in kinds and "triage" in kinds, kinds
    assert any(x["sender"] == "老板" for x in items[-6:])
    n0 = len(collab_room.recent(limit=500))
    collab_room.on_user_task("帮我写一份旅行计划，要有路线和预算")   # 15 秒内同一条：不重复写老板消息
    items2 = collab_room.recent(limit=500)
    bosses = [x for x in items2
              if x["sender"] == "老板" and x["text"] == "帮我写一份旅行计划，要有路线和预算"]
    assert len(bosses) == 1, bosses
    assert len(items2) - n0 <= 4, (n0, len(items2))    # 思考 / 分诊 / 收到（不刷屏）


def _nm(sysp):
    m = re.search(r"子智能体「(.+?)」", sysp or "")
    return m.group(1) if m else "?"


def make_fake():
    def fake(messages, model, api_key, tool_sch, tool_executor, **kw):
        sysp = kw.get("system_prompt") or ""
        if sysp == subagent._REVIEW_SYS:
            yield ("content", '{"pass": true, "score": 9, "issues": []}')
            return
        yield ("content", "结论-" + _nm(sysp))
    return fake


def test_subagent_writes_room():
    orig = ds.chat_stream_with_tools
    ds.chat_stream_with_tools = make_fake()
    try:
        evs = []
        subagent.run({"tasks": [
            {"name": "查资料", "role": "研究员", "task": "查景点", "send_to": ["写稿"]},
            {"name": "写稿", "role": "撰稿人", "task": "写文稿", "depends_on": ["查资料"]},
        ], "review": True, "shared": "广州一日游"},
            {"ds_key": "sk-test", "history": [], "emit_ui": evs.append, "subagent_board": {}}, [])
    finally:
        ds.chat_stream_with_tools = orig
    items = collab_room.recent(limit=200)
    kinds = [x["kind"] for x in items]
    for k in ("plan", "task", "done", "dm", "review", "summary"):
        assert k in kinds, (k, kinds)
    assert any(x["sender"] == "主智能体" and x["kind"] == "plan" for x in items)
    assert any(x["sender"] == "质量监督员" and x["kind"] == "review" for x in items)
    dm = [x for x in items if x["kind"] == "dm"]
    assert dm and dm[0]["to"] == "写稿" and "结论-查资料" in dm[0]["text"], dm


if __name__ == "__main__":
    _tests = [test_triage, test_post_recent, test_on_user_task, test_subagent_writes_room]
    _ok = 0
    for _t in _tests:
        try:
            _t()
            print("PASS", _t.__name__)
            _ok += 1
        except Exception as _e:                             # noqa: BLE001
            import traceback
            traceback.print_exc()
            print("FAIL", _t.__name__, _e)
    print("通过 %d / 失败 %d" % (_ok, len(_tests) - _ok))
    sys.exit(0 if _ok == len(_tests) else 1)
