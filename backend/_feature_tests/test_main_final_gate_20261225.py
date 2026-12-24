# -*- coding: utf-8 -*-
"""回归测试：主智能体单独完成路径的终检闸门（2026-12-25 用户要求）
没派子智能体时，交付前也要过「逐页人眼 + 逐页代码」双通道终检，缺一即打回。"""
import sys, os, json
sys.path.insert(0, os.path.abspath(os.path.join(os.path.dirname(__file__), "..", "..")))
import backend.main as m
import backend.deepseek_client as ds


def _patch_llm(text):
    """把 chat_stream_with_tools 换成直接吐一段文本的假实现。"""
    def fake(messages, model, api_key, tools, tool_executor, **kw):
        yield ("content", text)
    return fake


def _run(text, products=None):
    old = ds.chat_stream_with_tools
    ds.chat_stream_with_tools = _patch_llm(text)
    try:
        return m.main_final_gate("写一份文档", products or [("make_docx", "rel=测试.docx")], "sk-test", "m")
    finally:
        ds.chat_stream_with_tools = old


def test_gate_pass():
    o = _run(json.dumps({"pass": True, "score": 8, "pages_total": 39,
                         "pages_seen": 39, "pages_code_checked": 39, "issues": []}))
    assert o and o["pass"] is True, o


def test_gate_short_coverage_fails():
    o = _run(json.dumps({"pass": True, "score": 8, "pages_total": 39,
                         "pages_seen": 38, "pages_code_checked": 39, "issues": []}))
    assert o and o["pass"] is False, o
    assert any("终检覆盖" in str(x.get("where") or "") for x in o["issues"]), o


def test_gate_missing_fields_fails():
    o = _run(json.dumps({"pass": True, "score": 9, "issues": []}))
    assert o and o["pass"] is False, o


def test_gate_no_json_returns_none():
    o = _run("我看完了，挺好的。")
    assert o is None, o


def test_gate_no_key_returns_none():
    old = ds.chat_stream_with_tools
    ds.chat_stream_with_tools = _patch_llm("{}")
    try:
        import backend.subagent as sa
        _ak = sa._auto_key
        sa._auto_key = lambda: ""
        try:
            o = m.main_final_gate("x", [("make_docx", "y")], "", "")
        finally:
            sa._auto_key = _ak
    finally:
        ds.chat_stream_with_tools = old
    assert o is None, o


def test_wiring_local_and_cloud():
    src = open(os.path.join(os.path.dirname(__file__), "..", "main.py"), encoding="utf-8").read()
    for k in ("_gate_products", "_final_gate_done", "main_final_gate(",
              "_cloud_gate_products", "_cloud_gate_done", "_gate_stream("):
        assert k in src, k


if __name__ == "__main__":
    for name, fn in list(globals().items()):
        if name.startswith("test_"):
            fn()
            print("PASS", name)
    print("ALL PASS")
