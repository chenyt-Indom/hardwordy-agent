# -*- coding: utf-8 -*-
"""MCP 插件市场（mcp_hub）回归测试 —— 全离线，不联网、不装任何东西。

隔离：MM_DATA_DIR 指向临时目录，真实 data/mcp 一个字都不动。
网络层用注入的假 fetch 替代（remote_version / catalog 都支持注入）。

跑法：py -3 backend/_feature_tests/test_mcp_hub_20261129.py
"""
import os
import re
import sys
import tempfile

_HERE = os.path.dirname(os.path.abspath(__file__))
_ROOT = os.path.dirname(os.path.dirname(_HERE))
if _ROOT not in sys.path:
    sys.path.insert(0, _ROOT)

# ⚠️ 必须在 import backend.* 之前设置
os.environ["MM_DATA_DIR"] = tempfile.mkdtemp(prefix="mm_hub_test_")
try:
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")
except Exception:
    pass

from backend import mcp                                    # noqa: E402
from backend import mcp_hub as H                           # noqa: E402

PASS, FAIL = [], []


def ok(name, cond, detail=""):
    (PASS if cond else FAIL).append((name, detail))
    line = ("PASS " if cond else "FAIL ") + name
    if detail and not cond:
        line += " | " + str(detail)
    print(line)


# ---------------------------------------------------------------- 1 清单自检
keys = [c["key"] for c in H.CATALOG]
ok("清单 key 唯一", len(keys) == len(set(keys)), str(len(keys) - len(set(keys))))

bad = []
for c in H.CATALOG:
    # builtin = 随应用自带的内置实现（sqlite 就是这样，见 mcp_hub 清单注释）。
    # 老测试只认 npm/pypi/http，把合法的内置条目误判成结构不全。
    if c.get("runtime") not in ("npm", "pypi", "http", "builtin"):
        bad.append((c["key"], "runtime"))
    if c.get("runtime") == "builtin" and not c.get("builtin_version"):
        bad.append((c["key"], "缺 builtin_version"))
    if c.get("runtime") in ("npm", "pypi") and not c.get("pkg"):
        bad.append((c["key"], "缺 pkg"))
    if not isinstance(c.get("args"), list) or not c["args"]:
        bad.append((c["key"], "args"))
    for nd in (c.get("need") or []):
        if not nd.get("key"):
            bad.append((c["key"], "need 缺 key"))
ok("清单条目结构完整", not bad, str(bad[:5]))

# 关键：参数模板里的占位符必须都在 need 里声明过，
# 否则装的时候会把字面量 {PATH} 原样当参数传给插件
unbound = []
for c in H.CATALOG:
    declared = {nd["key"] for nd in (c.get("need") or [])}
    for a in c.get("args") or []:
        for ph in re.findall(r"\{([A-Z_]+)\}", str(a)):
            if ph not in declared:
                unbound.append((c["key"], ph))
ok("参数占位符都有声明", not unbound, str(unbound[:5]))

# ---------------------------------------------------------------- 2 参数填充
item = H._BY_KEY["filesystem"]
args = H._fill_args(item, {"PATH": "/tmp/x"})
ok("填充参数", args[-1] == "/tmp/x", str(args))

try:
    H._fill_args(item, {})
    ok("缺必填参数要报错", False, "没报错")
except ValueError as e:
    ok("缺必填参数要报错", "PATH" in str(e) or "目录" in str(e), str(e))

ok("无必填参数的条目能装",
   H._fill_args(H._BY_KEY["memory"], {}) ==
   ["-y", "@modelcontextprotocol/server-memory"], "")

# ---------------------------------------------------------------- 3 版本比较
ok("版本 2.4.1 > 2.3.9", H._cmp_ver("2.4.1", "2.3.9") == 1)
ok("版本 2.4.1 == 2.4.1", H._cmp_ver("2.4.1", "2.4.1") == 0)
ok("版本 2025.4.8 > 2025.4.7", H._cmp_ver("2025.4.8", "2025.4.7") == 1)
ok("版本 0.6.2 < 0.7.0", H._cmp_ver("0.6.2", "0.7.0") == -1)

# ---------------------------------------------------------------- 4 查版本（假网络）
def fake_fetch(url):
    if "registry.npmjs.org" in url:
        if "server-filesystem" in url:
            return {"version": "2.4.1"}
        return {"version": "9.9.9"}
    if "pypi.org" in url:
        return {"info": {"version": "3.1.0"}}
    return {}

r = H.remote_version(H._BY_KEY["filesystem"], fetch=fake_fetch)
ok("npm 查版本", r["ok"] and r["version"] == "2.4.1", str(r))

r = H.remote_version(H._BY_KEY["fetch"], fetch=fake_fetch)
ok("pypi 查版本", r["ok"] and r["version"] == "3.1.0", str(r))

def boom(url):
    raise RuntimeError("断网")

r = H.remote_version(H._BY_KEY["memory"], fetch=boom)
ok("断网要报 unknown 而不是最新", (not r["ok"]) and bool(r["error"]), str(r))

# ---------------------------------------------------------------- 5 更新检测
spec = mcp.upsert_server({
    "name": "文件系统", "transport": "stdio",
    "command": "npx",
    "args": ["-y", "@modelcontextprotocol/server-filesystem", "."],
})
ok("装上清单里的插件能被认出来", H._match_item(spec) is not None)

# 没有基线版本 → unknown（不能说"已最新"）
H.save_state({"rejected": [], "installed": {}, "checked_at": 0})
res = H.check_updates(fetch=fake_fetch)
one = [x for x in res["items"] if x["id"] == spec["id"]]
ok("无基线时报 unknown", bool(one) and one[0]["state"] == "unknown", str(one))

# 有基线且远端更新 → newer
H.save_state({"rejected": [], "installed": {"filesystem": {"version": "2.0.0"}},
              "checked_at": 0})
res = H.check_updates(fetch=fake_fetch)
one = [x for x in res["items"] if x["id"] == spec["id"]]
ok("有新版时报 newer", bool(one) and one[0]["state"] == "newer", str(one))
ok("pending 计数正确", res["pending"] == 1, str(res["pending"]))

# 基线就是最新 → latest
H.save_state({"rejected": [], "installed": {"filesystem": {"version": "2.4.1"}},
              "checked_at": 0})
res = H.check_updates(fetch=fake_fetch)
one = [x for x in res["items"] if x["id"] == spec["id"]]
ok("已最新时报 latest", bool(one) and one[0]["state"] == "latest", str(one))

# ---------------------------------------------------------------- 6 更新执行
def fake_runner(cmd, timeout=0, cwd=None):
    fake_runner.called = list(cmd)
    return True, "added 1 package"

H.save_state({"rejected": [], "installed": {"filesystem": {"version": "2.0.0"}},
              "checked_at": 0})
ur = H.update_server(spec["id"], runner=fake_runner, fetch=fake_fetch)
ok("更新执行成功", ur["ok"] and ur["version"] == "2.4.1", str(ur))
ok("更新后记录新版本",
   (H.load_state().get("installed", {}).get("filesystem") or {}).get("version") == "2.4.1")

def fail_runner(cmd, timeout=0, cwd=None):
    return False, "EACCES: permission denied"

ur = H.update_server(spec["id"], runner=fail_runner, fetch=fake_fetch)
ok("更新失败要如实报错", (not ur["ok"]) and "EACCES" in ur["error"], str(ur))

# 清单外的插件不能瞎更新
odd = mcp.upsert_server({"name": "野插件", "command": "node", "args": ["x.js"]})
ur = H.update_server(odd["id"], runner=fake_runner, fetch=fake_fetch)
ok("清单外插件拒绝更新", (not ur["ok"]) and "清单" in ur["error"], str(ur))

# ---------------------------------------------------------------- 7 推荐
# ⚠️ 第 5 步装过一个「文件系统」，不删掉的话它会被当成已装而不推荐，
#    这里测的就不是推荐逻辑了。先清干净。
mcp.delete_server(spec["id"])
H.save_state({"rejected": [], "installed": {}, "checked_at": 0})
recs = H.recommend("帮我读写本机目录里的文件，整理一下", limit=3)
names = [x["name"] for x in recs]
ok("按意图推荐到文件系统", "文件系统" in names, str(names))
ok("推荐项带分数", bool(recs) and recs[0]["score"] > 0, str(recs[:1]))

recs2 = H.recommend("帮我查一下 PostgreSQL 数据库里的表", limit=3)
ok("推荐到 PostgreSQL", any("PostgreSQL" in x["name"] for x in recs2),
   str([x["name"] for x in recs2]))

# 拒绝之后不再推
H.reject("filesystem")
recs3 = H.recommend("帮我读写本机目录里的文件，整理一下", limit=3)
ok("拒绝后不再推荐", "文件系统" not in [x["name"] for x in recs3],
   str([x["name"] for x in recs3]))
H.unreject("filesystem")
recs4 = H.recommend("帮我读写本机目录里的文件，整理一下", limit=3)
ok("撤销拒绝后恢复推荐", "文件系统" in [x["name"] for x in recs4],
   str([x["name"] for x in recs4]))

# 已装的不再推荐：真装一个再验，别空测
H.save_state({"rejected": [], "installed": {}, "checked_at": 0})
again = mcp.upsert_server({
    "name": "文件系统", "transport": "stdio", "command": "npx",
    "args": ["-y", "@modelcontextprotocol/server-filesystem", "."],
})
recs5 = H.recommend("读写本机目录里的文件", limit=5)
ok("已装的插件不出现在推荐里", "文件系统" not in [x["name"] for x in recs5],
   str([x["name"] for x in recs5]))
mcp.delete_server(again["id"])

# ---------------------------------------------------------------- 8 任务进度
jid = H.new_job("install", "测试")
H._step(jid, 40, "下载中")
st = H.job_status(jid)
ok("任务进度可读", st["ok"] and st["job"]["percent"] == 40, str(st))
ok("任务未完成", st["job"]["done"] is False)
H._finish(jid, True, "", {"x": 1})
st = H.job_status(jid)
ok("任务完成后 percent=100", st["job"]["done"] and st["job"]["percent"] == 100)
ok("任务结果可取", (st["job"]["result"] or {}).get("x") == 1)

ok("不存在的任务如实报错", H.job_status("nope")["ok"] is False)

# 任务表不会无限长
for _ in range(H.JOB_KEEP + 10):
    H.new_job("install", "x")
ok("任务表有上限", len(H._JOBS) <= H.JOB_KEEP, str(len(H._JOBS)))

# ---------------------------------------------------------------- 9 市场列表
H.save_state({"rejected": [], "installed": {}, "checked_at": 0})
cat = H.catalog("", include_github=False)
ok("市场返回内置清单", cat["ok"] and len(cat["items"]) >= 10, str(cat["total"]))
ok("市场条目标了安装状态", all("installed" in x for x in cat["items"]))

cat2 = H.catalog("数据库", include_github=False)
names2 = [x["name"] for x in cat2["items"]]
ok("市场关键词过滤", "PostgreSQL" in names2 and "文件系统" not in names2, str(names2))

def gh_fetch(url):
    # ⚠️ 2026-11-29 起市场会过滤「跟查询无关」的仓库（只名字带 mcp 的不算），
    #    所以假数据描述必须真的和「搜索」相关，否则被正确过滤掉。
    return {"items": [
        {"full_name": "acme/mcp-search", "name": "mcp-search",
         "description": "MCP search server for the web", "stargazers_count": 42,
         "html_url": "https://github.com/acme/mcp-search"},
        {"full_name": "acme/mcp-cn", "name": "mcp-cn",
         "description": "一个中文搜索 MCP 服务器", "stargazers_count": 5,
         "html_url": "https://github.com/acme/mcp-cn"},
    ]}

H._SEARCH_CACHE.clear()
cat3 = H.catalog("搜索", include_github=True, fetch=gh_fetch)
keys3 = [x["key"] for x in cat3["github"]]
ok("GitHub 补充结果", "gh:acme/mcp-search" in keys3, str(keys3))
ok("中文描述的仓库不被误杀", "gh:acme/mcp-cn" in keys3, str(keys3))

def gh_boom(url):
    raise RuntimeError("限流")

H._SEARCH_CACHE.clear()          # 不清会命中上一步的缓存，测不到失败路径
cat4 = H.catalog("搜索", include_github=True, fetch=gh_boom)
ok("GitHub 挂了不影响内置清单", cat4["ok"] and cat4["github"] == [],
   str(cat4.get("github")))

# ---------------------------------------------------------------- 10 git 类插件
import shutil as _shutil
import subprocess as _sp

if _shutil.which("git"):
    repo = tempfile.mkdtemp(prefix="mm_git_")

    def _g(*a):
        return _sp.run(["git", "-C", repo] + list(a), capture_output=True,
                       text=True, timeout=30)

    _g("init", "-q")
    _g("config", "user.email", "t@t")
    _g("config", "user.name", "t")
    with open(os.path.join(repo, "a.txt"), "w", encoding="utf-8") as f:
        f.write("1")
    _g("add", ".")
    _g("commit", "-qm", "init")

    # 没有 remote：_git_state 要如实报错，不能崩
    gst = H._git_state(repo)
    ok("git 仓库没 remote 时报错不崩", bool(gst.get("error")), str(gst))

    # update_server 走 git 分支（注入 runner，不真联网）
    calls = []

    def git_runner(cmd, timeout=0, cwd=None):
        calls.append(list(cmd))
        return True, "Already up to date."

    gs = mcp.upsert_server({"name": "git插件", "transport": "stdio",
                            "command": sys.executable, "args": ["-c", "pass"],
                            "repo_path": repo})
    gr = H.update_server(gs["id"], runner=git_runner)
    ok("git 插件能走更新分支", gr["ok"], str(gr))
    ok("git 分支执行的是 git pull",
       bool(calls) and "pull" in calls[0], str(calls[:1]))
    mcp.delete_server(gs["id"])
else:
    ok("本机没有 git，跳过 git 更新测试", True)

print("\n通过 %d / 失败 %d" % (len(PASS), len(FAIL)))
if FAIL:
    print("失败项：")
    for n, d in FAIL:
        print("  -", n, "|", d)
sys.exit(1 if FAIL else 0)
