# -*- coding: utf-8 -*-
"""回归测试（2026-12-25 用户要求 · 改回）：

任务在跑时在协作室发消息 → **照旧进「待发送」卡片排队**（不再 @ 一下就直发）；
但 **@主智能体** 的那条 → 卡片照样留着，同时**立刻转达**给主智能体，
并且主智能体**立刻停下手头这一轮**（流式里每 0.4s 查一次），下一轮开头注入 → 马上行动。

  · 前端 sandbox.js：回车 → submit(t, {hold:true, pingMain:/@主智能体/})；按钮 → submit(t, {pingMain:...})
  · 前端 pendq.js：relayMain（立刻 room/send mid=1）；flush 跳过已预转达的卡片（不重复发）
  · 后端 deepseek_client.py：steer_pending 参数 + 流式里查 + finish=="steer" 直接进下一轮
  · 后端 main.py：_ds_steer_pending 只读探查 + 传给 chat_stream_with_tools
  · 后端 main.py room/send：主智能体在跑（_chat_busy>0）也记 whisper；只 @主智能体 且没在跑 → 不重复记
"""
import os
import sys

ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
sys.path.insert(0, ROOT)

_ok = 0
_fail = 0


def ck(name, cond):
    global _ok, _fail
    if cond:
        _ok += 1
        print("  [OK]", name)
    else:
        _fail += 1
        print("  [NG]", name)


sandbox = open(os.path.join(ROOT, "frontend", "sandbox.js"), encoding="utf-8").read()
pendq = open(os.path.join(ROOT, "frontend", "pendq.js"), encoding="utf-8").read()
mainpy = open(os.path.join(ROOT, "backend", "main.py"), encoding="utf-8").read()
ds = open(os.path.join(ROOT, "backend", "deepseek_client.py"), encoding="utf-8").read()

# ---- 前端：卡片排队恢复 ----
ck("前端·回车路：仍然 hold（进待发送卡片）", "{ hold: true, pingMain: /@\\s*主智能体/.test(t) }" in sandbox)
ck("前端·按钮路：不再 immediate", "immediate: true" not in sandbox)
ck("前端·按钮路：@主智能体 走 pingMain", "window.PendingQ.submit(t, { pingMain: /@\\s*主智能体/.test(t) });" in sandbox)
ck("前端·主输入框 fromMain：恢复排队 + pingMain",
   "return submit(t, { pingMain: /@\\s*主智能体/.test(t) });" in pendq)
ck("前端·pendq 里已经没有 immediate 直发", "immediate" not in pendq)
ck("前端·@主智能体 不再自动转达（旧的自动转达函数已删）", "relayMain" not in pendq)
ck("前端·@主智能体 卡片打 manual 标记（等点发送按钮才发）",
   pendq.count("it.manual = true") == 2)
ck("前端·flush 跳过 manual 卡片（不自动发）", "if (items[i].manual) continue;" in pendq)
ck("前端·flush 跳过已预转达的卡片（不重复发）",
   "if (items[i].pre) { items.splice(i, 1); render(); i--; continue; }" in pendq)
ck("前端·卡片仍显示「待发送」（不改成「已转达」）",
   "⚡ 已转达" not in pendq and "📝 待发送 · " in pendq)
ck("前端·发送按钮对已预转达卡片仍显示（卡片原样保留）", "&& !it.pre" not in pendq)
ck("前端·点发送按钮对 pre 卡片只给「已发送」反馈不重发",
   'it.st = "sent";\n      render();\n      setTimeout' in pendq)

# ---- 后端：流式里立刻响应 ----
ck("后端·chat_stream_with_tools 新增 steer_pending 参数", "steer_pending=None," in ds)
ck("后端·流式分片里查老板中途指令（0.4s 节流）",
   "if steer_pending is not None and (time.time() - _st_chk) > 0.4:" in ds)
ck("后端·命中就 break（finish = \"steer\"）", 'finish = "steer"' in ds)
ck("后端·finish==steer 直接进下一轮（continue）",
   'if finish == "steer":' in ds and '马上按新指令行动")' in ds)
ck("后端·main.py 定义了 _ds_steer_pending", "def _ds_steer_pending() -> bool:" in mainpy)
ck("后端·main.py 把 steer_pending 传进云端循环", "steer_pending=_ds_steer_pending):" in mainpy)
ck("后端·room/send 认 _chat_busy>0（主智能体在跑也算在跑）",
   "if mid or _sa_w.active_runs() > 0 or _chat_busy > 0:" in mainpy)
ck("后端·只 @主智能体 且主智能体没在跑 → 不重复 whisper",
   'if _tgt and not _main_run and "主智能体" in _tgt:' in mainpy)
ck("后端·whisper 仍只记一次（同一个 if 块里）",
   mainpy.count("_sa_w.whisper(text, names=(_tgt or None))") == 1)

print("\n通过 %d / 失败 %d" % (_ok, _fail))
sys.exit(1 if _fail else 0)
