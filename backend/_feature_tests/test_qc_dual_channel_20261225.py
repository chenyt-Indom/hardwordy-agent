# -*- coding: utf-8 -*-
"""回归测试：终检双通道硬规则（2026-12-25 用户要求）
终检必须「人眼逐页看 + 代码逐页读」，缺一即 pass=false。"""
import sys, os
sys.path.insert(0, os.path.abspath(os.path.join(os.path.dirname(__file__), "..", "..")))
import backend.subagent as sa


def _run(data):
    out = {"pass": True, "score": 8, "issues": []}
    sa.qc_dual_channel(out, data)
    return out


def test_dual_channel_pass():
    o = _run({"pages_seen": "39/39", "pages_code_checked": "39/39"})
    assert o["pass"] is True and o["issues"] == []


def test_dual_channel_missing_fields():
    o = _run({})
    assert o["pass"] is False
    assert any("终检覆盖" == it.get("where") for it in o["issues"])


def test_dual_channel_short():
    o = _run({"pages_seen": "38/39", "pages_code_checked": "39/39"})
    assert o["pass"] is False


def test_dual_channel_dict_form():
    o = _run({"pages_seen": {"seen": 39, "total": 39},
              "pages_code_checked": {"seen": 39, "total": 39}})
    assert o["pass"] is True


def test_dual_channel_single_page():
    o = _run({"pages_seen": "1/1", "pages_code_checked": "1/1"})
    assert o["pass"] is True


def test_qc_tool_has_run_python():
    assert "run_python" in sa._QC_TOOL_NAMES


def test_qc_sys_mentions_dual_channel():
    assert "pages_seen" in sa._QC_SYS and "pages_code_checked" in sa._QC_SYS


def test_qc_strict_unchanged():
    o = {"pass": True, "score": 7, "issues": []}
    sa.qc_strict(o)
    assert o["pass"] is True
    o2 = {"pass": True, "score": 9, "issues": [{"where": "x"}] * 3}
    sa.qc_strict(o2)
    assert o2["pass"] is False


if __name__ == "__main__":
    fs = [f for k, f in sorted(globals().items()) if k.startswith("test_") and callable(f)]
    ok = 0
    for f in fs:
        try:
            f(); ok += 1; print("PASS", f.__name__)
        except Exception as e:  # noqa: BLE001
            print("FAIL", f.__name__, type(e).__name__, e)
    print("total %d/%d" % (ok, len(fs)))
