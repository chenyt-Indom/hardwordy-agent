# -*- coding: utf-8 -*-
"""横向协同硬机制 · 复核员独立单测（2026-12-25）

监督员打回时点名要补的 4 条（纯文本 / 零 LLM 调用）：
  A collab_contract_text(me, peers) 含「交通岗 ↔ 景点岗」范例
  B parse_collab_decl(text) 能从三行声明里抽出三行
  C 协同闸门触发条件：单任务不触发 / ≥2 人才可能触发 / 工具调用 ≥2 次才触发 /
    tell_peer·meet 用过就不再触发 / 最多提醒 2 次
    —— 条件表达式是**从 backend/subagent.py 原文抽出后 eval** 的（不是抄一遍）
  D board_text(board, lock) 在 board[sid]["collab"] 存在时显示「协同：…」

运行：python backend/_feature_tests/test_collab_gate_review_20261225.py
退出码 0 = 全过，1 = 有失败
"""
import os
import re
import sys
import threading

try:  # Windows 控制台默认 GBK，打不出「↔」「⚠️」等符号 —— 统一走 UTF-8
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")
except Exception:  # noqa: BLE001
    pass

ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
sys.path.insert(0, ROOT)

from backend import subagent as sa  # noqa: E402

SA_PY = os.path.join(ROOT, "backend", "subagent.py")
SRC = open(SA_PY, encoding="utf-8").read()
_ok = [0, 0]


def ck(name, cond, detail=""):
    if cond:
        _ok[0] += 1
        print("  [PASS] %s" % name)
    else:
        _ok[1] += 1
        print("  [FAIL] %s | %s" % (name, detail))


# ---------- A. 横向协同契约正文 ----------
def t_contract():
    txt = sa.collab_contract_text("交通岗", [("景点岗", "景点票务研究员")])
    ck("A1 含「交通岗 ↔ 景点岗」范例", "交通岗 ↔ 景点岗" in txt, txt[:160])
    ck("A2 写明「只有 1 个同伴也要至少 tell_peer 一次」",
       "只有 1 个同伴也要至少 tell_peer 一次" in txt)
    ck("A3 含三行声明模板", all(k in txt for k in sa.COLLAB_DECL_KEYS))


# ---------- B. 三行声明解析 ----------
def t_parse_decl():
    ans = ("我打算怎么做：先把 7 天路线排出来，再按天算通勤耗时\n"
           "我需要谁给什么：景点岗给每天的先后顺序和预约时段\n"
           "我能给谁什么：给景点岗每天两点之间的地铁耗时")
    got = sa.parse_collab_decl(ans)
    ck("B1 三行都抽到",
       all(k in got for k in ("我打算怎么做", "我需要谁给什么", "我能给谁什么")), got)
    ck("B2 压成一行（无换行，带 ｜ 分隔）", "\n" not in got and "｜" in got, got)
    ck("B3 没有三行声明的废话 → 空串",
       sa.parse_collab_decl("今天天气不错，我查了一下地图。") == "")


# ---------- C. 闸门触发条件（条件表达式取源码原文） ----------
def _gate_fire():
    """把 subagent.py 里闸门 if 的括号内条件原样抽出来编译。
    返回 (fire, expr)；抽不到返回 None。"""
    m = re.search(
        r'if \((len\(specs\) >= 2 and _collab_seen\["n"\] == 0\s*\n'
        r'\s*and len\(used\) >= 2 and _gate_nag\["n"\] < 2)\):', SRC)
    if not m:
        return None
    expr = " ".join(m.group(1).split())
    code = compile(expr, "<gate-condition>", "eval")

    def fire(specs, collab_seen, used, gate_nag):
        ns = {"specs": specs, "_collab_seen": {"n": collab_seen},
              "used": used, "_gate_nag": {"n": gate_nag}}
        return bool(eval(code, {"__builtins__": {"len": len}}, ns))  # noqa: S307

    return fire, expr


def _sim(fire, n_specs, rounds=8):
    """照 subagent.py:4898-4903 的写法跑：每轮调 1 次工具 → 条件成立就提醒 1 次。"""
    used, collab, nag = [], 0, 0
    for _ in range(rounds):
        used.append("web_search")
        if fire(["x"] * n_specs, collab, used, nag):
            nag += 1
    return nag


def t_gate():
    f = _gate_fire()
    ck("C0 能从 subagent.py 原文抽出闸门条件", f is not None)
    if not f:
        return
    fire, expr = f
    print("       条件原文：%s" % expr)
    ck("C1 单任务（specs=1）永不触发",
       _sim(fire, 1) == 0 and not fire(["a"], 0, ["x", "y"], 0))
    ck("C2 同批 2 人、没交流过 → 触发", fire(["a", "b"], 0, ["x", "y"], 0) is True)
    ck("C3 只调过 1 次工具 → 还不触发", fire(["a", "b"], 0, ["x"], 0) is False)
    ck("C4 已 tell_peer / meet 过（_collab_seen>0）→ 不再触发",
       fire(["a", "b"], 1, ["x", "y"], 0) is False)
    ck("C5 最多提醒 2 次（跑 8 轮也只提醒 2 次）", _sim(fire, 2) == 2, _sim(fire, 2))
    ck("C6 已提醒 2 次 → 条件为假", fire(["a", "b"], 0, ["x", "y"], 2) is False)
    ck("C7 计数接线：tell_peer / meet 才累加 _collab_seen",
       re.search(r'if tname in \("tell_peer", "meet"\):\s*\n\s*_collab_seen\["n"\] \+= 1',
                 SRC) is not None)
    ck("C8 触发即 _gate_nag+1 并拼上【协同闸门】文案",
       re.search(r'_gate_nag\["n"\] \+= 1\s*\n\s*res = \("⚠️【协同闸门】', SRC) is not None)


# ---------- D. 进度板显示 collab ----------
def t_board():
    lock = threading.Lock()
    board = {"s1": {"name": "景点岗", "role": "票务研究员", "state": "run", "t": 2,
                    "collab": "我打算怎么做：先排顺序 ｜ 我需要谁给什么：通勤耗时 ｜ 我能给谁什么：时段",
                    "task": "查景点"}}
    out = sa.board_text(board, lock)
    ck("D1 有 collab → 显示「协同：…」", "协同：" in out and "我打算怎么做" in out, out)
    ck("D2 有 collab 时不再重复显示「负责：」", "负责：" not in out, out)
    board["s2"] = {"name": "交通岗", "role": "交通研究员", "state": "run", "t": 1, "task": "排路线"}
    out2 = sa.board_text(board, lock)
    ck("D3 没 collab 的成员仍退回「负责：」", "负责：排路线" in out2, out2)


def main():
    for fn in (t_contract, t_parse_decl, t_gate, t_board):
        print("· %s" % fn.__name__)
        fn()
    print("通过 %d / 失败 %d" % (_ok[0], _ok[1]))
    return 0 if _ok[1] == 0 else 1


if __name__ == "__main__":
    sys.exit(main())
