# -*- coding: utf-8 -*-
"""MCP 市场接入时「DB 文件地址自动配置」的回归测试。

用户 2026-11-29 原话：
    「DB文件地址我不想要手动填啊，接入时自动配置不好吗」

锁住这些行为：
  ① 留空 → 自动给出 data/mcp/sqlite/<key>.db 并**真的建出文件**；
  ② 自动值确实被填进启动参数（--db-path 后面）；
  ③ 用户手填的路径优先，不会被自动值覆盖；
  ④ 市场列表预览（create=False）只算路径、**不建文件**；
  ⑤ 其它插件的必填项没有被放宽（缺 token 仍然报错）；
  ⑥ 插件 key 里的非法字符不会拼进文件名。

⚠️ 全部在临时 MM_DATA_DIR 里跑，不碰生产 data/ 目录。
跑法：python backend/_feature_tests/test_mcp_sqlite_autodb_20261129.py
"""
from __future__ import annotations

import io
import os
import shutil
import sys
import tempfile

sys.path.insert(0, __file__.rsplit("backend", 1)[0])
sys.stdout = io.TextIOWrapper(sys.stdout.buffer, encoding="utf-8", errors="replace")

TMP = tempfile.mkdtemp(prefix="mcp_autodb_")
os.environ["MM_DATA_DIR"] = TMP          # config.data_root() 每次调用都读它

from backend import mcp_hub as H  # noqa: E402

PASS = 0
FAIL = 0


def ok(cond, msg):
    global PASS, FAIL
    if cond:
        PASS += 1
        print("  ok   %s" % msg)
    else:
        FAIL += 1
        print("  FAIL %s" % msg)


def item(key):
    return H._resolve_item(key)


try:
    sql = item("sqlite")
    ok(bool(sql), "清单里能解析到 sqlite 条目")
    need = (sql.get("need") or [{}])[0]
    ok(need.get("auto") == "sqlite_db", "need 声明了 auto=sqlite_db（%s）" % need.get("auto"))

    print("")
    print("[1] 留空 → 自动配置并建文件")
    auto_used = {}
    args = H._fill_args(sql, {}, auto_used)
    ok(args[:2] == ["mcp-server-sqlite", "--db-path"], "启动参数结构正确（%s）" % args[:2])
    p = args[2]
    print("       自动路径：%s" % p)
    ok(p.startswith(TMP), "落在临时数据目录里（不污染生产）")
    ok(p.lower().endswith(".db"), "是 .db 文件")
    ok(os.path.exists(p), "文件真的建出来了")
    ok(os.path.getsize(p) == 0, "是 0 字节合法空库（%d 字节）" % os.path.getsize(p))
    ok(auto_used.get("PATH") == p, "auto_used 记下了自动值（前端要显示）")

    print("")
    print("[2] 用户手填 → 优先，不覆盖")
    mine = os.path.join(TMP, "my", "own.db")
    auto_used2 = {}
    args2 = H._fill_args(sql, {"PATH": mine}, auto_used2)
    ok(args2[2] == mine, "用的是用户填的路径（%s）" % args2[2])
    ok(not auto_used2, "没有记自动值（没被覆盖）")

    print("")
    print("[3] 市场列表预览 → 只算路径不建文件、不建目录")
    prev = H.auto_value(sql, need, create=False)
    ok(prev == p, "预览路径和安装时一致")
    # 删掉文件和空目录再预览，确认什么都不重建
    os.remove(p)
    _d = os.path.dirname(p)
    try:
        if os.path.isdir(_d) and not os.listdir(_d):
            os.rmdir(_d)
    except OSError:
        pass
    H.auto_value(sql, need, create=False)
    ok(not os.path.exists(p), "预览没建文件（create=False 生效）")
    ok(not os.path.isdir(_d), "预览连空目录都没建")
    # 安装时再建回来
    H._fill_args(sql, {}, {})
    ok(os.path.exists(p), "真正安装时又建回来了")

    print("")
    print("[4] 其它插件的必填项没被放宽")
    # GitHub 的 token 走 env（不是 need），校验点在 install() 里
    r = H.install("github", {})
    ok(r.get("ok") is False, "GitHub 缺 token 装不上（返回失败）")
    ok("GITHUB_PERSONAL_ACCESS_TOKEN" in str(r.get("error")),
       "报错点明缺哪个环境变量（%s）" % str(r.get("error"))[:70])
    # 只有 need 型必填的条目：随便造一个，确认仍然报错
    fake = {"key": "fake", "name": "假插件", "runtime": "npm", "pkg": "x",
            "args": ["-y", "{MUST}"], "need": [{"key": "MUST", "label": "必填项"}]}
    raised = False
    try:
        H._fill_args(fake, {})
    except ValueError as e:
        raised = "必填项" in str(e)
        print("       报错：%s" % e)
    ok(raised, "need 型必填项缺值仍然报「缺少参数」（不误放行）")

    print("")
    print("[5] 插件 key 里的非法字符不进文件名")
    weird = {"key": "sqlite/../a:b*c", "need": [need]}
    v = H.auto_value(weird, need, create=False)
    base = os.path.basename(v)
    ok(all(ch not in base for ch in '/\\:*?"<>|'), "文件名干净（%s）" % base)
    ok(".." not in base, "没有路径穿越（%s）" % base)

    print("")
    print("[6] 未知 auto 类型 → 不报错、当没配")
    ok(H.auto_value({"key": "x"}, {"auto": "nonsense"}, create=False) == "",
       "未知类型返回空串（不会把接入卡死）")

    print("")
    print("[8] 市场列表：sqlite 卡片带 auto_value 预览，且预览不建文件")
    _p = H.auto_value(sql, need, create=False)
    if os.path.exists(_p):
        os.remove(_p)                    # 前面步骤建过，先清掉再看预览会不会重建
    cat = H.catalog("sqlite", include_github=False)
    it = [x for x in (cat.get("items") or []) if x.get("key") == "sqlite"]
    ok(bool(it), "列表里能搜到 sqlite")
    if it:
        nd = (it[0].get("need") or [{}])[0]
        av = nd.get("auto_value") or ""
        ok(av.lower().endswith(".db"), "卡片带 auto_value（%s）" % av)
        ok(av.startswith(TMP), "预览路径也在临时目录")
        ok(not os.path.exists(av), "预览没在磁盘上建文件")

    print("")
    print("[7] 端到端：install() 里自动配置真的进了启动参数")
    # 只替身「装包」和「拉工具列表」两步（都会起外部进程），其余全走真实代码
    from backend import mcp as M
    old_run, old_list = H._run, M.list_tools
    try:
        H._run = lambda *a, **k: (True, "")
        M.list_tools = lambda sid, **k: [{"name": "query", "description": "执行 SQL"}]
        res = H.install("sqlite", {})
        ok(res.get("ok") is True, "install 成功（err=%s）" % res.get("error"))
        ok(str(res.get("auto_filled", {}).get("PATH") or "").endswith(".db"),
           "返回里带 auto_filled.PATH（%s）" % res.get("auto_filled", {}).get("PATH"))
        sv = [s for s in M.load_servers() if s.get("hub_key") == "sqlite"]
        ok(len(sv) == 1, "配置写进临时目录（%d 条）" % len(sv))
        args = (sv[0].get("args") or []) if sv else []
        ok("--db-path" in args, "启动参数里有 --db-path（%s）" % args)
        dbp = args[args.index("--db-path") + 1] if "--db-path" in args else ""
        ok(dbp and dbp == res.get("auto_filled", {}).get("PATH"),
           "参数里的路径 = 自动配置的路径（%s）" % dbp)
        ok(bool(dbp) and os.path.exists(dbp), "库文件确实建好了")
        ok(dbp.startswith(TMP), "全程没碰生产 data/ 目录")
    finally:
        H._run, M.list_tools = old_run, old_list

finally:
    shutil.rmtree(TMP, ignore_errors=True)
    ok(not os.path.exists(TMP), "临时数据目录已清理")
    print("")
    print("%d 项，失败 %d" % (PASS + FAIL, FAIL))
    sys.exit(1 if FAIL else 0)
