# -*- coding: utf-8 -*-
"""回归测试：2026-12-26 两道「收尾闸」（backend/main.py）

用户 2026-12-26 报的两次异常收尾：
  · 16:20 那轮「问完没有结束、还要我手动终止」——
      16:22:14 有人点了「立即重启」，把正在等模型返回的那一轮直接掐断了；
      → 收尾闸①：`selfdev_apply_restart` 在 restart() 之前等 `_chat_busy` 归零，
        最多 120 秒（每 0.5 秒看一次）；超时就不重启，返回 {"ok": False, "error": "..."}。
  · 16:22 那轮「答完没收工、又跑了 6 轮工具」——
      break 之前没有「还有没做完的事」的拦截；
      → 收尾闸②：break 之前判「未完成信号」（_todo_pending_signals），
        首次命中且还有轮次 → 不 break，记 _todo_gate_done = True 并催办一轮；
        置位后不再触发、轮次超限时放行。

跑法：python test_finish_gates_20261226.py
安全：只调纯函数 + 打桩 `selfdev.restart` / 写盘类函数 —— **不会**真的重启服务、不写盘。
"""
import io
import os
import sys
import time

sys.stdout = io.TextIOWrapper(sys.stdout.buffer, encoding="utf-8", errors="replace")

ROOT = os.path.dirname(os.path.abspath(__file__))
for _up in range(4):          # 放在 backend/_feature_tests 下也能找到项目根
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


def ok(name, cond, detail=""):
    global PASS, FAIL
    if cond:
        PASS += 1
        print("PASS  %s  %s" % (name, detail))
    else:
        FAIL += 1
        print("FAIL  %s  %s" % (name, detail))


def _set_busy(n):
    """直接改模块级计数 _chat_busy（_wait_chat_idle_for_restart 读的就是它）。"""
    M._chat_busy = int(n)


def _stub(obj, name, val):
    """打桩并记下原值，便于 finally 里还原。"""
    old = getattr(obj, name)
    setattr(obj, name, val)
    return old


# ═══════════════════════════════════════════════════════════════════
# 闸②：有未完成项不许收工
# ═══════════════════════════════════════════════════════════════════
print("\n==== 闸② 有未完成项不许收工（_todo_pending_signals / _todo_gate_should_fire） ====")

# A1 信号 S1（text）：明确没做完的表述 → 命中
sig = M._todo_pending_signals("三份报表做完两份，下一步我来核对剩下的数据。")
ok("A1 未完成表述命中 text 信号", bool(sig) and sig[0].startswith("text:"), sig)

# A2 正常答复（没有未完成表述）→ 不误报
sig = M._todo_pending_signals("三份报表已全部做好并核对完毕，文件在 data/报表.xlsx。")
ok("A2 正常答复不误报", sig == [], sig)

# A3 信号 S2（tool_error）：上一轮有工具失败、答复里没交代 → 命中
sig = M._todo_pending_signals("报表已经放到 data/报表.xlsx 了。", last_round_err=2)
ok("A3 上一轮工具失败且答复未交代 → tool_error 信号",
   len(sig) == 1 and sig[0] == "tool_error:2", sig)

# A4 答复里已经交代过失败（「报错/失败」）→ 不算 S2
sig = M._todo_pending_signals("搜索那步报错了，我换关键词重试后拿到了结果，如下。", last_round_err=1)
ok("A4 已交代工具失败 → 不触发 tool_error 信号", sig == [], sig)

# A5 闸②判定：命中信号 + 还有轮次 → 拦住（不 break）
fire, sig = M._todo_gate_should_fire(False, 3, 40, "还有两项待办没跑，我接下来做。", 0)
ok("A5 命中信号且轮次未超限 → 拦住（不 break）", fire is True and bool(sig), sig)

# A6 闸②判定：没信号 → 放行（正常 break）
fire, sig = M._todo_gate_should_fire(False, 3, 40, "全部做完了，这是结果。", 0)
ok("A6 无未完成信号 → 放行", fire is False and sig == [], sig)

# A7 一次性：已经拦过一次（_todo_gate_done=True）→ 不再触发，防死循环
fire, sig = M._todo_gate_should_fire(True, 4, 40, "还有一项待办没跑。", 0)
ok("A7 已置位 _todo_gate_done → 不再触发", fire is False, sig)

# A8 轮次超限 → 放行（哪怕命中信号）
fire, sig = M._todo_gate_should_fire(False, 39, 40, "还有一项待办没跑。", 0)
ok("A8 _round+1 >= _max_rounds（到顶）→ 放行", fire is False, sig)
fire2, _ = M._todo_gate_should_fire(False, 38, 40, "还有一项待办没跑。", 0)
ok("A8b 到顶前一轮（_round+1 < _max_rounds）仍可拦", fire2 is True)

# A9 状态机模拟：照着轮次循环里 _todo_gate_done 的用法跑一遍
#   第 3 轮命中 → 拦住并置位 → 第 4 轮再命中也不再拦 → break 放行
gate_done = False
fired_at = []
for rnd in (3, 4, 5):
    fire, _ = M._todo_gate_should_fire(gate_done, rnd, 40, "还有待办没做。", 0)
    if fire:
        gate_done = True
        fired_at.append(rnd)
        continue                                   # 不 break，催办一轮
    break                                          # 本轮无工具调用，得到最终答复
ok("A9 一次生成只拦一次（第 3 轮拦 → 第 4 轮放行 break）",
   gate_done is True and fired_at == [3], fired_at)

# A10 源码结构断言：闸②确实写在 break 之前，且置位 _todo_gate_done 后才 continue
_src = open(os.path.join(ROOT, "backend", "main.py"), encoding="utf-8").read()
_i_gate = _src.find("_todo_gate_should_fire(\n                    _todo_gate_done")
_i_break = _src.find("break  # 本轮无工具调用，得到最终答复")
_i_done = _src.find("_todo_gate_done = True")
ok("A10 源码：闸②在 break 之前、且置位后才 continue",
   _i_gate > 0 and _i_break > 0 and _i_gate < _i_done < _i_break,
   "gate@%d done@%d break@%d" % (_i_gate, _i_done, _i_break))

# ═══════════════════════════════════════════════════════════════════
# 闸①：重启前等本轮收尾
# ═══════════════════════════════════════════════════════════════════
print("\n==== 闸① 重启前等本轮收尾（_wait_chat_idle_for_restart / selfdev_apply_restart） ====")

# B1 不忙（_chat_busy==0）→ 一秒都不等，直接放行
_set_busy(0)
idle, waited, busy = M._wait_chat_idle_for_restart()
ok("B1 _chat_busy==0 → 不等直接放行", idle is True and waited == 0.0 and busy == 0,
   (idle, waited, busy))

# B2 忙且一直不归零 → 超时返回「未空闲」（把超时改短，测试不必等 120 秒）
_set_busy(1)
_t0 = time.time()
idle, waited, busy = M._wait_chat_idle_for_restart(timeout_s=0.06, poll_s=0.01)
_dt = time.time() - _t0
ok("B2 _chat_busy>0 一直不归零 → 超时判未空闲", idle is False and busy == 1 and _dt >= 0.05,
   "idle=%s busy=%s 实等%.2fs" % (idle, busy, _dt))

# B3 忙、但每 0.5 秒有一轮收尾 → 等到归零再放行（假 sleep，不真等）
_real_sleep = M.time.sleep
_set_busy(2)


def _fake_sleep(sec):
    _set_busy(max(0, M._chat_busy - 1))       # 模拟「每轮收尾 _chat_busy 减 1」


M.time.sleep = _fake_sleep
try:
    idle, waited, busy = M._wait_chat_idle_for_restart()
finally:
    M.time.sleep = _real_sleep
    _set_busy(0)
ok("B3 等 _chat_busy 归零后再放行（2 次轮询 = 1.0 秒）",
   idle is True and abs(waited - 1.0) < 1e-9 and busy == 0, (idle, waited, busy))

# B4 / B5 端点行为：selfdev.restart 全程打桩，绝不真重启、也不写盘
print("-- 端点 /api/selfdev/apply_restart（selfdev.restart 打桩） --")
_calls = {"restart": 0}
_old = []
try:
    from backend import bootgate as _bg
    from backend import handoff as _hdy
except Exception as _e:  # noqa: BLE001
    _bg = _hdy = None
    print("（提示）bootgate/handoff 导入失败：%r —— 跳过写盘类打桩" % (_e,))

_old.append((M.selfdev, "verify_import", _stub(M.selfdev, "verify_import", lambda: {"ok": True})))
_old.append((M.selfdev, "restart", _stub(
    M.selfdev, "restart",
    lambda: (_calls.__setitem__("restart", _calls["restart"] + 1) or
             {"ok": True, "restarted": "STUB-不真重启"}))))
_old.append((M, "_version_autosnapshot", _stub(M, "_version_autosnapshot", lambda *a, **k: None)))
if _bg is not None:
    _old.append((_bg, "mark_restart", _stub(_bg, "mark_restart", lambda *a, **k: {"auto_iter": False})))
    _old.append((_hdy, "snapshot", _stub(_hdy, "snapshot", lambda *a, **k: None)))

try:
    # B4 _chat_busy==0 → 正常走 selfdev.restart()
    _set_busy(0)
    r = M.selfdev_apply_restart({"src": "manual"})
    ok("B4 _chat_busy==0 → 正常走 selfdev.restart()",
       isinstance(r, dict) and r.get("ok") is True and _calls["restart"] == 1, r)

    # B5 _chat_busy>0 → 等不到就**不重启**，返回 error（把超时改短到 0.05 秒）
    _old.append((M, "RESTART_GATE_WAIT_S", _stub(M, "RESTART_GATE_WAIT_S", 0.05)))
    _old.append((M, "RESTART_GATE_POLL_S", _stub(M, "RESTART_GATE_POLL_S", 0.01)))
    _set_busy(1)
    r = M.selfdev_apply_restart({"src": "ready"})
    _err = str((r or {}).get("error") or "")
    ok("B5 _chat_busy>0 等不到归零 → 不重启、返回 error",
       isinstance(r, dict) and r.get("ok") is False
       and "收尾" in _err and "_chat_busy=1" in _err and _calls["restart"] == 1,
       r)
finally:
    for obj, name, old in reversed(_old):
        setattr(obj, name, old)
    _set_busy(0)

# B6 源码结构断言：闸①写在 _pend.clear() / selfdev.restart() 之前
_i_wait = _src.find("_wait_chat_idle_for_restart()")
_i_pend = _src.find("    _pend.clear()\n    return selfdev.restart()")
ok("B6 源码：闸①在 _pend.clear() / selfdev.restart() 之前",
   _i_wait > 0 and _i_pend > _i_wait, "wait@%d clear+restart@%d" % (_i_wait, _i_pend))

print("\n==== 汇总 ====")
print("PASS=%d  FAIL=%d" % (PASS, FAIL))
sys.exit(1 if FAIL else 0)
