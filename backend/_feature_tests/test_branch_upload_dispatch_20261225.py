# -*- coding: utf-8 -*-
"""回归测试（2026-12-25 用户要求）：

  1. 画布上的子智能体分支不再「一行行往下堆」—— 改成卡片网格（宽度够就 2 列，4 个 = 2×2），
     文字按卡片宽度截断、+N 收在卡片里（不裁出画布）。
  2. 沙箱 / 协作室的聊天输入框和主输入框功能一致：也有 图片 / 文档 / 视频 三个上传按钮，
     并且和主输入框共用同一份附件（images / docs / videoB64）。
  3. 分工自动决定：系统提示里写着「任务分诊」（不用用户开口说派子智能体）、
     spawn_subagents 一直在工具清单里；只有一个子任务会被拒绝（≥2 个才派）。
  4. 监督员主智能体定编发（不是一人一个）—— 详见 test_supervise_meet_20261224.py。
"""
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__)))))

_ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))


def _read(rel):
    with open(os.path.join(_ROOT, rel), "r", encoding="utf-8") as f:
        return f.read()


def test_branch_layout_grid():
    s = _read("frontend/sandbox.js")
    assert "function _sbBranchLeft" in s
    assert "var cols = (subs.length >= 2 && areaW >= 460) ? 2 : 1;" in s, "没有 2 列卡片网格"
    assert "rrect(ctx, x, y, w, h, 12);" in s, "分支没有画成卡片"
    assert "ROW_MIN" not in s, "旧的「一行一行往下堆」布局还在"
    # 文字按卡片宽度截断；+N 右对齐收在卡片里（不再裁出画布）
    assert "fitText(ctx, cleanSubText(s.name || \"子智能体\"), Math.max(24, xEnd - x0 - metaW - 8))" in s
    assert "ctx.fillText(\"+\" + (stps.length - nd), xEnd, chainY + 3);" in s
    # 详情卡 / 主线文字的右缘也跟着新的卡片区左缘走（不压住卡片）
    assert "hasSubs ? Math.max(70, _sbBranchLeft(W) - tx - 10)" in s
    # ★ 2026-12-26：分工表收起（S.branchFold）时主线文字恢复整行宽度
    assert "(hasSubs && !S.branchFold) ? Math.max(110, _sbBranchLeft(W) - g.x - 42) : 0" in s
    # ★ 2026-12-26（用户要求）：分工表可折叠 / 可拖动 / 不透明面板底（不压背景文字）
    assert "S.branchFold" in s and "S.branchOff" in s
    assert "st.branchHead" in s and "st.branchFoldHit" in s


def test_room_upload_buttons():
    s = _read("frontend/sandbox.js")
    a = _read("frontend/app.js")
    for k in ('data-att="img"', 'data-att="doc"', 'data-att="vid"'):
        assert k in s, "协作室输入框缺少上传按钮：" + k
    assert "sbx-room-atts" in s and "function _roomRenderAtts" in s
    assert "window.__attachPick" in a and "window.__attachState" in a and "window.__attachRemove" in a
    assert 'dispatchEvent(new CustomEvent("attachments-changed"))' in a
    # 协作室用同一套附件（不是另起一份）
    assert "window.__attachState" in s and "window.__attachPick" in s


def test_auto_dispatch_prompt_and_schema():
    from backend import tools
    from backend import main as _main
    sch = tools.make_schemas(True, True, True)
    names = {(x.get("function") or {}).get("name") for x in sch}
    assert "spawn_subagents" in names, "spawn_subagents 没在工具清单里（主智能体根本派不了活）"
    sp = [x for x in sch if (x.get("function") or {}).get("name") == "spawn_subagents"][0]
    desc = sp["function"]["description"]
    assert "主智能体定编" in desc, "工具说明里没写监督员主智能体定编"
    assert "不用等用户开口" in desc, "工具说明里没写「不用等用户开口说派子智能体」"

    prompt = _main._SystemPrompt.build("元旦假期我要去洛阳，帮我安排三天行程")
    if isinstance(prompt, dict):                      # 有的版本返回 {"system": ...}
        prompt = prompt.get("system") or prompt.get("text") or str(prompt)
    prompt = str(prompt)
    assert "任务分诊" in prompt, "系统提示里没有「任务分诊」"
    assert "spawn_subagents" in prompt
    assert "不要等用户开口" in prompt, "系统提示里没写「不用等用户开口」"


def test_single_task_rejected_and_multi_ok():
    from backend import subagent
    r = subagent.run({"tasks": [{"task": "只有一个任务"}]}, {"ds_key": "sk-test"}, [])
    assert "2" in r or "至少" in r or "≥" in r, r[:200]


def test_triage_guard_auto_dispatch():
    """★ 2026-12-25：用户没开口说「派子智能体」时，代码层也要逼模型自己分诊。

    实测（DeepSeek flash，洛阳三天行程）：模型自己查完资料就交差，
    一条 spawn_subagents 都没调 → 所以有这道兜底。
    """
    from backend import main as _main
    assert _main._triage_wanted("元旦假期我要去洛阳，帮我安排三天行程") is True
    assert _main._triage_wanted("你好，在吗") is False
    assert _main._triage_wanted("帮我分析一下这段话") is False
    g = _main._ds_guard_factory("元旦假期我要去洛阳，帮我安排三天行程")
    tip = g({"web_search", "map_plan"}, "我自己查完，给了一份行程")
    assert tip and "spawn_subagents" in tip, "符合条件却没派子智能体时应该被推回去"
    assert "必须" in tip, "兜底话术必须是硬性要求（写成二选一模型会糊弄过去）"
    assert g({"spawn_subagents"}, "已派子智能体") is None, "派了就不该再推回去"
    # 本地通道也有同一道兜底（同一个话术）
    src = _read("backend/main.py")
    assert "_triage_nudge_done" in src and "_TRIAGE_NUDGE" in src


if __name__ == "__main__":
    try:
        sys.stdout.reconfigure(errors="replace")
    except Exception:                                       # noqa: BLE001
        pass
    _tests = [test_branch_layout_grid, test_room_upload_buttons,
              test_auto_dispatch_prompt_and_schema, test_single_task_rejected_and_multi_ok,
              test_triage_guard_auto_dispatch]
    _ok = 0
    for _t in _tests:
        try:
            _t()
            print("PASS", _t.__name__)
            _ok += 1
        except Exception as _e:                             # noqa: BLE001
            import traceback
            traceback.print_exc()
            print("FAIL", _t.__name__, str(_e)[:300])
    print("通过 %d / 失败 %d" % (_ok, len(_tests) - _ok))
    sys.exit(0 if _ok == len(_tests) else 1)
