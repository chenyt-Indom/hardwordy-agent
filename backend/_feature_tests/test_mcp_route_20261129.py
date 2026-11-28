# -*- coding: utf-8 -*-
"""MCP 语义路由（不点名也能自动调用）的回归测试。

为什么单独测：2026-11-29 实测发现，路由只拿英文工具描述去比中文提问，
分数全挤在 0.40~0.67（区分度 0.02~0.05，等于随机），「记住我喜欢喝美式咖啡」
一个工具都不给、「读取记忆图谱」把 add_observations 排第一。加了中文意图词
+ 强弱分级打分后修好。这个文件锁住当时修好的每一条。

跑法：python backend/_feature_tests/test_mcp_route_20261129.py
"""
from __future__ import annotations

import io
import os
import sys

sys.path.insert(0, __file__.rsplit("backend", 1)[0])
sys.stdout = io.TextIOWrapper(sys.stdout.buffer, encoding="utf-8", errors="replace")

from backend import mcp

PASS = 0
FAIL = 0


def ok(cond, msg):
    global PASS, FAIL
    if cond:
        PASS += 1
        print("  ok   %s" % msg)
    else:
        FAIL += 1
        print("  FAIL %s" % msg)


def top1(q):
    r = mcp.route(q)
    return r[0]["tool"] if r else None


print("[0] 前置：本机配了带缓存的 memory 服务器")
n = len(mcp.cached_tools("memory"))
if n == 0:
    print("  SKIP 没有 memory 工具缓存，跳过（本机未配知识图谱插件）")
    print("\n0 项，失败 0")
    sys.exit(0)
ok(True, "memory 缓存可读（%d 个工具）" % n)

print("")
print("[1] 工具缓存迁移：旧 id 全下划线也要能读到")
# 旧版 _safe_id 只做 re.sub，文件名是 tools_______.json；
# 新版加了 crc32 兜底，_tools_path("______") 会算出别的名字。
# 迁移源必须用旧规则，否则找不到文件、迁移静默失败、缓存读成 0 个。
legacy = os.path.basename(mcp._legacy_tools_path("______"))
ok(legacy == "tools_______.json", "旧文件名规则正确（%s）" % legacy)
ok(mcp._tools_path("______") != mcp._legacy_tools_path("______"),
   "新旧路径确实不同（这就是必须单独算的原因）")

print("")
print("[2] 工具名可读")
names = [mcp.make_name("memory", t["name"]) for t in mcp.cached_tools("memory")[:3]]
ok(all(n.startswith("mcp_memory__") for n in names), "工具名形如 mcp_memory__xxx（%s）" % names[0])

print("")
print("[3] 不点名也能路由到正确工具")
cases = [
    ("记住我喜欢喝美式咖啡", "add_observations"),
    ("把这条信息存到知识图谱里", "add_observations"),
    ("读取一下当前的记忆图谱", "read_graph"),
    ("列出全部实体", "read_graph"),
    ("搜索一下关于张三的记忆", "search_nodes"),
    ("张三和李四是什么关系", "create_relations"),
    ("删掉张三这个实体", "delete_entities"),
]
for q, exp in cases:
    got = top1(q)
    ok(got == exp, "「%s」-> %s（期望 %s）" % (q, got, exp))

# fetch 只在装了 mcp-server-fetch 的机器上才有缓存，没装就跳过这组。
# ⚠️ 「打开这个网址」这条必须留着：open_nodes 曾经以 0.0006 抢走 fetch，
#    因为它的意图词里有「打开」，而中文里「打开」几乎都指打开网页。
if mcp.cached_tools("fetch"):
    for q in ["帮我抓取这个网页的内容 https://example.com",
              "打开这个网址看看 https://www.python.org",
              "读一下这个链接 https://example.com",
              "这个网页讲了什么 https://example.com"]:
        got = top1(q)
        ok(got == "fetch", "「%s」-> %s（期望 fetch）" % (q, got))
else:
    print("  SKIP fetch 未安装，跳过抓网页路由用例")

print("")
print("[4] 不该触发的时候必须闭嘴（宁可不用，也不能乱调）")
for q in ["今天天气怎么样", "我们公司去年营收多少", "帮我写一首诗"]:
    r = mcp.route(q)
    ok(not r, "「%s」-> %s（期望空）" % (q, [x["tool"] for x in r] or "空"))

print("")
print("[5] schemas_for_round 给出的是可调用的 schema")
sch = mcp.schemas_for_round("帮我记住我下周三要去北京出差", limit=3)
fn = [s.get("function", {}) for s in sch]
ok(all(f.get("name") for f in fn), "每个 schema 都有 name（%s）" % [f.get("name") for f in fn][:3])
ok(any(f.get("name") == "mcp_memory__add_observations" for f in fn),
   "「记住…」会把 add_observations 暴露给模型")
ok(any(f.get("name") == "mcp_list_tools" for f in fn), "始终附带 mcp_list_tools 兜底")

print("")
print("%d 项，失败 %d" % (PASS + FAIL, FAIL))
sys.exit(1 if FAIL else 0)
