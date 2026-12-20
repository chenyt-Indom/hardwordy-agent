# -*- coding: utf-8 -*-
"""真实端到端验证：子智能体协同班组（多来源查证 → 行程规划 → 写 Word → 质量监督员审核）

跑法：python backend/_feature_tests/live_coop_20261220.py
用本机保管的 DeepSeek Key（keyvault），真实联网、真实调用工具。

⚠️ 这是**手工演练**，不参与自动回归（regress: skip）。
它真联网、真派子智能体、跑一次约 6 分钟 —— 2026-12-21 曾被 _load_dynamic() 当断言
自动收进回归，结果每次重启后的自动评分都在沙箱里冒出 4 个「查景点/查交通」员工。
现在 regress.is_feature_assert_file() 对 `live_` 前缀和本标记都会跳过。
"""
import os
import sys
import time

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__)))))

from backend import keyvault, subagent  # noqa: E402

KEY = keyvault.get_key() or ""
if not KEY:
    print("没有可用的 DeepSeek Key，跳过")
    sys.exit(2)

events = []
ctx = {
    "ds_key": KEY,
    "history": [{"role": "user", "content": "帮我做一个广州一日游的 Word 计划，从广州民航职业技术学院花都赤坭校区出发"}],
    "emit_ui": events.append,
    "subagent_board": {},
}

args = {
    "shared": "出发地：广州民航职业技术学院花都赤坭校区；日期：2026-12-20 一日游；1 人；预算中等；当天往返。",
    "review": {"max_rounds": 1,
               "criteria": "行程要有明确时间段、地点、交通方式与耗时；数据要来自真实查询；Word 文件必须真的生成成功"},
    "tasks": [
        {"name": "查景点", "role": "研究员",
         "task": "用 web_search 查 广州塔、花城广场 的门票价格和开放时间（最新信息），给出 3-5 条要点",
         "deliverable": "3-5 条要点，每条含来源", "send_to": ["行程规划"],
         "tools": ["web_search", "web_read"]},
        {"name": "查交通", "role": "路线规划师",
         "task": "用 map_plan 查 从 广州民航职业技术学院花都赤坭校区 到 天河城 的路线：距离、耗时、交通方式",
         "deliverable": "距离/耗时/交通方式 3 项", "send_to": ["行程规划"],
         "tools": ["map_plan"]},
        {"name": "行程规划", "role": "行程规划师",
         "task": "综合同伴的景点与交通结论，排出 08:00-20:00 的分时段一日游行程",
         "deliverable": "分时段行程表（时间/地点/交通/耗时）",
         "depends_on": ["查景点", "查交通"], "send_to": ["写Word"]},
        {"name": "写Word", "role": "撰稿人",
         "task": "把行程规划写成一份 Word 文档（用 make_docx），标题《广州一日游计划》",
         "deliverable": "一个真实生成的 .docx 文件",
         "depends_on": ["行程规划"], "tools": ["make_docx"]},
    ],
}

t0 = time.time()
r = subagent.run(args, ctx, [])
print("=== 总耗时 %.1fs ===" % (time.time() - t0))
_out = os.path.join(os.path.dirname(os.path.abspath(__file__)), "live_coop_out.txt")
with open(_out, "w", encoding="utf-8") as _f:
    _f.write(r)
print("汇总已写入", _out)

subs = [e for e in events if isinstance(e, dict) and e.get("type") == "subagent"]
print("\n=== 事件统计 ===")
print("subagent 事件:", len(subs))
for e in subs:
    if e.get("state") in ("start", "done", "error", "retry"):
        print(" ", e.get("state"), "|", e.get("name"), "|", e.get("role"), "|",
              "deps=%s" % e.get("deps"), "send_to=%s" % e.get("send_to"),
              "|", str(e.get("text") or e.get("answer") or "")[:80])
