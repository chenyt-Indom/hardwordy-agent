# -*- coding: utf-8 -*-
"""MCP 个性化推荐 回归测试（用户 2026-11-29 要求）。

用户原话：
  「推荐的功能可以根据用户所需或可以提高用户工作效率来进行多样化推荐，
   然后和自迭代一样，给出价值以及还有推荐理由。推荐时我需要你紧密通过向量检索
   长短期记忆以及上下文进行推送，需要思考用户可能需要什么功能以及什么功能可以
   提高工作效率」

这个测试锁住四件事：
  ① 一定有结果、每条都带 value(1~10) / why / homepage，且价值分**有区分度**
     （不能 5 条全是 9~10 分，那是假分数）；
  ② 多样化：同类插件最多推 1 个；
  ③ 依据分层：用户这次提到的词 > 记忆/上下文 > 通用提效基线；
  ④ 拒绝过 / 已接入的不再推；全装完时优雅返回，不报错。

全程只用临时数据目录，不碰生产 servers.json / 记忆文件。
跑法：python backend/_feature_tests/test_mcp_personal_rec_20261129.py
"""
from __future__ import annotations

import io
import os
import sys
import tempfile

sys.path.insert(0, __file__.rsplit("backend", 1)[0])
sys.stdout = io.TextIOWrapper(sys.stdout.buffer, encoding="utf-8", errors="replace")

TMP = tempfile.mkdtemp(prefix="mcp_personal_rec_")
os.environ["MM_DATA_DIR"] = TMP          # 必须在 import backend 之前

from backend import mcp_hub as H        # noqa: E402
from backend import memory as MEM       # noqa: E402

PASS = 0
FAIL = 0


def ok(cond, msg, detail=""):
    global PASS, FAIL
    if cond:
        PASS += 1
        print("  ok   %s" % msg)
    else:
        FAIL += 1
        print("  FAIL %s  %s" % (msg, detail))


def main():
    # ---------- ① 基础结构 ----------
    print("[1] 无输入也要给出结果，且字段齐全")
    r = H.recommend_personal(limit=5)
    items = r.get("items") or []
    ok(r.get("ok") is True, "接口 ok", r)
    ok(len(items) == 5, "默认给 5 条", "n=%d" % len(items))
    ok(all(isinstance(it.get("value"), int) and 1 <= it["value"] <= 10 for it in items),
       "value 是 1~10 的整数", [(it["key"], it.get("value")) for it in items])
    ok(all((it.get("why") or "").strip() for it in items), "每条都有推荐理由")
    ok(all(str(it.get("homepage") or "").startswith("https://") for it in items),
       "每条都有 https 的源码地址（前端链接可跳）",
       [(it["key"], it.get("homepage")) for it in items])
    vals = [it["value"] for it in items]
    ok(len(set(vals)) >= 2, "价值分有区分度（不是全 9~10 的假分数）", vals)

    print("\n[2] 多样化：同类最多 1 个")
    gs = [H.GROUP.get(it["key"], "其他") for it in items]
    ok(len(set(gs)) == len(gs), "5 条分属不同类别", gs)

    # ---------- ② 需求命中优先 ----------
    print("\n[3] 用户这次提到的词 → 对应插件排前面")
    r2 = H.recommend_personal(text="我要查本地 sqlite 数据库的表结构", limit=5)
    it2 = r2.get("items") or []
    keys2 = [x["key"] for x in it2]
    ok("sqlite" in keys2, "提到了 sqlite 就推 sqlite", keys2)
    ok(it2 and it2[0]["key"] == "sqlite", "sqlite 排第一", keys2)
    ok(it2 and it2[0]["basis"] == "需求", "依据标为「需求」", it2[0]["basis"] if it2 else "")
    ok(it2 and "sqlite" in (it2[0]["why"] or "").lower(),
       "理由里引用了命中的词", it2[0]["why"] if it2 else "")

    # ---------- ③ 记忆驱动 ----------
    print("\n[4] 长期记忆参与推荐（向量 + 条目级检索）")
    orig_long = MEM.get_long
    MEM.get_long = lambda: (
        "用户在做 MCP 插件开发，经常需要读本地文件、查数据库、抓网页正文。"
        "他还在维护一个 GitHub 仓库，经常看 issue 和 PR。"
    )
    try:
        r3 = H.recommend_personal(limit=5)
        it3 = r3.get("items") or []
        ok("长期记忆" in (r3.get("sources") or []), "依据来源里标出「长期记忆」", r3.get("sources"))
        ok(len(it3) == 5, "有记忆时仍然给 5 条", len(it3))
        ok(any(x["basis"] == "记忆" for x in it3), "至少一条依据是记忆",
           [(x["key"], x["basis"]) for x in it3])
        ok(all(x["value"] >= 1 for x in it3), "记忆路径下价值分正常")
    finally:
        MEM.get_long = orig_long

    # ---------- ④ 过滤与边界 ----------
    print("\n[5] 拒绝过的不再推")
    H.reject("filesystem")
    r4 = H.recommend_personal(limit=8)
    keys4 = [x["key"] for x in (r4.get("items") or [])]
    ok("filesystem" not in keys4, "拒绝过的不出现", keys4)

    print("\n[6] 全部接入后优雅返回")
    orig_inst = H.installed_keys
    H.installed_keys = lambda: {c["key"]: c["key"] for c in H.CATALOG}
    try:
        r5 = H.recommend_personal(limit=5)
        ok(r5.get("ok") is True and not (r5.get("items") or []),
           "没有候选时返回空列表 + note，不报错", r5)
        ok(bool(r5.get("note")), "给了提示文案", r5.get("note"))
    finally:
        H.installed_keys = orig_inst

    print("\n" + "=" * 50)
    print("通过 %d / 失败 %d" % (PASS, FAIL))
    return 0 if FAIL == 0 else 1


if __name__ == "__main__":
    sys.exit(main())
