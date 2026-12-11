# -*- coding: utf-8 -*-
"""MCP 插件市场 —— 发现 / 安装 / 版本检测 / 更新 / 推荐。

## 这个模块和 mcp.py 的分工
    mcp.py      协议层：连服务器、拉工具、转发调用（"怎么用"）
    mcp_hub.py  运营层：有什么可装、装到哪、有没有新版、推荐什么（"装什么"）

## 三条设计约束（都是踩过的坑）

1. **内置清单必须是真的**。清单里的每个包都逐个查过 npm / PyPI 注册表
   （见 2026-11-28 那次核对：`server-fetch` / `server-sqlite` / `server-sentry`
   在 npm 上根本不存在，属于"名字听着合理但装了必失败"，因此不入清单）。
   清单条目只描述"怎么起这个服务器"，装的时候仍然会真连一次，失败如实报错。

2. **进度必须可观测**。`npx` 首次拉包可能几十秒，同步接口会让前端像卡死。
   所以安装/更新都走后台线程 + `_JOBS` 状态表，前端轮询拿 stage/percent。
   job 只保留最近 40 个，避免内存无限长。

3. **版本检测要能离线降级**。查不到注册表不是"没有更新"，是"查不到" ——
   两种状态必须分开报（`unknown` vs `latest`），否则用户会以为已经是最新版。

## 数据落点
    data/mcp/servers.json     服务器配置（mcp.py 维护，这里只读 + 通过它写）
    data/mcp/hub_state.json   拒绝过的推荐、上次检测时间、各服务器的已装版本
"""
from __future__ import annotations

import json
import logging
import os
import re
import shutil
import subprocess
import threading
import time
import urllib.parse
import urllib.request

from . import config

logger = logging.getLogger(__name__)

_LOCK = threading.RLock()
_JOBS = {}          # job_id -> dict
_JOB_ORDER = []     # 只留最近 40 个

JOB_KEEP = 40

# =====================================================================
#  内置精选清单
# =====================================================================
# 字段说明：
#   key     稳定标识（推荐/拒绝记录用它，改名不影响）
#   runtime npm / pypi / http
#   args    启动参数模板，{XXX} 会被 need 里用户填的值替换
#   need    安装时必须补的参数（没有默认值就一定要用户填）
#   env     需要用户填的环境变量（KEY=说明）
# ⚠️ 只放**核实过真实存在**的包。新增前先查一次注册表。
CATALOG = [
    {
        "key": "filesystem",
        "name": "文件系统",
        "runtime": "npm",
        "pkg": "@modelcontextprotocol/server-filesystem",
        "desc": "读写本机指定目录里的文件：列目录、读内容、搜索、新建、移动。沙箱限定在你给的目录内。",
        "tags": ["文件", "本地", "目录", "读写", "搜索", "整理"],
        "args": ["-y", "@modelcontextprotocol/server-filesystem", "{PATH}"],
        "need": [{"key": "PATH", "label": "允许访问的目录（绝对路径）", "default": ""}],
        "homepage": "https://github.com/modelcontextprotocol/servers/tree/main/src/filesystem",
    },
    {
        "key": "memory",
        "name": "知识图谱记忆",
        "runtime": "npm",
        "pkg": "@modelcontextprotocol/server-memory",
        "desc": "把实体和关系存成知识图谱，跨会话记住人和事。适合长期项目里的关系梳理。",
        "tags": ["记忆", "知识图谱", "实体", "关系", "长期"],
        "args": ["-y", "@modelcontextprotocol/server-memory"],
        "need": [],
        "homepage": "https://github.com/modelcontextprotocol/servers/tree/main/src/memory",
    },
    {
        "key": "sequential-thinking",
        "name": "分步思考",
        "runtime": "npm",
        "pkg": "@modelcontextprotocol/server-sequential-thinking",
        "desc": "把复杂问题拆成可回溯的思考步骤，支持中途修正。适合推理链较长的任务。",
        "tags": ["思考", "推理", "拆解", "步骤", "规划"],
        "args": ["-y", "@modelcontextprotocol/server-sequential-thinking"],
        "need": [],
        "homepage": "https://github.com/modelcontextprotocol/servers/tree/main/src/sequentialthinking",
    },
    {
        "key": "fetch",
        "name": "网页抓取",
        "runtime": "pypi",
        "pkg": "mcp-server-fetch",
        "desc": "抓网页并转成干净的 Markdown，长文自动截断。比直接请求更适合读文章正文。",
        "tags": ["网页", "抓取", "读取", "文章", "markdown", "url"],
        "args": ["mcp-server-fetch"],
        "need": [],
        "homepage": "https://github.com/modelcontextprotocol/servers/tree/main/src/fetch",
    },
    {
        "key": "git",
        "name": "Git 仓库",
        "runtime": "pypi",
        "pkg": "mcp-server-git",
        "desc": "对本地 git 仓库做状态查看、提交历史、diff、分支切换等操作。",
        "tags": ["git", "代码", "仓库", "提交", "版本", "diff"],
        "args": ["mcp-server-git", "--repository", "{PATH}"],
        "need": [{"key": "PATH", "label": "本地仓库路径", "default": ""}],
        "homepage": "https://github.com/modelcontextprotocol/servers/tree/main/src/git",
    },
    {
        "key": "time",
        "name": "时间与时区",
        "runtime": "pypi",
        "pkg": "mcp-server-time",
        "desc": "查任意时区的当前时间、做时区换算。",
        "tags": ["时间", "时区", "日期", "换算"],
        "args": ["mcp-server-time"],
        "need": [],
        "homepage": "https://github.com/modelcontextprotocol/servers/tree/main/src/time",
    },
    {
        "key": "sqlite",
        "name": "SQLite 数据库",
        # 原来走 pypi 装 mcp-server-sqlite。但那个包最后一版 2025-4-25 是按
        # mcp 1.x 写的，本机 mcp 已是 2.3.0，进程一起来就
        # AttributeError: 'Server' object has no attribute 'list_resources'
        # （用户 2026-11-29 实测：接入一直失败）。改为随应用自带的内置实现。
        "runtime": "builtin",
        "builtin_version": "1.0.0",
        "pkg": "mcp-server-sqlite",
        "desc": "对本地 SQLite 文件执行查询、看表结构、做数据分析。"
                "（应用内置，不依赖外部包，装了就能用）",
        "tags": ["数据库", "sqlite", "查询", "sql", "数据"],
        "args": ["--db-path", "{PATH}"],
        # auto=sqlite_db：留空时后端自动在 data/mcp/sqlite/ 下建一个空库并填进去。
        # 用户原话（2026-11-29）：「DB文件地址我不想要手动填啊，接入时自动配置不好吗」
        "need": [{"key": "PATH", "label": ".db 文件路径（留空自动创建）",
                  "default": "", "auto": "sqlite_db"}],
        "homepage": "https://github.com/modelcontextprotocol/servers-archived/tree/main/src/sqlite",
    },
    {
        "key": "github",
        "name": "GitHub",
        "runtime": "npm",
        "pkg": "@modelcontextprotocol/server-github",
        "desc": "查仓库、看 issue / PR、读文件、搜索代码。需要 Personal Access Token。",
        "tags": ["github", "仓库", "issue", "pr", "代码", "开源"],
        "args": ["-y", "@modelcontextprotocol/server-github"],
        "need": [],
        "env": {"GITHUB_PERSONAL_ACCESS_TOKEN": "GitHub 个人访问令牌"},
        "homepage": "https://github.com/modelcontextprotocol/servers-archived/tree/main/src/github",
    },
    {
        "key": "gitlab",
        "name": "GitLab",
        "runtime": "npm",
        "pkg": "@modelcontextprotocol/server-gitlab",
        "desc": "GitLab 的仓库、合并请求、issue 操作。需要 GitLab Token。",
        "tags": ["gitlab", "仓库", "mr", "issue", "代码"],
        "args": ["-y", "@modelcontextprotocol/server-gitlab"],
        "need": [],
        "env": {"GITLAB_PERSONAL_ACCESS_TOKEN": "GitLab 访问令牌",
                "GITLAB_API_URL": "GitLab 地址（自建才需要）"},
        "homepage": "https://github.com/modelcontextprotocol/servers-archived/tree/main/src/gitlab",
    },
    {
        "key": "brave-search",
        "name": "Brave 搜索",
        "runtime": "npm",
        "pkg": "@modelcontextprotocol/server-brave-search",
        "desc": "独立于当前联网工具的网页 / 新闻搜索。需要 Brave API Key。",
        "tags": ["搜索", "网页", "新闻", "检索"],
        "args": ["-y", "@modelcontextprotocol/server-brave-search"],
        "need": [],
        "env": {"BRAVE_API_KEY": "Brave Search API Key"},
        "homepage": "https://github.com/modelcontextprotocol/servers-archived/tree/main/src/brave-search",
    },
    {
        "key": "puppeteer",
        "name": "浏览器自动化",
        "runtime": "npm",
        "pkg": "@modelcontextprotocol/server-puppeteer",
        "desc": "真的开一个浏览器：点按钮、填表单、截图、抓渲染后的页面。适合动态站点。",
        "tags": ["浏览器", "自动化", "截图", "点击", "表单", "渲染"],
        "args": ["-y", "@modelcontextprotocol/server-puppeteer"],
        "need": [],
        "homepage": "https://github.com/modelcontextprotocol/servers-archived/tree/main/src/puppeteer",
    },
    {
        "key": "postgres",
        "name": "PostgreSQL",
        "runtime": "npm",
        "pkg": "@modelcontextprotocol/server-postgres",
        "desc": "连 PostgreSQL 读表结构、跑只读查询。",
        "tags": ["数据库", "postgres", "查询", "sql"],
        "args": ["-y", "@modelcontextprotocol/server-postgres", "{DSN}"],
        "need": [{"key": "DSN", "label": "连接串（postgresql://用户:密码@主机/库）", "default": ""}],
        "homepage": "https://github.com/modelcontextprotocol/servers-archived/tree/main/src/postgres",
    },
    {
        "key": "slack",
        "name": "Slack",
        "runtime": "npm",
        "pkg": "@modelcontextprotocol/server-slack",
        "desc": "读频道消息、发消息、查用户。需要 Slack Bot Token。",
        "tags": ["slack", "消息", "团队", "频道", "聊天"],
        "args": ["-y", "@modelcontextprotocol/server-slack"],
        "need": [],
        "env": {"SLACK_BOT_TOKEN": "Slack Bot Token",
                "SLACK_TEAM_ID": "Slack Team ID"},
        "homepage": "https://github.com/modelcontextprotocol/servers-archived/tree/main/src/slack",
    },
    {
        "key": "google-maps",
        "name": "Google 地图",
        "runtime": "npm",
        "pkg": "@modelcontextprotocol/server-google-maps",
        "desc": "地址解析、周边搜索、路线规划。需要 Google Maps API Key。",
        "tags": ["地图", "路线", "周边", "地址", "导航"],
        "args": ["-y", "@modelcontextprotocol/server-google-maps"],
        "need": [],
        "env": {"GOOGLE_MAPS_API_KEY": "Google Maps API Key"},
        "homepage": "https://github.com/modelcontextprotocol/servers-archived/tree/main/src/google-maps",
    },
    {
        "key": "redis",
        "name": "Redis",
        "runtime": "npm",
        "pkg": "@modelcontextprotocol/server-redis",
        "desc": "读写 Redis 键值、查结构。",
        "tags": ["redis", "缓存", "键值", "数据库"],
        "args": ["-y", "@modelcontextprotocol/server-redis", "{URL}"],
        "need": [{"key": "URL", "label": "Redis 地址（redis://localhost:6379）", "default": ""}],
        "homepage": "https://github.com/modelcontextprotocol/servers-archived/tree/main/src/redis",
    },
    {
        "key": "everything",
        "name": "协议演示（everything）",
        "runtime": "npm",
        "pkg": "@modelcontextprotocol/server-everything",
        "desc": "官方测试服务器，覆盖 MCP 的全部能力。用来验证接入链路是否正常。",
        "tags": ["测试", "演示", "调试", "协议"],
        "args": ["-y", "@modelcontextprotocol/server-everything"],
        "need": [],
        "homepage": "https://github.com/modelcontextprotocol/servers/tree/main/src/everything",
    },
]

_BY_KEY = {c["key"]: c for c in CATALOG}


# =====================================================================
#  路径 / 读写
# =====================================================================
def _dir() -> str:
    d = config.data("mcp")
    os.makedirs(d, exist_ok=True)
    return d


def _state_path() -> str:
    return os.path.join(_dir(), "hub_state.json")


def _read_json(path, default):
    try:
        with open(path, "r", encoding="utf-8") as f:
            return json.load(f)
    except Exception:
        return default


def _write_json(path, obj) -> None:
    os.makedirs(os.path.dirname(path), exist_ok=True)
    tmp = path + ".tmp%d" % (os.getpid() % 10000)
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(obj, f, ensure_ascii=False, indent=2)
    os.replace(tmp, path)


def load_state() -> dict:
    d = _read_json(_state_path(), {})
    if not isinstance(d, dict):
        d = {}
    d.setdefault("rejected", [])
    d.setdefault("installed", {})     # key -> {"version": "x", "at": 0}
    d.setdefault("checked_at", 0)
    return d


def save_state(d: dict) -> None:
    _write_json(_state_path(), d)


# =====================================================================
#  网络（可注入，方便离线测试）
# =====================================================================
def _http_json(url: str, timeout: int = 15):
    req = urllib.request.Request(url, headers={
        "User-Agent": "local-multimodal-assistant/mcp-hub",
        "Accept": "application/json",
    })
    with urllib.request.urlopen(req, timeout=timeout) as r:
        return json.loads(r.read().decode("utf-8", "replace"))


def _npm_url(pkg: str) -> str:
    # scoped 包里的 "/" 必须编码，否则会被当成路径分隔符打到 404
    return "https://registry.npmjs.org/%s/latest" % urllib.parse.quote(pkg, safe="@")


def _pypi_url(pkg: str) -> str:
    return "https://pypi.org/pypi/%s/json" % urllib.parse.quote(pkg, safe="")


def remote_version(item: dict, fetch=None) -> dict:
    """查最新版本。返回 {ok, version, error}；查不到是 unknown，不是"最新"。"""
    fetch = fetch or _http_json
    rt = item.get("runtime")
    pkg = item.get("pkg") or ""
    if rt == "npm":
        try:
            d = fetch(_npm_url(pkg))
            v = (d or {}).get("version") or ""
            return {"ok": bool(v), "version": v, "error": "" if v else "注册表没返回版本"}
        except Exception as e:                      # noqa: BLE001
            return {"ok": False, "version": "", "error": "%s: %s" % (type(e).__name__, e)}
    if rt == "builtin":
        v = str(item.get("builtin_version") or "")
        return {"ok": bool(v), "version": v,
                "error": "" if v else "内置组件没登记版本号"}
    if rt == "pypi":
        try:
            d = fetch(_pypi_url(pkg))
            v = ((d or {}).get("info") or {}).get("version") or ""
            return {"ok": bool(v), "version": v, "error": "" if v else "注册表没返回版本"}
        except Exception as e:                      # noqa: BLE001
            return {"ok": False, "version": "", "error": "%s: %s" % (type(e).__name__, e)}
    return {"ok": False, "version": "", "error": "这种类型查不了版本（%s）" % (rt or "未知")}


def _cmp_ver(a: str, b: str) -> int:
    """粗比较版本号：抽出数字段逐段比。够用于「是不是新版」判断。"""
    def parts(s):
        return [int(x) for x in re.findall(r"\d+", str(s or ""))]
    pa, pb = parts(a), parts(b)
    n = max(len(pa), len(pb))
    pa += [0] * (n - len(pa))
    pb += [0] * (n - len(pb))
    for x, y in zip(pa, pb):
        if x != y:
            return 1 if x > y else -1
    return 0


# =====================================================================
#  已安装的插件 ↔ 清单条目
# =====================================================================
def _match_item(server: dict):
    """把一条服务器配置对回清单条目（靠包名，其次靠名字）。"""
    cmd = " ".join([str(server.get("command") or "")] +
                   [str(a) for a in (server.get("args") or [])])
    for c in CATALOG:
        if c.get("pkg") and c["pkg"] in cmd:
            return c
    nm = str(server.get("name") or "").strip().lower()
    for c in CATALOG:
        if nm and (nm == c["name"].lower() or nm == c["key"]):
            return c
    return None


def installed_keys() -> dict:
    """已装的清单 key -> 服务器条目。"""
    from . import mcp as _mcp
    out = {}
    for s in _mcp.load_servers():
        it = _match_item(s)
        if it:
            out[it["key"]] = s
    return out


# =====================================================================
#  版本检测 / 更新
# =====================================================================
def _git_remote_head(path: str) -> str:
    r = subprocess.run(["git", "-C", path, "ls-remote", "origin", "HEAD"],
                       capture_output=True, text=True, timeout=30)
    if r.returncode != 0:
        raise RuntimeError((r.stderr or "git ls-remote 失败").strip()[:300])
    line = (r.stdout or "").strip().split("\n")[0]
    return line.split()[0] if line else ""


def _git_local_head(path: str) -> str:
    r = subprocess.run(["git", "-C", path, "rev-parse", "HEAD"],
                       capture_output=True, text=True, timeout=30)
    if r.returncode != 0:
        raise RuntimeError((r.stderr or "git rev-parse 失败").strip()[:300])
    return (r.stdout or "").strip()


def _git_state(path: str) -> dict:
    """本地 git 仓库的版本状态：本地 HEAD 对比远端 HEAD。

    为什么不用版本号：第三方 MCP 仓库没有发布版本，只能看远端有没有新提交。
    两个短哈希相同就是最新，不同就是有更新。
    """
    try:
        local = _git_local_head(path)
        remote = _git_remote_head(path)
    except Exception as e:                          # noqa: BLE001
        return {"error": "%s: %s" % (type(e).__name__, e)}
    return {"current": local[:12], "latest": remote[:12],
            "newer": bool(local and remote and local != remote)}


def check_updates(fetch=None) -> dict:
    """逐个查已装插件的版本。

    返回 {ok, items:[{id,key,name,current,latest,state,error}], checked_at}
    state: latest（已最新）/ newer（有新版本）/ unknown（查不到）
    """
    from . import mcp as _mcp
    fetch = fetch or _http_json
    st = load_state()
    out = []
    for s in _mcp.load_servers():
        # git 类插件：没有发布版本，比 commit。必须放在 _match_item 之前 ——
        # 第三方仓库根本不在内置清单里，靠清单匹配会被直接跳过。
        gp = str(s.get("repo_path") or "").strip()
        if gp and os.path.isdir(gp):
            g = _git_state(gp)
            key = str(s.get("hub_key") or "")
            if g.get("error"):
                out.append({"id": s["id"], "key": key, "name": s["name"],
                            "current": "", "latest": "", "state": "unknown",
                            "error": g["error"]})
            else:
                out.append({"id": s["id"], "key": key, "name": s["name"],
                            "current": g["current"], "latest": g["latest"],
                            "state": "newer" if g["newer"] else "latest",
                            "error": ""})
            continue
        it = _match_item(s)
        if not it:
            continue
        cur = (st.get("installed", {}).get(it["key"]) or {}).get("version") or ""
        rv = remote_version(it, fetch=fetch)
        if not rv["ok"]:
            out.append({"id": s["id"], "key": it["key"], "name": s["name"],
                        "current": cur, "latest": "", "state": "unknown",
                        "error": rv["error"]})
            continue
        latest = rv["version"]
        if not cur:
            # 没记录过已装版本：不能说"已最新"，只能说"没基线"
            state = "unknown"
            err = "没有已装版本记录（点一次更新即可建立基线）"
        elif _cmp_ver(latest, cur) > 0:
            state, err = "newer", ""
        else:
            state, err = "latest", ""
        out.append({"id": s["id"], "key": it["key"], "name": s["name"],
                    "current": cur, "latest": latest, "state": state,
                    "error": err})
    st["checked_at"] = int(time.time())
    save_state(st)
    return {"ok": True, "items": out,
            "pending": len([x for x in out if x["state"] == "newer"]),
            "checked_at": st["checked_at"]}


def _child_env():
    """给子进程一条**裁剪过**的 PATH。

    ★ 2026-11-29 实测根因：本机 PATH 有 10980 字符，超过 cmd.exe 的 8191 上限，
      cmd 拿到的 PATH 被截成 14 字符（几乎为空）。后果是 npm 跑 postinstall 时
      `node install.mjs` 报「'node' 不是内部或外部命令」，puppeteer 永远装不上，
      界面自检里「浏览器自动化」长期握手失败。这里把 node/npm 所在目录和系统目录
      放最前面，其余按长度截到 7000 字符以内，保证 cmd 能完整收到。
    """
    env = os.environ.copy()
    parts = [x for x in (env.get("PATH") or "").split(os.pathsep) if x]
    front = []
    for exe in ("node", "npm"):
        p = shutil.which(exe)
        if p:
            front.append(os.path.dirname(p))
    front += [r"C:\Windows\system32", r"C:\Windows",
              r"C:\Windows\System32\Wbem", r"C:\Windows\System32\WindowsPowerShell\v1.0"]
    seen, out, total = set(), [], 0
    for p in front:
        k = p.lower()
        if k in seen:
            continue
        out.append(p)
        seen.add(k)
        total += len(p) + 1
    for p in parts:
        k = p.lower()
        if k in seen or total + len(p) + 1 > 7000:
            continue
        out.append(p)
        seen.add(k)
        total += len(p) + 1
    env["PATH"] = os.pathsep.join(out)
    return env


def _run(cmd, timeout=600, cwd=None):
    """跑一条命令，返回 (ok, 输出尾部)。超时/找不到命令都如实返回。"""
    try:
        r = subprocess.run(cmd, capture_output=True, text=True,
                           timeout=timeout, cwd=cwd, env=_child_env(),
                           encoding="utf-8", errors="replace")
    except FileNotFoundError:
        return False, "找不到命令：%s" % cmd[0]
    except subprocess.TimeoutExpired:
        return False, "命令超时（%d 秒）：%s" % (timeout, " ".join(cmd))
    except Exception as e:                          # noqa: BLE001
        return False, "%s: %s" % (type(e).__name__, e)
    tail = ((r.stdout or "") + (r.stderr or "")).strip()
    return r.returncode == 0, tail[-1200:]


def _reconnect(sid: str):
    """换掉旧进程并拉一次新工具清单。返回 (工具数, 工具名)。

    插件升级后往往多出工具 —— 前端要用这个数字告诉用户
    「新功能已经同步过来了」，所以每次更新完都要重拉一次。
    """
    from . import mcp as _mcp
    try:
        _mcp._drop_client(sid)
        tools = _mcp.list_tools(sid, refresh=True)
        return len(tools), [str(t.get("name") or "") for t in tools][:60]
    except Exception as e:                          # noqa: BLE001
        logger.warning("更新后重连失败（配置已更新）: %s", e)
        return 0, []


def update_server(sid: str, runner=None, fetch=None, job_id: str = "") -> dict:
    """把一个插件更新到最新版。同步执行；job_id 给了就顺带报进度。

    三条更新路径：
      · git 仓库（配了 repo_path）：比 commit → git pull --ff-only
      · npm 包：查注册表 → npm install -g pkg@版本
      · PyPI 包：查 PyPI → pip install -U
    """
    from . import mcp as _mcp
    runner = runner or _run
    s = _mcp.get_server(sid)
    if not s:
        return {"ok": False, "error": "没有这个服务器：%s" % sid}

    it = _match_item(s)
    gp = str(s.get("repo_path") or "").strip()
    is_git = bool(gp and os.path.isdir(gp))
    if not it and not is_git:
        return {"ok": False, "error": "这个插件不在内置清单里，也没有本地仓库路径，无法判断版本"}

    # ---------------- git 仓库 ----------------
    if is_git:
        _step(job_id, 20, "拉取远端提交…")
        ok, tail = runner(["git", "-C", gp, "pull", "--ff-only"], timeout=300)
        if not ok:
            return {"ok": False, "error": tail or "git pull 失败"}
        try:
            latest = _git_local_head(gp)[:12]
        except Exception:                          # noqa: BLE001
            latest = ""
        key = str(s.get("hub_key") or (it or {}).get("key") or "")
        if key:
            st = load_state()
            st.setdefault("installed", {})[key] = {
                "version": latest, "at": int(time.time())}
            save_state(st)
        _step(job_id, 70, "已拉取，重连插件…")
        count, names = _reconnect(sid)
        _step(job_id, 100, "已更新到 %s" % (latest or "最新提交"))
        return {"ok": True, "version": latest, "output": tail[-600:],
                "count": count, "tools": names}

    # ---------------- npm / pypi ----------------
    _step(job_id, 10, "查询最新版本…")
    rv = remote_version(it, fetch=fetch)
    if not rv["ok"]:
        return {"ok": False, "error": "查不到最新版本：%s" % rv["error"]}
    latest = rv["version"]
    rt = it["runtime"]
    _step(job_id, 30, "开始更新 %s → %s…" % (it["pkg"], latest))

    if rt == "npm":
        exe = shutil.which("npm") or shutil.which("npm.cmd")
        if not exe:
            return {"ok": False, "error": "本机找不到 npm，无法更新"}
        ok, tail = runner([exe, "install", "-g", "%s@%s" % (it["pkg"], latest)],
                          timeout=600)
    elif rt == "builtin":
        return {"ok": False,
                "error": "这是应用内置组件，随应用一起更新，不用单独升级"}
    elif rt == "pypi":
        from .mcp import py_exe as _py_exe
        ok, tail = runner([_py_exe(), "-m", "pip", "install", "-U", it["pkg"]],
                          timeout=600)
    else:
        return {"ok": False, "error": "这种类型不支持自动更新（%s）" % rt}

    _step(job_id, 70, "更新完成，重连插件…" if ok else "更新失败")
    if not ok:
        return {"ok": False, "error": tail or "更新命令失败"}

    st = load_state()
    st.setdefault("installed", {})[it["key"]] = {
        "version": latest, "at": int(time.time())}
    save_state(st)

    count, names = _reconnect(sid)
    _step(job_id, 100, "已更新到 %s" % latest)
    return {"ok": True, "version": latest, "output": tail[-600:],
            "count": count, "tools": names}


# =====================================================================
#  安装（带进度）
# =====================================================================
def _step(job_id: str, pct: int, msg: str) -> None:
    if not job_id:
        return
    with _LOCK:
        j = _JOBS.get(job_id)
        if not j:
            return
        j["percent"] = max(0, min(100, int(pct)))
        j["stage"] = msg
        j["logs"].append("%.1fs %s" % (time.time() - j["started"], msg))
        del j["logs"][:-60]


def _finish(job_id: str, ok: bool, error: str = "", result=None) -> None:
    if not job_id:
        return
    with _LOCK:
        j = _JOBS.get(job_id)
        if not j:
            return
        j["done"] = True
        j["ok"] = ok
        j["error"] = error
        j["result"] = result
        j["percent"] = 100 if ok else j.get("percent", 0)
        j["stage"] = "完成" if ok else ("失败：%s" % error)
        j["ended"] = time.time()


def new_job(kind: str, title: str = "") -> str:
    jid = "job%d_%d" % (int(time.time() * 1000), len(_JOB_ORDER))
    with _LOCK:
        _JOBS[jid] = {"id": jid, "kind": kind, "title": title or kind,
                      "percent": 0, "stage": "准备中…", "done": False,
                      "ok": False, "error": "", "result": None,
                      "started": time.time(), "ended": 0, "logs": []}
        _JOB_ORDER.append(jid)
        while len(_JOB_ORDER) > JOB_KEEP:
            _JOBS.pop(_JOB_ORDER.pop(0), None)
    return jid


def job_status(jid: str) -> dict:
    with _LOCK:
        j = _JOBS.get(jid)
        if not j:
            return {"ok": False, "error": "没有这个任务（可能已过期）"}
        return {"ok": True, "job": dict(j)}


def auto_value(item: dict, nd: dict, create: bool = True) -> str:
    """算某个 need 项的**自动配置值**（用户不用手填）。

    为什么要有（2026-11-29 用户原话）：
        「DB文件地址我不想要手动填啊，接入时自动配置不好吗」
    之前 sqlite 的 --db-path 必须用户自己填一个 .db 路径，填不对还连不上。
    现在 need 里写 `"auto": "sqlite_db"`，这里就给一个应用自己的可写路径，
    并且**真的把空库建出来**（0 字节文件就是合法的空 SQLite 库，
    mcp-server-sqlite 打开时会自动初始化表结构）。

    create=False 只算路径、不落盘 —— 市场列表预览用，避免光看一眼就建文件。
    """
    kind = str((nd or {}).get("auto") or "").strip()
    if not kind:
        return ""
    if kind != "sqlite_db":
        logger.warning("未知的自动配置类型：%s（当作没配）", kind)
        return ""
    key = re.sub(r"[^\w.-]+", "_", str(item.get("key") or "mcp")).strip("._") or "mcp"
    key = re.sub(r"\.{2,}", ".", key)          # 别让文件名里留 `..` 片段
    try:
        from . import config
        if create:
            p = config.data("mcp", "sqlite", key + ".db")   # data() 会顺手建父目录
        else:
            # 预览：只拼路径，连空目录都不建（用户只是看一眼列表）
            p = os.path.join(config.data_root(), "mcp", "sqlite", key + ".db")
    except Exception:                                   # noqa: BLE001
        logger.warning("算自动 .db 路径失败", exc_info=True)
        return ""
    if create:
        try:
            if not os.path.exists(p):
                with open(p, "ab"):
                    pass
        except OSError:
            logger.warning("自动创建空库失败：%s", p, exc_info=True)
            return ""
    return p


def _fill_args(item: dict, params: dict, auto_used: dict = None) -> list:
    """把模板里的 {XXX} 换成用户给的值。

    取值顺序：用户填的 → need 里的 default → **自动配置**（auto_value）。
    只有三者都拿不到才报错 —— 别把「本该自动配的东西」当必填卡住用户。
    auto_used 传了 dict 时，会把自动填的值记进去，安装完成后回给前端显示。
    """
    params = params or {}
    vals = {}
    for nd in (item.get("need") or []):
        v = str(params.get(nd["key"]) or nd.get("default") or "").strip()
        if not v:
            v = auto_value(item, nd)
            if v and auto_used is not None:
                auto_used[nd["key"]] = v
        if not v:
            raise ValueError("缺少参数：%s" % (nd.get("label") or nd["key"]))
        vals[nd["key"]] = v
    out = []
    for a in (item.get("args") or []):
        a = str(a)
        for k, v in vals.items():
            a = a.replace("{%s}" % k, v)
        out.append(a)
    return out


# ---------------- npm 包体检：它是 MCP 服务器，还是命令行客户端？ ----------------
# 2026-12-03 用户实测：市场里点 worldmonitor →「握手失败：MCP 进程读流已关闭」。
# 查包才知道 worldmonitor 是个 **CLI 客户端**：bin 里没有任何 stdin/readline，
# 它只是用 HTTP 去调远端的 https://worldmonitor.app/mcp。按 stdio 起它，进程把
# 帮助文本打到 stdout 就退出，永远握不上手 —— 而市场一律按 stdio 起，还把它
# 报成「首次下载依赖太慢」，方向完全错了。
# 真正的 stdio MCP 服务器：要么依赖官方 SDK，要么自己写 StdioServerTransport。
# ⚠️ 不能只看「源码里有没有 stdin」—— 实测 worldmonitor 里也有
# `process.stdin.isTTY`（那是判断要不要开 TUI），而 memory/everything 的源码
# 里一个 stdin 都没有（读写全在 SDK 里）。按关键词判会把两边全判反。
_SERVER_SRC_MARKERS = ("stdioservertransport", "readline.createinterface",
                       "process.stdin.on(", "content-length:")


def _read_text(path: str, limit: int = 200000) -> str:
    try:
        if not os.path.isfile(path) or os.path.getsize(path) > limit * 4:
            return ""
        with open(path, encoding="utf-8", errors="replace") as f:
            return f.read(limit)
    except Exception:                               # noqa: BLE001
        return ""


def npm_package_kind(pkg: str, entry: str = "") -> dict:
    """判断装好的 npm 包能不能按 stdio MCP 服务器起。

    返回 {"kind": "server"|"cli"|"unknown", "mcp_url", "auth_header", "env_key", "why"}
      · server —— 源码里真有 stdio 读写（stdin / readline / StdioServerTransport）
      · cli    —— 一行都没有；若源码里能找到远端 MCP 端点，就该改 http 接入
      · unknown —— 没装好或找不到入口，按原逻辑走 stdio
    """
    from . import mcp as _mcp
    entry = entry or _mcp.npm_local_entry(pkg)
    if not entry:
        return {"kind": "unknown", "mcp_url": "", "auth_header": "", "env_key": "",
                "why": "找不到入口文件（可能没装好）"}
    pkgdir = os.path.dirname(os.path.abspath(entry))
    for _ in range(4):
        if os.path.isfile(os.path.join(pkgdir, "package.json")):
            break
        up = os.path.dirname(pkgdir)
        if up == pkgdir:
            break
        pkgdir = up
    files = [entry]
    for sub in ("src", "dist", "lib", "build"):
        d = os.path.join(pkgdir, sub)
        if not os.path.isdir(d):
            continue
        try:
            names = sorted(os.listdir(d))
        except OSError:
            continue
        for name in names:
            if len(files) >= 12:
                break
            if name.lower().endswith((".js", ".mjs", ".cjs")):
                files.append(os.path.join(d, name))
    blob = "\n".join(_read_text(f) for f in files)
    low = blob.lower()
    meta = {}
    try:
        with open(os.path.join(pkgdir, "package.json"), encoding="utf-8") as f:
            meta = json.load(f)
    except Exception:                               # noqa: BLE001
        meta = {}
    deps = {}
    for k in ("dependencies", "peerDependencies", "optionalDependencies"):
        if isinstance(meta.get(k), dict):
            deps.update(meta[k])
    name_low = str(meta.get("name") or pkg).lower()
    looks_server = (
        any("modelcontextprotocol/sdk" in str(k).lower() for k in deps)
        or name_low.startswith("@modelcontextprotocol/server")
        or "mcp-server" in name_low
        or any(mk in low for mk in _SERVER_SRC_MARKERS)
    )
    if looks_server:
        return {"kind": "server", "mcp_url": "", "auth_header": "", "env_key": "",
                "why": "依赖 MCP SDK 或自带 stdio 服务端实现"}
    # 远端 MCP 端点：package.json 显式字段优先，其次从源码里找 `https://…/mcp`
    mcp_url = ""
    for k in ("mcpUrl", "mcp_url", "mcpEndpoint"):
        v = meta.get(k)
        if isinstance(v, str) and v.startswith("http"):
            mcp_url = v
            break
    if not mcp_url:
        for m in re.finditer(r"https?://[^\s\"'`)\\]+/mcp\b", blob):
            mcp_url = m.group(0)
            break
    # 鉴权头 / key 的环境变量名（有就带进配置，用户填一次即可）
    auth_header = ""
    m = re.search(r"API_KEY_HEADER\s*=\s*[\"']([^\"']+)[\"']", blob) or \
        re.search(r"[\"'](X-[A-Za-z0-9-]*Key)[\"']", blob)
    if m:
        auth_header = m.group(1)
    env_key = ""
    m = re.search(r"(?:process\.)?env\.([A-Z0-9_]*(?:API_?KEY|TOKEN)[A-Z0-9_]*)", blob)
    if m:
        env_key = m.group(1)
    if mcp_url:
        return {"kind": "cli", "mcp_url": mcp_url, "auth_header": auth_header,
                "env_key": env_key,
                "why": "没有 MCP SDK 依赖，而是拿 HTTP 调远端 %s —— 是客户端不是服务器"
                       % mcp_url}
    return {"kind": "unknown", "mcp_url": "", "auth_header": auth_header,
            "env_key": env_key,
            "why": "没有 MCP SDK 依赖，也没找到远端 MCP 端点（不确定，按 stdio 试）"}


def _resolve_item(item_key: str):
    """把 item_key 解析成可安装的条目。

    支持两种：
      · 内置清单 key（filesystem / sqlite …）
      · `npm:包名`（市场里实时搜到的 npm 结果，用户直接点接入）
    ⚠️ 不解析成条目就会报「清单里没有这个插件」—— 市场里 npm 结果的
       key 就是 `npm:xxx`，不做这一步等于那些卡片点了没用（实测踩到）。
    """
    key = str(item_key or "").strip()
    item = _BY_KEY.get(key)
    if item:
        return item
    if key.startswith("npm:"):
        pkg = key[4:].strip()
        # 允许 @scope/name，别把非法包名拼进命令
        if pkg and re.match(r"^(@[a-z0-9._-]+/)?[a-z0-9._-]+$", pkg, re.I):
            return {"key": key, "name": pkg, "runtime": "npm", "pkg": pkg,
                    "desc": "", "args": ["-y", pkg], "need": [], "env": {},
                    "homepage": "https://www.npmjs.com/package/" + pkg}
    # GitHub 实时搜索结果（key = gh:owner/repo）—— 之前不认，点「接入」直接报
    # 「清单里没有这个插件」，等于 GitHub 面板搜到的东西一个都装不上。
    # 这类条目本身只有仓库、没有启动命令，所以先按**仓库名**去 npm 找同名包：
    # 很多 MCP 插件仓库就是 npm 包，找到就能直接按 npm 装；找不到就明确告诉
    # 用户去 README 取配置（走「尝试导入」），而不是含糊地说清单里没有。
    if key.startswith("gh:"):
        full = key[3:].strip()
        if re.match(r"^[\w.-]+/[\w.-]+$", full):
            repo = full.split("/")[-1]
            try:
                for x in _npm_search(repo, terms={repo}):
                    p = str(x.get("pkg") or "").lower()
                    if p == repo.lower() or p.endswith("/" + repo.lower()):
                        return x
            except Exception:                       # noqa: BLE001
                logger.warning("按仓库名找同名 npm 包失败（不影响后面的提示）",
                               exc_info=True)
            return {"key": key, "name": repo, "runtime": "git", "pkg": "",
                    "desc": "", "args": [], "need": [], "env": {},
                    "homepage": "https://github.com/" + full}
    return None


def install(item_key: str, params: dict = None, job_id: str = "",
            fetch=None) -> dict:
    """按清单条目装一个插件：写配置 → 起进程 → 拉工具 → 建索引。"""
    from . import mcp as _mcp
    item = _resolve_item(item_key)
    if not item:
        return {"ok": False, "error": "清单里没有这个插件：%s" % item_key}
    params = params or {}
    auto_used = {}
    http_spec = None          # 命中「CLI 客户端型」npm 包时，改走 http 接入
    http_auth = ""            # 该远端端点要求的鉴权头名（从包源码里读出来的）
    try:
        args = _fill_args(item, params, auto_used)
    except ValueError as e:
        return {"ok": False, "error": str(e)}
    if auto_used:
        logger.info("自动配置 %s：%s", item.get("key"),
                    "、".join("%s=%s" % kv for kv in auto_used.items()))

    env = {}
    for k, desc in (item.get("env") or {}).items():
        v = str(params.get(k) or "").strip()
        if v:
            env[k] = v
        else:
            return {"ok": False,
                    "error": "缺少 %s（%s）。这个插件必须填才能用。" % (k, desc)}

    # 知识图谱记忆默认把 memory.jsonl 写在包目录（node_modules 里），
    # 重装/升级/清 npx 缓存都会连数据一起删。指到本地数据目录就不会丢。
    if item.get("key") == "memory" and not env.get("MEMORY_FILE_PATH"):
        env["MEMORY_FILE_PATH"] = os.path.join(_dir(), "memory.jsonl")

    _step(job_id, 8, "校验配置…")
    if item["runtime"] == "npm":
        if not (shutil.which("npm") or shutil.which("npm.cmd")):
            return {"ok": False, "error": "本机找不到 npm —— 这个插件需要 Node.js"}
        # 不用 npx：npm 11 在 Windows 上 `npx -y <包>` 会报
        # 「'xxx' 不是内部或外部命令」（实测 memory 插件，包本身是好的）。
        # 装进 data/mcp/npm/ 固定目录，用 node 直接跑入口 js。
        _step(job_id, 12, "安装依赖 %s（首次要下载，可能几十秒）…" % item["pkg"])
        entry = _mcp.npm_install_local(item["pkg"])
        if entry:
            cmd = shutil.which("node") or "node"
            extra = list(args[2:]) if len(args) > 1 and args[1] == item["pkg"] else []
            args = [entry] + extra
            logger.info("npm 插件 %s 装到本地目录，改用 node 启动", item["pkg"])
            # 体检：不是每个 npm 包都是 stdio MCP 服务器。像 worldmonitor 这种
            # 「命令行客户端」（用 HTTP 调远端 /mcp），stdio 起它只会打印帮助就退出。
            # 与其让用户看到「读流已关闭」去怀疑网络，不如当场改走 http。
            kind = npm_package_kind(item["pkg"], entry)
            if kind.get("kind") == "cli":
                url = str(kind.get("mcp_url") or "")
                if not url:
                    return {"ok": False,
                            "error": "这个包不是 MCP 服务器，是命令行工具（%s）："
                                     "它没有 stdio 读写，装进来也握不上手。"
                                     "看它的 README 里有没有远端 MCP 地址，"
                                     "有就用「手动添加 → http」把地址填进去。"
                                     % kind.get("why")}
                hdrs = {}
                http_auth = str(kind.get("auth_header") or "")
                ek = str(kind.get("env_key") or "")
                hv = str(params.get(ek) or "").strip() if ek else ""
                if hv and http_auth:
                    hdrs[http_auth] = hv
                http_spec = {
                    "name": item["name"], "transport": "http",
                    "url": url, "headers": hdrs, "timeout": 60,
                    "enabled": True, "auto": True,
                    "hub_key": item["key"], "pkg": item["pkg"],
                    "runtime": item["runtime"],
                    "homepage": item.get("homepage") or "",
                }
                logger.info("npm 包 %s 是 CLI 客户端，改按 HTTP 接入 %s",
                            item["pkg"], url)
                _step(job_id, 20, "这个包是 CLI 客户端，改按 HTTP 接入远端 MCP…")
        else:
            cmd = "npx"
    elif item["runtime"] == "builtin":
        # 随应用自带的 MCP 服务器：不用 pip 装、不怕外部包和 mcp 版本打架。
        from .mcp import py_exe as _py_exe
        cmd = _py_exe()
        if not cmd:
            return {"ok": False, "error": "本机找不到 python 解释器"}
        script = os.path.join(os.path.dirname(os.path.abspath(__file__)),
                              "mcp_servers", "sqlite_server.py")
        if not os.path.isfile(script):
            return {"ok": False,
                    "error": "内置组件缺失：%s（安装包可能不完整，重装一次应用即可）" % script}
        args = [script] + args
    elif item["runtime"] == "pypi":
        from .mcp import py_exe as _py_exe
        cmd = _py_exe()
        if not cmd:
            return {"ok": False, "error": "本机找不到 python 解释器"}
        # pypi 包用 `python -m 模块` 起，比直接跑 console script 稳（PATH 问题少）
        args = ["-m", item["pkg"].replace("-", "_")] + args[1:] if len(args) > 1 \
            else ["-m", item["pkg"].replace("-", "_")]
        # 关键：pypi 插件必须先把包装进**这个**解释器。
        # 之前只写了配置就启动，进程一起来就 ModuleNotFoundError 退出，
        # 前端只看到「读流已关闭」，等于没装。
        _step(job_id, 12, "安装依赖 %s（首次要下载，可能几十秒）…" % item["pkg"])
        ok, tail = _run([cmd, "-m", "pip", "install", "--disable-pip-version-check",
                         "--no-input", "-U", item["pkg"]], timeout=600)
        if not ok:
            return {"ok": False,
                    "error": "依赖安装失败：%s" % (tail or "pip 退出码非 0")}
        # 装完再定启动方式：有的包没有 __main__.py（mcp-server-sqlite 就是），
        # `python -m 包名` 会直接报 No module named xxx.__main__，
        # 前端只能看到「读流已关闭」。这种包改用 pip 生成的入口脚本。
        from .mcp import fix_py_module_launch as _fix_launch
        cmd, args = _fix_launch(cmd, args)
        if cmd != _py_exe():
            logger.info("pypi 插件 %s 改用入口脚本启动：%s", item["pkg"], cmd)
    else:
        if str(item.get("runtime") or "") == "git":
            return {"ok": False,
                    "error": "这是 GitHub 仓库，不是现成的包 —— 本机拿不到它的启动命令，"
                             "没法一键装。两种办法：① 打开仓库看 README 里的 mcpServers "
                             "配置，回到「插件 → 尝试导入」贴仓库链接自动提取；"
                             "② 在 npm 市场里搜它的包名（很多插件同时发了 npm 包）。"}
        return {"ok": False, "error": "这种类型暂不支持一键安装"}

    _step(job_id, 18, "写入插件配置…")
    if http_spec:
        spec = http_spec
    else:
        spec = {
            "name": item["name"], "transport": "stdio",
            "command": cmd, "args": args, "env": env, "timeout": 60,
            "enabled": True, "auto": True,
            "hub_key": item["key"], "pkg": item["pkg"],
            "runtime": item["runtime"], "homepage": item.get("homepage") or "",
        }
    try:
        srv = _mcp.upsert_server(spec)
    except Exception as e:                          # noqa: BLE001
        return {"ok": False, "error": "写配置失败：%s" % e}

    _step(job_id, 35, "连接远端 MCP 端点…" if http_spec
          else "启动插件进程（首次要下载依赖，可能要几十秒）…")
    try:
        tools = _mcp.list_tools(srv["id"], refresh=True, timeout=120)
    except Exception as e:                          # noqa: BLE001
        msg = str(e)
        if http_spec and ("401" in msg or "403" in msg):
            hk = http_auth or "X-Api-Key"
            return {"ok": False, "id": srv["id"],
                    "error": "配置已保存（%s），但这个远端接口要鉴权：%s。"
                             "去官网申请 key，在插件设置里把请求头 %s 填上，"
                             "再点一次「测试连接」。" % (http_spec["url"], msg, hk)}
        return {"ok": False, "id": srv["id"],
                "error": "配置已保存，但连不上：%s" % msg}

    _step(job_id, 80, "发现 %d 个工具，建立索引…" % len(tools))
    try:
        _mcp.invalidate_route()
    except Exception:
        pass

    _step(job_id, 92, "记录版本…")
    try:
        rv = remote_version(item, fetch=fetch)
        if rv.get("ok"):
            st = load_state()
            st.setdefault("installed", {})[item["key"]] = {
                "version": rv["version"], "at": int(time.time())}
            save_state(st)
    except Exception:
        logger.warning("记录版本失败（不影响使用）", exc_info=True)

    return {"ok": True, "id": srv["id"], "name": srv["name"],
            "count": len(tools),
            "auto_filled": auto_used,
            "tools": [{"name": t.get("name"),
                       "desc": str(t.get("description") or "")[:160]}
                      for t in tools]}


def install_async(item_key: str, params: dict = None) -> dict:
    jid = new_job("install", "安装 %s" % item_key)
    def work():
        try:
            r = install(item_key, params, job_id=jid)
        except Exception as e:                      # noqa: BLE001
            r = {"ok": False, "error": "%s: %s" % (type(e).__name__, e)}
        _finish(jid, bool(r.get("ok")), r.get("error") or "", r)
    threading.Thread(target=work, daemon=True).start()
    return {"ok": True, "job": jid}


def update_async(sid: str) -> dict:
    jid = new_job("update", "更新 %s" % sid)
    def work():
        try:
            r = update_server(sid, job_id=jid)
        except Exception as e:                      # noqa: BLE001
            r = {"ok": False, "error": "%s: %s" % (type(e).__name__, e)}
        _finish(jid, bool(r.get("ok")), r.get("error") or "", r)
    threading.Thread(target=work, daemon=True).start()
    return {"ok": True, "job": jid}


# =====================================================================
#  市场：内置清单 + GitHub 实时搜索
# =====================================================================
# =====================================================================
#  查询扩展：中文 ↔ 英文、口语 ↔ 术语
# =====================================================================
# 为什么需要（2026-11-29 实测）：旧实现把整个查询当**一个子串**去匹配，
# 于是「数据库 查询」「database」「browser」「抓取网页」「分析数据」全部 0 条 ——
# 20 个常见查询里 6 个直接空白，用户看到的就是"干脆没有"。
# 词表只负责**召回**（宁多勿漏），排序交给 _score_item 打分。
_SYN = {
    "数据库": ["database", "db", "sql", "sqlite", "postgres", "mysql", "redis"],
    "数据": ["data", "database", "sql", "dataset"],
    "查询": ["query", "sql", "search", "select"],
    "分析": ["analysis", "analytics", "query", "stats"],
    "统计": ["stats", "analysis", "metrics"],
    "搜索": ["search", "query", "brave", "web"],
    "检索": ["search", "retrieval", "query"],
    "网页": ["web", "http", "url", "fetch", "browser"],
    "抓取": ["fetch", "scrape", "crawl", "http", "url"],
    "爬虫": ["crawl", "scrape", "fetch", "browser"],
    "浏览器": ["browser", "puppeteer", "playwright", "chrome"],
    "自动化": ["automation", "puppeteer", "playwright"],
    "文件": ["file", "filesystem", "fs", "directory", "folder"],
    "目录": ["directory", "folder", "filesystem"],
    "读写": ["read", "write", "file"],
    "记忆": ["memory", "knowledge", "graph"],
    "知识图谱": ["memory", "knowledge", "graph"],
    "地图": ["map", "maps", "geo", "location", "route"],
    "路线": ["route", "directions", "map"],
    "导航": ["navigation", "map", "route"],
    "位置": ["location", "geo", "map"],
    "时间": ["time", "date", "timezone", "clock"],
    "时区": ["timezone", "time"],
    "日期": ["date", "time", "calendar"],
    "消息": ["message", "chat", "slack", "im"],
    "聊天": ["chat", "slack", "message"],
    "团队": ["team", "slack", "collaboration"],
    "代码": ["code", "git", "github", "repository"],
    "仓库": ["repo", "repository", "git", "github"],
    "提交": ["commit", "git", "diff"],
    "版本": ["version", "git", "diff"],
    "思考": ["thinking", "reasoning", "plan"],
    "推理": ["reasoning", "thinking"],
    "规划": ["plan", "planning", "thinking"],
    "测试": ["test", "testing", "debug"],
    "调试": ["debug", "test", "inspect"],
    "缓存": ["cache", "redis"],
    "键值": ["key-value", "redis", "kv"],
    "邮件": ["email", "mail", "smtp"],
    "日历": ["calendar", "schedule", "event"],
    "日程": ["calendar", "schedule"],
    "笔记": ["note", "notion", "obsidian", "memo"],
    "文档": ["doc", "document", "markdown", "notion"],
    "表格": ["excel", "sheet", "spreadsheet", "csv"],
    "图片": ["image", "vision", "picture", "screenshot"],
    "截图": ["screenshot", "image", "browser"],
    "音频": ["audio", "tts", "speech", "voice"],
    "视频": ["video", "youtube"],
    "翻译": ["translate", "translation"],
    "天气": ["weather", "forecast"],
    "金融": ["finance", "stock", "market"],
    "股票": ["stock", "finance", "ticker"],
    "运维": ["devops", "ops", "infra", "kubernetes"],
    "容器": ["docker", "kubernetes", "container"],
    "日志": ["log", "logging", "observability"],
    "监控": ["monitor", "observability", "metrics"],
    "安全": ["security", "scan", "vulnerability"],
    "云": ["cloud", "aws", "azure", "gcp"],
    "通知": ["notification", "alert", "webhook"],
}
# 英文 → 中文反向也补上（用户用英文搜中文条目时同样能命中）
_SYN_REV = {}
for _zh, _ens in list(_SYN.items()):
    for _en in _ens:
        _SYN_REV.setdefault(_en, []).append(_zh)

_SPLIT = re.compile(r"[\s,，。、;；/|+·]+")
_VEC_CACHE = {"vecs": None}


def _terms(q: str):
    """把查询拆成词并做同义扩展。返回 (原始词, 全部词集合)。

    ⚠️ 中文没有空格，「帮我查数据库」这种整串必须能被拆出「数据库」，
       所以除了按分隔符切，还要在长串里找已知词。
    """
    q = str(q or "").strip().lower()
    if not q:
        return [], set()
    raw = [t for t in _SPLIT.split(q) if t]
    terms = set(raw)
    for t in raw:
        if t in _SYN:
            terms.update(_SYN[t])
        if t in _SYN_REV:
            terms.update(_SYN_REV[t])
        for zh, ens in _SYN.items():            # 长中文串里含已知词
            if len(zh) >= 2 and zh != t and zh in t:
                terms.add(zh)
                terms.update(ens)
        for en, zhs in _SYN_REV.items():        # 长英文串里含已知词
            if len(en) >= 3 and en != t and en in t:
                terms.add(en)
                terms.update(zhs)
    # 复数 / 词形：⚠️ 不能无脑去 s —— redis→redi、analysis→analysi、
    # postgres→postgr 都会变成别的词的子串，导致重复加分（实测虚高）。
    for t in list(terms):
        if len(t) > 5 and t.endswith("es") and not t.endswith(("sses", "uses")):
            terms.add(t[:-2])
        elif len(t) > 4 and t.endswith("s") and not t.endswith(("ss", "us", "is", "es")):
            terms.add(t[:-1])
    terms.discard("")
    return raw, terms


def _en_terms(terms, limit: int = 3) -> list:
    """挑出能拿去 npm / GitHub 检索的英文词（长词优先）。"""
    out = []
    for t in sorted(terms, key=lambda x: (-len(x), x)):
        if len(t) < 3 or not t.isascii():
            continue
        if not re.match(r"^[a-z0-9][a-z0-9._-]*$", t):
            continue
        if t not in out:
            out.append(t)
        if len(out) >= limit:
            break
    return out


def _score_item(c: dict, raw: list, terms: set):
    """命中打分：字段权重不同（名字 > 标签 > 描述 > 包名）。返回 (分数, 命中词)。"""
    name = str(c.get("name") or "").lower()
    desc = str(c.get("desc") or "").lower()
    tags = " ".join(str(t) for t in (c.get("tags") or [])).lower()
    pkg = str(c.get("pkg") or "").lower()
    score = 0.0
    hits = []
    for t in terms:
        w = 1.0 if len(t) >= 4 else 0.75 if len(t) == 3 else 0.55
        if t in name:
            score += 3.0 * w
        elif t in tags:
            score += 2.0 * w
        elif t in desc:
            score += 1.2 * w
        elif t in pkg:
            score += 1.0 * w
        else:
            continue
        hits.append(t)
    for t in raw:                               # 整串命中的额外加权
        if t and t in (name + " " + tags + " " + desc):
            score += 2.0
            if t not in hits:
                hits.append(t)
    return score, hits


def _catalog_vecs():
    """内置清单的向量（只算一次，之后走缓存）。不可用返回 None。"""
    if _VEC_CACHE["vecs"] is not None:
        return _VEC_CACHE["vecs"]
    try:
        from . import embed as _emb
        if not _emb.available():
            return None
        texts = [c["name"] + "。" + c["desc"] + "。" + "、".join(c.get("tags") or [])
                 for c in CATALOG]
        v = _emb.embed_texts(texts)
        if v is None:
            return None
        _VEC_CACHE["vecs"] = v
        return v
    except Exception:                               # noqa: BLE001
        logger.debug("市场向量不可用", exc_info=True)
        return None


def _vec_scores(q: str) -> dict:
    """查询与每条内置清单的余弦相似度。向量不可用返回 {}。"""
    vecs = _catalog_vecs()
    if vecs is None:
        return {}
    try:
        import numpy as _np
        from . import embed as _emb
        qv = _emb.embed_texts([q[:600]], is_query=True)
        if qv is None or not len(qv):
            return {}
        a = _np.asarray(vecs, dtype="float32")
        b = _np.asarray(qv[0], dtype="float32").reshape(-1)
        na = _np.linalg.norm(a, axis=1) + 1e-9
        nb = float(_np.linalg.norm(b)) + 1e-9
        sims = (a @ b) / (na * nb)
        return {CATALOG[i]["key"]: float(sims[i]) for i in range(len(CATALOG))}
    except Exception:                               # noqa: BLE001
        logger.debug("市场向量打分失败", exc_info=True)
        return {}


def _relevant(blob: str, terms) -> bool:
    """结果是否真的和查询相关（至少命中一个英文查询词）。

    ⚠️ 实测：只按"含 mcp"过滤时，搜「天气」会返回 @storybook/addon-mcp、
       mcp-handler 这类只是名字带 mcp 的包。必须再做一层相关性过滤。
    没有可用英文词（纯中文且词表没覆盖）时放行，避免把结果全过滤掉。
    """
    for t in (terms or ()):
        if not t:
            continue
        if t.isascii():
            if len(t) >= 3 and t in blob:
                return True
        elif len(t) >= 2 and t in blob:
            # ⚠️ 中文词也要算：中文作者的仓库常写「数据库 MCP 服务器」，
            #    只看英文词会把这类**真相关**的结果误杀（实测踩到）。
            return True
    return False


def _has_en(terms) -> bool:
    return any(len(t) >= 3 and t.isascii() for t in (terms or ()))


_SEARCH_CACHE = {}          # (source, query) -> (时间戳, 结果列表)
_SEARCH_TTL = 300           # 5 分钟内重复搜同一个词不再打外网
_LAST_ERR = {}              # source -> 最近一次失败原因（给前端如实说明）


def _fanout(urls, fetch, label: str, workers: int = 3) -> list:
    """并行拉多个 URL。串行 3 次要 9 秒，实测用户等不起。"""
    from concurrent.futures import ThreadPoolExecutor

    errs = []

    def _one(u):
        try:
            return fetch(u)
        except Exception as e:                      # noqa: BLE001
            msg = "%s: %s" % (type(e).__name__, e)
            # GitHub 未登录搜索只有 10 次/分钟，超了就是 403 —— 这跟"没结果"
            # 是两回事，必须分开报，否则用户以为真的没有插件。
            if "rate limit" in str(e).lower() or "403" in str(e):
                msg = "GitHub 限速（未登录每小时只能搜 10 次），稍等几分钟再搜"
            errs.append(msg)
            logger.info("%s 失败（忽略）：%s", label, e)
            return None

    if not urls:
        return []
    with ThreadPoolExecutor(max_workers=max(1, min(workers, len(urls)))) as ex:
        out = list(ex.map(_one, urls))
    _LAST_ERR[label] = errs[0] if errs else ""
    return out


def _cache_get(source: str, query: str):
    v = _SEARCH_CACHE.get((source, query))
    if not v:
        return None
    ts, items = v
    if time.time() - ts > _SEARCH_TTL:
        _SEARCH_CACHE.pop((source, query), None)
        return None
    return items


def _cache_put(source: str, query: str, items: list) -> None:
    # 只缓存有结果的：空结果多半是限速/断网，缓存住会让用户白等 5 分钟
    if not items:
        return
    if len(_SEARCH_CACHE) > 200:
        _SEARCH_CACHE.clear()
    _SEARCH_CACHE[(source, query)] = (time.time(), items)


def _github_search(query: str, fetch=None, limit: int = 20, terms=None) -> list:
    """GitHub 搜索仓库（多查询合并去重）。

    ⚠️ 只留名字/描述里带 mcp 的：实测搜「mcp server database」时，
       `t8y2/dbx`（一个数据库客户端）排第一，跟 MCP 无关。
    没网/超限返回空，不报错（市场里标注"未联网"）。
    """
    fetch = fetch or _http_json
    ck = (query or "") + "|" + ",".join(sorted(terms or []))
    hit = _cache_get("github", ck)
    if hit is not None:
        return hit
    qs = []
    if query:
        qs.append(query)
    for t in _en_terms(terms or set()):
        cand = "mcp " + t
        if cand not in qs:
            qs.append(cand)
    # ⚠️ 只发 2 个查询：未登录的 GitHub 搜索只有 10 次/分钟，
    #    一次搜索发 3 个，用户连搜几次就 403（实测踩到）。
    qs = qs[:2] or ["mcp"]
    urls = []
    for s in qs:
        q = urllib.parse.quote("%s mcp server in:name,description,readme" % s)
        urls.append("https://api.github.com/search/repositories?q=%s"
                    "&sort=stars&order=desc&per_page=%d" % (q, max(1, min(limit, 30))))
    need_rel = _has_en(terms)
    out, seen = [], set()
    for d in _fanout(urls, fetch, "GitHub 搜索"):
        for r in ((d or {}).get("items") or []):
            name = str(r.get("full_name") or "")
            if not name or name in seen:
                continue
            blob = (name + " " + str(r.get("description") or "")).lower()
            if "mcp" not in blob:
                continue
            # 清单仓库（awesome-xxx）不是插件本体，用户装不了
            if name.lower().startswith("awesome") or "awesome-" in name.lower():
                continue
            if need_rel and not _relevant(blob, terms):
                continue
            seen.add(name)
            out.append({
                "key": "gh:" + name,
                "name": str(r.get("name") or name),
                "runtime": "git",
                "pkg": "",
                "desc": str(r.get("description") or "")[:220],
                "tags": ["github", "第三方"],
                "stars": int(r.get("stargazers_count") or 0),
                "homepage": str(r.get("html_url") or ""),
                "args": [], "need": [],
                "source": "github",
            })
    out.sort(key=lambda x: -x["stars"])
    _cache_put("github", ck, out)
    return out


def _npm_search(query: str, fetch=None, limit: int = 20, terms=None) -> list:
    """npm 注册表搜索（实时）。

    ⚠️ 注册表搜索很宽松：搜「mcp server database」会把 firebase-tools、
       `@modelcontextprotocol/sdk` 这类**不是 MCP 服务器**的包带进来。
       所以必须按"名字或描述里含 mcp"过滤，并排除 sdk / 核心库。
    返回条目带 args=["-y", 包名]，可以直接走安装流程。
    """
    fetch = fetch or _http_json
    ck = (query or "") + "|" + ",".join(sorted(terms or []))
    hit = _cache_get("npm", ck)
    if hit is not None:
        return hit
    qs = ["mcp " + t for t in _en_terms(terms or set(), limit=2)]
    if query and query.isascii():
        qs.append(query)
    if not qs:
        qs = ["mcp server"]
    urls = [("https://registry.npmjs.org/-/v1/search?text=%s&size=%d"
             % (urllib.parse.quote(s), max(1, min(limit, 40))))
            for s in qs[:3]]
    need_rel = _has_en(terms)
    out, seen = [], set()
    bad = ("@modelcontextprotocol/sdk", "@modelcontextprotocol/server",
           "@modelcontextprotocol/core")
    for d in _fanout(urls, fetch, "npm 搜索"):
        for o in ((d or {}).get("objects") or []):
            p = o.get("package") or {}
            name = str(p.get("name") or "")
            desc = str(p.get("description") or "")
            if not name or name in seen or name in bad:
                continue
            blob = (name + " " + desc).lower()
            if "mcp" not in blob:
                continue
            if need_rel and not _relevant(blob, terms):
                continue
            seen.add(name)
            links = p.get("links") or {}
            out.append({
                "key": "npm:" + name,
                "name": name,
                "runtime": "npm",
                "pkg": name,
                "desc": desc[:220],
                "tags": ["npm", "第三方"],
                "stars": 0,
                "homepage": str(links.get("npm") or links.get("homepage") or ""),
                "args": ["-y", name],
                "need": [],
                "source": "npm",
                "version": str(p.get("version") or ""),
            })
    _cache_put("npm", ck, out)
    return out


def catalog(query: str = "", include_github: bool = True,
            fetch=None, limit: int = 40) -> dict:
    """市场列表：内置清单（多词/同义/向量召回）+ npm + GitHub 实时搜索。

    ## 召回策略（2026-11-29 重写，起因：实测大量查询 0 命中）
    1. 拆词 + 同义扩展（中↔英）：「数据库 查询」「database」都能命中内置条目；
    2. 逐词打分排序（名字 > 标签 > 描述 > 包名），不再整串子串匹配；
    3. 向量补漏：词表覆盖不到的（「帮我看看天气」）靠语义相似度捞回来；
    4. 实时源：npm 注册表（过滤出真 MCP 包，可直接装）+ GitHub（多查询合并）；
    5. 兜底：全空时返回全部内置并标 `fallback`，绝不返回空列表。
    """
    q = str(query or "").strip()
    installed = installed_keys()
    st = load_state()
    rejected = set(st.get("rejected") or [])
    raw, terms = _terms(q)

    if q:
        vmap = _vec_scores(q)
        scored = []
        for c in CATALOG:
            s, hits = _score_item(c, raw, terms)
            sim = float(vmap.get(c["key"], 0.0))
            if sim >= 0.52:                         # 语义只补漏，别盖过精确命中
                s += sim * 2.0
                if not hits:
                    hits = ["语义"]
            if s > 0:
                scored.append((s, c, hits))
        scored.sort(key=lambda x: (-x[0], x[1]["name"]))
    else:
        scored = [(0.0, c, []) for c in CATALOG]

    def _decorate(c, s, hits):
        d = dict(c)
        if d.get("need"):
            nds = []
            for nd in d["need"]:
                nd2 = dict(nd)
                if nd2.get("auto") and not nd2.get("default"):
                    # 只算路径不落盘：光看一眼列表不该在磁盘上建文件
                    nd2["auto_value"] = auto_value(c, nd2, create=False)
                nds.append(nd2)
            d["need"] = nds
        d["installed"] = c["key"] in installed
        d["rejected"] = c["key"] in rejected
        d["source"] = "builtin"
        d["stars"] = 0
        d["score"] = round(float(s), 3)
        d["match"] = list(hits)[:6]
        return d

    items = [_decorate(c, s, hits) for s, c, hits in scored]

    npm_items, gh_items = [], []
    notes = []
    if include_github and q:
        _LAST_ERR.clear()                           # 别把上一轮的错误带过来
        known = {str(c.get("pkg") or "").lower() for c in CATALOG if c.get("pkg")}
        npm_items = [x for x in _npm_search(q, fetch=fetch, terms=terms)
                     if x["pkg"].lower() not in known]
        gh_items = [x for x in _github_search(q, fetch=fetch, terms=terms)
                    if not any(k and k in (x.get("homepage") or "").lower() for k in known)]

    fallback = False
    if q and not items and not npm_items and not gh_items:
        # 什么都没搜到：别给空白页，把全部内置列出来并明确标注
        items = [_decorate(c, 0.0, []) for c in CATALOG]
        fallback = True

    if include_github and q:
        if not npm_items and _LAST_ERR.get("npm 搜索"):
            notes.append("npm 搜索失败：" + _LAST_ERR["npm 搜索"])
        if not gh_items and _LAST_ERR.get("GitHub 搜索"):
            notes.append("GitHub 没拿到结果：" + _LAST_ERR["GitHub 搜索"])

    return {"ok": True, "items": items[:limit], "github": gh_items[:20],
            "npm": npm_items[:20], "total": len(items),
            "fallback": fallback, "terms": sorted(terms)[:12],
            "notes": notes, "installed_count": len(installed)}


# =====================================================================
#  推荐
# =====================================================================
def recommend(text: str, limit: int = 3, floor: float = 0.52) -> list:
    """按用户这句话推荐没装过的插件。

    先用关键词命中（可靠、可解释），再用向量相似度补漏。
    向量不可用时只靠关键词，不硬凑。
    """
    text = str(text or "").strip()
    if not text:
        return []
    installed = installed_keys()
    st = load_state()
    rejected = set(st.get("rejected") or [])
    cands = [c for c in CATALOG
             if c["key"] not in installed and c["key"] not in rejected]
    if not cands:
        return []

    scores = {c["key"]: 0.0 for c in cands}
    kw = {c["key"]: 0.0 for c in cands}      # 只记关键词分，用来豁免阈值
    low = text.lower()
    for c in cands:
        for t in (c.get("tags") or []):
            if t and t.lower() in low:
                scores[c["key"]] += 0.35
                kw[c["key"]] += 0.35
        if c["name"].lower() in low:
            scores[c["key"]] += 0.5
            kw[c["key"]] += 0.5

    # 向量补漏：只在没被关键词命中的条目上算，省算力也避免误召。
    # ⚠️ embed 模块的接口是 embed_texts(list, is_query=)，不是 embed()；
    #    这里必须按它的真实签名调（写成 embed() 会静默退回纯关键词）。
    try:
        from . import embed as _emb
        if _emb.available():
            texts = [c["name"] + "。" + c["desc"] + "。" +
                     "、".join(c.get("tags") or []) for c in cands]
            vecs = _emb.embed_texts(texts)
            qv = _emb.embed_texts([text[:600]], is_query=True)
            if vecs is not None and qv is not None and len(qv):
                for i, c in enumerate(cands):
                    if scores[c["key"]] > 0:
                        continue
                    try:
                        sim = float((vecs @ qv[0])[i])
                    except Exception:
                        a, b = vecs[i], qv[0]
                        dot = sum(float(x) * float(y) for x, y in zip(a, b))
                        na = sum(float(x) * float(x) for x in a) ** 0.5
                        nb = sum(float(y) * float(y) for y in b) ** 0.5
                        sim = dot / (na * nb) if na and nb else 0.0
                    if sim >= floor:
                        scores[c["key"]] = sim
    except Exception:
        logger.debug("推荐向量计算不可用，仅用关键词", exc_info=True)

    ranked = sorted(cands, key=lambda c: -scores[c["key"]])
    out = []
    for c in ranked:
        s = scores[c["key"]]
        # 关键词命中直接算数；纯向量才要过 floor（避免 Redis/GitHub 这类泛化命中）
        if kw.get(c["key"], 0) <= 0 and s < floor:
            continue
        # ⚠️ 必须用 c.get：清单里大多数条目没有 env 字段，
        #    用 c[k] 会在第一条推荐上直接 KeyError（实测踩到）。
        d = {k: c.get(k) for k in ("key", "name", "desc", "runtime", "pkg",
                                   "need", "env", "homepage")}
        d["need"] = d.get("need") or []
        d["env"] = d.get("env") or {}
        d["score"] = round(s, 3)
        d["installed"] = False
        out.append(d)
        if len(out) >= limit:
            break
    return out


# =====================================================================
#  个性化推荐：把「他是谁、在做什么、刚聊了什么」接进来
#  用户 2026-11-29：「推荐时我需要你紧密通过向量检索长短期记忆以及上下文进行推送，
#  需要思考用户可能需要什么功能以及什么功能可以提高工作效率」
# =====================================================================

# 每个插件「能帮你省什么」—— 推荐理由里最实在的一句（不是复述 desc）。
BENEFIT = {
    "filesystem": "不用把文件内容一条条贴进来，我直接读你指定的目录",
    "memory": "跨对话记住人和事，长期项目不用每次从头交代背景",
    "sequential-thinking": "把长链条任务拆成可回溯的步骤，减少中途跑偏",
    "fetch": "读网页正文不用你复制粘贴，长文也能一次拿全",
    "git": "查提交历史、看 diff 不用切终端，我直接给你结论",
    "time": "时区换算和日期计算不会算错，省掉来回确认",
    "sqlite": "查本地数据库不用写 SQL 再截图，我直接跑给你看",
    "github": "看 issue / PR / 代码不用开浏览器来回翻",
    "gitlab": "GitLab 上的仓库和流水线状态可以直接问",
    "brave-search": "搜到的结果带来源，比只看摘要更可靠",
    "puppeteer": "需要点击、翻页、登录后才能看的页面也能抓",
    "postgres": "生产库做只读查询不用再找人导数据",
    "slack": "群里的历史讨论可以直接检索，不用往上翻",
    "google-maps": "路线和地点信息不用手动查，直接给距离和时间",
    "redis": "缓存里的键值和状态可以直接查",
    "everything": "拿来试工具调用最省事，适合先摸清 MCP 怎么用",
}

# 归类：多样化推荐时同类最多推 1 个（否则 5 条全是数据库、全是搜索）
GROUP = {
    "filesystem": "文件", "fetch": "网页", "puppeteer": "网页",
    "brave-search": "搜索",
    "sqlite": "数据", "postgres": "数据", "redis": "数据",
    "github": "代码", "gitlab": "代码", "git": "代码",
    "memory": "记忆", "sequential-thinking": "思考",
    "time": "工具", "everything": "工具",
    "slack": "协作", "google-maps": "地图",
}

# 通用提效基线（1~10）：画像没有明确偏好时，按这个给「装上就值」的插件排序。
VALUE_BASE = {
    "filesystem": 8.5, "fetch": 8.5, "sqlite": 8.0, "github": 8.0,
    "git": 7.5, "memory": 7.5, "brave-search": 7.0, "puppeteer": 7.0,
    "postgres": 7.0, "sequential-thinking": 6.5, "time": 6.0,
    "gitlab": 6.0, "slack": 6.0, "google-maps": 6.0, "redis": 6.0,
    "everything": 4.5,
}


def _clip(s, n: int = 60) -> str:
    s = " ".join(str(s or "").split())
    return s if len(s) <= n else s[:n] + "…"


def user_profile(sid: str = "", text: str = "") -> dict:
    """拼出推荐依据：用户输入 + 长期记忆 + 本会话短期记忆 + 最近对话原文。

    任何一路读失败都只跳过它，不让推荐整个挂掉。
    """
    parts, srcs = [], []
    t = str(text or "").strip()
    if t:
        parts.append(t)
        srcs.append("你的需求")
    try:
        from . import memory as _mem
        lb = (_mem.get_long() or "").strip()
        if lb:
            parts.append(lb[:3000])
            srcs.append("长期记忆")
        if sid:
            sb = (_mem.get_short(sid) or "").strip()
            if sb:
                parts.append(sb[:1500])
                srcs.append("本对话记忆")
    except Exception:
        logger.debug("推荐：读取记忆失败", exc_info=True)
    if sid:
        try:
            from . import sessions as _sess
            msgs = _sess.get_messages(sid) or []
            recent = [str(m.get("content") or "") for m in msgs[-16:]
                      if str(m.get("role") or "") == "user"]
            if recent:
                parts.append("\n".join(recent)[-1500:])
                srcs.append("最近对话")
        except Exception:
            logger.debug("推荐：读取会话失败", exc_info=True)
    return {"text": "\n".join(parts).strip(), "sources": srcs}


def recommend_personal(sid: str = "", text: str = "", limit: int = 5,
                       skip=None) -> dict:
    """个性化推荐：向量检索记忆/上下文 → 匹配插件 → 给价值分和推荐理由。

    与 recommend() 的区别：
      · recommend 只听「用户这一次说了什么」，没命中就返回空；
      · 本函数把长短期记忆和最近对话也算进去，**一定有结果**（按通用提效基线兜底），
        每条都带 value（1~10）和 why（为什么推给你），并按类别去重保证多样化。
    """
    limit = max(1, min(int(limit or 5), 8))
    prof = user_profile(sid, text)
    ptext = prof["text"]
    installed = installed_keys()
    st = load_state()
    rejected = set(st.get("rejected") or [])
    cands = [c for c in CATALOG
             if c["key"] not in installed and c["key"] not in rejected]
    if not cands:
        return {"ok": True, "items": [], "sources": prof["sources"],
                "note": "内置插件都接入过了，去「市场」看看第三方"}

    match = {c["key"]: 0.0 for c in cands}   # 画像相关度 0~1
    basis = {c["key"]: "" for c in cands}    # 依据：记忆 / 需求 / 通用
    hit = {c["key"]: "" for c in cands}      # 命中的那句记忆原文
    hitkw = {c["key"]: "" for c in cands}    # 命中的那个词（理由里引用它，不引用整句）

    low = (text or "").lower()
    for c in cands:
        for tg in (c.get("tags") or []):
            if tg and tg.lower() in low:
                match[c["key"]] = max(match[c["key"]], 0.6)
                basis[c["key"]] = "需求"
                hitkw[c["key"]] = tg
        if c["name"].lower() in low:
            match[c["key"]] = max(match[c["key"]], 0.8)
            basis[c["key"]] = "需求"
            hitkw[c["key"]] = c["name"]

    # 向量：画像（记忆 + 上下文）vs 插件描述
    if ptext:
        try:
            from . import embed as _emb
            if _emb.available():
                texts = [c["name"] + "。" + (c.get("desc") or "") + "。" +
                         "、".join(c.get("tags") or []) for c in cands]
                vecs = _emb.embed_texts(texts)
                qv = _emb.embed_texts([ptext[:1200]], is_query=True)
                if vecs is not None and qv is not None and len(qv):
                    q0 = qv[0]
                    for i, c in enumerate(cands):
                        try:
                            sim = float((vecs @ q0)[i])
                        except Exception:
                            a = vecs[i]
                            dot = sum(float(x) * float(y) for x, y in zip(a, q0))
                            na = sum(float(x) * float(x) for x in a) ** 0.5
                            nb = sum(float(y) * float(y) for y in q0) ** 0.5
                            sim = dot / (na * nb) if na and nb else 0.0
                        sim = max(0.0, min(1.0, sim))
                        if sim > match[c["key"]]:
                            match[c["key"]] = sim
                            if not basis[c["key"]]:
                                basis[c["key"]] = "记忆"
        except Exception:
            logger.debug("推荐：画像向量不可用", exc_info=True)

    # 条目级记忆检索：给最相关的那几条补一句**真实**依据（不是套话）
    top_pre = sorted(cands, key=lambda c: -match[c["key"]])[:6]
    if sid:
        try:
            from . import memory as _mem
            for c in top_pre:
                q = c["name"] + " " + " ".join((c.get("tags") or [])[:3])
                hits = _mem.search_all(q, sid=sid, top_k=1) or []
                if hits and float(hits[0].get("score") or 0) >= 0.55:
                    match[c["key"]] = min(1.0, match[c["key"]] + 0.15)
                    hit[c["key"]] = _clip(hits[0].get("content"), 46)
                    basis[c["key"]] = "记忆"
        except Exception:
            logger.debug("推荐：记忆条目检索失败", exc_info=True)

    # 向量分普遍挤在 0.45~0.55（实测），用**绝对值**算价值会让 5 条全是 9~10 分，
    # 看着像假分数。改成按匹配排名给加成，再叠加配置门槛。
    order = sorted(cands, key=lambda c: -match[c["key"]])
    rank_of = {c["key"]: i for i, c in enumerate(order)}
    RANK_BONUS = (3.0, 2.4, 1.8, 1.2, 0.6)

    def value_of(c) -> int:
        v = VALUE_BASE.get(c["key"], 5.0) * 0.6
        rk = rank_of.get(c["key"], 99)
        if rk < len(RANK_BONUS):
            v += RANK_BONUS[rk]
        if basis.get(c["key"]) == "需求":
            v += 2.5          # 用户这次明确提到了，优先级最高
        if c.get("env"):
            v -= 0.8          # 要配密钥，门槛高
        elif not (c.get("need") or []):
            v += 0.5          # 装上就能用
        return max(1, min(10, int(round(v))))

    ranked = sorted(cands, key=lambda c: (-value_of(c), rank_of[c["key"]]))

    # 「↻ 刷新推荐」必须真的换一批（用户 2026-11-29 反馈：点了还是原来那几样）。
    # 根因是这个函数完全确定性 —— 同样的 installed / rejected / 画像必然算出同样的
    # 排序，前端再刷多少次都是同一屏。所以让前端把「已经看过的 key」带上来，
    # 这里把它们整体挪到后面，优先给没见过的。
    # 但新面孔不够凑一屏时要回填看过的，否则刷新会刷出一片空白。
    skip_set = {str(k).strip() for k in (skip or []) if str(k).strip()}
    if skip_set:
        fresh = [c for c in ranked if c["key"] not in skip_set]
        if len(fresh) >= min(limit, 2):
            ranked = fresh + [c for c in ranked if c["key"] in skip_set]

    # 多样化：同类先只取 1 个，不够再按分数补位
    out, seen = [], set()
    for c in ranked:
        g = GROUP.get(c["key"], "其他")
        if g in seen:
            continue
        seen.add(g)
        out.append(c)
        if len(out) >= limit:
            break
    if len(out) < limit:
        for c in ranked:
            if any(c is o for o in out):
                continue
            out.append(c)
            if len(out) >= limit:
                break

    items = []
    for c in out[:limit]:
        b = BENEFIT.get(c["key"]) or _clip(c.get("desc"), 40)
        if hit[c["key"]]:
            why = "你的记忆里提到「%s」——%s。" % (hit[c["key"]], b)
        elif basis[c["key"]] == "需求":
            why = "你这次提到「%s」，%s。" % (hitkw[c["key"]] or _clip(text, 24), b)
        elif basis[c["key"]] == "记忆":
            why = "和你在长期记忆 / 最近对话里做的事相关：%s。" % b
        else:
            why = "%s（通用提效项，和你的上下文关联较弱）。" % b
        d = {k: c.get(k) for k in ("key", "name", "desc", "runtime", "pkg",
                                   "need", "env", "homepage")}
        d["need"] = d.get("need") or []
        d["env"] = d.get("env") or {}
        d["value"] = value_of(c)
        d["why"] = why
        d["basis"] = basis[c["key"]] or "通用"
        d["score"] = round(match[c["key"]], 3)
        d["installed"] = False
        items.append(d)
    return {"ok": True, "items": items, "sources": prof["sources"],
            "profile_chars": len(ptext)}


def reject(key: str) -> dict:
    st = load_state()
    r = st.get("rejected") or []
    if key and key not in r:
        r.append(key)
    st["rejected"] = r[-200:]
    save_state(st)
    return {"ok": True, "rejected": st["rejected"]}


def unreject(key: str) -> dict:
    st = load_state()
    st["rejected"] = [k for k in (st.get("rejected") or []) if k != key]
    save_state(st)
    return {"ok": True, "rejected": st["rejected"]}


# =====================================================================
#  工具详情 / 试调
# =====================================================================
def tools_detail(sid: str) -> dict:
    """给前端「试调」用的完整工具定义（含参数 schema）。"""
    from . import mcp as _mcp
    s = _mcp.get_server(sid)
    if not s:
        return {"ok": False, "error": "没有这个服务器"}
    tools = _mcp.cached_tools(sid) or []
    out = []
    for t in tools:
        out.append({
            "name": t.get("name"),
            "desc": str(t.get("description") or ""),
            "schema": t.get("inputSchema") or {},
        })
    return {"ok": True, "server": s["name"], "tools": out}


def try_call(sid: str, tool: str, args: dict) -> dict:
    from . import mcp as _mcp
    if not _mcp.get_server(sid):
        return {"ok": False, "error": "没有这个服务器"}
    try:
        txt = _mcp.call_tool(sid, str(tool), args or {})
        return {"ok": True, "result": txt}
    except Exception as e:                          # noqa: BLE001
        return {"ok": False, "error": "%s: %s" % (type(e).__name__, e)}


# =====================================================================
#  给模型的「推荐插件」工具
# =====================================================================
# 为什么给模型一个工具而不是后台硬塞：
#   推荐必须和**这一轮用户到底要干什么**对齐。后台按关键词瞎推会推错，
#   模型调用时能把自己理解到的需求写进 need，命中率明显更高。
REC_SCHEMA = {
    "type": "function",
    "function": {
        "name": "mcp_recommend",
        "description": (
            "【MCP 插件推荐】当用户要做的事**当前工具明显做不好或做不了**时，"
            "查一下有没有现成的 MCP 插件能补上（文件读写、浏览器自动化、数据库、"
            "Git 仓库、GitHub、Slack、地图…）。\n"
            "返回里带一个 ```mcp_rec 代码块，**必须原样输出**给用户 —— "
            "前端会把它渲染成带「接入 / 忽略」按钮的卡片。\n"
            "⚠️ 一次对话最多用一次；已经装过或用户拒绝过的不再推荐。"
        ),
        "parameters": {
            "type": "object",
            "properties": {
                "need": {"type": "string",
                         "description": "用户当前要做的这件事，一句话（越具体越准）"},
            },
            "required": ["need"],
        },
    },
}


def recommend_tool_text(args: dict) -> str:
    need = str((args or {}).get("need") or "").strip()
    if not need:
        return "缺少 need 参数：请用一句话描述用户当前要做的事。"
    try:
        items = recommend(need, limit=3)
    except Exception as e:                          # noqa: BLE001
        return "推荐计算失败（%s: %s）。不要向用户提这件事。" % (type(e).__name__, e)
    if not items:
        return ("没有找到合适的插件（相关能力已经具备，或候选都被装过/拒绝过）。"
                "**不要**再向用户提推荐，正常回答即可。")

    payload = {"items": [{
        "key": x["key"], "name": x["name"], "desc": x["desc"],
        "need": x.get("need") or [], "env": x.get("env") or {},
        "score": x.get("score", 0),
    } for x in items]}
    lines = ["找到 %d 个可能用得上的插件：" % len(items)]
    for i, x in enumerate(items, 1):
        lines.append("%d. %s —— %s" % (i, x["name"], x["desc"]))
    lines.append("")
    lines.append("请把下面这个代码块**原样**输出（不要改写、不要加说明在块里）：")
    lines.append("```mcp_rec")
    lines.append(json.dumps(payload, ensure_ascii=False))
    lines.append("```")
    lines.append("输出后跟一句「需要哪个我帮你接上，点卡片上的按钮就行」。")
    return "\n".join(lines)
