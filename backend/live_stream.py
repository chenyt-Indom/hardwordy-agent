# -*- coding: utf-8 -*-
"""LLM 流式输出实时缓冲 + 桌面悬浮窗桥接（2026-12-31）

给「桌面悬浮窗」供数：
  · 无论当前在哪个窗口（浏览器 / WPS / 桌面），置顶小窗都能看到模型此刻正在吐的
    思考（thinking）与正文（content）—— 数据源是 /api/chat 等接口的 NDJSON 流。
  · 小窗上带「⏸ 暂停 / ▶ 继续」「⏹ 停止操作」按键，直接掐掉屏幕自动化任务。
  · 任务结束立刻停止控制：停止走 /api/mouseauto/stop（内部已 release_all()）。

模块结构：
  · feed_line(line)   把一条 NDJSON 文本喂进缓冲（中间件 tap 调它）
  · snapshot()        取当前快照（悬浮窗每 250ms 轮询 GET /api/live/state）
  · register(app)     挂 HTTP 路由 + 一个 HTTP 中间件（对所有 ndjson/SSE 流做 tap）

⚠️ 中间件只「旁听」不改内容：yield 原样返回，不缓冲、不延迟。
"""
from __future__ import annotations

import json
import os
import subprocess
import sys
import threading
import time

MAX_CHARS = 6000       # 每段（thinking / content）保留的最大字符数（留尾部）
NOTES_MAX = 6          # 保留最近几条提示

LOCK = threading.RLock()
BUF = {
    "thinking": "",
    "content": "",
    "notes": [],
    "active": False,
    "ts": 0.0,
    "updated": 0.0,
    "seq": 0,
    "src": "",
}
PROC = {"p": None}

ROOT_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
PORT = int(os.environ.get("XK_PORT", "8000") or 8000)


def trim_text(s: str) -> str:
    return s if len(s) <= MAX_CHARS else s[-MAX_CHARS:]


def reset(src: str = "") -> None:
    """新一轮聊天开始：清空缓冲并置 active。"""
    with LOCK:
        BUF["thinking"] = ""
        BUF["content"] = ""
        BUF["notes"] = []
        BUF["active"] = True
        BUF["ts"] = time.time()
        BUF["updated"] = BUF["ts"]
        BUF["seq"] += 1
        BUF["src"] = str(src or "")


def feed_line(line) -> None:
    """把一条 NDJSON 文本喂进缓冲（容忍 bytes / 空行 / 坏 JSON）。"""
    if isinstance(line, (bytes, bytearray)):
        line = line.decode("utf-8", "replace")
    line = (line or "").strip()
    if not line or not line.startswith("{"):
        return
    try:
        o = json.loads(line)
    except Exception:
        return
    if not isinstance(o, dict):
        return
    with LOCK:
        BUF["updated"] = time.time()
        m = o.get("message")
        if isinstance(m, dict):
            if m.get("thinking_reset"):
                BUF["thinking"] = ""
            if m.get("content_reset"):
                BUF["content"] = ""
            if m.get("thinking"):
                BUF["thinking"] = trim_text(BUF["thinking"] + str(m["thinking"]))
            if m.get("content"):
                BUF["content"] = trim_text(BUF["content"] + str(m["content"]))
        if o.get("note"):
            BUF["notes"].append(str(o["note"])[:200])
            BUF["notes"] = BUF["notes"][-NOTES_MAX:]
        if o.get("answer"):
            BUF["content"] = trim_text(BUF["content"] + str(o["answer"]))
        if o.get("t") == "out" and o.get("data"):
            BUF["content"] = trim_text(BUF["content"] + str(o["data"]))
        if o.get("__end"):
            BUF["active"] = False


def overlay_status() -> dict:
    with LOCK:
        p = PROC.get("p")
    alive = bool(p is not None and p.poll() is None)
    return {"running": alive, "pid": (p.pid if alive else 0)}


# ------------------------------------------------ 运行中任务登记（脚本 / 自动化）
TASK = {"n": 0, "procs": [], "lock": threading.Lock()}


def task_begin(tag: str = "") -> int:
    """脚本/自动化开始 → 计数 +1。

    ★ 2026-12-31 修：这里不再拉起悬浮窗 —— 悬浮窗只在「鼠标控制 / 屏幕自动化」
    真正在跑时弹出（由 mouse_auto._auto_overlay 负责），否则每次 run_python
    都会弹一个窗口、来回开关闪个不停。
    """
    with TASK["lock"]:
        TASK["n"] += 1
        n = TASK["n"]
    return n


def task_end() -> int:
    with TASK["lock"]:
        TASK["n"] = max(0, TASK["n"] - 1)
        TASK["procs"] = [p for p in TASK["procs"] if p.poll() is None]
        return TASK["n"]


def task_reg_proc(p) -> None:
    with TASK["lock"]:
        TASK["procs"].append(p)


def task_unreg_proc(p) -> None:
    with TASK["lock"]:
        if p in TASK["procs"]:
            TASK["procs"].remove(p)


def task_busy() -> bool:
    with TASK["lock"]:
        return TASK["n"] > 0


# ---------------------------------------------- 自动化会话标记（脚本操作鼠标时弹悬浮窗）
# ★ 2026-12-31（用户要求）：调用鼠标 / 屏幕自动化 → 悬浮窗一定要弹出来；
#   任务结束 / 手动终止 → 立刻收起消失。
#   抖音脚本是直接 ctypes 操作鼠标（不走 mouse_auto 引擎），所以另开一个标记：
#   脚本开头 auto_begin()（顺带拉起悬浮窗）、结尾 auto_end()（悬浮窗立刻关）。
AUTO = {"active": False, "name": "", "ts": 0.0}


def auto_begin(name: str = "屏幕自动化") -> dict:
    AUTO["active"] = True
    AUTO["name"] = name
    AUTO["ts"] = time.time()
    try:
        start_overlay(auto=True)
    except Exception:                                    # noqa: BLE001
        pass
    return {"ok": True, "name": name}


def auto_end() -> None:
    AUTO["active"] = False
    AUTO["name"] = ""
    AUTO["ts"] = 0.0


AUTO_TTL = 180.0          # 脚本心跳超时：超过 3 分钟没心跳（脚本被强杀）→ 自动收窗


def auto_active() -> bool:
    if not AUTO.get("active"):
        return False
    if time.time() - float(AUTO.get("ts") or 0) > AUTO_TTL:
        AUTO["active"] = False
        return False
    return True


def auto_note(text: str) -> None:
    """自动化脚本把「看到什么 → 怎么判 → 点了没 → 校验结果」推到悬浮窗上。"""
    t = str(text or "").strip()
    if not t:
        return
    with LOCK:
        BUF["notes"].append(t[:200])
        BUF["notes"] = BUF["notes"][-NOTES_MAX:]
        BUF["updated"] = time.time()


def task_stop_all() -> int:
    """用户点「终止」→ 杀掉所有在跑的脚本进程（含代码卡片 / 工作区里跑的）。"""
    with TASK["lock"]:
        ps = list(TASK["procs"])
        TASK["procs"] = []
    k = 0
    for p in ps:
        try:
            if p.poll() is None:
                p.kill()
                k += 1
        except Exception:                                # noqa: BLE001
            pass
    # ★ 2026-12-31（用户报：点了终止鼠标还在动）：代码卡片 / 工作区跑的脚本登记在
    #   workspace._RUNS 里，不在 TASK 名单 → 这里一并停掉
    try:
        from . import workspace as _ws_stop
        n = len(_ws_stop._RUNS)
        _ws_stop.kill_all_runs()
        k += n
    except Exception:                                    # noqa: BLE001
        pass
    # ★ 兜底：扫一遍还活着的 snippet.py（本应用用临时目录 mm_run_ / mm_card_ 起的），
    #   上次遗留下来没人管的僵尸脚本也能被「终止」清掉
    try:
        import os as _os
        import psutil as _ps
        _me = _os.getpid()
        _par = _os.getppid()
        for _p in _ps.process_iter(["pid", "cmdline", "cwd"]):
            try:
                if _p.pid in (_me, _par):
                    continue
                _cl = " ".join(str(x) for x in (_p.info.get("cmdline") or []))
                _cwd = str(_p.info.get("cwd") or "")
                _hit = (("snippet.py" in _cl) or ("dy_auto_like" in _cl)
                        or ("data\\scripts" in _cl) or ("data/scripts" in _cl)
                        or ("mm_run_" in _cwd) or ("mm_card_" in _cwd))
                if not _hit:
                    continue
                try:      # 连子进程一起杀（脚本内部可能自己起了子进程）
                    for _c in _p.children(recursive=True):
                        try:
                            _c.kill()
                        except Exception:            # noqa: BLE001
                            pass
                except Exception:                    # noqa: BLE001
                    pass
                _p.kill()
                k += 1
            except Exception:                            # noqa: BLE001
                continue
    except Exception:                                    # noqa: BLE001
        pass
    auto_end()      # ★ 终止 → 自动化会话结束，悬浮窗立刻收起
    return k


def snapshot() -> dict:
    with LOCK:
        return {
            "thinking": BUF["thinking"],
            "content": BUF["content"],
            "notes": list(BUF["notes"]),
            "active": BUF["active"],
            "ts": BUF["ts"],
            "updated": BUF["updated"],
            "seq": BUF["seq"],
            "src": BUF["src"],
            "overlay": overlay_status(),
            "busy": task_busy(),
            "auto_active": bool(AUTO.get("active")),
            "auto_name": AUTO.get("name") or "",
            "port": PORT,
        }


# ------------------------------------------------------------------ 悬浮窗进程
_OV_START_LOCK = threading.Lock()


def start_overlay(auto: bool = False) -> dict:
    """串行化：并发调用只起一个窗口（防重复弹窗/闪烁）。"""
    with _OV_START_LOCK:
        return _start_overlay_impl(auto)


def _start_overlay_impl(auto: bool = False) -> dict:
    st = overlay_status()
    if st["running"]:
        return {"ok": True, "pid": st["pid"], "already": True}
    env = dict(os.environ)
    env["XK_PORT"] = str(PORT)
    env.setdefault("PYTHONIOENCODING", "utf-8")
    flags = 0
    if os.name == "nt":
        flags = int(getattr(subprocess, "CREATE_NO_WINDOW", 0) or 0)
    py = os.path.join(ROOT_DIR, "backend", "overlay.py")
    try:
        p = subprocess.Popen([sys.executable, py] + (["--auto"] if auto else []),
                             cwd=ROOT_DIR, env=env,
                             stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                             creationflags=flags)
    except Exception as e:                                  # noqa: BLE001
        return {"ok": False, "error": "%s: %s" % (type(e).__name__, e)}
    with LOCK:
        PROC["p"] = p
    return {"ok": True, "pid": p.pid, "already": False}


def stop_overlay() -> dict:
    with LOCK:
        p = PROC.get("p")
    if p is None or p.poll() is not None:
        return {"ok": True, "already": True}
    try:
        p.terminate()
    except Exception as e:                                  # noqa: BLE001
        return {"ok": False, "error": str(e)}
    return {"ok": True, "pid": p.pid}


# ------------------------------------------------------------------ 中间件 tap
async def tap_iter(it, src: str = ""):
    """旁听一条 NDJSON/SSE 流：按行喂 feed_line，原样 yield 出去。"""
    pend = ""
    first = True
    try:
        async for chunk in it:
            try:
                txt = chunk.decode("utf-8", "replace") if isinstance(chunk, (bytes, bytearray)) else str(chunk)
                pend += txt
                while "\n" in pend:
                    line, pend = pend.split("\n", 1)
                    feed_line(line)
                if first:
                    first = False
                    with LOCK:
                        BUF["active"] = True
                        BUF["src"] = src or BUF["src"]
            except Exception:                               # noqa: BLE001
                pass
            yield chunk
    finally:
        try:
            if pend.strip():
                feed_line(pend)
        except Exception:                                   # noqa: BLE001
            pass
        with LOCK:
            BUF["active"] = False


def install_middleware(app) -> None:
    @app.middleware("http")
    async def live_tap(request, call_next):
        path = ""
        try:
            path = request.url.path or ""
        except Exception:                                   # noqa: BLE001
            path = ""
        is_chat = (path.startswith("/api/chat") or path.startswith("/api/ws/run_stream")
                   or path.startswith("/api/code/run_stream"))
        if is_chat and str(getattr(request, "method", "")) == "POST":
            reset(src=path)
        resp = await call_next(request)
        try:
            ct = str(resp.headers.get("content-type") or "").lower()
            if ("ndjson" in ct or "event-stream" in ct) and hasattr(resp, "body_iterator"):
                resp.body_iterator = tap_iter(resp.body_iterator, path)
        except Exception:                                   # noqa: BLE001
            pass
        return resp


# ------------------------------------------------------------------ 路由
def register(app) -> None:
    """挂 /api/live/* 与 /api/overlay/*，并装中间件。"""
    install_middleware(app)

    @app.get("/api/live/state")
    def live_state_route():
        return snapshot()

    @app.get("/api/overlay/status")
    def overlay_status_route():
        return overlay_status()

    @app.post("/api/overlay/start")
    def overlay_start_route():
        return start_overlay()

    @app.post("/api/overlay/stop")
    def overlay_stop_route():
        return stop_overlay()

    # ★ 2026-12-31（用户要求）：脚本调用鼠标时「悬浮窗一定要弹出来」。
    #   脚本跑在独立进程里，拿不到后端内存里的 AUTO 标记 → 走 HTTP 通知后端
    @app.post("/api/live/auto_begin")
    def live_auto_begin_route(payload: dict = None):
        name = (payload or {}).get("name") or "屏幕自动化"
        return auto_begin(name)

    @app.post("/api/live/auto_end")
    def live_auto_end_route():
        auto_end()
        return {"ok": True}

    @app.post("/api/live/note")
    def live_note_route(payload: dict = None):
        """脚本把「看到了什么 / 判定 / 点击校验」写进悬浮窗的 notes。"""
        auto_note((payload or {}).get("text") or "")
        return {"ok": True}

    return True
