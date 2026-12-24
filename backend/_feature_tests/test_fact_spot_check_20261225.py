# -*- coding: utf-8 -*-
"""事实抽查（fact_spot_check）回归测试 —— 2026-12-25

不联网：monkeypatch deepseek_client.chat_stream_with_tools 与 tools.dispatch。
跑法：python backend/_feature_tests/test_fact_spot_check_20261225.py
"""
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__)))))

from backend import subagent as S          # noqa: E402
from backend import deepseek_client as DS  # noqa: E402
from backend import tools as T             # noqa: E402


def fake_llm(pick_json, judge_json):
    """按调用顺序返回：第 1 次=挑事实，第 2 次=判定。"""
    seq = [pick_json, judge_json]

    def _chat(messages, model, api_key, tools, tool_exec, **kw):
        out = seq.pop(0) if seq else "{}"
        yield ("content", out)
    return _chat


def fake_dispatch(name, args, ev, ctx):
    return "检索结果：票价 54.5 元，07:00 首班"


def boom_llm(*a, **kw):
    raise RuntimeError("llm down")


def patch_llm(llm, dispatch):
    DS.chat_stream_with_tools = llm
    T.dispatch = dispatch


def case_mismatch():
    patch_llm(fake_llm(
        '{"facts":[{"who":"交通岗","fact":"西安北→华山北 高铁 30 元","query":"西安北 华山北 高铁票价"}]}',
        '{"results":[{"fact":"西安北→华山北 高铁 30 元","verdict":"mismatch","note":"实际 54.5 元"}]}'),
        fake_dispatch)
    iss, sm = S.fact_spot_check([{"who": "交通岗", "text": "西安北→华山北 高铁 30 元"}], "k")
    assert len(iss) == 1, iss
    assert iss[0]["who"] == "交通岗", iss[0]
    assert "对不上" in iss[0]["problem"], iss[0]
    assert "对不上 1 条" in sm, sm
    print("case_mismatch OK:", sm)


def case_all_ok():
    patch_llm(fake_llm(
        '{"facts":[{"who":"交通岗","fact":"票价 54.5 元","query":"票价"}]}',
        '{"results":[{"fact":"票价 54.5 元","verdict":"ok","note":"一致"}]}'),
        fake_dispatch)
    iss, sm = S.fact_spot_check([{"who": "交通岗", "text": "票价 54.5 元"}], "k")
    assert iss == [], iss
    assert "印证 1 条" in sm, sm
    print("case_all_ok OK:", sm)


def case_unknown_not_blocking():
    patch_llm(fake_llm(
        '{"facts":[{"who":"景点岗","fact":"某馆周一闭馆","query":"某馆 闭馆"}]}',
        '{"results":[{"fact":"某馆周一闭馆","verdict":"unknown","note":"没搜到"}]}'),
        fake_dispatch)
    iss, sm = S.fact_spot_check([{"who": "景点岗", "text": "某馆周一闭馆"}], "k")
    assert iss == [], iss
    print("case_unknown OK:", sm)


def case_empty():
    iss, sm = S.fact_spot_check([], "k")
    assert iss == [] and sm == ""
    print("case_empty OK")


def case_fail_silent():
    patch_llm(boom_llm, fake_dispatch)
    iss, sm = S.fact_spot_check([{"who": "x", "text": "某事实"}], "k")
    assert iss == [] and sm == "", (iss, sm)
    print("case_fail_silent OK")


def case_no_facts_picked():
    patch_llm(fake_llm('{"facts":[]}', "{}"), fake_dispatch)
    iss, sm = S.fact_spot_check([{"who": "x", "text": "一段抒情文字"}], "k")
    assert iss == [] and sm == "", (iss, sm)
    print("case_no_facts OK")


if __name__ == "__main__":
    case_mismatch()
    case_all_ok()
    case_unknown_not_blocking()
    case_empty()
    case_fail_silent()
    case_no_facts_picked()
    print("全部通过")
