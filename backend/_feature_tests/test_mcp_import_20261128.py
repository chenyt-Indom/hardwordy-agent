# -*- coding: utf-8 -*-
"""MCP「从链接导入」解析测试 —— 离线为主，末尾加一条真实联网冒烟。

为什么单测这个：导入是唯一"把外部内容变成可执行命令"的入口，
解析错了就会执行到完全不相干的东西。所以宁可多测几种畸形输入。
"""
import os
import sys
import tempfile

_HERE = os.path.dirname(os.path.abspath(__file__))
_ROOT = os.path.dirname(os.path.dirname(_HERE))
if _ROOT not in sys.path:
    sys.path.insert(0, _ROOT)

os.environ["MM_DATA_DIR"] = tempfile.mkdtemp(prefix="mm_mcp_imp_")

from backend import mcp                                  # noqa: E402

PASS, FAIL = [], []


def ok(name, cond, detail=""):
    (PASS if cond else FAIL).append((name, detail))
    line = ("PASS " if cond else "FAIL ") + name
    if detail and not cond:
        line += " | " + str(detail)
    print(line)


# ---- 1 标准 JSON 配置块 ----
MD = """
## 安装

```json
{
  "mcpServers": {
    "github": {
      "command": "npx",
      "args": ["-y", "@modelcontextprotocol/server-github"],
      "env": {"GITHUB_PERSONAL_ACCESS_TOKEN": "xxx"}
    },
    "remote": {
      "url": "https://example.com/mcp"
    }
  }
}
```
"""
got = mcp.extract_mcp_servers(MD)
ok("标准块提取 2 个", len(got) == 2, str(len(got)))
ok("第一个是 github", got and got[0]["name"] == "github", str(got[:1]))

norm = [mcp._normalize_import(g) for g in got]
ok("stdio 配置正确", norm[0]["command"] == "npx" and norm[0]["args"][0] == "-y", str(norm[0]))
ok("env 带过来", norm[0]["env"].get("GITHUB_PERSONAL_ACCESS_TOKEN") == "xxx", str(norm[0]["env"]))
ok("http 配置识别", norm[1]["transport"] == "http" and norm[1]["url"].endswith("/mcp"), str(norm[1]))

# ---- 2 HTML 转义过的（GitHub 网页常见）----
esc = MD.replace('"', "&quot;")
got2 = mcp.extract_mcp_servers(esc)
ok("HTML 实体也能解析", len(got2) == 2, str(len(got2)))

# ---- 3 JSON 被标签拆坏 → 走正则兜底 ----
broken = '<pre>{"mcpServers": {"x": {"command": "uvx", "args": ["mcp-server-fetch"]}}}</pre><br>'
got3 = mcp.extract_mcp_servers(broken)
ok("畸形块兜底提取", len(got3) == 1 and got3[0]["config"]["command"] == "uvx", str(got3))

# ---- 4 没有配置 → 空（绝不能瞎猜）----
ok("没有配置返回空", mcp.extract_mcp_servers("这个 README 什么都没写") == [])
ok("空文本返回空", mcp.extract_mcp_servers("") == [])

# ---- 5 链接转换 ----
c = mcp.gh_raw_candidates("https://github.com/owner/repo")
ok("仓库链接转 raw", any(u.endswith("/HEAD/README.md") for u in c), str(c[:3]))
c2 = mcp.gh_raw_candidates("https://github.com/owner/repo/blob/main/docs/x.md")
ok("文件链接转 raw", c2 and c2[0].endswith("/main/docs/x.md"), str(c2))
ok("非 GitHub 链接不转", mcp.gh_raw_candidates("https://example.com/a") == [])

# ---- 6 import_from_url 用假 fetch（离线）----
def fake_fetch(u):
    if "raw.githubusercontent.com" in u:
        return MD
    raise RuntimeError("404")

r = mcp.import_from_url("https://github.com/owner/repo", fetch=fake_fetch)
ok("离线导入成功", r.get("ok") and len(r.get("found") or []) == 2, str(r)[:200])
ok("导入不落盘", mcp.load_servers() == [], str(mcp.load_servers()))

# ---- 7 抓不到时的错误要可读 ----
def bad_fetch(u):
    raise RuntimeError("connection refused")

r2 = mcp.import_from_url("https://github.com/owner/repo", fetch=bad_fetch)
ok("抓取失败给出原因", (not r2.get("ok")) and "抓不到" in str(r2.get("error")), str(r2)[:160])

# ---- 8 真实联网冒烟（失败只 SKIP，不算 FAIL）----
try:
    rr = mcp.import_from_url("https://github.com/modelcontextprotocol/servers")
    if rr.get("ok"):
        print("REAL 真实仓库解析到 %d 条配置：%s"
              % (len(rr["found"]), [x["name"] for x in rr["found"]]))
    else:
        print("SKIP 真实仓库没解析出配置（可能是 README 结构变了）：", str(rr.get("error"))[:100])
except Exception as e:                                   # noqa: BLE001
    print("SKIP 联网冒烟失败：", str(e)[:120])

print("\n通过 %d / 失败 %d" % (len(PASS), len(FAIL)))
if FAIL:
    for n, d in FAIL:
        print("  FAIL:", n, "|", d)
    sys.exit(1)
