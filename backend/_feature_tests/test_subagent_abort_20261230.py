# -*- coding: utf-8 -*-
"""子智能体机制 · 回归测试（2026-12-30）

覆盖四处修过的缺陷：
  1) room_gen 并发读写竞态 —— 读失败原来返回 0 → 正在跑的子智能体被误判「已中止」
  2) 中途被中止（新任务取代 / 用户点停止）时，已拿到的结论必须还回主智能体（不能只回一句「已中止」）
  3) 被中止的子智能体不能记成「完成」（原来把空内容也当成功交差）
  4) 中止后不再跑监督/质检（不再白烧一轮 token）

跑法：python backend/_feature_tests/test_subagent_abort_20261230.py
用临时数据目录（HARWORDY_SANDBOX_DATA），不碰真实协作室数据、不联网。
"""
import os
import sys
import tempfile
import threading
import time

ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
sys.path.insert(0, ROOT)
_TMP = tempfile.mkdtemp(prefix="hw_subagent_test_")
os.environ["HARWORDY_SANDBOX_DATA"] = _TMP

from backend import collab_room as cr          # noqa: E402
from backend import subagent as sa             # noqa: E402
from backend import deepseek_client as ds      # noqa: E402

_R = []


def check(name, cond, detail=""):
    _R.append(bool(cond))
    print(("PASS " if cond else "FAIL ") + name + ((" | " + str(detail)) if detail else ""))


# ---------------------------------------------------------------- 1. 世代号竞态
cr._write_gen(500)
bad = []
stop_r = threading.Event()


def _writer():
    for _ in range(300):
        cr._bump_gen()


def _reader():
    while not stop_r.is_set():
        v = cr.room_gen()
        if v < 500:
            bad.append(v)


_t1 = threading.Thread(target=_reader)
_t2 = threading.Thread(target=_writer)
_t1.start()
_t2.start()
_t2.join()
stop_r.set()
_t1.join()
check("① room_gen 并发读不再返回 0（误判已中止的根因）", len(bad) == 0, "读到异常值 %d 次" % len(bad))


# ---------------------------------------------------------------- 假流函数
def _install_fake(fn):
    ds.chat_stream_with_tools = fn


_orig_stream = ds.chat_stream_with_tools


def _mk_ctx(events, **kw):
    c = {"ds_key": "sk-test", "history": [], "emit_ui": events.append,
         "subagent_board": {}}
    c.update(kw)
    return c


def _mk_args(names, extra=None):
    tasks = []
    for i, nm in enumerate(names):
        tasks.append({"name": nm, "role": "研究员",
                      "task": "任务%s：查一件事（%d）" % (nm, i),
                      "deliverable": "3 条要点"})
    a = {"tasks": tasks, "review": {"max_rounds": 1, "criteria": "要点齐全"}}
    if extra:
        a.update(extra)
    return a


# ------------------------------------------------- 2. 中途被新任务取代（世代号变）
calls = {"sub": 0, "review": 0}
ev_a = threading.Event()


def fake_abort(messages, model, api_key, tools, executor, **kw):
    txt = str((messages or [{}])[-1].get("content") or "")
    should_stop = kw.get("should_stop")
    if "任务A" in txt or "任务B" in txt:
        calls["sub"] += 1
        if "任务A" in txt:
            yield ("content", "A 的结论：查到 3 条真实数据")
            ev_a.set()
            return
        ev_a.wait(5)
        time.sleep(0.3)              # ★ 2026-12-21 稳定化：让 A 线程先把已拿到的结论落定
        #                              （原实现立刻 bump → 与 A 收尾竞态，实测 12 次失败 5 次）
        cr._bump_gen()               # 模拟：新任务来了 → 世代号 +1
        for i in range(3):
            if should_stop and should_stop():
                return
            yield ("content", "B 片段 %d；" % i)
        return
    calls["review"] += 1             # 监督员 / 质检员的调用
    yield ("content", '{"pass": true, "score": 9, "issues": []}')


_install_fake(fake_abort)
evs = []
out_abort = sa.run(_mk_args(["A", "B"]), _mk_ctx(evs), [])
check("② 中止后：已完成的结论仍交回主智能体", "A 的结论：查到 3 条真实数据" in out_abort,
      out_abort[:120].replace("\n", " "))
check("② 中止后：汇总里说明了是中止", "中止" in out_abort)
check("③ 被中止的子任务记成失败（不是「完成」）",
      "（失败" in out_abort and "B 片段" not in out_abort)
check("④ 中止后不再调监督员/质检员", calls["review"] == 0, "review 调用 %d 次" % calls["review"])
check("② 两个子任务都真的起跑过", calls["sub"] >= 2, "sub 调用 %d 次" % calls["sub"])


# ------------------------------------------------- 3. 用户点「停止」（should_stop）
calls2 = {"sub": 0, "review": 0}
stop_ev = threading.Event()


def fake_stop(messages, model, api_key, tools, executor, **kw):
    txt = str((messages or [{}])[-1].get("content") or "")
    should_stop = kw.get("should_stop")
    if "任务C" in txt or "任务D" in txt:
        calls2["sub"] += 1
        stop_ev.set()                # 模拟用户点了「■ 终止」
        if should_stop and should_stop():
            return
        yield ("content", "半截内容")
        return
    calls2["review"] += 1
    yield ("content", '{"pass": true, "score": 9, "issues": []}')


_install_fake(fake_stop)
evs2 = []
ctx2 = _mk_ctx(evs2, should_stop=stop_ev.is_set)
out_stop = sa.run(_mk_args(["C", "D"]), ctx2, [])
check("⑤ 用户点停止：子智能体不再被记成「完成」", "半截内容" not in out_stop, out_stop[:100])
check("⑤ 用户点停止：不再跑监督/质检", calls2["review"] == 0, "review 调用 %d 次" % calls2["review"])


# ------------------------------------------------- 4. 正常跑完（没中止）不受影响
calls3 = {"sub": 0, "review": 0}


def fake_ok(messages, model, api_key, tools, executor, **kw):
    txt = str((messages or [{}])[-1].get("content") or "")
    if "任务E" in txt or "任务F" in txt:
        calls3["sub"] += 1
        yield ("content", "结论：%s 查到了" % ("E" if "任务E" in txt else "F"))
        return
    calls3["review"] += 1
    yield ("content", '{"pass": true, "score": 9, "issues": []}')


_install_fake(fake_ok)
evs3 = []
out_ok = sa.run(_mk_args(["E", "F"]), _mk_ctx(evs3), [])
check("⑥ 正常跑完：两个结论都在", ("结论：E 查到了" in out_ok) and ("结论：F 查到了" in out_ok))
check("⑥ 正常跑完：汇总写「成功 2 / 失败 0」", "成功 2 / 失败 0" in out_ok, out_ok[:80])
check("⑥ 正常跑完：监督员确实跑了", calls3["review"] >= 1, "review 调用 %d 次" % calls3["review"])
check("⑥ 正常跑完：没被误标成中止", "中止" not in out_ok)

_install_fake(_orig_stream)

print("\n=== 结果：通过 %d / 失败 %d ===" % (sum(1 for x in _R if x), sum(1 for x in _R if not x)))
sys.exit(0 if all(_R) else 1)
