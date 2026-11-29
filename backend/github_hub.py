# -*- coding: utf-8 -*-
"""GitHub 登录 / 浏览 / 版本发布 / 代码推送（2026-11-29 用户要求）。

用户原话
--------
「给我在前端增加一个 GitHub 的登录窗口，我需要可以在前端直接登录 GitHub，
并且支持版本上传以及其他浏览以及插件还有版本下拉上传等各种任务」

设计要点
--------
· 登录两种：PAT（默认，粘一个 token）/ OAuth Device Flow（显示 8 位码去浏览器授权）
  —— Device Flow 需要用户自己建一个 OAuth App 拿 client_id，没有 client_id 时
  前端会明确提示，不会假装能登。
· Token **本机加密保存**：Windows 走 DPAPI（绑当前用户，别的账户解不开）；
  非 Windows 退化为「机器派生密钥 XOR + base64」（只是混淆，不保证强加密，
  这一点在状态接口里如实标注，不吹）。
· 对外接口**绝不回显 token**，日志里出现 token 一律打码。
· 版本发布走后台 job + 轮询，前端才有真实进度条（和 MCP 安装同一套做法）。
· 代码推送复用工作区的项目目录，但**不把 token 写进 .git/config**，
  只在这一次 push 的命令行里用，用完即弃。
"""
from __future__ import annotations

import base64
import hashlib
import json
import logging
import os
import re
import subprocess
import threading
import time
import uuid

import requests

from . import config

logger = logging.getLogger(__name__)

API = "https://api.github.com"
UPLOADS = "https://uploads.github.com"
UA = "local-multimodal-agent"
_SEC_FILE = "secrets.json"
# 打开就是「已勾好权限」的建 token 页面：用户只需点 Generate → 复制
TOKEN_NEW_URL = ("https://github.com/settings/tokens/new"
                 "?scopes=repo,read:user,user:email&description=hardwordy-github")

# 任务表（和 mcp_hub 一样：后台跑、前端轮询百分比）
_JOBS: dict = {}
_JOB_ORDER: list = []
_JOB_LOCK = threading.Lock()
JOB_KEEP = 40


# =====================================================================
#  1. Token 的加密保存
# =====================================================================
def _sec_path() -> str:
    return config.data("data", _SEC_FILE)


def _sec_read() -> dict:
    try:
        with open(_sec_path(), "r", encoding="utf-8") as f:
            d = json.load(f)
        return d if isinstance(d, dict) else {}
    except Exception:
        return {}


def _sec_write(d: dict) -> None:
    p = _sec_path()
    tmp = p + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(d, f, ensure_ascii=False, indent=2)
    os.replace(tmp, p)
    try:
        os.chmod(p, 0o600)
    except Exception:
        logger.debug("chmod 失败（Windows 上正常）", exc_info=True)


def _xor_key() -> bytes:
    seed = "%s|%s|lm-github-v1" % (uuid.getnode(), os.environ.get("USERNAME") or "user")
    return hashlib.sha256(seed.encode("utf-8")).digest()


def _dpapi(data: bytes, protect: bool) -> bytes:
    """Windows DPAPI：绑当前登录用户，别的账户/别的机器解不开。"""
    import ctypes
    from ctypes import wintypes

    class BLOB(ctypes.Structure):
        _fields_ = [("cbData", wintypes.DWORD),
                    ("pbData", ctypes.POINTER(ctypes.c_char))]

    buf = ctypes.create_string_buffer(data, len(data))
    blob_in = BLOB(len(data), ctypes.cast(buf, ctypes.POINTER(ctypes.c_char)))
    blob_out = BLOB()
    fn = (ctypes.windll.crypt32.CryptProtectData if protect
          else ctypes.windll.crypt32.CryptUnprotectData)
    ok = fn(ctypes.byref(blob_in), None, None, None, None, 0,
            ctypes.byref(blob_out))
    if not ok:
        raise OSError("DPAPI 调用失败")
    try:
        return ctypes.string_at(blob_out.pbData, blob_out.cbData)
    finally:
        ctypes.windll.kernel32.LocalFree(blob_out.pbData)


def _enc(plain: str) -> str:
    if not plain:
        return ""
    raw = plain.encode("utf-8")
    if os.name == "nt":
        try:
            return "dpapi:" + base64.b64encode(_dpapi(raw, True)).decode("ascii")
        except Exception:
            logger.warning("DPAPI 加密失败，退回本机混淆存储", exc_info=True)
    k = _xor_key()
    return "obf:" + base64.b64encode(
        bytes(b ^ k[i % len(k)] for i, b in enumerate(raw))).decode("ascii")


def _dec(cipher: str) -> str:
    cipher = str(cipher or "")
    if not cipher:
        return ""
    try:
        if cipher.startswith("dpapi:"):
            return _dpapi(base64.b64decode(cipher[6:]), False).decode("utf-8")
        if cipher.startswith("obf:"):
            raw = base64.b64decode(cipher[4:])
            k = _xor_key()
            return bytes(b ^ k[i % len(k)] for i, b in enumerate(raw)).decode("utf-8")
    except Exception:
        logger.debug("解不开保存的 GitHub token（换过机器/账户？属预期）", exc_info=True)
    return ""


def _scrub(text: str) -> str:
    """任何要外传/落盘的文本，先把 token 抹掉。"""
    t = get_token()
    s = str(text or "")
    if t and len(t) >= 8:
        s = s.replace(t, "***")
    return re.sub(r"(x-access-token:)[^@\s]+", r"\1***", s)


def get_token() -> str:
    return _dec(str(_sec_read().get("github_token") or ""))


def _set_token(token: str, user: dict) -> None:
    d = _sec_read()
    d["github_token"] = _enc(token)
    d["github_user"] = {"login": (user or {}).get("login") or "",
                        "name": (user or {}).get("name") or "",
                        "avatar": (user or {}).get("avatar_url") or ""}
    d["github_saved"] = time.strftime("%Y-%m-%d %H:%M:%S")
    _sec_write(d)


def token_source() -> str:
    """env / file / 空 —— 只报来源，不回显内容。"""
    if str(os.environ.get("GITHUB_TOKEN") or "").strip():
        return "env"
    return "file" if get_token() else ""


# =====================================================================
#  2. HTTP 封装
# =====================================================================
def _friendly(status: int, body: str) -> str:
    try:
        msg = str((json.loads(body) or {}).get("message") or "")
    except Exception:
        msg = ""
    if status == 401:
        return "Token 无效或已过期（GitHub 返回 401）" + ("：" + msg if msg else "")
    if status == 403:
        if "rate limit" in (msg or "").lower() or "rate limit" in body.lower():
            return ("GitHub 限速了（未登录 60 次/小时，登录后 5000 次/小时）。"
                    "等一会儿再试，或换一个 token。")
        return "没有权限（403）" + ("：" + msg if msg else "") + \
               "\n（经典 token 需要勾 repo 权限；细粒度 token 需要 Contents / Releases 读写）"
    if status == 404:
        return "找不到（404）—— 仓库名写错，或这个 token 没有访问它的权限"
    if status == 422:
        return "参数不对（422）" + ("：" + msg if msg else "")
    return "GitHub 返回 %d：%s" % (status, msg or body[:200])


def _api(method: str, path: str, token: str = None, json_body=None,
         params=None, timeout=30, allow_404=False):
    """调 GitHub REST。返回 (ok, data_or_error_str)。"""
    url = path if str(path).startswith("http") else API + path
    tk = token if token is not None else _need_token()
    headers = {"Accept": "application/vnd.github+json",
               "User-Agent": UA,
               "X-GitHub-Api-Version": "2022-11-28"}
    if tk:
        headers["Authorization"] = "Bearer " + tk
    try:
        r = requests.request(method, url, headers=headers, json=json_body,
                             params=params, timeout=timeout)
    except requests.RequestException as e:
        return False, "连不上 GitHub（%s）—— 检查网络 / 代理" % type(e).__name__
    if r.status_code == 404 and allow_404:
        return True, None
    if r.status_code >= 400:
        return False, _friendly(r.status_code, r.text or "")
    if r.status_code == 204 or not (r.text or "").strip():
        return True, {}
    try:
        return True, r.json()
    except Exception:
        return True, {"raw": (r.text or "")[:500]}


def _need_token() -> str:
    t = str(os.environ.get("GITHUB_TOKEN") or "").strip() or get_token()
    return t


# =====================================================================
#  3. 登录
# =====================================================================
def _public_user(u: dict) -> dict:
    u = u or {}
    return {"login": u.get("login") or "",
            "name": u.get("name") or "",
            "avatar": u.get("avatar_url") or "",
            "html_url": u.get("html_url") or "",
            "public_repos": u.get("public_repos"),
            "private_repos": u.get("total_private_repos")}


def status() -> dict:
    t = _need_token()
    saved = _sec_read()
    if not t:
        return {"ok": True, "logged_in": False, "has_token": False,
                "enc": "dpapi" if os.name == "nt" else "obf",
                "last_user": str((saved.get("github_user") or {}).get("login") or ""),
                "client_id": str(saved.get("github_client_id") or "")}
    ok, data = _api("GET", "/user", token=t, timeout=15)
    if not ok:
        return {"ok": True, "logged_in": False, "has_token": True,
                "error": str(data), "source": token_source(),
                "client_id": str(saved.get("github_client_id") or "")}
    return {"ok": True, "logged_in": True, "has_token": True,
            "source": token_source(),
            "enc": "dpapi" if os.name == "nt" else "obf",
            "user": _public_user(data),
            "saved_at": str(saved.get("github_saved") or ""),
            "client_id": str(saved.get("github_client_id") or "")}


def save_token(token: str) -> dict:
    token = str(token or "").strip()
    if not token:
        return {"ok": False, "error": "token 不能为空"}
    if not re.match(r"^[A-Za-z0-9_\-]{20,}$", token):
        return {"ok": False, "error": "这不像一个 GitHub token（长度/字符不对）"}
    ok, data = _api("GET", "/user", token=token, timeout=20)
    if not ok:
        return {"ok": False, "error": "校验失败：%s" % data}
    _set_token(token, data)
    return {"ok": True, "user": _public_user(data),
            "enc": "dpapi" if os.name == "nt" else "obf"}


def login(account: str, password: str) -> dict:
    """账号 + 密码登录窗口的后端。

    ⚠️ 事实：GitHub 自 2021-03-13 起**关闭了账号密码认证**，REST API 只认 token。
    所以这个窗口的「密码」栏必须填 Personal Access Token；「账号」栏填用户名或邮箱，
    用来核对「你登的确实是自己想要的那个账号」—— 填了就必须和 token 的主人一致。

    返回里 field 指明是哪一栏出错，前端好把红框打在对应输入框上。
    """
    acc = str(account or "").strip()
    pwd = str(password or "").strip()
    # 账号栏是「选填」：不填就按 token 的主人自动识别，避免用户被这一栏卡住
    if not pwd:
        return {"ok": False, "field": "password", "need_token": True,
                "help_url": TOKEN_NEW_URL,
                "error": "请填密码 / Personal Access Token"}
    # 明显的「真密码」形态：既不是 ghp_/github_pat_ 前缀，也不是 20 位以上的 token 串
    looks_token = bool(re.match(r"^(gh[pousr]_|github_pat_)", pwd)) or \
        bool(len(pwd) >= 20 and re.match(r"^[A-Za-z0-9_\-]+$", pwd))
    if not looks_token:
        return {"ok": False, "field": "password", "need_token": True, "looks_password": True,
                "help_url": TOKEN_NEW_URL,
                "error": "这是账号密码，GitHub 已于 2021 年停用密码登录（任何密码都登不进去）。"
                         "改填 Personal Access Token：点下面的按钮，权限已勾好，"
                         "点 Generate → 复制 ghp_ 开头那串 → 粘回来即可。"}
    ok, data = _api("GET", "/user", token=pwd, timeout=20)
    if not ok:
        return {"ok": False, "field": "password",
                "error": "登录失败：%s" % _scrub(str(data))}
    login_name = str((data or {}).get("login") or "")
    # 账号核对：用户名忽略大小写；邮箱则查 /user/emails 比对
    if acc and login_name and login_name.lower() != acc.lower():
        if "@" in acc:
            ok2, mails = _api("GET", "/user/emails", token=pwd, timeout=15)
            matched = False
            if ok2 and isinstance(mails, list):
                matched = any(str((m or {}).get("email") or "").lower() == acc.lower()
                              for m in mails)
            if ok2 and not matched:
                return {"ok": False, "field": "account", "owner": login_name,
                        "can_use_owner": True,
                        "error": "账号对不上：这个 token 属于 @%s，不是你填的 %s。"
                                 % (login_name, acc)}
            # 邮箱读不到（token 没 user:email 权限）就不拦，避免误伤
        else:
            return {"ok": False, "field": "account", "owner": login_name,
                    "can_use_owner": True,
                    "error": "账号对不上：这个 token 属于 @%s，不是 %s。"
                             "改账号，或换一个属于该账号的 token。" % (login_name, acc)}
    _set_token(pwd, data)
    return {"ok": True, "user": _public_user(data),
            "enc": "dpapi" if os.name == "nt" else "obf",
            "account_checked": bool(acc)}


def logout() -> dict:
    """真登出：删掉本机 token 与账号缓存，并如实报告有没有清不掉的来源。"""
    src = token_source()
    d = _sec_read()
    last = str((d.get("github_user") or {}).get("login") or "")
    had = bool(d.get("github_token") or d.get("github_user"))
    for k in ("github_token", "github_user", "github_saved"):
        d.pop(k, None)
    _sec_write(d)
    res = {"ok": True, "logged_in": False, "cleared": had, "last_user": last}
    if src == "env":
        res["warning"] = ("本机还设着环境变量 GITHUB_TOKEN，它优先级高于本机保存的 token，"
                          "所以仍会显示已登录。要彻底退出，请删掉这个环境变量后重启应用。")
        res["still_env"] = True
    return res


def save_client_id(cid: str) -> dict:
    cid = str(cid or "").strip()
    d = _sec_read()
    if cid:
        d["github_client_id"] = cid
    else:
        d.pop("github_client_id", None)
    _sec_write(d)
    return {"ok": True, "client_id": cid}


def device_start(client_id: str = "", scope: str = "repo read:user") -> dict:
    """OAuth Device Flow 第一步：拿 user_code。需要 OAuth App 的 client_id。"""
    cid = str(client_id or "").strip() or str(_sec_read().get("github_client_id") or "")
    if not cid:
        return {"ok": False,
                "error": "Device Flow 需要一个 OAuth App 的 client_id。"
                         "去 GitHub → Settings → Developer settings → OAuth Apps → New，"
                         "回调地址随便填（不用回调），把 Client ID 填到这里。"
                         "不想建就直接用上面的 PAT 登录。"}
    try:
        r = requests.post("https://github.com/login/device/code",
                          data={"client_id": cid, "scope": scope or "repo read:user"},
                          headers={"Accept": "application/json", "User-Agent": UA},
                          timeout=20)
        d = r.json() if r.text.strip().startswith("{") else {}
    except Exception as e:
        return {"ok": False, "error": "拿设备码失败：%s" % type(e).__name__}
    if not d.get("device_code"):
        return {"ok": False, "error": d.get("error_description") or d.get("error")
                or "拿设备码失败（client_id 不对？）"}
    save_client_id(cid)
    return {"ok": True,
            "user_code": d.get("user_code"),
            "verification_uri": d.get("verification_uri") or "https://github.com/login/device",
            "expires_in": d.get("expires_in") or 900,
            "interval": d.get("interval") or 5,
            "device_code": d.get("device_code"),
            "client_id": cid}


def device_poll(client_id: str, device_code: str) -> dict:
    """Device Flow 第二步：轮询。pending / slow_down / ok / error。"""
    cid = str(client_id or "").strip() or str(_sec_read().get("github_client_id") or "")
    if not (cid and device_code):
        return {"ok": False, "state": "error", "error": "缺少 client_id 或 device_code"}
    try:
        r = requests.post("https://github.com/login/oauth/access_token",
                          data={"client_id": cid, "device_code": device_code,
                                "grant_type": "urn:ietf:params:oauth:grant-type:device_code"},
                          headers={"Accept": "application/json", "User-Agent": UA},
                          timeout=20)
        d = r.json() if r.text.strip().startswith("{") else {}
    except Exception as e:
        return {"ok": False, "state": "error", "error": "轮询失败：%s" % type(e).__name__}
    err = str(d.get("error") or "")
    if err == "authorization_pending":
        return {"ok": True, "state": "pending"}
    if err == "slow_down":
        return {"ok": True, "state": "slow_down", "interval": d.get("interval") or 10}
    if err:
        return {"ok": False, "state": "error",
                "error": d.get("error_description") or err}
    token = str(d.get("access_token") or "")
    if not token:
        return {"ok": False, "state": "error", "error": "没拿到 access_token"}
    ok, u = _api("GET", "/user", token=token, timeout=20)
    if not ok:
        return {"ok": False, "state": "error", "error": "拿到 token 但校验失败：%s" % u}
    _set_token(token, u)
    return {"ok": True, "state": "ok", "user": _public_user(u)}


# =====================================================================
#  4. 浏览
# =====================================================================
def _fmt_repo(r: dict) -> dict:
    r = r or {}
    return {"full_name": r.get("full_name") or "",
            "name": r.get("name") or "",
            "private": bool(r.get("private")),
            "desc": r.get("description") or "",
            "stars": r.get("stargazers_count") or 0,
            "lang": r.get("language") or "",
            "updated": r.get("updated_at") or "",
            "url": r.get("html_url") or "",
            "default_branch": r.get("default_branch") or "main",
            "owner": ((r.get("owner") or {}).get("login") or "")}


def list_repos(scope: str = "mine", q: str = "", page: int = 1) -> dict:
    """scope=mine 我的仓库（含私有）；scope=public 全站搜索。"""
    token = _need_token()
    page = max(1, int(page or 1))
    q = str(q or "").strip()
    if scope == "public" or (q and scope != "mine"):
        kw = q or "mcp"
        ok, d = _api("GET", "/search/repositories",
                     params={"q": kw, "sort": "stars", "order": "desc",
                             "per_page": 30, "page": page},
                     token=token or None, timeout=25)
        if not ok:
            return {"ok": False, "error": d}
        items = [_fmt_repo(x) for x in (d.get("items") or [])]
        return {"ok": True, "items": items, "total": d.get("total_count") or 0,
                "scope": "public"}
    if not token:
        return {"ok": False, "error": "还没登录 GitHub（登录后才能看自己的仓库）"}
    ok, d = _api("GET", "/user/repos",
                 params={"sort": "updated", "direction": "desc",
                         "per_page": 100, "page": page,
                         "affiliation": "owner,collaborator,organization_member"},
                 token=token, timeout=25)
    if not ok:
        return {"ok": False, "error": d}
    items = [_fmt_repo(x) for x in (d if isinstance(d, list) else [])]
    if q:
        low = q.lower()
        items = [x for x in items
                 if low in x["full_name"].lower() or low in (x["desc"] or "").lower()]
    return {"ok": True, "items": items, "scope": "mine"}


def repo_info(full: str) -> dict:
    ok, d = _api("GET", "/repos/" + str(full or "").strip("/"))
    if not ok:
        return {"ok": False, "error": d}
    return {"ok": True, "repo": _fmt_repo(d)}


def contents(full: str, path: str = "") -> dict:
    sub = str(path or "").strip("/")
    ok, d = _api("GET", "/repos/%s/contents" % full + (("/" + sub) if sub else ""))
    if not ok:
        return {"ok": False, "error": d}
    if isinstance(d, dict):            # 单个文件
        return {"ok": True, "file": {"name": d.get("name"),
                                     "size": d.get("size"),
                                     "url": d.get("html_url"),
                                     "download": d.get("download_url")}}
    items = []
    for x in (d or []):
        items.append({"name": x.get("name"), "type": x.get("type"),
                      "size": x.get("size"), "path": x.get("path")})
    items.sort(key=lambda x: (0 if x["type"] == "dir" else 1, (x["name"] or "").lower()))
    return {"ok": True, "items": items, "path": path}


def releases(full: str) -> dict:
    ok, d = _api("GET", "/repos/%s/releases" % full, params={"per_page": 50})
    if not ok:
        return {"ok": False, "error": d}
    out = []
    for r in (d if isinstance(d, list) else []):
        out.append({"id": r.get("id"), "tag": r.get("tag_name"),
                    "name": r.get("name") or r.get("tag_name"),
                    "draft": bool(r.get("draft")), "pre": bool(r.get("prerelease")),
                    "created": r.get("created_at"),
                    "url": r.get("html_url"),
                    "assets": [{"name": a.get("name"), "size": a.get("size"),
                                "state": a.get("state"),
                                "downloads": a.get("download_count")}
                               for a in (r.get("assets") or [])]})
    return {"ok": True, "items": out}


def tags(full: str) -> dict:
    ok, d = _api("GET", "/repos/%s/tags" % full, params={"per_page": 100})
    if not ok:
        return {"ok": False, "error": d}
    return {"ok": True, "items": [{"name": t.get("name")}
                                  for t in (d if isinstance(d, list) else [])]}


# =====================================================================
#  5. 版本发布（Release + 附件上传）
# =====================================================================
def create_release(full: str, tag: str, name: str = "", body: str = "",
                   target: str = "", draft: bool = False,
                   prerelease: bool = False) -> dict:
    tag = str(tag or "").strip()
    if not tag:
        return {"ok": False, "error": "版本号（tag）不能为空，例如 v1.2.0"}
    payload = {"tag_name": tag,
               "name": str(name or tag),
               "body": str(body or ""),
               "draft": bool(draft),
               "prerelease": bool(prerelease)}
    if target:
        payload["target_commitish"] = str(target)
    ok, d = _api("POST", "/repos/%s/releases" % full, json_body=payload)
    if not ok:
        return {"ok": False, "error": d}
    return {"ok": True, "id": d.get("id"), "tag": d.get("tag_name"),
            "url": d.get("html_url"), "upload_url": d.get("upload_url")}


def update_release(full: str, rid, patch: dict) -> dict:
    allow = {"tag_name", "name", "body", "draft", "prerelease", "target_commitish"}
    payload = {k: v for k, v in (patch or {}).items() if k in allow}
    if not payload:
        return {"ok": False, "error": "没有要改的字段"}
    ok, d = _api("PATCH", "/repos/%s/releases/%s" % (full, rid), json_body=payload)
    if not ok:
        return {"ok": False, "error": d}
    return {"ok": True, "id": d.get("id"), "tag": d.get("tag_name")}


def delete_release(full: str, rid) -> dict:
    ok, d = _api("DELETE", "/repos/%s/releases/%s" % (full, rid), allow_404=True)
    if not ok:
        return {"ok": False, "error": d}
    return {"ok": True}


class _ProgressReader:
    """给 requests 用的文件包装：一边读一边把百分比写进 job。"""

    def __init__(self, path: str, job_id: str = "", start: int = 45, span: int = 50):
        self.path = path
        self.f = open(path, "rb")
        self.total = max(1, os.path.getsize(path))
        self.sent = 0
        self.job_id = job_id
        self.start = start
        self.span = span

    def __len__(self):
        return self.total

    def read(self, n=-1):
        b = self.f.read(n if (n is not None and n > 0) else 1024 * 1024)
        if b:
            self.sent += len(b)
            pct = self.start + int(self.span * self.sent / self.total)
            _step(self.job_id, min(99, pct),
                  "上传中 %d / %d MB…" % (self.sent // 1048576, self.total // 1048576))
        return b

    def close(self):
        try:
            self.f.close()
        except Exception:
            pass


def upload_asset(full: str, rid, path: str, filename: str = "",
                 job_id: str = "") -> dict:
    """把本地文件作为 Release 附件传上去（大文件走流式 + 进度）。"""
    if not os.path.isfile(path):
        return {"ok": False, "error": "文件不存在：%s" % path}
    name = str(filename or os.path.basename(path) or "asset.bin")
    url = "%s/repos/%s/releases/%s/assets" % (UPLOADS, full, rid)
    headers = {"Authorization": "Bearer " + _need_token(),
               "User-Agent": UA,
               "Content-Type": "application/octet-stream",
               "Accept": "application/vnd.github+json"}
    pr = _ProgressReader(path, job_id)
    try:
        r = requests.post(url, params={"name": name}, data=pr,
                          headers=headers, timeout=1800)
    except requests.RequestException as e:
        pr.close()
        return {"ok": False, "error": "上传中断：%s" % type(e).__name__}
    pr.close()
    if r.status_code >= 400:
        return {"ok": False, "error": _friendly(r.status_code, r.text or "")}
    try:
        d = r.json()
    except Exception:
        d = {}
    return {"ok": True, "name": d.get("name") or name,
            "size": d.get("size"), "url": d.get("browser_download_url")}


def publish_async(full: str, tag: str, name: str = "", body: str = "",
                  filepath: str = "", filename: str = "",
                  draft: bool = False, prerelease: bool = False,
                  target: str = "", reuse: bool = True) -> dict:
    """建 Release（同 tag 已有就复用）+ 传附件，后台跑。"""
    if not full:
        return {"ok": False, "error": "没选仓库"}
    jid = new_job("release", "发布 %s @ %s" % (full, tag))
    title = str(name or tag)

    def work():
        try:
            _step(jid, 5, "检查是否已有同版本 Release…")
            rid, created = None, False
            if reuse:
                ok, rel = releases(full)
                if ok:
                    for r in rel.get("items") or []:
                        if r.get("tag") == tag:
                            rid = r.get("id")
                            break
            if rid is None:
                _step(jid, 15, "创建 Release %s…" % tag)
                r = create_release(full, tag, title, body, target, draft, prerelease)
                if not r.get("ok"):
                    _finish(jid, False, str(r.get("error")), r)
                    return
                rid, created = r.get("id"), True
            else:
                _step(jid, 20, "复用已有 Release（%s）" % tag)
                if body:
                    update_release(full, rid, {"body": body, "name": title})
            up = {"ok": True, "name": ""}
            if filepath:
                _step(jid, 45, "开始上传 %s…" % (filename or os.path.basename(filepath)))
                up = upload_asset(full, rid, filepath, filename, jid)
                if not up.get("ok"):
                    _finish(jid, False, str(up.get("error")), up)
                    return
            _finish(jid, True, "", {"release_id": rid, "created": created,
                                    "tag": tag, "asset": up.get("name") or "",
                                    "asset_url": up.get("url") or "",
                                    "repo": full})
        except Exception as e:                       # noqa: BLE001
            _finish(jid, False, "%s: %s" % (type(e).__name__, e), {})

    threading.Thread(target=work, daemon=True).start()
    return {"ok": True, "job": jid}


# =====================================================================
#  6. 代码推送（用 token，不写进 .git/config）
# =====================================================================
def _git(args, cwd: str, timeout: int = 300):
    try:
        p = subprocess.run(["git"] + args, cwd=cwd, capture_output=True,
                           text=True, encoding="utf-8", errors="replace",
                           timeout=timeout)
        return p.returncode, (p.stdout or ""), (p.stderr or "")
    except FileNotFoundError:
        return 127, "", "本机没有 git 命令（先装 Git for Windows）"
    except subprocess.TimeoutExpired:
        return 124, "", "git 超时（%d 秒）" % timeout


def push_async(full: str, branch: str = "main", message: str = "",
               project: str = "") -> dict:
    if not full:
        return {"ok": False, "error": "没选仓库（owner/repo）"}
    token = _need_token()
    if not token:
        return {"ok": False, "error": "还没登录 GitHub"}
    jid = new_job("push", "推送 %s → %s" % (project or "当前项目", full))
    branch = str(branch or "main").strip() or "main"
    msg = str(message or "").strip() or ("更新 %s" % time.strftime("%Y-%m-%d %H:%M"))

    def work():
        logs = []
        try:
            from . import workspace as _ws
            proj = str(project or "").strip() or _ws.active_project()
            if not proj:
                _finish(jid, False, "没有打开的项目（先在开发台选一个项目）", {})
                return
            d = _ws.root(_ws.safe_project(proj))
            _step(jid, 10, "准备仓库 %s…" % proj)
            if not os.path.isdir(os.path.join(d, ".git")):
                rc, out, err = _git(["init"], d)
                logs.append("git init: " + (out or err or "ok").strip())
            rc, nm, _ = _git(["config", "user.name"], d)
            if rc != 0 or not nm.strip():
                _git(["config", "user.name", "local-multimodal"], d)
                _git(["config", "user.email", "local@localhost"], d)
                logs.append("已补默认 git 身份（仅本项目）")
            _step(jid, 25, "提交改动…")
            _git(["add", "-A"], d)
            rc, out, err = _git(["commit", "-m", msg], d)
            logs.append(("已提交：" + (out.splitlines()[0] if out else msg)) if rc == 0
                        else ("无需提交（%s）" % (err.splitlines()[0] if err else "工作区干净")))
            _git(["branch", "-M", branch], d)
            _step(jid, 45, "推送到 GitHub…")
            url = "https://x-access-token:%s@github.com/%s.git" % (token, full)
            rc, out, err = _git(["push", url, "HEAD:refs/heads/%s" % branch], d, 600)
            tail = _scrub((out or "")[-1200:] + ("\n" + err if err else ""))
            if tail.strip():
                logs.append(tail.strip())
            if rc != 0:
                tip = tail
                if "Authentication failed" in tip or "403" in tip:
                    tip += "\n（token 没有这个仓库的写权限）"
                _finish(jid, False, tip[-600:] or "push 失败", {"logs": logs})
                return
            _finish(jid, True, "", {"branch": branch, "repo": full,
                                    "logs": logs})
        except Exception as e:                       # noqa: BLE001
            _finish(jid, False, "%s: %s" % (type(e).__name__, e), {"logs": logs})

    threading.Thread(target=work, daemon=True).start()
    return {"ok": True, "job": jid}


# =====================================================================
#  7. 插件：搜索（复用 MCP 市场）+ 发布（走 Release）
# =====================================================================
def search_plugins(q: str = "", limit: int = 20) -> dict:
    from . import mcp_hub as _mh
    try:
        cat = _mh.catalog(q or "mcp", include_github=True)
    except Exception as e:                           # noqa: BLE001
        return {"ok": False, "error": "%s: %s" % (type(e).__name__, e)}
    out = []
    for it in (cat.get("items") or [])[:limit]:
        out.append({"key": it.get("key"), "name": it.get("name"),
                    "desc": it.get("desc") or it.get("description") or "",
                    "runtime": it.get("runtime") or "", "src": "builtin",
                    "homepage": it.get("homepage") or ""})
    for it in (cat.get("github") or [])[:limit]:
        out.append({"key": it.get("key") or it.get("full_name"),
                    "name": it.get("name") or it.get("full_name"),
                    "desc": it.get("desc") or it.get("description") or "",
                    "runtime": it.get("runtime") or "github", "src": "github",
                    "stars": it.get("stars"),
                    "url": it.get("homepage") or it.get("html_url") or it.get("url") or ""})
    return {"ok": True, "items": out, "warn": cat.get("warn") or ""}


# =====================================================================
#  8. 任务表
# =====================================================================
def new_job(kind: str, title: str = "") -> str:
    jid = "gh%d_%d" % (int(time.time() * 1000), len(_JOB_ORDER))
    with _JOB_LOCK:
        _JOBS[jid] = {"id": jid, "kind": kind, "title": title or kind,
                      "percent": 0, "stage": "准备中…", "done": False,
                      "ok": False, "error": "", "result": None,
                      "started": time.time(), "ended": 0}
        _JOB_ORDER.append(jid)
        while len(_JOB_ORDER) > JOB_KEEP:
            _JOBS.pop(_JOB_ORDER.pop(0), None)
    return jid


def _step(jid: str, pct: int, stage: str) -> None:
    if not jid:
        return
    with _JOB_LOCK:
        j = _JOBS.get(jid)
        if j and not j["done"]:
            j["percent"] = max(j["percent"], int(pct))
            j["stage"] = str(stage)


def _finish(jid: str, ok: bool, error: str = "", result=None) -> None:
    if not jid:
        return
    with _JOB_LOCK:
        j = _JOBS.get(jid)
        if not j:
            return
        j["done"] = True
        j["ok"] = bool(ok)
        j["error"] = _scrub(error)
        j["result"] = result
        j["percent"] = 100 if ok else j.get("percent", 0)
        j["stage"] = "完成" if ok else ("失败：%s" % _scrub(error))
        j["ended"] = time.time()


def job_status(jid: str) -> dict:
    with _JOB_LOCK:
        j = _JOBS.get(str(jid or ""))
        if not j:
            return {"ok": False, "error": "没有这个任务（可能已过期）"}
        return {"ok": True, "job": dict(j)}


# =====================================================================
#  9. 浏览 GitHub（2026-11-29）
#     目的：让**对话里的模型**能自己看 GitHub，而不是只能让用户点界面。
#     已登录时私有仓库也能读；没登录也能读公开仓库（60 次/小时的限速）。
# =====================================================================
MAX_FILE_CHARS = 60000


def _full(full: str) -> str:
    """把各种写法（https URL / ssh / owner/repo）统一成 owner/repo。"""
    f = str(full or "").strip().strip("/")
    for pre in ("https://github.com/", "http://github.com/", "github.com/"):
        if f.lower().startswith(pre):
            f = f[len(pre):]
            break
    if f.startswith("git@github.com:"):
        f = f[len("git@github.com:"):]
    if f.endswith(".git"):
        f = f[:-4]
    return f.strip("/")


def _decode_content(d: dict) -> str:
    """contents API 返回的是 base64（带换行），这里解成文本。"""
    import base64
    raw = str((d or {}).get("content") or "")
    if str((d or {}).get("encoding") or "") == "base64" and raw:
        try:
            return base64.b64decode(raw).decode("utf-8", errors="replace")
        except Exception:                            # noqa: BLE001
            return ""
    return raw


def read_file(full: str, path: str, ref: str = "") -> dict:
    """读一个文件的正文（超过 6 万字截断，避免把上下文撑爆）。"""
    f = _full(full)
    p = str(path or "").strip("/")
    if not f:
        return {"ok": False, "error": "要仓库名（owner/repo）"}
    if not p:
        return {"ok": False, "error": "要文件路径（比如 src/main.py）"}
    params = {"ref": ref} if str(ref or "").strip() else None
    ok, d = _api("GET", "/repos/%s/contents/%s" % (f, p), params=params)
    if not ok:
        return {"ok": False, "error": d}
    if isinstance(d, list):
        return {"ok": False, "error": "%s 是目录，不是文件（用 tree 看目录）" % p}
    text = _decode_content(d)
    return {"ok": True, "repo": f, "path": p,
            "name": (d or {}).get("name") or os.path.basename(p),
            "size": (d or {}).get("size"),
            "url": (d or {}).get("html_url") or "",
            "text": text[:MAX_FILE_CHARS],
            "truncated": len(text) > MAX_FILE_CHARS,
            "lines": text[:MAX_FILE_CHARS].count("\n") + 1}


def default_branch(full: str) -> str:
    ok, d = _api("GET", "/repos/" + _full(full), timeout=20)
    return ((d or {}).get("default_branch") if ok else "") or "main"


def tree(full: str, path: str = "", ref: str = "") -> dict:
    """列某一层的文件/目录（递归接口一次拿全，但只回这一层）。"""
    f = _full(full)
    if not f:
        return {"ok": False, "error": "要仓库名（owner/repo）"}
    br = str(ref or "").strip() or default_branch(f)
    ok, d = _api("GET", "/repos/%s/git/trees/%s" % (f, br),
                 params={"recursive": "1"}, timeout=30)
    if not ok:
        return {"ok": False, "error": d}
    pre = str(path or "").strip("/")
    items = []
    for x in ((d or {}).get("tree") or []):
        p = str(x.get("path") or "")
        if pre:
            if not p.startswith(pre + "/"):
                continue
            rest = p[len(pre) + 1:]
        else:
            rest = p
        if not rest or "/" in rest:          # 只给这一层，别一次几千条
            continue
        items.append({"name": rest, "path": p,
                      "type": "dir" if x.get("type") == "tree" else "file",
                      "size": x.get("size")})
    items.sort(key=lambda x: (0 if x["type"] == "dir" else 1, x["name"].lower()))
    return {"ok": True, "repo": f, "ref": br, "path": pre, "items": items,
            "truncated": bool((d or {}).get("truncated")),
            "total": len((d or {}).get("tree") or [])}


def search_repos(q: str, page: int = 1, sort: str = "stars") -> dict:
    """全站搜仓库（不需要登录也能搜，登录后额度更高）。"""
    kw = str(q or "").strip() or "mcp"
    ok, d = _api("GET", "/search/repositories",
                 params={"q": kw, "sort": sort or "stars", "order": "desc",
                         "per_page": 30, "page": max(1, int(page or 1))},
                 timeout=25)
    if not ok:
        return {"ok": False, "error": d}
    return {"ok": True, "q": kw, "total": (d or {}).get("total_count") or 0,
            "items": [_fmt_repo(x) for x in ((d or {}).get("items") or [])]}


def search_code(q: str, page: int = 1) -> dict:
    """搜代码（GitHub 要求必须登录才能搜代码）。"""
    kw = str(q or "").strip()
    if not kw:
        return {"ok": False, "error": "要给搜索关键词"}
    ok, d = _api("GET", "/search/code",
                 params={"q": kw, "per_page": 30, "page": max(1, int(page or 1))},
                 timeout=25)
    if not ok:
        return {"ok": False, "error": d}
    items = []
    for x in ((d or {}).get("items") or []):
        repo = ((x.get("repository") or {}).get("full_name") or "")
        items.append({"repo": repo, "path": x.get("path") or "",
                      "name": x.get("name") or "",
                      "url": x.get("html_url") or "",
                      "score": x.get("score")})
    return {"ok": True, "q": kw, "total": (d or {}).get("total_count") or 0,
            "items": items}


def branches(full: str) -> dict:
    f = _full(full)
    ok, d = _api("GET", "/repos/%s/branches" % f, params={"per_page": 100})
    if not ok:
        return {"ok": False, "error": d}
    return {"ok": True, "repo": f,
            "items": [{"name": b.get("name"),
                       "sha": ((b.get("commit") or {}).get("sha") or "")[:8],
                       "protected": bool(b.get("protected"))}
                      for b in (d if isinstance(d, list) else [])]}


def commits(full: str, branch: str = "", limit: int = 20) -> dict:
    f = _full(full)
    params = {"per_page": max(1, min(100, int(limit or 20)))}
    if str(branch or "").strip():
        params["sha"] = str(branch).strip()
    ok, d = _api("GET", "/repos/%s/commits" % f, params=params)
    if not ok:
        return {"ok": False, "error": d}
    out = []
    for c in (d if isinstance(d, list) else []):
        cm = c.get("commit") or {}
        au = cm.get("author") or {}
        out.append({"sha": (c.get("sha") or "")[:8],
                    "msg": (cm.get("message") or "").splitlines()[0][:200],
                    "author": au.get("name") or "",
                    "date": au.get("date") or "",
                    "url": c.get("html_url") or ""})
    return {"ok": True, "repo": f, "branch": str(branch or ""), "items": out}


def compare(full: str, base: str, head: str) -> dict:
    f = _full(full)
    if not str(base or "").strip() or not str(head or "").strip():
        return {"ok": False, "error": "compare 要 base 和 head（比如 base=main, head=feature-x）"}
    ok, d = _api("GET", "/repos/%s/compare/%s...%s" % (f, base, head), timeout=30)
    if not ok:
        return {"ok": False, "error": d}
    files = []
    for x in ((d or {}).get("files") or [])[:60]:
        files.append({"file": x.get("filename"),
                      "status": x.get("status"),
                      "add": x.get("additions"), "del": x.get("deletions"),
                      "patch": (x.get("patch") or "")[:1500]})
    return {"ok": True, "repo": f, "base": base, "head": head,
            "status": (d or {}).get("status"),
            "ahead": (d or {}).get("ahead_by"), "behind": (d or {}).get("behind_by"),
            "commits": len((d or {}).get("commits") or []),
            "files": files, "files_total": len((d or {}).get("files") or [])}


def issues(full: str, state: str = "open", limit: int = 20) -> dict:
    f = _full(full)
    ok, d = _api("GET", "/repos/%s/issues" % f,
                 params={"state": state or "open",
                         "per_page": max(1, min(100, int(limit or 20)))})
    if not ok:
        return {"ok": False, "error": d}
    out = []
    for x in (d if isinstance(d, list) else []):
        if x.get("pull_request"):          # issues 接口会把 PR 混进来，剔掉
            continue
        out.append({"number": x.get("number"), "title": x.get("title"),
                    "state": x.get("state"),
                    "user": ((x.get("user") or {}).get("login") or ""),
                    "comments": x.get("comments"),
                    "created": x.get("created_at"), "url": x.get("html_url")})
    return {"ok": True, "repo": f, "items": out}


def pulls(full: str, state: str = "open", limit: int = 20) -> dict:
    f = _full(full)
    ok, d = _api("GET", "/repos/%s/pulls" % f,
                 params={"state": state or "open",
                         "per_page": max(1, min(100, int(limit or 20)))})
    if not ok:
        return {"ok": False, "error": d}
    out = []
    for x in (d if isinstance(d, list) else []):
        out.append({"number": x.get("number"), "title": x.get("title"),
                    "state": x.get("state"),
                    "user": ((x.get("user") or {}).get("login") or ""),
                    "head": ((x.get("head") or {}).get("ref") or ""),
                    "base": ((x.get("base") or {}).get("ref") or ""),
                    "draft": bool(x.get("draft")),
                    "merged": bool(x.get("merged_at")),
                    "created": x.get("created_at"), "url": x.get("html_url")})
    return {"ok": True, "repo": f, "items": out}


def create_repo(name: str, private: bool = True, desc: str = "",
                owner: str = "") -> dict:
    """建一个新仓库（默认私有）。owner 给了就走组织。"""
    nm = str(name or "").strip().strip("/")
    if not nm:
        return {"ok": False, "error": "要给仓库名"}
    body = {"name": nm, "private": bool(private),
            "description": str(desc or ""), "auto_init": False}
    own = str(owner or "").strip()
    path = "/user/repos"
    if own:
        # 只有 owner 不是当前登录账号时才按组织建仓；
        # 否则 /orgs/<自己的用户名>/repos 会 404（它不是组织）。
        ok_u, u = _api("GET", "/user", timeout=15)
        login = str((u or {}).get("login") or "") if ok_u else ""
        if login and own.lower() != login.lower():
            path = "/orgs/%s/repos" % own
    ok, d = _api("POST", path, json_body=body, timeout=30)
    if not ok:
        return {"ok": False, "error": d}
    return {"ok": True, "repo": _fmt_repo(d)}


# --------------------------------------------------------------- 本地 git：推 / 拉 / 克隆
def _proj_dir(project: str = ""):
    from . import workspace as _ws
    proj = str(project or "").strip() or _ws.active_project()
    return proj, _ws.root(_ws.safe_project(proj))


def _token_url(full: str, token: str) -> str:
    """带 token 的 https 地址。**只用于这一次命令，不写进 .git/config。**"""
    f = _full(full)
    if token:
        return "https://x-access-token:%s@github.com/%s.git" % (token, f)
    return "https://github.com/%s.git" % f


def push_sync(full: str, branch: str = "main", message: str = "",
              project: str = "", create: bool = True,
              private: bool = True) -> dict:
    """同步推送（对话里用）。远端不存在时按用户选择**自动建私有仓库**。"""
    f = _full(full)
    if not f:
        return {"ok": False, "error": "没给仓库（owner/repo）"}
    token = _need_token()
    if not token:
        return {"ok": False, "error": "还没登录 GitHub —— 先在 GitHub 面板登录（浏览器登录最省事）"}
    branch = str(branch or "main").strip() or "main"
    msg = str(message or "").strip() or ("更新 %s" % time.strftime("%Y-%m-%d %H:%M"))
    logs = []
    created = False
    ok, _info = _api("GET", "/repos/" + f, token=token, timeout=20, allow_404=True)
    # ⚠️ allow_404=True 时 404 会返回 (True, None) —— 只看 ok 会误判成"仓库存在"，
    #    自动建仓永远不触发。必须同时看有没有数据。
    exists = bool(ok and _info)
    if not exists:
        if not create:
            return {"ok": False, "error": "远端仓库 %s 不存在，而且你选了不自动建仓" % f}
        r = create_repo(f.split("/")[-1], private=private,
                        owner=(f.split("/")[0] if f.count("/") == 1 else ""))
        if not r.get("ok"):
            return {"ok": False, "error": "自动建仓失败：%s" % r.get("error")}
        created = True
        logs.append("已自动创建%s仓库 %s" % ("私有" if private else "公开", f))
    try:
        proj, d = _proj_dir(project)
    except Exception as e:                           # noqa: BLE001
        return {"ok": False, "error": str(e)}
    if not os.path.isdir(os.path.join(d, ".git")):
        rc, out, err = _git(["init"], d)
        logs.append("git init: " + (out or err or "ok").strip()[:200])
        if rc != 0:
            return {"ok": False, "error": err or out, "logs": logs}
    rc, nm, _ = _git(["config", "user.name"], d)
    if rc != 0 or not nm.strip():
        _git(["config", "user.name", "local-multimodal"], d)
        _git(["config", "user.email", "local@localhost"], d)
        logs.append("已补默认 git 身份（仅本项目）")
    _git(["add", "-A"], d)
    rc, out, err = _git(["commit", "-m", msg], d)
    logs.append(("已提交：" + (out.splitlines()[0] if out else msg)) if rc == 0
                else ("无需提交（%s）" % (err.splitlines()[0] if err else "工作区干净")))
    _git(["branch", "-M", branch], d)
    rc, out, err = _git(["push", _token_url(f, token),
                         "HEAD:refs/heads/%s" % branch], d, 600)
    tail = _scrub((out or "")[-800:] + ("\n" + err if err else "")).strip()
    if tail:
        logs.append(tail)
    if rc != 0:
        tip = tail or "push 失败"
        if "Authentication failed" in tip or "403" in tip:
            tip += "\n（这个 token 没有该仓库的写权限）"
        return {"ok": False, "error": tip[-600:], "logs": logs,
                "repo": f, "created": created}
    return {"ok": True, "repo": f, "branch": branch, "project": proj,
            "created": created, "logs": logs}


def pull_sync(full: str, branch: str = "", project: str = "") -> dict:
    """把远端最新代码拉进当前项目。本地有改动**先 stash、拉完恢复**（用户明确要求）。"""
    f = _full(full)
    if not f:
        return {"ok": False, "error": "没给仓库（owner/repo）"}
    token = _need_token()
    try:
        proj, d = _proj_dir(project)
    except Exception as e:                           # noqa: BLE001
        return {"ok": False, "error": str(e)}
    br = str(branch or "").strip() or default_branch(f)
    logs = []
    fresh = not os.path.isdir(os.path.join(d, ".git"))
    if fresh:
        rc, out, err = _git(["init"], d)
        if rc != 0:
            return {"ok": False, "error": err or out, "logs": logs}
        logs.append("git init（这个项目之前没有 .git）")
    rc, out, err = _git(["remote", "get-url", "origin"], d)
    if rc != 0:
        _git(["remote", "add", "origin", "https://github.com/%s.git" % f], d)
        logs.append("origin 已设为 %s" % f)
    elif _full(out) != f:
        logs.append("注意：这个项目原来的 origin 是 %s（本次按 %s 拉取）" % (out.strip(), f))

    stashed = False
    rc, dirty, _ = _git(["status", "--porcelain"], d)
    if (dirty or "").strip():
        rc2, o2, e2 = _git(["stash", "push", "-u", "-m",
                            "auto-stash before pull " + time.strftime("%Y-%m-%d %H:%M")], d)
        if rc2 != 0:
            return {"ok": False, "logs": logs,
                    "error": "本地有未提交改动，自动暂存失败：%s" % (e2 or o2)}
        stashed = True
        logs.append("已暂存本地改动（%d 处）" % len(dirty.splitlines()))

    rc, out, err = _git(["fetch", _token_url(f, token), br], d, 600)
    if rc != 0:
        if stashed:
            _git(["stash", "pop"], d)
        return {"ok": False, "error": _scrub(err or out)[-600:], "logs": logs}

    if fresh:
        rc, out, err = _git(["checkout", "-B", br, "FETCH_HEAD"], d, 300)
        logs.append("已检出 %s（首次拉取）" % br)
    else:
        rc, out, err = _git(["merge", "--no-edit", "FETCH_HEAD"], d, 300)
        if rc == 0:
            logs.append((out or "").strip()[-500:] or "已合并到最新")
    if rc != 0:
        _git(["merge", "--abort"], d)
        if stashed:
            _git(["stash", "pop"], d)
        return {"ok": False, "logs": logs,
                "error": "合并失败（很可能有冲突，已回滚）：\n" + _scrub((err or out)[-700:])}
    if stashed:
        rc, o, e = _git(["stash", "pop"], d)
        if rc != 0:
            logs.append("⚠️ 本地改动恢复时有冲突，改动仍留在 stash 里"
                        "（git stash list 能看到，需要手动处理）")
        else:
            logs.append("本地改动已恢复")
    return {"ok": True, "repo": f, "branch": br, "project": proj, "logs": logs}


def clone_sync(full: str, name: str = "", branch: str = "",
               project: str = "") -> dict:
    """把仓库下载成工作区里的一个新项目，并切过去。"""
    from . import workspace as _ws
    f = _full(full)
    if not f:
        return {"ok": False, "error": "没给仓库（owner/repo）"}
    nm = str(name or project or "").strip() or f.split("/")[-1]
    try:
        nm = _ws.safe_project(nm)
    except ValueError:
        nm = re.sub(r"[^0-9A-Za-z._\-\u4e00-\u9fa5]+", "_", nm) or "repo"
    d = os.path.join(_ws.base(), nm)
    if os.path.isdir(d) and os.listdir(d):
        return {"ok": False, "error": "工作区里已经有非空项目「%s」，换个名字（project 参数）" % nm}
    token = _need_token()
    logs = []
    rc, out, err = _git(["clone", _token_url(f, token), d],
                        _ws.base(), 900)
    if rc != 0:
        return {"ok": False, "error": _scrub(err or out)[-600:] or "clone 失败"}
    logs.append("已克隆 %s → 工作区/%s" % (f, nm))
    br = str(branch or "").strip()
    if br:
        rc2, o2, e2 = _git(["checkout", br], d)
        logs.append(("已切到分支 " + br) if rc2 == 0 else ("切分支失败：" + (e2 or o2)[:200]))
    try:
        _ws.set_active_project(nm)
        logs.append("已切换到项目「%s」" % nm)
    except Exception:                                # noqa: BLE001
        pass
    return {"ok": True, "repo": f, "name": nm, "branch": br or "默认", "logs": logs}
