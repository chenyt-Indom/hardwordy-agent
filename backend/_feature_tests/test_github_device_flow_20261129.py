# -*- coding: utf-8 -*-
"""GitHub OAuth 设备码（浏览器登录）流程回归测试 —— 2026-11-29。

用户诉求：「能不能直接通过浏览器登录，你就可以登录」。
设备码流程就是干这个的：应用给 8 位码 → 用户在浏览器确认 → 应用轮询拿到 token。

锁住这些事（每条都对应真实 GitHub 会返回的一个分支）：
  ① 没有 client_id → 本地立刻报错并给出建 App 指引，**一个网络请求都不发**
  ② client_id 正确 → 拿到 user_code / verification_uri / interval / expires_in
  ③ client_id 被保存 → 下次不填也能用（用户只需填一次）
  ④ GitHub 返回 invalid_client_id / 非 JSON（HTML 报错页）→ 不能崩，要给人话
  ⑤ 轮询 authorization_pending → pending（继续等，不算错）
  ⑥ 轮询 slow_down → 带上新 interval（GitHub 限速时不能硬刷）
  ⑦ 轮询 expired_token / access_denied → error（要停下，不能无限轮询）
  ⑧ 授权成功 → 拿 token、校验 /user、密文落盘、status 已登录
  ⑨ 拿到 token 但 /user 校验失败 → **不落盘**（防登错号还以为登上了）
  ⑩ 前端：默认页签就是浏览器登录、自动打开浏览器、自动复制码、有建 App 按钮
  ⑪ 路由 /api/github/device/start 与 /poll 已注册且真的接线

⚠️ 全程把 _sec_path 指向临时文件、requests.post 全打桩，
   绝不碰用户真实的 data/secrets.json，也绝不发真实网络请求。

跑法：python backend/_feature_tests/test_github_device_flow_20261129.py
"""
from __future__ import annotations

import io
import json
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


# ---------------------------------------------------------------- 隔离环境
_tmpdir = tempfile.mkdtemp(prefix="ghdev_")
_sec_file = os.path.join(_tmpdir, "secrets.json")
G._sec_path = lambda: _sec_file          # 只写临时文件
_real_api = G._api
_real_post = G.requests.post


class _Resp(object):
    def __init__(self, payload, status=200):
        self.text = payload if isinstance(payload, str) else json.dumps(payload)
        self.status_code = status

    def json(self):
        return json.loads(self.text)


def stub_post(payload):
    def _f(url, data=None, headers=None, timeout=None):
        _f.last = {"url": url, "data": data or {}}
        return _Resp(payload)
    return _f


def boom_post(url, data=None, headers=None, timeout=None):
    raise AssertionError("不该发网络请求，却请求了 %s" % url)


def restore():
    G.requests.post = _real_post
    G._api = _real_api


# ================================================================ 1. 无 client_id
print("\n[1] 没有 client_id：本地拦截，不发请求")
restore()
G.requests.post = boom_post
r = G.device_start("")
ok(r.get("ok") is False, "直接返回失败")
ok("client_id" in (r.get("error") or ""), "错误里点明缺 client_id")
ok("OAuth App" in (r.get("error") or ""), "给出建 OAuth App 的指引")
ok("PAT" in (r.get("error") or "") or "token" in (r.get("error") or "").lower(),
   "同时给出 token 这条备选路")


# ================================================================ 2. 正常拿码
print("\n[2] client_id 正确：拿到设备码")
G.requests.post = stub_post({"device_code": "dc_1", "user_code": "ABCD-1234",
                             "verification_uri": "https://github.com/login/device",
                             "expires_in": 900, "interval": 5})
r = G.device_start("Ov23liTEST")
sent = G.requests.post.last
ok(r.get("ok") is True, "返回成功")
ok(r.get("user_code") == "ABCD-1234", "user_code 正确")
ok(str(r.get("verification_uri")).endswith("/login/device"), "授权地址正确")
ok(r.get("interval") == 5, "轮询间隔 5 秒")
ok(r.get("expires_in") == 900, "有效期 900 秒（15 分钟）")
ok(sent["data"].get("client_id") == "Ov23liTEST", "请求里带上了 client_id")
ok("repo" in str(sent["data"].get("scope")), "请求了 repo 权限（否则不能上传版本）")
ok("read:user" in str(sent["data"].get("scope")), "请求了 read:user（才能显示登录是谁）")


# ================================================================ 3. 只填一次
print("\n[3] client_id 已保存：下次不填也能用")
ok(G._sec_read().get("github_client_id") == "Ov23liTEST", "client_id 已落盘")
r2 = G.device_start("")
ok(r2.get("ok") is True, "不传 client_id 也能拿到码")
ok(r2.get("client_id") == "Ov23liTEST", "自动用回已保存的 client_id")
st = G.status()
ok(st.get("client_id") == "Ov23liTEST", "status 把 client_id 返回给前端（打开面板自动回填）")


# ================================================================ 4. 异常响应
print("\n[4] GitHub 返回异常：不崩、给人话")
G.requests.post = stub_post({"error": "invalid_client_id",
                             "error_description": "Client ID is invalid"})
r = G.device_start("bad")
ok(r.get("ok") is False, "invalid_client_id → 失败")
ok("invalid" in (r.get("error") or "").lower() or "Client ID" in (r.get("error") or ""),
   "把 GitHub 的原话转出来")

G.requests.post = stub_post("<html><body>500 oops</body></html>")
r = G.device_start("x")
ok(r.get("ok") is False, "返回 HTML 而不是 JSON 时不崩")
ok("client_id" in (r.get("error") or ""), "提示可能是 client_id 不对")


# ================================================================ 5. 轮询各状态
print("\n[5] 轮询：pending / slow_down")
G.requests.post = stub_post({"error": "authorization_pending"})
r = G.device_poll("Ov23liTEST", "dc_1")
ok(r.get("ok") is True and r.get("state") == "pending", "还没确认 → pending（继续等，不算错）")

G.requests.post = stub_post({"error": "slow_down", "interval": 10})
r = G.device_poll("Ov23liTEST", "dc_1")
ok(r.get("state") == "slow_down", "被限速 → slow_down")
ok(r.get("interval") == 10, "带上新的间隔 10 秒（不能硬刷）")

print("\n[6] 轮询：过期 / 被拒 → 必须停")
for code, label in (("expired_token", "码过期"), ("access_denied", "用户点了拒绝")):
    G.requests.post = stub_post({"error": code, "error_description": "nope"})
    r = G.device_poll("Ov23liTEST", "dc_1")
    ok(r.get("ok") is False and r.get("state") == "error", "%s → 报错停止" % label)

print("\n[7] 轮询：缺参数保护")
r = G.device_poll("", "")
ok(r.get("ok") is False and r.get("state") == "error", "缺 client_id/device_code 直接报错")


# ================================================================ 8. 授权成功
print("\n[8] 用户确认后：拿到 token 并登录")
TOKEN = "ghp_" + "x" * 36
G._api = lambda *a, **k: (True, {"login": "chenyt-Indom", "id": 1,
                                 "avatar_url": "", "name": "Chen"})
G.requests.post = stub_post({"access_token": TOKEN, "token_type": "bearer", "scope": "repo"})
r = G.device_poll("Ov23liTEST", "dc_1")
ok(r.get("ok") is True and r.get("state") == "ok", "授权成功 → state=ok")
ok((r.get("user") or {}).get("login") == "chenyt-Indom", "带回了登录用户名")
ok(G.get_token() == TOKEN, "token 已保存，后续 API 能用")
raw = open(_sec_file, encoding="utf-8").read()
ok(TOKEN not in raw, "磁盘上是密文，不含 token 明文")
st = G.status()
ok(st.get("logged_in") is True, "status 显示已登录")
ok(TOKEN not in json.dumps(st), "status 返回体里不含 token 明文")


# ================================================================ 9. 校验失败不落盘
print("\n[9] 拿到 token 但 /user 校验失败 → 绝不落盘")
G.logout()
ok(G.get_token() in (None, ""), "先清空，起点干净")
G._api = lambda *a, **k: (False, "401 Unauthorized")
G.requests.post = stub_post({"access_token": "ghp_" + "y" * 36})
r = G.device_poll("Ov23liTEST", "dc_1")
ok(r.get("ok") is False and r.get("state") == "error", "校验失败 → 报错")
ok(G.get_token() in (None, ""), "token 没有落盘（不会让人以为登上了）")


# ================================================================ 10. 前端
print("\n[10] 前端：默认就是浏览器登录，且不用手动复制")
js = open(os.path.join(ROOT, "frontend", "github.js"), encoding="utf-8").read()
ok('loginTab: "device"' in js, "打开面板默认就是浏览器登录页签")
ok("🌐 浏览器登录" in js, "页签文案是「浏览器登录」")
ok('data-act="open-oauth-new"' in js, "有「创建 OAuth App」按钮")
ok('if (act === "open-oauth-new")' in js, "该按钮有处理分支")
ok("github.com/settings/applications/new" in js, "指向 GitHub 建 App 页面")
ok("Enable Device Flow" in js, "明确提示必须勾 Enable Device Flow")
ok("window.open(d.verification_uri" in js, "拿到码后自动打开浏览器")
ok("clipboard.writeText(d.user_code)" in js, "设备码自动复制到剪贴板")
ok("function startDevicePoll" in js, "有自动轮询")
ok("stopDevicePoll()" in js, "取消/登出会停掉轮询（不后台空转）")
ok("st.clientId = r.client_id" in js, "打开面板自动回填 client_id（只填一次）")
ok('st.loginTab = "device"' in js, "登出重置后仍回到浏览器登录")
ok("用 Token 登录" in js, "token 那条路保留着（不想建 App 时的备选）")


# ================================================================ 11. 路由
print("\n[11] 路由已注册并接线")
main = open(os.path.join(ROOT, "backend", "main.py"), encoding="utf-8").read()
ok('@app.post("/api/github/device/start")' in main, "/api/github/device/start 已注册")
ok('@app.post("/api/github/device/poll")' in main, "/api/github/device/poll 已注册")
ok("device_start(" in main, "start 路由调的是 device_start")
ok("device_poll(" in main, "poll 路由调的是 device_poll")


restore()
print("\n" + "=" * 60)
print("通过 %d / 失败 %d" % (PASS, FAIL))
if FAIL == 0:
    print("✅ 全部通过")
sys.exit(0 if FAIL == 0 else 1)
