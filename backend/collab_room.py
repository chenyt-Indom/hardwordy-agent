# -*- coding: utf-8 -*-
"""协作室（群聊）—— 主智能体、子智能体、监督员、老板（用户）在同一个群里各司其职。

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
    # 测试 / 模拟可以设 HARWORDY_SANDBOX_DATA 指向临时目录，避免污染真实协作室数据
    _env = os.environ.get("HARWORDY_SANDBOX_DATA", "").strip()
    if _env:
        return _env
    try:
        from . import config
        return str(config.data("data"))
    except Exception:                                       # noqa: BLE001
        return os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "data")


def room_path() -> str:
    return os.path.join(_data_dir(), "sandbox", "room.jsonl")


def _clip(v, n: int) -> str:
    return " ".join(str(v if v is not None else "").split())[:n]


def _file_max_id() -> int:
    """读 room.jsonl 尾部的最大 id（跨进程防重号用；只读末尾 8KB）。"""
    try:
        p = room_path()
        if not os.path.exists(p):
            return 0
        sz = os.path.getsize(p)
        with open(p, "rb") as f:
            f.seek(max(0, sz - 8192))
            tail = f.read().decode("utf-8", "ignore")
        mx = 0
        for line in tail.splitlines():
            line = line.strip()
            if not line:
                continue
            try:
                mx = max(mx, int(json.loads(line).get("id") or 0))
            except Exception:               # noqa: BLE001
                continue
        return mx
    except Exception:                       # noqa: BLE001
        return 0


def _next_id_locked() -> int:
    """调用方必须已持有 _LOCK。返回下一个消息 id。

    ★ 2026-12-22：写前对齐文件里的最大 id —— 实测两个进程同时写时 id 会重号
      （room.jsonl 里 311~319 写了两遍、行序也乱），这里每次对齐即可避免。
    """
    if not _SEQ["loaded"]:
        mx = 0
        p0 = room_path()
        if os.path.exists(p0):
            with open(p0, "r", encoding="utf-8", errors="ignore") as f:
                for line in f:
                    try:
                        mx = max(mx, int(json.loads(line).get("id") or 0))
                    except Exception:               # noqa: BLE001
                        continue
        _SEQ["id"] = mx
        _SEQ["loaded"] = True
    try:
        last = _file_max_id()
        if last > _SEQ["id"]:
            _SEQ["id"] = last
    except Exception:                       # noqa: BLE001
        pass
    _SEQ["id"] += 1
    return _SEQ["id"]


def _write_line(rec: dict) -> None:
    p = room_path()
    os.makedirs(os.path.dirname(p), exist_ok=True)
    with open(p, "a", encoding="utf-8") as f:
        f.write(json.dumps(rec, ensure_ascii=False) + "\n")


def post(sender: str, role: str, text: str, kind: str = "msg",
         to: str = "", meta: dict | None = None, color: str = "",
         gen_guard: int | None = None) -> dict:
    """往协作室写一条消息。绝不抛异常（写不进群消息不能打断主流程）。"""
    # ★ 2026-12-25：跑分会话（hwa_bench_*）一律不进协作室（不刷房间、不被协同流程干扰）
    try:
        _meta_txt = json.dumps(meta, ensure_ascii=False) if isinstance(meta, dict) else str(meta or "")
        _hay = ("%s|%s|%s" % (sender or "", to or "", _meta_txt)).lower()
        if "hwa_bench" in _hay or _BENCH_ON or "bench" in str(sender or "").lower():
            return {}
    except Exception:                                       # noqa: BLE001
        pass
    rec = {
        "id": 0,
        "t": round(time.time(), 3),
        "ts": time.strftime("%H:%M:%S"),
        "sender": _clip(sender or "成员", 30),
        "role": _clip(role or "", 20),
        # ★ 2026-12-22：完整指令（kind=order）要保留换行与全文，其余照旧压成一行
        # ★ 2026-12-24（用户要求）：重要产出（kind=done / summary）不折叠 —— 详细内容要完整保留
        "text": (str(text or "").strip()[:2000] if kind in ("order", "done", "summary", "ask")
                 else _clip(text or "", 600)),
        "kind": _clip(kind or "msg", 16),
        "to": _clip(to or "", 30),
    }
    if color:
        rec["color"] = _clip(color, 16)
    if isinstance(meta, dict) and meta:
        rec["meta"] = meta
    try:
        with _LOCK:
            if gen_guard is not None:
                # ★ 2026-12-21：世代号守卫 —— 调用方是旧轮次的线程（gen_guard != 当前世代号）→ 不写。
                #   修 1/30 复现的竞态：_alive() 检查通过后、这里落盘前，新任务 session_reset 把号 +1，
                #   旧线程仍写出一条 done 消息。★ 关键：bump 只拿 _GEN_LOCK 不拿 _LOCK，
                #   所以「校验 + 写入」必须在 _GEN_LOCK 内完成，才与 _write_gen 互斥。
                with _GEN_LOCK:
                    try:
                        if int(room_gen()) != int(gen_guard):
                            return None
                    except Exception:                       # noqa: BLE001
                        pass
                    rec["id"] = _next_id_locked()
                    _write_line(rec)
            else:
                rec["id"] = _next_id_locked()
                _write_line(rec)
    except Exception:                                       # noqa: BLE001
        logger.warning("collab_room 写入失败", exc_info=True)
    return rec


def edit_message(mid, text: str) -> dict | None:
    """★ 2026-12-23（用户要求）：老板发出去的指令还能改。

    追加一条 kind="edit" 的修订行（to=原消息 id），recent() 读的时候用它覆盖原消息正文。
    不重写 room.jsonl 的历史行 —— 仍然是 append-only。
    """
    t = str(text or "").strip()
    if not t:
        return None
    try:
        mid = int(mid)
    except Exception:                                       # noqa: BLE001
        return None
    rec = {
        "id": 0,
        "t": round(time.time(), 3),
        "ts": time.strftime("%H:%M:%S"),
        "sender": "老板",
        "role": "老板",
        "kind": "edit",
        "to": str(mid),
        "text": t[:1600],
    }
    try:
        with _LOCK:
            rec["id"] = _next_id_locked()
            _write_line(rec)
    except Exception:                                       # noqa: BLE001
        logger.warning("collab_room edit_message 写入失败", exc_info=True)
        return None
    return rec


# =====================================================================
# ★ 2026-12-22（用户要求）：协作室「实时流式」——
#   每个智能体（主 / 子 / 质检）的思考过程、实时工作、进度都要能一条条流式刷出来。
#   做法：同一 (sender, kind, scope) 的连续片段合并成**同一条**群消息：
#   第一条写正常消息（meta.stream=True），后续片段写 kind="patch" 的追加行，
#   recent() 读取时把它们拼回那条消息 → 前端轮询时看到它「实时变长」。
#   room.jsonl 仍是 append-only，不破坏已写的行。
# =====================================================================
_STREAM_LOCK = threading.Lock()
_STREAMS = {}           # (sender, kind, scope) -> {"id": int, "n": int, "t": float}
_STREAM_TTL = 6.0       # 同一段流超过 6 秒没新内容 → 下次另起一条
# ★ 2026-12-25：跑分静音开关（main.py 的跑分入口置 True 时，post() 一律不落盘）
_BENCH_ON = False


def set_bench_mode(on: bool = True) -> bool:
    """跑分期间静音协作室（True = 跑分中，post() 不写 room）。"""
    global _BENCH_ON
    _BENCH_ON = bool(on)
    return _BENCH_ON
_STREAM_MAX = 1800      # 单条流式消息最长字数（超了另起一条）


_STREAM_FLUSH_CHARS = 300     # ★ 2026-12-25 流式缓冲：累积满 300 字才写一条 patch
_STREAM_FLUSH_SEC = 1.5       #   或距上次落盘满 1.5 秒才写（防房间被 patch 行刷爆）


def _flush_stream_patch(st: dict, sender: str, role: str, now: float):
    """把 st['pend'] 缓冲的流式内容合并成一条 patch 写进协作室。调用方须持有 _STREAM_LOCK。"""
    buf = "".join(st.get("pend") or [])
    st["pend"] = []
    if not buf:
        return None
    rec = {"id": 0, "t": round(now, 3), "ts": time.strftime("%H:%M:%S"),
           "sender": sender, "role": role, "text": buf,
           "kind": "patch", "to": str(st["id"])}
    with _LOCK:
        rec["id"] = _next_id_locked()
        _write_line(rec)
    st["last_flush"] = now
    return rec


def stream_chunk(sender: str, role: str, text: str, kind: str = "think",
                 color: str = "", scope: str = "", max_len: int | None = None):
    """流式写一段（合并进同一条消息）。返回写入的 rec；失败返回 None。"""
    t = str(text or "")
    if not t.strip():
        return None
    try:
        sender = _clip(sender or "成员", 30)
        role = _clip(role or "", 20)
        kind = _clip(kind or "think", 16)
        scope = _clip(scope or "", 40)
        cap = int(max_len or _STREAM_MAX)
        now = time.time()
        key = (sender, kind, scope)
        with _STREAM_LOCK:
            st = _STREAMS.get(key)
            if st and (now - st["t"]) < _STREAM_TTL and st["n"] < cap:
                # ★ 2026-12-25：chunk 先进缓冲，满 300 字或满 1.5 秒才合并写一条 patch
                piece = t[:max(1, cap - st["n"])]
                st["n"] += len(piece)
                st["t"] = now
                st.setdefault("pend", []).append(piece)
                if (sum(len(x) for x in st["pend"]) >= _STREAM_FLUSH_CHARS
                        or (now - st.get("last_flush", 0.0)) >= _STREAM_FLUSH_SEC):
                    return _flush_stream_patch(st, sender, role, now)
                return None
            if st and st.get("pend"):
                # TTL 过期 / 已写满：先把没落盘的尾巴 flush 到旧消息上，避免丢字
                _flush_stream_patch(st, sender, role, now)
            rec = {"id": 0, "t": round(now, 3), "ts": time.strftime("%H:%M:%S"),
                   "sender": sender, "role": role, "text": t[:cap], "kind": kind,
                   "to": "", "meta": {"stream": True,
                                      "stream_key": "%s|%s|%s" % (sender, kind, scope)}}
            if color:
                rec["color"] = _clip(color, 16)
            with _LOCK:
                rec["id"] = _next_id_locked()
                _write_line(rec)
            _STREAMS[key] = {"id": rec["id"], "n": min(len(t), cap), "t": now,
                             "last_flush": now, "pend": [], "role": role}
            return rec
    except Exception:                                       # noqa: BLE001
        logger.debug("collab_room stream_chunk 失败", exc_info=True)
        return None


def stream_close(sender: str = "", kind: str = "", scope: str = "") -> None:
    """关掉某段流（下次同 sender 的流式内容另起一条消息）。空参数 = 全部关掉。"""
    try:
        with _STREAM_LOCK:
            if not sender and not kind and not scope:
                for _k, _st in list(_STREAMS.items()):
                    if _st.get("pend"):
                        _flush_stream_patch(_st, _k[0], _st.get("role", ""), time.time())
                _STREAMS.clear()
                return
            for k in list(_STREAMS.keys()):
                if ((not sender or k[0] == sender) and (not kind or k[1] == kind)
                        and (not scope or k[2] == scope)):
                    _st = _STREAMS.pop(k, None)
                    if _st and _st.get("pend"):
                        _flush_stream_patch(_st, k[0], _st.get("role", ""), time.time())
    except Exception:                                       # noqa: BLE001
        logger.debug("collab_room stream_close 失败", exc_info=True)


# 主智能体思考流（main.py 逐字吐 thinking → 这里节流合并后进协作室）
_MAIN_TH = {"buf": "", "last": 0.0, "lock": threading.Lock()}


def main_think(text: str, flush: bool = False) -> None:
    """主智能体的思考流 → 协作室（节流：攒满 120 字或隔 0.8 秒推一次）。"""
    try:
        with _MAIN_TH["lock"]:
            _MAIN_TH["buf"] += str(text or "")
            now = time.time()
            if not flush and len(_MAIN_TH["buf"]) < 120 and (now - _MAIN_TH["last"]) < 0.8:
                return
            buf = _MAIN_TH["buf"]
            _MAIN_TH["buf"] = ""
            _MAIN_TH["last"] = now
        if buf.strip():
            stream_chunk("主智能体", "协调", buf, kind="think", scope="main")
    except Exception:                                       # noqa: BLE001
        logger.debug("collab_room main_think 失败", exc_info=True)


def main_think_done() -> None:
    """主智能体这一轮思考结束 → 收尾 + 关流（下一轮另起一条）。"""
    try:
        main_think("", flush=True)
        stream_close("主智能体", "think", "main")
    except Exception:                                       # noqa: BLE001
        logger.debug("collab_room main_think_done 失败", exc_info=True)


def recent(limit: int = 300, since: int = 0, before: int = 0) -> list:
    """读最近的群消息；since>0 只返回 id > since 的；before>0 只返回 id < before 的（往前翻页）。

    ★ 2026-12-31（用户报：协作室消息随推移在前端消失）：room.jsonl 实测已 48MB / 15 万行 ——
      原来每次轮询都整份读一遍（慢），而且只回最后 limit 条 → 老消息被挤出窗口就「消失」。
      现在：① 只读文件尾部 6MB（够 1000+ 条）；② 支持 before 往前翻页；③ limit 上限 3000。
    """
    out = []
    try:
        p = room_path()
        if not os.path.exists(p):
            return []
        try:
            _sz = os.path.getsize(p)
        except Exception:                                   # noqa: BLE001
            _sz = 0
        # ★ 2026-12-31 修（独立复核员报「6MB 尾窗」漏洞）：往前翻页（before>0）时窗口放大到整个文件，
        #   否则翻到 6MB 之前就返回空（更早的消息还是看不到）；轮询（无 before）仍只读尾部 6MB，快。
        _tail = 6 * 1024 * 1024
        if before:
            _tail = max(_tail, _sz)
        with open(p, "rb") as f:
            if _sz > _tail:
                f.seek(_sz - _tail)
                f.readline()            # 丢掉被截断的半行
            _raw = f.read().decode("utf-8", "ignore")
        for line in _raw.splitlines():
            line = line.strip()
            if not line:
                continue
            try:
                o = json.loads(line)
            except Exception:                               # noqa: BLE001
                continue
            out.append(o)
    except Exception:                                       # noqa: BLE001
        logger.debug("collab_room 读取失败", exc_info=True)
    # ★ 2026-12-22：把流式追加行（kind=patch）拼回它所属的那条消息
    byid = {}
    merged = []
    for o in out:
        # ★ 2026-12-23（用户要求）：老板发出去的指令还能改 —— kind=edit 是修订行，
        #   读取时用它覆盖原消息正文（room.jsonl 仍是 append-only，不改已写的行）
        if o.get("kind") == "edit":
            tgt = byid.get(str(o.get("to") or ""))
            if tgt is not None:
                tgt["text"] = str(o.get("text") or "")
                _mt = tgt.get("meta") if isinstance(tgt.get("meta"), dict) else {}
                _mt["edited"] = True
                tgt["meta"] = _mt
            continue
        if o.get("kind") == "patch":
            tgt = byid.get(str(o.get("to") or ""))
            if tgt is not None:
                tgt["text"] = str(tgt.get("text") or "") + str(o.get("text") or "")
                tgt["t"] = o.get("t") or tgt.get("t")
            continue
        byid[str(o.get("id"))] = o
        merged.append(o)
    if since:
        merged = [o for o in merged if int(o.get("id") or 0) > int(since)]
    if before:
        merged = [o for o in merged if int(o.get("id") or 0) < int(before)]
    try:
        limit = max(1, min(3000, int(limit)))
    except Exception:                                       # noqa: BLE001
        limit = 300
    return merged[-limit:]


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


_HANDLED_LOCK = threading.Lock()
_LAST_HANDLED = {"text": "", "t": 0.0, "tr": None}

# ★ 2026-12-30（用户要求）：老板在协作室 @ 了谁 —— 这活必须交给被 @ 的员工干
#   （主智能体不许自己代答；见 main.py 的「老板点名」硬约束 + 代码层兜底）。
_MENTION_LOCK = threading.Lock()
_LAST_MENTION = {"text": "", "names": [], "t": 0.0}


def pending_mentions(text: str | None = None, max_age: float = 900.0) -> list:
    """老板最近一条消息 @ 了谁（给主智能体的「必须派给被 @ 的员工」硬约束用）。

    传 text 时只认「这条消息」点过名的（防止上一轮的 @ 串到下一轮）。
    """
    try:
        with _MENTION_LOCK:
            d = dict(_LAST_MENTION)
        if not d.get("names"):
            return []
        if time.time() - float(d.get("t") or 0) > max_age:
            return []
        if text is not None and _clip(text, 300) != d.get("text"):
            return []
        return list(d.get("names") or [])
    except Exception:                                       # noqa: BLE001
        return []


def on_user_task(text: str, mid: bool = False) -> dict | None:
    """用户发来一条任务：写「老板」消息 + 主智能体分诊结论。同一条 15 秒内不重复记。

    ★ 2026-12-23（用户要求）：mid=True = 用户是在**上一轮还没做完时**发来的调整指令 ——
      不重洗在岗名单（员工继续干）、不清记忆，主智能体按新要求调整任务。

    ★ 2026-12-20（修 bug）：同一条老板消息会被调用两次 —— 协作室 /room/send（带 mid）
      一次、主对话入口（不带 mid）又一次。第二次会重走「延续判定」，实测把刚在岗的
      员工误清空（「@主智能体 其他智能体怎么不见了？」那次）。这里做成幂等：
      同一条消息 30 秒内只处理一次，第二次直接返回上次的分诊结果。
    """
    t = _clip(text, 300)
    if not t:
        return None
    _now0 = time.time()
    with _HANDLED_LOCK:
        if _LAST_HANDLED.get("text") == t and _now0 - float(_LAST_HANDLED.get("t") or 0) < 30:
            return _LAST_HANDLED.get("tr")
        _LAST_HANDLED["text"] = t
        _LAST_HANDLED["t"] = _now0
        _LAST_HANDLED["tr"] = None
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
        # ★ 2026-12-30（用户要求）：老板 @ 了谁 → 记下来：这活必须交给被 @ 的员工干
        #   （主智能体不许自己代答；main.py 会把「老板点名」当硬约束挂给模型 + 兜底）。
        _ms0 = [n for n in mention_names(t) if n and n != "主智能体"]
        with _MENTION_LOCK:
            # 没 @ 人也覆盖掉上一条 —— 免得 900 秒内无参调用还能读到上一轮的 @ 名单
            _LAST_MENTION.update({"text": t, "names": _ms0, "t": time.time()})
        # ★ 2026-12-30 修（用户报：@ 员工发送后步骤显示「已中断」、智能体列表变空）：
        #   老板 @ 了员工 **而且上一轮员工还在跑** = 给在岗员工补一句要求 → 按「中途调整」处理：
        #   不走 prune_active（那会 _bump_gen 让还在跑的员工线程停手 → 步骤变「已中断」），
        #   也不洗在岗名单（被 @ 的员工必须留在岗）。
        #   ⚠️ 但若上一轮已经跑完（没有员工在跑），@ 了人只是新任务的抬头 →
        #      仍走正常判定：无关的照常撤下（prune_active 会因「名字命中 +10」把被 @ 的人留下）。
        # ★ 2026-12-31（用户要求）：**子智能体在跑时，老板在协作室发话一律不打断** ——
        #   原来只有「@ 了人」才按中途调整处理；没 @ 人时若判成新任务会走 prune_active
        #   → _bump_gen → 在跑的员工线程立刻停手（= 被打断）。现在只要还有员工在跑，
        #   一律 mid=True：不洗名单、不 bump gen，只把新要求转达（whisper）给在岗员工。
        if not mid:
            try:
                from . import subagent as _sa_run0
                if _sa_run0.active_runs() > 0:
                    mid = True
            except Exception:                               # noqa: BLE001
                logger.debug("collab_room 判断子智能体是否在跑失败", exc_info=True)
        if not mid and _ms0:
            try:
                from . import subagent as _sa_run
                _running = _sa_run.active_runs() > 0
            except Exception:                               # noqa: BLE001
                _running = False
            if _running:
                mid = True
        # ★ 2026-12-22（用户要求）：**一开始只有主智能体** —— 新任务开始时在岗名单清零
        #   （只留主智能体），并让上一轮还在跑的员工线程立刻作废（世代号 +1）。
        if mid:
            # ★ 2026-12-23：中途调整 —— 保留上一轮的记忆与在岗员工，不洗牌
            post("主智能体", "协调",
                 "收到老板的中途调整：不重洗在岗名单，上一轮的记忆和已完成的情况都保留；"
                 "我按新要求调整任务，接着把事做完。", kind="whisper")
        # ★ 2026-12-27（用户要求）：不再「一开始就清空」—— 先由主智能体判断这句是不是
        #   上一轮对话的延续：是延续 → 不清空（在岗员工接着干）；与上一轮无关 → 立刻清空。
        _cv = {}
        _pr = None
        if not mid:
            _cv = continuation_verdict(t)
            if _cv.get("continued"):
                post("主智能体", "协调",
                     "先判断：这句是上一轮对话的延续（%s）→ 不清空在岗名单，员工接着干。"
                     % _cv.get("reason"),
                     kind="think", meta={"continued": True, "score": _cv.get("score"),
                                         "vec": _cv.get("vec"), "cov": _cv.get("cov")})
            elif looks_new_task(t):
                # ★ 2026-12-30（用户要求）：**不再整张在岗名单清空** —— 跟这次任务无关的撤下，
                #   还有用的留下；要新的人手照常派（spawn_subagents / @ 他 = 新增）。
                _pr = prune_active(t)
                post("主智能体", "协调",
                     "先判断：与上一轮无关（%s）→ 不整张清空：撤下跟这次无关的（%s），"
                     "还能用的留下（%s）；上一轮还在跑的旧线程停手。"
                     "要新的人手照常派（spawn_subagents 新增）。"
                     % (_cv.get("reason"),
                        "、".join(_pr.get("dropped") or []) or "无",
                        "、".join(_pr.get("kept") or []) or "无"),
                     kind="session", meta={"continued": False, "score": _cv.get("score"),
                                           "kept": _pr.get("kept") or [],
                                           "dropped": _pr.get("dropped") or []})
        # ★ 2026-12-20（用户报 bug）：判成「延续 / 中途调整」时以前完全不清点 ——
        #   上一轮遗留的无关员工（查景点 / 查交通…）就一直挂在名单里。这里补一次轻量清点。
        # ★ 2026-12-20（复核员查出的存量失败 test_pendq_mid_20261223）：
        #   中途调整（mid=True）**不撤任何人** —— 老板正在改需求，在岗员工要留着接着干；
        #   轻量清点只在「判成上一轮延续」时做（mid 时 _cv 是空 dict，条件自然不成立）。
        # ★ 2026-12-20（本轮）：不再只在「判成延续」时才清点 —— 只要不是中途调整，
        #   每一轮开局都做一次关联度清点（延续 / 既不新也不旧 两种情况都清）；
        #   判成新任务的走上面的 prune_active，同样按关联度撤无关的。
        # ★ 2026-12-21 修复（复杂场景验证⑧ 抓到）：@主智能体 的疑问句是**提问**，不是任务 ——
        #   前面 looks_new_task 已判它「不是新任务」，但这里又会掉进 sweep_active 把对不上词
        #   的在岗员工撤光（实测：在岗「复核员」被清成只有主智能体）。提问一律不清点。
        _ask_main = (str(t).strip().startswith("@主智能体")
                     and str(t).strip().endswith(("？", "?")))
        if (not mid) and (not _ask_main) and (_cv.get("continued") or not looks_new_task(t)):
            try:
                _sw = sweep_active(t)
                if _sw.get("dropped"):
                    post("主智能体", "协调",
                         "清点子智能体清单（%s）：撤下跟这次任务完全对不上的 %s；留下 %s。"
                         % ("延续" if _cv.get("continued") else "本轮",
                            "、".join(_sw["dropped"]),
                            "、".join(_sw["kept"]) or "无"),
                         kind="session", meta={"pruned": _sw["dropped"], "sweep": True})
            except Exception:                               # noqa: BLE001
                logger.debug("collab_room sweep_active 失败", exc_info=True)
        # ★ 2026-12-22（用户要求）：**不再把名册里的老员工自动拉上岗** ——
        #   派不派、派谁、人数、详细分工，全部由主模型按本次任务决定（spawn_subagents 时才登记）；
        #   名册只当参考（「以前有过类似员工」），绝不自动 add_active。
        picked = []
        hints = pick_members(t, tr)
        if mid:
            if _ms0:
                think = ("思考：老板这条 @ 了 %s（中途调整）—— 这活交给被 @ 的员工干"
                         "（spawn_subagents，name 用原名），我不自己代答；在岗员工继续干、"
                         "上一轮的记忆和已完成的情况都保留。" % "、".join(_ms0))
            else:
                think = ("思考：这是老板的中途调整（%s）—— 在岗的员工继续干、不重新招人，"
                         "上一轮的记忆和已完成的情况都保留；我按新要求调整任务。" % tr["reason"])
        elif _cv.get("continued"):
            think = ("思考：这是上一轮的延续（%s）—— 在岗员工继续干、不清空；"
                     "要不要加人 / 调分工，由我按这条要求定（%s）。"
                     % (_cv.get("reason"), tr["reason"]))
            if _ms0:
                think += ("老板这条 @ 了 %s —— 这活交给被 @ 的员工干"
                          "（spawn_subagents，name 用原名），我不自己代答。"
                          % "、".join(_ms0))
        elif _ms0:
            think = ("思考：老板这条 @ 了 %s —— 这活必须交给被 @ 的员工干"
                     "（spawn_subagents，name 用原名），我不自己代答；派完等它交差再汇总。"
                     % "、".join(_ms0))
        elif tr.get("need"):
            think = ("思考：这次需要分工（%s）。%s；要不要派人、派几个、叫什么名字、"
                     "各自负责什么，由我按这次任务重新定%s。"
                     % (tr["reason"],
                        ("在岗还有：%s" % "、".join(_pr.get("kept") or []))
                        if _pr and _pr.get("kept") else "在岗目前只有我",
                        ("（名册里有过旧员工可参考：%s —— 不自动上岗，分工要按本次重写）"
                         % "、".join(hints)) if hints else ""))
        else:
            think = "思考：不需要派员工（%s）—— 我自己处理，不打扰任何人。" % tr["reason"]
        post("主智能体", "协调", think, kind="think",
             meta={"need": bool(tr.get("need")), "picked": picked})
        post("主智能体", "协调", "分诊：" + tr["reason"], kind="triage", meta=tr)
        # ★ 2026-12-21（用户要求）：老板在协作室直接发话（没 @ 人）→ 有关员工回「收到！」；
        #   无关的不回。@ 了谁就只回给被 @ 的人（可以同时 @ 多个）。
        #   ⚠️ 只在「是任务」或「@ 了人」时才回 —— 闲聊 / 追问（「你好」「继续」）不刷屏。
        try:
            _ms = mention_names(t)
            # ★ 2026-12-31（用户要求）：中途指令（mid）没 @ 人 → 全体在岗员工 + 主智能体回「收到！」
            if mid or tr.get("need") or _ms or picked:
                ack_mentions(t, _ms or None, all_active=bool(mid and not _ms))
        except Exception:                                   # noqa: BLE001
            logger.debug("collab_room ack_mentions 失败", exc_info=True)
        with _HANDLED_LOCK:
            if _LAST_HANDLED.get("text") == t:
                _LAST_HANDLED["tr"] = tr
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


# ★ 2026-12-23（用户要求 · 分组调度）：名册新增「层级 / 分组 / 直接上级 / 实时状态」字段
_TIERS = ("main", "lead", "member", "staff")
_STATES = ("run", "wait", "standby")
_STATE_LABEL = {"run": "运行中", "wait": "等待中", "standby": "待机中"}


def _norm_member(m: dict) -> dict:
    """给名册条目补齐新字段（老条目也补，向后兼容）：tier / group / lead / doing / doing_at / state / wait_for。"""
    if not isinstance(m, dict):
        return m
    nm = str(m.get("name") or "").strip()
    _is_main = nm == "主智能体"
    if str(m.get("tier") or "") not in _TIERS:
        m["tier"] = "main" if _is_main else "member"
    if m.get("group") is None:
        m["group"] = ""
    if _is_main and not str(m.get("group") or "").strip():
        m["group"] = "指挥"
    if m.get("lead") is None:
        m["lead"] = ""
    if m.get("doing") is None:
        m["doing"] = ""
    if m.get("doing_at") is None:
        m["doing_at"] = 0.0
    st = str(m.get("state") or "")
    if st not in _STATES:
        st = "run" if _is_main else ("standby" if m.get("standby") else "run")
    m["state"] = st
    if m.get("wait_for") is None:
        m["wait_for"] = ""
    if st == "wait" and not str(m.get("wait_for") or "").strip():
        m["wait_for"] = "等待上级决策"
    if st == "standby" and not str(m.get("wait_for") or "").strip():
        m["wait_for"] = "备用待命：上级已判定暂无任务（随时可再派活）"
    return m


def roster() -> list:
    """员工名册（跨任务保留）：[{name, role, task, deliverable, color, bg, tasks, last,
    tier, group, lead, doing, doing_at, state, wait_for}]"""
    try:
        p = roster_path()
        if not os.path.exists(p):
            return []
        with open(p, "r", encoding="utf-8", errors="ignore") as f:
            d = json.load(f)
        return [_norm_member(x) for x in d if isinstance(x, dict)] if isinstance(d, list) else []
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


def _eid_next(items: list) -> str:
    """下一个工号：EMP-01 / EMP-02 …（按名册里现有最大号 +1）。"""
    mx = 0
    for x in (items or []):
        m = re.match(r"EMP-(\d+)$", str(x.get("eid") or ""))
        if m:
            mx = max(mx, int(m.group(1)))
    return "EMP-%02d" % (mx + 1)


def ensure_eids() -> dict:
    """★ 2026-12-21（用户要求）：给每个员工发一个**稳定工号**（EMP-01…）——
    同名永远同号、撤下再招回来号不变（存在名册里）；返回 {名字: 工号}。"""
    try:
        with _ROSTER_LOCK:
            items = roster()
            ch = False
            for x in items:
                if x.get("name") and not x.get("eid"):
                    x["eid"] = _eid_next(items)
                    ch = True
            if ch:
                _save_roster(items[-120:])
            return {str(x.get("name") or ""): str(x.get("eid") or "")
                    for x in items if x.get("name")}
    except Exception:                                       # noqa: BLE001
        logger.debug("collab_room ensure_eids 失败", exc_info=True)
        return {}


def upsert_member(name: str, role: str = "", task: str = "",
                  deliverable: str = "", done: bool = False,
                  gen: int | None = None,
                  group: str = "", lead: str = "", tier: str = "") -> dict:
    """登记一个员工。

    ★ 2026-12-22（用户要求）：重新调用老员工也要**按本次任务重新分工** ——
      角色 / 分工 / 交付物一律以本次 spawn 给的为准（覆盖旧配置，不再沿用上次的）；
      只保留「同一个人」的身份信息：颜色、累计任务数。
    ★ 2026-12-23（用户要求 · 分组调度）：新增可选 group / lead / tier ——
      不传（空）则保持名册里的旧值，所有旧调用不受影响。
    """
    nm = _clip(name, 40)
    if not nm:
        return {}
    try:
        with _ROSTER_LOCK:
            items = roster()
            m = next((x for x in items if x.get("name") == nm), None)
            if not m:
                c, bg = _pick_color(items)
                m = {"name": nm, "color": c, "bg": bg, "tasks": 0, "eid": _eid_next(items),
                     "tier": "main" if nm == "主智能体" else "member",
                     "group": "指挥" if nm == "主智能体" else "",
                     "lead": "", "doing": "", "doing_at": 0.0,
                     "state": "run", "wait_for": ""}
                items.append(m)
            if not m.get("eid"):
                m["eid"] = _eid_next(items)      # 老条目补发工号（同名同号，之后不再变）
            m["role"] = _clip(role, 30) or "成员"
            m["task"] = _clip(task, 200)
            m["deliverable"] = _clip(deliverable, 200)
            # ★ 2026-12-23（用户要求 · 分组调度）：分组 / 直接上级 / 层级（不传则不动旧值）
            if group and str(group).strip():
                m["group"] = _clip(group, 20)
            if lead and str(lead).strip():
                m["lead"] = _clip(lead, 40)
            if str(tier or "") in _TIERS:
                m["tier"] = str(tier)
            if gen is not None:
                m["gen"] = int(gen)
                # ★ 2026-12-20（用户要求）：记下「本轮真的被派出去干过活」的世代号 ——
                #   干过活的员工，哪怕后面用不上他了，也不许说「跟这件事无关」把他撤掉。
                m["served_gen"] = int(gen)
                m.pop("standby", None)      # 又被派活了 → 结束待机、上岗干活
                if str(m.get("state") or "") in ("", "standby"):
                    m["state"] = "run"       # 上岗干活：状态同步成「运行中」
            if done:
                m["done"] = True
                m["tasks"] = int(m.get("tasks") or 0) + 1
            m["last"] = time.strftime("%m-%d %H:%M")
            _save_roster(items[-120:])
            return dict(m)
    except Exception:                                       # noqa: BLE001
        logger.debug("collab_room upsert_member 失败", exc_info=True)
        return {}


def set_member_activity(name: str, doing=None, state=None, wait_for=None,
                        group=None, lead=None, tier=None) -> dict:
    """★ 2026-12-23（用户要求 · 分组调度）：实时更新某位员工的「正在干的事 / 状态 / 在等谁 / 组 / 上级 / 层级」。

    · 只改传入的非 None 字段，写 doing_at=time.time() 并落盘名册；
    · state: "run" 在干 | "wait" 等某个环节/某人 | "standby" 任务完成待机中；
      state=="wait" 但 wait_for 为空 → 自动补「等待上级决策」；
      离开 wait（改成 run/standby 且没传 wait_for）→ 清掉过期的 wait_for；
    · 员工不在名册里 → 自动建一条最小记录（工号 / 配色照常发）。
    """
    nm = _clip(name, 40)
    if not nm:
        return {}
    try:
        with _ROSTER_LOCK:
            items = roster()
            m = next((x for x in items if str(x.get("name") or "") == nm), None)
            if not m:
                c, bg = _pick_color(items)
                m = {"name": nm, "color": c, "bg": bg, "tasks": 0, "eid": _eid_next(items),
                     "role": "协调员" if nm == "主智能体" else "成员",
                     "task": "", "deliverable": "",
                     "tier": "main" if nm == "主智能体" else "member",
                     "group": "指挥" if nm == "主智能体" else "",
                     "lead": "", "doing": "", "doing_at": 0.0, "state": "run", "wait_for": ""}
                items.append(m)
            if not m.get("eid"):
                m["eid"] = _eid_next(items)
            if doing is not None:
                m["doing"] = _clip(doing, 60)
            if group is not None:
                m["group"] = _clip(group, 20)
            if lead is not None:
                m["lead"] = _clip(lead, 40)
            if tier is not None and str(tier) in _TIERS:
                m["tier"] = str(tier)
            if wait_for is not None:
                m["wait_for"] = _clip(wait_for, 80)
            if state is not None:
                st = str(state).strip().lower()
                if st in _STATES:
                    m["state"] = st
                    if st == "standby":
                        m["standby"] = True
                    elif st in ("run", "wait"):
                        m.pop("standby", None)
                    if st in ("run", "standby") and wait_for is None:
                        m["wait_for"] = ""      # 不再等了 → 清掉过期的等待说明
            if str(m.get("state") or "") not in _STATES:
                m["state"] = "standby" if m.get("standby") else "run"
            if str(m.get("tier") or "") not in _TIERS:
                m["tier"] = "main" if nm == "主智能体" else "member"
            if m["state"] == "wait" and not str(m.get("wait_for") or "").strip():
                m["wait_for"] = "等待上级决策"
            # ★ 2026-12-23（用户要求）：待机/备用也必须写清「在等什么」——
            #   备用 = 上级已判定暂时用不上，随时可再派活；不许空着让人看不出在干嘛。
            if m["state"] == "standby" and not str(m.get("wait_for") or "").strip():
                m["wait_for"] = "备用待命：上级已判定暂无任务（随时可再派活）"
            m["doing_at"] = time.time()
            m["last"] = time.strftime("%m-%d %H:%M")
            _save_roster(items[-120:])
            return dict(m)
    except Exception:                                       # noqa: BLE001
        logger.debug("collab_room set_member_activity 失败", exc_info=True)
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
        # ★ 2026-12-30 修：@全员 = **本轮在岗的人**，不是整份名册（名册里还有早就下线的旧员工）
        _all_ = [n for n in active_members() if n and n != "主智能体"] or \
                [x.get("name") for x in roster() if x.get("name")]
        for nm in _all_:
            if nm and nm not in out:
                out.append(nm)
        return out
    names = sorted([x.get("name") for x in roster() if x.get("name")], key=len, reverse=True)
    for nm in names:
        if ("@" + nm) in t and nm not in out:
            out.append(nm)
    # ★ 2026-12-21（用户要求）：也支持直接 @工号（如 @EMP-02）→ 解析成对应员工
    for x in roster():
        eid = str(x.get("eid") or "")
        nm = str(x.get("name") or "")
        if eid and nm and nm not in out and re.search(r"@\s*" + re.escape(eid), t, re.I):
            out.append(nm)
    return out


# ★ 2026-12-20（用户要求）：「只要有一点点关联就留下、完全八竿子打不着就删」——
#   但「一份 / 结果 / 帮我」这类词**不构成任何关联**（实测：员工交付物写「一份结果」，
#   就把「帮我写一份新能源汽车市场分析报告」判成「有关」→ 无关员工撤不掉）。
#   只过滤纯口头/量词类 2-gram，专题词（报告/方案/代码/交通…）一律保留。
_FILLER = {
    "一份", "一个", "一些", "一下", "这个", "那个", "这些", "那些", "帮我", "我的", "你的",
    "我们", "你们", "他们", "结果", "内容", "东西", "问题", "情况", "什么", "怎么", "可以",
    "需要", "要求", "然后", "因为", "所以", "如果", "但是", "还是", "或者", "以及", "关于",
    "进行", "包括", "比如", "例如", "就是", "不是", "没有", "已经", "现在", "今天", "明天",
    "时候", "方面", "相关", "具体", "主要", "基本", "各种", "所有", "全部", "这次", "本次",
    # ★ 2026-12-20（修 bug：无关员工撤不掉）：员工 task 开头统一带的「共同约束」样板词 ——
    #   实测让 7 位员工对任何含「任务 / 智能体」的话都拿 4 分（≥1 就留下）→ 清点永远「撤下 无」。
    "主智", "智能", "能体", "任务", "子任", "务共", "员工", "分工", "清单", "老板",
    "共同", "约束", "统一", "给定", "必须", "一致", "遵守", "交付", "付物", "本轮",
}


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
    return {t for t in toks if t and t not in _STOP and t not in _FILLER}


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
        # ★ 2026-12-20（审校发现口径不齐）：这里也要剥掉【共同约束】样板，
        #   跟 _member_score 保持同一口径（否则样板词照样让无关员工被判「有关」）。
        _mt = re.sub(r"【[^】]*】", " ", " ".join([m.get("role") or "", m.get("task") or "",
                                                  m.get("deliverable") or ""]))
        mt = _tokens(_mt)
        if tt & mt:
            hit.append(nm)
    # ★ 2026-12-22（用户要求）：一个都没命中 → **不再当作全体通知**（那会让无关员工也介入）。
    #   这种情况返回空，由 respond 兜底成「主智能体自己回收到」。
    return hit


def respond(text: str, mentions=None, all_active: bool = False) -> list:
    """老板在群里发话 → 让**在岗且相关**的员工回一句「收到！」。返回响应者名单。

    ★ 2026-12-31（用户要求）：all_active=True（老板中途发指令、没 @ 人）→
      **全体在岗员工 + 主智能体**都回「收到！」（指令也是发给全体的）。

    2026-12-22（用户要求）：
    · 一开始只有主智能体；没在岗的旧员工不介入、不回「收到！」；
    · @ 了谁 → 只有被 @ 的人回（可同时 @ 多个；被 @ 的临时招进在岗名单）；
    · 没 @ → 只让「本轮在岗」的员工里跟这条指令有关的回；
    · 一个都没有 → 主智能体自己回「收到！」，代表接下这条指令。
    """
    names = [str(x).strip() for x in (mentions or []) if str(x).strip()]
    known = {m.get("name") for m in roster() if m.get("name")}
    act = active_members()
    if names:
        out = []
        for nm in names:
            if nm == "主智能体":
                if nm not in out:
                    out.append(nm)
                continue
            if known and nm not in known:
                # ★ 2026-12-23（用户要求）：@ 了谁都必须有回应，不能不理睬 ——
                #   名字不在名册 → 主智能体当场说明（不静默跳过）。
                try:
                    post("主智能体", "协调",
                         "老板 @ 的「%s」不在员工名册里 —— 没找到这个智能体。"
                         "你是想 @ 别的名字，还是要新招一位叫「%s」的？" % (nm, nm),
                         kind="msg", to="老板")
                except Exception:                           # noqa: BLE001
                    logger.debug("collab_room @未知名回应失败", exc_info=True)
                continue
            add_active(nm)                      # 被老板点名 → 招进来
            if nm not in out:
                out.append(nm)
    elif all_active:
        # ★ 2026-12-31（用户要求）：老板中途发指令没 @ 人 → 全体在岗员工 + 主智能体
        out = [n for n in act if n]
    else:
        # 只在「在岗员工」里挑相关的；不在岗的旧员工不打扰
        rel = relevant_members(text)
        out = [n for n in rel if n in act]
    if not out:
        out = ["主智能体"]
    for nm in out:
        if nm == "主智能体":
            post("主智能体", "协调", "收到！这条我接下。", kind="ack", to="老板")
            continue
        m = next((x for x in roster() if x.get("name") == nm), {}) or {}
        post(nm, m.get("role") or "员工", "收到！", kind="ack", to="老板",
             color=str(m.get("color") or ""))
    # ★ 2026-12-31（用户要求）：被 @ 的员工**不能只回「收到！」** —— 还要**另起一条**回应老板的
    #   内容（我怎么理解 / 接下来怎么调整）；要主智能体协调的 → 主智能体偷听到就调度。
    #   只对「被 @ 的人」做（没 @ 人的全员通知不刷屏）。
    if names:
        try:
            from . import subagent as _sa_br
            _sa_br.boss_reply_async([n for n in out if n != "主智能体"], text)
            # ★ 2026-12-23（用户要求）：@ 了主智能体也一样 —— 不能只回「收到！这条我接下。」
            if "主智能体" in out:
                _sa_br.main_boss_reply_async(text)
        except Exception:                                   # noqa: BLE001
            logger.debug("collab_room boss_reply_async 失败", exc_info=True)
    return out


_LAST_ACK = {"text": "", "t": 0.0}


def ack_mentions(text: str, mentions=None, all_active: bool = False) -> list:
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
        return respond(key, mentions, all_active=all_active)
    except Exception:                                       # noqa: BLE001
        logger.debug("collab_room respond 失败", exc_info=True)
        return []


def memory_text(max_msgs: int = 8, max_chars: int = 900,
                with_lesson: bool = True) -> str:
    """协作室记忆：最近的派活 / 交差 / 质检结论 + 账本里的教训（栽过的坑要能借鉴）。

    给子智能体的系统提示用 —— 换了一轮任务也能接着上一轮的协作上下文干，不重复踩坑。

    ⚠️ 2026-12-21：`with_lesson=False` 时不附「账本教训」那一段。
    主智能体的系统提示里**已经**单独注入了 lessonloop.hint()（main.py 的
    `_lesson_ctx`），这里再附一次就是**同一段教训进用户消息两遍** —— 实测
    一次 build 调了 2 次 hint()，教训正文重复 ~500 字，且让
    test_lesson_visibility 的「两段不同教训 → 两次 build 必须不同」断言挂掉。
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
        if with_lesson:
            from . import lessonloop as _ll
            h = _ll.hint(max_n=4, max_chars=500) or ""
            if h.strip():
                out += ("\n【账本教训（以前栽过的坑，别再犯）】\n"
                        + h.strip()[:500] + "\n")
    except Exception:                                       # noqa: BLE001
        logger.debug("collab_room memory_text 读教训失败", exc_info=True)
    return out[:max_chars] if max_chars else out


# =====================================================================
# 2026-12-22 协作室升级（用户要求）：
#   · 一开始只有主智能体：新任务开始时「在岗名单」清零，员工按需一个个招进来
#     （员工名册 roster + 协作室记忆跨轮保留，招回来还是同一个人、记得以前的事）
#   · 先思考有没有关 → 再决定谁收到：无关员工不介入、不回「收到！」
#   · 开会：自动触发（主智能体主持开工会议，员工发言，主智能体裁决授权）
# =====================================================================

_ACTIVE_LOCK = threading.Lock()
_ACTIVE_DEFAULT = ["主智能体"]

_ACK_LIKE = re.compile(r"^(继续|接着|好|好的|可以|行|嗯|谢谢|收到|ok|okay)[!！。.~～\s]*$", re.I)


_GEN_LOCK = threading.Lock()


def gen_path() -> str:
    """任务世代号：每次新任务开始 +1 —— 上一轮的员工线程看到号变了就立刻停手、不再说话。"""
    return os.path.join(_data_dir(), "sandbox", "room_gen.txt")


_GEN_LAST = {"v": None}      # 最近一次成功读到的世代号（读失败时回退用，绝不返回 0 冒充）


def _write_gen(n: int) -> None:
    """原子写世代号（先写 .tmp 再 os.replace）—— 并发读者永远读不到空文件。"""
    p = gen_path()
    os.makedirs(os.path.dirname(p), exist_ok=True)
    tmp = p + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        f.write(str(int(n)))
    os.replace(tmp, p)
    _GEN_LAST["v"] = int(n)


def room_gen() -> int:
    """读任务世代号。

    ★ 2026-12-30 修（并发读写竞态 → 子智能体被误判「已中止」）：
      写的一方原来是 open(p,"w") 先截断再写，读者可能正好读到空文件 → int("") 抛异常
      → 原来返回 0 → 正在跑的子智能体的 `_alive()` 判成「已被新任务取代」→ 整批瞬间中止。
      实测并发 3000 次读里读到 0 有 73 次。
      现在：① 写改成原子替换（见 _write_gen）；② 读失败时回退到上次读到的值，不返回 0。
    """
    try:
        p = gen_path()
        if os.path.exists(p):
            with open(p, "r", encoding="utf-8", errors="ignore") as f:
                raw = str(f.read()).strip()
            if raw:
                v = int(raw)
                _GEN_LAST["v"] = v
                return v
    except Exception:                                       # noqa: BLE001
        logger.debug("collab_room 读世代号失败", exc_info=True)
    if _GEN_LAST["v"] is not None:
        return int(_GEN_LAST["v"])
    return 0


def cancelled_path() -> str:
    """被撤下的员工（带撤下时间戳）：他的线程看到后立刻停手。"""
    return os.path.join(_data_dir(), "sandbox", "room_cancelled.json")


def _load_cancelled() -> dict:
    try:
        p = cancelled_path()
        if os.path.exists(p):
            with open(p, "r", encoding="utf-8", errors="ignore") as f:
                d = json.load(f)
            if isinstance(d, dict):
                return d
    except Exception:                                       # noqa: BLE001
        logger.debug("collab_room 读撤下记录失败", exc_info=True)
    return {}


def _save_cancelled(d: dict) -> None:
    try:
        p = cancelled_path()
        os.makedirs(os.path.dirname(p), exist_ok=True)
        tmp = p + ".tmp"
        with open(tmp, "w", encoding="utf-8") as f:
            json.dump(d, f, ensure_ascii=False)
        os.replace(tmp, p)
    except Exception:                                       # noqa: BLE001
        logger.debug("collab_room 写撤下记录失败", exc_info=True)


def _rec_of(v) -> dict:
    """撤下记录归一化：{name: {"seq": 撤下次数, "t": 撤下时间, "r": 重新上岗时间}}。"""
    if isinstance(v, dict):
        try:
            return {"seq": int(v.get("seq") or 0), "t": float(v.get("t") or 0),
                    "r": float(v.get("r") or 0)}
        except Exception:                                   # noqa: BLE001
            return {"seq": 0, "t": 0.0, "r": 0.0}
    # ★ 2026-12-20 修：从没被撤下过（记录里没这个人 / 值为空 / 0）→ seq=0。
    #   原来走下面 float(v or 0) 分支返回 seq=1，把「没撤下过」当成「撤过 1 次」：
    #   主智能体不在 _seq0 里 → _alive("主智能体") 永远 False → 收尾 summary 写不进协作室。
    try:
        ts = float(v or 0)
    except Exception:                                       # noqa: BLE001
        return {"seq": 0, "t": 0.0, "r": 0.0}
    if ts <= 0:
        return {"seq": 0, "t": 0.0, "r": 0.0}
    return {"seq": 1, "t": ts, "r": 0.0}


def cancel_members(names) -> None:
    """员工被撤下（prune / sweep / 清点）→ 记下时间戳 + 撤下次数：他还在跑的线程立刻停手，
    不再往协作室写消息、不再调模型 —— 名单和协作室必须一致。

    ★ seq（累计撤下次数）是关键：线程开工时记下当时的 seq，运行中 seq 变大了 = 被撤下过。
      只比时间戳不行 —— 员工重新上岗后，同一世代里的老线程会「复活」继续跑（复核员指出的漏洞）。
    """
    ns = [str(x).strip() for x in (names or []) if str(x).strip()]
    if not ns:
        return
    d = _load_cancelled()
    now = time.time()
    for n in ns:
        rec = _rec_of(d.get(n))
        rec["seq"] = int(rec.get("seq") or 0) + 1
        rec["t"] = now
        rec["r"] = 0.0
        d[n] = rec
    _save_cancelled(d)


def cancel_seq(name: str) -> int:
    """这位员工「被撤下」的累计次数 —— 线程开工时记下它，运行中变大了就是被撤下了。"""
    try:
        return int(_rec_of(_load_cancelled().get(str(name or "").strip())).get("seq") or 0)
    except Exception:                                       # noqa: BLE001
        return 0


def is_cancelled(name: str, since: float = 0.0) -> bool:
    """name 是否在 since 之后被撤下（且之后没重新上岗）。"""
    nm = str(name or "").strip()
    if not nm:
        return False
    try:
        rec = _rec_of(_load_cancelled().get(nm))
        if rec["r"] and rec["r"] >= float(since or 0):
            return False                    # 重新上岗之后才启动的批次，不算被撤下
        return rec["t"] > 0 and rec["t"] >= float(since or 0) - 0.001
    except Exception:                                       # noqa: BLE001
        return False


def clear_cancelled(name: str) -> None:
    """员工重新上岗（本轮又被派活）→ 记「重新上岗时间」。
    ⚠️ seq 不回退 —— 老线程（被撤下的那批）仍然永久停手，不会因为同名员工重新上岗而复活。"""
    nm = str(name or "").strip()
    if not nm:
        return
    d = _load_cancelled()
    if nm in d:
        rec = _rec_of(d.get(nm))
        rec["r"] = time.time()
        d[nm] = rec
        _save_cancelled(d)


def active_path() -> str:
    return os.path.join(_data_dir(), "sandbox", "room_active.json")


def active_members() -> list:
    """本轮在岗名单（默认只有主智能体）。"""
    try:
        p = active_path()
        if os.path.exists(p):
            with open(p, "r", encoding="utf-8", errors="ignore") as f:
                d = json.load(f)
            if isinstance(d, list) and d:
                return [str(x) for x in d if str(x).strip()]
    except Exception:                                       # noqa: BLE001
        logger.debug("collab_room 读在岗名单失败", exc_info=True)
    return list(_ACTIVE_DEFAULT)


def _save_active(items: list) -> None:
    try:
        p = active_path()
        os.makedirs(os.path.dirname(p), exist_ok=True)
        tmp = p + ".tmp"
        with open(tmp, "w", encoding="utf-8") as f:
            json.dump(items, f, ensure_ascii=False)
        os.replace(tmp, p)
    except Exception:                                       # noqa: BLE001
        logger.debug("collab_room 写在岗名单失败", exc_info=True)


def session_reset() -> list:
    """新任务开始：在岗名单清零 —— 只留主智能体（名册 / 记忆保留，按需再招人）。

    ★ 同时把「任务世代号」+1：上一轮还在后台跑的员工线程（开会 / 交差 / 派活）
      看到号变了就立刻停手，绝不再往协作室写消息、也不再把自己加回在岗名单。
    """
    with _ACTIVE_LOCK:
        items = list(_ACTIVE_DEFAULT)
        _save_active(items)
    with _GEN_LOCK:
        try:
            _write_gen(room_gen() + 1)
        except Exception:                                   # noqa: BLE001
            logger.debug("collab_room 写世代号失败", exc_info=True)
    try:
        clear_stale_groups()            # ★ 2026-12-26：新一轮 —— 旧分组归属全清
    except Exception:                                       # noqa: BLE001
        logger.debug("session_reset 清旧分组失败", exc_info=True)
    return items


def is_auto_reviewer(nm: str) -> bool:
    """★ 2026-12-21（用户要求）：自动派生的「监督员 / 质检员」**每轮都撤掉、下一轮重新派** ——
    它们不该跨轮累积（否则名单里会堆着 7 个待机监督员，占名单）。"""
    s = str(nm or "").strip()
    return s.startswith("监督员") or s.startswith("质检员")


def drop_stale_reviewers(keep_names=None) -> list:
    """★ 2026-12-21（用户要求）：重新派班组时，把上一批自动派生的监督员 / 质检员撤掉，
    只留这次新派的（keep_names），防止监督员冗余。返回被撤下的名字。"""
    keep = set(str(x) for x in (keep_names or []))
    live = set(live_names())
    try:
        act = active_members()
    except Exception:                                       # noqa: BLE001
        return []
    stale = [n for n in act
             if is_auto_reviewer(n) and n not in keep and n not in live]
    if stale:
        set_standby(stale, False)
        cancel_members(stale)
        with _ACTIVE_LOCK:
            _save_active([n for n in act if n not in stale])
    return stale


def clear_stale_groups(keep_names=None) -> int:
    """★ 2026-12-26（用户报「往返交通」混进本组）：把**上一轮遗留的分组归属**清掉。

    根因：roster 里的 group / lead 是上一轮建组时写下的，跨轮一直留着；而建组总是从
    G1 重新编号 → 昨天的 G1 组员（甲·往返交通 / 乙·市内交通 / 丙·古迹门票）会被
    今天的 G1 组（同名「中层领导·1组」）当成自家人。

    做法：roster 里 gen != 本轮 gen 的（或没 gen 的）成员 → group / lead 清空、
    tier=="lead" 降回 "member"；keep_names 里的（本轮在岗的）不动。
    返回清掉的条数。
    """
    try:
        cur = int(room_gen())
    except Exception:                                       # noqa: BLE001
        return 0
    keep = {str(x).strip() for x in (keep_names or []) if str(x or "").strip()}
    n = 0
    try:
        with _ROSTER_LOCK:
            allm = roster()
            for x in allm:
                nm = str(x.get("name") or "").strip()
                if not nm or nm == "主智能体" or nm in keep:
                    continue
                try:
                    g = int(x.get("gen") or 0)
                except Exception:                           # noqa: BLE001
                    g = 0
                if g == cur:
                    continue
                if (str(x.get("group") or "").strip() or str(x.get("lead") or "").strip()
                        or str(x.get("tier") or "") == "lead"):
                    x["group"] = ""
                    x["lead"] = ""
                    if str(x.get("tier") or "") == "lead":
                        x["tier"] = "member"
                    n += 1
            if n:
                _save_roster(allm[-120:])
    except Exception:                                       # noqa: BLE001
        logger.debug("clear_stale_groups 失败", exc_info=True)
    return n


def prune_active(text: str) -> dict:
    """新任务来了：**不整张在岗名单清空** —— 只把跟这次任务无关的员工撤下，
    有关的留下（沿用他的分工），之后照常可以新增（spawn_subagents / @ 他）。

    返回 {"kept": [...], "dropped": [...], "active": [...]}
    """
    t = str(text or "")
    try:
        by = {str(m.get("name") or ""): m for m in roster() if m.get("name")}
    except Exception:                                       # noqa: BLE001
        by = {}
    kept, dropped = [], []
    try:
        act = active_members()
    except Exception:                                       # noqa: BLE001
        act = list(_ACTIVE_DEFAULT)
    _live_set = set(live_names())
    for nm in act:
        if nm == "主智能体":
            continue
        m = by.get(nm) or {"name": nm}
        # ★ 2026-12-21：**还在跑的员工不能撤** —— 撤了他就变成「名单里没有、协作室里还在动」
        #   的隐藏员工（用户报的：名单 7 个、协作室 4 个，名字对不上）。
        if nm in _live_set:
            kept.append(nm)
            continue
        # ★ 2026-12-20（用户要求）：新一轮**默认保留**上一轮在岗的员工 ——
        #   只有「确定没关系」（跟这条指令完全对不上）才撤下。
        # ★ 2026-12-20（用户口径补充）：**跨任务也不一定要撤下** —— 新任务需要的业务
        #   跟这位员工有关（词面对得上 / 语义相近）就留岗待机；有一点关系也留。
        if _member_score(t, m) >= 1:
            # ★ 2026-12-21（用户口径）：**换新任务 = 要重新判定** —— 上一轮的 kept_gen 印记
            #   在这里不算数（否则旧任务的人会一直免撤），只认词面直接命中；其余的撤下，
            #   要留由主智能体在 prune_subagents(keep=...) 里重新点名（会重新盖印记）。
            kept.append(nm)
        else:
            dropped.append(nm)
    # 世代号 +1：上一轮还在跑的员工线程停手（留下的员工名册 / 分工还在，本轮要干就重新派）
    _bump_gen()
    if kept:
        set_standby(kept, True)     # 留下的员工：在岗待机（随时可再派活）
    if dropped:
        set_standby(dropped, False)
        cancel_members(dropped)     # 被撤下的员工：他的线程立刻停手（名单与协作室一致）
    items = list(_ACTIVE_DEFAULT) + kept
    with _ACTIVE_LOCK:
        _save_active(items)
    # 留下的员工：登记到本轮（gen 跟上），这样「本轮在岗员工的分工」还能被延续判定看到
    if kept:
        try:
            with _ROSTER_LOCK:
                allm = roster()
                for x in allm:
                    if str(x.get("name") or "") in kept:
                        x["gen"] = room_gen()
                        # ★ 2026-12-26：换新任务 = 分组重建 —— 上一轮的 group / lead 一律清掉
                        #   （否则昨天的 G1 组员会被今天的 G1 组当成自家人）
                        if str(x.get("name") or "") != "主智能体":
                            x["group"] = ""
                            x["lead"] = ""
                            if str(x.get("tier") or "") == "lead":
                                x["tier"] = "member"
                _save_roster(allm[-120:])
        except Exception:                                   # noqa: BLE001
            logger.debug("collab_room 更新留下员工 gen 失败", exc_info=True)
    try:
        clear_stale_groups(kept)        # 没留用的员工：上一轮的分组归属也清掉
    except Exception:                                       # noqa: BLE001
        logger.debug("prune_active 清旧分组失败", exc_info=True)
    return {"kept": kept, "dropped": dropped, "active": items}


def team_names() -> list:
    """★ 2026-12-21（用户口径）：**名单唯一真源的名字列表** —— 协作室成员条 / 智能体清单 /
    收尾分工报告都从这里取，绝不多一个少一个。"""
    try:
        return [str(x.get("name")) for x in team()
                if x.get("name") and x.get("name") != "老板"]
    except Exception:                                       # noqa: BLE001
        return list(_ACTIVE_DEFAULT)


def active_brief(include_main: bool = False) -> str:
    """当前「协作室在岗名单」的文字版 —— 主智能体要看的子智能体清单。

    ★ 2026-12-20（用户要求）：主智能体在任务开始 / 过程中要看这份清单；
      收尾的「智能体分工报告」名单必须与协作室名单、员工卡**完全一致、不多不少**。
    """
    act = team_names()
    if not include_main:
        act = [n for n in act if n != "主智能体"]
    if not act:
        return "0 位（本轮只有主智能体自己，没有子智能体）"
    try:
        by = {str(m.get("name") or ""): m for m in roster() if m.get("name")}
    except Exception:                                       # noqa: BLE001
        by = {}
    lines = []
    eids = ensure_eids()            # ★ 2026-12-21：清单里带工号，主智能体可按工号/名字快速定位
    for i, nm in enumerate(act, 1):
        m = _norm_member(dict(by.get(nm) or {"name": nm}))
        role = str(m.get("role") or "").strip() or ("协调员" if nm == "主智能体" else "成员")
        task = str(m.get("task") or "").strip()
        dl = str(m.get("deliverable") or "").strip()
        seg = "%d) %s%s —— 角色：%s" % (i, nm, "（待机）" if m.get("standby") else "", role)
        # ★ 2026-12-23（用户要求 · 分组调度）：每行补上「组 / 上级 / 状态 / 正在干的事」
        _grp = "指挥" if nm == "主智能体" else (str(m.get("group") or "").strip() or "未分组")
        _lead = "—" if nm == "主智能体" else (str(m.get("lead") or "").strip() or "主智能体")
        _st = str(m.get("state") or "run")
        _stxt = _STATE_LABEL.get(_st, _st)
        if _st == "wait":
            _wf = str(m.get("wait_for") or "").strip() or "等待上级决策"
            _stxt += "（%s）" % (_wf if _wf.startswith("等") else "等 " + _wf)
        _doing = str(m.get("doing") or "").strip()[:60]
        seg += "；组 %s｜上级 %s｜%s｜%s" % (
            _grp, _lead, _stxt, _doing or "正在干什么未写明")
        # ★ 2026-12-23（用户要求）：停下后还没确认「是否需要重新激活」的 → 清单里直接标出来
        if _st == "standby":
            try:
                from . import subagent as _sa_rp
                if nm in (_sa_rp.react_pending() or {}):
                    seg += ("｜⚠ 已停下待确认：需要重新激活→立刻 add_work；不需要→"
                            "patrol_subagents(no_reactivate=[\"%s\"]) "
                            "标注「当前任务已完成，不需要再次激活」" % nm)
            except Exception:                               # noqa: BLE001
                logger.debug("active_brief 读待确认名单失败", exc_info=True)
        if task:
            seg += "；分工：%s" % task[:80]
        if dl:
            seg += "；交付物：%s" % dl[:60]
        _eid = "EMP-00" if nm == "主智能体" else str(eids.get(nm) or m.get("eid") or "")
        if _eid:
            seg += "；工号 %s" % _eid
        lines.append(seg)
    return "共 %d 位：\n" % len(act) + "\n".join(lines)


def live_names() -> list:
    """正在跑（还没收工）的子智能体名字 —— 从 subagent 的登记表取，取不到就当没有。"""
    try:
        from . import subagent as _sa
        return list(_sa.live_subs() or [])
    except Exception:                                       # noqa: BLE001
        return []


def team() -> list:
    """★ 2026-12-20（用户要求）：**唯一数据源** —— 协作室成员条 / 智能体清单 / 员工卡都用这一份。

    用户报：协作室 4 位、智能体清单 8 位，两处对不上。根因是两处各取各的
    （协作室读 room_active.json，智能体清单读前端事件流 tl.subs —— 后者会留着上一轮的旧卡片）。
    现在统一到这一份：本轮在岗名单（主智能体排第一），带角色 / 颜色 / 待机标记。
    """
    try:
        act = [n for n in active_members() if n and n != "老板"]
    except Exception:                                       # noqa: BLE001
        act = list(_ACTIVE_DEFAULT)
    # ★ 2026-12-21（用户要求）：**正在跑的子智能体一律并入这份名单** ——
    #   三套名单（左侧子智能体名单 / 右侧智能体 tab / 协作室成员条）都只认 team()，
    #   所以只要还在干活就一定在名单里，绝不会有「隐藏不报」的子智能体。
    for _ln in live_names():
        if _ln and _ln not in act and _ln != "老板":
            act.append(_ln)
    if "主智能体" not in act:
        act = ["主智能体"] + act
    try:
        by = {str(m.get("name") or ""): m for m in roster() if m.get("name")}
    except Exception:                                       # noqa: BLE001
        by = {}
    eids = ensure_eids()            # ★ 2026-12-21：每位员工一个稳定工号（EMP-01…）
    out = []
    for nm in act:
        m = _norm_member(dict(by.get(nm) or {"name": nm}))
        _main = nm == "主智能体"
        out.append({
            "name": nm,
            "eid": "EMP-00" if _main else str(eids.get(nm) or m.get("eid") or ""),
            "role": str(m.get("role") or "").strip() or ("协调员" if _main else "成员"),
            "task": str(m.get("task") or ""),
            "deliverable": str(m.get("deliverable") or ""),
            "color": str(m.get("color") or ""),
            "standby": bool(m.get("standby")),
            "main": _main,
            # ★ 2026-12-23（用户要求 · 分组调度）：分组 / 直接上级 / 层级 / 实时状态
            "tier": "main" if _main else str(m.get("tier") or "member"),
            "group": "指挥" if _main else str(m.get("group") or ""),
            "lead": "" if _main else str(m.get("lead") or ""),
            "doing": str(m.get("doing") or ""),
            "doing_at": float(m.get("doing_at") or 0),
            "state": "run" if (_main and str(m.get("state") or "run") not in _STATES) else str(m.get("state") or "run"),
            "wait_for": str(m.get("wait_for") or ""),
        })
    return out


def groups() -> list:
    """★ 2026-12-23（用户要求 · 分组调度）：把 team() 按组聚合 —— 协作室「分组详情页」的数据源。

    返回 [{gid, name, lead, members:[team() 项…]}]：
      · 主智能体单列一组（gid="指挥"），lead="主智能体"；
      · 没分组的旧员工归 "未分组"；
      · 排序：指挥 → G1/G2…（按 gid）→ 未分组；组内中层领导（tier=="lead"）排最前。
    """
    try:
        tm = team()
    except Exception:                                       # noqa: BLE001
        tm = []
    buckets: dict = {}
    for x in tm:
        nm = str(x.get("name") or "")
        gid = "指挥" if nm == "主智能体" else (str(x.get("group") or "").strip() or "未分组")
        buckets.setdefault(gid, []).append(x)

    def _gkey(g: str):
        if g == "指挥":
            return (0, "", g)
        if g == "未分组":
            return (2, "", g)
        m = re.match(r"^([A-Za-z]+)(\d+)$", g)
        if m:                                # G1 / G2 / G10 按数字排（不按字符串）
            return (1, m.group(1).upper(), int(m.group(2)))
        return (1, g, 0)

    out = []
    for gid in sorted(buckets, key=_gkey):
        mem = buckets[gid]
        lead = ""
        if gid == "指挥":
            lead = "主智能体"
        else:
            for x in mem:
                if str(x.get("tier") or "") == "lead" and x.get("name"):
                    lead = str(x["name"])
                    break
            if not lead:
                for x in mem:
                    _l = str(x.get("lead") or "").strip()
                    if _l and _l not in [str(y.get("name") or "") for y in mem]:
                        lead = _l
                        break
        # 组内：中层领导（或组 lead）排最前，其余保持 team() 原顺序（稳定排序）
        mem = sorted(mem, key=lambda x: 0 if (str(x.get("name") or "") == lead
                                             or str(x.get("tier") or "") == "lead") else 1)
        out.append({"gid": gid, "name": gid, "lead": lead, "members": mem})
    return out


def _served_this_round(m: dict) -> bool:
    """这位员工在本轮任务里**真的干过活**（本轮被派出过）→ 不许撤下。

    ★ 2026-12-20（用户要求）：就像公司员工 —— 他一开始干过活，后面活干完了、用不上他了，
      也不能说「这件事跟他无关」就把他从名单里去掉；他必须留在名单里、写进收尾分工报告。
    ★ 2026-12-20（修 bug）：`served_gen or -1` 在世代号=0 时把 0 当成假值 → 永远判 False，
      保护逻辑整段失效（初始世代号正是 0）。改成显式判 None。
    ★ 2026-12-20（用户口径纠正）：**「干过活」只认同一个任务**（同一任务世代）——
      多轮做同一件事时，干过活的员工留岗待机；换到另一个任务（比如旅行→写代码），
      上一件事的员工**不再自动受保护**，改由 `_member_related` 判关联度。
      「本任务世代内被保留在岗（gen == 当前世代）」同样算本任务的人。
    ★ 2026-12-20（用户口径再补充）：**跨任务也不一定要撤下** —— 换任务后，只要新任务
      需要的业务跟这位员工有关（角色/分工/名字对得上，或语义相近），就留下备用（待机）；
      **只有完全没关系的才撤下**。所以这里返回 False 不等于「要撤」，还要过 `_member_related`。
    """
    try:
        g = int(room_gen())
        for _k in ("served_gen", "gen"):
            v = m.get(_k)
            if v is not None and int(v) == g:
                return True
        return False
    except Exception:                                       # noqa: BLE001
        return False


def set_standby(names, on: bool = True) -> None:
    """把员工标成「待机」/ 取消待机（用户 2026-12-20 要求）。

    · 待机 = **还在岗**（不撤下、留在名单和分工报告里），只是这一轮暂时没派他活、随时可再派；
    · 只有跟任务**完全没关系**的才撤下（从名单移除）；有关的都留岗待机。
    """
    ns = {str(x).strip() for x in (names or []) if str(x).strip()}
    if not ns:
        return
    try:
        _live = set(live_names())        # ★ 2026-12-23：正在跑的不能被标成待机
    except Exception:                                       # noqa: BLE001
        _live = set()
    try:
        with _ROSTER_LOCK:
            items = roster()
            hit = False
            for x in items:
                if str(x.get("name") or "") in ns:
                    if on:
                        x["standby"] = True
                        # ★ 2026-12-23（分组调度）：state 与 standby 标记保持同步（在跑的除外）
                        if str(x.get("state") or "run") == "run" and x.get("name") not in _live:
                            x["state"] = "standby"
                    else:
                        x.pop("standby", None)
                        if str(x.get("state") or "") == "standby":
                            x["state"] = "run"
                    hit = True
            if hit:
                _save_roster(items[-120:])
    except Exception:                                       # noqa: BLE001
        logger.debug("collab_room set_standby 失败", exc_info=True)


def stop_path() -> str:
    """「老板点了停止」的世代号 —— 变了 → 正在跑的子智能体立刻停手（但**不撤下**，转为待机）。"""
    return os.path.join(_data_dir(), "sandbox", "room_stop.txt")


def stop_epoch() -> int:
    try:
        p = stop_path()
        if os.path.exists(p):
            raw = str(open(p, "r", encoding="utf-8", errors="ignore").read()).strip()
            if raw:
                return int(raw)
    except Exception:                                       # noqa: BLE001
        logger.debug("collab_room 读 stop_epoch 失败", exc_info=True)
    return 0


def bump_stop_epoch() -> int:
    """老板点了「■ 终止 / ⏸ 暂停」：让正在跑的子智能体停下（原子写，避免并发读到空文件）。"""
    with _GEN_LOCK:
        try:
            n = stop_epoch() + 1
            p = stop_path()
            os.makedirs(os.path.dirname(p), exist_ok=True)
            tmp = p + ".tmp"
            with open(tmp, "w", encoding="utf-8") as f:
                f.write(str(int(n)))
            os.replace(tmp, p)
            return n
        except Exception:                                   # noqa: BLE001
            logger.debug("collab_room 写 stop_epoch 失败", exc_info=True)
            return stop_epoch()


def standby_all() -> list:
    """★ 2026-12-20（用户要求）：中断时子智能体**停下 + 待机**，不撤下、不删名单。

    留下的人还在在岗名单里（收尾分工报告里也要有），随时可以再派活 / 老板 @ 他。
    """
    try:
        ns = [n for n in active_members() if n and n not in ("主智能体", "老板")]
    except Exception:                                       # noqa: BLE001
        ns = []
    if ns:
        set_standby(ns, True)
    return ns


def prune_members(drop=None, keep=None, reason: str = "") -> dict:
    """主智能体**亲自**清点清单：撤下跟本次任务毫无关联的员工（用户 2026-12-20 要求）。

    · drop：要从在岗名单里删掉的名字（只删「完全八竿子打不着」的）；
    · keep：明确要留下的（哪怕这次用不到，只要跟任务有一点点关系就留）；
    · 主智能体永远保留；删掉的只从在岗名单移除（名册保留，以后还能再招）；
    · ★ 2026-12-20（用户口径纠正）：主智能体点名 drop 的**必须生效**（撤不撤由主智能体自己判断）；
      「本轮干过活 → 不撤」的自动保护只用于 sweep_active / prune_active 这类自动清点。
    · ★ 2026-12-20（用户口径补充）：**跨任务也不一定要撤下** —— 只要新任务需要的业务跟
      这位员工有关（`_member_related` 判为有关）就留岗待机；只有完全没关系才撤。
    · 留下员工的具体工作由主智能体随时改：同名重新 spawn（upsert_member）会按本次任务
      覆盖他的角色 / 分工 / 交付物；待机的员工随时可再派活。
    """
    drop = [str(x).strip() for x in (drop or []) if str(x).strip()]
    keep = [str(x).strip() for x in (keep or []) if str(x).strip()]
    keep_set = set(keep) | {"主智能体"}
    dropped, protected = [], []
    try:
        by = {str(m.get("name") or ""): m for m in roster() if m.get("name")}
    except Exception:                                       # noqa: BLE001
        by = {}
    with _ACTIVE_LOCK:
        items = active_members()
        new_items = []
        for nm in items:
            if nm in keep_set:
                new_items.append(nm)
            elif nm in drop and nm not in ("主智能体", "老板"):
                # ★ 2026-12-20（用户口径纠正）：撤不撤**由主智能体自己判断**（是否和本次任务有关 /
                #   之前几轮是否干过活）—— 主智能体点名 drop 的就必须生效。
                #   原来这里被「本轮干过活」自动保护挡住 → 工具返回「撤下 无」（用户实测报的 bug）。
                #   自动保护只留给 sweep_active / prune_active 这类自动清点。
                dropped.append(nm)
            else:
                new_items.append(nm)
        if "主智能体" not in new_items:
            new_items.insert(0, "主智能体")
        _save_active(new_items)
    _kept_names = [n for n in new_items if n not in ("主智能体", "老板")]
    if _kept_names:
        set_standby(_kept_names, True)      # 留在岗的 → 待机（不撤下，随时可再派）
        # ★ 2026-12-21（用户口径）：**主智能体亲自判定要留** → 盖 kept_gen 印记（当前世代），
        #   之后自动清点（sweep_active / prune_active）见到印记就不撤他；没有印记又对不上
        #   当前任务的，自动清点时按「及时清理」撤下，不占名单。
        _judged = [n for n in _kept_names if n in set(keep)]
        if _judged:
            try:
                with _ROSTER_LOCK:
                    _all = roster()
                    for _x in _all:
                        if str(_x.get("name") or "") in _judged:
                            _x["kept_gen"] = room_gen()
                    _save_roster(_all[-120:])
            except Exception:                               # noqa: BLE001
                logger.debug("collab_room 记 kept_gen 失败", exc_info=True)
    if dropped:
        set_standby(dropped, False)
        cancel_members(dropped)     # 被撤下的员工：线程立刻停手
        _eids = ensure_eids()        # ★ 2026-12-21：撤下时带上工号 —— 一眼看清撤的是谁
        _dnames = ["%s[%s]" % (n, _eids[n]) if _eids.get(n) else n for n in dropped]
        _knames = ["%s[%s]" % (n, _eids[n]) if _eids.get(n) else n
                   for n in new_items if n != "主智能体"]
        try:
            post("主智能体", "协调",
                 "清点子智能体清单：撤下跟本次任务毫无关联的 %s%s；其余 %s 只要跟任务有一点点关系就留下"
                 "（哪怕这次用不到）。" % (
                     "、".join(_dnames), ("（%s）" % reason) if reason else "",
                     "、".join(_knames) or "无"),
                 kind="session", meta={"pruned": dropped})
        except Exception:                                   # noqa: BLE001
            logger.debug("collab_room post prune 失败", exc_info=True)
    if protected:
        try:
            post("主智能体", "协调",
                 "清点：%s 本轮已经干过活 —— 按规矩不撤（哪怕现在用不上他了），继续留在在岗名单里。"
                 % "、".join(protected), kind="session", meta={"protected": protected})
        except Exception:                                   # noqa: BLE001
            logger.debug("collab_room post prune 保护提示失败", exc_info=True)
    return {"dropped": dropped, "protected": protected,
            "kept": [n for n in new_items if n != "主智能体"],
            "active": new_items, "brief": active_brief()}


def _substantive(text: str) -> bool:
    """这句话够不够「有实质内容」—— 纯应答（继续 / 好了吗 / 可以）不算。"""
    try:
        return len(_tokens(text)) >= 3
    except Exception:                                       # noqa: BLE001
        return False


def sweep_active(text: str) -> dict:
    """延续 / 中途调整时也清一次在岗名单：只撤「完全对不上（0 分）」的员工。

    ★ 2026-12-20（用户报 bug：判成延续后就再也不清点 → 查景点 / 查交通 一直挂着）：
      以前只有「判成新任务」才走 prune_active，判成延续 / 中途调整就完全不清点。
    · 基准 = 本条消息 + 上一条老板消息（只看本条会把「继续刚刚那个任务」这类
      合理延续误判成无关，把在岗的人全撤掉）；
    · 纯应答（「继续啊」「好了吗」）不触发；
    · **不动世代号** → 还在跑的员工不受影响；被 @ 到的名字有 +10 分 → 不会被撤。
    """
    t = str(text or "")
    out = {"kept": [], "dropped": [], "active": active_members()}
    if not _substantive(t):
        return out
    base = t + " " + (_last_boss_text(t) or "")
    try:
        by = {str(m.get("name") or ""): m for m in roster() if m.get("name")}
    except Exception:                                       # noqa: BLE001
        by = {}
    kept, dropped, standby = [], [], []
    _live_set = set(live_names())
    for nm in active_members():
        if nm in ("主智能体", "老板"):
            continue
        m = by.get(nm) or {"name": nm}
        if nm in _live_set:
            # ★ 2026-12-21：还在跑 → 一律不撤（否则协作室还有他、名单里却没他）
            kept.append(nm)
            standby.append(nm)
        elif ((m.get("kept_gen") is not None and int(m.get("kept_gen")) == room_gen())
              or _member_score(base, m) >= 1):
            # ★ 2026-12-21（用户口径）：待机员工留不留 = **主智能体判定**（之前类似任务用过 /
            #   已经用过 / 未来可能要用 → 主智能体 keep 时盖 kept_gen 印记）或词面直接命中；
            #   其余**及时清理**，不占名单。语义「有点像」不再自动留 —— 那会让查景点 / 查交通
            #   这类上一轮无关员工一直挂在名单里。
            kept.append(nm)
            standby.append(nm)
        else:
            dropped.append(nm)
    if kept:
        set_standby(kept, True)          # 留下 = 在岗待机（随时可再派活）
    if dropped:
        set_standby(dropped, False)
    out["standby"] = standby
    if not dropped:
        out["kept"] = kept
        return out
    items = list(_ACTIVE_DEFAULT) + kept
    with _ACTIVE_LOCK:
        _save_active(items)
    # ★ 2026-12-20（用户报 bug：名单只剩 1 位，协作室却有 4 个被撤下的员工还在跑）：
    #   sweep 只改名单不喊停 → 被撤下的线程继续发消息。撤下 = 记取消，线程立刻停手。
    cancel_members(dropped)
    out.update({"kept": kept, "dropped": dropped, "active": items})
    return out


def _bump_gen() -> int:
    """任务世代号 +1（上一轮还在跑的员工线程看到号变了就立刻停手）。"""
    with _GEN_LOCK:
        try:
            _n = room_gen() + 1
            _write_gen(_n)
            return _n
        except Exception:                                   # noqa: BLE001
            logger.debug("collab_room 写世代号失败", exc_info=True)
            return room_gen()


def add_active(name: str, gen: int | None = None) -> list:
    """主智能体招人：把员工加入本轮在岗名单。

    gen 不为空时校验：如果这个调用来自上一轮（世代号已变），直接忽略 ——
    避免旧任务线程把已经清零的名单又填回老员工。
    """
    nm = _clip(name, 40)
    with _ACTIVE_LOCK:
        if gen is not None and int(gen) != room_gen():
            return active_members()
        items = active_members()
        if nm and nm not in items:
            items.append(nm)
            _save_active(items)
    if nm:
        clear_cancelled(nm)         # 重新上岗 → 清掉之前的撤下记录
        set_standby([nm], False)    # 被招回在岗名单 → 结束待机
    return items


def retire_auto_derived(names, reason: str = "") -> list:
    """撤下**本轮自动派生**的质量把关员工（监督员 / 质检员 / 质检员（终检））。

    ★ 2026-12-21（用户要求）：监督员 / 质检员**每轮都撤掉**，下一轮按需重新派 ——
      否则它们一轮轮累积、占着在岗名单（实测累积到 7~9 位，名单乱套）。
    · 只从在岗名单移除（名册保留，下一轮同名重新登记即可）；
    · 主智能体 / 老板永远不动。
    """
    ns = [str(x).strip() for x in (names or []) if str(x).strip()]
    drop_set = set(ns) - {"主智能体", "老板"}
    if not drop_set:
        return active_members()
    with _ACTIVE_LOCK:
        items = [n for n in active_members() if n not in drop_set]
        if "主智能体" not in items:
            items.insert(0, "主智能体")
        _save_active(items)
    try:
        set_standby(list(drop_set), False)
    except Exception:                                       # noqa: BLE001
        logger.debug("collab_room retire_auto_derived set_standby 失败", exc_info=True)
    return items


def looks_new_task(t: str) -> bool:
    """这句话算不算「新任务」：是 → 在岗名单清零重来；追问 / 确认 → 保持当前在岗。"""
    s = " ".join(str(t or "").split())
    if not s:
        return False
    if _ACK_LIKE.match(s):
        return False
    if len(s) < 6 and ("继续" in s or "下一步" in s or "再来" in s):
        return False
    # ★ 2026-12-20：@主智能体 的疑问句（如「@主智能体 其他智能体怎么不见了？」）是提问，
    #   不是新任务 —— 绝不能因此把在岗员工清空。
    if s.startswith("@主智能体") and (s.endswith("？") or s.endswith("?")):
        return False
    return True


# ===================== 延续判定（2026-12-27 用户要求）=====================
# 用户要求：多轮对话时**先由主智能体判断**这句是不是上一轮对话的延续，再决定清不清空员工；
#   · 是延续 → 不清空（在岗员工接着干，不洗牌、不作废）；
#   · 与上一轮无关 → 立刻清空（session_reset：在岗清零 + 世代号 +1）。
# 判断三路：指代/延续词 → 语义相似度（本地 embedding）→ 词面覆盖率（兜底）。
_CONT_PRONOUN = re.compile(r"(这个|那个|它|上面|刚才|前面|同样|一样|这份|那份|这版|那版)")
_CONT_CONTINUE = re.compile(
    r"(继续|接着|然后|还有|另外|顺便|再改|再调|再写|再来|改一下|改成|调整|换成|加上|加个|"
    r"删掉|去掉|补充|细化|展开|详细点|短一点|长一点|紧凑|排版|重做|修一下|优化一下|压一压)"
)

# 阈值按本机实测校准（bge-small-zh）：延续句 0.51~0.68，无关句 0.26~0.45
_CONT_VEC_MIN = 0.48      # 语义相似度 ≥ 这个值 → 算延续
_CONT_FUSE_MIN = 0.45     # 语义 + 词面融合分 ≥ 这个值 → 算延续
_CONT_COV_MIN = 0.34      # 词面覆盖率 ≥ 这个值 → 算延续（embedding 不可用时的兜底）


def _last_boss_text(cur: str) -> str:
    """上一条老板消息（排除当前这条）—— 判断本轮是不是上一轮延续的基准。

    ★ 2026-12-20（修 bug）：不能只看 recent(limit=80) —— 主智能体干活时的 work/patch
      流式消息动辄上百条，会把上一条老板消息挤出窗口（实测它在倒数第 107 条），
      于是误判「没有上一轮记录 → 按新任务处理」把在岗员工清空。
      改成从 room.jsonl 尾部倒着读，直到找到上一条 user 消息（最多回看 4MB）。
    """
    try:
        c = str(cur or "").strip()
        p = room_path()
        if not os.path.exists(p):
            return ""
        with open(p, "rb") as f:
            f.seek(0, 2)
            size = f.tell()
            for chunk in (262144, 1048576, 4194304):
                n = min(size, chunk)
                f.seek(size - n)
                raw = f.read().decode("utf-8", "ignore")
                lines = raw.splitlines()
                if n < size and lines:
                    lines = lines[1:]          # 第一行可能被截断，丢掉
                for ln in reversed(lines):
                    ln = ln.strip()
                    if not ln:
                        continue
                    try:
                        o = json.loads(ln)
                    except Exception:                   # noqa: BLE001
                        continue
                    if o.get("kind") != "user":
                        continue
                    t = str(o.get("text") or "").strip()
                    if t and t != c:
                        return t
                if n >= size:
                    break
    except Exception:                                       # noqa: BLE001
        logger.debug("collab_room 取上一条老板消息失败", exc_info=True)
    return ""


def _round_task_text() -> str:
    """本轮在岗员工的分工文本（role + task）—— 延续判定的另一份基准。"""
    try:
        g = room_gen()
        parts = []
        for m in roster():
            if int(m.get("gen") or -1) == int(g):
                s = " ".join([str(m.get("role") or ""), str(m.get("task") or "")]).strip()
                if s:
                    parts.append(s)
        return " ".join(parts)
    except Exception:                                       # noqa: BLE001
        logger.debug("collab_room 取本轮分工文本失败", exc_info=True)
        return ""


def _text_sim(a: str, b: str) -> tuple:
    """两句的「语义相似度 + 词面覆盖率」。语义不可用时只用词面。"""
    cov = 0.0
    try:
        ta, tb = _tokens(a), _tokens(b)
        if ta and tb:
            cov = len(ta & tb) / float(len(tb))
    except Exception:                                       # noqa: BLE001
        cov = 0.0
    vec = 0.0
    try:
        from . import embed
        m = embed.embed_texts([str(a or "")[:400], str(b or "")[:400]])
        if m is not None and getattr(m, "shape", (0, 0))[0] == 2:
            vec = float(m[0] @ m[1])
    except Exception:                                       # noqa: BLE001
        logger.debug("collab_room 延续判定向量化失败（退回词面）", exc_info=True)
    return vec, cov


def continuation_verdict(text: str, prev: str | None = None) -> dict:
    """主智能体先判断：这句是上一轮对话的延续，还是与上一轮无关的新任务。

    返回 {"continued": bool, "reason": str, "score": float, "vec": float,
          "cov": float, "prev": str}
    """
    t = " ".join(str(text or "").split())
    res = {"continued": False, "reason": "", "score": 0.0, "vec": 0.0,
           "cov": 0.0, "prev": ""}
    if not t:
        res["reason"] = "空消息"
        return res
    p = str(prev).strip() if prev is not None else _last_boss_text(t)
    res["prev"] = p
    if not p:
        res["reason"] = "没有上一轮记录 → 按新任务处理"
        return res
    if _ACK_LIKE.match(t):
        res["continued"] = True
        res["reason"] = "确认 / 应答语，接上一轮"
        return res
    m = _CONT_PRONOUN.search(t)
    if m and len(t) <= 60:
        res["continued"] = True
        res["reason"] = "含指代词「%s」，指的就是上一轮" % m.group(1)
        return res
    m = _CONT_CONTINUE.search(t)
    if m and len(t) <= 30:
        res["continued"] = True
        res["reason"] = "含延续词「%s」，接上一轮继续做" % m.group(1)
        return res
    # 两份基准分别比：上一条老板消息 + 本轮在岗员工的分工（拼一起会稀释相似度，所以取 max）
    vec, cov = _text_sim(p, t)
    rt = _round_task_text()
    if rt:
        v2, c2 = _text_sim(rt, t)
        vec, cov = max(vec, v2), max(cov, c2)
    score = 0.7 * vec + 0.3 * cov
    res.update({"score": round(score, 3), "vec": round(vec, 3), "cov": round(cov, 3)})
    if vec >= _CONT_VEC_MIN or score >= _CONT_FUSE_MIN or cov >= _CONT_COV_MIN:
        res["continued"] = True
        res["reason"] = "与上一轮有关（语义 %.2f / 词面 %.2f）" % (vec, cov)
    else:
        res["reason"] = "与上一轮无关（语义 %.2f / 词面 %.2f）" % (vec, cov)
    return res


def _member_score(text: str, m: dict) -> int:
    """一条指令和一个员工有多「有关」：名字出现=10，关键词（role/task/交付物）重合每条 1 分。"""
    t = str(text or "")
    sc = 0
    nm = str(m.get("name") or "")
    if nm and nm in t:
        sc += 10
    tt = _tokens(t)
    # ★ 2026-12-20（修 bug）：员工 task 里的「【…】」是主智能体统一给定的共同约束样板
    #   （出发地 / 日期 / 预算…），不是这位员工自己的活 —— 必须先剥掉，
    #   否则每个人都被判成「跟这句话有关」，无关员工永远撤不掉。
    _mtxt = " ".join([m.get("role") or "", m.get("task") or "",
                      m.get("deliverable") or ""])
    _mtxt = re.sub(r"【[^】]*】", " ", _mtxt)
    mt = _tokens(_mtxt)
    sc += len(tt & mt)
    return sc


# 关联度阈值（本机 bge-small-zh 实测：相关员工 0.52~0.69，无关员工 0.28~0.44）
_REL_VEC_MIN = 0.48


def _member_related(text: str, m: dict) -> tuple:
    """这位员工跟「当前任务」有没有一点点关系 —— 有一点就留岗待机，完全没有才撤下。

    ★ 2026-12-20（用户口径补充）：**跨任务也不一定要撤下** —— 换任务后，只要新任务
      需要的业务跟这位员工有关（名字 / 角色 / 分工 / 交付物词面对得上，或语义相近），
      就留下备用（待机）；只有**完全没关系**的才撤下。
    判定两路：① 词面分（`_member_score` ≥ 1）；② 语义相似度（≥ _REL_VEC_MIN）。
    返回 (是否有关, 词面分, 语义分)。
    """
    try:
        sc = _member_score(text, m)
    except Exception:                                       # noqa: BLE001
        sc = 0
    if sc >= 1:
        return True, sc, 0.0
    mtxt = " ".join([str(m.get("role") or ""), str(m.get("task") or ""),
                     str(m.get("deliverable") or "")])
    mtxt = re.sub(r"【[^】]*】", " ", mtxt).strip()
    if not mtxt:
        return False, sc, 0.0
    try:
        vec, _cov = _text_sim(str(text or ""), mtxt)
    except Exception:                                       # noqa: BLE001
        vec = 0.0
    return (vec >= _REL_VEC_MIN), sc, round(float(vec), 3)


def pick_members(text: str, tr: dict | None = None) -> list:
    """主智能体「先思考有没有关」：这条指令跟名册里哪些员工有关？

    · 不需要分工（triage.need=False）→ 一个都不叫；
    · 需要分工 → 只挑关键词真对得上的（分数 ≥ 2），最多 4 个；无关的一个都不叫。
    """
    tr = tr if isinstance(tr, dict) else triage(text)
    scored = []
    for m in roster():
        nm = m.get("name") or ""
        if not nm or nm == "主智能体":
            continue
        s = _member_score(text, m)
        if s >= 2:
            scored.append((s, nm))
    scored.sort(key=lambda x: (-x[0], x[1]))
    return [nm for _s, nm in scored[:4]]


# ---------------- 开会（自动触发） ----------------
# ★ 2026-12-22（用户要求）：会议底座 —— 会议注册表 + 多轮 + 多会并行 + 会间互通 + 主智能体可加入。
_MEETINGS: dict = {}      # meeting_id -> {id,topic,participants,host,state,round,max_rounds,created,ended}
_MEET_SEQ = {"n": 0}
_MEET_LOCK = threading.Lock()


def meeting_start(topic: str, participants=None, host: str = "主智能体",
                  max_rounds: int = 1, cross_group: bool = False) -> str:
    """开一场会：返回 meeting_id（时间戳 + 自增序号，同毫秒并发也不撞）。
    群消息 kind=meeting（前端渲染成可折叠会议卡片）。max_rounds>1 = 多轮会议。

    ★ 2026-12-23（用户要求）：会议必须**目标明确 + 留记录** ——
      每场会都记 goal（目标）/ agreed（是否达成一致）/ success（会议是否成功）/ conclusion。
    """
    with _MEET_LOCK:
        _MEET_SEQ["n"] += 1
        mid = "mt%d-%d" % (int(time.time() * 1000), _MEET_SEQ["n"])
        try:
            _mr = max(1, min(6, int(max_rounds)))
        except Exception:                                   # noqa: BLE001
            _mr = 1
        ps = [str(x) for x in (participants or []) if str(x).strip()]
        _MEETINGS[mid] = {"id": mid, "topic": _clip(topic, 120), "participants": ps,
                          "host": host or "主智能体", "state": "open", "round": 1,
                          "max_rounds": _mr, "created": time.time(), "ended": 0.0,
                          "goal": _clip(topic, 200), "agreed": None, "success": None,
                          "conclusion": "", "says": 0, "says_list": [],
                          "cross_group": bool(cross_group)}
    post(host, "主持人", "🗣 开会：「%s」—— %s%s%s"
         % (_clip(topic, 60), " × ".join([host] + ps[:6]),
            ("（最多 %d 轮）" % _mr) if _mr > 1 else "",
            "【跨组会议】" if cross_group else ""),
         kind="meeting", meta={"meeting_id": mid, "topic": _clip(topic, 120),
                               "participants": ps, "state": "open",
                               "round": 1, "max_rounds": _mr,
                               "cross_group": bool(cross_group)})
    return mid


def meeting_say(mid: str, speaker: str, role: str, text: str, round: int | None = None) -> None:
    """会议发言（流式逐条追加）。round = 第几轮（多轮会议用）。"""
    if not mid or not str(text or "").strip():
        return
    _m = _MEETINGS.get(mid)
    _rd = round
    if _rd is None:
        _rd = int(_m.get("round") or 1) if _m else 1
    if _m:
        try:
            if int(_rd) > int(_m.get("round") or 1):
                _m["round"] = int(_rd)
            _m["says"] = int(_m.get("says") or 0) + 1
            # ★ 2026-12-23（质检指出）：会议记录要能看**每轮发言**（原来只存条数）——
            #   每场会留最近 60 条 {speaker, role, round, text(≤300字), ts}
            _sl = _m.setdefault("says_list", [])
            _sl.append({"speaker": str(speaker or ""), "role": str(role or ""),
                        "round": int(_rd or 1), "text": _clip(text, 300),
                        "ts": time.strftime("%H:%M:%S")})
            del _sl[:-60]
        except Exception:                                   # noqa: BLE001
            pass
    _meta = {"meeting_id": mid, "round": _rd}
    if _m and _m.get("cross_group"):
        _meta["cross_group"] = True
    post(speaker, role or "员工", str(text), kind="meeting_say", meta=_meta)


def meeting_end(mid: str, text: str, sender: str = "主智能体", role: str = "主持人",
                agreed=None, success=None) -> None:
    """会议结论（主智能体裁决 / 授权；子智能体之间的小组会由发起人收尾）。

    ★ 2026-12-23（用户要求）：收尾时必须写清「是否达成一致」「会议是否成功」。
      agreed: True/False/None；success: True/False/None（不传 → 按有无结论推断：有结论=成功）。
    """
    if not mid:
        return
    _m = _MEETINGS.get(mid)
    if _m:
        _m["state"] = "closed"
        _m["ended"] = time.time()
        _m["conclusion"] = _clip(text, 300)

        def _tb(v):
            """★ 2026-12-23（复核指出）：模型可能传字符串 "false"/"否" —— 不能直接 bool()。"""
            if v is None:
                return None
            if isinstance(v, bool):
                return v
            if isinstance(v, (int, float)):
                return bool(v)
            s = str(v).strip().lower()
            if s in ("true", "1", "yes", "y", "是", "同意", "达成一致", "成功"):
                return True
            if s in ("false", "0", "no", "n", "否", "不同意", "未达成一致", "失败"):
                return False
            return None

        _ag = _tb(agreed)
        _su = _tb(success)
        if _ag is not None:
            _m["agreed"] = _ag
        if _su is not None:
            _m["success"] = _su
        elif _m.get("success") is None:
            _m["success"] = bool(str(text or "").strip())
        if _m.get("agreed") is None:
            _m["agreed"] = bool(str(text or "").strip())
    post(sender or "主智能体", role or "主持人", "会议结论：" + _clip(text, 300),
         kind="meeting_end", meta={"meeting_id": mid,
                                   "agreed": (None if not _m else _m.get("agreed")),
                                   "success": (None if not _m else _m.get("success"))})


def meeting_records(limit: int = 60) -> list:
    """★ 2026-12-23（用户要求）：会议记录 —— 从任务开始到现在的全部会议（含已散会）。
    每条带：id / topic（目标）/ host / participants / state / round / max_rounds /
    agreed（是否达成一致）/ success（会议是否成功）/ conclusion / cross_group。"""
    try:
        out = [dict(m) for m in list(_MEETINGS.values())]
    except Exception:                                       # noqa: BLE001
        return []
    out.sort(key=lambda x: x.get("created") or 0, reverse=True)
    return out[:max(1, int(limit or 60))]


def meeting_open_count() -> int:
    """★ 2026-12-23（用户要求）：当前正在进行的会议场数（前端显示）。"""
    try:
        return sum(1 for m in list(_MEETINGS.values()) if m.get("state") == "open")
    except Exception:                                       # noqa: BLE001
        return 0


def meeting_list(open_only: bool = False) -> list:
    """★ 2026-12-22：列出会议（主智能体巡视 / 加入进行中的会）。"""
    out = []
    for m in list(_MEETINGS.values()):
        if open_only and m.get("state") != "open":
            continue
        out.append(dict(m))
    out.sort(key=lambda x: x.get("created") or 0)
    return out


def meeting_join(mid: str, who: str) -> bool:
    """★ 2026-12-22：主智能体（或别的员工）加入一场进行中的会议。已散会 → False。

    ★ 2026-12-23 修（复核员 P1）：中途加入后**重算 cross_group 并回写** ——
      原来只在 meeting_start 时按当时的 participants 算一次，中途拉别的组的人进来
      就永远不带「🔀 跨组」，跨组开会也照样看不到。
    """
    m = _MEETINGS.get(mid)
    if not m or m.get("state") != "open" or not str(who or "").strip():
        return False
    if who not in m["participants"] and who != m.get("host"):
        m["participants"].append(who)
    try:
        if not m.get("cross_group"):
            _gm = {}
            for _x in (team() or []):
                _gm[str(_x.get("name") or "")] = str(_x.get("group") or "").strip()
            _gs = set()
            for _p in list(m.get("participants") or []) + [m.get("host") or ""]:
                _g = _gm.get(str(_p) or "", "")
                if _g and _g != "指挥":        # 主智能体的「指挥」不算一个组
                    _gs.add(_g)
            if len(_gs) > 1:
                m["cross_group"] = True
                post("主智能体", "主持人",
                     "🔀 本场会议已标为【跨组会议】（有其它组成员加入）",
                     kind="meeting",
                     meta={"meeting_id": mid, "topic": m.get("topic") or "",
                           "participants": list(m.get("participants") or []),
                           "state": m.get("state") or "open",
                           "round": m.get("round") or 1,
                           "max_rounds": m.get("max_rounds") or 1,
                           "cross_group": True})
    except Exception:                                       # noqa: BLE001
        pass
    return True


def meeting_history(mid: str, limit: int = 40) -> str:
    """★ 2026-12-22：把某场会议的全部发言拼成文本（会议间互通 / 主智能体加入前先看议程）。"""
    if not mid:
        return ""
    rows = []
    try:
        # ★ 2026-12-31 修（回归核对员报：meeting_history 也受 recent 的 6MB 尾窗限制）：
        #   before 传一个大数 → 窗口放大到整份文件（能查到老会议的发言）
        for r in recent(limit=3000, before=10 ** 18):
            _mt = r.get("meta") if isinstance(r.get("meta"), dict) else {}
            if str(_mt.get("meeting_id") or "") != str(mid):
                continue
            _rd = _mt.get("round")
            rows.append("[%s] %s：%s" % (
                ("第%s轮" % _rd) if _rd else (r.get("kind") or "会"),
                r.get("sender") or "-", _clip(r.get("text") or "", 200)))
    except Exception:                                       # noqa: BLE001
        return ""
    return "\n".join(rows[-limit:])


def meeting_forward(from_mid: str, to_mid: str, text: str, sender: str = "主智能体") -> bool:
    """★ 2026-12-22：会议间互通 —— 把 A 会的要点转给 B 会（B 会消息带 from_meeting）。"""
    if not (from_mid and to_mid) or not str(text or "").strip():
        return False
    tm = _MEETINGS.get(to_mid)
    if not tm or tm.get("state") != "open":
        return False
    post(sender or "主智能体", "转达", "【来自会议 %s】%s" % (from_mid, _clip(text, 300)),
         kind="meeting_say",
         meta={"meeting_id": to_mid, "round": tm.get("round") or 1,
               "from_meeting": from_mid})
    return True
