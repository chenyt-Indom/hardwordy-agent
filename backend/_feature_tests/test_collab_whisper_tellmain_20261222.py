# -*- coding: utf-8 -*-
"""回归测试：员工「偷听」用户中途指令 + 员工主动找主智能体对话（2026-12-22 用户要求）

覆盖：
  · whisper()：记下用户中途说的话；whispers_since() 能按时间取到；没有在岗员工时不往协作室广播
  · 子智能体跑到一半用户发话 → 它下一次调完工具就能看到「用户刚说的（你偷听到了）」
  · tell_main 虚拟工具：挂在子智能体的工具清单里；调用后主智能体当场回复（授权/修正），
    双方的话都写进协作室（kind=dm），并且回复会回传给子智能体
"""
import os
import re
import sys
import tempfile
import time

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__)))))

from backend import collab_room, subagent, sandbox_ledger  # noqa: E402
from backend import deepseek_client as ds  # noqa: E402

_TMP = tempfile.mkdtemp()
collab_room._data_dir = lambda: _TMP
sandbox_ledger._data_dir = lambda: _TMP
from backend import self_iterate as _si, lessonloop as _ll  # noqa: E402
_si._actlog = lambda e: None
_ll.record = lambda *a, **k: {"ok": True}


def test_whisper_store_and_broadcast():
    subagent._WHISPERS.clear()
    subagent._RUNS["active"] = 0
    n0 = len(collab_room.recent(limit=500))
    t0 = time.time() - 0.01
    rec = subagent.whisper("改成只查天河区")
    assert rec and rec["text"] == "改成只查天河区"
    got = subagent.whispers_since(t0)
    assert any(x["text"] == "改成只查天河区" for x in got), got
    # 没有在岗员工 → 不往协作室广播（不刷屏）
    assert len(collab_room.recent(limit=500)) == n0
    # 有在岗员工 → 广播一条 kind=whisper
    subagent._RUNS["active"] = 1
    try:
        subagent.whisper("预算改成 300 以内")
    finally:
        subagent._RUNS["active"] = 0
    items = collab_room.recent(limit=500)
    wh = [x for x in items if x.get("kind") == "whisper"]
    assert wh and "预算改成 300 以内" in wh[-1]["text"], wh[-3:]
    assert "偷听" in wh[-1]["text"]
    assert subagent.active_runs() == 0


def _nm(sysp):
    m = re.search(r"子智能体「(.+?)」", sysp or "")
    return m.group(1) if m else ""


def test_subagent_hears_user_and_talks_to_main():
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
        if "主动来跟你说话" in sysp:
            yield ("content", "可以，就按你说的做。")
            return
        nm = _nm(sysp)
        if nm:
            if nm == "查景点":
                got["schema"] = [((t.get("function") or {}).get("name")) for t in (tools or [])]
                got["tell"] = tool_executor("tell_main", {"message": "我想改成只查天河区"})
                subagent.whisper("改成只查天河区，别的不用查了")
                got["heard"] = tool_executor("nonexistent_tool_xyz", {})
            yield ("content", "结论-" + nm)
            return
        yield ("content", "ok")

    ds.chat_stream_with_tools = fake
    try:
        evs = []
        subagent.run({"tasks": [
            {"name": "查景点", "role": "研究员", "task": "查景点门票"},
            {"name": "写稿", "role": "撰稿人", "task": "写文稿", "depends_on": ["查景点"]},
        ], "review": True, "shared": "广州一日游"},
            {"ds_key": "sk-test", "history": [], "emit_ui": evs.append, "subagent_board": {}}, [])
    finally:
        ds.chat_stream_with_tools = orig

    # ① tell_main 挂在工具清单里
    assert "tell_main" in (got.get("schema") or []), got.get("schema")
    # ② 主智能体当场回复了（授权），并回传给子智能体
    assert "可以，就按你说的做" in (got.get("tell") or ""), got.get("tell")
    # ③ 用户中途说的话，员工下一次调完工具就「偷听」到了
    assert "你偷听到了" in (got.get("heard") or ""), got.get("heard")
    assert "改成只查天河区" in (got.get("heard") or ""), got.get("heard")
    # ④ 双方对话写进协作室（kind=dm），并且有 whisper 广播
    items = collab_room.recent(limit=500)
    dms = [x for x in items if x.get("kind") == "dm"]
    assert any(x["sender"] == "查景点" and x["to"] == "主智能体" and "只查天河区" in x["text"]
               for x in dms), dms[-6:]
    assert any(x["sender"] == "主智能体" and x["to"] == "查景点"
               and "可以，就按你说的做" in x["text"] for x in dms), dms[-6:]
    assert any(x.get("kind") == "whisper" for x in items)
    # ⑤ 跑完在岗批次计数归零
    assert subagent.active_runs() == 0


if __name__ == "__main__":
    _tests = [test_whisper_store_and_broadcast, test_subagent_hears_user_and_talks_to_main]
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
