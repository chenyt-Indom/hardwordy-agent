# -*- coding: utf-8 -*-
"""回归测试（2026-12-25 用户要求 · 老板 @主智能体 没反应）：

根因：主智能体 99% 的时间卡在 spawn_subagents 的等待循环里（等这一批子智能体跑完，
      20:17→20:52 整整 35 分钟没有一次主对话 LLM 调用）。
      上一轮加的 steer 只在**流式输出**时生效（deepseek_client 的 steer_pending），
      等待循环里根本轮不到它 → @主智能体 了只能等整批跑完才有反应。

改法：
  ① subagent.boss_whisper_since(t0)：t0 之后老板有没有给「主智能体」发过话
     （只认 for_main 的 whisper；定向发给别的员工的不算）
  ② _run_impl 的 while pending or futures 循环开头：有 → _boss_break=True → break
  ③ finally 里 pool.shutdown：_boss_break 时**不取消**排队中的子任务（它们还在跑）
  ④ 循环外（finally 之后）：_boss_break → 立刻 return「⏸ 老板中途发话 → 立刻停手回话」
     不再等监督员审核 / 整批收尾；whisper 本身留给 main.py 的 _ds_steer() 下一轮开头注入

运行：python backend/_feature_tests/test_boss_break_wait_20261225.py
"""
import inspect
import os
import sys
import time

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(os.path.dirname(HERE))
if ROOT not in sys.path:
    sys.path.insert(0, ROOT)

from backend import subagent  # noqa: E402

_P = 0
_F = 0
_FAILS = []


def ck(name, cond, detail=""):
    global _P, _F
    if cond:
        _P += 1
        print("  [PASS] %s" % name)
    else:
        _F += 1
        _FAILS.append("%s | %s" % (name, detail))
        print("  [FAIL] %s   %s" % (name, detail))


def main():
    print("== ① boss_whisper_since() 行为 ==")
    bak = list(subagent._WHISPERS)
    try:
        subagent._WHISPERS.clear()
        t0 = time.time()
        time.sleep(0.01)
        subagent.whisper("老板：你回答我，什么时候会派遣中层领导？", names=["主智能体"])
        ck("老板 @主智能体 → 检测到", subagent.boss_whisper_since(t0) is True)
        ck("游标之后（老 whisper 不算）→ False",
           subagent.boss_whisper_since(time.time() + 0.001) is False)

        subagent._WHISPERS.clear()
        t1 = time.time()
        time.sleep(0.01)
        subagent.whisper("只给制表的：表头统一青碧", names=["制表"])
        ck("定向给别的员工 → 不算（主智能体不被打断）",
           subagent.boss_whisper_since(t1) is False)

        subagent._WHISPERS.clear()
        t2 = time.time()
        time.sleep(0.01)
        subagent.whisper("用户消息回声（for_main=False）", names=None, for_main=False)
        ck("用户消息回声（for_main=False）→ 不算",
           subagent.boss_whisper_since(t2) is False)

        subagent._WHISPERS.clear()
        t3 = time.time()
        time.sleep(0.01)
        subagent.whisper("老板：都要", names=None)
        ck("没 @ 人（全员广播）→ 主智能体也算收到", subagent.boss_whisper_since(t3) is True)
    finally:
        subagent._WHISPERS[:] = bak

    print("== ② _run_impl 等待循环接线 ==")
    src = inspect.getsource(subagent._run_impl)
    ck("循环前记下 _boss_seen = time.time()（只认这批开跑之后的 whisper）",
       "_boss_seen = time.time()" in src)
    ck("等待循环里查 boss_whisper_since(_boss_seen)",
       "if boss_whisper_since(_boss_seen):" in src)
    ck("命中 → _boss_break = True 并 break",
       "_boss_break = True" in src and "break" in src)
    try:
        i_chk = src.index("boss_whisper_since(_boss_seen)")
        i_ready = src.index("ready = [sp for sp in pending")
        ck("检查点在循环开头（在 ready 计算之前）", i_chk < i_ready)
    except ValueError:
        ck("检查点在循环开头（在 ready 计算之前）", False, "找不到锚点")

    print("== ③ 叫停时不取消还在跑的子任务 ==")
    ck("pool.shutdown：_boss_break 时只 wait=False（不 cancel_futures）",
       "if _boss_break:" in src and "pool.shutdown(wait=False)" in src)

    print("== ④ 叫停后立刻交还控制权 ==")
    ck("finally 之后有 _boss_break 早退",
       "if _boss_break:" in src and "老板中途发话 → 立刻停手回话" in src)
    try:
        i_fin = src.index("pool shutdown 失败")
        i_ret = src.index("老板中途发话 → 立刻停手回话")
        i_rev = src.index("---- 监督员：审全部交付物")
        ck("早退在 finally 之后、监督员审核之前（不等整批收尾）", i_fin < i_ret < i_rev)
    except ValueError:
        ck("早退在 finally 之后、监督员审核之前（不等整批收尾）", False, "找不到锚点")

    print("== ⑤ whisper 仍由 main.py 的 _ds_steer 下一轮注入（不重复、不丢） ==")
    import io
    mp = os.path.join(ROOT, "backend", "main.py")
    mt = io.open(mp, encoding="utf-8", errors="replace").read()
    ck("main.py 的 _ds_steer 仍在（用 whispers_since(name=主智能体) 注入）",
       "whispers_since(_BOSS_WHISPER_SEEN.get(_bsk2, 0.0)," in mt
       and 'name="主智能体")' in mt)

    print("\n通过 %d / 失败 %d" % (_P, _F))
    if _FAILS:
        print("失败项：")
        for x in _FAILS:
            print("  -", x)
    return 0 if _F == 0 else 1


if __name__ == "__main__":
    sys.exit(main())
