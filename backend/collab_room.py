# -*- coding: utf-8 -*-
"""协作室（群聊）—— 主智能体、子智能体、质量监督员、老板（用户）在同一个群里各司其职。

2026-12-21 用户要求：
  「创建一个协作室，类似微信群，各司其职，可以安排任务」
  「每件任务开始前要评估是否需要安排子智能体分工协作」

落盘：data/sandbox/room.jsonl（一行一条消息，追加写）
对外入口：
  post(sender, role, text, kind, to="", meta=None) -> dict   写一条群消息
  recent(limit=300, since=0) -> list                         读最近的群消息（since=id 增量）
  triage(text) -> dict                                        派活分诊（确定性规则，给主智能体参考）
  on_user_task(text) -> dict|None                             用户发来一个任务：记「老板」消息 + 分诊结论
"""

from __future__ import annotations

import json
import logging
import os
import re
import threading
import time

logger = logging.getLogger(__name__)

_LOCK = threading.Lock()
_SEQ = {"id": 0, "loaded": False}

# 寒暄 / 情绪类（不需要派子智能体）
_CHITCHAT = re.compile(
    r"^(你好|您好|hi|hello|嗨|哈喽|在吗|谢谢|多谢|感谢|好的|好吧|ok|嗯|哦|啊|可以|行|收到|"
    r"继续|接着来|辛苦了)[!！。.~～\s]*$", re.I)

# 成体系产出 / 多步骤信号（值得拆成 ≥2 个子任务）
_COMPLEX = (
    "报告", "文档", "方案", "计划", "策划", "ppt", "word", "excel", "表格", "调研", "分析",
    "对比", "综述", "代码", "程序", "网页", "系统", "项目", "总结", "梳理", "评估", "研究",
    "多份", "同时", "分别", "并行", "分工", "几部分", "各写", "多路", "设计", "规划",
    "路线", "行程", "预算", "清单", "手册", "教程", "讲义", "对比表", "演示稿",
)

# 单一事实 / 单步操作（主智能体直接做更快）
_SIMPLE = (
    "现在几点", "今天几号", "今天星期", "星期几", "等于多少", "算一下", "翻译一下",
    "天气怎么样", "查一下天气", "是什么", "什么意思", "帮我改个名", "改一下名字",
)


def _data_dir() -> str:
    try:
        from . import config
        return str(config.data("data"))
    except Exception:                                       # noqa: BLE001
        return os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "data")


def room_path() -> str:
    return os.path.join(_data_dir(), "sandbox", "room.jsonl")


def _clip(v, n: int) -> str:
    return " ".join(str(v if v is not None else "").split())[:n]


def post(sender: str, role: str, text: str, kind: str = "msg",
         to: str = "", meta: dict | None = None) -> dict:
    """往协作室写一条消息。绝不抛异常（写不进群消息不能打断主流程）。"""
    rec = {
        "id": 0,
        "t": round(time.time(), 3),
        "ts": time.strftime("%H:%M:%S"),
        "sender": _clip(sender or "成员", 30),
        "role": _clip(role or "", 20),
        "text": _clip(text or "", 600),
        "kind": _clip(kind or "msg", 16),
        "to": _clip(to or "", 30),
    }
    if isinstance(meta, dict) and meta:
        rec["meta"] = meta
    try:
        with _LOCK:
            if not _SEQ["loaded"]:
                mx = 0
                p0 = room_path()
                if os.path.exists(p0):
                    with open(p0, "r", encoding="utf-8") as f:
                        for line in f:
                            try:
                                mx = max(mx, int(json.loads(line).get("id") or 0))
                            except Exception:               # noqa: BLE001
                                continue
                _SEQ["id"] = mx
                _SEQ["loaded"] = True
            _SEQ["id"] += 1
            rec["id"] = _SEQ["id"]
            p = room_path()
            os.makedirs(os.path.dirname(p), exist_ok=True)
            with open(p, "a", encoding="utf-8") as f:
                f.write(json.dumps(rec, ensure_ascii=False) + "\n")
    except Exception:                                       # noqa: BLE001
        logger.warning("collab_room 写入失败", exc_info=True)
    return rec


def recent(limit: int = 300, since: int = 0) -> list:
    """读最近的群消息；since>0 时只返回 id > since 的新消息。"""
    out = []
    try:
        p = room_path()
        if not os.path.exists(p):
            return []
        with open(p, "r", encoding="utf-8") as f:
            for line in f:
                line = line.strip()
                if not line:
                    continue
                try:
                    o = json.loads(line)
                except Exception:                           # noqa: BLE001
                    continue
                if since and int(o.get("id") or 0) <= int(since):
                    continue
                out.append(o)
    except Exception:                                       # noqa: BLE001
        logger.debug("collab_room 读取失败", exc_info=True)
    try:
        limit = max(1, min(1000, int(limit)))
    except Exception:                                       # noqa: BLE001
        limit = 300
    return out[-limit:]


def triage(text: str) -> dict:
    """派活分诊（确定性规则）：这个任务要不要拆成 ≥2 个子任务派子智能体。

    返回 {"need": bool, "reason": str}。只作建议 —— 最终由主智能体决定。
    """
    t = " ".join(str(text or "").split())
    if not t:
        return {"need": False, "reason": "空消息"}
    if _CHITCHAT.match(t):
        return {"need": False, "reason": "寒暄 / 情绪回应，不需要派子智能体"}
    low = t.lower()
    hits = [w for w in _COMPLEX if w.lower() in low]
    if hits:
        return {"need": True, "reason": "含成体系产出 / 多步骤信号：" + "、".join(hits[:4])}
    if any(k in t for k in _SIMPLE) and len(t) <= 30:
        return {"need": False, "reason": "单一事实 / 单步操作，主智能体直接做更快"}
    if len(t) >= 60:
        return {"need": True, "reason": "描述较长，多半含多个子问题，建议拆成 ≥2 个子任务并行"}
    return {"need": False, "reason": "单一问题，主智能体直接处理即可"}


def on_user_task(text: str) -> dict | None:
    """用户发来一条任务：写「老板」消息 + 主智能体分诊结论。同一条 15 秒内不重复记。"""
    t = _clip(text, 300)
    if not t:
        return None
    try:
        # 去重：协作室输入框刚发过同一条（前端已写），就别再写一遍「老板」消息
        dup = False
        now = time.time()
        for m in recent(limit=12):
            if (m.get("sender") == "老板" and m.get("kind") == "user"
                    and m.get("text") == t and (now - float(m.get("t") or 0)) < 15):
                dup = True
                break
        if not dup:
            post("老板", "老板", t, kind="user")
        tr = triage(t)
        if tr.get("need"):
            line = "分诊：建议派子智能体分工 —— " + tr["reason"]
        else:
            line = "分诊：不需要派子智能体，主智能体直接做 —— " + tr["reason"]
        post("主智能体", "协调", line, kind="triage", meta=tr)
        return tr
    except Exception:                                       # noqa: BLE001
        logger.debug("collab_room on_user_task 失败", exc_info=True)
        return None
