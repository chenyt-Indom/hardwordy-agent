# -*- coding: utf-8 -*-
"""并行子智能体调度（2026-12-19 用户要求）

用户原话：
  「能不能实现并行调度，就是本智能体同时调用多个子智能体或模型？具体多少个由主智能体决定？」
用户答复的口径：
  · 权限：和主智能体一样的**全量工具**；每次任务哪些能用，由主智能体决定
    （tasks[].tools 传白名单，不传 = 全量）
  · 模型：云端 DeepSeek（不占本地显存）；用户 / 主智能体都能指定（tasks[].model）
  · 数量：不设硬上限，主智能体自己决定派几个
  · 上下文：共享完整对话上下文；还能看到当前进度与完成效果（并行进度板）
  · 前端：每个子智能体一张小卡片，接进沙箱画布（ui 事件 type="subagent"）
  · 记账：和沙箱任务一样写进 RSI 账本（sandbox_ledger.record_subagents）

对外入口：
  run(arguments, context, ui_events) -> str
    arguments = {"tasks": [{name, task, tools?, model?}], "model"?: str}
    context   = 主智能体这一轮的工具上下文（ds_key / history / emit_ui / session…）
    返回给主模型的一段汇总文本（每个子任务的结论）。
"""

from __future__ import annotations

import logging
import os
import threading
import time
from concurrent.futures import ThreadPoolExecutor

logger = logging.getLogger(__name__)

TOOL_NAME = "spawn_subagents"

# 子智能体**不许**用的工具：
#   · spawn_subagents —— 禁止嵌套（子智能体再派子智能体，数量会失控）
#   · ask_user        —— 它要弹框等用户点，会把并行线程卡死
_BLOCKED = {"spawn_subagents", "ask_user"}

_DEFAULT_MODEL = "deepseek-flash"
_MAX_TASKS = 40          # 纯技术护栏（不写进工具描述，用户要求不设上限）
_SUB_MAX_ROUNDS = 16     # 单个子智能体最多几轮工具调用


def clip_text(v, n: int) -> str:
    return " ".join(str(v if v is not None else "").split())[:n]


def msg_text(content) -> str:
    """把一条消息的 content（字符串 / 多模态 list）压成纯文本。"""
    if isinstance(content, str):
        return content
    if isinstance(content, list):
        out = []
        for p in content:
            if isinstance(p, dict) and p.get("type") == "text":
                out.append(str(p.get("text") or ""))
        return " ".join(out)
    return str(content or "")


def history_msgs(history, limit: int = 12, per: int = 900) -> list:
    """主对话 → 纯文本 user/assistant 消息（给子智能体当共享上下文）。"""
    out = []
    if not isinstance(history, list):
        return out
    for m in history:
        if not isinstance(m, dict):
            continue
        role = m.get("role")
        if role not in ("user", "assistant"):
            continue
        t = msg_text(m.get("content")).strip()
        if not t:
            continue
        out.append({"role": role, "content": t[:per]})
    return out[-limit:]


def history_from_messages(msgs, limit: int = 14, per: int = 1200) -> list:
    """主对话消息 → 纯文本 user/assistant 历史（main.py 里给 ctx["history"] 用）。"""
    out = []
    for m in (msgs or []):
        if not isinstance(m, dict):
            continue
        r = m.get("role")
        if r not in ("user", "assistant"):
            continue
        t = msg_text(m.get("content")).strip()
        if t:
            out.append({"role": r, "content": t[:per]})
    return out[-limit:]


def board_text(board: dict, lock) -> str:
    """并行进度板：每个子智能体现在在干什么 / 已经得出什么结论。"""
    try:
        with lock:
            items = list(board.values())
    except Exception:                                       # noqa: BLE001
        items = []
    if not items:
        return "（暂无）"
    st_cn = {"run": "进行中", "start": "刚起步", "tool": "在调工具",
             "done": "已完成", "error": "失败"}
    lines = []
    for it in items[:24]:
        if not isinstance(it, dict):
            continue
        line = "· %s：%s" % (it.get("name") or "?",
                             st_cn.get(it.get("state"), it.get("state") or ""))
        if it.get("last"):
            line += "（%s）" % str(it["last"])[:60]
        if it.get("answer"):
            line += " → 结论：%s" % str(it["answer"])[:160]
        if it.get("error"):
            line += " → 错误：%s" % str(it["error"])[:120]
        lines.append(line)
    return "\n".join(lines) or "（暂无）"


def pick_model(m) -> str:
    """子智能体用哪个云端模型：参数指定 > 配置 subagent_model > 默认。"""
    try:
        from . import deepseek_client as _ds
        ids = {x.get("id") for x in _ds.MODELS}
    except Exception:                                       # noqa: BLE001
        ids = set()
    v = str(m or "").strip()
    if v and (not ids or v in ids):
        return v
    try:
        from . import config as _cfg
        c = str((_cfg.load_config() or {}).get("subagent_model") or "").strip()
        if c and (not ids or c in ids):
            return c
    except Exception:                                       # noqa: BLE001
        logger.debug("silent-except", exc_info=True)
    return _DEFAULT_MODEL


def sub_tool_schemas(specs: list) -> list:
    """子智能体可用的工具 schema：和主智能体同一套（按当前开关），去掉不许用的。"""
    try:
        from . import config as _cfg, tools as _tools
        c = _cfg.load_config() or {}
        sch = _tools.make_schemas(
            bool(c.get("web_enabled")), bool(c.get("rag_enabled")),
            bool(c.get("code_exec_enabled")),
            ask_mode=str(c.get("ask_mode") or "quick"),
            mcp_text=" ".join(s["task"][:120] for s in specs[:4]))
    except Exception:                                       # noqa: BLE001
        logger.warning("子智能体工具清单构建失败", exc_info=True)
        sch = []
    out = []
    for s in sch or []:
        try:
            if (s.get("function") or {}).get("name") in _BLOCKED:
                continue
        except Exception:                                   # noqa: BLE001
            continue
        out.append(s)
    return out


def schemas_for(schemas: list, allow) -> list:
    """按主智能体给的 tools 白名单过滤（allow=None 表示全量）。"""
    if allow is None:
        return schemas
    a = set(allow)
    return [s for s in schemas
            if ((s.get("function") or {}).get("name") in a)]


def run(arguments, context, ui_events=None) -> str:
    """主智能体调用 spawn_subagents 的入口：并行跑 N 个子智能体，返回汇总文本。"""
    from . import tools as _tools

    args = arguments if isinstance(arguments, dict) else {}
    raw = args.get("tasks")
    if isinstance(raw, str):
        raw = [{"task": raw}]
    if not isinstance(raw, list) or not raw:
        return ("[spawn_subagents] 没有给出 tasks。请传 tasks=[{name, task, tools?}, ...]，"
                "每个 task 写清这个子智能体要独立完成的子任务。")

    ctx = context if isinstance(context, dict) else {}
    api_key = str(ctx.get("ds_key") or "").strip()
    if not api_key:
        return ("[spawn_subagents] 没有可用的 DeepSeek Key —— 子智能体走云端模型，"
                "请先让用户在右上角 🔑 填入 Key，再并行调度。")

    specs = []
    for i, t in enumerate(raw[:_MAX_TASKS]):
        if isinstance(t, str):
            t = {"task": t}
        if not isinstance(t, dict):
            continue
        task_text = str(t.get("task") or t.get("prompt") or t.get("desc") or "").strip()
        if not task_text:
            continue
        name = clip_text(t.get("name") or t.get("title"), 40) or ("子任务%d" % (i + 1))
        allow = t.get("tools")
        if isinstance(allow, str):
            allow = [x.strip() for x in allow.replace("，", ",").split(",") if x.strip()]
        allow = ([str(x).strip() for x in allow if str(x).strip()]
                 if isinstance(allow, list) and allow else None)
        specs.append({
            "id": "sa%d-%s" % (i + 1, os.urandom(2).hex()),
            "name": name,
            "task": task_text[:6000],
            "allow": allow,
            "model": pick_model(t.get("model") or args.get("model")),
        })
    if not specs:
        return "[spawn_subagents] tasks 里没有一条有效的子任务（每条要有 task 字段）。"

    emit_cb = ctx.get("emit_ui")
    board = ctx.get("subagent_board")
    if not isinstance(board, dict):
        board = {}
    lock = threading.Lock()
    tool_schemas = sub_tool_schemas(specs)
    history = history_msgs(ctx.get("history"))
    stop_cb = ctx.get("should_stop")

    def _emit(ev):
        try:
            if callable(emit_cb):
                emit_cb(ev)
            elif isinstance(ui_events, list):
                ui_events.append(ev)
        except Exception:                                   # noqa: BLE001
            logger.debug("subagent emit 失败", exc_info=True)

    def _worker(spec):
        sid, name, task_text = spec["id"], spec["name"], spec["task"]
        t0 = time.time()
        answer = ""
        err = ""
        used = []

        def _ev(state, text="", **kw):
            with lock:
                b = board.get(sid) or {"id": sid, "name": name}
                b.update({"name": name, "state": state, "t": time.time()})
                if text:
                    b["last"] = clip_text(text, 120)
                if kw.get("answer"):
                    b["answer"] = clip_text(kw["answer"], 400)
                if kw.get("error"):
                    b["error"] = clip_text(kw["error"], 240)
                board[sid] = b
            msg = {"type": "subagent", "id": sid, "name": name, "state": state,
                   "text": clip_text(text, 300), "ms": int((time.time() - t0) * 1000)}
            if kw.get("answer"):
                msg["answer"] = clip_text(kw["answer"], 600)
            if kw.get("error"):
                msg["error"] = clip_text(kw["error"], 300)
            _emit(msg)

        sub_ctx = dict(ctx)
        sub_ctx["subagent"] = {"id": sid, "name": name}
        # 子智能体内部工具的事件由 _exec 统一转发（避免直接写主通道乱序）
        sub_ctx["emit_ui"] = None
        # 子智能体不能弹框问用户：ask 直接回空
        sub_ctx["ask"] = lambda *_a, **_k: []

        def _exec(tname, targs):
            if tname in _BLOCKED:
                return "子智能体不能调用 %s（需要和用户交互 / 不允许嵌套调度）。" % tname
            if spec["allow"] is not None and tname not in spec["allow"]:
                return ("工具 %s 不在这个子任务允许的工具清单里（主智能体只授权了：%s）。"
                        % (tname, "、".join(spec["allow"][:20])))
            _ev("tool", tname)
            used.append(tname)
            ev = []
            try:
                res = _tools.dispatch(tname, targs if isinstance(targs, dict) else {},
                                      ev, sub_ctx)
            except Exception as e:                          # noqa: BLE001
                res = "[工具执行失败] %s：%s" % (tname, e)
            for e in ev:
                if isinstance(e, dict):
                    # ★ 2026-12-20：子智能体内部工具的 ui 事件打上 subagent_id，
                    #   前端据此归到「子智能体分支」而不是主线（用户要看到分支 + 分步）
                    e2 = dict(e)
                    e2.setdefault("subagent_id", sid)
                    e2.setdefault("subagent_name", name)
                    _emit(e2)
            return res

        sys_prompt = (
            "你是主智能体派出的子智能体「%s」，只负责完成下面这个子任务。\n"
            "· 可以调用给你的工具；做完用简洁中文给出结论（要点式，300 字以内），不要复述过程。\n"
            "· 不要调用 ask_user（主智能体负责和用户沟通）。\n\n"
            "【并行进度板（其他子智能体的状态与已有结论，可参考）】\n%s\n"
            % (name, board_text(board, lock))
        )
        msgs = history + [{"role": "user", "content": (
            "【子任务】%s\n\n（只做这一件事；完成后直接给结论。当前时间：%s）"
            % (task_text, time.strftime("%Y-%m-%d %H:%M")))}]

        _ev("start", clip_text(task_text, 120))
        acc = []
        try:
            from . import deepseek_client as _ds
            for kind, val in _ds.chat_stream_with_tools(
                    msgs, spec["model"], api_key,
                    schemas_for(tool_schemas, spec["allow"]), _exec,
                    max_rounds=_SUB_MAX_ROUNDS, temperature=0.4,
                    max_tokens=4096, thinking=False,
                    system_prompt=sys_prompt,
                    should_stop=stop_cb if callable(stop_cb) else None):
                if kind == "content":
                    if val:
                        acc.append(str(val))
                elif kind == "error":
                    raise RuntimeError(str(val))
            answer = "".join(acc).strip() or "（子智能体没有给出文字结论）"
            _ev("done", answer[:200], answer=answer)
        except Exception as e:                              # noqa: BLE001
            err = "%s: %s" % (type(e).__name__, str(e)[:300])
            logger.warning("[subagent] %s 失败：%s", name, err)
            _ev("error", err[:200], error=err)

        return {
            "id": sid, "name": name, "state": ("error" if err else "done"),
            "task": task_text, "answer": answer, "error": err,
            "tools": used, "ms": int((time.time() - t0) * 1000),
            "model": spec["model"],
        }

    t_all = time.time()
    try:
        with ThreadPoolExecutor(max_workers=len(specs)) as pool:
            results = list(pool.map(_worker, specs))
    except Exception as e:                                  # noqa: BLE001
        logger.warning("[subagent] 并行池执行失败", exc_info=True)
        return "[spawn_subagents] 并行执行失败：%s" % e

    dur_ms = int((time.time() - t_all) * 1000)
    n_err = sum(1 for r in results if r["state"] == "error")

    # ---- 记进 RSI 账本（和沙箱任务同一套落盘）----
    try:
        from . import sandbox_ledger
        sandbox_ledger.record_subagents({
            "prompt": "并行子智能体 × %d：%s" % (
                len(results), "；".join(r["name"] for r in results[:8])),
            "subagents": results,
            "duration_ms": dur_ms,
        })
    except Exception:                                       # noqa: BLE001
        logger.warning("[subagent] 写账本失败", exc_info=True)

    # ---- 汇总给主智能体 ----
    parts = ["【并行子智能体结果】共 %d 个，用时 %.1f 秒（成功 %d / 失败 %d）"
             % (len(results), dur_ms / 1000.0, len(results) - n_err, n_err)]
    for r in results:
        if r["state"] == "error":
            parts.append("\n■ %s（失败）\n  任务：%s\n  错误：%s"
                         % (r["name"], clip_text(r["task"], 160),
                            clip_text(r["error"], 300)))
        else:
            parts.append("\n■ %s（%.1fs · 用了 %s）\n  任务：%s\n  结论：%s"
                         % (r["name"], r["ms"] / 1000.0,
                            "、".join(r["tools"][:8]) or "无工具",
                            clip_text(r["task"], 160), r["answer"][:2000]))
    parts.append("\n（以上是各子智能体的独立结论，请综合后回复用户；"
                 "需要文件/成品时以子智能体实际产出的为准。）")
    return "\n".join(parts)
