# -*- coding: utf-8 -*-
"""GitHub 面板「接入」失败的回归测试（用户 2026-11-29 报：明明搜到项目却无法接入）。

锁住两个真实缺陷（都已实测踩到）：
  ① github.js 查任务传的是 ?job=，而 /api/mcp/job 只读 sid → 拿到空串
     → 一律返回「没有这个任务（可能已过期）」，点接入 100% 失败。
     修法：前端改传 sid，后端同时兼容 job 两个参数名。
  ② GitHub 实时结果的 key 是 `gh:owner/repo`，_resolve_item 不认
     → 报「清单里没有这个插件」，GitHub 搜到的插件一个都装不上。
     修法：认 gh: 前缀，先按仓库名找同名 npm 包，找不到就返回 git 条目
     并给出可执行的替代路径（README 导入 / npm 市场）。

跑法：python backend/_feature_tests/test_mcp_job_param_20261129.py
不联网：npm 搜索被替成假数据。
"""
from __future__ import annotations

import io
import os
import sys

sys.path.insert(0, __file__.rsplit("backend", 1)[0])
sys.stdout = io.TextIOWrapper(sys.stdout.buffer, encoding="utf-8", errors="replace")

from backend import mcp_hub as H  # noqa: E402

ROOT = __file__.rsplit("backend", 1)[0]
PASS = 0
FAIL = 0


def ok(cond, msg, detail=""):
    global PASS, FAIL
    if cond:
        PASS += 1
        print("  ok   %s" % msg)
    else:
        FAIL += 1
        print("  FAIL %s %s" % (msg, ("| " + str(detail)[:300]) if detail else ""))


print("\n=== ① 任务查询：sid / job 两个参数名都要认 ===")
from fastapi.testclient import TestClient  # noqa: E402
from backend.main import app  # noqa: E402

jid = H.new_job("install", "测试任务")
H._step(jid, 42, "下载中")
c = TestClient(app)

r = c.get("/api/mcp/job", params={"sid": jid}).json()
ok(r.get("ok") and r["job"]["percent"] == 42,
   "sid 参数能查到任务（前端 mcp.js 走这条）", r)

r = c.get("/api/mcp/job", params={"job": jid}).json()
ok(r.get("ok") and r["job"]["percent"] == 42,
   "job 参数也能查到（github.js 旧写法 / 兼容）", r)

r = c.get("/api/mcp/job", params={"sid": ""}).json()
ok(not r.get("ok") and "没有这个任务" in r.get("error", ""),
   "空参数如实报「没有这个任务」，不假装成功", r)

print("\n=== ② 前端 github.js 必须传 sid（这条曾把接入打死）===")
src = open(os.path.join(ROOT, "frontend", "github.js"), encoding="utf-8").read()
ok("/api/mcp/job?sid=" in src, "github.js 的 pollMcpJob 传的是 sid")
ok("/api/mcp/job?job=" not in src, "不再有 ?job= 的错误写法")

print("\n=== ③ gh: 条目能被解析（GitHub 市场结果）===")
# npm 搜索替换成假数据：同名包存在 → 按 npm 装
_orig_npm = H._npm_search
H._npm_search = lambda q, fetch=None, terms=None: [
    {"key": "npm:other", "name": "other", "runtime": "npm", "pkg": "other",
     "desc": "", "args": ["-y", "other"], "need": [], "env": {}, "homepage": ""},
    {"key": "npm:kurocat", "name": "kurocat", "runtime": "npm", "pkg": "kurocat",
     "desc": "", "args": ["-y", "kurocat"], "need": [], "env": {}, "homepage": ""},
]
it = H._resolve_item("gh:chenyt-Indom/KuroCat")
ok(it is not None, "gh:owner/repo 不再返回 None（原来会报「清单里没有这个插件」）", it)
ok(it and it.get("runtime") == "npm" and it.get("pkg") == "kurocat",
   "仓库名对得上同名 npm 包 → 按 npm 装（用户点接入能真装上）", it)

# npm 里没有同名包 → 返回 git 条目，install 给出可执行的提示
H._npm_search = lambda q, fetch=None, terms=None: []
it = H._resolve_item("gh:someone/npm-only-repo")
ok(it is not None and it.get("runtime") == "git", "没有同名 npm 包时返回 git 条目", it)
res = H.install("gh:someone/npm-only-repo", {}, job_id="")
ok(not res.get("ok"), "git 类型不会被假装装成功", res)
err = res.get("error") or ""
ok("README" in err and "尝试导入" in err,
   "git 类型给出可执行的替代路径（README / 尝试导入），不是干巴巴「暂不支持」", err)

H._npm_search = _orig_npm

print("\n=== ④ 非法 key 仍然是明确报错，不静默 ===")
ok(H._resolve_item("../../etc/passwd") is None, "带 ../ 的非法 key 解析为 None")
ok(H._resolve_item("gh:bad key/with space") is None, "含空格的 gh: key 解析为 None")
ok((H.install("完全不存在的插件", {}, job_id="") or {}).get("ok") is False,
   "不存在的插件 install 返回 ok=False")

print("\n=== ⑤ 内置条目不受影响（别把老功能改坏）===")
for k in ("filesystem", "sqlite", "memory"):
    it = H._resolve_item(k)
    ok(it is not None and it.get("key") == k, "内置条目 %s 仍能解析" % k, it)

print("\n结果：%d 通过 / %d 失败" % (PASS, FAIL))
sys.exit(1 if FAIL else 0)
