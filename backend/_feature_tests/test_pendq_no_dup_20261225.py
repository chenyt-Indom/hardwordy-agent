# -*- coding: utf-8 -*-
"""回归测试（2026-12-25 用户要求 · 定稿规则）：

@主智能体 的卡片**不自动转达** —— 进「待发送」卡片排队，等老板点 ✈「确认发送」才发；
点 ✈ → sendItem → room/send（mid=busy）→ 主智能体立刻收到并行动。
（旧版「立刻自动转达 relayMain / it.pre」已按用户要求删除）

断言（全在 frontend/pendq.js）：
  1. 没有 relayMain（不再自动转达）
  2. submit 给 @主智能体 卡片打 manual 标记（两处：hold 分支 / busy 分支）
  3. flush 跳过 manual 卡片（不会自动发出去）
  4. sendItem 开头有 pre 兜底（万一有已转达的 → 只收卡片不再发）
  5. 卡片标题仍是「📝 待发送」，✈ 按钮照常渲染
  6. 点 ✈ 走 sendItem → POST room/send（带 mid）+ 送主对话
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


check("没有 relayMain（不再自动转达）", "relayMain" not in src)
check("submit 打 manual 标记（两处）", src.count("it.manual = true") == 2)
check("flush 跳过 manual 卡片", "if (items[i].manual) continue;" in src)
check("flush 仍跳过已预转达卡片", "if (items[i].pre) { items.splice(i, 1); render(); i--; continue; }" in src)
check("sendItem 开头有 pre 兜底（只收卡片不再发）", "if (it.pre) {" in src)
check("卡片标题仍是「待发送」", "📝 待发送 · " in src and "⚡ 已转达" not in src)
check("点发送按钮走 room/send（带 mid）", 'JSON.stringify({ text: it.text, mid: mid })' in src)
check("点发送后送主对话", "window.__sendChatText(it.text)" in src)

try:
    r = subprocess.run(["node", "--check", P], capture_output=True, text=True, timeout=30)
    check("node --check 语法通过", r.returncode == 0)
except Exception as e:  # node 不存在时不算失败
    print("  [SKIP] node --check 不可用:", e)

print("\n通过 %d / 失败 %d" % (ok, fail))
raise SystemExit(1 if fail else 0)
