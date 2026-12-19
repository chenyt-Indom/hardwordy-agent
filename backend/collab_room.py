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
         to: str = "", meta: dict | None = None, color: str = "") -> dict:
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
    if color:
        rec["color"] = _clip(color, 16)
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
        # ★ 2026-12-21（用户要求）：老板在协作室直接发话（没 @ 人）→ 有关员工回「收到！」；
        #   无关的不回。@ 了谁就只回给被 @ 的人（可以同时 @ 多个）。
        #   ⚠️ 只在「是任务」或「@ 了人」时才回 —— 闲聊 / 追问（「你好」「继续」）不刷屏。
        try:
            _ms = mention_names(t)
            if tr.get("need") or _ms:
                ack_mentions(t, _ms or None)
        except Exception:                                   # noqa: BLE001
            logger.debug("collab_room ack_mentions 失败", exc_info=True)
        return tr
    except Exception:                                       # noqa: BLE001
        logger.debug("collab_room on_user_task 失败", exc_info=True)
        return None


# =====================================================================
# 2026-12-21 协作室升级（用户要求）：
#   · 员工名册跨轮保留（同一个名字 = 同一个人：颜色 / 角色 / 分工 不因换任务而丢）
#   · 同首字的不同员工用不同颜色（按入职顺序取色，不按首字）
#   · 点击头像 @ 员工，可以同时 @ 多个
#   · 老板直接发消息（没 @ 人）→ 所有「有关」的员工回一句「收到！」，无关的不回
#   · 协作室记忆：最近的派活 / 交差 / 质检结论 + 账本教训（栽过的坑要能借鉴）
# =====================================================================

_ROSTER_LOCK = threading.Lock()

# 员工配色盘：按入职顺序依次取色 —— 所以「张三 / 张四」这种同首字的员工也是不同颜色
_PALETTE = [
    ("#7c3aed", "#ede9fe"), ("#0ea5e9", "#e0f2fe"), ("#10b981", "#d1fae5"),
    ("#f59e0b", "#fef3c7"), ("#ef4444", "#fee2e2"), ("#ec4899", "#fce7f3"),
    ("#14b8a6", "#ccfbf1"), ("#6366f1", "#e0e7ff"), ("#84cc16", "#ecfccb"),
    ("#f97316", "#ffedd5"), ("#06b6d4", "#cffafe"), ("#a855f7", "#f3e8ff"),
]

_STOP = set("的了是在和与及或把被对为就都也很还要会能可以这个那个我们你们他们请帮我给一份个有做写出到说问看想".split())


def roster_path() -> str:
    return os.path.join(_data_dir(), "sandbox", "roster.json")


def roster() -> list:
    """员工名册（跨任务保留）：[{name, role, task, deliverable, color, bg, tasks, last}]"""
    try:
        p = roster_path()
        if not os.path.exists(p):
            return []
        with open(p, "r", encoding="utf-8") as f:
            d = json.load(f)
        return d if isinstance(d, list) else []
    except Exception:                                       # noqa: BLE001
        logger.debug("collab_room 读名册失败", exc_info=True)
        return []


def _save_roster(items: list) -> None:
    try:
        p = roster_path()
        os.makedirs(os.path.dirname(p), exist_ok=True)
        tmp = p + ".tmp"
        with open(tmp, "w", encoding="utf-8") as f:
            json.dump(items, f, ensure_ascii=False, indent=1)
        os.replace(tmp, p)
    except Exception:                                       # noqa: BLE001
        logger.debug("collab_room 写名册失败", exc_info=True)


def _pick_color(items: list):
    used = {str(x.get("color") or "") for x in items}
    for c, bg in _PALETTE:
        if c not in used:
            return c, bg
    # 配色盘用完了 → 按人数生成新色相（保证仍然各不相同）
    try:
        import colorsys
        h = (len(items) * 0.137 + 0.11) % 1.0
        r, g, b = colorsys.hsv_to_rgb(h, 0.62, 0.78)
        return "#%02x%02x%02x" % (int(r * 255), int(g * 255), int(b * 255)), "#f1f5f9"
    except Exception:                                       # noqa: BLE001
        return "#64748b", "#f1f5f9"


def upsert_member(name: str, role: str = "", task: str = "",
                  deliverable: str = "", done: bool = False) -> dict:
    """登记一个员工（同名 → 复用同一个人：颜色 / 角色 / 累计任务数跨轮保留）。"""
    nm = _clip(name, 40)
    if not nm:
        return {}
    try:
        with _ROSTER_LOCK:
            items = roster()
            m = next((x for x in items if x.get("name") == nm), None)
            if not m:
                c, bg = _pick_color(items)
                m = {"name": nm, "color": c, "bg": bg, "tasks": 0}
                items.append(m)
            if role:
                m["role"] = _clip(role, 30)
            if task:
                m["task"] = _clip(task, 200)
            if deliverable:
                m["deliverable"] = _clip(deliverable, 200)
            if done:
                m["done"] = True
                m["tasks"] = int(m.get("tasks") or 0) + 1
            m["last"] = time.strftime("%m-%d %H:%M")
            _save_roster(items[-120:])
            return dict(m)
    except Exception:                                       # noqa: BLE001
        logger.debug("collab_room upsert_member 失败", exc_info=True)
        return {}


def member_color(name: str) -> str:
    nm = _clip(name, 40)
    for x in roster():
        if x.get("name") == nm:
            return str(x.get("color") or "")
    return ""


def mention_names(text: str) -> list:
    """从一句话里解析 @ 了谁（支持同时 @ 多个）。名字来自员工名册；也支持 @全员 / @all。"""
    t = str(text or "")
    out = []
    if re.search(r"@\s*(全员|所有人|全体|all)", t, re.I):
        for x in roster():
            nm = x.get("name") or ""
            if nm and nm not in out:
                out.append(nm)
        return out
    names = sorted([x.get("name") for x in roster() if x.get("name")], key=len, reverse=True)
    for nm in names:
        if ("@" + nm) in t and nm not in out:
            out.append(nm)
    return out


def _tokens(s: str) -> set:
    """把一句话切成关键词（英文/数字词 + 中文 2-gram），用来判断员工和这句话「有没有关」。"""
    s = str(s or "")
    toks = set(w.lower() for w in re.findall(r"[A-Za-z0-9_]{2,}", s))
    zh = re.sub(r"[^\u4e00-\u9fff]", " ", s)
    for seg in zh.split():
        if len(seg) == 1:
            toks.add(seg)
        for i in range(len(seg) - 1):
            toks.add(seg[i:i + 2])
    return {t for t in toks if t and t not in _STOP}


def relevant_members(text: str) -> list:
    """老板没 @ 任何人时，判断哪些员工跟这句话「有关」。

    按 名字 / 角色 / 分工任务 / 交付物 的关键词重合打分：
      · 有命中的 → 只让这些员工响应（无关的不响应）；
      · 一个都没命中 → 当作全体通知（在岗员工都响应）。
    """
    t = str(text or "")
    items = roster()
    if not items:
        return []
    tt = _tokens(t)
    hit = []
    for m in items:
        nm = m.get("name") or ""
        if not nm:
            continue
        if nm in t:
            hit.append(nm)
            continue
        mt = _tokens(" ".join([m.get("role") or "", m.get("task") or "",
                               m.get("deliverable") or ""]))
        if tt & mt:
            hit.append(nm)
    if not hit:
        return [m.get("name") for m in items if m.get("name")]
    return hit


def respond(text: str, mentions=None) -> list:
    """老板在群里发话 → 让相关员工回一句「收到！」。返回响应者名单。

    · @ 了谁 → 只有被 @ 的人回（可以同时 @ 多个）；
    · 没 @ 任何人 → 所有「有关」的员工回；无关的不回；
    · 谁都对不上 → 当作全体通知，在岗员工都回。
    """
    names = [str(x).strip() for x in (mentions or []) if str(x).strip()]
    if not names:
        names = relevant_members(text)
    known = {m.get("name") for m in roster() if m.get("name")}
    out = []
    for nm in names:
        if known and nm not in known:
            continue
        if nm in out:
            continue
        out.append(nm)
    for nm in out:
        m = next((x for x in roster() if x.get("name") == nm), {}) or {}
        post(nm, m.get("role") or "员工", "收到！", kind="ack", to="老板",
             color=str(m.get("color") or ""))
    return out


_LAST_ACK = {"text": "", "t": 0.0}


def ack_mentions(text: str, mentions=None) -> list:
    """去重版 respond：同一条消息 15 秒内只回一次（协作室发送 + 主对话入口都会触发）。"""
    key = _clip(text, 300)
    now = time.time()
    if not key:
        return []
    if _LAST_ACK["text"] == key and (now - _LAST_ACK["t"]) < 15:
        return []
    _LAST_ACK["text"] = key
    _LAST_ACK["t"] = now
    try:
        return respond(key, mentions)
    except Exception:                                       # noqa: BLE001
        logger.debug("collab_room respond 失败", exc_info=True)
        return []


def memory_text(max_msgs: int = 8, max_chars: int = 900) -> str:
    """协作室记忆：最近的派活 / 交差 / 质检结论 + 账本里的教训（栽过的坑要能借鉴）。

    给子智能体的系统提示用 —— 换了一轮任务也能接着上一轮的协作上下文干，不重复踩坑。
    """
    lines = []
    try:
        items = recent(limit=200)
        keep = [m for m in items if m.get("kind") in ("plan", "done", "review", "error", "summary")]
        for m in keep[-max_msgs:]:
            lines.append("· [%s] %s：%s" % (
                m.get("kind"), m.get("sender") or "?",
                " ".join(str(m.get("text") or "").split())[:110]))
    except Exception:                                       # noqa: BLE001
        logger.debug("collab_room memory_text 读消息失败", exc_info=True)
    out = ""
    if lines:
        out += "【协作室记忆（前几轮的派活 / 交差 / 质检结论）】\n" + "\n".join(lines) + "\n"
    try:
        from . import lessonloop as _ll
        h = _ll.hint(max_n=4, max_chars=500) or ""
        if h.strip():
            out += "\n【账本教训（以前栽过的坑，别再犯）】\n" + h.strip()[:500] + "\n"
    except Exception:                                       # noqa: BLE001
        logger.debug("collab_room memory_text 读教训失败", exc_info=True)
    return out[:max_chars] if max_chars else out
