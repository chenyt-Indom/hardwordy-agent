# -*- coding: utf-8 -*-
"""GitHub 自动浏览回归测试（2026-11-29 用户要求）

用户原话：
  「我是希望我在平常和 AI 对话时 AI 能够自动识别并自动决定是否使用浏览功能，
    而不用用户手动或主动操作，AI 根据用户意图自主规划是否自动使用该功能。
    然后需要确保召回率稳定。」

验四件事：
  1. 意图判定：该命中的命中（召回），不该命中的不命中（精确）
  2. lean / office 轮次把工具砍掉了，命中意图时能补回来（稳定性）
  3. 工具描述里有"直接调用、不要问用户"的硬要求
  4. 系统提示里有自动浏览规则，main.py 里有兜底代码
"""
import os
import sys

ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
if ROOT not in sys.path:
    sys.path.insert(0, ROOT)

from backend import tools  # noqa: E402

_ok = 0
_fail = 0


def check(name, cond):
    global _ok, _fail
    if cond:
        _ok += 1
        print("  PASS", name)
    else:
        _fail += 1
        print("  FAIL", name)


# ---------------------------------------------------------------- 1. 召回（正例）
POS = [
    "看看我 GitHub 上那个仓库",
    "我的仓库里最近提交了什么",
    "那个 repo 的文件树给我看看",
    "读一下 README 里写了什么",
    "这个项目有哪些 issue",
    "看看有没有新的 pull request",
    "最新 release 是哪个版本",
    "这个仓库有哪些分支",
    "帮我搜一下这段代码",
    "拉一下最新代码",
    "clone 这个仓库到本地",
    "我那个开源项目 star 多少了",
    "远程仓库地址是啥",
    "把远端代码拉下来",
]
print("[1] 该命中（召回）")
for s in POS:
    check("命中: " + s, tools.wants_github_browse(s))

# ---------------------------------------------------------------- 2. 精确（负例）
NEG = [
    "你好",
    "今天天气怎么样",
    "帮我写篇作文",
    "把这段英文翻译一下",
    "这段代码报错怎么修",
    "做一份 PPT",
    "算一下 12*8",
    "附近有什么好吃的",
    "画一只猫",
]
print("[2] 不该命中（精确）")
for s in NEG:
    check("不命中: " + s, not tools.wants_github_browse(s))

# ---------------------------------------------------------------- 3. lean 轮兜底
print("[3] lean / office 轮次的兜底")
lean = tools.make_schemas(web_enabled=True, kb_enabled=True, code_exec=True, lean=True)
lean_names = {x.get("function", {}).get("name") for x in lean}
check("lean 轮默认把 github_browse 砍掉了（前提成立）", "github_browse" not in lean_names)

# 复刻 main.py 里那段兜底逻辑
picked = list(lean)
if tools.wants_github_browse("看看我 GitHub 上那个仓库"):
    if "github_browse" not in {x.get("function", {}).get("name") for x in picked}:
        picked.append(tools.github_browse_schema())
check("命中意图后补入 github_browse",
      "github_browse" in {x.get("function", {}).get("name") for x in picked})
check("补入的 schema 结构完整",
      tools.github_browse_schema().get("function", {}).get("name") == "github_browse")

# ---------------------------------------------------------------- 4. 描述与提示
print("[4] 工具描述 / 系统提示")
desc = tools.github_browse_schema()["function"]["description"]
check("描述要求「直接调用本工具」", "直接调用本工具" in desc)
check("描述明确不许说「我打不开 GitHub」", "打不开 GitHub" in desc)

main_src = open(os.path.join(ROOT, "backend", "main.py"), encoding="utf-8").read()
check("系统提示含「GitHub 浏览自动执行」", "GitHub 浏览自动执行" in main_src)
check("系统提示说明只有 push 要确认", "只有 github_push" in main_src)
check("main.py 有兜底补入逻辑", "命中 GitHub 意图" in main_src)

# ---------------------------------------------------------------- 5. 空输入
print("[5] 边界")
check("空字符串不命中", not tools.wants_github_browse(""))
check("None 不命中", not tools.wants_github_browse(None))

print("=" * 46)
print("通过 %d / 失败 %d" % (_ok, _fail))
sys.exit(0 if _fail == 0 else 1)
