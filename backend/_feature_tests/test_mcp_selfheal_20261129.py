"""验证 MCP 两处真实缺陷已修：
1) 旧配置里 pypi 插件的 command 是裸 python（Windows 上命中商店占位符）→ 加载时自愈
2) 中文服务器名生成全下划线 id（工具名 mcp_________xxx）→ 用 hub_key 当 id + 迁移缓存

只做只读检查（缓存改名除外），不启动任何 MCP 子进程。
"""
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__)))))

from backend import mcp as M


def main():
    ok = 0
    fail = 0

    def check(name, cond, extra=""):
        nonlocal ok, fail
        if cond:
            ok += 1
            print("  PASS  %s" % name)
        else:
            fail += 1
            print("  FAIL  %s  %s" % (name, extra))

    exe = M.py_exe()
    print("py_exe() =", exe)
    check("py_exe 非空且不是 WindowsApps", bool(exe) and "windowsapps" not in exe.lower(), exe)

    srv = M.load_servers()
    print("载入 %d 个服务器" % len(srv))
    for s in srv:
        print("  - %s | id=%s | runtime=%s | command=%s"
              % (s.get("name"), s.get("id"), s.get("runtime"), s.get("command")))

    check("服务器数量 > 0", len(srv) > 0)
    for s in srv:
        sid = str(s.get("id") or "")
        check("%s 的 id 有可读字符（不是全下划线）" % s.get("name"),
              bool(sid) and bool(sid.strip("_")), sid)

    # pypi 插件必须用真实解释器
    for s in srv:
        if str(s.get("runtime") or "") == "pypi":
            cmd = str(s.get("command") or "")
            check("%s 用绝对路径解释器" % s.get("name"), os.path.isabs(cmd), cmd)
            check("%s 不指向 WindowsApps" % s.get("name"),
                  "windowsapps" not in cmd.lower(), cmd)

    # 工具名可读性
    name = M.make_name("memory", "add_observations")
    print("make_name(memory, add_observations) =", name)
    check("工具名形如 mcp_memory__add_observations",
          name == "mcp_memory__add_observations", name)
    check("工具名不含连续 3 个下划线", "___" not in name.replace("mcp_", ""), name)

    # 缓存文件应已按新 id 命名
    for s in srv:
        if s.get("hub_key"):
            p = M._tools_path(s["id"])
            check("%s 的缓存路径按新 id 命名（%s）"
                  % (s.get("name"), os.path.basename(p)),
                  os.path.basename(p) == "tools_%s.json" % s["id"], p)

    # 纯中文名兜底：不能返回全下划线
    sid = M._safe_id("知识图谱记忆")
    print("_safe_id('知识图谱记忆') =", sid)
    check("纯中文名兜底 id 可读", bool(sid) and bool(sid.strip("_")), sid)
    check("同名两次结果一致", sid == M._safe_id("知识图谱记忆"))

    print("\n通过 %d / 失败 %d" % (ok, fail))
    return 0 if fail == 0 else 1


if __name__ == "__main__":
    sys.exit(main())
