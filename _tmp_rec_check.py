# -*- coding: utf-8 -*-
"""临时冒烟：个性化推荐是否真能结合记忆/上下文给出价值+理由。"""
import io
import sys

sys.stdout = io.TextIOWrapper(sys.stdout.buffer, encoding="utf-8", errors="replace")

from backend import mcp_hub as mh

for label, kw in (("A 空输入（纯记忆驱动）", {}),
                  ("B 带需求词（明确说数据库）", {"text": "我要查本地的 sqlite 数据库表结构"})):
    r = mh.recommend_personal(limit=5, **kw)
    items = r.get("items") or []
    print("=" * 60)
    print(label, "| ok=", r.get("ok"), "| n=", len(items),
          "| sources=", r.get("sources"), "| profile_chars=", r.get("profile_chars"))
    for it in items:
        print("  - %-20s value=%2d basis=%-4s score=%.3f gh=%s"
              % (it["key"], it["value"], it["basis"], it["score"], bool(it.get("homepage"))))
        print("    why:", it["why"])
    gs = [mh.GROUP.get(it["key"], "其他") for it in items]
    print("  groups=", gs, "| 同类去重=", len(set(gs)) == len(gs))
    print("  字段齐全=", all(k in it for it in items for k in ("value", "why", "homepage")))
    print("  价值分布=", sorted(set(it["value"] for it in items)))
