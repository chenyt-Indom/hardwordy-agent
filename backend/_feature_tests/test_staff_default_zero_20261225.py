# -*- coding: utf-8 -*-
"""回归测试（2026-12-25 用户要求）：

  监督员 / 质检员**默认 0 名（不派）** —— 要不要、要几个由主智能体自己定：
    · 不指定 → 一个都不派：不审核、不巡检、不终检、不抽查
    · review.supervisors=N / review.qc=N → 才派 N 名（要几个是几个）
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


def test_default_zero():
    _sm._reset()
    items = _sm._run([{"name": "甲", "role": "研究员", "task": "查资料", "deliverable": "3 条"},
                      {"name": "乙", "role": "撰稿人", "task": "写稿", "deliverable": "500 字"}],
                     {"enabled": True})
    assert not any(x["kind"] in ("review", "monitor") for x in items), \
        "默认 0 名不该有审核/巡检：%s" % [(x.get("sender"), x.get("kind")) for x in items][:10]
    assert any("监督员：不派" in str(x.get("text") or "") for x in items if x["kind"] == "plan")
    assert any("质检员：不派" in str(x.get("text") or "") for x in items if x["kind"] == "plan")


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


def test_tool_text_default_zero():
    root = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
    t = open(os.path.join(root, "backend", "tools.py"), encoding="utf-8").read()
    assert "默认 0 名（不派）" in t or "默认 0（都不派）" in t or "默认 0 名" in t
    assert "监督必不可少（强制）" not in t, "旧的「强制开监督」文案还在"


if __name__ == "__main__":
    ok = fail = 0
    for fn in [test_default_zero, test_supervisors_three, test_adjust_staff_one_by_one, test_tool_text_default_zero]:
        try:
            fn()
            print("PASS", fn.__name__)
            ok += 1
        except Exception as e:                              # noqa: BLE001
            print("FAIL", fn.__name__, str(e)[:300])
            fail += 1
    print("通过 %d / 失败 %d" % (ok, fail))
    sys.exit(1 if fail else 0)
