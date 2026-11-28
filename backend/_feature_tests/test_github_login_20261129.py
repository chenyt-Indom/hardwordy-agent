# -*- coding: utf-8 -*-
"""GitHub「账号 + 密码」登录窗口 + 登出的回归测试（用户 2026-11-29 追加要求）。

锁住这些事（每条都对应一个真会出问题的地方）：
  ① 空账号 / 空密码 / 明显是真人密码 → 在本地就被拒，**不发网络请求**
  ② token 无效 → 错误落在密码栏，且错误文本里**不含 token 明文**
  ③ 账号和 token 主人不一致 → 拒绝，并且**绝不落盘**（防止登错号还以为登上了）
  ④ 用户名忽略大小写；邮箱走 /user/emails 比对；token 没邮箱权限时不误伤
  ⑤ 登录成功：token 以密文落盘、status 能读到、返回体不回显 token
  ⑥ 登出：真的删掉 token/user/saved；重复登出幂等；登出后 status 未登录
  ⑦ 环境变量 GITHUB_TOKEN 存在时，登出要**如实告知清不掉**（而不是假装成功）
  ⑧ /api/github/login 路由已注册，且真的把 account/password 传给 hub
  ⑨ 前端：账号框 + 密码框 + 显示密码 + 回车提交 + 登出按钮，且调的是真接口
  ⑩ 登录成功后清掉内存里的 token；登出清空全部缓存与设备码轮询

⚠️ 全程把 _sec_path 指向临时文件，**绝不碰用户真实的 data/secrets.json**。

跑法：python backend/_feature_tests/test_github_login_20261129.py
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


# ---------------------------------------------------------------- 隔离环境
_tmpdir = tempfile.mkdtemp(prefix="ghlogin_")
_sec_file = os.path.join(_tmpdir, "secrets.json")
_real_sec_path = G._sec_path
G._sec_path = lambda: _sec_file          # 只写临时文件，真实凭据零风险
_real_api = G._api

GOOD = "ghp_" + "a1B2c3D4" * 5
NOEMAIL = "ghp_" + "z9Y8x7W6" * 5
calls = []


def fake_api(method, path, token=None, json_body=None, params=None,
             timeout=30, allow_404=False):
    calls.append((method, path, token))
    if path == "/user":
        if token == GOOD or str(token or "").startswith("ghp_env"):
            return True, {"login": "OctoCat", "name": "The Octocat",
                          "avatar_url": "https://x/a.png", "public_repos": 3}
        if token == NOEMAIL:
            return True, {"login": "NoMailUser", "name": "", "avatar_url": ""}
        return False, "Token 无效或已过期（GitHub 返回 401）：Bad credentials"
    if path == "/user/emails":
        if token == GOOD:
            return True, [{"email": "octo@example.com", "primary": True},
                          {"email": "other@example.com", "primary": False}]
        return False, "没有权限（403）"
    return False, "unexpected path %s" % path


def reset():
    calls.clear()
    try:
        os.remove(_sec_file)
    except OSError:
        pass


G._api = fake_api

print("[1] 输入校验：账号可选，明显不对的密码不发网络请求")
reset()
r = G.login("", GOOD)
ok(r.get("ok") is True, "空账号也能登录（账号栏选填，按 token 主人自动识别）")
ok((r.get("user") or {}).get("login") == "OctoCat", "空账号时返回 token 真实主人")
reset()
r = G.login("   ", GOOD)
ok(r.get("ok") is True, "纯空格账号 → 同样按选填处理")
reset()
r = G.login("octocat", "")
ok(r.get("ok") is False and r.get("field") == "password", "空密码 → field=password")
ok(bool(r.get("help_url")), "缺密码时给出「一键生成 token」的链接")
r = G.login("octocat", "   ")
ok(r.get("ok") is False and r.get("field") == "password", "纯空格密码 → 也算空")
r = G.login("octocat", "MyPassw0rd!")
ok(r.get("ok") is False and r.get("field") == "password", "真人密码形态 → 拒绝")
ok("2021" in str(r.get("error")) or "token" in str(r.get("error")).lower(),
   "并且说清 GitHub 已停用密码登录、要填 token")
ok(bool(r.get("help_url")), "真密码被拒时也给出可直接点的生成 token 链接")
ok(r.get("looks_password") is True, "标记了「这是账号密码」方便前端高亮说明")
r = G.login("octocat", "abc")
ok(r.get("ok") is False and r.get("field") == "password", "太短的串 → 拒绝")
ok(len(calls) == 0, "空密码/真密码/太短串：全部本地拒绝，一次网络请求都没发（实际 %d 次）" % len(calls))
reset()

print("[2] token 校验 + 账号核对")
reset()
bad = "ghp_" + "q0W9e8R7" * 5
r = G.login("octocat", bad)
ok(r.get("ok") is False and r.get("field") == "password", "无效 token → 错误落在密码栏")
ok(bad not in str(r.get("error")), "错误文本里不含 token 明文")
ok(not os.path.exists(_sec_file), "失败的登录不落盘（文件都没建）")

reset()
r = G.login("octocat", GOOD)          # 大小写故意不一致
ok(r.get("ok") is True, "用户名忽略大小写：octocat ↔ OctoCat 能登录")
ok((r.get("user") or {}).get("login") == "OctoCat", "返回的是 token 真实主人")
ok(r.get("account_checked") is True, "标记了做过账号核对")

reset()
r = G.login("someoneelse", GOOD)
ok(r.get("ok") is False and r.get("field") == "account", "账号对不上 → field=account")
ok("OctoCat" in str(r.get("error")), "提示里说清 token 实际属于谁")
ok(r.get("owner") == "OctoCat" and r.get("can_use_owner") is True,
   "带回 token 真实主人，前端能一键改用 @OctoCat 登录")
ok(not os.path.exists(_sec_file), "账号对不上时**绝不落盘**（关键：防止登错号）")

reset()
r = G.login("octo@example.com", GOOD)
ok(r.get("ok") is True, "邮箱能登录（走 /user/emails 比对）")
reset()
r = G.login("stranger@example.com", GOOD)
ok(r.get("ok") is False and r.get("field") == "account", "不属于该 token 的邮箱 → 拒绝")
ok(not os.path.exists(_sec_file), "邮箱对不上也不落盘")

reset()
r = G.login("nomailuser", NOEMAIL)
ok(r.get("ok") is True, "token 没 user:email 权限时，用户名匹配就放行（不误伤）")
reset()
r = G.login("wrong@example.com", NOEMAIL)
ok(r.get("ok") is True, "邮箱读不到时不因为查不到就拦人（宁放行不误伤）")

print("[3] 落盘与状态")
reset()
G.login("octocat", GOOD)
raw = open(_sec_file, encoding="utf-8").read()
ok(GOOD not in raw, "磁盘上是密文，不含 token 明文")
d = G._sec_read()
ok(bool(d.get("github_token")), "github_token 已写入")
ok(str(d.get("github_token", "")).startswith(("dpapi:", "obf:")), "带加密算法前缀")
ok((d.get("github_user") or {}).get("login") == "OctoCat", "账号名缓存正确")
ok(bool(d.get("github_saved")), "记录了登录时间")
st = G.status()
ok(st.get("logged_in") is True, "status 显示已登录")
ok((st.get("user") or {}).get("login") == "OctoCat", "status 带回账号")
ok("token" not in st, "status 返回体里没有 token 字段")
ok(GOOD not in str(st), "status 返回体里不含 token 明文")

print("[4] 登出")
reset()
G.login("octocat", GOOD)
r = G.logout()
ok(r.get("ok") is True and r.get("logged_in") is False, "登出返回未登录")
ok(r.get("cleared") is True, "如实报告清掉了东西")
ok(r.get("last_user") == "OctoCat", "带回上次账号，方便下次回填")
d = G._sec_read()
ok(not d.get("github_token") and not d.get("github_user") and not d.get("github_saved"),
   "token / 账号 / 时间 三项都删了")
ok(G.get_token() == "", "get_token() 读不到东西了")
ok(G.status().get("logged_in") is False, "登出后 status 未登录")
r2 = G.logout()
ok(r2.get("ok") is True and r2.get("cleared") is False, "重复登出不炸（幂等，cleared=False）")

print("[5] 环境变量 token：登出要如实说清不掉")
reset()
G.login("octocat", GOOD)
os.environ["GITHUB_TOKEN"] = "ghp_envtokenenvtokenenvtoken"
try:
    r = G.logout()
    ok(r.get("ok") is True, "登出本身成功")
    ok(r.get("still_env") is True, "标记 still_env=True")
    ok("环境变量" in str(r.get("warning")), "明确告知环境变量清不掉")
    ok(G.status().get("logged_in") is True, "如实反映：环境变量还在，仍算登录")
finally:
    os.environ.pop("GITHUB_TOKEN", None)
ok(G.status().get("logged_in") is False, "去掉环境变量后回到未登录")

print("[6] 路由注册与接线")
src = open(os.path.join(ROOT, "backend", "main.py"), encoding="utf-8").read()
tree = ast.parse(src)
routes = {}
for node in ast.walk(tree):
    if not isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
        continue
    for dec in node.decorator_list:
        if (isinstance(dec, ast.Call) and isinstance(dec.func, ast.Attribute)
                and dec.func.attr in ("get", "post", "delete", "put")
                and dec.args and isinstance(dec.args[0], ast.Constant)):
            routes[(dec.func.attr, str(dec.args[0].value))] = ast.dump(node)
ok(("post", "/api/github/login") in routes, "/api/github/login 已注册")
ok(("post", "/api/github/logout") in routes, "/api/github/logout 已注册")
body = routes.get(("post", "/api/github/login"), "")
ok("account" in body and "password" in body, "登录路由真的读 account / password 两个字段")
ok("login" in body, "登录路由调的是 hub.login")

print("[7] 前端：登录窗口与登出")
gh = open(os.path.join(ROOT, "frontend", "github.js"), encoding="utf-8").read()
ok('id="ghAccount"' in gh, "有账号输入框")
ok('id="ghPassword"' in gh, "有密码输入框")
ok('type="password"' in gh or '?"text":"password"' in gh.replace(" ", ""), "密码框默认是掩码的")
ok('data-act="pwd-eye"' in gh, "有显示 / 隐藏密码的按钮")
ok('data-act="login-submit"' in gh, "有登录按钮")
ok('data-act="logout"' in gh, "有登出按钮")
ok('data-act="fill-last"' in gh, "有「填入上次账号」")
ok("/api/github/login" in gh, "调的是新的登录接口")
ok('account: accV, password: pwdV' in gh.replace("  ", " "), "提交时把账号和密码都传了")
ok('"ghToken"' not in gh, "旧的单栏 token 输入框已移除")
ok('e.key !== "Enter"' in gh and 'login-submit' in gh, "账号/密码框里按 Enter 能提交")
ok('st.pwdCache = ""' in gh, "登录成功后清掉内存里的 token")
ok('stopDevicePoll()' in gh and "st.device = null" in gh, "登出会停掉设备码轮询")
ok('lr.warning' in gh, "登出时会把「清不掉」的警告显示出来")
ok("lr.still_env" in gh and "refreshStatus()" in gh,
   "env token 清不掉时保持真实登录状态，不假装登出成功")
ok("gh-login" in gh and ".gh-in.bad" in gh, "登录表单样式与红框都在")
# 2026-11-29 用户反馈「无法登录」后的新增：把 token 这条路做成能一次走通的
ok('data-act="open-token-page"' in gh, "有「生成 token（权限已勾好）」按钮")
ok("GitHub 账号（选填）" in gh, "账号栏标明是选填")
ok("请先填 GitHub 账号" not in gh, "前端不再因为账号为空就拦住登录")
ok("settings/tokens/new" in gh and "scopes=repo" in gh,
   "生成 token 的链接预填了 repo 等权限")
ok('addEventListener("paste"' in gh, "粘贴 token 后会自动提交")
ok("help_url" in gh, "前端会接住后端给的一键生成链接")
ok('data-act="use-owner"' in gh, "账号对不上时可一键改用 token 真实主人登录")
ok("TOKEN_NEW_URL" in open(os.path.join(ROOT, "backend", "github_hub.py"),
                          encoding="utf-8").read(), "后端有统一的建 token 链接常量")

print("[8] 真实网络：无效 token 必须被 GitHub 拒绝（能联网才跑）")
reset()
G._api = _real_api
try:
    fake_token = "ghp_" + "0" * 36
    r = G.login("octocat", fake_token)
    if r.get("ok") is False and r.get("field") == "password":
        ok(True, "真实请求 GitHub → 被判无效（field=password）")
        ok(fake_token not in str(r.get("error")), "真实错误里也不含 token 明文")
    elif "连不上" in str(r.get("error")) or "Proxy" in str(r.get("error")):
        print("  skip 连不上 GitHub，跳过真实网络验证")
    else:
        ok(False, "预期被拒，实际：%s" % str(r.get("error"))[:120])
except Exception as e:                              # noqa: BLE001
    print("  skip 真实网络异常，跳过：%s: %s" % (type(e).__name__, e))
finally:
    G._api = fake_api

# ---------------------------------------------------------------- 收尾
G._sec_path = _real_sec_path
try:
    os.remove(_sec_file)
    os.rmdir(_tmpdir)
except OSError:
    pass

print()
print("=" * 60)
print("通过 %d / 失败 %d" % (PASS, FAIL))
if FAIL:
    print("❌ 有失败项")
    sys.exit(1)
print("✅ 全部通过")
