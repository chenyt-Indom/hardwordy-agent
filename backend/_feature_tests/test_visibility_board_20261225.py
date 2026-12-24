# -*- coding: utf-8 -*-
"""可见性自动分级 + 两级看板 回归测试（2026-12-25 · 协同机制员）

覆盖（用户要求：有些全员可见、有些按任务分组隔离，全自动按具体情况判定）：
  ① classify_visibility 纯函数：公共事实词 / 跨组依赖 → public；草稿·试错·原始数据 → group；其余默认 group
  ② 两级看板：board_public_text（公共板 ≤600 字 / 最近 6 条）+ board_group_text（组内板 ≤300 字，只给同组）
  ③ 注入限长：超长就截断（prompt 不膨胀）
  ④ 接线：派工处调用 _classify_specs_vis(specs)、协作室 kind=visibility、两处注入点用 board_bundle_text、
     收工必写公共板硬钩子（在 _ev(done) 之后）

运行：python backend/_feature_tests/test_visibility_board_20261225.py
"""
import inspect
import os
import sys
import threading

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(os.path.dirname(HERE))
if ROOT not in sys.path:
    sys.path.insert(0, ROOT)

from backend import subagent  # noqa: E402

_P = 0
_F = 0
_FAILS = []


def ck(name, cond, detail=""):
    global _P, _F
    if cond:
        _P += 1
        print("  [PASS] %s" % name)
    else:
        _F += 1
        _FAILS.append("%s | %s" % (name, detail))
        print("  [FAIL] %s  %s" % (name, detail))


# ---------------------------------------------------------------- ①
def t_classify_visibility():
    print("\n① classify_visibility 纯函数（6 个样例：3 public + 3 group）")
    ck("函数存在", callable(getattr(subagent, "classify_visibility", None)))
    ck("detail 函数存在", callable(getattr(subagent, "classify_visibility_detail", None)))

    samples = [
        ("public", "查西安到成都的高铁票价和车次时间", {"task": "查西安到成都的高铁票价和车次时间"}),
        ("public", "整理 7 天行程路线与每天的点位", {"task": "整理 7 天行程路线与每天的点位"}),
        ("public", "核对酒店地址电话和开放时间", {"task": "核对酒店地址电话和开放时间"}),
        ("group", "先写一版草稿，别发出去", {"task": "先写一版草稿，别发出去"}),
        ("group", "拿原始数据试错跑一遍", {"task": "拿原始数据试错跑一遍"}),
        ("group", "随便整理一下素材", {"task": "随便整理一下素材"}),
    ]
    for want, label, task in samples:
        got = subagent.classify_visibility(task)
        print("    · %-30s → %s（期望 %s）" % (label, got, want))
        ck("样例[%s] → %s" % (label, want), got == want, got)

    # 跨组依赖 → public
    ck("send_to 主智能体 → public",
       subagent.classify_visibility({"task": "汇总一下", "send_to": ["主智能体"]}) == "public")
    ck("depends_on 别的组 → public",
       subagent.classify_visibility({"task": "汇总一下", "group": "G1",
                                     "depends_on": ["门票查证员"],
                                     "peers": {"门票查证员": "G2"}}) == "public")
    ck("同组依赖 + 草稿 → group",
       subagent.classify_visibility({"task": "写草稿", "group": "G1",
                                     "depends_on": ["组员A"],
                                     "peers": {"组员A": "G1"}}) == "group")
    ck("字符串入参也能判",
       subagent.classify_visibility("查景点票价") == "public")
    ck("空入参 → 默认 group", subagent.classify_visibility({}) == "group")

    src = inspect.getsource(subagent.classify_visibility_detail)
    ck("纯函数：不调 LLM / 不读写全局状态",
       ("chat" not in src and "requests" not in src and "global " not in src), src[:80])
    print("    · 样例 3 条 public + 3 条 group 已逐条打印真实返回值")


# ---------------------------------------------------------------- ②
def t_two_level_board():
    print("\n② 两级看板：公共板 ≤600 字 / 组内板 ≤300 字（只给同组）")
    lock = threading.Lock()
    board = {
        "a1": {"id": "a1", "name": "路线员", "role": "交通", "state": "done", "t": 5,
               "vis": "public", "group": "G1", "answer": "西安北站→兵马俑 游5路 1 小时 7 元"},
        "a2": {"id": "a2", "name": "门票员", "role": "票务", "state": "done", "t": 6,
               "vis": "public", "group": "G2", "answer": "兵马俑 120 元需提前预约"},
        "g1": {"id": "g1", "name": "草稿员", "role": "行程", "state": "run", "t": 7,
               "vis": "group", "group": "G1", "last": "在写草稿", "task": "起草一版行程草稿"},
        "g2": {"id": "g2", "name": "外组员", "role": "行程", "state": "run", "t": 8,
               "vis": "group", "group": "G2", "last": "试错中"},
        "lg": {"id": "lg", "name": "老条目", "role": "旧", "state": "done", "t": 1,
               "answer": "没有 vis 字段的旧条目"},
    }
    pub = subagent.board_public_text(board, lock)
    grp = subagent.board_group_text(board, lock, group="G1")
    bnd = subagent.board_bundle_text(board, lock, group="G1")

    ck("公共板含 public 条目", "路线员" in pub and "门票员" in pub, pub)
    ck("公共板不含组内条目（草稿/试错不外发）",
       "草稿员" not in pub and "外组员" not in pub, pub)
    ck("旧条目（无 vis）按 public 兼容", "老条目" in pub, pub)
    ck("组内板含同组 group 条目", "草稿员" in grp, grp)
    ck("组内板不含别组条目", "外组员" not in grp, grp)
    ck("组内板不含 public 条目", "路线员" not in grp, grp)
    ck("bundle 两级都在", "【公共板" in bnd and "【组内板" in bnd, bnd)
    ck("board_text 兼容 = 公共板", subagent.board_text(board, lock) == pub)

    # 收工兜底：group 条目带 pub 笔记 → 进公共板
    b2 = {"g3": {"id": "g3", "name": "草稿员", "vis": "group", "group": "G1",
                 "state": "done", "t": 9, "answer": "草稿全文很长",
                 "pub": "收工结论自动上公共板（≤120字）"}}
    pub2 = subagent.board_public_text(b2, lock)
    ck("收工兜底的 pub 笔记会进公共板", "上公共板" in pub2, pub2)


# ---------------------------------------------------------------- ③
def t_injection_limits():
    print("\n③ 注入限长：公共板 ≤600 字、组内板 ≤300 字、公共板 ≤6 条")
    lock = threading.Lock()
    board = {}
    for i in range(20):
        board["p%d" % i] = {"id": "p%d" % i, "name": "公共%d" % i, "role": "研究员",
                            "state": "done", "t": 100 + i, "vis": "public",
                            "answer": "票价与时间口径说明" * 20}
        board["g%d" % i] = {"id": "g%d" % i, "name": "组内%d" % i, "role": "草稿员",
                            "state": "run", "t": 100 + i, "vis": "group", "group": "G1",
                            "task": "草稿/试错说明" * 20, "last": "试错中" * 10}
    pub = subagent.board_public_text(board, lock)
    grp = subagent.board_group_text(board, lock, group="G1")
    ck("公共板 ≤600 字", len(pub) <= 600, "len=%d" % len(pub))
    ck("公共板 ≤6 条", len(pub.splitlines()) <= 6, "lines=%d" % len(pub.splitlines()))
    ck("组内板 ≤300 字", len(grp) <= 300, "len=%d" % len(grp))
    print("    · 公共板实际 %d 字 / %d 条；组内板实际 %d 字" % (
        len(pub), len(pub.splitlines()), len(grp)))
    ck("全空板 → （暂无）", subagent.board_public_text({}, lock) == "（暂无）")


# ---------------------------------------------------------------- ④
def t_wiring():
    print("\n④ 接线：派工分级 + 审计 + 两处注入 + 收工必写公共板硬钩子")
    src = inspect.getsource(subagent._run_impl)
    ck("派工处调用 _classify_specs_vis(specs)", "_classify_specs_vis(specs)" in src)
    ck("判定落 logger.info", "classify_visibility name=%s" in src)
    ck("协作室审计 kind=visibility", 'kind="visibility"' in src)
    ck("设置 spec 的 vis", '_sp["vis"] = _vd' in src)
    ck("注入点①（工具结果后）用 board_bundle_text",
       'snap = board_bundle_text(board, lock, group=spec.get("group") or "", eco=_eco_on)' in src)
    ck("两处注入点都用 board_bundle_text 并带本组 group",
       src.count('board_bundle_text(board, lock, group=spec.get("group") or ""') == 2,
       src.count("board_bundle_text(board, lock"))
    ck("收工必写公共板钩子存在", "收工必写公共板" in src)
    i_done = src.find('_ev("done", answer[:200], answer=answer)')
    i_hook = src.find("收工必写公共板")
    ck("钩子在 _ev(done) 之后", i_done > 0 and i_hook > i_done, "%d vs %d" % (i_done, i_hook))
    ck("钩子截断 120 字", "clip_text(answer, 120)" in src)
    ck("看板条目带 vis/group", '"vis": sp.get("vis") or "public"' in src)
    ck("tell_peer 记公共板写过", '_pubw[str(spec.get("name") or "")] = True' in src)


def main():
    print("=" * 72)
    print("可见性自动分级 + 两级看板 回归测试（backend/subagent.py）")
    print("=" * 72)
    t_classify_visibility()
    t_two_level_board()
    t_injection_limits()
    t_wiring()
    print("\n" + "=" * 72)
    print("通过 %d 项，失败 %d 项" % (_P, _F))
    if _FAILS:
        print("失败明细：")
        for f in _FAILS:
            print("  - %s" % f)
    print("=" * 72)
    return 1 if _F else 0


if __name__ == "__main__":
    sys.exit(main())
