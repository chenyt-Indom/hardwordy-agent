# -*- coding: utf-8 -*-
"""回归：沙箱里「每步小勾」和「本轮结束的绿色大圆勾」都已按用户要求删掉，sandbox.js 语法通过。"""
import os
import subprocess

ROOT = os.path.abspath(os.path.join(os.path.dirname(__file__), "..", ".."))
JS = os.path.join(ROOT, "frontend", "sandbox.js")


def main():
    src = open(JS, "r", encoding="utf-8").read()
    assert "sbx-donebadge" not in src, "每步小勾徽章应该已经删掉"
    assert "drawDoneBadge" not in src, "旧的每步勾函数应该已经删掉"
    assert "drawEndDone" not in src, "绿色大圆勾函数应该已经删掉（用户嫌难看）"
    assert "sbx-enddone" not in src, "列表里的绿色圆勾结构/样式应该已经删掉"
    assert "roundDone" not in src, "paint 里不该再留 roundDone 相关逻辑"
    r = subprocess.run(["node", "--check", JS], capture_output=True, text=True, timeout=60)
    assert r.returncode == 0, "sandbox.js 语法错误：\n" + (r.stderr or "")[-2000:]
    print("OK: 绿色大圆勾已全部移除，sandbox.js 语法通过")


if __name__ == "__main__":
    main()
