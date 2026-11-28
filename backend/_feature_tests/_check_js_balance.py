# -*- coding: utf-8 -*-
"""JS 括号平衡粗检 —— 不启动 node，纯 Python 扫描。

为什么需要它：本机不允许从工具里启动外部程序（node --check 被拒），
但前端语法错会让整个脚本不执行（面板直接打不开），必须有个兜底检查。
它只查 (){}[] 是否配平 + 字符串/注释是否正确闭合，查不出语义错误，
但能抓住绝大多数"少一个括号"的手滑。

跑法：py -3 backend/_feature_tests/_check_js_balance.py
"""
import os
import sys

try:
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")
except Exception:
    pass

_HERE = os.path.dirname(os.path.abspath(__file__))
_ROOT = os.path.dirname(os.path.dirname(_HERE))

# 前一个 token 是这些字符时，后面的 / 是正则开头而不是除号
_REGEX_PREV = set("(,=:[!&|?{};+-*%~^<>")


def check(path):
    with open(path, "r", encoding="utf-8") as f:
        src = f.read()
    stack = []
    pairs = {")": "(", "]": "[", "}": "{"}
    i, n = 0, len(src)
    line = 1
    prev = ""          # 上一个有意义的字符
    errs = []
    while i < n:
        c = src[i]
        if c == "\n":
            line += 1
            i += 1
            continue
        # 行注释
        if c == "/" and i + 1 < n and src[i + 1] == "/":
            j = src.find("\n", i)
            i = n if j < 0 else j
            continue
        # 块注释
        if c == "/" and i + 1 < n and src[i + 1] == "*":
            j = src.find("*/", i + 2)
            if j < 0:
                errs.append("第 %d 行：块注释没闭合" % line)
                break
            line += src.count("\n", i, j)
            i = j + 2
            continue
        # 字符串
        if c in "'\"`":
            q = c
            j = i + 1
            while j < n:
                if src[j] == "\\":
                    j += 2
                    continue
                if src[j] == q:
                    break
                if src[j] == "\n" and q != "`":
                    errs.append("第 %d 行：字符串没闭合（%s）" % (line, q))
                    break
                j += 1
            if j >= n:
                errs.append("第 %d 行：字符串到文件尾都没闭合" % line)
                break
            line += src.count("\n", i, j)
            i = j + 1
            prev = "a"
            continue
        # 正则字面量
        if c == "/" and (prev == "" or prev in _REGEX_PREV):
            j = i + 1
            in_class = False
            ok = False
            while j < n:
                ch = src[j]
                if ch == "\\":
                    j += 2
                    continue
                if ch == "[":
                    in_class = True
                elif ch == "]":
                    in_class = False
                elif ch == "/" and not in_class:
                    ok = True
                    break
                elif ch == "\n":
                    break
                j += 1
            if ok:
                i = j + 1
                while i < n and src[i].isalpha():
                    i += 1
                prev = "a"
                continue
            # 不是正则就当普通字符往下走
        if c in "([{":
            stack.append((c, line))
        elif c in ")]}":
            if not stack:
                errs.append("第 %d 行：多余的 %s" % (line, c))
            else:
                op, ol = stack.pop()
                if op != pairs[c]:
                    errs.append("第 %d 行：%s 和 第 %d 行的 %s 不配对" % (line, c, ol, op))
        if not c.isspace():
            prev = c
        i += 1
    for op, ol in stack:
        errs.append("第 %d 行的 %s 没闭合" % (ol, op))
    return errs


TARGETS = [
    os.path.join(_ROOT, "frontend", "mcp.js"),
    os.path.join(_ROOT, "frontend", "github.js"),
    os.path.join(_ROOT, "frontend", "bootcheck.js"),
]

bad = 0
for p in TARGETS:
    if not os.path.exists(p):
        print("MISS", p)
        bad += 1
        continue
    errs = check(p)
    if errs:
        bad += 1
        print("FAIL", os.path.basename(p))
        for e in errs[:10]:
            print("   -", e)
    else:
        print("PASS", os.path.basename(p))

sys.exit(1 if bad else 0)
