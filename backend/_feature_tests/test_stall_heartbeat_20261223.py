# -*- coding: utf-8 -*-
"""卡死误判修复 · 实跑验证（2026-12-23，修订版 v2）

验证「中层领导在等组员交差时，心跳会刷新进度板时间戳 t，不会被自动巡检判成卡死中止」：

  A 等待不被误判：sa._STALL_SEC=20，组长通过 sa.run 调 spawn_subagents 派 2 个组员；
    组员 fake 流「慢但在干活」（每 2 秒 yield 一片 thinking = 刷新自己的进度板 t），
    拖 42s / 48s 才给结论 → 组长 is_aborted(组长)==False 且汇总含两份结论、成功 2 / 失败 0；
  B 心跳刷新 board t：等待期间每 0.5s 采样 board['lead-1']['t']，
    断言单调递增、delta 约 48s（> 2×_STALL_SEC）；
  C 真卡死仍被中止：一个组员 fake 流纯 sleep（不 yield 任何片）→ 进度板 t 不动 →
    is_aborted(该组员)==True；60s 宽限走完后结果记 timeout「卡死超时」；
    同批正常组员照常交差、组长没被误判；
  D 回归：python test_subagent_abort_20261230.py → exit 0、失败 0。

v2 相对 v1 的修正（上一轮复核打回点）：
  ① 假流分流改用 **system_prompt 开头** 精确判定。v1 用「'监督员' in sp / '质检员' in sp」
     → 组员自己的 system prompt 里也出现「监督员 / 质检员」字样，被误当成审核员；
     而且「开工会议」的 prompt（'你是主智能体，正在主持开工会议'）掉进「卡死组员」分支
     睡了 28s，把整批拖住 —— A2/A3 拿不到组员结论的根因。
  ② C 段做批次隔离（clear_abort + 清巡视冷却 + 换全新 board / 全新员工名），并把
    _STALL_SEC 设为 20（> 等待循环 / 心跳周期 15s）。v1 设 6s 小于心跳周期 15s，
    后台巡视线程（_patrol_loop → _patrol_once，25s 一次）会把「正在等组员、心跳刚刷过」
    的组长当成「25 秒无进展」误杀（组长Y 被 abort）—— 经实跑 + traceback 确认：
    这是 **测试参数不自洽造成的污染**，不是生产缺陷（生产 _STALL_SEC=480 ≫ 心跳 15s）。
  ③ D 段 subprocess.run 加 encoding="utf-8", errors="replace"（v1 在 GBK 下解码崩溃）。

跑法（系统 Python）：
  C:\\Users\\19853\\AppData\\Local\\Programs\\Python\\Python314\\python.exe ^
      backend\\_feature_tests\\test_stall_heartbeat_20261223.py

用临时数据目录（HARWORDY_SANDBOX_DATA），不碰真实协作室数据、不联网、不改生产代码。
总耗时约 2.5 分钟：A/B ~48s + C ~95s + D ~5s。
"""
import os
import re
import subprocess
import sys
import tempfile
import threading
import time

ROOT = r"D:\local-multimodal-src"
sys.path.insert(0, ROOT)
os.environ["HARWORDY_SANDBOX_DATA"] = tempfile.mkdtemp(prefix="hw_stall_hb_")

from backend import collab_room as cr          # noqa: E402
from backend import subagent as sa             # noqa: E402
from backend import deepseek_client as ds      # noqa: E402

_R = []


def check(name, cond, detail=""):
    _R.append(bool(cond))
    print(("PASS " if cond else "FAIL ") + name + ((" | " + str(detail)) if detail else ""))


# ============================================================ 公共：假流（按 system_prompt 开头精确分流）
_REVIEW_JSON = ('{"pass": true, "score": 9, "issues": [], "confidence": 0.9, '
                '"cannot_verify": [], "rigor": "ok"}')
_QC_JSON = ('{"pass": true, "score": 9, "issues": [], "confidence": 0.9, '
            '"cannot_verify": [], "rigor": "ok"}')
_FINAL_JSON = '{"agree": true, "note": "同意质检员结论", "action": "pass"}'
# 一片 thinking ≥140 字 → _flush_think 立刻刷 _ev("think") → 刷新该组员自己的 board t
_THINK = ("还在推进中：正在核对数据来源、比对上一轮结果、检查有没有遗漏、确认口径一致。" * 3)
_CONCL = {
    "组员A": "结论A：查到了 3 条真实数据",
    "组员B": "结论B：也查到了 2 条真实数据",
    "正常组员": "结论正常组员：正常干活查到 4 条真实数据",
}


def _kind_of(sp: str) -> str:
    """只看 system_prompt 的**开头**分流（不看『包含』）。"""
    sp = sp or ""
    if sp.startswith("你是「监督员」"):
        return "review"
    if sp.startswith("你是「质检员」"):
        return "qc"
    if sp.startswith("你是主智能体，正在主持开工会议"):
        return "meeting"
    if sp.startswith("你是主智能体，正在和质检员做"):
        return "final"
    m = re.match(r"你是主智能体派出的子智能体「(.+?)」", sp)
    if m:
        return "member:" + m.group(1)
    return "other"


def _fake(delays, hang_name=None, hang_sec=0):
    """delays: {组员名: 拖多少秒}。

    组员是「慢但在干活」：每 2 秒 yield 一片 thinking（刷新自己 board 的 t），最后给结论；
    hang_name 那位是「真卡死」：纯 time.sleep，不 yield 任何片 → board t 永远不动。
    """
    def fake(messages, model, api_key, tools, executor, **kw):
        sp = str(kw.get("system_prompt") or "")
        k = _kind_of(sp)
        if k == "review":
            yield ("content", _REVIEW_JSON)
            return
        if k == "qc":
            yield ("content", _QC_JSON)
            return
        if k == "meeting":
            yield ("content", "主智能体：授权开工，按分工推进。")
            return
        if k == "final":
            yield ("content", _FINAL_JSON)
            return
        if k.startswith("member:"):
            nm = k.split(":", 1)[1]
            if hang_name and nm == hang_name:
                time.sleep(hang_sec)          # 纯 sleep：一片都不 yield → 心跳停摆
                yield ("content", "（卡死组员居然回来了）")
                return
            end = time.time() + float(delays.get(nm, 0) or 0)
            while time.time() + 2.0 < end:
                time.sleep(2.0)
                yield ("thinking", _THINK)
            if end > time.time():
                time.sleep(end - time.time())
            yield ("content", _CONCL.get(nm, "结论%s：完成" % nm))
            return
        yield ("content", "（其他调用）" + k)
    return fake


def _mk_lead_ctx(board, evs, lives, cid, cname):
    return {"ds_key": "sk-test", "subagent": {"id": cid, "name": cname},
            "subagent_board": board, "emit_ui": evs.append, "emit_live": lives.append,
            "history": []}


def _mk_args(tasks):
    return {"tasks": tasks, "review": {"max_rounds": 1, "criteria": "要点齐全"}}


# ============================================================ A + B
print("=" * 70)
print("【A】等待不被误判 + 【B】心跳刷新 board t")
print("=" * 70)

# _STALL_SEC 必须 > 等待循环 / 心跳周期 15s（否则 25s 一次的巡视线程会把刚刷过心跳的组长误杀）
sa._STALL_SEC = 20
print("sa._STALL_SEC =", sa._STALL_SEC, "(> 等待循环/心跳周期 15s)")

cr.upsert_member("组长X", role="中层领导", task="等组员", gen=cr.room_gen(),
                 group="G1", lead="主智能体", tier="lead")
print("caller_is_lead(组长X):", bool(sa.caller_is_lead({"subagent": {"name": "组长X"}}, "组长X")))

board = {"lead-1": {"id": "lead-1", "name": "组长X", "state": "run",
                    "t": time.time(), "role": "中层领导"}}
sa._STAFF["board"] = board
evs, lives = [], []
ctx = _mk_lead_ctx(board, evs, lives, "lead-1", "组长X")

# 组员 A 拖 42s、组员 B 拖 48s（都在 20s 阈值之上；B 的单次等待 delta 约 48s > 2×20）
ds.chat_stream_with_tools = _fake({"组员A": 42, "组员B": 48})

samples = []
stop_s = threading.Event()


def _sampler():
    while not stop_s.is_set():
        try:
            samples.append(float(board["lead-1"].get("t") or 0))
        except Exception:                                  # noqa: BLE001
            pass
        time.sleep(0.5)


_th = threading.Thread(target=_sampler, daemon=True)
_th.start()

t0 = time.time()
out = sa.run(_mk_args([
    {"name": "组员A", "role": "研究员", "task": "慢慢查A：一件事", "deliverable": "要点"},
    {"name": "组员B", "role": "研究员", "task": "慢慢查B：另一件", "deliverable": "要点"},
]), ctx, [])
elapsed = time.time() - t0
stop_s.set()
_th.join(timeout=2)

print("elapsed %.1fs" % elapsed)
print("OUT>>>", out[:700].replace("\n", " | "))
delta = float(board["lead-1"]["t"]) - t0
print("board['lead-1']['t'] delta: %.2fs" % delta)
print("is_aborted: 组长X=%s 组员A=%s 组员B=%s" % (
    sa.is_aborted("组长X"), sa.is_aborted("组员A"), sa.is_aborted("组员B")))
print("samples n=%d  first=%.2f last=%.2f" % (
    len(samples), samples[0] - t0 if samples else -1,
    samples[-1] - t0 if samples else -1))

check("A1 组长没被误判卡死（is_aborted(组长X)==False）", sa.is_aborted("组长X") is False)
check("A2 汇总含组员A 的结论", "结论A：查到了 3 条真实数据" in out)
check("A3 汇总含组员B 的结论", "结论B：也查到了 2 条真实数据" in out)
check("A4 汇总写「成功 2 / 失败 0」", "成功 2 / 失败 0" in out,
      [x for x in out.split("\n") if "成功" in x][:1])
check("A5 组长等待时长 > _STALL_SEC（真等超了阈值）", elapsed > sa._STALL_SEC,
      "elapsed=%.1fs > %ds" % (elapsed, sa._STALL_SEC))
check("A6 两个慢组员都没被误判卡死（is_aborted==False）",
      sa.is_aborted("组员A") is False and sa.is_aborted("组员B") is False)

# B：心跳单调递增 + delta 远大于 _STALL_SEC
mono = all(samples[i] <= samples[i + 1] for i in range(len(samples) - 1))
check("B1 board['lead-1']['t'] 采样单调递增", mono and len(samples) >= 5, "n=%d" % len(samples))
check("B2 心跳 delta 远大于 _STALL_SEC（> 2×）", delta > sa._STALL_SEC * 2,
      "delta=%.2fs, 2×_STALL_SEC=%ds" % (delta, sa._STALL_SEC * 2))
check("B3 等待期间 t 被刷新过（末次采样 > 首次采样 + 5s）",
      len(samples) >= 2 and (samples[-1] - samples[0]) > 5.0,
      "first=%.2f last=%.2f" % (samples[0] - t0, samples[-1] - t0))

# ============================================================ C
print()
print("=" * 70)
print("【C】真卡住不中止、只重排 2 次后超时跳过（批次隔离：清中止标记 / 清巡视冷却 / 全新 board + 全新员工名）")
print("=" * 70)

sa.clear_abort()                                       # 清掉 A 段残留的中止标记
try:
    sa._PATROL["helped"].clear()                       # 清掉巡视「300s 内不重复」冷却
except Exception:                                      # noqa: BLE001
    pass

board2 = {"lead-2": {"id": "lead-2", "name": "组长Y", "state": "run",
                     "t": time.time(), "role": "中层领导"}}
sa._STAFF["board"] = board2
cr.upsert_member("组长Y", role="中层领导", task="等组员", gen=cr.room_gen(),
                 group="G2", lead="主智能体", tier="lead")
evs2, lives2 = [], []
ctx2 = _mk_lead_ctx(board2, evs2, lives2, "lead-2", "组长Y")

HANG = 320      # 2026-12-24 改：不中止 —— 软处理(60s)+重排×2(各60s)=20+180=200 → 320 秒足够走完「超时跳过」
ds.chat_stream_with_tools = _fake({"正常组员": 4}, hang_name="卡死组员", hang_sec=HANG)

t1 = time.time()
out2 = sa.run(_mk_args([
    {"name": "卡死组员", "role": "研究员", "task": "卡死组员：纯 sleep 不动", "deliverable": "要点"},
    {"name": "正常组员", "role": "研究员", "task": "慢慢查A：正常干活", "deliverable": "要点"},
]), ctx2, [])
elapsed2 = time.time() - t1

print("elapsed %.1fs" % elapsed2)
print("OUT>>>", out2[:700].replace("\n", " | "))
print("is_aborted: 卡死组员=%s 组长Y=%s 正常组员=%s" % (
    sa.is_aborted("卡死组员"), sa.is_aborted("组长Y"), sa.is_aborted("正常组员")))

check("C1 卡住组员**没有被中止**（is_aborted(卡死组员)==False）",
      sa.is_aborted("卡死组员") is False)
check("C2 结果含「等待超时」（不再等它，但没中止）",
      ("等待超时" in out2) or ("timeout" in out2),
      [x for x in out2.split("\n") if "超时" in x or "timeout" in x][:2])
check("C2b 发过「停止当前任务、重新安排」指令（重排）",
      ("重新安排" in out2) or ("重排" in out2),
      [x for x in out2.split("\n") if "重排" in x or "重新安排" in x][:2])
check("C3 正常组员照常交差（没被连坐）", "结论正常组员：正常干活查到 4 条真实数据" in out2)
check("C4 组长Y 没被误判卡死", sa.is_aborted("组长Y") is False)
check("C5 宽限段跑完（elapsed > _STALL_SEC+60）", elapsed2 > sa._STALL_SEC + 60,
      "elapsed=%.1fs, 阈值=%ds" % (elapsed2, sa._STALL_SEC + 60))
check("C6 正常组员没被误判中止", sa.is_aborted("正常组员") is False)

# ============================================================ D
print()
print("=" * 70)
print("【D】回归：test_subagent_abort_20261230.py")
print("=" * 70)

_reg = os.path.join(ROOT, "backend", "_feature_tests", "test_subagent_abort_20261230.py")
_p = subprocess.run([sys.executable, _reg], capture_output=True, text=True,
                    encoding="utf-8", errors="replace", timeout=300)
print(_p.stdout[-1500:])
if _p.stderr.strip():
    print("STDERR>>>", _p.stderr[-600:])
check("D1 回归脚本 exit 0", _p.returncode == 0, "rc=%s" % _p.returncode)
check("D2 回归脚本「失败 0」", "失败 0" in _p.stdout,
      [x for x in _p.stdout.split("\n") if "结果" in x][:1])

print()
print("=== 结果：通过 %d / 失败 %d ===" % (sum(1 for x in _R if x), sum(1 for x in _R if not x)))
sys.exit(0 if all(_R) else 1)
