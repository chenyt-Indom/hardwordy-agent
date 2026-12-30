# -*- coding: utf-8 -*-
"""桌面悬浮窗：实时显示 LLM 流式思考 + 暂停/停止屏幕自动化（2026-12-31）

置顶（topmost）、无边框、可拖动，不管当前在哪个窗口都能看到。
数据来自本机后端：
  GET  /api/live/state         → {thinking, content, notes, active, ...}
  GET  /api/mouseauto/status   → {state, ...}
  POST /api/mouseauto/pause | resume | stop

独立进程运行（由 /api/overlay/start 拉起，或 `python backend/overlay.py` 手动开）。
只依赖标准库 tkinter + urllib，不 import 后端模块（避免拉起整个服务）。
"""
import json
import os
import sys
import threading
import time
import urllib.request

import tkinter as tk

PORT = int(os.environ.get("XK_PORT", "8000") or 8000)
BASE = "http://127.0.0.1:%d" % PORT

C_BG = "#F7FBF8"
C_HEAD = "#E8F3EC"
C_LINE = "#CFE3D6"
C_ACCENT = "#2E7D5B"
C_DIM = "#6E8279"
C_TEXT = "#1E2A24"
C_WARN = "#B4690E"

W, H = 430, 250

STATE = {"live": {}, "ma": {}, "ok": False, "seen_run": False, "closing": False,
         "born": time.time(), "auto": ("--auto" in sys.argv)}


def http_get(path, timeout=0.8):
    try:
        with urllib.request.urlopen(BASE + path, timeout=timeout) as r:
            return json.loads(r.read().decode("utf-8", "replace"))
    except Exception:                                       # noqa: BLE001
        return None


def http_post(path, timeout=2.0):
    try:
        req = urllib.request.Request(BASE + path, data=b"{}",
                                     headers={"Content-Type": "application/json"})
        with urllib.request.urlopen(req, timeout=timeout) as r:
            return json.loads(r.read().decode("utf-8", "replace"))
    except Exception:                                       # noqa: BLE001
        return None


def poller():
    """后台轮询：250ms 一次，不阻塞 UI。"""
    while True:
        live = http_get("/api/live/state")
        ma = http_get("/api/mouseauto/status")
        STATE["live"] = live or {}
        STATE["ma"] = ma or {}
        STATE["ok"] = live is not None
        time.sleep(0.25)


def tail(s, n):
    s = str(s or "")
    return s if len(s) <= n else "…" + s[-n:]


def enable_dpi_aware():
    """★ 关键：不开 DPI 感知，Tk 会把 2560×1600 屏当成 1707×1067（150% 缩放），
    窗口就落到屏幕中间偏左、还被别的窗口盖住。开了才按物理像素定位到右下角。"""
    try:
        import ctypes
        try:
            ctypes.windll.shcore.SetProcessDpiAwareness(2)   # PER_MONITOR_DPI_AWARE
        except Exception:                                    # noqa: BLE001
            ctypes.windll.user32.SetProcessDPIAware()
    except Exception:                                        # noqa: BLE001
        pass


def main():
    enable_dpi_aware()
    root = tk.Tk()
    root.overrideredirect(True)
    try:
        root.attributes("-topmost", True)
    except Exception:                                       # noqa: BLE001
        pass
    try:
        root.attributes("-alpha", 0.96)
    except Exception:                                       # noqa: BLE001
        pass
    sw, sh = root.winfo_screenwidth(), root.winfo_screenheight()
    root.geometry("%dx%d+%d+%d" % (W, H, max(0, sw - W - 24), max(0, sh - H - 90)))
    root.configure(bg=C_ACCENT)

    box = tk.Frame(root, bg=C_BG)
    box.pack(fill="both", expand=True, padx=1, pady=1)

    # ---------------- 顶栏（可拖动） ----------------
    head = tk.Frame(box, bg=C_HEAD, height=30)
    head.pack(fill="x")
    head.pack_propagate(False)

    title = tk.Label(head, text="🧠 实时思考", bg=C_HEAD, fg=C_ACCENT,
                     font=("Microsoft YaHei", 9, "bold"))
    title.pack(side="left", padx=8)

    dot = tk.Label(head, text="● 空闲", bg=C_HEAD, fg=C_DIM,
                   font=("Microsoft YaHei", 8))
    dot.pack(side="left", padx=4)

    btn_close = tk.Label(head, text="✕", bg=C_HEAD, fg=C_DIM,
                         font=("Microsoft YaHei", 10), cursor="hand2")
    btn_close.pack(side="right", padx=8)

    btn_stop = tk.Label(head, text="⏹ 停止", bg="#FBE9E7", fg="#B23A2E",
                        font=("Microsoft YaHei", 8, "bold"), padx=6, cursor="hand2")
    btn_stop.pack(side="right", padx=4)

    btn_pause = tk.Label(head, text="⏸ 暂停", bg="#E8F3EC", fg=C_ACCENT,
                         font=("Microsoft YaHei", 8, "bold"), padx=6, cursor="hand2")
    btn_pause.pack(side="right", padx=4)

    def drag_start(ev):
        root._dx, root._dy = ev.x_root - root.winfo_x(), ev.y_root - root.winfo_y()

    def drag_move(ev):
        root.geometry("+%d+%d" % (ev.x_root - root._dx, ev.y_root - root._dy))

    for w in (head, title, dot):
        w.bind("<Button-1>", drag_start)
        w.bind("<B1-Motion>", drag_move)

    # ---------------- 正文 ----------------
    body = tk.Frame(box, bg=C_BG)
    body.pack(fill="both", expand=True)

    txt = tk.Text(body, bg=C_BG, fg=C_TEXT, bd=0, highlightthickness=0,
                  wrap="word", font=("Microsoft YaHei", 9),
                  padx=8, pady=4, height=6)
    txt.pack(fill="both", expand=True)
    txt.tag_configure("dim", foreground=C_DIM)
    txt.tag_configure("think", foreground="#4A6B5D")
    txt.tag_configure("note", foreground=C_WARN)

    foot = tk.Label(box, text="屏幕自动化：—", bg=C_BG, fg=C_DIM,
                    font=("Microsoft YaHei", 8), anchor="w")
    foot.pack(fill="x", padx=8, pady=(0, 4))

    last = {"sig": None}

    def do_post(path):
        threading.Thread(target=lambda: http_post(path), daemon=True).start()

    def on_pause(_ev=None):
        st = str((STATE["ma"] or {}).get("state") or "")
        do_post("/api/mouseauto/resume" if st == "paused" else "/api/mouseauto/pause")

    def on_stop(_ev=None):
        do_post("/api/mouseauto/stop")

    def on_close(_ev=None):
        try:
            root.destroy()
        except Exception:                                   # noqa: BLE001
            pass

    btn_pause.bind("<Button-1>", on_pause)
    btn_stop.bind("<Button-1>", on_stop)
    btn_close.bind("<Button-1>", on_close)

    def tick():
        try:
            live = STATE["live"] or {}
            ma = STATE["ma"] or {}
            # ★ 任务结束 / 被终止 → 悬浮窗自动消失（2026-12-31）
            _st = str(ma.get("state") or "idle")
            # ★ 2026-12-31 修：只有「鼠标控制 / 屏幕自动化」在跑才显示；
            #   脚本任务（live.busy）不算 —— 否则没调鼠标也一直弹、还一闪一闪
            _auto = bool(live.get("auto_active"))
            _run_now = (_st in ("running", "paused")) or _auto
            # ★ 自动模式（任务一开始由引擎弹出）：任务极短、轮询没赶上 running 时，4 秒后也自动关
            if (STATE.get("auto") and not STATE.get("seen_run") and not STATE.get("closing")
                    and not _run_now and not _auto
                    and (time.time() - STATE.get("born", 0)) > 10.0):
                STATE["closing"] = True
                try:
                    foot.configure(text="任务已结束，窗口自动关闭…")
                except Exception:                           # noqa: BLE001
                    pass
                root.after(200, on_close)
                return
            if _run_now:
                STATE["seen_run"] = True
            elif STATE.get("seen_run") and _st in ("done", "stopped", "error", "idle"):
                if not STATE.get("closing"):
                    STATE["closing"] = True
                    try:
                        foot.configure(text="任务已结束，窗口自动关闭…")
                    except Exception:                          # noqa: BLE001
                        pass
                    root.after(0, on_close)      # ★ 任务结束 / 被终止 → 立刻收起
                return
            active = bool(live.get("active"))
            thinking = live.get("thinking") or ""
            content = live.get("content") or ""
            notes = live.get("notes") or []

            parts = []
            for n in notes[-3:]:
                parts.append(("note", "· %s\n" % str(n)[:120]))
            if thinking:
                parts.append(("think", "💭 " + tail(thinking, 900) + "\n"))
            if content:
                parts.append(("", tail(content, 1200)))
            if not parts:
                parts.append(("dim", "（等待模型输出…）" if STATE["ok"] else "（后端未连接）"))

            sig = (tuple(parts), active)
            if sig != last["sig"]:
                last["sig"] = sig
                txt.configure(state="normal")
                txt.delete("1.0", "end")
                for tag, s in parts:
                    txt.insert("end", s, (tag,) if tag else ())
                txt.see("end")
                txt.configure(state="disabled")

            dot.configure(text=("● 思考中" if active else "● 空闲"),
                          fg=(C_ACCENT if active else C_DIM))
            st = str(ma.get("state") or "idle")
            cn = {"idle": "空闲", "running": "运行中", "paused": "已暂停",
                  "done": "已完成", "stopped": "已停止", "error": "出错"}.get(st, st)
            foot.configure(text="屏幕自动化：%s ｜ 后端 %s" % (cn, "在线" if STATE["ok"] else "离线"))
            btn_pause.configure(text=("▶ 继续" if st == "paused" else "⏸ 暂停"))
        except Exception:                                   # noqa: BLE001
            pass
        root.after(250, tick)

    threading.Thread(target=poller, daemon=True).start()
    tick()
    root.mainloop()


if __name__ == "__main__":
    main()
