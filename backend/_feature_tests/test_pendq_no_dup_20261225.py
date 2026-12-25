# -*- coding: utf-8 -*-
"""回归测试（2026-12-25 用户报 bug）：「待发送」卡片明明已经发出去了，点 ✈ 又发一次。

根因：@主智能体 的卡片走 relayMain 立刻转达（room/send mid=1），但卡片仍是 st="wait"、
      标题还写「📝 待发送」，✈ 按钮还在；用户点 ✈ → sendItem 再发一遍 → 重复。

修法（全在 frontend/pendq.js）：
  1. relayMain 设 it.pre=true 后立刻 render()，卡片改标「⚡ 已转达（主智能体已收到）」
  2. pre 的卡片不再渲染 ✈ 按钮（条件 it.st === "wait" && !it.pre）
  3. sendItem 开头兜底：it.pre → 只收起卡片，绝不再发第二遍
  4. saveEdit：pre 的卡片编辑后也 room/update（改完能同步给主智能体）
"""
import os
import subprocess

ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
P = os.path.join(ROOT, "frontend", "pendq.js")

src = open(P, encoding="utf-8").read()
ok = 0
fail = 0


def check(name, cond):
    global ok, fail
    if cond:
        ok += 1
        print("  [OK]", name)
    else:
        fail += 1
        print("  [FAIL]", name)


check("卡片 pre 时改标「⚡ 已转达（主智能体已收到）」", "⚡ 已转达（主智能体已收到）· " in src)
check("✈ 按钮只在 待发送 且 未转达 时渲染", '(it.st === "wait" && !it.pre' in src)
check("sendItem 开头有 pre 兜底（只收卡片不再发）", "if (it.pre) {" in src and "只收起卡片" in src)
check("relayMain 设 pre 后立刻 render()", "it.pre = true;\n    render();" in src)
check("saveEdit 对 pre 卡片也 room/update", 'if (it.st === "sent" || it.pre) {' in src)
check("flush 仍跳过已预转达卡片", "if (items[i].pre) { items.splice(i, 1); render(); i--; continue; }" in src)

try:
    r = subprocess.run(["node", "--check", P], capture_output=True, text=True, timeout=30)
    check("node --check 语法通过", r.returncode == 0)
except Exception as e:  # node 不存在时不算失败
    print("  [SKIP] node --check 不可用:", e)

print("\n通过 %d / 失败 %d" % (ok, fail))
raise SystemExit(1 if fail else 0)
