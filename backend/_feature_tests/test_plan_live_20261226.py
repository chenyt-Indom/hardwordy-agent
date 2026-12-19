# -*- coding: utf-8 -*-
"""回归测试：计划是活的 —— propose（请示改做法）+ report_blocker（碰壁上报）

覆盖：
  · propose / report_blocker 挂在子智能体的工具清单里
  · propose 被主智能体同意 → 放行、计划更新（spec.task 改掉）、协作室有「已放行」
  · report_blocker → 主智能体重新思考（replan）→ 计划更新、协作室有「重新思考后」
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


def _nm(sysp):
    m = re.search(r"子智能体「(.+?)」", sysp or "")
    return m.group(1) if m else ""


def test_propose_and_blocker():
    subagent._WHISPERS.clear()
    subagent._RUNS["active"] = 0
    orig = ds.chat_stream_with_tools
    got = {}

    def fake(messages, model, api_key, tools, tool_executor, **kw):
        sysp = kw.get("system_prompt") or ""
        if sysp == subagent._REVIEW_SYS:
            yield ("content", '{"pass": true, "score": 9, "issues": []}')
            return
        if "正在主持开工会议" in sysp:
            yield ("content", "主智能体：按分工执行。")
            return
        if "来请示你" in sysp:
            yield ("content", '{"approve": true, "reply": "同意，就按你的新做法来",'
                              ' "new_task": "只查天河区景点", "notify": []}')
            return
        if "向你上报" in sysp:
            yield ("content", '{"decision": "replan", "reply": "换个渠道再试",'
                              ' "new_task": "改用官方公众号查门票"}')
            return
        nm = _nm(sysp)
        if nm:
            names = [((t.get("function") or {}).get("name")) for t in (tools or [])]
            got["schema"] = names
            if "propose" in names and not got.get("p"):
                got["p"] = tool_executor("propose", {
                    "content": "直接查官方小程序更快", "new_task": "只查天河区景点"})
                got["b"] = tool_executor("report_blocker", {
                    "problem": "官网打不开，查不到门票", "tried": "试了官网和搜索"})
            yield ("content", "结论-" + nm)
            return
        yield ("content", "ok")

    ds.chat_stream_with_tools = fake
    try:
        evs = []
        subagent.run({"tasks": [
            {"name": "查景点", "role": "研究员", "task": "查景点门票", "deliverable": "门票清单"},
            {"name": "查交通", "role": "研究员", "task": "查交通方式", "deliverable": "交通清单"},
        ], "review": True, "shared": "广州一日游"},
            {"ds_key": "sk-test", "history": [], "emit_ui": evs.append, "subagent_board": {}}, [])
    finally:
        ds.chat_stream_with_tools = orig

    # ① 两个虚拟工具挂在工具清单里
    assert "propose" in (got.get("schema") or []), got.get("schema")
    assert "report_blocker" in (got.get("schema") or []), got.get("schema")
    # ② propose：主智能体同意 → 放行 + 计划更新
    p = got.get("p") or ""
    assert "已放行" in p, p
    assert "只查天河区景点" in p, p
    # ③ report_blocker：主智能体重新思考 → 给出路 + 计划更新
    b = got.get("b") or ""
    assert "重新思考后的指示" in b, b
    assert "换个渠道再试" in b, b
    assert "改用官方公众号查门票" in b, b
    # ④ 协作室留痕
    items = collab_room.recent(limit=500)
    assert any("已放行" in (x.get("text") or "") for x in items), items[-8:]
    assert any("碰壁上报" in (x.get("text") or "") for x in items), items[-8:]
    assert any("重新思考后" in (x.get("text") or "") for x in items), items[-8:]
    assert subagent.active_runs() == 0


if __name__ == "__main__":
    _tests = [test_propose_and_blocker]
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
