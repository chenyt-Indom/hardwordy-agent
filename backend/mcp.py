# -*- coding: utf-8 -*-
"""MCP（Model Context Protocol）插件接入 —— 让智能体真的能调用 GitHub 上的 MCP 服务器。

## 为什么这么设计（都是踩过的坑，不是拍脑袋）

1. **两种传输都要支持**。GitHub 上的 MCP 服务器现在绝大多数是 stdio
   （`npx -y @xxx/mcp-server-xxx`、`uvx xxx`、`python -m xxx`），但也有一批是
   http（streamable-http / sse）。只做一种等于废掉一半插件，所以两种都实现。

2. **工具不能全部常驻**。一个 GitHub MCP 就有 30+ 个工具，schema 全塞给模型
   直接上万 token —— 这个项目实测过：34 个工具 ≈ 15595 token，上下文直接见底。
   所以走**向量路由**：拿用户这句话去和每个工具的描述算相似度，只把最相关的
   几个塞进本轮的工具表。用户不点名也能命中，这正是"自动触发"要的效果。

3. **进程必须常驻**。stdio 服务器启动一次要 1~3 秒（npx 首次还要下包），
   每轮重启根本没法用。所以按 server 缓存一个长活进程。

4. **请求必须串行**。MCP stdio 就是"一问一答"的行协议，并发发两个请求
   会让响应错配（A 的返回值被当成 B 的）。所以每个 server 一把锁。

## 数据结构

`data/mcp/servers.json`
    {"servers": [ {id, name, transport, command, args, env, url, headers,
                   enabled, auto, timeout} ]}

`data/mcp/tools_<server_id>.json`
    {"fetched_at": 0, "tools": [ <MCP 原始 tool 定义> ]}

工具对外的名字是 `mcp_<server>__<tool>`（只留 [0-9a-zA-Z_]），
反解靠 `_name_map()`，它每次从"服务器表 + 工具缓存"重建，不存额外状态。
"""
from __future__ import annotations

import json
import logging
import os
import re
import shutil
import subprocess
import sys
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
import zlib

from . import config

logger = logging.getLogger(__name__)

# 协议版本：2025-06-18 是当前主流。服务器若回别的版本，以**服务器**的为准
# （协议规定客户端必须接受服务器选的版本，否则握手失败）。
PROTOCOL_VERSION = "2025-06-18"
CLIENT_INFO = {"name": "local-multimodal-assistant", "version": "1.0"}

TOOL_PREFIX = "mcp_"
MAX_NAME_LEN = 64
# 单次工具返回给模型的文本上限。MCP 工具经常返回整页 HTML/JSON，
# 不截断的话一轮就把上下文撑爆（模型会开始"忘掉"用户的要求）。
MAX_RESULT_CHARS = 8000

# 向量路由参数。阈值 0.40 是先用 intent_router 的经验值起步，
# 之后用真实工具描述校准（见 _feature_tests/test_mcp_*.py）。
ROUTE_FLOOR = 0.40
ROUTE_TOP = 8
# 关键词加分：向量分数本身区分度只有 0.02~0.05（实测 8 个 memory 工具
# 全挤在 0.40~0.67），单靠向量等于随机排序 —— 「读取记忆图谱」会把
# add_observations 排第一、「记住我喜欢喝美式咖啡」直接一个都不给。
# 这里给常见工具补中文意图词，命中就加分，把排序拉回正确方向。
# 没有任何关键词命中、只能靠向量时，只保留和最高分相差不超过这个值的工具。
# 向量分区分度只有 0.02~0.05，不设相对门槛等于把整台服务器的工具全给模型。
ROUTE_REL_GAP = 0.12

# 工具名 -> 中文意图词（空格分隔，至少两字，避免单字误命中）
_INTENT_WORDS = {
    "fetch": "抓取 网页 网址 链接 读取网页 打开网页 内容 url http",
    "create_entities": "新建 创建 实体 记录 概念 记到 记一条 建一条",
    "create_relations": "关系 关联 连接 谁和谁 属于 之间",
    "add_observations": "记住 记一下 添加 补充 记录 事实 笔记 存到 保存",
    "delete_entities": "删除 移除 实体 清掉",
    "delete_observations": "删除 移除 清掉 观察 记录",
    "delete_relations": "删除 移除 断开 关系",
    "read_graph": "读取 查看 全部 整个 图谱 都有什么 列出",
    "search_nodes": "搜索 查找 找一下 查询 有没有 关于 搜一下",
    # ⚠️ 不要放「打开」：中文里「打开这个网址」几乎都指抓网页，
    #    放这里会让 open_nodes 以 0.0006 的差距抢走 fetch（实测踩过）。
    "open_nodes": "按名 详情 某个 具体 节点",
}
# 动作动词（强信号）：出现基本就说明用户要干这件事
# 名词（弱信号）：「图谱」「网页」这种几乎每句都会带，权重必须低 ——
# 否则「把这条信息存到知识图谱里」会被 read_graph 抢走（实测踩过）。
_STRONG_WORDS = {
    "记住", "记一下", "存到", "保存", "添加", "补充", "抓取",
    "搜索", "查找", "搜一下", "找一下", "新建", "创建", "记到",
    "删除", "移除", "读取网页", "打开网页",
}
_KW_STRONG = 0.25
_KW_WEAK = 0.12
_KW_CAP = 0.30

_LOCK = threading.RLock()
_CLIENTS = {}          # server_id -> client 实例
_ROUTE_CACHE = {"sig": "", "vec": None, "meta": [], "built": False}


# =====================================================================
#  路径 / 读写
# =====================================================================
def _dir() -> str:
    d = config.data("mcp")
    os.makedirs(d, exist_ok=True)
    return d


def _servers_path() -> str:
    return os.path.join(_dir(), "servers.json")


def _tools_path(sid: str) -> str:
    return os.path.join(_dir(), "tools_%s.json" % _safe_id(sid))


def _legacy_tools_path(sid: str) -> str:
    """旧版 _safe_id 只做 re.sub、没有 crc32 兜底，用它算出的缓存文件名。

    ⚠️ 必须单独算：给 _safe_id 加兜底之后，_tools_path("______") 会变成
    tools_srvXXXXXX.json，而磁盘上老文件叫 tools_______.json —— 直接拿
    _tools_path 当源路径会「找不到源文件」，迁移静默失败，重启后缓存读不到，
    前端显示 0 个工具、语义路由也全空（实测踩过）。
    """
    raw = re.sub(r"[^0-9a-zA-Z_]", "_", str(sid or ""))[:48]
    return os.path.join(_dir(), "tools_%s.json" % raw)


def _migrate_cache(old_sid: str, new_sid: str) -> None:
    """服务器 id 变更时，把旧的工具缓存文件改名到新 id。

    不这么做的话，修好 id 之后重启会读不到缓存，前端显示「0 个工具」，
    要等用户再点一次「测试连接」才恢复 —— 看起来像把功能改坏了。
    """
    try:
        if not old_sid or not new_sid or old_sid == new_sid:
            return
        src = _legacy_tools_path(old_sid)
        if not os.path.exists(src):
            src = _tools_path(old_sid)
        dst = _tools_path(new_sid)
        if os.path.exists(src) and not os.path.exists(dst):
            os.replace(src, dst)
    except Exception:                                # noqa: BLE001
        logger.warning("迁移工具缓存失败（不影响使用）", exc_info=True)


def _read_json(path: str, default):
    try:
        with open(path, "r", encoding="utf-8") as f:
            return json.load(f)
    except Exception:
        return default


def _write_json(path: str, obj) -> None:
    """原子写：先写临时文件再 replace，避免并发读到半截 JSON。

    ⚠️ 这里踩过坑：早期 selfloop 直接 open(w) 写，两个请求同时写就丢数据。
    """
    os.makedirs(os.path.dirname(path), exist_ok=True)
    tmp = path + ".tmp%d" % (os.getpid() % 10000)
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(obj, f, ensure_ascii=False, indent=2)
    os.replace(tmp, path)


def _safe_id(s: str) -> str:
    raw = str(s or "")
    out = re.sub(r"[^0-9a-zA-Z_]", "_", raw)[:48]
    # 坑：中文服务器名（「知识图谱记忆」）会被整体替换成下划线，id 变成 "______"，
    # 对外工具名就成了 mcp_________add_observations —— 看不出是哪个服务器，
    # 模型选工具时也容易混。纯下划线时用 crc32 生成稳定短 id（同名永远同 id）。
    if out and not out.strip("_"):
        out = "srv%06x" % (zlib.crc32(raw.encode("utf-8")) & 0xFFFFFF)
    return out


# =====================================================================
#  服务器注册表
# =====================================================================
_KIND_CACHE = {}


def _npm_kind_cached(pkg: str) -> dict:
    """带缓存的 npm 包体检（读包源码，别每次路由构建都重读）。"""
    entry = npm_local_entry(pkg)
    try:
        stamp = os.path.getmtime(entry) if entry else 0
    except OSError:
        stamp = 0
    key = (pkg, entry, stamp)
    if key in _KIND_CACHE:
        return _KIND_CACHE[key]
    try:
        from .mcp_hub import npm_package_kind
        k = npm_package_kind(pkg, entry)
    except Exception:                               # noqa: BLE001
        logger.warning("npm 包体检失败：%s（按 stdio 继续）", pkg, exc_info=True)
        k = {}
    _KIND_CACHE[key] = k
    return k


def _selfheal_cli_pkg(s: dict) -> bool:
    """把「命令行客户端型」npm 包的旧 stdio 配置改成 http。返回是否改过。

    2026-12-03 用户实测：市场里接入 worldmonitor 一直报「读流已关闭」。
    那个包是 CLI 客户端（HTTP 调 https://worldmonitor.app/mcp），stdio 起它
    只会打印帮助就退出。配置已经存进 servers.json，光改安装逻辑救不回来，
    所以读配置时就地纠正一次，落盘后不再重复。
    """
    if str(s.get("transport") or "") != "stdio" or s.get("url"):
        return False
    if str(s.get("runtime") or "") != "npm" or not str(s.get("pkg") or ""):
        return False
    k = _npm_kind_cached(str(s["pkg"]))
    if k.get("kind") != "cli" or not k.get("mcp_url"):
        return False
    s["transport"] = "http"
    s["url"] = str(k["mcp_url"])
    headers = dict(s.get("headers") or {})
    ek = str(k.get("env_key") or "")
    hv = str((s.get("env") or {}).get(ek) or "").strip() if ek else ""
    if hv and k.get("auth_header"):
        headers[str(k["auth_header"])] = hv
    s["headers"] = headers
    for f in ("command", "args", "env"):
        s.pop(f, None)
    logger.info("MCP 配置自愈：%s 是 CLI 客户端，改按 HTTP 接入 %s",
                s.get("pkg"), s["url"])
    return True


def load_servers() -> list:
    d = _read_json(_servers_path(), {"servers": []})
    _dirty = False
    out = []
    for s in (d.get("servers") or []):
        if not isinstance(s, dict):
            continue
        s = dict(s)
        s["id"] = str(s.get("id") or _safe_id(s.get("name") or "server"))
        # 自愈：老版本给中文名的服务器生成了 "______" 这种全下划线 id，
        # 工具名就变成 mcp_________xxx。清单插件都带 hub_key（fetch / memory），
        # 用它当 id 既稳定又可读，顺手把工具缓存迁过去。
        if not s["id"].strip("_"):
            _hk = _safe_id(str(s.get("hub_key") or "").strip())
            if _hk:
                _migrate_cache(s["id"], _hk)
                s["id"] = _hk
        s["name"] = str(s.get("name") or s["id"])
        s["transport"] = "http" if str(s.get("transport") or "").lower().startswith("http") else "stdio"
        s["enabled"] = bool(s.get("enabled", True))
        s["auto"] = bool(s.get("auto", True))
        s["timeout"] = int(s.get("timeout") or 30)
        # 自愈：早期版本把 pypi 插件的 command 写成裸 "python"。Windows 上
        # shutil.which("python") 会命中 WindowsApps 的商店占位符，进程一起来就退出，
        # 前端只能看到「读流已关闭」。这里统一换成应用自己的解释器，旧配置也能直接跑。
        if str(s.get("runtime") or "") == "pypi" and \
                str(s.get("command") or "").strip().lower() in (
                    "python", "python3", "py", "python.exe", "python3.exe"):
            _exe = py_exe()
            if _exe:
                s["command"] = _exe
        # 自愈：README 里抄来的占位符（`<你的用户名>` / `%LOCALAPPDATA%` / `~`）
        # 读出来就换成真实路径，用户不用自己去改配置。
        try:
            if s.get("command"):
                s["command"] = expand_placeholders(s["command"])
            if isinstance(s.get("args"), list):
                s["args"] = [expand_placeholders(str(a)) for a in s["args"]]
        except Exception:                       # noqa: BLE001
            logger.warning("展开 MCP 配置里的占位符失败（保留原值）", exc_info=True)
        try:
            if _selfheal_cli_pkg(s):
                _dirty = True
        except Exception:                           # noqa: BLE001
            logger.warning("MCP 配置自愈失败（保留原值）：%s", s.get("id"),
                           exc_info=True)
        out.append(s)
    if _dirty:
        try:
            save_servers(out)
        except Exception:                           # noqa: BLE001
            logger.warning("MCP 配置自愈落盘失败（下次再试）", exc_info=True)
    return out


def save_servers(items: list) -> None:
    _write_json(_servers_path(), {"servers": list(items)})


def get_server(sid: str):
    for s in load_servers():
        if s["id"] == sid:
            return s
    return None


def upsert_server(spec: dict) -> dict:
    """新增或按 id 更新。返回落盘后的条目。"""
    spec = dict(spec or {})
    name = str(spec.get("name") or "").strip()
    sid = str(spec.get("id") or "").strip()
    if not sid:
        # 清单插件带 hub_key，用它当 id 比从中文名转下划线可读得多
        sid = _safe_id(str(spec.get("hub_key") or "").strip()) or _safe_id(name)
    if not sid:
        raise ValueError("缺少服务器 id / name")
    items = load_servers()
    cur = None
    for s in items:
        if s["id"] == sid:
            cur = s
            break
    merged = dict(cur or {})
    merged.update({k: v for k, v in spec.items() if v is not None})
    merged["id"] = sid
    merged["name"] = name or merged.get("name") or sid
    merged["transport"] = "http" if str(merged.get("transport") or "").lower().startswith("http") else "stdio"
    merged["enabled"] = bool(merged.get("enabled", True))
    merged["auto"] = bool(merged.get("auto", True))
    merged["timeout"] = int(merged.get("timeout") or 30)
    if merged["transport"] == "stdio":
        merged.pop("url", None)
        merged.pop("headers", None)
        # 落盘前展开占位符：存进配置文件的就是真实路径，前端显示也不带 `<...>`
        merged["command"] = expand_placeholders(merged.get("command") or "")
        merged["args"] = [expand_placeholders(str(a))
                          for a in (merged.get("args") or [])]
    else:
        merged.pop("command", None)
        merged.pop("args", None)
        merged.pop("env", None)
    if cur is None:
        items.append(merged)
    else:
        for i, s in enumerate(items):
            if s["id"] == sid:
                items[i] = merged
                break
    save_servers(items)
    # 配置变了 → 老进程/老向量都得作废
    _drop_client(sid)
    invalidate_route()
    return merged


# ---------------- 删除历史（用户 2026-11-29：「删除插件时自动保留插件地址，
# 以便后面随时可以接回去」）
# 只保留最新 20 条，超出丢最旧的；同一个 id 只留一条（重新删除时刷新时间并置顶）。
HISTORY_MAX = 20


def _history_path() -> str:
    return os.path.join(_dir(), "history.json")


def load_history() -> list:
    d = _read_json(_history_path(), {"items": []})
    items = d.get("items") if isinstance(d, dict) else None
    out = [dict(x) for x in (items or []) if isinstance(x, dict)]
    return out[:HISTORY_MAX]


def save_history(items: list) -> None:
    _write_json(_history_path(), {"items": list(items or [])[:HISTORY_MAX]})


def _hub_homepage(hk: str, hp: str) -> str:
    """用插件市场清单里的最新地址纠正已保存的旧地址。

    为什么需要：清单里的 homepage 曾被硬编码成 .../servers/tree/main/src/xxx，
    但官方把大部分 server 移到了 servers-archived 仓库，旧地址打开就是 404。
    已保存的配置和删除历史里存的是当年那串旧链接，光改清单救不回来
    （用户 2026-11-29 截图：点 slack 的链接进 404）。
    所以对外输出前统一按 key 查一次清单，清单里有就用清单的，没有就原样返回。
    """
    hp = str(hp or "")
    key = str(hk or "").strip()
    if not key and hp:
        m = re.search(r"/src/([A-Za-z0-9._-]+)/?$", hp.strip())
        key = m.group(1) if m else ""
    if not key:
        return hp
    try:
        from .mcp_hub import CATALOG
    except Exception:
        return hp
    for it in CATALOG:
        if str(it.get("key") or "") == key:
            return str(it.get("homepage") or hp)
    return hp


def push_history(server: dict) -> dict:
    """删除前把整条配置（含 homepage / command / args）存进历史，供一键接回。"""
    import time as _time
    s = dict(server or {})
    sid = str(s.get("id") or "")
    if not sid:
        return {}
    rec = {
        "id": sid,
        "name": str(s.get("name") or sid),
        "homepage": _hub_homepage(s.get("hub_key"), s.get("homepage") or ""),
        "transport": "http" if str(s.get("transport") or "").lower().startswith("http") else "stdio",
        "command": str(s.get("command") or ""),
        "args": list(s.get("args") or []),
        "url": str(s.get("url") or ""),
        "env": dict(s.get("env") or {}),
        "headers": dict(s.get("headers") or {}),
        "hub_key": str(s.get("hub_key") or ""),
        "runtime": str(s.get("runtime") or ""),
        "timeout": int(s.get("timeout") or 30),
        "deleted_at": _time.strftime("%Y-%m-%d %H:%M:%S"),
    }
    items = [x for x in load_history() if str(x.get("id") or "") != sid]
    items.insert(0, rec)
    save_history(items)
    return rec


def restore_from_history(hid: str) -> dict:
    """按历史记录把插件接回来。成功后就从历史里移除（避免重复条目）。"""
    hid = str(hid or "").strip()
    if not hid:
        raise ValueError("缺少 id")
    items = load_history()
    rec = next((x for x in items if str(x.get("id") or "") == hid), None)
    if not rec:
        raise ValueError("历史里没有这个插件（可能已被清掉）")
    spec = {k: v for k, v in rec.items() if k != "deleted_at"}
    spec["enabled"] = True
    out = upsert_server(spec)
    save_history([x for x in items if str(x.get("id") or "") != hid])
    return out


def clear_history() -> int:
    n = len(load_history())
    save_history([])
    return n


def delete_server(sid: str) -> bool:
    # 先记历史再删 —— 顺序反了就拿不到配置了
    cur = get_server(sid)
    if cur:
        try:
            push_history(cur)
        except Exception:                            # noqa: BLE001
            logger.warning("记录删除历史失败（不影响删除）", exc_info=True)
    items = [s for s in load_servers() if s["id"] != sid]
    save_servers(items)
    _drop_client(sid)
    try:
        p = _tools_path(sid)
        if os.path.exists(p):
            os.remove(p)
    except Exception:
        logger.warning("删除 MCP 工具缓存失败（忽略）", exc_info=True)
    invalidate_route()
    return True


# =====================================================================
#  stdio 客户端
# =====================================================================
def py_exe() -> str:
    """本应用自己用的 python 解释器。

    不能用 shutil.which("python") 了事：Windows 上它经常命中
    `%LOCALAPPDATA%\\Microsoft\\WindowsApps\\python.exe` —— 那是应用商店的**占位符**，
    跑起来只会弹商店或立刻退出。实测这台机器就是：which("python") 指向 WindowsApps，
    真正能装包的解释器在 Programs\\Python314 下。用错解释器 → pip 装不上 →
    MCP 进程一起来就 ModuleNotFoundError 退出 → 前端只看到「读流已关闭」。
    """
    exe = str(sys.executable or "")
    if exe.lower().endswith("pythonw.exe"):
        cand = exe[:-len("pythonw.exe")] + "python.exe"
        if os.path.exists(cand):
            exe = cand
    if exe and os.path.exists(exe) and "windowsapps" not in exe.lower():
        return exe
    for c in ("python", "python3", "py"):
        p = shutil.which(c)
        if p and "windowsapps" not in p.lower():
            return p
    return exe or ""


def _site_packages_dirs(py: str) -> list:
    """推断某个解释器可能的 site-packages 目录（纯文件探测，不启动程序）。"""
    base = os.path.dirname(os.path.abspath(py))
    up = os.path.dirname(base)
    cands = [
        os.path.join(base, "Lib", "site-packages"),
        os.path.join(base, "lib", "site-packages"),
        os.path.join(up, "Lib", "site-packages"),
        os.path.join(up, "lib", "site-packages"),
    ]
    for c in list(cands):
        try:
            for sub in os.listdir(c):
                if sub.startswith("python3"):
                    cands.append(os.path.join(c, sub, "site-packages"))
        except OSError:
            pass
    return [c for c in cands if os.path.isdir(c)]


def module_has_main(py: str, mod: str):
    """该模块能不能用 `python -m 模块名` 起。

    `-m` 要求包里带 `__main__.py`。mcp-server-sqlite 偏偏没有
    （实测报错：No module named mcp_server_sqlite.__main__），
    一律套 `-m` 会让「明明装好了」的插件永远连不上。
    返回 True/False；找不到 site-packages 时返回 None（不确定，别乱改）。
    """
    dirs = _site_packages_dirs(py)
    if not dirs:
        return None
    for c in dirs:
        if os.path.exists(os.path.join(c, mod, "__main__.py")):
            return True
        if os.path.exists(os.path.join(c, mod + ".py")):
            return True
    return False


def console_script(py: str, pkg: str):
    """pip 生成的入口脚本（Windows 上是 Scripts\\<pkg>.exe）。"""
    base = os.path.dirname(os.path.abspath(py))
    up = os.path.dirname(base)
    dirs = [base, os.path.join(base, "Scripts"), os.path.join(base, "bin"),
            os.path.join(up, "Scripts"), os.path.join(up, "bin")]
    exts = (".exe", ".cmd", ".bat", "") if os.name == "nt" else ("",)
    for d in dirs:
        for e in exts:
            p = os.path.join(d, pkg + e)
            if os.path.isfile(p):
                return p
    return ""


_BUILTIN_SQLITE = os.path.join(
    os.path.dirname(os.path.abspath(__file__)), "mcp_servers", "sqlite_server.py")


def migrate_builtin_launch(exe: str, args: list):
    """历史配置里的 pypi 版 mcp-server-sqlite → 应用内置实现。

    上游包（2025-4-25）是按 mcp 1.x 写的，和本机 mcp 2.x 不兼容，
    不管怎么起都会 AttributeError 退出。用户之前存下的配置就指着它，
    与其让人删掉重装，不如启动时直接换成内置脚本 —— 点一次「测试连接」就好。
    """
    if not args or not os.path.isfile(_BUILTIN_SQLITE):
        return exe, args
    blob = " ".join(str(a) for a in args).lower()
    if "mcp_server_sqlite" not in blob and "mcp-server-sqlite" not in blob:
        return exe, args
    rest = [a for a in args
            if str(a) != "-m"
            and "mcp_server_sqlite" not in str(a).lower()
            and "mcp-server-sqlite" not in str(a).lower()]
    py = py_exe()
    if not py:
        return exe, args
    return py, [_BUILTIN_SQLITE] + rest


def fix_py_module_launch(exe: str, args: list):
    """`python -m 包名` 起不动时，换成入口脚本 / -c 调用。

    返回 (exe, args)。只处理 command 是 python 且 args 以 -m 开头的情况，
    其它一律原样返回。
    """
    if not args or len(args) < 2 or args[0] != "-m":
        return exe, args
    if "python" not in os.path.basename(str(exe)).lower():
        return exe, args
    mod = str(args[1])
    if not mod or module_has_main(exe, mod) is not False:
        return exe, args
    rest = list(args[2:])
    cs = console_script(exe, mod.replace("_", "-")) or console_script(exe, mod)
    if cs:
        return cs, rest
    return exe, ["-c", "from %s import main; main()" % mod] + rest


_PLACEHOLDER_USER = re.compile(
    r"<(?:\u4f60\u7684\u7528\u6237\u540d|\u7528\u6237\u540d|username|user|username_placeholder)>",
    re.I)


def expand_placeholders(text: str) -> str:
    """把命令 / 参数里的占位符换成真实路径。

    用户从 README 复制配置时，作者常写 `C:\\Users\\<你的用户名>\\xxx.exe`
    或 `%LOCALAPPDATA%`。原样存下来 _resolve_exe 必然判「文件不存在」，
    用户看到「找不到命令」—— 明明装了也说没装（2026-11-29 实测踩到，
    kurocat 那条配置就是字面量的 `<你的用户名>`）。
    """
    s = str(text or "")
    if not s:
        return s
    home = os.path.expanduser("~")
    user = os.path.basename(home.rstrip("\\/")) or ""
    if user:
        s = _PLACEHOLDER_USER.sub(user, s)
    for k in ("${USERPROFILE}", "$USERPROFILE", "${HOME}", "$HOME"):
        s = s.replace(k, home)
    if s.startswith("~"):
        s = home + os.sep + s[1:].lstrip("\\/")
    try:
        s = os.path.expandvars(s)      # %LOCALAPPDATA% / ${APPDATA}
    except Exception:                  # noqa: BLE001
        logger.warning("展开环境变量失败（保留原值）", exc_info=True)
    return s


def _resolve_exe(cmd: str) -> str:
    """找可执行文件。Windows 上 npx 是 npx.CMD，直接 Popen 会报 WinError 193。"""
    if not cmd:
        return ""
    cmd = expand_placeholders(cmd)
    if os.path.isabs(cmd):
        return cmd if os.path.exists(cmd) else ""
    p = shutil.which(cmd)
    if p:
        return p
    if os.name == "nt":
        for ext in (".cmd", ".bat", ".exe"):
            p = shutil.which(cmd + ext)
            if p:
                return p
    return ""


def _child_env() -> dict:
    """给 npm / MCP 子进程一条**裁剪过**的 PATH。

    ★ 2026-11-29 实测根因（自检里「浏览器自动化」长期握手失败的真正原因）：
      本机 PATH 有 11309 字符，超过 cmd.exe 的 8191 上限，cmd 拿到的 PATH
      几乎为空 → npm 的 postinstall 执行 `node install.mjs` 报
      「'node' 不是内部或外部命令」，puppeteer 装到一半整体回滚，
      node_modules 里只剩一个空的 .bin。表现就是自检 red、7 个工具却连不上。
    这里复用 mcp_hub 的同一份实现（延迟导入避免循环依赖）。
    """
    try:
        from .mcp_hub import _child_env as _ce
        return _ce()
    except Exception:                               # noqa: BLE001
        logger.warning("裁剪 PATH 失败，退回原环境", exc_info=True)
        return os.environ.copy()


def _puppeteer_env(env: dict, blob: str) -> None:
    """puppeteer 类插件：不让它下 Chromium，直接用本机已有的浏览器。

    理由：① Chromium 一百多 MB，国内经常下不动，一超时整个握手就废；
          ② 本机已有 Edge/Chrome，puppeteer 支持指定 executablePath。
    """
    if "puppeteer" not in (blob or "").lower():
        return
    if env.get("PUPPETEER_EXECUTABLE_PATH"):
        return
    cands = [
        r"C:\Program Files\Google\Chrome\Application\chrome.exe",
        r"C:\Program Files (x86)\Google\Chrome\Application\chrome.exe",
        r"C:\Program Files (x86)\Microsoft\Edge\Application\msedge.exe",
        r"C:\Program Files\Microsoft\Edge\Application\msedge.exe",
    ]
    for c in cands:
        if os.path.isfile(c):
            env["PUPPETEER_EXECUTABLE_PATH"] = c
            return


# ---------------------------------------------------------------------
#  npm 包：装到本地目录用 node 直接跑，不靠 npx
#  （npm 11.19 + node 24 在 Windows 上 `npx -y <包>` 必报
#   「'xxx' 不是内部或外部命令」，包本身却是好的）
# ---------------------------------------------------------------------
def _npm_pkg_from_args(args) -> str:
    """从 npx 的参数里认出包名：跳过 -y / --yes 这类选项，取第一个非选项。"""
    for a in (args or []):
        s = str(a).strip()
        if not s or s.startswith("-"):
            continue
        return s
    return ""


def _npm_base_dir() -> str:
    d = os.path.join(_dir(), "npm")
    os.makedirs(d, exist_ok=True)
    return d


def npm_local_entry(pkg: str) -> str:
    """本地目录里这个包的入口 js；没装过返回空串。"""
    pkg = str(pkg or "").strip()
    if not pkg:
        return ""
    pkgdir = os.path.join(_npm_base_dir(), _safe_id(pkg), "node_modules", *pkg.split("/"))
    pj = os.path.join(pkgdir, "package.json")
    if not os.path.isfile(pj):
        return ""
    try:
        with open(pj, encoding="utf-8") as f:
            meta = json.load(f)
    except Exception:                       # noqa: BLE001
        logger.warning("读 npm 包元数据失败：%s", pkg, exc_info=True)
        return ""
    b = meta.get("bin")
    rel = ""
    if isinstance(b, str):
        rel = b
    elif isinstance(b, dict) and b:
        rel = b.get(pkg.split("/")[-1]) or list(b.values())[0]
    if not rel:
        return ""
    p = os.path.normpath(os.path.join(pkgdir, str(rel)))
    return p if os.path.isfile(p) else ""


def _npm_ok_path(pkg: str) -> str:
    """安装成功标记。半装的目录（入口在、依赖缺）不该被当成「已装好」。"""
    return os.path.join(_npm_base_dir(), _safe_id(pkg), ".install_ok")


def _npm_mark_ok(pkg: str) -> None:
    try:
        with open(_npm_ok_path(pkg), "w", encoding="utf-8") as f:
            f.write("%.0f\n" % time.time())
    except Exception:                       # noqa: BLE001
        logger.debug("写安装标记失败：%s", pkg, exc_info=True)


def npm_repair(pkg: str, timeout: int = 300) -> str:
    """删掉安装目录重装一次。

    ★ 2026-11-29 实测：puppeteer 第一次装出「入口 js 在、依赖却缺一半」
      （报 Cannot find package 'semver' / sdk 的 dist/*.js 缺失），
      而 npm_local_entry 只看 package.json 里 bin 指向的文件在不在 ——
      于是永远被判「已装好」，怎么点测试都是同一个错。
      启动失败时调用本函数清掉重装，才能自己爬出这个坑。
    """
    pkg = str(pkg or "").strip()
    if not pkg:
        return ""
    prefix = os.path.join(_npm_base_dir(), _safe_id(pkg))
    try:
        shutil.rmtree(prefix, ignore_errors=True)
    except Exception:                       # noqa: BLE001
        logger.warning("清理 npm 安装目录失败：%s", prefix, exc_info=True)
    return npm_install_local(pkg, timeout=timeout)


def npm_install_local(pkg: str, timeout: int = 600) -> str:
    """把 npm 包装进 data/mcp/npm/<pkg>，返回入口 js（失败返回空串）。

    为什么不直接 npx：实测本机 npm 11.19.1 + node 24.22.1 执行
    `npx -y @modelcontextprotocol/server-memory` 稳定报
    `'mcp-server-memory' 不是内部或外部命令`（退出码 1），
    而 `node <包>/dist/index.js` 能正常握手。所以装到固定目录再用 node 跑，
    顺便避开 npx 缓存被清理、包内数据文件跟着丢的问题。
    """
    pkg = str(pkg or "").strip()
    if not pkg:
        return ""
    entry = npm_local_entry(pkg)
    if entry:
        _npm_mark_ok(pkg)      # 历史目录：装好了但没标记，补上，免得每次启动都重装
        return entry
    npm = shutil.which("npm") or shutil.which("npm.cmd") or ""
    if not npm:
        return ""
    prefix = os.path.join(_npm_base_dir(), _safe_id(pkg))
    try:
        os.makedirs(prefix, exist_ok=True)
        _env = _child_env()
        # puppeteer 的 postinstall 会去下 Chromium：国内常超时，且本机已有 Edge，
        # 直接跳过下载（运行时由 _puppeteer_env 指定 executablePath）。
        if "puppeteer" in pkg.lower():
            _env["PUPPETEER_SKIP_DOWNLOAD"] = "1"
        r = subprocess.run([npm, "install", "--prefix", prefix,
                            "--no-audit", "--no-fund", "--loglevel", "error", pkg],
                           capture_output=True, timeout=timeout, env=_env)
        if r.returncode != 0:
            logger.warning("npm 安装 %s 失败：%s", pkg,
                           (r.stderr or b"").decode("gbk", "replace")[:300])
    except Exception:                       # noqa: BLE001
        logger.warning("npm 安装 %s 异常", pkg, exc_info=True)
    entry = npm_local_entry(pkg)
    if not entry:
        # 半装（npm 报错、或被杀软/超时打断）：残留目录会让下次「看起来已装」，
        # 直接清掉，保证下次还能重装。
        try:
            shutil.rmtree(prefix, ignore_errors=True)
        except Exception:                   # noqa: BLE001
            logger.warning("清理半装目录失败：%s", prefix, exc_info=True)
        return ""
    _npm_mark_ok(pkg)
    return entry


class _StdioClient:
    """一个常驻的 stdio MCP 服务器进程。"""

    def __init__(self, spec: dict):
        self.spec = spec
        self.sid = spec["id"]
        self.proc = None
        self._lock = threading.Lock()
        self._cv = threading.Condition()
        self._resp = {}
        self._next_id = 0
        self._stderr_tail = []
        # stdout 上收到的「非 JSON-RPC」文本（最多留 8 条）。
        # 有些包根本不是 MCP 服务器，而是命令行工具：它会把帮助文本打到 stdout
        # 然后退出，读线程一行 JSON 都解析不出来。不记下来，前端只能看到
        # 「进程还在但没回话，可能是首次下载依赖太慢」—— 完全指错方向。
        self._stdout_junk = []
        self._started_at = 0.0
        self.ready = False
        self.error = ""
        # npx 型插件：启动失败时可能是 npm 半装（入口在、依赖缺），重装一次自愈
        self._npm_pkg = ""
        self._npm_repaired = False

    # ---------------- 进程 ----------------
    def _build_cmd(self) -> list:
        raw = str(self.spec.get("command") or "")
        exe = _resolve_exe(raw)
        if not exe:
            shown = expand_placeholders(raw)
            # 完整路径 vs 命令名：两种失败原因完全不同，提示不能混。
            # 以前一律说「缺 node/python 运行时」，用户装了 KuroCat 也被告知去装 node。
            if os.path.isabs(shown) or re.match(r"^[A-Za-z]:[\\/]", shown):
                raise RuntimeError(
                    "本机没有这个程序：`%s`。它是完整路径而不是命令名，"
                    "说明没装、或装在别的地方。三种处理：① 先装上它再点「测试连接」；"
                    "② 装在别处 → 点「编辑」把命令改成真实路径；"
                    "③ 它本身提供 HTTP 服务 → 把连接方式改成 http 并填地址。"
                    % shown)
            raise RuntimeError(
                "找不到命令 `%s`。stdio 类型的 MCP 服务器需要本机装好对应运行时"
                "（node/npx、python/uvx…）。装好后再点「测试连接」。"
                % (shown or raw))
        args = [expand_placeholders(str(a)) for a in (self.spec.get("args") or [])]
        # 历史配置里指向 pypi 版 mcp-server-sqlite 的，直接换成内置实现
        # （那个包与 mcp 2.x 不兼容，怎么起都跑不起来）。
        exe, args = migrate_builtin_launch(exe, args)
        # `python -m 包名` 只对带 __main__.py 的包有效。已保存的历史配置
        # 存的正是 -m 形式 —— 这里当场换掉，用户点一次「测试连接」就能连上。
        exe, args = fix_py_module_launch(exe, args)
        # npx 起的插件：npm 11 在 Windows 上执行 `npx -y <包>` 会报
        # 「'xxx' 不是内部或外部命令」（实测 memory 插件必现，包本身是好的）。
        # 这里换成「装到本地目录 + node 直跑入口 js」，没装过就当场装一次。
        if os.path.basename(exe).lower().startswith("npx"):
            pkg = _npm_pkg_from_args(args)
            self._npm_pkg = pkg
            entry = npm_local_entry(pkg) if pkg else ""
            if not entry and pkg:
                entry = npm_install_local(pkg, timeout=240)
            if entry:
                node = shutil.which("node") or shutil.which("node.exe") or ""
                if node:
                    rest = args[args.index(pkg) + 1:] if pkg in args else []
                    logger.info("npm 插件 %s 改用 node 直跑：%s", pkg, entry)
                    return [node, entry] + rest
        # .cmd/.bat 必须交给 cmd 执行，否则 Popen 直接 193。
        # 用列表而不是 shell=True：参数不会被 shell 二次解析，避免注入。
        if os.name == "nt" and exe.lower().endswith((".cmd", ".bat")):
            return ["cmd", "/c", exe] + args
        return [exe] + args

    def _try_repair(self) -> bool:
        """启动失败后自愈：npx 型插件重装一次（只试一次，避免死循环）。"""
        if self._npm_repaired or not self._npm_pkg:
            return False
        self._npm_repaired = True
        try:
            logger.warning("MCP 插件 %s 启动失败，清理并重装一次", self._npm_pkg)
            npm_repair(self._npm_pkg, timeout=300)
        except Exception:                           # noqa: BLE001
            logger.warning("重装 %s 失败", self._npm_pkg, exc_info=True)
        return True

    def start(self, timeout: int = 60) -> bool:
        if self.proc and self.proc.poll() is None and self.ready:
            return True
        self.ready = False
        self.error = ""
        # 上一次失败时，_reader 的 finally 会往 _resp 里塞 __closed__。
        # 不清掉的话，新进程明明健康，request() 也会立刻抛「读流已关闭」——
        # 用户点多少次重试都是同一句错，永远连不上。
        with self._cv:
            self._resp.clear()
        self._stdout_junk = []
        try:
            cmd = self._build_cmd()
        except Exception as e:                      # noqa: BLE001
            self.error = str(e)
            return False
        env = _child_env()
        env.setdefault("PYTHONIOENCODING", "utf-8")
        for k, v in (self.spec.get("env") or {}).items():
            env[str(k)] = str(v)
        # 知识图谱记忆默认把 memory.jsonl 写在包目录里，升级/重装会连数据一起丢。
        # 老配置里没有这个变量，这里当场补上（用户不用重新装一遍）。
        _blob = " ".join(str(a) for a in (self.spec.get("args") or []))
        if "server-memory" in _blob and not env.get("MEMORY_FILE_PATH"):
            env["MEMORY_FILE_PATH"] = os.path.join(_dir(), "memory.jsonl")
        # 浏览器自动化：用本机已有的 Edge/Chrome，别指望它自己下 Chromium。
        _puppeteer_env(env, _blob)
        try:
            self.proc = subprocess.Popen(
                cmd,
                stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                stderr=subprocess.PIPE,
                env=env, cwd=_dir(), bufsize=0,
            )
        except Exception as e:                      # noqa: BLE001
            self.error = "启动失败：%s: %s" % (type(e).__name__, e)
            return False
        self._started_at = time.time()
        threading.Thread(target=self._reader, daemon=True).start()
        threading.Thread(target=self._err_reader, daemon=True).start()
        # 握手
        try:
            r = self.request("initialize", {
                "protocolVersion": PROTOCOL_VERSION,
                "capabilities": {},
                "clientInfo": CLIENT_INFO,
            }, timeout=timeout)
            if r.get("error"):
                self.error = "握手失败：%s" % (r["error"].get("message") or r["error"])
                self.stop()
                if self._try_repair():
                    return self.start(timeout=timeout)
                return False
            self._notify("notifications/initialized", {})
            self.ready = True
            return True
        except Exception as e:                      # noqa: BLE001
            self.error = "握手失败：%s%s" % (e, self._stderr_hint())
            self.stop()
            if self._try_repair():
                return self.start(timeout=timeout)
            return False

    def _reader(self):
        try:
            for raw in iter(self.proc.stdout.readline, b""):
                line = raw.decode("utf-8", "replace").strip()
                if not line:
                    continue
                try:
                    msg = json.loads(line)
                except Exception:
                    # 有些服务器会往 stdout 打日志。不能因为一行非 JSON 就崩。
                    # 但要留样：如果一条 JSON-RPC 都没等到、stdout 却打了一堆
                    # 普通文本（比如 `worldmonitor — command-line client …`），
                    # 说明这个包压根不是 MCP 服务器，是命令行工具。
                    if len(self._stdout_junk) < 8:
                        self._stdout_junk.append(line[:200])
                    continue
                rid = msg.get("id")
                if rid is None:
                    continue          # 服务器主动通知，本应用暂不消费
                with self._cv:
                    self._resp[rid] = msg
                    self._cv.notify_all()
        except Exception:
            logger.debug("MCP stdout 读线程退出", exc_info=True)
        finally:
            with self._cv:
                self._resp.setdefault("__closed__", True)
                self._cv.notify_all()

    def _err_reader(self):
        try:
            for raw in iter(self.proc.stderr.readline, b""):
                s = raw.decode("utf-8", "replace").rstrip()
                if s:
                    self._stderr_tail.append(s)
                    del self._stderr_tail[:-40]
        except Exception:
            pass

    def _stderr_hint(self) -> str:
        """把子进程的 stderr 尾巴和退出码拼进错误信息。

        没有它，用户只能看到「读流已关闭」—— 分不清是包没装、命令不存在、
        还是首次下载太慢。而 stderr 里往往明明白白写着 No module named xxx。
        """
        bits = []
        code = None
        try:
            if self.proc:
                code = self.proc.poll()
        except Exception:
            pass
        if code is not None:
            bits.append("进程已退出，退出码 %s" % code)
        tail = [str(s) for s in self._stderr_tail if str(s).strip()][-6:]
        if tail:
            bits.append("stderr: " + " | ".join(tail)[-900:])
        elif self.proc is not None:
            junk = [str(x) for x in (self._stdout_junk or []) if str(x).strip()]
            if junk:
                bits.append("进程还在，但 stdout 上打的是普通文本、不是 JSON-RPC"
                            "（例：%s）—— 这个包很可能不是 MCP 服务器，"
                            "而是命令行工具，stdio 方式永远握不上手"
                            % junk[0][:160])
            else:
                bits.append("进程还在但没回话，可能是首次下载依赖太慢")
        return ("（%s）" % "；".join(bits)) if bits else ""

    def _send(self, obj: dict):
        data = (json.dumps(obj, ensure_ascii=False) + "\n").encode("utf-8")
        self.proc.stdin.write(data)
        self.proc.stdin.flush()

    def _notify(self, method: str, params: dict):
        try:
            self._send({"jsonrpc": "2.0", "method": method, "params": params or {}})
        except Exception:
            logger.debug("MCP 通知发送失败（忽略）", exc_info=True)

    def request(self, method: str, params: dict, timeout: int = 30) -> dict:
        with self._lock:
            if not self.proc or self.proc.poll() is not None:
                raise RuntimeError("MCP 进程已退出")
            self._next_id += 1
            rid = self._next_id
            self._send({"jsonrpc": "2.0", "id": rid, "method": method,
                        "params": params or {}})
            deadline = time.time() + max(1, timeout)
            with self._cv:
                while rid not in self._resp:
                    left = deadline - time.time()
                    if left <= 0:
                        raise TimeoutError("MCP 请求超时：%s（%ss）" % (method, timeout))
                    if self._resp.get("__closed__"):
                        raise RuntimeError("MCP 进程读流已关闭")
                    self._cv.wait(min(0.2, left))
                return self._resp.pop(rid)

    def stop(self):
        self.ready = False
        p = self.proc
        self.proc = None
        if not p:
            return
        try:
            if p.poll() is None:
                p.terminate()
                try:
                    p.wait(timeout=3)
                except Exception:
                    p.kill()
        except Exception:
            logger.debug("MCP 进程结束失败", exc_info=True)

    def alive(self) -> bool:
        return bool(self.proc and self.proc.poll() is None and self.ready)


# =====================================================================
#  http 客户端（streamable-http / sse）
# =====================================================================
def _http_conn_hint(url: str, e: Exception) -> str:
    """把 http 连接层的异常翻成一句能照做的话（尤其 WinError 10061「积极拒绝」）。

    原始报错长这样：<urlopen error [WinError 10061] 由于目标计算机积极拒绝，无法连接。>
    它跟「网络不通」「Key 不对」是两码事：TCP 握手被对端直接回 RST，
    意思是**那个端口上没有程序在监听**。分两种：
      · 本机地址（127.0.0.1 / localhost）→ 某个本地应用提供的 MCP 服务没启动；
      · 外部地址 → 端口没开放 / 被防火墙拒了（或地址写错）。
    """
    try:
        u = urllib.parse.urlparse(str(url or ""))
        host = (u.hostname or "").lower()
        port = u.port or (443 if u.scheme == "https" else 80)
    except Exception:                                # noqa: BLE001
        host, port = "", 0
    where = "%s:%d" % (host, port) if host else (str(url or "") or "该地址")
    win = getattr(e, "winerror", None)
    if win is None:
        win = getattr(getattr(e, "reason", None), "winerror", None)
    txt = str(e)
    local = host in ("127.0.0.1", "localhost", "::1", "0.0.0.0")
    if win == 10061 or "10061" in txt or isinstance(e, ConnectionRefusedError):
        if local:
            return ("连接被拒绝（WinError 10061）：本机 %s 上没有程序在监听。"
                    "这个地址是本地应用提供的 MCP 服务 —— 要先把那个程序打开"
                    "（Ardot 本地 MCP：先装 Ardot 桌面端、并打开一个设计文件，50501 才会起来；"
                    "安装包 docs.ardot.tencent.com/ardot-client/installation.html）；"
                    "如果那个程序已经不用了，这条配置就是残留，删掉它就行。" % where)
        return ("对方拒绝连接（WinError 10061）：%s 端口没开放或被防火墙拒了 —— "
                "先核对地址和端口有没有写错。" % where)
    if win == 10060 or "timed out" in txt.lower():
        return ("连接超时（WinError 10060）：%s 没有响应 —— "
                "多半是本机出不了网（要代理）或对方服务器没开。" % where)
    if win == 11001 or "getaddrinfo" in txt.lower():
        return "域名解析失败：找不到 %s —— 检查网址拼写或网络。" % (host or url)
    return "连接失败：%s" % txt


class _HttpClient:
    def __init__(self, spec: dict):
        self.spec = spec
        self.sid = spec["id"]
        self._lock = threading.Lock()
        self._next_id = 0
        self._session = ""
        self.ready = False
        self.error = ""

    def _headers(self) -> dict:
        h = {"Content-Type": "application/json",
             "Accept": "application/json, text/event-stream"}
        for k, v in (self.spec.get("headers") or {}).items():
            h[str(k)] = str(v)
        if self._session:
            h["Mcp-Session-Id"] = self._session
        return h

    @staticmethod
    def _parse(raw: str, ctype: str, rid) -> dict:
        """响应可能是 JSON，也可能是 SSE（`data: {...}` 每行一条）。"""
        raw = raw or ""
        if "text/event-stream" in (ctype or "") or raw.lstrip().startswith("event:") \
                or "\ndata:" in raw or raw.lstrip().startswith("data:"):
            got = None
            for line in raw.splitlines():
                line = line.strip()
                if not line.startswith("data:"):
                    continue
                try:
                    msg = json.loads(line[5:].strip())
                except Exception:
                    continue
                if rid is None or msg.get("id") == rid:
                    got = msg
            return got or {}
        try:
            return json.loads(raw)
        except Exception:
            return {}

    def _post(self, payload: dict, timeout: int) -> dict:
        url = str(self.spec.get("url") or "")
        if not url:
            raise RuntimeError("http 类型缺少 url")
        data = json.dumps(payload, ensure_ascii=False).encode("utf-8")
        req = urllib.request.Request(url, data=data, headers=self._headers(), method="POST")
        try:
            with urllib.request.urlopen(req, timeout=timeout) as r:
                sid = r.headers.get("Mcp-Session-Id")
                if sid:
                    self._session = sid
                body = r.read().decode("utf-8", "replace")
                return self._parse(body, r.headers.get("Content-Type", ""), payload.get("id"))
        except urllib.error.HTTPError as e:
            body = ""
            try:
                body = e.read().decode("utf-8", "replace")[:300]
            except Exception:
                pass
            raise RuntimeError("HTTP %s：%s" % (e.code, body or e.reason))

    def request(self, method: str, params: dict, timeout: int = 30) -> dict:
        with self._lock:
            self._next_id += 1
            rid = self._next_id
            return self._post({"jsonrpc": "2.0", "id": rid, "method": method,
                               "params": params or {}}, timeout)

    def _notify(self, method: str, params: dict):
        try:
            self._post({"jsonrpc": "2.0", "method": method, "params": params or {}}, 10)
        except Exception:
            logger.debug("MCP http 通知失败（忽略）", exc_info=True)

    def start(self, timeout: int = 60) -> bool:
        self.error = ""
        try:
            r = self.request("initialize", {
                "protocolVersion": PROTOCOL_VERSION,
                "capabilities": {},
                "clientInfo": CLIENT_INFO,
            }, timeout=timeout)
            if r.get("error"):
                self.error = "握手失败：%s" % (r["error"].get("message") or r["error"])
                return False
            self._notify("notifications/initialized", {})
            self.ready = True
            return True
        except Exception as e:                      # noqa: BLE001
            self.error = _http_conn_hint(str(self.spec.get("url") or ""), e)
            return False

    def stop(self):
        self.ready = False

    def alive(self) -> bool:
        return self.ready


# =====================================================================
#  客户端管理
# =====================================================================
def _make_client(spec: dict):
    return _HttpClient(spec) if spec.get("transport") == "http" else _StdioClient(spec)


def _get_client(spec: dict, timeout: int = None):
    sid = spec["id"]
    with _LOCK:
        c = _CLIENTS.get(sid)
        if c is not None and c.alive():
            return c
        if c is not None:
            try:
                c.stop()
            except Exception:
                pass
        c = _make_client(spec)
        _CLIENTS[sid] = c
    if not c.start(timeout=timeout or spec.get("timeout") or 60):
        with _LOCK:
            _CLIENTS.pop(sid, None)
        raise RuntimeError(c.error or "连接 MCP 服务器失败")
    return c


def _drop_client(sid: str):
    with _LOCK:
        c = _CLIENTS.pop(sid, None)
    if c is not None:
        try:
            c.stop()
        except Exception:
            logger.debug("关闭 MCP 客户端失败", exc_info=True)


def stop_all():
    with _LOCK:
        sids = list(_CLIENTS.keys())
    for s in sids:
        _drop_client(s)


# =====================================================================
#  工具发现
# =====================================================================
def _fetch_tools(spec: dict, timeout: int = None) -> list:
    c = _get_client(spec, timeout=timeout)
    tools, cursor, guard = [], None, 0
    while True:
        params = {"cursor": cursor} if cursor else {}
        r = c.request("tools/list", params, timeout=timeout or spec.get("timeout") or 30)
        if r.get("error"):
            raise RuntimeError(r["error"].get("message") or str(r["error"]))
        res = r.get("result") or {}
        for t in (res.get("tools") or []):
            if isinstance(t, dict) and t.get("name"):
                tools.append(t)
        cursor = res.get("nextCursor")
        guard += 1
        if not cursor or guard > 20:      # 分页保护，防止服务器一直回 cursor
            break
    return tools


def list_tools(sid: str, refresh: bool = False, timeout: int = None) -> list:
    """取某服务器的工具列表（带磁盘缓存）。"""
    spec = get_server(sid)
    if not spec:
        raise RuntimeError("没有这个 MCP 服务器：%s" % sid)
    p = _tools_path(sid)
    if not refresh:
        d = _read_json(p, None)
        if isinstance(d, dict) and isinstance(d.get("tools"), list):
            return d["tools"]
    tools = _fetch_tools(spec, timeout=timeout)
    _write_json(p, {"fetched_at": time.time(), "tools": tools})
    invalidate_route()
    return tools


def cached_tools(sid: str) -> list:
    d = _read_json(_tools_path(sid), None)
    if isinstance(d, dict) and isinstance(d.get("tools"), list):
        return d["tools"]
    return []


def all_tools(enabled_only: bool = True) -> list:
    """[(spec, tool)]，只读缓存，不联网。"""
    out = []
    for spec in load_servers():
        if enabled_only and not spec.get("enabled"):
            continue
        for t in cached_tools(spec["id"]):
            out.append((spec, t))
    return out


# =====================================================================
#  名字映射
# =====================================================================
def make_name(sid: str, tool: str) -> str:
    raw = "%s%s__%s" % (TOOL_PREFIX, _safe_id(sid), re.sub(r"[^0-9a-zA-Z_]", "_", str(tool)))
    return raw[:MAX_NAME_LEN]


def _name_map() -> dict:
    """{对外工具名: (server_id, 原始工具名)}。每次重建 —— 工具数量不大，开销可忽略。"""
    m = {}
    for spec, t in all_tools():
        m[make_name(spec["id"], t["name"])] = (spec["id"], t["name"])
    return m


def is_mcp_tool(name: str) -> bool:
    return str(name or "").startswith(TOOL_PREFIX)


def resolve(name: str):
    return _name_map().get(name)


# =====================================================================
#  调用
# =====================================================================
def _content_to_text(result: dict) -> str:
    """把 MCP 的 content 数组拼成给模型看的文本。"""
    parts = []
    for c in (result.get("content") or []):
        if not isinstance(c, dict):
            continue
        typ = str(c.get("type") or "")
        if typ == "text":
            parts.append(str(c.get("text") or ""))
        elif typ == "image":
            parts.append("[图片：MCP 返回了一张图（本应用暂不渲染 MCP 图片）]")
        elif typ == "resource":
            res = c.get("resource") or {}
            txt = res.get("text")
            parts.append(str(txt) if txt else "[资源：%s]" % (res.get("uri") or ""))
        else:
            parts.append(json.dumps(c, ensure_ascii=False)[:500])
    txt = "\n".join(p for p in parts if p).strip()
    if not txt:
        txt = json.dumps(result, ensure_ascii=False)[:1000]
    return txt


def call_tool(sid: str, tool: str, args: dict, timeout: int = None) -> str:
    """真正调用一个 MCP 工具，返回给模型的文本。"""
    spec = get_server(sid)
    if not spec:
        return "[工具执行失败] 没有这个 MCP 服务器：%s" % sid
    if not spec.get("enabled"):
        return "[工具执行失败] MCP 服务器「%s」已停用，请先启用" % spec.get("name")
    tmo = timeout or spec.get("timeout") or 60
    try:
        c = _get_client(spec, timeout=tmo)
        r = c.request("tools/call", {"name": tool, "arguments": args or {}}, timeout=tmo)
    except Exception as e:                          # noqa: BLE001
        # 进程挂了就丢掉，下次自动重连（npx 偶发 OOM 时很常见）
        _drop_client(sid)
        return "[工具执行失败] %s：%s" % (type(e).__name__, e)
    if r.get("error"):
        return "[工具执行失败] %s" % (r["error"].get("message") or r["error"])
    res = r.get("result") or {}
    txt = _content_to_text(res)
    if res.get("isError"):
        return "[工具执行失败] %s" % txt
    if len(txt) > MAX_RESULT_CHARS:
        txt = txt[:MAX_RESULT_CHARS] + "\n…（结果过长，已截断 %d 字）" % (len(txt) - MAX_RESULT_CHARS)
    return txt


def dispatch(name: str, arguments: dict, ui_events: list, context: dict) -> str:
    """tools.dispatch 的 MCP 分支入口。"""
    hit = resolve(name)
    if not hit:
        # 名字对不上（服务器被删了 / 缓存过期）→ 刷一次缓存再试
        for spec in load_servers():
            if not spec.get("enabled"):
                continue
            try:
                list_tools(spec["id"], refresh=True)
            except Exception:
                continue
        hit = resolve(name)
    if not hit:
        return "[工具执行失败] 找不到这个 MCP 工具：%s（服务器可能已被删除或停用）" % name
    sid, tool = hit
    return call_tool(sid, tool, arguments or {})


# =====================================================================
#  向量路由（用户不点名也能命中）
# =====================================================================
def _sig() -> str:
    parts = []
    try:
        parts.append("%.0f" % os.path.getmtime(_servers_path()))
    except Exception:
        parts.append("0")
    for spec in load_servers():
        try:
            parts.append("%s:%.0f" % (spec["id"], os.path.getmtime(_tools_path(spec["id"]))))
        except Exception:
            parts.append("%s:0" % spec["id"])
    try:
        from . import embed as _emb
        parts.append(_emb.signature())
    except Exception:
        parts.append("noemb")
    return "|".join(parts)


def _tool_text(spec: dict, t: dict) -> str:
    """一个工具用于检索的画像文本。名称 + 描述 + 服务器名 + 中文意图词。

    ⚠️ 中文意图词不是锦上添花：MCP 工具的描述基本都是英文，用中文向量模型
    直接比中文提问，分数全挤在 0.4~0.6、排序等于随机（实测过）。
    """
    desc = str(t.get("description") or "").replace("\n", " ")[:400]
    kw = _INTENT_WORDS.get(str(t.get("name") or ""), "")
    return ("%s %s %s %s" % (spec.get("name") or spec["id"],
                             t.get("name") or "", kw, desc)).strip()


def _kw_score(tool_name: str, text: str) -> float:
    """该工具的中文意图词在提问里命中多少分（动作词重、名词轻，带封顶）。

    至少两字才算，避免「找」「存」这类单字误命中。
    """
    sc = 0.0
    for w in _INTENT_WORDS.get(str(tool_name or ""), "").split():
        if len(w) >= 2 and w in text:
            sc += _KW_STRONG if w in _STRONG_WORDS else _KW_WEAK
    return min(sc, _KW_CAP)


def invalidate_route() -> None:
    with _LOCK:
        _ROUTE_CACHE["sig"] = ""
        _ROUTE_CACHE["built"] = False


def _build_route():
    sig = _sig()
    with _LOCK:
        if _ROUTE_CACHE["sig"] == sig and _ROUTE_CACHE.get("built"):
            return _ROUTE_CACHE
    meta, texts = [], []
    for spec, t in all_tools():
        if not spec.get("auto", True):
            continue
        meta.append((spec, t))
        texts.append(_tool_text(spec, t))
    vec = None
    if texts:
        try:
            from . import embed as _emb
            if _emb.available():
                vec = _emb.embed_texts(texts)
        except Exception:
            logger.warning("MCP 工具画像向量化失败（退回全量暴露）", exc_info=True)
            vec = None
    new = {"sig": sig, "vec": vec, "meta": meta, "built": True}
    with _LOCK:
        _ROUTE_CACHE.update(new)
    return _ROUTE_CACHE


def route(text: str, top: int = ROUTE_TOP, floor: float = ROUTE_FLOOR) -> list:
    """按语义挑出与本轮相关的 MCP 工具。

    返回 [{"name": 对外工具名, "sid":..., "tool":..., "score": float}]，按分数降序。
    向量不可用时返回空列表 —— 由调用方决定"全量暴露"还是"不暴露"。
    """
    text = (text or "").strip()
    if not text:
        return []
    C = _build_route()
    if C["vec"] is None or not len(C["meta"]):
        return []
    try:
        from . import embed as _emb
        qv = _emb.embed_texts([text[:600]], is_query=True)
        if qv is None or not len(qv):
            return []
        sim = C["vec"] @ qv[0]
    except Exception:
        logger.warning("MCP 路由查询向量化失败", exc_info=True)
        return []
    scored = []
    for i, (spec, t) in enumerate(C["meta"]):
        s = float(sim[i])
        kw = _kw_score(t.get("name"), text)
        if kw:
            s += kw
        scored.append((s, kw > 0, i))
    # 关键词命中的优先排前面：它们的向量分可能不高，但信号是确定的，
    # 不能被纯向量猜出来的工具挤到 top 之外。
    scored.sort(key=lambda x: (-(1 if x[1] else 0), -x[0]))
    kw_any = any(k for _, k, _ in scored)
    best = scored[0][0] if scored else 0.0
    # ⚠️ 关键区分：**有词表的工具**没命中 = 确定不相关（它的意图词一个都没出现）；
    #    **没词表的工具**（用户自己装的插件，我没写中文词）不能这么判 ——
    #    一刀切会把新插件永远排除，自动调用对它们彻底失效（实测踩过：
    #    假服务器的 echo/add 全部被踢掉，测试直接红）。
    #    对它们只能用向量，且只在「彼此之间」比相对差距，不跟有词表的比。
    _vec_best = max((s for s, kw, i in scored
                     if str(C["meta"][i][1].get("name")) not in _INTENT_WORDS),
                    default=0.0)
    out = []
    for s, kw, i in scored:
        if len(out) >= max(1, top):
            break
        spec, t = C["meta"][i]
        if str(t.get("name")) in _INTENT_WORDS:
            if kw_any:
                if not kw:
                    continue
            elif s < floor or s < best - ROUTE_REL_GAP:
                continue
        else:
            if s < floor or s < _vec_best - ROUTE_REL_GAP:
                continue
        out.append({"name": make_name(spec["id"], t["name"]),
                    "sid": spec["id"], "tool": t["name"],
                    "score": round(min(s, 0.9999), 4)})
    return out


# =====================================================================
#  给 tools.make_schemas 用
# =====================================================================
def _to_schema(spec: dict, t: dict) -> dict:
    params = t.get("inputSchema") or t.get("input_schema") or {}
    if not isinstance(params, dict) or params.get("type") != "object":
        params = {"type": "object", "properties": {}}
    desc = str(t.get("description") or "").strip()
    head = "【MCP·%s】" % (spec.get("name") or spec["id"])
    return {
        "type": "function",
        "function": {
            "name": make_name(spec["id"], t["name"]),
            "description": head + (desc or t["name"]),
            "parameters": params,
        },
    }


def schemas_for_round(text: str = "", limit: int = 8) -> list:
    """本轮要暴露给模型的 MCP 工具 schema。

    策略（有理由的，不是随便定的）：
      · 有 text 且向量可用 → 只给最相关的 limit 个（省钱，且相关性最高）
      · 没有 text / 向量不可用 → 全量，但最多 limit 个（防止上下文爆炸）
      · 一个都没有 → 空
    """
    pairs = all_tools()
    if not pairs:
        return []
    picked = []
    if text:
        hits = route(text, top=limit)
        idx = {(h["sid"], h["tool"]) for h in hits}
        for spec, t in pairs:
            if (spec["id"], t["name"]) in idx:
                picked.append((spec, t))
    if not picked:
        # ⚠️ 这里踩过坑：原来「没命中就按顺序取前 limit 个」当兜底，
        #    结果「今天天气怎么样」也塞给模型 10 个 MCP 工具 —— 无关工具在场，
        #    模型反而容易乱选（把「天气」当成要查记忆）。改成：
        #      · 没有 text（不知道用户要什么）/ 向量不可用 → 全量，保证「至少能用」；
        #      · 有 text 但确实没命中 → 只给 mcp_list_tools，让模型自己查。
        if not text:
            picked = pairs[:limit]
        else:
            try:
                _vec_ok = _build_route().get("vec") is not None
            except Exception:                        # noqa: BLE001
                _vec_ok = False
            if _vec_ok:
                return [_MCP_LIST_SCHEMA]
            picked = pairs[:limit]
    out = [_to_schema(spec, t) for spec, t in picked[:limit]]
    # 附带一个「清单」工具：路由没命中时，模型还能主动查有哪些插件可用。
    # 只占约 120 token，换来"不会因为没命中就完全看不到插件能力"。
    out.append(_MCP_LIST_SCHEMA)
    return out


# =====================================================================
#  从链接导入（把 README 里的 mcpServers 配置抠出来）
# =====================================================================
def gh_raw_candidates(url: str) -> list:
    """把 GitHub 仓库/文件链接换成 raw 地址。

    为什么要换 raw：GitHub 网页里的 README 是**渲染后的 HTML**，
    代码块里的引号会变成 &quot;、还可能插进 <span> 高亮标签，
    直接解析必然失败。raw 拿到的就是原始 Markdown。
    """
    m = re.match(r"https?://github\.com/([^/]+)/([^/]+?)(?:\.git)?"
                 r"(?:/(?:blob|tree)/([^/]+)(/.*)?)?/?$", url or "")
    if not m:
        return []
    owner, repo, branch, path = m.groups()
    if path:
        return ["https://raw.githubusercontent.com/%s/%s/%s%s"
                % (owner, repo, branch or "HEAD", path)]
    out = []
    for br in ([branch] if branch else ["HEAD", "main", "master"]):
        for fn in ("README.md", "readme.md", "README.MD", "Readme.md"):
            out.append("https://raw.githubusercontent.com/%s/%s/%s/%s"
                       % (owner, repo, br, fn))
    return out


def extract_mcp_servers(text: str) -> list:
    """从 README 正文里抠出 mcpServers 配置。

    ⚠️ **只提取、不编造**：抠不到就返回空，让用户手动填。
       猜一条命令出来可能执行到完全不相干的东西 —— 这比"没导进来"危险得多。
    """
    import html as _html
    text = _html.unescape(text or "")
    found, seen = [], set()
    dec = json.JSONDecoder()
    for m in re.finditer(r'"mcpServers"', text):
        start = text.rfind("{", 0, m.start())
        if start < 0:
            continue
        try:
            obj, _end = dec.raw_decode(text[start:])
        except Exception:
            obj = None
        servers = (obj or {}).get("mcpServers") if isinstance(obj, dict) else None
        if not isinstance(servers, dict):
            continue
        for name, cfg in servers.items():
            if not isinstance(cfg, dict):
                continue
            key = json.dumps(cfg, sort_keys=True, ensure_ascii=False)
            if key in seen:
                continue
            seen.add(key)
            found.append({"name": str(name), "config": cfg})
    if found:
        return found
    # 兜底：JSON 被 HTML 拆坏了（比如插了 <br>）→ 用正则粗提第一组
    if '"mcpServers"' not in text:
        return []
    seg = text[text.find('"mcpServers"'):][:4000]
    cmd = re.search(r'"command"\s*:\s*"([^"]+)"', seg)
    if not cmd:
        return []
    args = re.search(r'"args"\s*:\s*\[([^\]]*)\]', seg)
    arg_list = re.findall(r'"([^"]*)"', args.group(1)) if args else []
    url_m = re.search(r'"url"\s*:\s*"([^"]+)"', seg)
    cfg = {"command": cmd.group(1), "args": arg_list}
    if url_m:
        cfg["url"] = url_m.group(1)
    return [{"name": "imported", "config": cfg}]


def _normalize_import(g: dict) -> dict:
    c = (g or {}).get("config") or {}
    return {
        "name": str(g.get("name") or "imported"),
        "transport": "http" if (c.get("url") and not c.get("command")) else "stdio",
        "command": str(c.get("command") or ""),
        "args": [str(a) for a in (c.get("args") or [])],
        "url": str(c.get("url") or ""),
        "env": {str(k): str(v) for k, v in (c.get("env") or {}).items()},
    }


def import_from_url(url: str, fetch=None) -> dict:
    """抓页面 → 提取配置。**不落盘**，由用户在前端点确认后才保存。"""
    url = str(url or "").strip()
    if not url.lower().startswith("http"):
        return {"ok": False, "error": "需要一个 http(s) 链接"}
    if fetch is None:
        from . import web_tools as _wt
        def fetch(u):
            return _wt._fetch(u, timeout=20)
    cands = gh_raw_candidates(url) or [url]
    text, errs, used = "", [], url
    for u in cands[:8]:
        try:
            t = fetch(u)
            if t and len(t) > 50:
                text, used = t, u
                break
        except Exception as e:                      # noqa: BLE001
            errs.append("%s: %s" % (u, e))
    if not text:
        return {"ok": False,
                "error": "抓不到页面内容（可能需要登录或被反爬拦了）",
                "tried": errs[:3]}
    got = extract_mcp_servers(text)
    if not got:
        return {"ok": False, "url": used,
                "error": "这个页面里没找到 mcpServers 配置。"
                         "可以照 README 里的命令手动填（命令 + 参数）。"}
    return {"ok": True, "url": used,
            "found": [_normalize_import(g) for g in got[:5]],
            "note": "确认无误再点保存；env 里的密钥请自己核对。"}


_MCP_LIST_SCHEMA = {
    "type": "function",
    "function": {
        "name": "mcp_list_tools",
        "description": (
            "【MCP 插件】列出已配置的 MCP 插件服务器都提供了哪些工具。\n"
            "用户提到某个外部服务（GitHub、数据库、浏览器、文件系统…）而你不确定"
            "有没有对应工具时，先调它查一下；查到后直接用返回的工具名调用。\n"
            "⚠️ 它只**列清单**，不执行任何操作。"
        ),
        "parameters": {
            "type": "object",
            "properties": {
                "server": {"type": "string",
                           "description": "只看某个服务器（id 或名称），留空看全部"},
            },
            "required": [],
        },
    },
}


def list_tools_text(args: dict) -> str:
    """给模型看的「有哪些插件工具」清单。"""
    sid = str((args or {}).get("server") or "").strip()
    specs = [s for s in load_servers() if s.get("enabled")]
    if sid:
        specs = [s for s in specs
                 if s["id"] == sid or s["name"] == sid]
    if not specs:
        return ("当前没有启用的 MCP 插件。用户可以点顶栏「⋯ 更多 → 🔌 MCP」添加。")
    out = []
    for s in specs:
        tools = cached_tools(s["id"])
        if not tools:
            out.append("· %s（id=%s）：还没有工具缓存 —— 让用户在这个服务器上点一次「测试连接」。"
                       % (s["name"], s["id"]))
            continue
        lines = ["· %s（id=%s）共 %d 个工具：" % (s["name"], s["id"], len(tools))]
        for t in tools[:40]:
            d = str(t.get("description") or "").replace("\n", " ")[:80]
            lines.append("    - %s：%s" % (make_name(s["id"], t["name"]), d))
        out.append("\n".join(lines))
    return "\n".join(out)[:6000]


def status() -> dict:
    """给前端面板看的状态。"""
    servers = load_servers()
    out = []
    for s in servers:
        tools = cached_tools(s["id"])
        c = _CLIENTS.get(s["id"])
        out.append({
            "id": s["id"], "name": s["name"], "transport": s["transport"],
            "enabled": s.get("enabled"), "auto": s.get("auto", True),
            "command": s.get("command") or "", "args": s.get("args") or [],
            "url": s.get("url") or "",
            # 已保存的配置里可能是旧链接（slack 等已挪到 servers-archived），
            # 对外输出时按 hub_key 用清单里的最新地址覆盖，否则点了 404。
            "homepage": _hub_homepage(s.get("hub_key"), s.get("homepage") or ""),
            "hub_key": s.get("hub_key") or "",
            "tool_count": len(tools),
            # 命令指向的程序本机不存在（如 README 里抄来的路径、软件没装）——
            # 前端据此标「程序未安装」，比只说「未连接」有用得多。
            "command_missing": bool(
                s.get("transport") == "stdio" and s.get("command")
                and not _resolve_exe(str(s.get("command") or ""))),
            "tools": [t.get("name") for t in tools][:50],
            "connected": bool(c and c.alive()),
        })
    return {"ok": True, "servers": out, "total_tools": sum(x["tool_count"] for x in out)}
