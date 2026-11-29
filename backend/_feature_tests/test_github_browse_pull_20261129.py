"""GitHub 浏览 / 下拉 / 自动建仓 回归测试（2026-11-29 用户要求）。

需求原文：
  「要加自动上传和下拉，还要能够自动浏览或指定浏览 GitHub 上的所有内容」

确认过的口径（用户逐条答过）：
  · 下拉：pull（更新当前项目）+ clone（下载成新项目）都要
  · 上传：远端不存在时自动建**私有**仓库
  · 浏览：文件树 / 读文件 / 搜仓库 / 搜代码 / 分支 / 提交 / 对比 / Issue / PR / Release
  · 上传仍然每次要用户确认
  · 下拉时本地有改动：先 stash，拉完恢复

⚠️ 全程用假 git / 假 API，不联网、不碰真实工作区。
运行：py -3 backend/_feature_tests/test_github_browse_pull_20261129.py
"""
import os
import sys
import tempfile

ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
sys.path.insert(0, ROOT)

from backend import github_hub as gh      # noqa: E402
from backend import tools                 # noqa: E402

PASS = []
FAIL = []


def chk(name, cond, extra=""):
    if cond:
        PASS.append(name)
        print("  PASS  " + name)
    else:
        FAIL.append(name)
        print("  FAIL  " + name + (("  <- " + str(extra)) if extra else ""))


class FakeGit:
    """按调用顺序记账，用来验证「先 stash → 拉 → 再 pop」的顺序。"""

    def __init__(self, dirty=True, fetch_ok=True, merge_ok=True, pop_ok=True):
        self.calls = []
        self.dirty = dirty
        self.fetch_ok = fetch_ok
        self.merge_ok = merge_ok
        self.pop_ok = pop_ok

    def __call__(self, args, cwd, timeout=300):
        self.calls.append(list(args))
        a = args[0] if args else ""
        if a == "status":
            return (0, " M a.txt\n", "") if self.dirty else (0, "", "")
        if a == "remote":
            return (0, "https://github.com/o/r.git", "")
        if a == "fetch":
            return (0, "", "") if self.fetch_ok else (1, "", "network down")
        if a == "merge":
            if len(args) > 1 and args[1] == "--abort":
                return (0, "", "")
            return (0, "Fast-forward", "") if self.merge_ok else (1, "", "CONFLICT")
        if a == "stash":
            if len(args) > 1 and args[1] == "pop":
                return (0, "", "") if self.pop_ok else (1, "", "conflict in a.txt")
            return (0, "Saved working directory", "")
        return (0, "", "")

    def has(self, *prefix):
        return any(c[:len(prefix)] == list(prefix) for c in self.calls)

    def index(self, *prefix):
        for i, c in enumerate(self.calls):
            if c[:len(prefix)] == list(prefix):
                return i
        return -1


def with_env(git, api=None, project_dir=None):
    """临时替换掉所有会碰网络 / 真实工作区的入口。"""
    gh._git = git
    if api is not None:
        gh._api = api
    gh._need_token = lambda: "tk_test"
    gh.default_branch = lambda full: "main"
    if project_dir:
        gh._proj_dir = lambda project="": ("proj", project_dir)


def main():
    real_git = gh._git
    real_api = gh._api
    real_need = gh._need_token
    real_def = gh.default_branch
    real_proj = gh._proj_dir
    tmp = tempfile.mkdtemp(prefix="ghbrowse_")
    try:
        print("\n[1] 工具接线（schema / dispatch / 提示词）")
        try:
            names = [s.get("function", {}).get("name") for s in tools.make_schemas()]
        except Exception as e:                        # noqa: BLE001
            names = []
            print("  （make_schemas 抛异常：%s）" % e)
        chk("schema 里有 github_browse", "github_browse" in names)
        chk("schema 里有 github_pull", "github_pull" in names)
        chk("schema 里仍有 github_push", "github_push" in names)
        try:
            lean = [s.get("function", {}).get("name") for s in tools.make_schemas(lean=True)]
        except Exception:                             # noqa: BLE001
            lean = []
        chk("带图轮精简集里不含这两个（省 token）",
            "github_browse" not in lean and "github_pull" not in lean)

        tsrc = open(os.path.join(ROOT, "backend", "tools.py"), encoding="utf-8",
                    errors="replace").read()
        msrc = open(os.path.join(ROOT, "backend", "main.py"), encoding="utf-8",
                    errors="replace").read()
        chk("dispatch 有 github_browse 路由", 'name == "github_browse"' in tsrc)
        chk("dispatch 有 github_pull 路由", 'name == "github_pull"' in tsrc)
        chk("文本协议提示词也补了 github_browse", '"github_browse"' in msrc)
        chk("文本协议提示词也补了 github_pull", '"github_pull"' in msrc)

        print("\n[2] 仓库名归一化")
        chk("https 地址", gh._full("https://github.com/o/r.git") == "o/r")
        chk("ssh 地址", gh._full("git@github.com:o/r.git") == "o/r")
        chk("owner/repo", gh._full("o/r/") == "o/r")
        chk("空串", gh._full("") == "")

        print("\n[3] 上传地址判定")
        chk("owner/repo 算 GitHub", tools._is_github_repo("o/r") is True)
        chk("github 地址算", tools._is_github_repo("https://github.com/o/r") is True)
        chk("gitee 不算（走原来的本地 git 凭据）",
            tools._is_github_repo("https://gitee.com/o/r.git") is False)
        chk("空串不算", tools._is_github_repo("") is False)

        print("\n[4] 参数不全时明确报错（不静默成功）")
        chk("读文件缺参数", "要仓库名" in gh.read_file("", "")["error"])
        chk("文件树缺参数", "要仓库名" in gh.tree("", "")["error"])
        chk("pull 缺仓库", "没给仓库" in gh.pull_sync("")["error"])
        chk("clone 缺仓库", "没给仓库" in gh.clone_sync("")["error"])
        chk("工具层 pull 缺仓库",
            "没给仓库" in tools._do_github_pull({}))
        chk("工具层 pull 动作非法",
            "只能是 pull 或 clone" in tools._do_github_pull({"action": "x", "repo": "a/b"}))
        chk("工具层 browse 动作非法",
            "不认识的 action" in tools._do_github_browse({"action": "zzz", "repo": "a/b"}))
        chk("工具层 browse 缺 repo",
            "需要 repo" in tools._do_github_browse({"action": "read"}))

        print("\n[5] 下拉：本地有改动 → 先 stash → 拉 → 再恢复")
        d = os.path.join(tmp, "proj1")
        os.makedirs(os.path.join(d, ".git"))
        g = FakeGit(dirty=True)
        with_env(g, project_dir=d)
        r = gh.pull_sync("o/r", "main", "proj1")
        chk("拉取成功", r.get("ok") is True, r)
        i_status = g.index("status", "--porcelain")
        i_stash = g.index("stash", "push")
        i_fetch = g.index("fetch")
        i_merge = g.index("merge", "--no-edit")
        i_pop = g.index("stash", "pop")
        chk("顺序正确：status → stash → fetch → merge → pop",
            -1 not in (i_status, i_stash, i_fetch, i_merge, i_pop) and
            i_status < i_stash < i_fetch < i_merge < i_pop,
            (i_status, i_stash, i_fetch, i_merge, i_pop))
        chk("日志里说明了暂存与恢复",
            any("已暂存" in x for x in r.get("logs") or []) and
            any("已恢复" in x for x in r.get("logs") or []), r.get("logs"))

        print("\n[6] 下拉：合并冲突 → 回滚 + 把本地改动恢复回来")
        g = FakeGit(dirty=True, merge_ok=False)
        with_env(g, project_dir=d)
        r = gh.pull_sync("o/r", "main", "proj1")
        chk("冲突时如实失败", r.get("ok") is False)
        chk("执行了 merge --abort", g.has("merge", "--abort"))
        chk("仍然恢复了本地改动", g.has("stash", "pop"))
        chk("错误里提到冲突", "冲突" in (r.get("error") or ""), r.get("error"))

        print("\n[7] 下拉：取远端失败 → 也要恢复本地改动")
        g = FakeGit(dirty=True, fetch_ok=False)
        with_env(g, project_dir=d)
        r = gh.pull_sync("o/r", "main", "proj1")
        chk("fetch 失败如实报错", r.get("ok") is False)
        chk("fetch 失败也恢复了本地改动", g.has("stash", "pop"))

        print("\n[8] 下拉：工作区干净时不该乱 stash")
        g = FakeGit(dirty=False)
        with_env(g, project_dir=d)
        r = gh.pull_sync("o/r", "main", "proj1")
        chk("干净时成功", r.get("ok") is True)
        chk("干净时没有 stash", not g.has("stash", "push"))

        print("\n[9] 上传：远端不存在 → 自动建私有仓库")
        calls = []

        def fake_api(method, path, token=None, json_body=None, params=None,
                     timeout=30, allow_404=False):
            calls.append((method, path, json_body))
            if method == "GET" and path.startswith("/repos/"):
                return True, None                     # allow_404 的「不存在」语义
            if method == "GET" and path == "/user":
                return True, {"login": "o"}
            if method == "POST" and path == "/user/repos":
                return True, {"full_name": "o/newrepo", "name": "newrepo",
                              "private": True, "html_url": "https://github.com/o/newrepo"}
            return True, {}

        g = FakeGit(dirty=True)
        with_env(g, api=fake_api, project_dir=d)
        r = gh.push_sync("o/newrepo", "main", "init", create=True, private=True)
        chk("推送成功", r.get("ok") is True, r)
        chk("确实建了仓库", r.get("created") is True)
        chk("建的是私有仓库",
            any(c[1] == "/user/repos" and (c[2] or {}).get("private") is True for c in calls))
        chk("日志说明自动建仓",
            any("已自动创建私有仓库" in x for x in r.get("logs") or []))
        chk("推送用的是 token 地址（不写进 .git/config）",
            any(c[0] == "push" and "x-access-token" in c[1] for c in g.calls))

        print("\n[10] 上传：选了不自动建仓 → 明确报错，不乱推")
        g = FakeGit()
        with_env(g, api=fake_api, project_dir=d)
        r = gh.push_sync("o/missing", "main", "x", create=False)
        chk("如实失败", r.get("ok") is False)
        chk("错误里说明原因", "不存在" in (r.get("error") or ""), r.get("error"))
        chk("没有执行 push", not g.has("push"))

        print("\n[11] 克隆：落到工作区并切过去；重名不覆盖")
        from backend import workspace as ws
        real_base = ws.base
        real_set = ws.set_active_project
        try:
            ws.base = lambda: tmp
            ws.set_active_project = lambda n: n
            g = FakeGit()
            with_env(g, project_dir=d)
            r = gh.clone_sync("o/r", name="cloned")
            chk("克隆成功", r.get("ok") is True, r)
            chk("项目名正确", r.get("name") == "cloned")
            os.makedirs(os.path.join(tmp, "cloned"), exist_ok=True)
            open(os.path.join(tmp, "cloned", "a.txt"), "w").write("x")
            r2 = gh.clone_sync("o/r", name="cloned")
            chk("非空同名项目不覆盖", r2.get("ok") is False)
        finally:
            ws.base = real_base
            ws.set_active_project = real_set
    finally:
        gh._git = real_git
        gh._api = real_api
        gh._need_token = real_need
        gh.default_branch = real_def
        gh._proj_dir = real_proj

    print("\n" + "=" * 46)
    print("通过 %d / 失败 %d" % (len(PASS), len(FAIL)))
    if FAIL:
        for f in FAIL:
            print("  FAILED: " + f)
    return 0 if not FAIL else 1


if __name__ == "__main__":
    sys.exit(main())
