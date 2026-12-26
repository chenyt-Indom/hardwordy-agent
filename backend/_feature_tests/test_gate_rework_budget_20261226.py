# -*- coding: utf-8 -*-
"""回归测试：终检打回后的「返工预算」（backend/main.py，2026-12-26）

用户 2026-12-26 17:0x 报：「明明说已经在写回答了，可迟迟不结束」。
日志证据：53484 那轮 finish=stop 正文 1326 字（答复已显示）之后，
又跑了 46 轮 finish=tool_calls，直到 53770 用户点「终止」才停。
路径：答复 → 交付前终检（main_final_gate）未通过 → 打回 continue → 模型连着跑工具不回头
      → 云端 _gate_stream 默认 max_rounds=500，没有任何上限。

本次改动：
  · GATE_REWORK_MAX_ROUNDS = 10（返工预算）
  · 本地通道：循环开头判 `_round - _gate_rework_at >= GATE_REWORK_MAX_ROUNDS` → 强制 break
  · 云端通道：_gate_stream(msgs, rounds=None)，打回时传 rounds=GATE_REWORK_MAX_ROUNDS
  · 两处打回分支都 logger.warning 留痕

跑法：python test_gate_rework_budget_20261226.py
"""
import io
import os
import sys

sys.stdout = io.TextIOWrapper(sys.stdout.buffer, encoding="utf-8", errors="replace")

ROOT = os.path.dirname(os.path.abspath(__file__))
for _up in range(4):
    if os.path.exists(os.path.join(ROOT, "backend", "main.py")):
        break
    ROOT = os.path.dirname(ROOT)
if ROOT not in sys.path:
    sys.path.insert(0, ROOT)

try:
    from backend import main as M  # noqa: E402
except Exception as _e:  # noqa: BLE001
    print("FAIL  导入 backend.main 失败：%r" % (_e,))
    sys.exit(2)

PASS = 0
FAIL = 0


def ok(name, cond, extra=""):
    global PASS, FAIL
    if cond:
        PASS += 1
        print("PASS  %s  %s" % (name, extra))
    else:
        FAIL += 1
        print("FAIL  %s  %s" % (name, extra))


SRC = open(os.path.join(ROOT, "backend", "main.py"), encoding="utf-8", errors="ignore").read()
LINES = SRC.splitlines()

# ---- A. 常量 ----
ok("A1 GATE_REWORK_MAX_ROUNDS 存在且为 10", getattr(M, "GATE_REWORK_MAX_ROUNDS", None) == 10,
   str(getattr(M, "GATE_REWORK_MAX_ROUNDS", None)))

# ---- B. 本地通道：预算检查在 break 之前 ----
budget_i = next((i for i, l in enumerate(LINES)
                 if "_gate_rework_at is not None" in l and "GATE_REWORK_MAX_ROUNDS" in l), -1)
stop_i = next((i for i, l in enumerate(LINES)
               if "_stop_token.is_set()" in l and i > 10000), -1)
ok("B1 本地通道有返工预算检查", budget_i > 0, "line=%d" % (budget_i + 1))
ok("B2 预算检查排在「每轮开头查终止」之后", 0 < stop_i < budget_i,
   "stop=%d budget=%d" % (stop_i + 1, budget_i + 1))

# 预算块里必须有 break（强制收尾）
blk = "\n".join(LINES[budget_i:budget_i + 10])
ok("B3 预算命中 → break 收尾", "break" in blk and "强制收尾" in blk)

# 打回时记下轮次
set_i = next((i for i, l in enumerate(LINES) if "_gate_rework_at = _round" in l), -1)
ok("B4 终检未通过时记 _gate_rework_at", set_i > 0, "line=%d" % (set_i + 1))
ok("B5 打回分支有 warning 留痕", "final-gate] 第 %d 轮终检未通过" in SRC)

# ---- C. 云端通道 ----
ok("C1 _gate_stream 支持 rounds 参数", "def _gate_stream(msgs, rounds=None):" in SRC)
ok("C2 传了 rounds 就覆盖 max_rounds", "max(1, int(rounds)) if rounds else" in SRC)
ok("C3 云端打回时传预算", "_gate_stream(clean, rounds=GATE_REWORK_MAX_ROUNDS)" in SRC)
ok("C4 云端打回有 warning 留痕", "final-gate] 云端终检未通过" in SRC)

# ---- D. 不破坏原有两条路径 ----
ok("D1 正常调用 _gate_stream(clean) 还在", "\n                _gate_stream(clean)" in SRC)
ok("D2 原有 _todo_gate_should_fire 还在", "_todo_gate_should_fire" in SRC)

print("\n==== 汇总 ====\nPASS=%d  FAIL=%d" % (PASS, FAIL))
sys.exit(1 if FAIL else 0)
