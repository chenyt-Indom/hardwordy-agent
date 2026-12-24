# -*- coding: utf-8 -*-
"""主控提示员：backend.main 导入自检（只 import + 只读拼一次系统提示，不改任何东西）"""
import importlib
import sys
import traceback

print("python:", sys.version.split()[0])
try:
    m = importlib.import_module("backend.main")
    print("IMPORT OK ->", getattr(m, "__file__", "?"))
except Exception:
    traceback.print_exc()
    print("IMPORT FAILED")
    sys.exit(1)

# 顺带确认主智能体系统提示里新加的两块板段落真的能拼出来（只读，不调 LLM）
try:
    sp = m._SystemPrompt.build("", "", None)
    checks = {
        "two_boards": "两块板",
        "public_board": "公共板",
        "group_board": "组内板",
        "kickoff_meeting": "开工对齐会",
        "wrapup_crosscheck": "收尾交叉核对会",
        "shared_template": "【公共板·全员必读】",
        "write_60_words": "≤60 字结论",
    }
    for k, kw in checks.items():
        print("prompt contains %-18s : %s" % (k, kw in sp))
    print("system prompt length:", len(sp))
except Exception:
    traceback.print_exc()
