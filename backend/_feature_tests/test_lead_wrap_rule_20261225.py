# -*- coding: utf-8 -*-
"""回归：中层领导自动建组按需判定 + 分工粒度规则（2026-12-25 用户要求）

用户原话：
  「会不会什么时候都乱分配中层领导？……执行前周密思考怎么分工效率以及质量最高然后再安排分配；
    不要把很多件事或复杂的事交给一个子智能体单独干，可以派多个职能一样的共同协作，
    但也不要什么事（一个智能体完全能够胜任而且很容易的事）都拆的很细分给很多个智能体。」

验的东西：
  ① should_wrap_leads：small 的 3~5 条小活不建组；large / medium≥4 / ≥6 条才建组
  ② _need_wrap 真的走 should_wrap_leads（不再是写死的 len>=4）
  ③ 系统提示 + 工具描述里加了「派活前先想清分工」「别把多件事压给一个人」「别把小事拆碎」
"""
import io
import os
import sys

ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
if ROOT not in sys.path:
    sys.path.insert(0, ROOT)

_OK = 0
_NG = 0


def ck(name, cond, extra=""):
    global _OK, _NG
    if cond:
        _OK += 1
        print("  [PASS]", name)
    else:
        _NG += 1
        print("  [FAIL]", name, extra)


def _read(rel):
    return io.open(os.path.join(ROOT, rel), encoding="utf-8").read()


def t_rule():
    print("\n① should_wrap_leads：按规模判定，不按条数硬套")
    from backend.subagent import should_wrap_leads as sw

    ck("small × 4 条 → 不建组（以前会硬套）", sw(4, "small") is False)
    ck("small × 5 条 → 不建组", sw(5, "small") is False)
    ck("small × 6 条 → 建组（条数太多要人协调）", sw(6, "small") is True)
    ck("medium × 3 条 → 不建组", sw(3, "medium") is False)
    ck("medium × 4 条 → 建组", sw(4, "medium") is True)
    ck("large × 3 条 → 建组", sw(3, "large") is True)
    ck("large × 2 条 → 不建组（2 条及以下不套中层）", sw(2, "large") is False)
    ck("large × 1 条 → 不建组", sw(1, "large") is False)
    ck("空 / None 安全", sw(0, None) is False)


def t_source():
    print("\n② 代码里真的用了 should_wrap_leads")
    s = _read("backend/subagent.py")
    ck("_need_wrap 调 should_wrap_leads", "_need_wrap = (not _has_tier) and should_wrap_leads(len(specs), _sz0)" in s)
    ck("旧的写死条件已移除", 'len(specs) >= 4 or (len(specs) >= 3 and _sz0 != "small")' not in s)


def t_prompt():
    print("\n③ 提示词里有分工粒度规则")
    m = _read("backend/main.py")
    ck("main：派活前先想清分工", "派活前先想清分工" in m)
    ck("main：别把多件事 / 复杂活压给一个人", "别把多件事 / 复杂活压给一个人" in m)
    ck("main：可派多名同职能", "多名同职能" in m)
    ck("main：也别把小事拆碎", "也别把小事拆碎" in m)
    t = _read("backend/tools.py")
    ck("tools：第 13 条分工粒度", "13) **分工粒度" in t)
    ck("tools：按需自动收编成组", "按需自动收编成组" in t)


if __name__ == "__main__":
    t_rule()
    t_source()
    t_prompt()
    print("\n通过 %d / 失败 %d" % (_OK, _NG))
    sys.exit(1 if _NG else 0)
