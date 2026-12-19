# -*- coding: utf-8 -*-
"""回归：沙箱画布过程 → RSI 账本 + 教训库（2026-12-19 用户要求）。

验证：
  ① 标红步骤（kind=error / red=true）被识别，原因写进 RSI 账本的 detail / red_steps；
  ② 无标红时 result=ok、不写教训；
  ③ 有标红时写 lessonloop（sandbox_red），进自主学习；
  ④ runtime_metrics 不把 sandbox_task 行算进「改动成功率」。
"""
from __future__ import annotations

import os
import sys
import tempfile

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__)))))
import backend.sandbox_ledger as sl  # noqa: E402
import backend.self_iterate as si  # noqa: E402
import backend.lessonloop as ll  # noqa: E402


def run():
    tmp = tempfile.mkdtemp()
    calls = {"act": [], "les": []}
    old_tp, old_act, old_les = sl.tasks_path, si._actlog, ll.record
    sl.tasks_path = lambda: os.path.join(tmp, "tasks.jsonl")
    si._actlog = lambda e: calls["act"].append(e)
    ll.record = lambda item: (calls["les"].append(item) or {"ok": True})
    try:
        # ① 有标红
        r = sl.record_task({
            "task_id": "t1", "prompt": "做个表格", "t0": 1000, "endedAt": 3000,
            "steps": [
                {"kind": "tool", "label": "xlsx_maker", "text": "", "t": 0},
                {"kind": "error", "label": "xlsx_maker", "text": "写入失败：文件被占用", "t": 500},
            ],
            "artifacts": [{"type": "xlsx", "title": "报表.xlsx", "path": "报表.xlsx"}],
        })
        assert r.get("ok") and r.get("red") == 1, r
        e = calls["act"][-1]
        assert e["kind"] == "sandbox_task" and e["result"] == "fail", e
        assert "标红" in e["detail"] and "文件被占用" in e["detail"], e["detail"]
        assert e["red_steps"][0]["i"] == 2, e["red_steps"]
        assert len(calls["les"]) == 1 and calls["les"][0]["kind"] == "sandbox_red", calls["les"]
        assert "文件被占用" in calls["les"][0]["reason"]

        # ② 无标红
        r2 = sl.record_task({
            "task_id": "t2", "prompt": "写段话", "t0": 0, "endedAt": 0,
            "steps": [{"kind": "answer", "text": "好了", "t": 0}],
        })
        assert r2.get("ok") and r2.get("red") == 0, r2
        assert calls["act"][-1]["result"] == "ok", calls["act"][-1]
        assert len(calls["les"]) == 1, "无标红不该写教训"

        # ③ 详细记录落盘（每次任务一条）
        assert os.path.isfile(sl.tasks_path()), "tasks.jsonl 没写出来"
        rec = sl.recent_tasks(5)
        assert len(rec) == 2 and rec[0]["task_id"] == "t2", rec
    finally:
        sl.tasks_path, si._actlog, ll.record = old_tp, old_act, old_les

    # ④ runtime_metrics 过滤 sandbox_task
    old_list = si.list_actlog
    si.list_actlog = lambda limit=40: [
        {"ts": "2026-12-19 10:00:00", "kind": "sandbox_task", "result": "fail", "detail": "标红"},
        {"ts": "2026-12-19 10:00:01", "kind": "code_change", "result": "ok", "detail": "改了 1 个文件"},
    ]
    try:
        m = si.runtime_metrics()
        assert m["total"] == 1 and m["ok"] == 1 and m["fail"] == 0, m
    finally:
        si.list_actlog = old_list

    print("ok: 沙箱账本 / 标红 / 教训 / 成功率口径 全部正确")


if __name__ == "__main__":
    run()
