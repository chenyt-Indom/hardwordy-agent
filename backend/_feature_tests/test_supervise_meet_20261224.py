# -*- coding: utf-8 -*-
"""回归测试（2026-12-24 用户要求）：

  1. ★ 2026-12-25 改：监督员 / 质检员**默认 0 名（不派）** —— 不指定就一个都不派、不审核；
     主智能体指定 review.supervisors / review.qc 才有（要几个是几个，不 1:1）。
  2. 指定 supervisors=2 → 才分 2 组（监督员·1组 / 监督员·2组），每组盯一组、不再一人一个。
  3. 子智能体之间可以开会（主智能体可以不在场）：meet 工具 → meeting 卡片的
     participants 不含主智能体，参会者各自发言、有会议结论；
     ask_main=true（关键步骤 / 关键改变）→ 自动请示主智能体（dm → 主智能体）。
  4. 重要产出不折叠：子智能体交差 kind=done 带完整详细内容（>300 字）+ meta.important；
     主智能体收尾 kind=summary 也带详细内容。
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

# 2026-12-25：用户可能把前端【协同】开关关了 —— 测试里强制打开（只影响本测试进程）
from backend import config as _cfg_t  # noqa: E402
_orig_lc = _cfg_t.load_config
def _lc_on():
    c = dict(_orig_lc() or {})
    c["collab_enabled"] = True
    return c
_cfg_t.load_config = _lc_on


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


def _nm(sysp):
    m = re.search(r"子智能体「(.+?)」", sysp or "")
    return m.group(1) if m else "?"


_MEET_CALLED = {"n": 0}


def _fake(messages, model, api_key, tool_sch, tool_executor, **kw):
    sysp = kw.get("system_prompt") or ""
    if sysp == subagent._REVIEW_SYS:
        yield ("content", '{"pass": true, "score": 9, "confidence": 0.8, '
                          '"cannot_verify": [], "rigor": "看了全部结论", "issues": []}')
        return
    if sysp.startswith("你是「监督员」"):
        yield ("content", '{"ok": true}')
        return
    if "正在和同伴" in sysp:
        yield ("content", "我觉得风格统一成简洁风比较好。")
        return
    if "你是主智能体派出的子智能体" in sysp:
        nm = _nm(sysp)
        if nm == "甲" and not _MEET_CALLED["n"]:
            _MEET_CALLED["n"] += 1
            # 子智能体主动开小组会（主智能体不在场）+ 关键改变请示主智能体
            try:
                tool_executor("meet", {"topic": "统一风格", "with": ["乙"],
                                       "message": "建议全文用简洁风格", "ask_main": True})
            except Exception:                               # noqa: BLE001
                pass
        yield ("content", "详细结论-" + nm + "：" + "这是一段足够长的详细交付内容。" * 30)
        return
    if sysp.startswith("你是主智能体"):
        yield ("content", "同意，按你们商量的做。")
        return
    yield ("content", "ok")


def _run(tasks, review, shared="", auto_leads=None):
    """auto_leads=None → 不传（走默认「≥4 条平铺自动收编中层领导」）；
    显式 False → 关掉自动建组，用于测顶层「监督员按工作量分组」本身。"""
    orig = ds.chat_stream_with_tools
    ds.chat_stream_with_tools = _fake
    try:
        evs = []
        _arg = {"tasks": tasks, "review": review, "shared": shared or "统一交付"}
        if auto_leads is not None:
            _arg["auto_leads"] = auto_leads
        subagent.run(_arg,
                     {"ds_key": "sk-test", "history": [], "emit_ui": evs.append,
                      "subagent_board": {}}, [])
        time.sleep(0.8)
    finally:
        ds.chat_stream_with_tools = orig
    return collab_room.recent(limit=800)


def test_default_no_staff_no_review():
    """★ 2026-12-25（用户要求）：监督员 / 质检员**默认 0 名（不派）**——
    没指定就一个都不派：不审核、不巡检、不终检。
    """
    _reset()
    _MEET_CALLED["n"] = 0
    items = _run([
        {"name": "甲", "role": "研究员", "task": "查资料", "deliverable": "3 条"},
        {"name": "乙", "role": "撰稿人", "task": "写稿", "deliverable": "500 字"},
    ], {"enabled": False})
    assert not any(x["kind"] == "review" for x in items), "没派监督员就不该有审核消息"
    assert not any(x["kind"] == "monitor" for x in items), "没派监督员就不该有巡检消息"
    plans = [x["text"] for x in items if x["kind"] in ("plan", "triage") or "方案" in str(x.get("text"))]
    assert any("监督员：不派" in t for t in plans), plans[:3]
    assert any("质检员：不派" in t for t in plans), plans[:3]
    # 重要产出：done 带完整详细内容（>300 字）+ important 标记
    dns = [x for x in items if x["kind"] == "done"]
    assert dns, "没有 done 重要产出消息"
    assert len(dns[0]["text"]) > 300, len(dns[0]["text"])
    assert dns[0].get("meta", {}).get("important") is True, dns[0].get("meta")
    sm = [x for x in items if x["kind"] == "summary"]
    assert sm and "详细结论-甲" in sm[0]["text"] and "详细结论-乙" in sm[0]["text"], \
        (sm[0]["text"][:200] if sm else None)


def test_explicit_supervisor_one():
    """★ 2026-12-25（用户要求）：主智能体点名 review.supervisors=1 → 才派 1 名监督员审。
    （默认 0 名；不指定就不审，指定了才审、不搞一人一个）
    """
    _reset()
    _MEET_CALLED["n"] = 0
    items = _run([
        {"name": "丁", "role": "研究员", "task": "查价格", "deliverable": "3 个价位"},
        {"name": "戊", "role": "撰稿人", "task": "写稿", "deliverable": "300 字"},
    ], {"enabled": True, "supervisors": 1})
    assert any(x["kind"] == "review" and x["sender"] == "监督员" for x in items), \
        "指定 supervisors=1 后应该有监督员审核"
    assert not [x for x in items if str(x.get("sender") or "").startswith("监督员·")], \
        "2 个子任务只派 1 名监督员，不该出现「监督员·N组」"
    assert any("监督员：开（主智能体定编 1 名）" in str(x.get("text") or "") for x in items), \
        "派活消息里没写清监督员 1 名"


def test_subagents_meeting_without_main():
    _reset()
    _MEET_CALLED["n"] = 0
    items = _run([
        {"name": "甲", "role": "研究员", "task": "查资料", "deliverable": "3 条"},
        {"name": "乙", "role": "撰稿人", "task": "写稿", "deliverable": "500 字"},
    ], {"enabled": True})
    # 子智能体发起的小组会：主持人=甲，参与人含乙，不含主智能体
    mts = [x for x in items if x["kind"] == "meeting" and x["sender"] == "甲"]
    assert mts, "子智能体之间没能开会"
    mt = mts[-1]
    ps = (mt.get("meta") or {}).get("participants") or []
    assert "乙" in ps and "主智能体" not in ps, ps
    mid = (mt.get("meta") or {}).get("meeting_id")
    says = [x for x in items if x["kind"] == "meeting_say"
            and (x.get("meta") or {}).get("meeting_id") == mid]
    assert any(x["sender"] == "甲" for x in says), says
    assert any(x["sender"] == "乙" for x in says), says
    ends = [x for x in items if x["kind"] == "meeting_end"
            and (x.get("meta") or {}).get("meeting_id") == mid]
    assert ends and ends[0]["sender"] == "甲", ends
    # ask_main=True（关键改变）→ 请示主智能体
    assert any(x["kind"] == "dm" and x.get("to") == "主智能体" and x["sender"] == "甲"
               for x in items), "关键改变没有请示主智能体"


def test_supervisors_explicit_two():
    """★ 2026-12-25（用户要求）：要几个由主智能体说了算 —— 指定 supervisors=2 → 才分 2 组；
    没指定就 0 名（不派）。注：同 role 的平铺任务会被派工去重合并，这里给 6 个不同 role。"""
    _reset()
    _MEET_CALLED["n"] = 0
    roles = ["研究员", "撰稿人", "编辑", "校对", "翻译", "设计"]
    heavy = "请围绕这个子任务做完整调研并给出可核对的依据与结论。" * 8
    tasks = [{"name": "员%d" % i, "role": roles[i], "task": heavy + "（第 %d 份）" % i,
              "deliverable": "一份 300 字的小结 + 3 条可核实来源"} for i in range(6)]
    items = _run(tasks, {"enabled": True, "supervisors": 2}, auto_leads=False)
    rvs = {x["sender"] for x in items if str(x.get("sender") or "").startswith("监督员·")}
    assert len(rvs) == 2, rvs
    assert not any(str(x.get("sender") or "").startswith("监督员·员") for x in items), rvs
    for gname in rvs:
        assert any(x["sender"] == gname and x["kind"] in ("monitor", "review") for x in items), gname
    assert any("监督员：开（主智能体定编 2 名）" in str(x.get("text") or "") for x in items), \
        "派活消息没写清监督员 2 名：%s" % rvs


if __name__ == "__main__":
    try:
        sys.stdout.reconfigure(errors="replace")
    except Exception:                                       # noqa: BLE001
        pass
    _tests = [test_default_no_staff_no_review, test_explicit_supervisor_one,
              test_subagents_meeting_without_main, test_supervisors_explicit_two]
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
