# -*- coding: utf-8 -*-
"""回归：版本回滚不能覆盖 MCP 运行期配置（servers/history/hub_state/memory）。

背景（2026-12-18）：mcp/servers.json 等曾被 git 跟踪 → 点「版本回滚」会把
已删掉的 kurocat 插件（指向本机不存在的 27420）带回来、删除历史被抹掉。
修法：① 这些文件移出版本库 + 进 .gitignore；② version.rollback 前后原样保住。

测试在临时 git 仓库里跑，不碰真实项目。
"""
import json
import os
import subprocess
import sys
import tempfile
import shutil

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(os.path.dirname(HERE))
sys.path.insert(0, ROOT)

from backend import version as V  # noqa: E402

PASS = 0
FAIL = 0


def ok(cond, msg):
    global PASS, FAIL
    if cond:
        PASS += 1
        print("  [PASS] " + msg)
    else:
        FAIL += 1
        print("  [FAIL] " + msg)


def main():
    tmp = tempfile.mkdtemp(prefix="verkeep_")
    orig = V.project_root
    try:
        def git(*a):
            r = subprocess.run(["git", "-C", tmp] + list(a), capture_output=True,
                               text=True, encoding="utf-8", errors="replace")
            if r.returncode != 0:
                raise RuntimeError("git %s -> %s" % (a, r.stderr[:200]))
            return (r.stdout or "").strip()

        git("init")
        git("config", "user.email", "t@t.local")
        git("config", "user.name", "tester")
        os.makedirs(os.path.join(tmp, "mcp"))
        os.makedirs(os.path.join(tmp, "backend"))
        with open(os.path.join(tmp, ".gitignore"), "w", encoding="utf-8") as f:
            f.write("mcp/servers.json\nmcp/history.json\nmcp/hub_state.json\nmcp/memory.jsonl\n")

        sp = os.path.join(tmp, "mcp", "servers.json")
        hp = os.path.join(tmp, "mcp", "history.json")
        ap = os.path.join(tmp, "backend", "a.py")

        # 旧版本：含 kurocat
        old_servers = {"servers": [{"id": "fetch"}, {"id": "kurocat", "url": "http://127.0.0.1:27420/mcp"}]}
        old_hist = {"items": []}
        json.dump(old_servers, open(sp, "w", encoding="utf-8"))
        json.dump(old_hist, open(hp, "w", encoding="utf-8"))
        open(ap, "w", encoding="utf-8").write("x = 1\n")
        git("add", "-A")
        git("commit", "-m", "old: with kurocat")
        old_hash = git("rev-parse", "HEAD")

        # 新版本：kurocat 已删
        new_servers = {"servers": [{"id": "fetch"}]}
        new_hist = {"items": [{"id": "kurocat"}]}
        json.dump(new_servers, open(sp, "w", encoding="utf-8"))
        json.dump(new_hist, open(hp, "w", encoding="utf-8"))
        open(ap, "w", encoding="utf-8").write("x = 2\n")
        git("add", "-A")
        git("commit", "-m", "new: kurocat removed")
        new_hash = git("rev-parse", "HEAD")

        # 模拟运行期文件不在版本库（真实环境里已 git rm --cached）
        # 这里为了验证「即使旧 commit 里还存着，也不覆盖」，保持它们被跟踪的历史不变。

        V.project_root = lambda: tmp

        print("[1] 整轮回滚到含 kurocat 的旧版本")
        r = V.rollback(old_hash)
        ok(bool(r.get("ok")), "rollback ok: %s" % str(r.get("error") or "")[:120])
        cur = json.load(open(sp, encoding="utf-8"))
        ids = [s["id"] for s in cur["servers"]]
        ok("kurocat" not in ids, "servers.json 未被旧版覆盖（ids=%s）" % ids)
        curh = json.load(open(hp, encoding="utf-8"))
        ok([x["id"] for x in curh["items"]] == ["kurocat"], "history.json 保持新版")
        ok(open(ap, encoding="utf-8").read().strip() == "x = 1", "代码文件 a.py 确实回滚到旧版")

        print("[2] 指定文件回滚（只回滚 a.py）")
        open(ap, "w", encoding="utf-8").write("x = 3\n")
        git("add", "-A")
        git("commit", "-m", "x=3")
        r2 = V.rollback(old_hash, files=["backend/a.py"])
        ok(bool(r2.get("ok")), "partial rollback ok: %s" % str(r2.get("error") or "")[:120])
        ok(open(ap, encoding="utf-8").read().strip() == "x = 1", "a.py 回滚成功")
        cur2 = json.load(open(sp, encoding="utf-8"))
        ok("kurocat" not in [s["id"] for s in cur2["servers"]], "servers.json 仍未被覆盖")

        print("\nPASS %d / FAIL %d" % (PASS, FAIL))
    finally:
        V.project_root = orig
        shutil.rmtree(tmp, ignore_errors=True)
    return 0 if FAIL == 0 else 1


if __name__ == "__main__":
    sys.exit(main())
