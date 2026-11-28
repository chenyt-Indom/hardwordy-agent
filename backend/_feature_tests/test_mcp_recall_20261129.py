# -*- coding: utf-8 -*-
"""MCP 市场检索召回的回归测试（用户 2026-11-29 反馈"搜索结果不够多或干脆没有"）。

锁住七件事（每条都对应一个实测过的真实缺陷）：
  ① 以前 0 命中的查询现在都能命中（多词 / 英文 / 中文长句）；
  ② 同义扩展真的扩了（数据库 → database），且不会把 redis 砍成 redi；
  ③ 离线（fetch 抛异常）时内置召回照常，不崩；
  ④ 完全没结果时兜底返回全部内置并标 fallback，绝不返回空白；
  ⑤ npm/GitHub 结果里的无关包被过滤（只名字带 mcp 的不算）；
  ⑥ awesome-xxx 清单仓库被排除（不是插件本体，装不了）；
  ⑦ 同一查询 5 分钟内不再打外网（缓存），且 GitHub 只发 2 个查询（限速）。

跑法：python backend/_feature_tests/test_mcp_recall_20261129.py
"""
from __future__ import annotations

import io
import sys

sys.path.insert(0, __file__.rsplit("backend", 1)[0])
sys.stdout = io.TextIOWrapper(sys.stdout.buffer, encoding="utf-8", errors="replace")

from backend import mcp_hub as M  # noqa: E402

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


def dead(url):
    """模拟断网：任何请求都失败。"""
    raise OSError("offline")


print("[1] 曾经 0 命中的查询，现在必须命中（离线，只看内置召回）")
# 这 6 个是 2026-11-29 实测出来「内置=0」的真实查询，一个都不许再空
for q in ["数据库 查询", "database", "browser", "search", "抓取网页", "分析数据"]:
    r = M.catalog(q, include_github=False, fetch=dead)
    names = [i["name"] for i in r["items"]]
    ok(bool(names), "%s → 命中 %d 条 %s" % (q, len(names), names[:3]))

print("\n[2] 同义扩展：中 ↔ 英")
raw, terms = M._terms("数据库")
ok("database" in terms, "「数据库」扩出 database")
ok("sql" in terms, "「数据库」扩出 sql")
raw2, terms2 = M._terms("帮我查一下天气")
ok("weather" in terms2, "中文长句里能拆出「天气」→ weather")
ok("redi" not in terms2 and "analysi" not in terms2, "词形还原不会产出 redi / analysi 这类假词")
_, t3 = M._terms("databases")
ok("database" in t3, "英文复数 databases → database")

print("\n[3] 离线降级：断网时内置召回照常，不抛异常")
try:
    r = M.catalog("数据库 查询", include_github=True, fetch=dead)
    ok(r["ok"] is True and r["total"] >= 1, "断网时仍返回内置结果（%d 条）" % r["total"])
    ok(r["npm"] == [] and r["github"] == [], "断网时实时源为空，不报错")
    ok(bool(r.get("notes")), "断网时把失败原因写进 notes（不是假装没结果）")
except Exception as e:  # noqa: BLE001
    ok(False, "断网时抛异常了：%s" % e)

print("\n[4] 空结果兜底：绝不返回空白")
r = M.catalog("完全不存在的xyzq", include_github=False, fetch=dead)
ok(r["fallback"] is True, "标了 fallback")
ok(r["total"] == len(M.CATALOG), "兜底返回全部内置（%d 条）" % r["total"])

print("\n[5] npm 相关性过滤：只名字带 mcp 的无关包必须被丢掉")
FAKE_NPM = {"objects": [
    {"package": {"name": "@storybook/addon-mcp", "description": "Help agents write stories",
                 "version": "1.0.0", "links": {}}},
    {"package": {"name": "met-no-mcp", "description": "MET Norway forecast: weather",
                 "version": "2.0.0", "links": {}}},
    {"package": {"name": "@modelcontextprotocol/sdk", "description": "MCP SDK",
                 "version": "1.0.0", "links": {}}},
    {"package": {"name": "firebase-tools", "description": "CLI", "version": "9", "links": {}}},
]}


def fake_fetch(url):
    if "registry.npmjs.org" in url:
        return FAKE_NPM
    return {"items": []}


M._SEARCH_CACHE.clear()
items = M._npm_search("天气", fetch=fake_fetch, terms=M._terms("天气")[1])
names = [x["name"] for x in items]
ok("met-no-mcp" in names, "相关的 met-no-mcp 保留")
ok("@storybook/addon-mcp" not in names, "无关的 storybook 被过滤")
ok("@modelcontextprotocol/sdk" not in names, "SDK 本身被排除")
ok("firebase-tools" not in names, "非 MCP 包被排除")
ok(all(x["args"] == ["-y", x["pkg"]] for x in items), "npm 结果带可直接安装的 args")

print("\n[6] GitHub：awesome 清单仓库被排除 + 无关仓库被过滤")
FAKE_GH = {"items": [
    {"full_name": "punkpeye/awesome-mcp-servers", "description": "A collection of MCP servers",
     "stargazers_count": 90000, "html_url": "https://github.com/x"},
    {"full_name": "acme/mcp-weather", "description": "MCP weather server",
     "stargazers_count": 50, "html_url": "https://github.com/y"},
    {"full_name": "acme/mcp-blender", "description": "MCP server for blender 3d",
     "stargazers_count": 40, "html_url": "https://github.com/z"},
]}


def fake_gh(url):
    return FAKE_GH


M._SEARCH_CACHE.clear()
gh = M._github_search("天气", fetch=fake_gh, terms=M._terms("天气")[1])
gn = [x["name"] for x in gh]
ok(any("mcp-weather" in n for n in gn), "相关的 mcp-weather 保留（实际 %s）" % gn)
ok("awesome-mcp-servers" not in gn, "awesome 清单仓库被排除")
ok("mcp-blender" not in gn, "无关的 blender 被过滤")

print("\n[7] 缓存与限速：同查询不重复打外网，GitHub 只发 2 个查询")
M._SEARCH_CACHE.clear()
calls = {"n": 0}


def counting_fetch(url):
    calls["n"] += 1
    return FAKE_GH


M._github_search("天气", fetch=counting_fetch, terms=M._terms("天气")[1])
first = calls["n"]
ok(first <= 2, "GitHub 一次搜索最多 2 个请求（实际 %d，未登录限速 10/分钟）" % first)
M._github_search("天气", fetch=counting_fetch, terms=M._terms("天气")[1])
ok(calls["n"] == first, "同一查询第二次命中缓存，不再打外网")


print("\n[8] 限速错误要被如实报出来（403 ≠ 没结果）")


def limit_fetch(url):
    raise RuntimeError("HTTP Error 403: rate limit exceeded")


M._SEARCH_CACHE.clear()
M._LAST_ERR.clear()
M._github_search("数据库", fetch=limit_fetch, terms=M._terms("数据库")[1])
ok("限速" in (M._LAST_ERR.get("GitHub 搜索") or ""), "403 被识别成限速：%r"
   % M._LAST_ERR.get("GitHub 搜索"))

print("\n[9] catalog 返回结构完整")
r = M.catalog("数据库", include_github=True, fetch=dead)
for k in ("ok", "items", "npm", "github", "total", "fallback", "terms", "notes",
          "installed_count"):
    ok(k in r, "字段 %s 存在" % k)
ok(all("match" in i and "score" in i for i in r["items"]), "内置条目带 match/score（可解释）")

print("\n[10] 市场里的 npm 结果能直接安装（key=npm:包名）")
it = M._resolve_item("npm:met-no-mcp")
ok(it is not None and it["runtime"] == "npm" and it["pkg"] == "met-no-mcp",
   "npm:met-no-mcp 解析成功：%s" % (it and it.get("args")))
it2 = M._resolve_item("npm:@playwright/mcp")
ok(it2 is not None and it2["pkg"] == "@playwright/mcp", "带 scope 的包名也能解析")
ok(M._resolve_item("npm:../evil") is None, "非法包名被拒绝（不会拼进命令）")
ok(M._resolve_item("sqlite") is not None, "内置 key 照旧能解析")
ok(M._resolve_item("nope-not-exist") is None, "不存在的 key 返回 None")

print("\n结果：通过 %d / 失败 %d" % (PASS, FAIL))
sys.exit(1 if FAIL else 0)
