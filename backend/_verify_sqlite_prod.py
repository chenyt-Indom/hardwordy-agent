# -*- coding: utf-8 -*-
"""手动冒烟检查：用**生产配置**里那条真实的 SQLite 插件，验证它能不能连上。

和 test_mcp_py_launch_20261129.py 的区别：
  · 那个跑在临时目录、自己造配置，进回归套件；
  · 这个直接用你机器上已经保存的 data/mcp/servers.json，
    排查「界面上那条 SQLite 到底通不通」时手动跑一次。

跑法：python backend/_verify_sqlite_prod.py
输出：配置里的原始命令 → 实际执行的命令 → 工具列表 → list_tables 的真实返回。
不写任何配置，只读 + 启一次进程。
"""
import io
import sys

sys.path.insert(0, r"D:\local-multimodal-src")
sys.stdout = io.TextIOWrapper(sys.stdout.buffer, encoding="utf-8", errors="replace")

from backend import mcp as M  # noqa: E402


def main():
    spec = M.get_server("sqlite")
    if not spec:
        print("生产配置里没有 id=sqlite 的条目，先去 MCP 面板接入一次")
        return 1
    print("配置里的原始命令:", spec.get("command"), spec.get("args"))
    c = M._get_client(spec, timeout=60)
    print("实际执行命令:", c._build_cmd())
    tools = M.list_tools("sqlite", refresh=True, timeout=120)
    print("工具数:", len(tools))
    print("工具名:", sorted(str(t.get("name")) for t in tools))
    print("list_tables 返回:", str(M.call_tool("sqlite", "list_tables", {}))[:300])
    return 0 if len(tools) >= 4 else 1


if __name__ == "__main__":
    sys.exit(main())
