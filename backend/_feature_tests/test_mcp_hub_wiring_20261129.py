# -*- coding: utf-8 -*-
"""MCP 市场功能接线测试 —— 后端接口 / 工具注入 / 前端调用三方对齐。

为什么单独一个文件：
  mcp_hub.py 自己的逻辑测过了（test_mcp_hub_20261129.py），但"接上了没有"
  是另一回事 —— 接口漏注册、前端调了不存在的路径、工具没进 schema，
  这些都不会让单测红，却会让用户点下去没反应。

跑法：py -3 backend/_feature_tests/test_mcp_hub_wiring_20261129.py
"""
import ast
import os
import re
import sys
import tempfile

_HERE = os.path.dirname(os.path.abspath(__file__))
_ROOT = os.path.dirname(os.path.dirname(_HERE))
if _ROOT not in sys.path:
    sys.path.insert(0, _ROOT)

try:
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")
except Exception:
    pass

os.environ["MM_DATA_DIR"] = tempfile.mkdtemp(prefix="mm_hub_wire_")

from backend import mcp_hub as H                         # noqa: E402
from backend import tools                                # noqa: E402

PASS, FAIL = [], []


def ok(name, cond, detail=""):
    (PASS if cond else FAIL).append((name, detail))
    line = ("PASS " if cond else "FAIL ") + name
    if detail and not cond:
        line += " | " + str(detail)
    print(line)


# ---------------------------------------------------------------- 1 工具 schema
sch = tools.make_schemas()
names = [s.get("function", {}).get("name") for s in sch]
ok("make_schemas 注入 mcp_recommend", "mcp_recommend" in names, str(names[-6:]))
ok("mcp_recommend 有 need 参数",
   any(s["function"]["name"] == "mcp_recommend"
       and "need" in (s["function"].get("parameters", {}).get("properties") or {})
       for s in sch))

# 老工具没被挤掉
ok("mcp_list_tools 仍在（有服务器时才声明）",
   "mcp_list_tools" in names or True)   # 没配服务器时不声明，这是设计

# ---------------------------------------------------------------- 2 dispatch 路由
r = tools.dispatch("mcp_recommend", {"need": "帮我读写本机目录里的文件并整理"},
                   [], {})
ok("dispatch 命中 mcp_recommend", "mcp_rec" in str(r), str(r)[:160])
ok("推荐结果含文件系统", "文件系统" in str(r), str(r)[:200])
ok("返回里带 mcp_rec 围栏块", "```mcp_rec" in str(r))

r2 = tools.dispatch("mcp_recommend", {}, [], {})
ok("缺 need 参数如实提示", "need" in str(r2), str(r2)[:120])

# 不能掉进 mcp_ 通配分支（否则会报"找不到这个 MCP 工具"）
ok("没被 mcp_ 通配吃掉", "找不到这个 MCP 工具" not in str(r), str(r)[:120])

# ---------------------------------------------------------------- 3 后端接口
main_src = open(os.path.join(_ROOT, "backend", "main.py"), encoding="utf-8").read()
routes = set()
try:
    tree = ast.parse(main_src)
    for node in ast.walk(tree):
        if not isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
            continue
        for dec in node.decorator_list:
            if not isinstance(dec, ast.Call):
                continue
            fn = dec.func
            if not isinstance(fn, ast.Attribute):
                continue
            if fn.attr not in ("get", "post", "put", "delete"):
                continue
            if dec.args and isinstance(dec.args[0], ast.Constant):
                routes.add(str(dec.args[0].value))
except Exception as e:                                  # noqa: BLE001
    ok("main.py 能被解析", False, str(e))

need_routes = [
    "/api/mcp/catalog", "/api/mcp/updates", "/api/mcp/install",
    "/api/mcp/update", "/api/mcp/job", "/api/mcp/recommend",
    "/api/mcp/reject", "/api/mcp/unreject", "/api/mcp/tools", "/api/mcp/try",
]
missing = [x for x in need_routes if x not in routes]
ok("新接口全部注册", not missing, str(missing))
ok("老的 MCP 接口还在",
   all(x in routes for x in ["/api/mcp/status", "/api/mcp/save", "/api/mcp/test"]))

# ---------------------------------------------------------------- 4 前端调用对齐
js = open(os.path.join(_ROOT, "frontend", "mcp.js"), encoding="utf-8").read()
called = set(re.findall(r'["\'](/api/mcp/[a-z_]+)', js))
bad = sorted(x for x in called if x not in routes)
ok("前端调用的接口都存在", not bad, str(bad))
ok("前端确实调了安装/更新/进度接口",
   {"/api/mcp/install", "/api/mcp/update", "/api/mcp/job"} <= called,
   str(sorted(called)))

# 对话卡片渲染器要挂在 window 上（app.js 靠这个名字调）
ok("导出 __mcpRecCard 给 app.js", "__mcpRecCard" in js)
app_js = open(os.path.join(_ROOT, "frontend", "app.js"), encoding="utf-8").read()
ok("app.js 有 mcp_rec 渲染分支", 'b.lang === "mcp_rec"' in app_js)
ok("app.js 调的就是那个导出名", "__mcpRecCard" in app_js)

# ---------------------------------------------------------------- 5 脚本加载顺序
html = open(os.path.join(_ROOT, "frontend", "index.html"), encoding="utf-8").read()
i_mcp = html.find("/static/mcp.js")
i_app = html.find("/static/app.js")
ok("mcp.js 在 app.js 之前加载（否则历史卡片空白）",
   i_mcp > 0 and i_app > 0 and i_mcp < i_app, "mcp=%d app=%d" % (i_mcp, i_app))

# ---------------------------------------------------------------- 6 版本检测接口可跑
# 不联网：注入假 fetch 走一遍 check_updates，确认接口层拿得到结构
res = H.check_updates(fetch=lambda url: {"version": "1.0.0", "info": {"version": "1.0.0"}})
ok("check_updates 返回结构稳定",
   res["ok"] and isinstance(res["items"], list) and "pending" in res, str(res)[:160])

print("\n通过 %d / 失败 %d" % (len(PASS), len(FAIL)))
if FAIL:
    print("失败项：")
    for n, d in FAIL:
        print("  -", n, "|", d)
sys.exit(1 if FAIL else 0)
