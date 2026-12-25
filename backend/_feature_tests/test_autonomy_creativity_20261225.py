# -*- coding: utf-8 -*-
"""回归测试：全员「自主思考 · 创新创造 · 考虑周全 · 首轮达上市水准 · 交流统一度量衡」（2026-12-25 用户要求）

用户口径：
  · 不只是子智能体 —— 主智能体也要，所有智能体都要有自主思考、创新创造的意识与能力；
  · 目的是考虑周全、追求质量、确保第一轮就达到上市标准；
  · 但质检员 / 监督员保持原样：不许因为「跟自己冒出来的想法不一样」就打回。
"""
import sys, os
sys.path.insert(0, os.path.abspath(os.path.join(os.path.dirname(__file__), "..", "..")))
import backend.main as m

HERE = os.path.dirname(os.path.abspath(__file__))
MAIN_SRC = open(os.path.join(HERE, "..", "main.py"), encoding="utf-8").read()
SUB_SRC = open(os.path.join(HERE, "..", "subagent.py"), encoding="utf-8").read()

KEYS = ["全员自主思考", "首轮达上市水准", "统一度量衡", "质检员 / 监督员保持原样"]


def test_main_src_has_block():
    for k in KEYS:
        assert k in MAIN_SRC, "main.py 缺文案：%s" % k


def test_system_prompt_runtime_has_block():
    """真正跑一遍 _SystemPrompt.build()，确认运行时提示词里带上了。"""
    r = m._SystemPrompt.build("帮我做一份北京行程文档", "t", None, False, {})
    txt = r if isinstance(r, str) else str(r)
    for k in KEYS:
        assert k in txt, "build() 输出缺文案：%s" % k
    # 原有的分诊段仍在
    assert "任务分诊 + 子智能体协作" in txt


def test_subagent_src_has_two_lines():
    assert "自主思考 · 创新创造" in SUB_SRC
    assert "交流分享 · 统一度量衡" in SUB_SRC
    assert "首轮就交上市水准的成品" in SUB_SRC


def test_qc_and_supervisor_unchanged():
    """质检员 / 监督员保持原样：不掺「自主创新」要求，硬伤才拦的口径仍在。"""
    i = SUB_SRC.find("_QC_SYS = (")
    assert i > 0
    qc_seg = SUB_SRC[i:i + 900]
    assert "默认放行、只拦硬伤" in qc_seg, "质检「默认放行」口径被改掉了"
    assert "自主思考" not in qc_seg, "质检 prompt 不该掺自主创新要求"
    j = SUB_SRC.find("_REVIEW_SYS = (")
    assert j > 0
    rv_seg = SUB_SRC[j:j + 900]
    assert "自主思考" not in rv_seg, "监督 prompt 不该掺自主创新要求"


if __name__ == "__main__":
    fns = [v for k, v in sorted(globals().items()) if k.startswith("test_") and callable(v)]
    ok = 0
    for fn in fns:
        try:
            fn()
            ok += 1
            print("PASS", fn.__name__)
        except Exception as e:
            print("FAIL", fn.__name__, "->", e)
    print("%d/%d" % (ok, len(fns)))
    sys.exit(0 if ok == len(fns) else 1)
