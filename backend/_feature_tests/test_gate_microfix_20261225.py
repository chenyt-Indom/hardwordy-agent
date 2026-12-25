# -*- coding: utf-8 -*-
"""回归测试：终检闸门覆盖「所有产出物」+ 协同状态如实注入（2026-12-25 用户要求）

老板两次追加口径：
  · 第一次：微改成品（run_python 换图 / 改字）也要走终检，不许拿「单点改动」当免检理由；
  · 第二次：**不止 office** —— 报告、程序 / 软件 / 代码、图片音视频 都要覆盖。
"""
import sys, os
sys.path.insert(0, os.path.abspath(os.path.join(os.path.dirname(__file__), "..", "..")))
import backend.main as m

HERE = os.path.dirname(os.path.abspath(__file__))
SRC = open(os.path.join(HERE, "..", "main.py"), encoding="utf-8").read()


def test_hints_cover_all_product_kinds():
    """扩展名集合要覆盖：文档 / 报告 / 代码 / 媒体。"""
    h = m._MAIN_GATE_FILE_HINTS
    for ext in (".docx", ".pptx", ".xlsx", ".pdf", ".md", ".txt", ".html",
                ".py", ".js", ".json", ".png", ".jpg", ".mp4", ".mp3"):
        assert ext in h, "缺 %s" % ext
    assert m._MAIN_GATE_WRITE_TOOLS == {"write_file", "append_file", "workspace_write"}
    assert "run_python" in m._MAIN_GATE_FILE_TOOLS


def test_two_gates_use_constants():
    """本地 / 云端两处闸门都要改成用常量判断（不能再写死 .docx 三个）。"""
    assert SRC.count("name in _MAIN_GATE_WRITE_TOOLS") >= 2, "两处都要有 WRITE_TOOLS 分支"
    assert SRC.count("for h in _MAIN_GATE_FILE_HINTS") >= 2, "两处都要用扩展名集合"
    assert 'for h in (".docx", ".pptx", ".xlsx")' not in SRC, "旧的写死条件要清掉"


def test_gate_logic_equivalent():
    """复现条件：文档/报告/代码/图片算产出；纯算数不算。"""
    prod = set(m._MAIN_GATE_PRODUCT_TOOLS)
    wt = set(m._MAIN_GATE_WRITE_TOOLS)
    ft = set(m._MAIN_GATE_FILE_TOOLS)
    hints = m._MAIN_GATE_FILE_HINTS

    def is_gate(name, result):
        return (name in prod or name in wt
                or (name in ft and any(x in str(result).lower() for x in hints)))

    assert is_gate("make_docx", "")
    assert is_gate("write_file", "anything")                      # 写文件必触发
    assert is_gate("workspace_write", "写了个 app.py")             # 程序/软件
    assert is_gate("run_python", "saved D:\\x\\行程.docx (27 页)")   # 微改 docx
    assert is_gate("run_python", "写出 report.md 1.2KB")           # 报告
    assert is_gate("run_python", "app.py 运行通过, exit 0")         # 代码
    assert is_gate("run_python", "chart.png 800x600")              # 图片
    assert not is_gate("run_python", "1+1=2")                     # 纯算数不触发
    assert not is_gate("web_search", "结果里提到 .docx")


def test_prompt_has_all_product_rule():
    """系统提示：微改也要终检 + 覆盖报告/程序/图片三类。"""
    sp = m._SystemPrompt.build("测试", "test-session")
    s = sp if isinstance(sp, str) else str(sp)
    assert "不是免检理由" in s
    assert "整份重跑双通道终检" in s
    assert "程序·软件·代码类" in s, "缺程序/软件类终检要求"
    assert "报告类" in s, "缺报告类终检要求"
    assert "图片 / 音视频" in s, "缺图片音视频终检要求"
    assert "workspace_run" in s, "程序类要真跑一遍"


def test_gate_prompt_covers_types():
    """main_final_gate 的终检提示要按产物类型分通道（不只逐页）。"""
    assert "按产物类型选通道" in SRC
    assert "报告（md / txt / pdf / html / csv）" in SRC
    assert "程序 / 软件 / 代码" in SRC
    assert "非分页产物" in SRC


def test_prompt_collab_state_on():
    """协同开着时，提示里要明确写「本轮协同状态：开」并禁止照抄「协同已关闭」。"""
    sp = m._SystemPrompt.build("测试", "test-session")
    s = sp if isinstance(sp, str) else str(sp)
    assert "本轮协同状态：开" in s
    assert "不许写「协同已关闭」" in s
    assert "⛔【本轮「协同」开关已被用户关闭】" not in s


if __name__ == "__main__":
    ok = 0
    for nm, fn in list(globals().items()):
        if nm.startswith("test_") and callable(fn):
            try:
                fn()
                print("PASS", nm)
                ok += 1
            except AssertionError as e:
                print("FAIL", nm, e)
            except Exception as e:
                print("ERR ", nm, type(e).__name__, e)
    print("PASSED", ok)
