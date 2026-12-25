# -*- coding: utf-8 -*-
"""回归测试（2026-12-25 用户要求 · 16:00 更新）：

  监督员 / 质检员**默认各 1 名**（一次先只派一个，不够再慢慢加）：
    · 不指定 → 默认各派 1 名（不凑一堆）
    · review.supervisors=N / review.qc=N → 按 N 派；显式 0 = 这次不派
    · 中途 adjust_staff(add_supervisors=1) → 从 0 起一个一个加（不是 +1 变 2）
"""
import os
import sys
import time

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__)))))

from backend import subagent, deepseek_client as ds, collab_room  # noqa: E402

# 测试里强制打开【协同】开关（用户可能在前端关了）
from backend import config as _cfg  # noqa: E402

_orig_lc = _cfg.load_config


def _lc_on():
    c = dict(_orig_lc() or {})
    c["collab_enabled"] = True
    return c


_cfg.load_config = _lc_on

import importlib.util  # noqa: E402

_spec = importlib.util.spec_from_file_location(
    "_sup_meet", os.path.join(os.path.dirname(os.path.abspath(__file__)),
                              "test_supervise_meet_20261224.py"))
_sm = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(_sm)


def test_default_one():
    """★ 2026-12-25 16:00（用户要求）：默认各派 1 名监督员 + 1 名质检员（一次先只派一个，不够再慢慢加）。"""
    _sm._reset()
    items = _sm._run([{"name": "甲", "role": "研究员", "task": "查资料", "deliverable": "3 条"},
                      {"name": "乙", "role": "撰稿人", "task": "写稿", "deliverable": "500 字"}],
                     {"enabled": True})
    rvs = {x.get("sender") for x in items if str(x.get("sender") or "").startswith("监督员")}
    assert len(rvs) == 1, "默认应该只派 1 名监督员：%s" % rvs
    assert any(x["kind"] in ("review", "monitor") for x in items), "默认 1 名监督员应该有审核/巡检"
    plan_txt = " ".join(str(x.get("text") or "") for x in items if x["kind"] == "plan")
    assert "监督员：开（" in plan_txt and "监督员：不派" not in plan_txt, plan_txt[:300]
    assert "质检员：开（" in plan_txt and "质检员：不派" not in plan_txt, plan_txt[:300]


def test_zero_explicit():
    """显式写 0 → 不派（简单任务可省）。"""
    _sm._reset()
    items = _sm._run([{"name": "甲", "role": "研究员", "task": "查资料", "deliverable": "3 条"},
                      {"name": "乙", "role": "撰稿人", "task": "写稿", "deliverable": "500 字"}],
                     {"enabled": True, "supervisors": 0, "qc": 0})
    assert not any(x["kind"] in ("review", "monitor") for x in items), \
        "显式 0 名不该有审核/巡检：%s" % [(x.get("sender"), x.get("kind")) for x in items][:10]


def test_supervisors_three():
    _sm._reset()
    roles = ["研究员", "撰稿人", "编辑", "校对", "翻译", "设计"]
    heavy = "请围绕这个子任务做完整调研并给出可核对的依据与结论。" * 8
    tasks = [{"name": "员%d" % i, "role": roles[i], "task": heavy + "（第 %d 份）" % i,
              "deliverable": "300 字小结"} for i in range(6)]
    items = _sm._run(tasks, {"enabled": True, "supervisors": 3}, auto_leads=False)
    rvs = {x["sender"] for x in items if str(x.get("sender") or "").startswith("监督员·")}
    assert len(rvs) == 3, rvs


def test_adjust_staff_one_by_one():
    _sm._reset()
    subagent._STAFF_CFG.clear()
    subagent._STAFF.clear()          # 模拟「本轮还没派过把关员工」
    out = subagent.adjust_staff({"add_supervisors": 1}, {})
    assert "共 1 名" in out, out
    out2 = subagent.adjust_staff({"add_supervisors": 1}, {})
    assert "共 2 名" in out2, out2
    out3 = subagent.adjust_staff({"supervisors": 0}, {})
    assert "0 名" in out3, out3
    subagent._STAFF_CFG.clear()


def test_tool_text_default_one():
    root = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
    t = open(os.path.join(root, "backend", "tools.py"), encoding="utf-8").read()
    assert "默认 1 名" in t, "tools.py 文案应写「默认 1 名」"
    assert "默认 0 名（不派）" not in t, "旧的「默认 0 名」文案还在"
    assert "监督必不可少（强制）" not in t, "旧的「强制开监督」文案还在"


def test_qc_reject_must_rework_static():
    """静态：终检打回 → 强制再改一轮（不允许打回还照样交付）+ 中层条件放宽。"""
    root = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
    s = open(os.path.join(root, "backend", "subagent.py"), encoding="utf-8").read()
    assert "_qc_extra_used" in s, "终检打回强制再改一轮的逻辑缺失"
    assert "禁止交付" in s, "未通过禁止交付的警示缺失"
    assert "review_rounds + 3" in s, "循环上限应多留 1 轮给终检打回"
    assert "should_wrap_leads(len(specs), _sz0)" in s, "中层建组应走 should_wrap_leads（按规模按需）"
    assert 'auto_leads") is not False' in s, "auto_leads 应默认开启（显式 false 才关）"


if __name__ == "__main__":
    ok = fail = 0
    for fn in [test_default_one, test_zero_explicit, test_supervisors_three,
               test_adjust_staff_one_by_one, test_tool_text_default_one,
               test_qc_reject_must_rework_static]:
        try:
            fn()
            print("PASS", fn.__name__)
            ok += 1
        except Exception as e:                              # noqa: BLE001
            print("FAIL", fn.__name__, str(e)[:300])
            fail += 1
    print("通过 %d / 失败 %d" % (ok, fail))
    sys.exit(1 if fail else 0)
