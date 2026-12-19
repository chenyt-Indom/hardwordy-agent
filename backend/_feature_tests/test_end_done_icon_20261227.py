# -*- coding: utf-8 -*-
"""回归：每步小勾 / 绿色大圆勾已删；本轮结束改为在时间线末尾接一个「已完成」收尾球（drawEndBall）。"""
import os
import subprocess

ROOT = os.path.abspath(os.path.join(os.path.dirname(__file__), "..", ".."))
JS = os.path.join(ROOT, "frontend", "sandbox.js")


def main():
    src = open(JS, "r", encoding="utf-8").read()
    assert "sbx-donebadge" not in src, "每步小勾徽章应该已经删掉"
    assert "drawDoneBadge" not in src, "旧的每步勾函数应该已经删掉"
    assert "drawEndDone" not in src, "旧的绿色大圆勾函数应该已经删掉（用户嫌难看）"
    assert "sbx-enddone" not in src, "列表里的绿色圆勾结构/样式应该已经删掉"
    assert "roundDone" not in src, "paint 里不该再留 roundDone 相关逻辑"
    # 2026-12-27 补：本轮结束的「已完成」收尾球
    assert "function drawEndBall" in src, "缺少本轮结束的「已完成」收尾球函数"
    assert "drawEndBall(ctx, W, mode, gEnd, tl)" in src, "paint 里没有调用收尾球"
    assert "tl.live === false" in src and "prog[n - 1] >= 1" in src, "收尾球应只在整轮结束、最后一步画完后出现"
    r = subprocess.run(["node", "--check", JS], capture_output=True, text=True, timeout=60)
    assert r.returncode == 0, "sandbox.js 语法错误：\n" + (r.stderr or "")[-2000:]
    print("OK: 每步小勾已移除，本轮结束的「已完成」收尾球已接上，sandbox.js 语法通过")


if __name__ == "__main__":
    main()
