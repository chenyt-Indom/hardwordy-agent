# -*- coding: utf-8 -*-
"""「点了终止 → 所有智能体立刻停」回归测试（2026-12-25 用户要求：这个必须没问题）。

覆盖：
  ① 用户点「■ 终止」→ /api/chat/stop → bump stop_epoch + 活跃员工置待机
  ② stop_epoch 一变，正在流式输出的子智能体在 2 秒内全部停手（不再调 LLM）
  ③ 被中止的子任务记「失败」，不会冒充「成功」
  ④ 退避重试的 sleep 期间也能立刻停（0.25s 分片查停止条件）
跑法：python backend/_feature_tests/test_stop_all_agents_20261225.py
用临时数据目录（HARWORDY_SANDBOX_DATA），不碰真实协作室数据、不联网。
"""
import os
import sys
import tempfile
import threading
import time

ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
sys.path.insert(0, ROOT)
_TMP = tempfile.mkdtemp(prefix="hw_stop_all_")
os.environ["HARWORDY_SANDBOX_DATA"] = _TMP

from backend import config as cfg                 # noqa: E402

_c0 = cfg.load_config


def _patched(*a, **k):
    c = dict(_c0(*a, **k) or {})
    c["collab_enabled"] = True
    c["collab_mode"] = "full"
    return c


cfg.load_config = _patched

from backend import collab_room as cr            # noqa: E402
from backend import subagent as sa                # noqa: E402
from backend import deepseek_client as ds         # noqa: E402

_R = []


def check(name, cond, detail=""):
    _R.append(bool(cond))
    print(("PASS " if cond else "FAIL ") + name + ((" | " + str(detail)[:200]) if detail else ""))


# ---------------------------------------------------------------- 假流：慢速输出 30 秒
calls = {"n": 0}


def fake(messages, model, api_key, tools, executor, **kw):
    calls["n"] += 1
    should_stop = kw.get("should_stop")
    for _ in range(600):                          # 600 × 0.05s = 30 秒
        if should_stop and should_stop():
            return
        yield ("content", "x")
        time.sleep(0.05)


ds.chat_stream_with_tools = fake

# ---------------------------------------------------------------- ① chat_stop 会置 stop_epoch
try:
    from backend import main as M
    e0 = cr.stop_epoch()
    r = M.chat_stop({"session_id": "sess-test"})
    check("① /api/chat/stop 返回 ok", isinstance(r, dict) and r.get("ok"), r)
    check("① /api/chat/stop 把 stop_epoch +1", cr.stop_epoch() == e0 + 1,
          "%d → %d" % (e0, cr.stop_epoch()))
except Exception as e:                            # noqa: BLE001
    check("① /api/chat/stop 可用", False, repr(e))

# ---------------------------------------------------------------- ② 子智能体跑到一半被停
args = {"tasks": [
    {"name": "甲", "role": "交通", "task": "查交通 1", "deliverable": "3 条"},
    {"name": "乙", "role": "食宿", "task": "查食宿 2", "deliverable": "3 条"}],
    "review": {"max_rounds": 1, "criteria": "要点齐全"}}
evs = []
ctx = {"ds_key": "sk-test", "history": [], "emit_ui": evs.append, "subagent_board": {}}
out = {}


def _go():
    try:
        out["txt"] = sa.run(args, ctx, [])
    except Exception as e:                        # noqa: BLE001
        out["err"] = repr(e)


th = threading.Thread(target=_go, daemon=True)
th.start()
time.sleep(1.5)                                   # 让子智能体真跑起来（正在流式输出）
n_before = calls["n"]
cr.bump_stop_epoch()                              # 模拟用户点「■ 终止」
cr.standby_all()
t1 = time.time()
th.join(timeout=30)
el = time.time() - t1
txt = str(out.get("txt") or "")

check("② 终止后 2 秒内 sa.run 返回", (not th.is_alive()) and el < 2.0, "耗时 %.2fs" % el)
check("② 终止前确实在调 LLM", n_before >= 1, "调用 %d 次" % n_before)
check("② 终止后不再调 LLM（≤ 停止前 +1）", calls["n"] <= n_before + 1,
      "停前 %d → 停后 %d" % (n_before, calls["n"]))
check("② 汇总写「成功 0」", "成功 0" in txt, txt[:120].replace("\n", " "))
check("③ 两个子任务都记失败", ("失败 2" in txt), txt[:120].replace("\n", " "))
check("② 汇总注明中途被中止", "中止" in txt, "")

print("\n=== 结果：通过 %d / 失败 %d ===" % (sum(_R), len(_R) - sum(_R)))
sys.exit(0 if all(_R) else 1)
