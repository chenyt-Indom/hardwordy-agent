# -*- coding: utf-8 -*-
"""回归测试：协作室「实时流式」（2026-12-22 用户要求）

覆盖：
  1. stream_chunk：同一 (sender, kind, scope) 的连续片段合并成**同一条**消息
     （recent 里只出现一条，text 是拼起来的），前端据此看到它「实时变长」；
  2. 不同 sender 的流互不串；stream_close 之后另起一条；
  3. main_think：主智能体思考流节流合并后进协作室，main_think_done 收尾关流；
  4. 子智能体 run()：
     · 思考过程 kind=think 流式进协作室；
     · 主智能体下达的完整指令 kind=order（含任务全文 + 交付物）；
     · 实时工作 kind=work（第 N 步：正在调用 xxx）；
     · 质量监督员实时监控 kind=monitor（巡检中 / 巡检通过 / 开始审核）。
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
_ll.hint = lambda *a, **k: ""


def _reset():
    for p in (collab_room.roster_path(), collab_room.room_path(),
              collab_room.active_path()):
        try:
            if os.path.exists(p):
                os.remove(p)
        except Exception:                                   # noqa: BLE001
            pass
    collab_room.stream_close()
    collab_room._MAIN_TH["buf"] = ""
    collab_room._MAIN_TH["last"] = 0.0
    collab_room.session_reset()
    collab_room._SEQ["loaded"] = False
    collab_room._SEQ["id"] = 0
    collab_room._LAST_ACK["text"] = ""
    collab_room._LAST_ACK["t"] = 0.0


def test_stream_merge():
    _reset()
    a = collab_room.stream_chunk("张三", "研究员", "我先想", kind="think", scope="s1")
    b = collab_room.stream_chunk("张三", "研究员", "一下怎么查", kind="think", scope="s1")
    c = collab_room.stream_chunk("张三", "研究员", "。", kind="think", scope="s1")
    assert str(a["id"]) == str(b["to"]) and str(a["id"]) == str(c["to"]), (a, b, c)
    items = [x for x in collab_room.recent(limit=50) if x["sender"] == "张三"]
    assert len(items) == 1, items
    assert items[0]["text"] == "我先想一下怎么查。", items[0]
    assert items[0].get("meta", {}).get("stream") is True
    # 不同 sender 各自一条
    collab_room.stream_chunk("李四", "撰稿人", "我来写", kind="think", scope="s2")
    items2 = collab_room.recent(limit=50)
    assert len([x for x in items2 if x["kind"] == "think"]) == 2
    # stream_close 后另起一条
    collab_room.stream_close("张三", "think", "s1")
    n = collab_room.stream_chunk("张三", "研究员", "新的一段", kind="think", scope="s1")
    assert n["id"] != a["id"] and not n.get("to"), n
    zs = [x for x in collab_room.recent(limit=50) if x["sender"] == "张三"]
    assert len(zs) == 2, zs


def test_main_think_throttle():
    _reset()
    for i in range(6):
        collab_room.main_think("思考片段%d " % i)
    collab_room.main_think_done()
    ts = [x for x in collab_room.recent(limit=50)
          if x["sender"] == "主智能体" and x["kind"] == "think"]
    assert ts, "主智能体思考流没进协作室"
    alltxt = "".join(x["text"] for x in ts)
    assert "思考片段0" in alltxt and "思考片段5" in alltxt, alltxt
    # 节流：6 段不该写成 6 条（合并成同一条流式消息）
    assert len(ts) < 6, len(ts)
    # 收尾后再来一段 → 另起新条
    collab_room.main_think("下一轮的思考", flush=True)
    ts2 = [x for x in collab_room.recent(limit=50)
           if x["sender"] == "主智能体" and x["kind"] == "think"]
    assert len(ts2) == len(ts) + 1, (len(ts), len(ts2))


def _nm(sysp):
    m = re.search(r"子智能体「(.+?)」", sysp or "")
    return m.group(1) if m else "?"


def _fake(messages, model, api_key, tool_sch, tool_executor, **kw):
    sysp = kw.get("system_prompt") or ""
    if sysp == subagent._REVIEW_SYS:
        yield ("content", '{"pass": true, "score": 9, "confidence": 0.8, '
                          '"cannot_verify": [], "rigor": "看了全部结论", "issues": []}')
        return
    if sysp.startswith("你是「质量监督员」"):
        yield ("content", '{"ok": true}')
        return
    yield ("thinking", "我先查一下时间，再动笔。")
    try:
        tool_executor("get_time", {})
    except Exception:                                       # noqa: BLE001
        pass
    yield ("content", "结论-" + _nm(sysp))


def test_subagent_stream_order_work_monitor():
    _reset()
    from backend import tools as _tools
    orig = ds.chat_stream_with_tools
    orig_disp = _tools.dispatch
    ds.chat_stream_with_tools = _fake
    # 工具结果给长一点（>=60 字）→ 触发质量监督员的中途巡检
    _tools.dispatch = lambda name, args, ev=None, ctx=None: (
        "工具结果：" + "这是一段足够长的返回内容，用来触发中途质检巡检。" * 3)
    try:
        evs = []
        subagent.run({"tasks": [
            {"name": "张查", "role": "研究员", "task": "查广州塔门票价格",
             "deliverable": "列出 3 个价位"},
            {"name": "张写", "role": "撰稿人", "task": "写一份 500 字的介绍",
             "deliverable": "500 字"},
        ], "review": True, "shared": "广州一日游"},
            {"ds_key": "sk-test", "history": [], "emit_ui": evs.append,
             "subagent_board": {}}, [])
        time.sleep(0.8)          # 等中途巡检的后台线程跑完
    finally:
        ds.chat_stream_with_tools = orig
        _tools.dispatch = orig_disp

    items = collab_room.recent(limit=600)
    kinds = [x.get("kind") for x in items]

    # ① 子智能体思考流：kind=think、meta.stream=True、内容拼起来了
    th = [x for x in items if x["kind"] == "think" and x["sender"] == "张查"]
    assert th, kinds
    assert th[0].get("meta", {}).get("stream") is True, th[0]
    assert "我先查一下时间" in th[0]["text"], th[0]

    # ② 主智能体的完整指令：kind=order，含任务全文 + 交付物
    od = [x for x in items if x["kind"] == "order"]
    assert len(od) >= 2, od
    zc = [x for x in od if x.get("to") == "张查"]
    assert zc and "查广州塔门票价格" in zc[0]["text"] and "列出 3 个价位" in zc[0]["text"], zc

    # ③ 实时工作：kind=work，带「第 N 步」「正在调用 get_time」
    wk = [x for x in items if x["kind"] == "work" and x["sender"] == "张查"]
    assert wk, kinds
    assert "第 1 步" in wk[0]["text"] and "get_time" in wk[0]["text"], wk[0]

    # ④ 质量监督员实时监控：巡检中 / 巡检通过 / 开始审核
    mo = [x for x in items if x["kind"] == "monitor"]
    assert any("巡检中" in x["text"] for x in mo), mo
    assert any("巡检通过" in x["text"] for x in mo), mo
    assert any("开始审核" in x["text"] for x in mo), mo


if __name__ == "__main__":
    try:
        sys.stdout.reconfigure(errors="replace")
    except Exception:                                       # noqa: BLE001
        pass
    _tests = [test_stream_merge, test_main_think_throttle,
              test_subagent_stream_order_work_monitor]
    _ok = 0
    for _t in _tests:
        try:
            _t()
            print("PASS", _t.__name__)
            _ok += 1
        except Exception as _e:                             # noqa: BLE001
            import traceback
            traceback.print_exc()
            print("FAIL", _t.__name__, str(_e)[:300])
    print("通过 %d / 失败 %d" % (_ok, len(_tests) - _ok))
    sys.exit(0 if _ok == len(_tests) else 1)
