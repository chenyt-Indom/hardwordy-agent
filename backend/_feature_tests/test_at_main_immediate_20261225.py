# -*- coding: utf-8 -*-
"""回归测试（2026-12-25 用户要求）：

协作室里 @ 了人（尤其 @主智能体）→ **立刻送达、不排队**，
和 @子智能体 一样马上重新思考并行动。

  · 前端 sandbox.js：回车 / 发送按钮 两条路，@ 了人 → PendingQ.submit(..., {immediate:true})；
    没 @ 人 → 照旧 hold（进「待发送」卡片等这一轮跑完）
  · 后端 main.py room/send：主智能体正在跑（_chat_busy>0）也记 whisper；
    只 @主智能体 且它没在跑 → 不重复记 whisper（前端会直接把这条发给主对话）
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

# ---- 前端 ----
ck("前端·回车路：@ 了人 → immediate",
   "/@\\s*[^\\s@]/.test(t) ? { immediate: true } : { hold: true }" in sandbox)
ck("前端·按钮路：@ 了人 → immediate",
   "/@\\s*[^\\s@]/.test(t) ? { immediate: true } : undefined" in sandbox)
ck("前端·没 @ 人仍然排队（hold 保留）", "{ hold: true }" in sandbox)
ck("前端·主输入框 fromMain 也 @ 了就立刻送达", "return submit(t, /@\\s*[^\\s@]/.test(t) ? { immediate: true } : undefined);" in pendq)

# ---- 后端 ----
ck("后端·room/send 认 _chat_busy>0（主智能体在跑也算在跑）",
   "if mid or _sa_w.active_runs() > 0 or _chat_busy > 0:" in mainpy)
ck("后端·只 @主智能体 且主智能体没在跑 → 不重复 whisper",
   'if _tgt and not _main_run and "主智能体" in _tgt:' in mainpy)
ck("后端·whisper 仍只记一次（同一个 if 块里）",
   mainpy.count("_sa_w.whisper(text, names=(_tgt or None))") == 1)

print("\n通过 %d / 失败 %d" % (_ok, _fail))
sys.exit(1 if _fail else 0)
