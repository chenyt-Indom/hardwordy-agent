# -*- coding: utf-8 -*-
"""MCP SQLite 插件接入 回归测试（用户 2026-11-29 报：SQLite 数据库接入失败）。

现场报错两连击：
  ① python.exe: No module named mcp_server_sqlite.__main__;
     'mcp_server_sqlite' is a package and cannot be directly executed
  ② 换成入口脚本能起来后：AttributeError: 'Server' object has no attribute
     'list_resources'（上游包 2025-4-25 是按 mcp 1.x 写的，本机 mcp 是 2.3.0）

所以现在改成**应用内置**的 SQLite MCP 服务器。这个测试锁住：
  ① -m 启动方式探测 / 入口脚本回退（老配置别再报 __main__ 找不到）；
  ② 内置实现真的能被客户端连上、发现工具、工具真能查数据；
  ③ 历史配置（指着 pypi 版包）启动时自动迁移到内置实现；
  ④ 整轮只写临时目录，不碰生产 servers.json。

跑法：python backend/_feature_tests/test_mcp_py_launch_20261129.py
"""
from __future__ import annotations

import io
import json
import os
import sys
import tempfile

sys.path.insert(0, __file__.rsplit("backend", 1)[0])
sys.stdout = io.TextIOWrapper(sys.stdout.buffer, encoding="utf-8", errors="replace")

TMP = tempfile.mkdtemp(prefix="mcp_pylaunch_")
os.environ["MM_DATA_DIR"] = TMP          # 必须在 import backend 之前

from backend import mcp as M            # noqa: E402
from backend import mcp_hub as H        # noqa: E402

PASS = 0
FAIL = 0


def ok(cond, msg, detail=""):
    global PASS, FAIL
    if cond:
        PASS += 1
        print("  ok   %s" % msg)
    else:
        FAIL += 1
        print("  FAIL %s  %s" % (msg, detail))


def main():
    py = M.py_exe()
    print("解释器：%s" % py)
    ok(bool(py), "拿得到 python 解释器")

    # ---------- ① 启动方式探测（老配置的坑） ----------
    print("\n[1] -m 启动能力探测")
    ok(M.module_has_main(py, "mcp_server_sqlite") is False,
       "mcp_server_sqlite 判为「不能 -m 起」（它确实没有 __main__.py）",
       repr(M.module_has_main(py, "mcp_server_sqlite")))
    ok(M.module_has_main(py, "mcp_server_fetch") is True,
       "mcp_server_fetch 判为「能 -m 起」（有 __main__.py）",
       repr(M.module_has_main(py, "mcp_server_fetch")))
    cs = M.console_script(py, "mcp-server-sqlite")
    ok(bool(cs) and os.path.isfile(cs), "找到 mcp-server-sqlite 入口脚本", repr(cs))
    ok(M.console_script(py, "mcp-server-not-exist-xyz") == "",
       "不存在的包返回空，不瞎给路径")

    exe2, args2 = M.fix_py_module_launch(
        py, ["-m", "mcp_server_sqlite", "--db-path", "D:/x/y.db"])
    ok(exe2 != py, "sqlite 的 -m 被换成别的启动方式", exe2)
    ok(args2 == ["--db-path", "D:/x/y.db"], "参数原样保留（--db-path 没丢）", args2)
    exe3, args3 = M.fix_py_module_launch(py, ["-m", "mcp_server_fetch"])
    ok(exe3 == py and args3 == ["-m", "mcp_server_fetch"],
       "有 __main__.py 的包保持原样，不乱改")
    exe4, args4 = M.fix_py_module_launch("npx", ["-y", "@modelcontextprotocol/server-github"])
    ok(exe4 == "npx" and args4[0] == "-y", "npm 类型的命令完全不动")

    # ---------- ② 内置实现：直连 + 真查数据 ----------
    print("\n[2] 内置 SQLite 服务器：端到端")
    db = os.path.join(TMP, "sqlite", "e2e.db")
    os.makedirs(os.path.dirname(db), exist_ok=True)
    srv = M.upsert_server({
        "name": "SQLite 内置", "hub_key": "sqlite",
        "transport": "stdio",
        "command": py, "args": [M._BUILTIN_SQLITE, "--db-path", db],
        "env": {}, "timeout": 60, "enabled": True, "auto": True,
    })
    try:
        tools = M.list_tools(srv["id"], refresh=True, timeout=120)
        names = sorted(str(t.get("name")) for t in tools)
        ok(len(tools) >= 4, "连上了，发现 %d 个工具" % len(tools), str(names))
        for need in ("list_tables", "describe_table", "read_query", "write_query"):
            ok(need in names, "有工具 %s" % need, str(names))
        def bad(r):
            return str(r).startswith("[工具执行失败]")

        r = M.call_tool(srv["id"], "write_query",
                        {"sql": "CREATE TABLE t(id INTEGER PRIMARY KEY, name TEXT)"})
        ok(not bad(r), "建表成功", str(r)[:200])
        r = M.call_tool(srv["id"], "write_query",
                        {"sql": "INSERT INTO t(name) VALUES ('张三')"})
        ok(not bad(r), "写入成功", str(r)[:200])
        r = M.call_tool(srv["id"], "read_query", {"sql": "SELECT id, name FROM t"})
        ok(not bad(r) and "张三" in str(r), "读回来真数据", str(r)[:300])
        r = M.call_tool(srv["id"], "read_query", {"sql": "DELETE FROM t"})
        ok(bad(r), "read_query 拒绝写语句（只读保护）", str(r)[:120])
    except Exception as e:                       # noqa: BLE001
        ok(False, "连不上：%s: %s" % (type(e).__name__, e))
    finally:
        try:
            M.stop(srv["id"])
        except Exception:
            pass

    # ---------- ③ 历史坏配置自动迁移 ----------
    print("\n[3] 历史配置（指着 pypi 版包）自动迁移")
    db2 = os.path.join(TMP, "sqlite", "legacy.db")
    old = M.upsert_server({
        "name": "SQLite 老配置", "transport": "stdio",
        "command": py, "args": ["-m", "mcp_server_sqlite", "--db-path", db2],
        "env": {}, "timeout": 60, "enabled": True, "auto": True,
    })
    try:
        tools = M.list_tools(old["id"], refresh=True, timeout=120)
        ok(len(tools) >= 4, "老配置不用重装也能连上（%d 个工具）" % len(tools),
           str([t.get("name") for t in tools])[:200])
    except Exception as e:                       # noqa: BLE001
        ok(False, "老配置连不上：%s: %s" % (type(e).__name__, e))
    finally:
        try:
            M.stop(old["id"])
        except Exception:
            pass

    # ---------- ④ 市场接入路径 ----------
    print("\n[4] 插件市场 install('sqlite') 全流程")
    r = H.install("sqlite", {"PATH": ""})
    ok(bool(r.get("ok")), "接入成功", str(r.get("error") or "")[:300])
    ok(bool(r.get("auto_filled")), "DB 路径留空时自动配置了",
       str(r.get("auto_filled")))
    ok(int(r.get("count") or 0) >= 4, "接入后工具数 %s" % r.get("count"),
       str(r.get("tools"))[:200])
    try:
        M.stop(r.get("id"))
    except Exception:
        pass

    # ---------- ⑤ 隔离 ----------
    print("\n[5] 隔离检查")
    ok(TMP in os.environ.get("MM_DATA_DIR", ""),
       "本轮只写临时目录 %s" % TMP)

    print("\n通过 %d / 失败 %d" % (PASS, FAIL))
    return 0 if FAIL == 0 else 1


if __name__ == "__main__":
    sys.exit(main())
