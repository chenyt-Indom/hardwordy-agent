"""MCP 接入历史回归测试（2026-11-29 用户要求）。

需求原文：
  「还需要有一个接入历史，删除插件时自动保留插件地址，以便后面随时可以接回去，
    历史采用一个列表形式展出，后面有一个重新接入，成功之后需要有反馈，
    历史只保留最新删除的20个，超过20个的历史清掉。」

覆盖：
  1. 删插件时自动留档，且 homepage / command / args 一个不少
  2. 上限 20，超出丢最旧；新的在前
  3. 同一个 id 只留一条，重复删除时刷新时间并置顶
  4. 一键接回后配置与删除前一致，并从历史移除
  5. 找不到的记录要明确报错（不静默成功）
  6. clear_history 能清空

⚠️ 全部用临时目录，不碰生产 mcp/servers.json 与 mcp/history.json。
运行：py -3 backend/_feature_tests/test_mcp_history_20261129.py
"""
import json
import os
import sys
import tempfile

ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
sys.path.insert(0, ROOT)

from backend import mcp as M  # noqa: E402

PASS = []
FAIL = []


try:                                    # 这台机器控制台是 GBK，避免 emoji 崩掉
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")
except Exception:                       # noqa: BLE001
    pass


def ck(name, cond, extra=""):
    (PASS if cond else FAIL).append(name)
    print(("  ok   " if cond else "  FAIL ") + name
          + (("  <- " + str(extra)) if (extra and not cond) else ""))


def fresh():
    """每个用例一套干净临时文件，并打桩掉会碰生产环境的部分。"""
    tmp = tempfile.mkdtemp(prefix="mcphist_")
    M._history_path = lambda: os.path.join(tmp, "history.json")
    M._servers_path = lambda: os.path.join(tmp, "servers.json")
    M._tools_path = lambda sid: os.path.join(tmp, "tools_%s.json" % sid)
    M._drop_client = lambda sid: None
    M.invalidate_route = lambda: None
    M.save_servers([])
    M.save_history([])
    return tmp


def main():
    print("== 1. 删除时自动留档，配置完整 ==")
    fresh()
    M.save_servers([
        {"id": "fetch", "name": "网页抓取", "transport": "stdio", "command": "python",
         "args": ["-m", "mcp_server_fetch"], "hub_key": "fetch", "runtime": "pypi",
         "homepage": "https://github.com/modelcontextprotocol/servers/tree/main/src/fetch"},
        {"id": "time", "name": "时间与时区", "transport": "stdio", "command": "python"},
    ])
    M.delete_server("fetch")
    ck("删掉的插件从已接入里消失", [s["id"] for s in M.load_servers()] == ["time"])
    h = M.load_history()
    ck("历史里出现这条", len(h) == 1 and h[0]["id"] == "fetch")
    ck("保留了 GitHub 地址", h[0]["homepage"].endswith("/fetch"), h[0].get("homepage"))
    ck("保留了启动参数", h[0]["args"] == ["-m", "mcp_server_fetch"], h[0].get("args"))
    ck("带了删除时间", bool(h[0].get("deleted_at")))

    print("== 2. 上限 20 条，新的在前 ==")
    fresh()
    for i in range(25):
        M.push_history({"id": "s%d" % i, "name": "插件%d" % i,
                        "homepage": "https://github.com/x/s%d" % i})
    h = M.load_history()
    ck("只留 20 条", len(h) == 20, len(h))
    ck("最新一条在最前", h[0]["id"] == "s24", h[0]["id"])
    ck("最旧的 5 条被清掉", h[-1]["id"] == "s5", h[-1]["id"])
    ck("s0~s4 已不存在", not any(x["id"] in ("s0", "s1", "s2", "s3", "s4") for x in h))

    print("== 3. 同 id 去重且置顶 ==")
    M.push_history({"id": "s10", "name": "插件10-新", "homepage": "https://github.com/x/s10"})
    h = M.load_history()
    ck("同一个 id 只留一条", sum(1 for x in h if x["id"] == "s10") == 1)
    ck("重复删除后置顶", h[0]["id"] == "s10", h[0]["id"])
    ck("名称用最新那次", h[0]["name"] == "插件10-新", h[0]["name"])

    print("== 4. 一键接回 ==")
    fresh()
    M.save_servers([{"id": "sqlite", "name": "SQLite 数据库", "transport": "stdio",
                     "command": "python", "args": ["--db-path", "D:/x.db"],
                     "homepage": "https://github.com/modelcontextprotocol/servers/tree/main/src/sqlite"}])
    M.delete_server("sqlite")
    back = M.restore_from_history("sqlite")
    ck("返回接回后的配置", back["id"] == "sqlite")
    cur = [s for s in M.load_servers() if s["id"] == "sqlite"]
    ck("真的回到已接入列表", len(cur) == 1)
    ck("地址还在", cur[0].get("homepage", "").endswith("/sqlite"), cur[0].get("homepage"))
    ck("参数没丢", cur[0].get("args") == ["--db-path", "D:/x.db"], cur[0].get("args"))
    ck("接回后默认启用", cur[0].get("enabled") is True)
    ck("接回后从历史移除", len(M.load_history()) == 0)

    print("== 5. 找不到的记录要报错 ==")
    try:
        M.restore_from_history("nope")
        ck("找不到时抛 ValueError", False)
    except ValueError as e:
        ck("找不到时抛 ValueError", "历史里没有" in str(e), e)
    try:
        M.restore_from_history("")
        ck("空 id 抛 ValueError", False)
    except ValueError:
        ck("空 id 抛 ValueError", True)

    print("== 6. 清空历史 ==")
    fresh()
    for i in range(3):
        M.push_history({"id": "c%d" % i, "name": "c%d" % i})
    ck("清空前有 3 条", len(M.load_history()) == 3)
    n = M.clear_history()
    ck("clear_history 返回清掉的条数", n == 3, n)
    ck("清空后为空", M.load_history() == [])

    print("\n通过 %d / 失败 %d" % (len(PASS), len(FAIL)))
    if FAIL:
        print("失败项：" + "、".join(FAIL))
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
