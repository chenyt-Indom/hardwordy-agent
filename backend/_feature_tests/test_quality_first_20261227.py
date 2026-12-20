# -*- coding: utf-8 -*-
"""回归测试：子智能体 MCP 工具 + 质检极严（质量排第一）+ 沙箱步骤「已完成」徽章
（2026-12-27 用户要求）

覆盖：
  · 子智能体拿得到 MCP 工具 schema；tools 白名单不砍 mcp_ 工具；_exec 放行 mcp_
  · 子智能体系统提示写明能调 MCP 工具
  · 质检员提示词极严（紧凑度 / 留白 / score≥8 / 有 issues 即不通过）
  · 质检员带只读工具看产物（qc_tool_schemas / qc_tool_exec）
  · 终检闸门 _qc_final 接进审核循环（监督员通过后还要过终检）
  · office_edit 的 inspect 输出「排版体检」数据
  · 前端沙箱步骤有「已完成」徽章（drawDoneBadge / sbx-donebadge）

用法：py -3 backend/_feature_tests/test_quality_first_20261227.py
"""
import os
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(os.path.dirname(HERE))
if ROOT not in sys.path:
    sys.path.insert(0, ROOT)


def _read(rel):
    with open(os.path.join(ROOT, rel), "r", encoding="utf-8") as f:
        return f.read()


def _p(*a):
    txt = " ".join(str(x) for x in a)
    try:
        print(txt)
    except UnicodeEncodeError:
        print(txt.encode("gbk", "replace").decode("gbk", "replace"))


def check_subagent_mcp_allowed():
    from backend import subagent as sa
    s = _read("backend/subagent.py")
    fake = [{"type": "function", "function": {"name": "web_search"}},
            {"type": "function", "function": {"name": "mcp_github__list_issues"}}]
    out = sa.schemas_for(fake, ["web_search"])
    names = [(x.get("function") or {}).get("name") for x in out]
    assert "mcp_github__list_issues" in names, "白名单把 mcp_ 工具砍掉了"
    assert "web_search" in names
    assert 'not tname.startswith("mcp_")' in s, "_exec 没放行 mcp_"
    assert "MCP 插件工具" in s and "mcp_list_tools" in s


def check_subagent_mcp_schema_actually_present():
    from backend import subagent as sa
    specs = [{"name": "查资料", "role": "研究员",
              "task": "用 GitHub 查仓库的 issue 列表并整理成表格"}]
    sch = sa.sub_tool_schemas(specs)
    names = [(x.get("function") or {}).get("name") or "" for x in sch]
    assert any(n.startswith("mcp_") for n in names), "子智能体没拿到任何 MCP 工具"


def check_qc_prompt_strict():
    from backend import subagent as sa
    s = _read("backend/subagent.py")
    for k in ("紧凑度", "留白", "score≥8", "终检", "先查再判"):
        assert k in s, "质检员提示词缺：" + k
    o1 = sa.qc_strict({"pass": True, "score": 5, "issues": []})
    assert o1["pass"] is False and o1["issues"], "score<8 应判不通过"
    o2 = sa.qc_strict({"pass": True, "score": 9, "issues": [{"problem": "留白过多"}]})
    assert o2["pass"] is False, "有 issues 应判不通过"
    o3 = sa.qc_strict({"pass": True, "score": 9, "issues": []})
    assert o3["pass"] is True


def check_qc_tools():
    from backend import subagent as sa
    names = [(x.get("function") or {}).get("name") for x in sa.qc_tool_schemas()]
    assert "edit_office" in names and "look_at_image" in names, "质检员没有只读工具"
    assert "make_docx" not in names, "质检员不该有生成工具"
    assert "质检员只能用这些只读工具" in sa.qc_tool_exec("make_docx", {})


def check_qc_final_gate():
    s = _read("backend/subagent.py")
    assert "def _qc_final(" in s
    assert "_qcf = _qc_final(rnd)" in s
    assert "质检员终检" in s
    tail = s.split('if rvres.get("pass"):')[1][:600]
    assert "_qc_final(rnd)" in tail, "终检没接在监督员通过之后"


def check_office_layout_hint():
    s = _read("backend/office_edit.py")
    assert "def _docx_layout_hint(" in s and "_docx_layout_hint(doc, paras)" in s
    assert "def _pptx_layout_hint(" in s and "_pptx_layout_hint(prs)" in s
    assert "排版体检" in s and "空段落" in s


def check_frontend_done_badge():
    # ★ 2026-12-20 更新：用户 12-27 改版已去掉「每一步画小勾」（drawDoneBadge / sbx-donebadge 已删），
    #   改成「做完的步骤浅绿底 + 列表末尾完成图标」→ 断言改成跟当前实现一致。
    js = _read("frontend/sandbox.js")
    assert "var stepDone" in js and "var _sdDone" in js
    assert "sbx-sdstep" in js
    assert "sbx-donebadge" not in js


_CHECKS = [
    ("subagent_mcp_allowed", check_subagent_mcp_allowed),
    ("subagent_mcp_schema_actually_present", check_subagent_mcp_schema_actually_present),
    ("qc_prompt_strict", check_qc_prompt_strict),
    ("qc_tools", check_qc_tools),
    ("qc_final_gate", check_qc_final_gate),
    ("office_layout_hint", check_office_layout_hint),
    ("frontend_done_badge", check_frontend_done_badge),
]


def main():
    ok = bad = 0
    for name, fn in _CHECKS:
        try:
            fn()
            ok += 1
            _p("  PASS", name)
        except Exception as e:                              # noqa: BLE001
            bad += 1
            _p("  FAIL", name, "→", "%s: %s" % (type(e).__name__, e))
    _p("通过 %d / 失败 %d" % (ok, bad))
    return 0 if not bad else 1


if __name__ == "__main__":
    sys.exit(main())
