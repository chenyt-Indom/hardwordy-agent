# -*- coding: utf-8 -*-
"""回归测试：协作室 v2（2026-12-21 用户要求）

覆盖：
  · 员工名册跨轮保留：同名复用同色；同首字的不同员工颜色不同
  · @ 可以同时 @ 多个员工：被 @ 的才回「收到！」
  · 没 @ 任何人：只有「有关」的员工回「收到！」，无关的不回
  · 同一条消息 15 秒内不重复回
  · 协作室记忆：带最近的派活/交差/质检结论
  · 子智能体：每完成一步就及时交差（kind=step）；事件带员工颜色；
    质检结果带严谨度（confidence / cannot_verify / rigor）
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
_ll.hint = lambda *a, **k: ""


def _reset():
    """每个用例前清空名册和群消息（同一进程里跑，避免互相干扰）。"""
    for p in (collab_room.roster_path(), collab_room.room_path(),
              collab_room.active_path()):
        try:
            if os.path.exists(p):
                os.remove(p)
        except Exception:                                   # noqa: BLE001
            pass
    collab_room.session_reset()
    collab_room._SEQ["loaded"] = False
    collab_room._SEQ["id"] = 0
    collab_room._LAST_ACK["text"] = ""
    collab_room._LAST_ACK["t"] = 0.0


def test_roster_color():
    _reset()
    a = collab_room.upsert_member("张三", role="研究员", task="查景点")
    b = collab_room.upsert_member("张四", role="撰稿人", task="写文稿")
    assert a["color"] and b["color"] and a["color"] != b["color"], (a, b)
    a2 = collab_room.upsert_member("张三", role="研究员", task="查景点")
    assert a2["color"] == a["color"], (a, a2)          # 同名 → 跨轮复用同一个颜色
    assert len(collab_room.roster()) == 2
    assert collab_room.member_color("张四") == b["color"]


def test_mentions_multi():
    _reset()
    collab_room.upsert_member("张三", role="研究员", task="查景点")
    collab_room.upsert_member("张四", role="撰稿人", task="写文稿")
    collab_room.upsert_member("李五", role="排版", task="做表格")
    ms = collab_room.mention_names("@张三 @张四 你们俩一起把这份稿子弄好")
    assert ms == ["张三", "张四"], ms
    assert collab_room.mention_names("@全员 开会") == ["张三", "张四", "李五"]


def test_respond_mentions_and_relevant():
    _reset()
    collab_room.upsert_member("张三", role="研究员", task="查景点")
    collab_room.upsert_member("张四", role="撰稿人", task="写文稿")
    collab_room.upsert_member("李五", role="排版", task="做表格")

    # 1) @ 了两个人 → 只有他俩回「收到！」
    got = collab_room.respond("@张三 @张四 抓紧", ["张三", "张四"])
    assert got == ["张三", "张四"], got
    acks = [m for m in collab_room.recent(limit=50) if m["kind"] == "ack"]
    assert [m["sender"] for m in acks] == ["张三", "张四"], acks
    assert all(m["text"] == "收到！" for m in acks)
    assert all(m.get("color") for m in acks), acks

    # 2) 没 @ 人，但提到了「查景点」→ 只有相关的「张三」回
    n0 = len(collab_room.recent(limit=500))
    got2 = collab_room.respond("请把查景点这件事再确认一下")
    assert got2 == ["张三"], got2
    acks2 = [m for m in collab_room.recent(limit=500)[n0:] if m["kind"] == "ack"]
    assert [m["sender"] for m in acks2] == ["张三"], acks2

    # 3) 没 @ 人，且谁都对不上 → ★ 2026-12-22：不再拉全体，由主智能体自己接（无关员工不介入）
    got3 = collab_room.respond("今天下午三点开个短会")
    assert got3 == ["主智能体"], got3

    # 4) ★ 2026-12-22：新任务开始 → 在岗清零（只留主智能体），不在岗的旧员工不介入
    collab_room.session_reset()
    assert collab_room.active_members() == ["主智能体"]
    got4 = collab_room.respond("请把查景点这件事再确认一下")
    assert got4 == ["主智能体"], got4


def test_ack_dedupe():
    _reset()
    collab_room.upsert_member("张三", role="研究员", task="查景点")
    collab_room.ack_mentions("查景点的事", ["张三"])
    n0 = len([m for m in collab_room.recent(limit=200) if m["kind"] == "ack"])
    assert n0 == 1, n0
    collab_room.ack_mentions("查景点的事", ["张三"])     # 15 秒内同一条 → 不重复回
    n1 = len([m for m in collab_room.recent(limit=200) if m["kind"] == "ack"])
    assert n1 == 1, n1


def test_memory_text():
    _reset()
    collab_room.post("主智能体", "协调", "派活：2 个子任务", kind="plan")
    collab_room.post("张三", "研究员", "交差：查到了 3 个景点", kind="done")
    collab_room.post("质量监督员", "审核员", "审核：通过", kind="review")
    mt = collab_room.memory_text()
    assert "派活：2 个子任务" in mt and "查到了 3 个景点" in mt and "审核：通过" in mt, mt


def _nm(sysp):
    m = re.search(r"子智能体「(.+?)」", sysp or "")
    return m.group(1) if m else "?"


def _fake(messages, model, api_key, tool_sch, tool_executor, **kw):
    sysp = kw.get("system_prompt") or ""
    if sysp == subagent._REVIEW_SYS:                 # 终审：带严谨度
        yield ("content", '{"pass": true, "score": 9, "confidence": 0.7, '
                          '"cannot_verify": ["没有原始数据，数字没法核实"], '
                          '"rigor": "只看了文字结论，没查原始文件", "issues": []}')
        return
    if sysp.startswith("你是「质量监督员」"):          # 中途巡检：不拦
        yield ("content", '{"ok": true}')
        return
    # 模拟子智能体调一次工具 → 触发「完成一步就交差」
    try:
        tool_executor("get_time", {})
    except Exception:                                       # noqa: BLE001
        pass
    yield ("content", "结论-" + _nm(sysp))


def test_subagent_steps_color_rigor():
    _reset()
    orig = ds.chat_stream_with_tools
    ds.chat_stream_with_tools = _fake
    try:
        evs = []
        subagent.run({"tasks": [
            {"name": "张查", "role": "研究员", "task": "查景点", "deliverable": "列出 3 个景点"},
            {"name": "张写", "role": "撰稿人", "task": "写文稿", "deliverable": "500 字"},
        ], "review": True, "shared": "广州一日游"},
            {"ds_key": "sk-test", "history": [], "emit_ui": evs.append,
             "subagent_board": {}}, [])
    finally:
        ds.chat_stream_with_tools = orig

    items = collab_room.recent(limit=400)
    # ① 名册里两个同首字员工颜色不同
    rs = {x["name"]: x for x in collab_room.roster()}
    assert rs["张查"]["color"] != rs["张写"]["color"], rs
    # ② 员工事件带颜色
    se = [e for e in evs if e.get("type") == "subagent" and e.get("name") == "张查"]
    assert se and all(e.get("color") == rs["张查"]["color"] for e in se if e.get("state") == "start"), se[:3]
    # ③ 质检结果带严谨度
    rv = [e for e in evs if (e.get("review") or {}).get("round")]
    assert rv, "没有审核事件"
    r = rv[-1]["review"]
    assert r.get("confidence") == 0.7, r
    assert r.get("cannot_verify") == ["没有原始数据，数字没法核实"], r
    assert "只看了文字结论" in (r.get("rigor") or ""), r
    # ④ 协作室里有「审核」消息带严谨度说明
    rms = [x for x in items if x["kind"] == "review"]
    assert any("把握 70%" in x["text"] and "无法核实" in x["text"] for x in rms), rms
    # ⑤ 分步交差（kind=step）：员工没等全部做完就交差
    steps = [x for x in items if x["kind"] == "step"]
    assert steps, [x["kind"] for x in items]
    assert all("完成一步" in x["text"] for x in steps)
    # ⑥ 员工消息带颜色
    assert any(x.get("color") == rs["张查"]["color"] for x in items if x["sender"] == "张查")


if __name__ == "__main__":
    _tests = [test_roster_color, test_mentions_multi, test_respond_mentions_and_relevant,
              test_ack_dedupe, test_memory_text, test_subagent_steps_color_rigor]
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
