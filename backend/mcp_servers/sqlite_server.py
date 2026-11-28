# -*- coding: utf-8 -*-
"""内置 SQLite MCP 服务器 —— 替代 PyPI 上的 mcp-server-sqlite。

## 为什么自己写一个

上游 `mcp-server-sqlite` 最后一版是 2025-4-25，按 **mcp 1.x** 写的
（用 `@server.list_resources()` / `@server.list_tools()` 这些装饰器）。
本机的 `mcp` 已经是 **2.3.0**，这些装饰器被移除，进程一起来就：

    AttributeError: 'Server' object has no attribute 'list_resources'

于是 MCP 客户端只能看到「进程读流已关闭」—— 用户以为没装好，其实是版本不兼容。
（2026-11-29 用户实测踩到：SQLite 插件接入一直失败。）

这个脚本用 mcp 2.x 的 `MCPServer` 重写同样的能力，随应用一起走，
不依赖任何外部包版本，`python <本文件> --db-path xxx.db` 就能起。

## 工具（名字与上游保持一致，习惯不用改）
    list_tables     列出所有表
    describe_table  看某张表的建表语句和列
    read_query      执行 SELECT（只读连接，写语句会被拒）
    write_query     INSERT / UPDATE / DELETE
    create_table    CREATE TABLE / INDEX

跑法（一般不用手敲，由 MCP 面板自动拼）：
    python backend/mcp_servers/sqlite_server.py --db-path D:/x/y.db
"""
from __future__ import annotations

import argparse
import json
import os
import sqlite3
import sys

from mcp.server.mcpserver import MCPServer
from mcp.server.mcpserver.exceptions import ToolError

DB_PATH = ""

_READ_PREFIX = ("select", "with", "pragma", "explain", "values")
_WRITE_PREFIX = ("insert", "update", "delete", "replace", "create", "drop",
                 "alter", "vacuum", "begin", "commit")


def _abs() -> str:
    return os.path.abspath(os.path.expanduser(DB_PATH))


def _connect(readonly: bool = False) -> sqlite3.Connection:
    """每次调用开一条新连接 —— 工具可能被并发调用，共享连接会踩线程限制。"""
    if not DB_PATH:
        raise ToolError("没有配置数据库路径：启动时要带 --db-path <文件>")
    path = _abs()
    d = os.path.dirname(path)
    if d:
        try:
            os.makedirs(d, exist_ok=True)
        except OSError as e:
            raise ToolError("建不了目录 %s：%s" % (d, e))
    if readonly and os.path.exists(path):
        uri = "file:%s?mode=ro" % path.replace("\\", "/").replace("?", "%3f")
        try:
            return sqlite3.connect(uri, uri=True, timeout=10)
        except sqlite3.Error:
            pass                     # 只读打开失败就退回普通连接，下面还会校验语句
    return sqlite3.connect(path, timeout=10)


def _fmt(cur: sqlite3.Cursor) -> str:
    cols = [d[0] for d in (cur.description or [])]
    if not cols:
        return json.dumps({"affected_rows": cur.rowcount}, ensure_ascii=False)
    rows = cur.fetchall()
    return json.dumps({"columns": cols, "count": len(rows),
                       "rows": [list(r) for r in rows]},
                      ensure_ascii=False, default=str)


def _check_sql(sql: str, prefixes) -> str:
    s = str(sql or "").strip().rstrip(";").strip()
    if not s:
        raise ToolError("SQL 是空的")
    head = s.split(None, 1)[0].lower()
    if head not in prefixes:
        raise ToolError("这条语句（%s）不该走这个工具。可用：%s"
                        % (head, " / ".join(prefixes)))
    return s


mcp = MCPServer(
    "sqlite",
    instructions="查询和分析本地 SQLite 数据库：先 list_tables 看有什么表，"
                 "再 describe_table 看结构，然后用 read_query 查数据。",
)


@mcp.tool()
def list_tables() -> str:
    """列出数据库里的所有表名。"""
    con = _connect(readonly=True)
    try:
        cur = con.execute(
            "SELECT name FROM sqlite_master WHERE type IN ('table','view') "
            "AND name NOT LIKE 'sqlite_%' ORDER BY name")
        names = [r[0] for r in cur.fetchall()]
        return json.dumps({"tables": names, "count": len(names)}, ensure_ascii=False)
    finally:
        con.close()


@mcp.tool()
def describe_table(table: str) -> str:
    """看一张表的结构：建表语句 + 每一列的名字/类型/是否可空/主键。

    参数 table：表名（先用 list_tables 拿到）。
    """
    name = str(table or "").strip()
    if not name:
        raise ToolError("table 不能为空")
    con = _connect(readonly=True)
    try:
        row = con.execute(
            "SELECT sql FROM sqlite_master WHERE name = ? AND type IN ('table','view')",
            (name,)).fetchone()
        if not row:
            raise ToolError("没有这张表：%s（先 list_tables 看看有哪些）" % name)
        cols = con.execute("PRAGMA table_info(%s)" % _quote(name)).fetchall()
        return json.dumps({
            "table": name,
            "ddl": row[0],
            "columns": [{"name": c[1], "type": c[2], "notnull": bool(c[3]),
                         "default": c[4], "pk": bool(c[5])} for c in cols],
        }, ensure_ascii=False)
    finally:
        con.close()


def _quote(name: str) -> str:
    return '"%s"' % name.replace('"', '""')


@mcp.tool()
def read_query(sql: str) -> str:
    """执行一条只读查询（SELECT / WITH / PRAGMA / EXPLAIN），返回列名和行数据。

    参数 sql：完整 SQL，例如 SELECT * FROM users LIMIT 20。
    """
    s = _check_sql(sql, _READ_PREFIX)
    con = _connect(readonly=True)
    try:
        return _fmt(con.execute(s))
    except sqlite3.Error as e:
        raise ToolError("SQL 出错：%s" % e)
    finally:
        con.close()


@mcp.tool()
def write_query(sql: str) -> str:
    """执行一条写入语句（INSERT / UPDATE / DELETE / REPLACE），返回影响行数。

    参数 sql：完整 SQL。改数据前建议先用 read_query 确认要动的行。
    """
    s = _check_sql(sql, _WRITE_PREFIX)
    con = _connect()
    try:
        cur = con.execute(s)
        con.commit()
        return _fmt(cur)
    except sqlite3.Error as e:
        con.rollback()
        raise ToolError("SQL 出错：%s" % e)
    finally:
        con.close()


@mcp.tool()
def create_table(sql: str) -> str:
    """建表 / 建索引（CREATE TABLE / CREATE INDEX / CREATE VIEW）。

    参数 sql：完整 DDL，例如 CREATE TABLE t(id INTEGER PRIMARY KEY, name TEXT)。
    """
    s = _check_sql(sql, ("create",))
    con = _connect()
    try:
        con.execute(s)
        con.commit()
        return json.dumps({"ok": True, "ddl": s}, ensure_ascii=False)
    except sqlite3.Error as e:
        con.rollback()
        raise ToolError("DDL 出错：%s" % e)
    finally:
        con.close()


def main() -> int:
    global DB_PATH
    p = argparse.ArgumentParser(description="内置 SQLite MCP 服务器")
    p.add_argument("--db-path", default="", help="SQLite 文件路径（不存在会自动创建）")
    a = p.parse_args()
    DB_PATH = a.db_path or os.path.join(os.getcwd(), "sqlite_mcp_server.db")
    if not os.path.exists(_abs()):
        # 先建一个合法空库，否则只读工具第一次调用会报「打不开」
        _connect().close()
    print("sqlite MCP 就绪：%s" % _abs(), file=sys.stderr, flush=True)
    import asyncio
    asyncio.run(mcp.run_stdio_async())
    return 0


if __name__ == "__main__":
    sys.exit(main())
