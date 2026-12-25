# -*- coding: utf-8 -*-
"""回归测试（2026-12-24）：双协同机制 · 省钱版（collab_mode=eco）

口径（用户要求）：
  · 省钱版：质检全由主智能体自审 —— **不派** 监督员 / 质检员 / 中层领导；
    只做状态检查 + 简单开会交流，主智能体统筹全局。
  · 满血版（默认）：现有机制一个字都不能动，监督员审核必须还在。

断言：
  1. eco 模式下：协作室里没有 sender 含「监督员」「质检员」「中层领导」的消息，
     但子智能体照样跑完并交差（done 消息还在，不是把整条链路关掉了）；
  2. eco 模式下：adjust_staff 拒绝增派把关编制，quick_qc 直接返回 None；
  3. 满血模式（默认 collab_eco_mode()=False）：监督员审核仍在（不被 eco 补丁误伤）。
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

_BAD_WORDS = ("监督员", "质检员", "中层领导")


# 2026-12-25：用户可能把前端【协同】开关关了 —— 测试里强制打开（只影响本测试进程）
try:
    from backend import config as _cfg_t
    _orig_lc = _cfg_t.load_config
    def _lc_on():
        c = dict(_orig_lc() or {})
        c["collab_enabled"] = True
        return c
    _cfg_t.load_config = _lc_on
except Exception:                                       # noqa: BLE001
    pass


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
        yield ("content", "同意。")
        return
    if "你是主智能体派出的子智能体" in sysp:
        yield ("content", "详细结论-" + _nm(sysp) + "：" + "这是一段足够长的详细交付内容。" * 30)
        return
    if sysp.startswith("你是主智能体"):
        yield ("content", "同意，按你们商量的做。")
        return
    yield ("content", "ok")


def _run(tasks, review=None):
    orig = ds.chat_stream_with_tools
    ds.chat_stream_with_tools = _fake
    try:
        subagent.run({"tasks": tasks, "review": review or {"enabled": True}, "shared": "统一交付"},
                     {"ds_key": "sk-test", "history": [], "emit_ui": lambda e: None,
                      "subagent_board": {}}, [])
        time.sleep(0.8)
    finally:
        ds.chat_stream_with_tools = orig
    return collab_room.recent(limit=800)


_TASKS = [
    {"name": "甲", "role": "研究员", "task": "查资料", "deliverable": "3 条"},
    {"name": "乙", "role": "撰稿人", "task": "写稿", "deliverable": "500 字"},
]


def test_eco_no_supervisor_qc_lead():
    """eco 模式下不派监督员 / 质检员 / 中层领导，但任务照样跑完交差。"""
    _reset()
    orig = subagent.collab_eco_mode
    subagent.collab_eco_mode = lambda: True
    try:
        items = _run(_TASKS)
    finally:
        subagent.collab_eco_mode = orig
    bad = [x for x in items
           if any(b in str(x.get("sender") or "") for b in _BAD_WORDS)]
    assert not bad, "eco 下不该出现监督员/质检员/中层领导：%s" % \
        [(x.get("sender"), x.get("kind")) for x in bad[:5]]
    dns = [x for x in items if x["kind"] == "done"]
    assert len(dns) >= 2, "eco 下子智能体没交差：%s" % [x["kind"] for x in items][:20]
    assert not [x for x in items if x["kind"] == "review"], "eco 下不该有 review 消息"


def test_eco_blocks_adjust_staff_and_quick_qc():
    """eco 下 adjust_staff 不能增派把关编制；quick_qc 直接不跑。"""
    orig = subagent.collab_eco_mode
    subagent.collab_eco_mode = lambda: True
    try:
        msg = subagent.adjust_staff({"supervisors": 2, "qc": 1}, {})
        assert "省钱版" in str(msg), str(msg)[:200]
        assert subagent.quick_qc("make_docx", "ok", api_key="sk-test") is None, \
            "eco 下 quick_qc 应当直接返回 None"
    finally:
        subagent.collab_eco_mode = orig


def test_full_mode_still_supervised():
    """满血模式（默认）：监督员审核还在，没被 eco 补丁误伤。"""
    _reset()
    assert subagent.collab_eco_mode() is False, "默认配置应为满血版（collab_mode=full）"
    # ★ 2026-12-25：把关员工默认 0 名 —— 要审就得主智能体点名 supervisors=1
    items = _run(_TASKS, {"enabled": True, "supervisors": 1})
    assert any(x["kind"] == "review" and "监督员" in str(x.get("sender") or "")
               for x in items), "指定 supervisors=1 后监督员审核不见了：%s" % \
        [(x.get("sender"), x.get("kind")) for x in items][:20]
    # ★ 2026-12-25 16:00：不指定 → 默认各 1 名（会审）；显式写 0 才不派
    _reset()
    items0 = _run(_TASKS)
    assert any(x["kind"] == "review" for x in items0), "默认 1 名应该有审核：%s" % \
        [(x.get("sender"), x.get("kind")) for x in items0][:20]
    _reset()
    items_z = _run(_TASKS, {"enabled": True, "supervisors": 0, "qc": 0})
    assert not any(x["kind"] == "review" for x in items_z), "显式 0 名不该有审核：%s" % \
        [(x.get("sender"), x.get("kind")) for x in items_z][:20]


if __name__ == "__main__":
    try:
        sys.stdout.reconfigure(errors="replace")
    except Exception:                                       # noqa: BLE001
        pass
    _tests = [test_eco_no_supervisor_qc_lead, test_eco_blocks_adjust_staff_and_quick_qc,
              test_full_mode_still_supervised]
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
