# -*- coding: utf-8 -*-
"""验收断言：子智能体失败 → 自动重新拉起来（不再停在「已失败，等主智能体决定」）

用户 2026-12-24 原话：「我要你先修复这个bug，这个问题遇到过很多次了，都没有彻底解决」。
这次修的是三件事：
  ① 失败自动重拉：_SUB_RETRY 1 → 2（共最多 3 次尝试）+ 退避 2s / 5s；
  ② 重试途中不再误报「已失败，等主智能体决定下一步」（notify=False，只在定稿时通知一次）；
  ③ 主智能体收件箱：push_directive("主智能体", …) 以前没有读取通道 → 提醒送不到。
"""
import os as _os
import re as _re
import sys as _sys

_B = _os.path.dirname(_os.path.dirname(_os.path.abspath(__file__)))
_sys.path.insert(0, _B)
_sys.path.insert(0, _os.path.dirname(_B))


def run():
    src = open(_os.path.join(_B, "subagent.py"), encoding="utf-8").read()
    fails = []

    # ① 重试次数 + 退避
    if "_SUB_RETRY = 2" not in src:
        fails.append("_SUB_RETRY 不是 2（失败后最多只重拉 1 次，不够）")
    if "time.sleep(2.0 if _att == 1 else 5.0)" not in src:
        fails.append("没有退避 sleep：失败后会立刻撞同一个超时")

    # ② 重试途中不通知上级（notify=False），定稿后通知
    if src.count("notify=False") < 2:
        fails.append("_worker 的两次 _attempt 调用没有传 notify=False（重试途中会误报已失败）")
    if "if notify:" not in src:
        fails.append("_attempt 里的通知上级没被 if notify 包住")
    if "def _attempt(spec, extra=\"\", attempt_no=1, notify=True):" not in src:
        fails.append("_attempt 签名没加 notify 参数")

    # ③ 主智能体收件箱：定义 + 两处引用（patrol / spawn 返回）
    if "def main_inbox_take" not in src or "def main_inbox_text" not in src:
        fails.append("缺 main_inbox_take / main_inbox_text")
    if src.count("main_inbox_text()") < 2:
        fails.append("收件箱没有接到 patrol_subagents 和 _run_impl 的返回里")

    # 动态：push_directive → main_inbox_text 能读到，且游标推进（不重复读）
    try:
        from backend import subagent as sa
        sa.main_inbox_take()           # 先清空积压
        tag = "自测提醒-自动重拉-20261224"
        sa.push_directive("主智能体", tag)
        got = sa.main_inbox_text()
        if tag not in got:
            fails.append("push_directive 给主智能体的提醒读不到：%r" % got[:120])
        again = sa.main_inbox_text()
        if tag in again:
            fails.append("收件箱游标没推进：同一条提醒被重复读")

        # ★ 2026-12-24 复核员复现的 P1 回归：>limit 条时不能丢消息
        sa.main_inbox_take()
        for i in range(10):
            sa.push_directive("主智能体", "P1REG-%02d" % i)
        _a = [d.get("text") for d in sa.main_inbox_take(6)]
        _b = [d.get("text") for d in sa.main_inbox_take(6)]
        _all = _a + _b
        _want = ["P1REG-%02d" % i for i in range(10)]
        if _all != _want:
            fails.append("P1 回归：>limit 时消息丢了/乱了，实得 %r" % (_all,))
        if len(set(_all)) != len(_all):
            fails.append("P1 回归：有重复读：%r" % (_all,))
        # 他人 directive 不许混进主智能体收件箱
        sa.push_directive("修码", "NOT-MAIN")
        sa.push_directive("主智能体", "MAIN-ONLY")
        _m = [d.get("text") for d in sa.main_inbox_take(6)]
        if _m != ["MAIN-ONLY"]:
            fails.append("收件箱过滤不对：%r" % (_m,))
    except Exception as e:              # noqa: BLE001
        fails.append("动态检查失败：%s: %s" % (type(e).__name__, e))

    if fails:
        print("未通过 %d 项：" % len(fails))
        for f in fails:
            print("  ✗", f)
        return False
    print("通过：失败自动重拉（3 次尝试+退避）、重试途中不误报、主智能体收件箱可达且不重复读")
    return True


if __name__ == "__main__":
    _sys.exit(0 if run() else 1)
