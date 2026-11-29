# -*- coding: utf-8 -*-
"""验证两件事（用户 2026-11-29 报的两个问题）：

1. 超链接 404：已保存的旧地址（.../servers/tree/main/src/slack）必须被
   清单里的最新地址（.../servers-archived/tree/main/src/slack）覆盖。
2. 刷新推荐不换内容：带 skip 再算一次，结果必须和上一次不同。

跑法：py -3 backend/_feature_tests/test_mcp_link_refresh_20261129.py
"""
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__)))))

from backend import mcp, mcp_hub  # noqa: E402

OLD_SLACK = "https://github.com/modelcontextprotocol/servers/tree/main/src/slack"
NEW_SLACK = "https://github.com/modelcontextprotocol/servers-archived/tree/main/src/slack"

ok = 0
bad = 0


def check(name, cond, detail=""):
    global ok, bad
    if cond:
        ok += 1
        print("  PASS %s" % name)
    else:
        bad += 1
        print("  FAIL %s  %s" % (name, detail))


print("[1] 旧链接纠正")
got = mcp._hub_homepage("slack", OLD_SLACK)
check("按 hub_key 纠正 slack", got == NEW_SLACK, "得到 %s" % got)

got2 = mcp._hub_homepage("", OLD_SLACK)
check("没有 hub_key 时从 URL 反推", got2 == NEW_SLACK, "得到 %s" % got2)

# 仍在 servers 仓库里的（filesystem）不能被误改成 archived
fs = "https://github.com/modelcontextprotocol/servers/tree/main/src/filesystem"
check("filesystem 保持原样", mcp._hub_homepage("filesystem", fs) == fs)

# 清单里没有的第三方插件，原样返回
third = "https://github.com/someone/their-mcp"
check("清单外地址不被动", mcp._hub_homepage("nope", third) == third)
check("空值不炸", mcp._hub_homepage("", "") == "")

print("[2] 清单里所有 homepage 都是 servers-archived 或 servers")
bad_hp = []
for it in mcp_hub.CATALOG:
    hp = str(it.get("homepage") or "")
    key = str(it.get("key") or "")
    if "/servers/tree/main/src/" in hp:
        if key not in ("filesystem", "memory", "sequential-thinking",
                       "fetch", "git", "time", "everything"):
            bad_hp.append((key, hp))
check("没有残留的错仓库地址", not bad_hp, "这些还在 servers 下：%s" % bad_hp)

print("[3] 刷新推荐要换一批")
r1 = mcp_hub.recommend_personal(limit=5)
k1 = [x["key"] for x in (r1.get("items") or [])]
print("    第一次：%s" % k1)

r2 = mcp_hub.recommend_personal(limit=5, skip=k1)
k2 = [x["key"] for x in (r2.get("items") or [])]
print("    刷新后：%s" % k2)

check("两次都能出结果", bool(k1) and bool(k2), "k1=%s k2=%s" % (k1, k2))
if k1 and k2:
    check("刷新后内容确实变了", k1 != k2, "两次完全一样")
    overlap = len(set(k1) & set(k2))
    check("重叠不超过一半", overlap <= max(1, len(k1) // 2),
          "重叠 %d 个：%s" % (overlap, sorted(set(k1) & set(k2))))

# 把候选全跳过时不能返回空（必须回填，否则界面一片空白）
allkeys = [c["key"] for c in mcp_hub.CATALOG]
r3 = mcp_hub.recommend_personal(limit=5, skip=allkeys)
k3 = [x["key"] for x in (r3.get("items") or [])]
check("全跳过时不返回空", len(k3) >= 1, "得到 %s" % k3)

print("\n结果：通过 %d / 失败 %d" % (ok, bad))
sys.exit(1 if bad else 0)
