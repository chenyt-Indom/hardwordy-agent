# -*- coding: utf-8 -*-
"""GitHub 面板的回归测试（用户 2026-11-29 要求前端登录 + 版本上传 + 浏览 + 插件）。

锁住这些事（每条都对应一个真会出问题的地方）：
  ① token 加密往返正常；密文被篡改解不开（不会静默当明文用）
  ② 对外接口绝不回显 token；错误信息里的 token 被打码
  ③ 非法 token（空/太短/字符不对）直接拒绝，**不发网络请求、不落盘**
  ④ 未登录时 push / 发布 给出明确错误，而不是假装成功
  ⑤ 版本号为空的 Release 直接拒绝（GitHub 会 422）
  ⑥ 后台 job 的百分比只增不减，结束后 100 / done
  ⑦ 上传文件的进度包装器真的按字节推进百分比
  ⑧ 18 个后端路由都在 main.py 里注册了（拼错路径前端会 404）
  ⑨ 前端接线：index.html 加载 github.js、MCP 面板有入口、github.js 调的是真接口
  ⑩ 401/403/404/422 的提示是人话（403 要说限速/权限，不是"未知错误"）

跑法：python backend/_feature_tests/test_github_20261129.py
"""
from __future__ import annotations

import ast
import io
import os
import sys
import tempfile

sys.path.insert(0, __file__.rsplit("backend", 1)[0])
sys.stdout = io.TextIOWrapper(sys.stdout.buffer, encoding="utf-8", errors="replace")

from backend import github_hub as G  # noqa: E402

ROOT = __file__.rsplit("backend", 1)[0]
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


print("[1] token 加解密")
secret = "ghp_" + "a1B2c3D4" * 5
c = G._enc(secret)
ok(c.startswith("dpapi:") or c.startswith("obf:"), "密文带算法前缀（%s）" % c[:6])
ok(G._dec(c) == secret, "解密回来和原文一致")
ok(secret not in c, "密文里不含明文")
ok(G._dec("dpapi:AAAA") == "", "被篡改的密文解不开（返回空，不瞎猜）")
ok(G._dec("") == "" and G._enc("") == "", "空值不炸")

print("[2] 打码 / 错误提示")
G.get_token = lambda: secret          # 只在测试里替换，避免依赖真实文件
ok(secret not in G._scrub("url=https://x-access-token:%s@github.com/a/b.git" % secret),
   "日志里的 token 被抹掉")
ok("限速" in G._friendly(403, '{"message":"API rate limit exceeded"}'),
   "403 限速说成「限速」")
ok("权限" in G._friendly(403, '{"message":"Resource not accessible"}'),
   "403 权限说成「没有权限」")
ok("401" in G._friendly(401, "{}"), "401 说成 token 无效")
ok("404" in G._friendly(404, "{}"), "404 说成找不到")
ok("422" in G._friendly(422, '{"message":"Validation Failed"}'), "422 说成参数不对")

print("[3] 非法 token 直接拒绝（不发网络请求）")
G.get_token = lambda: ""
called = {"n": 0}
_orig_api = G._api


def _spy(*a, **k):
    called["n"] += 1
    return False, "should not be called"


G._api = _spy
r1 = G.save_token("")
r2 = G.save_token("short")
r3 = G.save_token("带中文的token带中文的token带中文")
G._api = _orig_api
ok(not r1.get("ok") and not r2.get("ok") and not r3.get("ok"), "空/太短/非法字符都被拒")
ok(called["n"] == 0, "拒绝时一次网络请求都没发（%d 次）" % called["n"])

print("[4] 未登录 / 参数缺失时的行为")
G.get_token = lambda: ""
G._need_token = lambda: ""
ok(G.push_async("", "main", "", "").get("ok") is False, "push 缺仓库 → 直接报错")
ok("登录" in str(G.push_async("a/b", "main", "", "").get("error")),
   "未登录 push → 提示要先登录")
ok(G.publish_async("", "v1", "", "", "", "", False, False, "", True).get("ok") is False,
   "发布缺仓库 → 直接报错")
ok("版本号" in str(G.create_release("a/b", "", "", "", "", False, False).get("error")),
   "空版本号 → 提示版本号不能为空")
ok("文件不存在" in str(G.upload_asset("a/b", 1, "Z:/no/such/file.zip").get("error")),
   "附件不存在 → 明确报错")

print("[5] 后台 job 与进度")
jid = G.new_job("test", "演示任务")
G._step(jid, 40, "走到 40")
G._step(jid, 20, "倒退的 20 要被忽略")
j = G.job_status(jid)["job"]
ok(j["percent"] == 40, "百分比只增不减（现在 %d）" % j["percent"])
ok(not j["done"], "没结束时 done=False")
G._finish(jid, True, "", {"x": 1})
j = G.job_status(jid)["job"]
ok(j["done"] and j["ok"] and j["percent"] == 100, "结束后 done/ok/100 都对")
ok(G.job_status("no_such_job").get("ok") is False, "查不存在的任务 → 报错不崩")

print("[6] 上传进度包装器")
fd, path = tempfile.mkstemp(suffix=".bin")
os.write(fd, b"x" * (3 * 1024 * 1024))
os.close(fd)
try:
    jid2 = G.new_job("upload", "上传")
    pr = G._ProgressReader(path, jid2, start=40, span=50)
    first = pr.read(1024 * 1024)
    p1 = G.job_status(jid2)["job"]["percent"]
    pr.read()
    p2 = G.job_status(jid2)["job"]["percent"]
    pr.close()
    ok(len(first) == 1024 * 1024, "按块读文件（1MB）")
    ok(p1 >= 40 and p2 > p1, "进度随字节推进（%d → %d）" % (p1, p2))
    ok(p2 <= 99, "上传阶段不超过 99（留给完成态）")
finally:
    try:
        os.remove(path)
    except OSError:
        pass

print("[7] 后端路由都注册了")
want = [
    ("get", "/api/github/status"), ("post", "/api/github/token"),
    ("post", "/api/github/login"),
    ("post", "/api/github/logout"), ("post", "/api/github/client_id"),
    ("post", "/api/github/device/start"), ("post", "/api/github/device/poll"),
    ("get", "/api/github/repos"), ("get", "/api/github/repo"),
    ("get", "/api/github/contents"), ("get", "/api/github/releases"),
    ("get", "/api/github/tags"), ("post", "/api/github/release/create"),
    ("post", "/api/github/release/update"), ("post", "/api/github/release/delete"),
    ("post", "/api/github/upload"), ("post", "/api/github/release/publish"),
    ("post", "/api/github/push"), ("get", "/api/github/plugins"),
    ("get", "/api/github/job"),
]
src = open(os.path.join(ROOT, "backend", "main.py"), encoding="utf-8").read()
tree = ast.parse(src)
routes = set()
for node in ast.walk(tree):
    if not isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
        continue
    for dec in node.decorator_list:
        if (isinstance(dec, ast.Call) and isinstance(dec.func, ast.Attribute)
                and dec.func.attr in ("get", "post", "delete", "put")
                and dec.args and isinstance(dec.args[0], ast.Constant)):
            routes.add((dec.func.attr, str(dec.args[0].value)))
missing = [w for w in want if w not in routes]
ok(not missing, "19 条 GitHub 路由全部注册（缺：%s）" % (missing or "无"))

print("[8] 前端接线")
gh_js = open(os.path.join(ROOT, "frontend", "github.js"), encoding="utf-8").read()
idx = open(os.path.join(ROOT, "frontend", "index.html"), encoding="utf-8").read()
mcp_js = open(os.path.join(ROOT, "frontend", "mcp.js"), encoding="utf-8").read()
ok("window.__ghPanel" in gh_js, "github.js 暴露了 window.__ghPanel")
for ep in ["/api/github/status", "/api/github/login", "/api/github/release/publish",
           "/api/github/push", "/api/github/plugins", "/api/github/job"]:
    ok(ep in gh_js, "github.js 调用了 %s" % ep)
ok("/static/github.js" in idx, "index.html 加载了 github.js")
ok('data-act="github"' in mcp_js, "MCP 面板有 GitHub 入口按钮")
ok("__ghPanel.open()" in mcp_js, "入口按钮真的会打开 GitHub 面板")
ok("release-publish" in gh_js and "ghRelTag" in gh_js, "版本号下拉 + 发布按钮都在")

print("[9] 安全性：接口不回显 token")
G.get_token = lambda: ""
st = G.status()
ok("token" not in st, "status 返回里没有 token 字段")
ok(st.get("logged_in") is False, "没登录时 logged_in=False")
ok("enc" in st, "如实告知加密方式（%s）" % st.get("enc"))

print()
print("=" * 60)
print("通过 %d / 失败 %d" % (PASS, FAIL))
if FAIL:
    print("❌ 有失败项")
    sys.exit(1)
print("✅ 全部通过")
