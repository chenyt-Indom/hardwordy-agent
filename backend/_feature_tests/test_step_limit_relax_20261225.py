# -*- coding: utf-8 -*-
"""回归测试：放宽执行步数限制 + 异常才停（2026-12-25 用户要求）

- 上限放宽：config 默认 300 轮 / 3600 秒，硬顶 2000；子智能体 200 轮
- 异常才停：① 连续 4 轮「工具+参数+返回」完全相同（原地打转）
            ② 连续 5 轮「所有工具都执行失败」
"""
import os
import sys
import json
import inspect

sys.path.insert(0, os.path.abspath(os.path.join(os.path.dirname(__file__), "..", "..")))
import backend.config as cfg
import backend.main as m
import backend.deepseek_client as ds
import backend.subagent as sa

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.abspath(os.path.join(HERE, "..", ".."))

_passed = 0
_failed = 0


def ck(name, cond, detail=""):
    global _passed, _failed
    if cond:
        _passed += 1
        print("  ok   ", name)
    else:
        _failed += 1
        print("  FAIL ", name, "|", detail)


def _src(rel):
    return open(os.path.join(ROOT, rel), encoding="utf-8").read()


# ---------- 1. 上限确实放宽了 ----------
ck("config 默认 max_tool_rounds == 300",
   cfg.DEFAULT_CONFIG.get("max_tool_rounds") == 300, cfg.DEFAULT_CONFIG.get("max_tool_rounds"))
ck("config 默认 max_tool_seconds == 3600",
   cfg.DEFAULT_CONFIG.get("max_tool_seconds") == 3600, cfg.DEFAULT_CONFIG.get("max_tool_seconds"))
ck("main.MAX_TOOL_ROUNDS == 500", m.MAX_TOOL_ROUNDS == 500, m.MAX_TOOL_ROUNDS)
ck("main.MAX_TOOL_ROUNDS_HARD_CAP == 2000",
   m.MAX_TOOL_ROUNDS_HARD_CAP == 2000, m.MAX_TOOL_ROUNDS_HARD_CAP)
ck("main.CONSECUTIVE_FAIL_LIMIT == 5",
   m.CONSECUTIVE_FAIL_LIMIT == 5, m.CONSECUTIVE_FAIL_LIMIT)
ck("subagent._SUB_MAX_ROUNDS == 200", sa._SUB_MAX_ROUNDS == 200, sa._SUB_MAX_ROUNDS)
ck("deepseek_client 默认 max_rounds == 500",
   inspect.signature(ds.chat_stream_with_tools).parameters["max_rounds"].default == 500)

src_main = _src("backend/main.py")
ck("main 里已无 500 轮硬顶残留",
   "min(_max_rounds, 500)" not in src_main
   and 'min(500, int(cfg.get("max_tool_rounds")' not in src_main)
ck("main 里已无 1200 秒旧默认",
   'or 1200)' not in src_main and "_budget_s = 1200.0" not in src_main)
ck("main 有连续工具失败闸", "CONSECUTIVE_FAIL_LIMIT" in src_main and "_fail_streak" in src_main)

src_ds = _src("backend/deepseek_client.py")
ck("deepseek_client 有打转闸（>=4 轮）", "_np_streak >= 4" in src_ds)
ck("deepseek_client 有连续失败闸（>=5 轮）", "_fail_streak >= 5" in src_ds)


# ---------- 2. 行为：异常才停（mock 云端流） ----------
class _FakeResp:
    status_code = 200
    text = ""

    def __init__(self, lines):
        self._lines = lines

    def iter_lines(self, decode_unicode=True):
        for _l in self._lines:
            yield _l

    def close(self):
        pass


def _tool_call_lines(args_obj):
    payload = {"choices": [{"delta": {"tool_calls": [
        {"index": 0, "id": "c1",
         "function": {"name": "read_file",
                      "arguments": json.dumps(args_obj, ensure_ascii=False)}}]}}]}
    fin = {"choices": [{"delta": {}, "finish_reason": "tool_calls"}]}
    return ["data: " + json.dumps(payload, ensure_ascii=False),
            "data: " + json.dumps(fin, ensure_ascii=False)]


_TOOLS = [{"type": "function",
           "function": {"name": "read_file", "description": "r",
                        "parameters": {"type": "object", "properties": {}}}}]


class _FakeSession:
    def __init__(self, lines_fn):
        self._lines_fn = lines_fn

    def post(self, *a, **kw):
        return _FakeResp(self._lines_fn())


def _run_stream(lines_fn, executor):
    orig = ds._session
    ds._session = lambda: _FakeSession(lines_fn)
    notes, calls = [], []
    try:
        for kind, val in ds.chat_stream_with_tools(
                [{"role": "user", "content": "hi"}], "deepseek-chat", "k",
                _TOOLS, executor):
            if kind == "note":
                notes.append(val)
            elif kind == "tool_start":
                calls.append(val)
    finally:
        ds._session = orig
    return notes, calls


# 2a) 连续 4 轮「同样的工具 + 同样的参数 + 同样的返回」→ 打转闸触发
_notes, _calls = _run_stream(lambda: _tool_call_lines({"path": "a.txt"}),
                             lambda name, args: "SAME RESULT")
ck("打转：连续 4 轮相同 → 停（工具只跑了 4 次）", len(_calls) == 4, len(_calls))
ck("打转：收手时会向用户说明原因",
   any("完全相同" in x for x in _notes), _notes)

# 2b) 连续 5 轮「工具全部执行失败」（参数每轮不同，不撞打转闸）→ 失败闸触发
_cnt = [0]


def _lines_fail():
    _cnt[0] += 1
    return _tool_call_lines({"path": "f%d.txt" % _cnt[0]})


def _boom(name, args):
    raise RuntimeError("boom")


_notes2, _calls2 = _run_stream(_lines_fail, _boom)
ck("连续失败：5 轮全失败 → 停（工具只跑了 5 次）", len(_calls2) == 5, len(_calls2))
ck("连续失败：收手时会向用户说明原因",
   any("全部执行失败" in x for x in _notes2), _notes2)

# 2c) 正常有进展（每轮参数和返回都不同）→ 不触发任何闸
_cnt3 = [0]


def _lines_ok():
    _cnt3[0] += 1
    return _tool_call_lines({"path": "ok%d.txt" % _cnt3[0]})


_notes3, _calls3 = _run_stream(_lines_ok,
                               lambda name, args: "RESULT-%s" % args.get("path"))
ck("正常有进展：不误触发异常闸（跑到轮次上限才停，>20 轮）",
   len(_calls3) > 20 and not any("完全相同" in x or "全部执行失败" in x for x in _notes3),
   (len(_calls3), _notes3[:2]))

print("\n==== 合计 %d 通过 / %d 失败 ====" % (_passed, _failed))
sys.exit(1 if _failed else 0)
