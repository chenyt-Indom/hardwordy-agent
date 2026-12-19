# -*- coding: utf-8 -*-
"""回归测试：质检员（2026-12-26 用户要求）

覆盖：
  · 后端有「质检员」系统提示词，明确查 完整性 / 排版 / 颜色 / 布局 / 流畅度 / 图片水印广告
  · 质检员按工作量分组（1~3 名，质检员 / 质检员·N组）
  · 产出类工具一完成、子智能体一交差 就触发质检（_qc_spawn）
  · spawn_subagents 工具描述里写明了「质检员」的职责
  · 联网搜图排掉素材图库站（水印 / 广告）
  · 前端分工表（分支树）可折叠 / 可拖动 / 不透明面板底
"""
import os

_ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))


def _read(rel):
    with open(os.path.join(_ROOT, rel), "r", encoding="utf-8") as f:
        return f.read()


def test_qc_prompt_and_grouping():
    s = _read("backend/subagent.py")
    assert "_QC_SYS" in s and "你是「质检员」" in s
    for k in ("功能完整性", "排版", "颜色", "流畅度", "水印", "广告"):
        assert k in s, "质检员提示词缺：" + k
    assert "def _qc_groups" in s and "质检员·%d组" in s
    assert "def _qc_check" in s and "def _qc_spawn" in s


def test_qc_triggers():
    s = _read("backend/subagent.py")
    assert 'if tname in _QC_TOOLS and _QC_SEEN.get(spec["key"], 0) < 3:' in s
    assert '_qc_spawn(spec, "交付物", answer)' in s
    assert "【质检员质检】" in s


def test_qc_in_tool_description():
    s = _read("backend/tools.py")
    assert "质检员" in s
    assert "水印" in s and "广告" in s


def test_image_search_drops_watermark_sources():
    s = _read("backend/web_tools.py")
    assert "def _img_watermarkish" in s
    assert "_img_watermarkish(r)" in s
    assert "58pic.com" in s and "ibaotu.com" in s


def test_branch_panel_foldable_draggable():
    s = _read("frontend/sandbox.js")
    assert "S.branchFold" in s and "S.branchOff" in s
    assert "st.branchHead" in s and "st.branchFoldHit" in s
    assert "▾ 收起" in s and "▸ 展开" in s
    assert "st.branchToggle" in s
