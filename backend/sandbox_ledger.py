# -*- coding: utf-8 -*-
"""沙箱画布 → RSI 账本 + 教训闭环（2026-12-19 用户要求）。

用户原话：
  「这些还要记录到 RSI 的账本中，然后遇到模型在哪一步犯错时，画布那一步还要
   特意标红，并且每次任务都得详细记录，特别是有标红的步骤以及原因都得详细
   记录并做到自主自我学习。」

落盘三处（各司其职，互不覆盖）：
  ① data/sandbox/tasks.jsonl        每次任务的全量详细记录（步骤、耗时、成品）
  ② data/self_iterate/actlog.jsonl  RSI 账本（kind="sandbox_task"，走 self_iterate._actlog）
  ③ data/lessons/lessons.jsonl      教训库（有标红时，kind="sandbox_red" → 进学习循环）

对外入口：
  record_task(payload) -> {"ok", "id", "steps", "red", "ledger": bool, "lessons": n}
  recent_tasks(limit)  -> 最近的任务记录（倒序）
"""

from __future__ import annotations

import json
import logging
import os
import threading
import time

logger = logging.getLogger(__name__)

_LOCK = threading.Lock()
_RED_KINDS = ("error",)


def _data_dir() -> str:
    try:
        from . import config
        return str(config.data("data"))
    except Exception:                                       # noqa: BLE001
        return os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "data")


def tasks_path() -> str:
    return os.path.join(_data_dir(), "sandbox", "tasks.jsonl")


def _now_str() -> str:
    return time.strftime("%Y-%m-%d %H:%M:%S")


def _clip(v, n: int) -> str:
    """单行化 + 截断：账本一行一条，绝不能带换行。"""
    return " ".join(str(v if v is not None else "").split())[:n]


def _norm_step(s):
    if not isinstance(s, dict):
        return None
    kind = _clip(s.get("kind"), 16) or "status"
    red = bool(s.get("red")) or kind in _RED_KINDS
    out = {
        "kind": kind,
        "label": _clip(s.get("label"), 60),
        "text": _clip(s.get("text"), 300),
        "t": int(s.get("t") or 0),
        "red": red,
    }
    if red:
        out["reason"] = _clip(s.get("reason") or s.get("text") or "未知原因", 240)
    return out


def _append_jsonl(path: str, obj: dict) -> bool:
    try:
        os.makedirs(os.path.dirname(path), exist_ok=True)
        line = json.dumps(obj, ensure_ascii=False) + "\n"
        with _LOCK:
            with open(path, "a", encoding="utf-8") as f:
                f.write(line)
                f.flush()
        return True
    except Exception:                                       # noqa: BLE001
        logger.warning("sandbox_ledger 写入失败：%s", path, exc_info=True)
        return False


def record_task(payload: dict) -> dict:
    """把一次沙箱任务的全过程记进三本账。绝不抛异常（记不了账不能打断对话）。"""
    try:
        p = payload if isinstance(payload, dict) else {}
        task_id = _clip(p.get("task_id") or p.get("id"), 40) or ("t" + str(int(time.time() * 1000)))
        prompt = _clip(p.get("prompt"), 200)
        raw_steps = p.get("steps") if isinstance(p.get("steps"), list) else []
        steps = [x for x in (_norm_step(s) for s in raw_steps[:220]) if x]
        red_steps = [{"i": i + 1, "kind": s["kind"], "label": s["label"],
                      "reason": s.get("reason") or s["text"]}
                     for i, s in enumerate(steps) if s.get("red")]
        arts = []
        for a in (p.get("artifacts") if isinstance(p.get("artifacts"), list) else [])[:20]:
            if isinstance(a, dict):
                arts.append({"type": _clip(a.get("type"), 20),
                             "title": _clip(a.get("title"), 80),
                             "path": _clip(a.get("path") or a.get("rel"), 200)})
        t0 = int(p.get("t0") or 0)
        ended = int(p.get("endedAt") or 0)
        dur = max(0, ended - t0) if (t0 and ended) else int(p.get("duration_ms") or 0)
        n = len(steps)
        red_n = len(red_steps)
        rec = {
            "ts": _now_str(),
            "task_id": task_id,
            "prompt": prompt,
            "duration_ms": dur,
            "steps": steps,
            "artifacts": arts,
            "red_count": red_n,
            "red_steps": red_steps,
        }

        # ① 全量详细记录（每次任务一条）
        detail_ok = _append_jsonl(tasks_path(), rec)

        # ② RSI 账本（self_iterate 的 actlog.jsonl —— RSI 的唯一数据源）
        ledger_ok = False
        try:
            from . import self_iterate as _si
            if red_n:
                detail = "；".join("第%d步 %s·%s 标红：%s"
                                   % (r["i"], r["kind"], r["label"] or "-", r["reason"])
                                   for r in red_steps[:5])[:480]
            else:
                detail = "完成 %d 步，无标红步骤" % n
            entry = {
                "ts": _now_str(),
                "kind": "sandbox_task",
                "src": "sandbox",
                "tool": "sandbox_canvas",
                "task_id": task_id,
                "title": ("沙箱任务：%s（%d 步 · 标红 %d 步）"
                          % (prompt[:48] or "未命名任务", n, red_n))[:120],
                "result": "fail" if red_n else "ok",
                "detail": detail,
                "files": [a["path"] for a in arts if a.get("path")],
                "steps": n,
                "red_count": red_n,
                "red_steps": red_steps[:10],
                "duration_ms": dur,
                "probe": False,
            }
            _si._actlog(entry)
            ledger_ok = True
        except Exception:                                   # noqa: BLE001
            logger.warning("沙箱任务写 RSI 账本失败", exc_info=True)

        # ③ 教训库（标红 → 进自主学习循环）
        lessons = 0
        if red_n:
            try:
                from . import lessonloop as _ll
                for r in red_steps[:5]:
                    res = _ll.record({
                        "kind": "sandbox_red",
                        "step_kind": r["kind"],
                        "label": r["label"],
                        "reason": r["reason"],
                        "task": prompt[:120],
                        "task_id": task_id,
                        "src": "sandbox",
                    })
                    if isinstance(res, dict) and res.get("ok"):
                        lessons += 1
            except Exception:                               # noqa: BLE001
                logger.warning("沙箱标红写教训库失败", exc_info=True)

        return {"ok": bool(detail_ok or ledger_ok), "id": task_id, "steps": n,
                "red": red_n, "ledger": ledger_ok, "lessons": lessons}
    except Exception as e:                                  # noqa: BLE001
        logger.warning("sandbox_ledger.record_task 失败", exc_info=True)
        return {"ok": False, "error": str(e)}


def record_subagents(payload: dict) -> dict:
    """并行子智能体调度 → 三本账（和沙箱任务同一套落盘，2026-12-19 用户要求）。

    payload: {prompt, duration_ms, subagents:[{id,name,state,task,answer,error,tools,ms}]}
    落盘：① tasks.jsonl（kind="subagent"，含每个子智能体的结论/错误）
          ② actlog.jsonl（kind="subagent_task"）③ 有失败的进教训库（kind="subagent_error"）
    """
    try:
        p = payload if isinstance(payload, dict) else {}
        subs = []
        for s in (p.get("subagents") if isinstance(p.get("subagents"), list) else [])[:40]:
            if not isinstance(s, dict):
                continue
            subs.append({
                "id": _clip(s.get("id"), 40),
                "name": _clip(s.get("name"), 60),
                "state": _clip(s.get("state"), 16) or "done",
                "task": _clip(s.get("task"), 240),
                "answer": _clip(s.get("answer"), 400),
                "error": _clip(s.get("error"), 240),
                "tools": [_clip(t, 40) for t in (s.get("tools") or [])[:20]],
                "ms": int(s.get("ms") or 0),
                "role": _clip(s.get("role"), 30),
            })
        errs = [s for s in subs if s["state"] == "error"]
        task_id = _clip(p.get("task_id"), 40) or ("sub" + str(int(time.time() * 1000)))
        prompt = _clip(p.get("prompt"), 200)
        dur = int(p.get("duration_ms") or 0)
        red_steps = [{"i": i + 1, "kind": "subagent", "label": s["name"],
                      "reason": s["error"] or "子智能体失败"}
                     for i, s in enumerate(subs) if s["state"] == "error"]
        steps = [{"kind": "tool", "label": s["name"],
                  "text": (s["answer"] or s["error"])[:300], "t": s["ms"],
                  "red": s["state"] == "error",
                  **({"reason": s["error"] or "子智能体失败"}
                     if s["state"] == "error" else {})} for s in subs]
        rec = {"ts": _now_str(), "task_id": task_id, "kind": "subagent",
               "prompt": prompt, "duration_ms": dur, "steps": steps,
               "artifacts": [], "red_count": len(errs), "red_steps": red_steps,
               "subagents": subs}
        # ★ 2026-12-20 协同升级：质量监督员的审核结论也入账（谁被打回、为什么）
        rv = p.get("review")
        if isinstance(rv, dict):
            rec["review"] = {
                "pass": bool(rv.get("pass")),
                "score": rv.get("score"),
                "issues": [str(x)[:200] for x in (rv.get("issues") or [])[:8]],
                "rounds": int(p.get("review_rounds") or 0),
            }
        detail_ok = _append_jsonl(tasks_path(), rec)

        ledger_ok = False
        try:
            from . import self_iterate as _si
            if errs:
                detail = "；".join("%s 失败：%s" % (s["name"], s["error"] or "-")
                                  for s in errs[:5])[:480]
            else:
                detail = "%d 个子智能体全部完成" % len(subs)
            _si._actlog({
                "ts": _now_str(), "kind": "subagent_task", "src": "subagent",
                "tool": "spawn_subagents", "task_id": task_id,
                "title": ("并行子智能体：%d 个（成功 %d / 失败 %d）"
                          % (len(subs), len(subs) - len(errs), len(errs)))[:120],
                "result": "fail" if errs else "ok",
                "detail": detail, "files": [], "steps": len(subs),
                "red_count": len(errs), "red_steps": red_steps[:10],
                "duration_ms": dur, "probe": False,
            })
            ledger_ok = True
        except Exception:                                   # noqa: BLE001
            logger.warning("子智能体写 RSI 账本失败", exc_info=True)

        lessons = 0
        if errs:
            try:
                from . import lessonloop as _ll
                for s in errs[:5]:
                    res = _ll.record({
                        "kind": "subagent_error", "label": s["name"],
                        "reason": s["error"] or "子智能体失败",
                        "task": prompt[:120], "task_id": task_id, "src": "subagent",
                    })
                    if isinstance(res, dict) and res.get("ok"):
                        lessons += 1
            except Exception:                               # noqa: BLE001
                logger.warning("子智能体失败写教训库失败", exc_info=True)

        return {"ok": bool(detail_ok or ledger_ok), "id": task_id,
                "subagents": len(subs), "red": len(errs),
                "ledger": ledger_ok, "lessons": lessons}
    except Exception as e:                                  # noqa: BLE001
        logger.warning("sandbox_ledger.record_subagents 失败", exc_info=True)
        return {"ok": False, "error": str(e)}


def recent_tasks(limit: int = 20) -> list:
    """最近的任务记录（倒序）。读不到返回空列表。"""
    try:
        p = tasks_path()
        if not os.path.isfile(p):
            return []
        rows = []
        with open(p, "r", encoding="utf-8", errors="replace") as f:
            for ln in f:
                ln = ln.strip()
                if not ln:
                    continue
                try:
                    o = json.loads(ln)
                except Exception:                           # noqa: BLE001
                    continue
                if isinstance(o, dict):
                    rows.append(o)
        return rows[-max(1, int(limit or 20)):][::-1]
    except Exception:                                       # noqa: BLE001
        return []
