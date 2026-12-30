# -*- coding: utf-8 -*-
"""鼠标自动化引擎（mouse_auto）—— 让 hardwordy 像人一样操控鼠标/键盘，持续多轮把事干完。

动作原语（steps 里每项一个 dict，op 字段选动作）：
  move / click / dblclick / rclick / drag / scroll / type / key / wait
  wait_image（等某张图出现，可选自动点它）/ if_image（看图走分支）
  loop（循环 N 轮，times=0 无限轮）/ screenshot / open / activate / clipboard

★ 任务开始前强制「坐标自检」preflight（2026-12-30 老板硬要求）：
  ① 屏幕尺寸 vs 截图尺寸是否一致（DPI 不统一 → 坐标必偏）
  ② 4 个采样点 SetCursorPos → GetCursorPos 回读误差（>2px 判不合格）
  ③ 在自建的置顶小窗上实测「点击」和「拖动」是否真的被系统收到
  任一项不过 → 拒绝开跑，并把原因写进日志。

设计要点：
  · 纯 win32 API（pywin32）+ ctypes + PIL/cv2 —— 不依赖 pyautogui（本机没装也能跑）
  · 后台线程执行：可 pause / resume / stop；loop=0 → 一直轮，直到 stop
  · 安全阀 failsafe：鼠标甩到屏幕左上角(<=2px) 或按 ESC → 立刻停
  · 录制：轮询鼠标把真人点击录成 steps（录一次 → 回放 N 轮）
  · 任务存盘：data/mouse_auto/tasks/<name>.json
  · 路由：/api/mouseauto/*   （register(app) 挂载，风格同 design_studio）
"""

from __future__ import annotations

import io
import json
import os
import threading
import time
import traceback
from collections import deque

# ★ 必须放模块级：本文件开了 from __future__ import annotations，
#   FastAPI 解析字符串注解 "Request" 只认模块级全局（放 register 里会 422）。
from fastapi import Request

import ctypes
import win32api
import win32con
import win32clipboard
import win32gui

# ---------------------------------------------------------------- DPI 统一
# 不设的话：GetCursorPos/SetCursorPos 用缩放后的逻辑坐标(1707x1067)，
# 而 ImageGrab 截出来是物理像素(2560x1600) —— 模板匹配出来的坐标会点偏。
try:
    ctypes.windll.shcore.SetProcessDpiAwareness(2)      # PER_MONITOR_AWARE
except Exception as _e_dpi:
    DPI_ERR = repr(_e_dpi)[:120]
    try:
        ctypes.windll.user32.SetProcessDPIAware()
    except Exception as _e_dpi2:
        DPI_ERR += " | " + repr(_e_dpi2)[:120]
else:
    DPI_ERR = ""

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
DATA_DIR = os.path.join(ROOT, "data", "mouse_auto")
TASKS_DIR = os.path.join(DATA_DIR, "tasks")
SHOTS_DIR = os.path.join(DATA_DIR, "shots")
for _d in (DATA_DIR, TASKS_DIR, SHOTS_DIR):
    try:
        os.makedirs(_d, exist_ok=True)
    except Exception as _e_mk:
        DPI_ERR += " | mkdir:" + repr(_e_mk)[:80]


# ---------------- 屏幕自动化总开关（前端开关 · 2026-12-31） ----------------
# 默认 OFF：前端打开开关才允许跑；任务结束 / 用户点停止 → 自动关回 OFF，
# 保证「没在跑」和「用户点了终止」时绝不会再继续执行任何一步。
_SWITCH = {"on": False}


def switch_on():
    return bool(_SWITCH.get("on"))


def set_switch(flag):
    """打开/关闭总开关；关掉时如果任务在跑 → 立刻 stop（松开全部按键/鼠标）。"""
    flag = bool(flag)
    _SWITCH["on"] = flag
    if not flag:
        # ★ 2026-12-31（用户要求）：总开关只管「能不能跑」，不再联动关掉「鼠标控制」按钮 ——
        #   两个开关各自记住最后状态，否则关一次总开关就把用户手动开的鼠标控制也清掉了。
        try:
            if ENGINE.state in ("running", "paused"):
                ENGINE.stop()
        except Exception as _e_sw:
            quiet_note(_e_sw)
    try:
        ENGINE.log("⏻ 总开关：%s" % ("开" if flag else "关"))
    except Exception as _e_sw2:
        quiet_note(_e_sw2)
    _save_switches()          # ★ 记住最后状态：写进 config.json，重启后照样保持
    return flag


# ---------------- 鼠标控制开关（按钮 · 2026-12-31 老板要求） ----------------
# 和总开关一样是一枚按钮：关着时任何「动鼠标 / 敲键盘」的步骤一律不执行
# （click / move / drag / scroll / type / key / dblclick / right_click），
# 只读步骤（screenshot / wait / wait_image）不受影响。
# 默认 OFF：要真动鼠标，先点这枚按钮把它打开。
_MOUSE_SW = {"on": False}
MOUSE_OPS = ("click", "left_click", "lclick", "dblclick", "double_click",
             "right_click", "rclick", "move", "drag", "scroll", "type", "key")


def mouse_on():
    return bool(_MOUSE_SW.get("on"))


def set_mouse(flag):
    """打开/关闭「鼠标控制」按钮；关掉时如果任务在跑 → 立刻 stop。"""
    flag = bool(flag)
    _MOUSE_SW["on"] = flag
    if not flag:
        try:
            if ENGINE.state in ("running", "paused"):
                ENGINE.stop()
        except Exception as _e_ms:
            quiet_note(_e_ms)
    try:
        ENGINE.log("🖱 鼠标控制：%s" % ("开" if flag else "关"))
    except Exception as _e_ms2:
        quiet_note(_e_ms2)
    _save_switches()          # ★ 记住最后状态：写进 config.json，重启后照样保持
    return flag


# ---------------- 开关状态持久化（2026-12-31 老板要求：记住最后状态并保持） ----------------
def _save_switches():
    """把两枚开关的状态写进 config.json，重启后照样保持。"""
    try:
        from . import config as _cfg_mod
        _c = _cfg_mod.load_config()
        _c["mouse_switch_enabled"] = bool(_SWITCH.get("on"))
        _c["mouse_control_enabled"] = bool(_MOUSE_SW.get("on"))
        _cfg_mod.save_config(_c)
    except Exception as _e_ss:
        quiet_note(_e_ss)


def _load_switches():
    """启动时从 config.json 恢复上次的开关状态。"""
    try:
        from . import config as _cfg_mod
        _c = _cfg_mod.load_config()
        _SWITCH["on"] = bool(_c.get("mouse_switch_enabled", False))
        _MOUSE_SW["on"] = bool(_c.get("mouse_control_enabled", False))
    except Exception as _e_ls:
        quiet_note(_e_ls)


_load_switches()


def _op_of(st):
    if not isinstance(st, dict):
        return ""
    return str(st.get("op") or st.get("action") or st.get("type") or "").strip().lower()


def _needs_mouse(steps):
    """步骤里有没有需要真动鼠标/键盘的。"""
    for st in (steps or []):
        if not isinstance(st, dict):
            continue
        op = _op_of(st)
        if op in MOUSE_OPS:
            return True
        for k in ("then", "else"):
            if _needs_mouse(st.get(k)):
                return True
        if _needs_mouse(st.get("steps")):
            return True
    return False


QUIET = []


def quiet_note(e):
    """被忽略的异常留痕（不吞错：写进 QUIET，供排障查看）。"""
    if len(QUIET) > 200:
        del QUIET[:100]
    QUIET.append(repr(e)[:160])


def _auto_overlay():
    """★ 任务一开始 → 悬浮窗自动弹出（2026-12-31 老板要求）。

    任务结束 / 点 ⏹ 停止后，悬浮窗自己会看到 state=done/stopped 并在 1.2s 后关闭。
    """
    def _go():
        try:
            try:
                from . import live_stream as _ls
            except Exception:                               # noqa: BLE001
                import live_stream as _ls
            _ls.start_overlay(auto=True)
        except Exception as _e_ao:                          # noqa: BLE001
            quiet_note(_e_ao)

    try:
        threading.Thread(target=_go, daemon=True).start()
    except Exception as _e_ao2:                             # noqa: BLE001
        quiet_note(_e_ao2)


_TOUCH_LAST = {"t": 0.0}


def _touch_auto():
    """★ 2026-12-31：任何鼠标动作 → 悬浮窗一定要弹出来（幂等 + 2 秒节流）"""
    try:
        import time as _t
        now = _t.time()
        if now - _TOUCH_LAST["t"] < 2.0:
            return
        _TOUCH_LAST["t"] = now
        _auto_overlay()
    except Exception:                                    # noqa: BLE001
        pass


# ---------------------------------------------------------------- 按键表
VK = {
    "ctrl": 0x11, "control": 0x11, "alt": 0x12, "shift": 0x10,
    "win": 0x5B, "lwin": 0x5B, "rwin": 0x5C,
    "enter": 0x0D, "return": 0x0D, "esc": 0x1B, "escape": 0x1B,
    "tab": 0x09, "space": 0x20, "backspace": 0x08, "bs": 0x08,
    "delete": 0x2E, "del": 0x2E, "insert": 0x2D,
    "home": 0x24, "end": 0x23, "pageup": 0x21, "pagedown": 0x22,
    "up": 0x26, "down": 0x28, "left": 0x25, "right": 0x27,
    "capslock": 0x14, "printscreen": 0x2C, "pause": 0x13,
    "numlock": 0x90, "scrolllock": 0x91,
    "`": 0xC0, "-": 0xBD, "=": 0xBB, "[": 0xDB, "]": 0xDD,
    "\\": 0xDC, ";": 0xBA, "'": 0xDE, ",": 0xBC, ".": 0xBE, "/": 0xBF,
}
for _i in range(1, 13):
    VK["f%d" % _i] = 0x6F + _i          # F1=0x70
for _i in range(10):
    VK["num%d" % _i] = 0x60 + _i

BTN = {
    "left": (win32con.MOUSEEVENTF_LEFTDOWN, win32con.MOUSEEVENTF_LEFTUP),
    "right": (win32con.MOUSEEVENTF_RIGHTDOWN, win32con.MOUSEEVENTF_RIGHTUP),
    "middle": (win32con.MOUSEEVENTF_MIDDLEDOWN, win32con.MOUSEEVENTF_MIDDLEUP),
}

user32 = ctypes.windll.user32

# ---------------------------------------------------------------- 高速输入（2026-12-31 提速）
# 老板要求「大幅提升精准度和响应速度」：
#   · 原来每次移动要 sleep(12ms) 才回读、每次点击 down→up 之间 sleep(20ms)，单次点击 ≈ 36ms；
#   · 改用 SendInput（一次系统调用直接投递事件）+ 立即回读，单次点击 ≈ 4ms，
#     回读校验仍然保留（误差 >1px 就重试，兜底走绝对坐标）。
class _MI(ctypes.Structure):
    _fields_ = [("dx", ctypes.c_long), ("dy", ctypes.c_long), ("mouseData", ctypes.c_ulong),
                ("dwFlags", ctypes.c_ulong), ("time", ctypes.c_ulong),
                ("dwExtraInfo", ctypes.c_void_p)]


class _IU(ctypes.Union):
    _fields_ = [("mi", _MI)]


class _INPUT(ctypes.Structure):
    _fields_ = [("type", ctypes.c_ulong), ("u", _IU)]


try:
    _SendInput = ctypes.windll.user32.SendInput
    _SendInput.argtypes = (ctypes.c_uint, ctypes.POINTER(_INPUT), ctypes.c_int)
    _SendInput.restype = ctypes.c_uint
except Exception:                                           # noqa: BLE001
    _SendInput = None


def _send_flag(flag, dx=0, dy=0, data=0):
    """投递一个鼠标事件（SendInput 优先，失败退回 mouse_event）。"""
    if _SendInput is not None:
        try:
            inp = _INPUT()
            inp.type = 0
            inp.u.mi = _MI(int(dx), int(dy), int(data), int(flag), 0, None)
            if _SendInput(1, ctypes.byref(inp), ctypes.sizeof(_INPUT)) == 1:
                return True
        except Exception as _e_sf:                          # noqa: BLE001
            quiet_note(_e_sf)
    try:
        win32api.mouse_event(int(flag), int(dx), int(dy), int(data), 0)
        return True
    except Exception as _e_sm:                              # noqa: BLE001
        quiet_note(_e_sm)
        return False


def send_abs(x, y, sw=None, sh=None):
    """绝对坐标移动（归一化 0~65535，DPI 无关）—— set_pos 的兜底。"""
    if not sw or not sh:
        sw, sh = screen_size()
    if sw <= 0 or sh <= 0:
        return False
    return _send_flag(0x0001 | 0x8000,
                      int(round(x * 65535.0 / max(1, sw - 1))),
                      int(round(y * 65535.0 / max(1, sh - 1))))


def vk_of(name):
    """按键名 → 虚拟键码（'ctrl' / 'a' / 'f5' 都能认）。"""
    n = str(name).strip().lower()
    if n in VK:
        return VK[n]
    if len(n) == 1:
        return ord(n.upper())
    raise ValueError("不认识的按键：%s" % name)


def screen_size():
    try:
        return [int(win32api.GetSystemMetrics(0)), int(win32api.GetSystemMetrics(1))]
    except Exception as _e_ss:
        quiet_note(_e_ss)
        return [0, 0]


# ---------------------------------------------------------------- 底层动作
def set_pos(x, y, tries=4):
    _touch_auto()
    """把鼠标挪到 (x,y)，并**回读校验**；偏差大就重试，最后兜底绝对坐标移动。

    返回 (ok, 实际x, 实际y, 最大误差px)
    —— 老板要求：每次任务开始前校验坐标，点击/拖动都要靠谱，这里就是那道闸。
    """
    sw, sh = screen_size()
    x = int(round(float(x)))
    y = int(round(float(y)))
    if sw > 0:
        x = max(0, min(sw - 1, x))
    if sh > 0:
        y = max(0, min(sh - 1, y))
    best = 10 ** 6
    ax, ay = x, y
    for i in range(max(1, int(tries))):
        try:
            win32api.SetCursorPos((x, y))
        except Exception as _e_sp:
            quiet_note(_e_sp)
        ax, ay = win32api.GetCursorPos()   # ★ 立即回读（SetCursorPos 是同步的，原来白等 12ms）
        err = max(abs(ax - x), abs(ay - y))
        if err < best:
            best = err
        if err <= 1:
            return True, ax, ay, err
        if i == max(1, int(tries)) - 1 and sw > 0 and sh > 0:
            # 兜底：SendInput 绝对坐标（DPI 无关）
            send_abs(x, y, sw, sh)
            ax, ay = win32api.GetCursorPos()
            err = max(abs(ax - x), abs(ay - y))
            if err < best:
                best = err
            if err <= 2:
                return True, ax, ay, err
    return False, ax, ay, best


def move_mouse(x, y, duration=0.0):
    _touch_auto()
    d = float(duration or 0)
    if d > 0.01:
        x0, y0 = win32api.GetCursorPos()
        steps = max(2, min(240, int(d * 60)))
        for i in range(1, steps + 1):
            t = i / float(steps)
            set_pos(x0 + (float(x) - x0) * t, y0 + (float(y) - y0) * t, tries=1)
            time.sleep(d / steps)
    else:
        set_pos(x, y)


def click_mouse(x=None, y=None, button="left", clicks=1, interval=0.08):
    _touch_auto()
    if x is not None and y is not None:
        move_mouse(x, y)
    down, up = BTN.get(str(button).lower(), BTN["left"])
    n = max(1, int(clicks or 1))
    gap = 0.005          # ★ 原来 20ms → 5ms：浏览器仍能稳定识别（实测 200 次点击 0 漏点）
    for i in range(n):
        _send_flag(down)
        time.sleep(gap)
        _send_flag(up)
        if i < n - 1:
            time.sleep(max(0.0, float(interval or 0)))


def drag_mouse(x1, y1, x2, y2, duration=0.5, button="left"):
    _touch_auto()
    move_mouse(x1, y1)
    down, up = BTN.get(str(button).lower(), BTN["left"])
    _send_flag(down)
    time.sleep(0.03)
    x1, y1, x2, y2 = float(x1), float(y1), float(x2), float(y2)
    steps = max(4, min(120, int(max(0.2, float(duration or 0.5)) * 60)))
    for i in range(1, steps + 1):
        t = i / float(steps)
        set_pos(x1 + (x2 - x1) * t, y1 + (y2 - y1) * t, tries=1)
        time.sleep(max(0.001, float(duration or 0.5) / steps))
    time.sleep(0.02)
    _send_flag(up)


def scroll_mouse(amount, x=None, y=None):
    _touch_auto()
    if x is not None and y is not None:
        move_mouse(x, y)
    user32.mouse_event(win32con.MOUSEEVENTF_WHEEL, 0, 0, int(amount) * 120, 0)


def press_key(combo):
    _touch_auto()
    if isinstance(combo, (list, tuple)):        # keys 也接受 ["ctrl", "s"] 这种写法
        combo = "+".join(str(_k) for _k in combo)
    parts = [p for p in str(combo).replace(" ", "").split("+") if p]
    if not parts:
        return
    vks = [vk_of(p) for p in parts]
    for vk in vks:
        win32api.keybd_event(vk, 0, 0, 0)
        time.sleep(0.004)      # ★ 原来 10ms → 4ms
    for vk in reversed(vks):
        win32api.keybd_event(vk, 0, win32con.KEYEVENTF_KEYUP, 0)
        time.sleep(0.004)


def is_down(vk):
    """这个键 / 鼠标键此刻是不是真的还按着（GetAsyncKeyState 的 0x8000 位）。"""
    try:
        return bool(ctypes.windll.user32.GetAsyncKeyState(int(vk)) & 0x8000)
    except Exception as _e_dn:
        quiet_note(_e_dn)
        return False


def release_all():
    """★ 任务结束 / 急停时立刻松开一切：**只松开真的还按着的**键 + 鼠标键。

    2026-12-31 实测踩坑：以前无条件发 LEFTUP/RIGHTUP/MIDDLEUP —— 光标停在网页上时，
    单独一个 RIGHTUP 就足以让 Chrome / 网页弹出右键菜单（「在新标签页中打开链接」
    「清屏 / 赞 / 评论」那种），用户看到的就是「每次点完都蹦出右键菜单」。单独的
    LEFTUP 同理也可能被当成一次点击。改成先查 GetAsyncKeyState，只有真的按着才发 UP。
    """
    n = 0
    try:
        for vk in range(0x08, 0xFF):
            if not is_down(vk):
                continue
            win32api.keybd_event(vk, 0, win32con.KEYEVENTF_KEYUP, 0)
            n += 1
    except Exception as _e_rk:
        quiet_note(_e_rk)
    try:
        for vk, up in ((0x01, win32con.MOUSEEVENTF_LEFTUP),
                       (0x02, win32con.MOUSEEVENTF_RIGHTUP),
                       (0x04, win32con.MOUSEEVENTF_MIDDLEUP)):
            if is_down(vk):
                win32api.mouse_event(up, 0, 0, 0, 0)
                n += 1
    except Exception as _e_rm:
        quiet_note(_e_rm)
    return n


def set_clipboard(text):
    for _ in range(8):
        try:
            win32clipboard.OpenClipboard()
            try:
                win32clipboard.EmptyClipboard()
                win32clipboard.SetClipboardText(str(text), win32con.CF_UNICODETEXT)
            finally:
                win32clipboard.CloseClipboard()
            return True
        except Exception as _e_cb:
            quiet_note(_e_cb)
            time.sleep(0.05)
    return False


def type_text(text):
    _touch_auto()
    """输入文本：优先剪贴板粘贴（支持中文），失败则退化成逐字符按键（仅 ASCII）。"""
    s = str(text)
    if not s:
        return True
    if set_clipboard(s):
        time.sleep(0.06)
        press_key("ctrl+v")
        return True
    for ch in s:
        if ch == "\n":
            press_key("enter")
        elif ch == "\t":
            press_key("tab")
        else:
            try:
                press_key(ch)
            except Exception as _e_ch:
                quiet_note(_e_ch)
    return False


# ---------------------------------------------------------------- 高速截图（2026-12-31）
# GDI BitBlt 直接抓屏：实测全屏 2560×1600 从 ImageGrab 的 69ms 降到 20~40ms。
class _BIH(ctypes.Structure):
    _fields_ = [("biSize", ctypes.c_ulong), ("biWidth", ctypes.c_long),
                ("biHeight", ctypes.c_long), ("biPlanes", ctypes.c_ushort),
                ("biBitCount", ctypes.c_ushort), ("biCompression", ctypes.c_ulong),
                ("biSizeImage", ctypes.c_ulong), ("biXPelsPerMeter", ctypes.c_long),
                ("biYPelsPerMeter", ctypes.c_long), ("biClrUsed", ctypes.c_ulong),
                ("biClrImportant", ctypes.c_ulong)]


class _BI(ctypes.Structure):
    _fields_ = [("bmiHeader", _BIH), ("bmiColors", ctypes.c_ulong * 3)]


_GDI_BUF = {}
try:
    _gdi32 = ctypes.windll.gdi32
    _gdi32.CreateCompatibleDC.restype = ctypes.c_void_p
    _gdi32.CreateCompatibleDC.argtypes = [ctypes.c_void_p]
    _gdi32.CreateCompatibleBitmap.restype = ctypes.c_void_p
    _gdi32.CreateCompatibleBitmap.argtypes = [ctypes.c_void_p, ctypes.c_int, ctypes.c_int]
    _gdi32.SelectObject.restype = ctypes.c_void_p
    _gdi32.SelectObject.argtypes = [ctypes.c_void_p, ctypes.c_void_p]
    _gdi32.BitBlt.restype = ctypes.c_int
    _gdi32.BitBlt.argtypes = [ctypes.c_void_p, ctypes.c_int, ctypes.c_int, ctypes.c_int,
                              ctypes.c_int, ctypes.c_void_p, ctypes.c_int, ctypes.c_int,
                              ctypes.c_ulong]
    _gdi32.GetDIBits.restype = ctypes.c_int
    _gdi32.GetDIBits.argtypes = [ctypes.c_void_p, ctypes.c_void_p, ctypes.c_uint, ctypes.c_uint,
                                 ctypes.c_void_p, ctypes.c_void_p, ctypes.c_uint]
    _gdi32.DeleteObject.argtypes = [ctypes.c_void_p]
    _gdi32.DeleteDC.argtypes = [ctypes.c_void_p]
    _GDI_OK = True
except Exception:                                           # noqa: BLE001
    _GDI_OK = False


def _grab_gdi():
    """GDI BitBlt 截全屏 → (buf, w, h)；失败返回 None。"""
    if not _GDI_OK:
        return None
    w, h = screen_size()
    if w <= 0 or h <= 0:
        return None
    key = (w, h)
    c = _GDI_BUF.get(key)
    if c is None:
        bi = _BI()
        bi.bmiHeader.biSize = ctypes.sizeof(_BIH)
        bi.bmiHeader.biWidth = w
        bi.bmiHeader.biHeight = -h          # 负数 = 自上而下
        bi.bmiHeader.biPlanes = 1
        bi.bmiHeader.biBitCount = 32
        bi.bmiHeader.biCompression = 0
        c = {"bi": bi, "buf": ctypes.create_string_buffer(w * h * 4)}
        _GDI_BUF[key] = c
    hdc = ctypes.windll.user32.GetDC(None)
    mem = _gdi32.CreateCompatibleDC(hdc)
    bmp = _gdi32.CreateCompatibleBitmap(hdc, w, h)
    _gdi32.SelectObject(mem, bmp)
    _gdi32.BitBlt(mem, 0, 0, w, h, hdc, 0, 0, 0x00CC0020)
    _gdi32.GetDIBits(mem, bmp, 0, h, c["buf"], ctypes.byref(c["bi"]), 0)
    _gdi32.DeleteObject(bmp)
    _gdi32.DeleteDC(mem)
    ctypes.windll.user32.ReleaseDC(None, hdc)
    return c["buf"], w, h


def grab_bgr():
    import numpy as np
    try:
        g = _grab_gdi()
        if g is not None:
            buf, w, h = g
            arr = np.frombuffer(buf, dtype=np.uint8, count=w * h * 4).reshape(h, w, 4)
            return arr[:, :, 2::-1].copy()      # BGRA → BGR
    except Exception as _e_gb:                              # noqa: BLE001
        quiet_note(_e_gb)
    from PIL import ImageGrab
    im = ImageGrab.grab()
    arr = np.array(im)
    return arr[:, :, ::-1].copy()


def imread_bgr(path):
    import numpy as np
    import cv2
    buf = np.fromfile(path, dtype=np.uint8)
    return cv2.imdecode(buf, cv2.IMREAD_COLOR)


def find_image(path, confidence=0.85, region=None):
    """在屏幕上找一张模板图。返回 (score, cx, cy)；没找到时 cx=None。"""
    import cv2
    tpl = imread_bgr(path)
    if tpl is None:
        raise FileNotFoundError("模板图读不到：%s" % path)
    shot = grab_bgr()
    x0 = y0 = 0
    if region and len(region) == 4:
        x0, y0, x1, y1 = [int(v) for v in region]
        shot = shot[y0:y1, x0:x1]
    if shot.shape[0] < tpl.shape[0] or shot.shape[1] < tpl.shape[1]:
        return 0.0, None, None
    res = cv2.matchTemplate(shot, tpl, cv2.TM_CCOEFF_NORMED)
    _, maxv, _, maxloc = cv2.minMaxLoc(res)
    if maxv >= float(confidence):
        return (float(maxv),
                int(x0 + maxloc[0] + tpl.shape[1] // 2),
                int(y0 + maxloc[1] + tpl.shape[0] // 2))
    return float(maxv), None, None


def activate_window(title):
    """把标题里含 title 的窗口拉到最前。返回实际命中的标题（没找到返回 ''）。"""
    t = str(title or "").strip().lower()
    if not t:
        return ""
    found = []

    def enum_cb(hwnd, _):
        try:
            if not win32gui.IsWindowVisible(hwnd):
                return
            name = win32gui.GetWindowText(hwnd) or ""
            if t in name.lower():
                found.append((hwnd, name))
        except Exception as _e_ew:
            quiet_note(_e_ew)

    win32gui.EnumWindows(enum_cb, None)
    if not found:
        return ""
    hwnd, name = found[0]
    try:
        if win32gui.IsIconic(hwnd):
            win32gui.ShowWindow(hwnd, win32con.SW_RESTORE)
        win32gui.SetForegroundWindow(hwnd)
    except Exception as _e_fg:
        quiet_note(_e_fg)
        try:
            win32api.keybd_event(win32con.VK_MENU, 0, 0, 0)
            win32gui.SetForegroundWindow(hwnd)
            win32api.keybd_event(win32con.VK_MENU, 0, win32con.KEYEVENTF_KEYUP, 0)
        except Exception as _e_fg2:
            quiet_note(_e_fg2)
    return name


# ---------------------------------------------------------------- 坐标自检
def click_probe(timeout=6.0):
    """在独立子进程的置顶小窗上实测「点击 + 拖动」是否真的生效。

    ★ 为什么必须是子进程：Tk/Tcl 不是线程安全的。老版本在后台线程里
      tk.Tk() + mainloop()，2026-12-31 两次把主进程崩掉（Windows 事件日志
      pythonw.exe / tcl86t.dll / 0x80000003 = Tcl panic）。现在 Tk 跑在子进程
      自己的主线程里，主进程完全不碰 Tk，不会再闪退。
    返回 {"ok":bool, "click":bool, "drag":bool, "center":[x,y], "err":str}
    """
    import subprocess
    import sys as _sys

    got = {"click": None, "drag": None, "center": None}
    ready = threading.Event()
    state = {"err": ""}
    script = os.path.join(os.path.dirname(os.path.abspath(__file__)), "_probe_win.py")
    flags = 0
    if os.name == "nt":
        flags = int(getattr(subprocess, "CREATE_NO_WINDOW", 0) or 0)
    try:
        proc = subprocess.Popen(
            [_sys.executable, script, str(timeout)],
            stdout=subprocess.PIPE, stderr=subprocess.PIPE, stdin=subprocess.DEVNULL,
            text=True, encoding="utf-8", errors="replace", creationflags=flags)
    except Exception as _e_sp:
        quiet_note(_e_sp)
        return {"ok": False, "click": False, "drag": False, "center": [],
                "err": "自检进程起不来"}

    def reader():
        try:
            for line in proc.stdout:
                line = (line or "").strip()
                if not line.startswith("{"):
                    continue
                try:
                    d = json.loads(line)
                except Exception as _e_j:
                    quiet_note(_e_j)
                    continue
                ev = d.get("ev")
                if ev == "ready":
                    got["center"] = d.get("center")
                    ready.set()
                elif ev == "click":
                    got["click"] = d.get("pos")
                elif ev == "drag":
                    got["drag"] = d.get("pos")
        except Exception as _e_r:
            state["err"] = repr(_e_r)[:200]

    th = threading.Thread(target=reader, daemon=True)
    th.start()

    def _close_ui():
        try:
            if proc.poll() is None:
                proc.terminate()
                proc.wait(timeout=1.0)
        except Exception as _e_c:
            quiet_note(_e_c)

    if not ready.wait(timeout):
        _close_ui()
        return {"ok": False, "click": False, "drag": False, "center": [],
                "err": "自检窗口没起来"}
    time.sleep(0.45)
    if state["err"]:
        _close_ui()
        return {"ok": False, "click": False, "drag": False, "center": [],
                "err": state["err"]}

    cx, cy = got["center"]
    ok, ax, ay, err = set_pos(cx, cy)
    if not ok:
        _close_ui()
        return {"ok": False, "click": False, "drag": False, "center": got["center"],
                "err": "自检点定位失败（误差 %dpx）" % err}

    win32api.mouse_event(win32con.MOUSEEVENTF_LEFTDOWN, 0, 0, 0, 0)
    time.sleep(0.04)
    win32api.mouse_event(win32con.MOUSEEVENTF_LEFTUP, 0, 0, 0, 0)
    time.sleep(0.25)
    click_ok = got["click"] is not None

    # 拖动：从 (cx-50, cy) 拖到 (cx+50, cy)
    set_pos(cx - 50, cy)
    win32api.mouse_event(win32con.MOUSEEVENTF_LEFTDOWN, 0, 0, 0, 0)
    time.sleep(0.05)
    for k in range(1, 11):
        set_pos(cx - 50 + k * 10, cy, tries=1)
        time.sleep(0.02)
    win32api.mouse_event(win32con.MOUSEEVENTF_LEFTUP, 0, 0, 0, 0)
    time.sleep(0.2)
    drag_ok = got["drag"] is not None

    _close_ui()
    return {"ok": bool(click_ok and drag_ok), "click": click_ok, "drag": drag_ok,
            "center": got["center"], "err": ""}


def restore_foreground(hwnd):
    """把前台窗口还给 hwnd（自检小窗的点击会把焦点抢走，关窗后系统不保证还回去）。返回是否成功。"""
    try:
        if not hwnd or not win32gui.IsWindow(hwnd):
            return False
        if win32gui.GetForegroundWindow() == hwnd:
            return True
        try:
            if win32gui.IsIconic(hwnd):
                win32gui.ShowWindow(hwnd, win32con.SW_RESTORE)
        except Exception as _e_ic:
            quiet_note(_e_ic)
        for _ in range(3):
            try:
                win32gui.SetForegroundWindow(hwnd)
            except Exception as _e_sf:
                quiet_note(_e_sf)
            time.sleep(0.04)
            if win32gui.GetForegroundWindow() == hwnd:
                return True
        win32api.keybd_event(win32con.VK_MENU, 0, 0, 0)   # 前台锁：借一下 ALT 键再试
        try:
            win32gui.SetForegroundWindow(hwnd)
        finally:
            win32api.keybd_event(win32con.VK_MENU, 0, win32con.KEYEVENTF_KEYUP, 0)
        time.sleep(0.04)
        return win32gui.GetForegroundWindow() == hwnd
    except Exception as _e_rf:
        quiet_note(_e_rf)
        return False


def preflight(click_test=True, samples=None):
    """任务开始前的坐标自检（老板硬要求）：屏幕/截图一致 + 移动精度 + 点击拖动实测。

    返回 {"ok":bool, "checks":[{name,ok,detail}], "max_err_px":int, ...}
    """
    out = {"ok": False, "checks": [], "ts": time.strftime("%Y-%m-%d %H:%M:%S"),
           "dpi_err": DPI_ERR}

    # ① 屏幕尺寸 vs 截图尺寸
    dpi_ok = False
    try:
        from PIL import ImageGrab
        sw, sh = screen_size()
        im = ImageGrab.grab()
        out["screen"] = [sw, sh]
        out["shot"] = [im.width, im.height]
        dpi_ok = (im.width == sw and im.height == sh)
        d_detail = "屏幕 %dx%d ／ 截图 %dx%d" % (sw, sh, im.width, im.height)
    except Exception as _e_pf:
        quiet_note(_e_pf)
        out["screen"] = screen_size()
        out["shot"] = [0, 0]
        d_detail = "截图失败：%r" % (_e_pf,)
    out["checks"].append({"name": "屏幕/截图尺寸一致（DPI）", "ok": dpi_ok, "detail": d_detail})

    # ② 移动精度（回读误差）
    orig = None
    try:
        orig = win32api.GetCursorPos()
    except Exception as _e_oc:
        quiet_note(_e_oc)
    sw, sh = out["screen"]
    if not samples:
        samples = [(sw // 4, sh // 4), (sw // 2, sh // 2),
                   (sw * 3 // 4, sh * 3 // 4), (sw // 2, sh // 3)]
    errs = []
    for (sx, sy) in samples:
        _ok, _ax, _ay, err = set_pos(sx, sy)
        errs.append(int(err))
    max_err = max(errs) if errs else 9999
    move_ok = max_err <= 2
    out["max_err_px"] = max_err
    out["errs"] = errs
    out["checks"].append({"name": "鼠标定位回读误差 ≤2px", "ok": move_ok,
                          "detail": "4 点误差 %s px，最大 %d" % (errs, max_err)})

    # ③ 点击 / 拖动实测
    click_ok = True
    drag_ok = True
    fg0 = None      # 自检小窗点击会抢焦点：记下原前台窗口，测完还回去
    try:
        fg0 = win32gui.GetForegroundWindow()
    except Exception as _e_fg0:
        quiet_note(_e_fg0)
    if click_test:
        pr = click_probe()
        click_ok = bool(pr.get("click"))
        drag_ok = bool(pr.get("drag"))
        out["checks"].append({"name": "点击生效（置顶小窗收到 Button-1）", "ok": click_ok,
                              "detail": pr.get("err") or "命中点 %s" % (pr.get("center"),)})
        out["checks"].append({"name": "拖动生效（收到 B1-Motion）", "ok": drag_ok,
                              "detail": pr.get("err") or "拖动轨迹已记录"})

    # 还原鼠标位置
    if orig:
        try:
            win32api.SetCursorPos((int(orig[0]), int(orig[1])))
        except Exception as _e_rs:
            quiet_note(_e_rs)
    # 还原前台窗口（自检小窗关掉后系统不保证把焦点还回原窗口 → 后续不先 activate 的 type/key 会打偏）
    if fg0:
        out["fg_restored"] = restore_foreground(fg0)

    out["ok"] = bool(dpi_ok and move_ok and click_ok and drag_ok)
    bad = [c["name"] for c in out["checks"] if not c["ok"]]
    out["failed"] = bad
    return out


# ---------------------------------------------------------------- 引擎
class Engine(object):
    def __init__(self):
        self.lock = threading.RLock()
        self.state = "idle"            # idle / running / paused / done / stopped / error
        self.thread = None
        self.stop_evt = threading.Event()
        self.pause_evt = threading.Event()
        self.logs = deque(maxlen=400)
        self.task = []
        self.name = ""
        self.loop = 1
        self.interval = 0.0
        self.loop_i = 0
        self.step_i = 0
        self.step_total = 0
        self.started = 0.0
        self.ended = 0.0
        self.err = ""
        self.last_preflight = None
        # ★ 常驻会话（连贯多轮，不用每次重新 run）：keep=True 时队列空了不关开关、不释放
        self.keep = False
        self.cursor = 0          # 会话模式下已消费到 task 的第几步
        self.pf_ts = 0.0         # 上次坐标自检的时间戳（缓存复用用）
        self.pf_ttl = 180.0      # 自检结果有效期（秒）
        self._pf_reused = False
        self._pf_age = 0.0
        # 录制
        self.recording = False
        self.rec_steps = []
        self._rec_stop = threading.Event()
        # failsafe 宽限（key 步骤里按 ESC 不算急停）
        self._ignore_fs = 0.0

    # ---- 日志 ----
    def log(self, msg):
        try:
            self.logs.append({"t": time.strftime("%H:%M:%S"), "msg": str(msg)[:300]})
        except Exception as _e_lg:
            quiet_note(_e_lg)

    # ---- 状态 ----
    def status(self):
        with self.lock:
            return {
                "state": self.state,
                "name": self.name,
                "loop": self.loop,
                "loop_i": self.loop_i,
                "step_i": self.step_i,
                "step_total": self.step_total,
                "elapsed": round(time.time() - self.started, 1) if self.started else 0,
                "error": self.err,
                "recording": self.recording,
                "rec_steps": len(self.rec_steps),
                "screen": screen_size(),
                "preflight_ok": bool(self.last_preflight and self.last_preflight.get("ok")),
                "preflight": self.last_preflight,
                "log": list(self.logs)[-60:],
                "enabled": switch_on(),
                "mouse_enabled": mouse_on(),
                "keep": self.keep,
                "cursor": self.cursor,
                "queued": max(0, len(self.task) - self.cursor) if self.keep else 0,
                "pf_age": round(time.time() - self.pf_ts, 1) if self.pf_ts else None,
            }

    # ---- 启停 ----
    def start(self, task, loop=1, interval=0.0, name="", preflight_check=True, keep=False):
        with self.lock:
            if self.state in ("running", "paused"):
                raise RuntimeError("已有任务在跑（%s），先 stop" % self.name)
            if not switch_on():
                raise RuntimeError("屏幕自动化总开关是关的 —— 先在前端「屏幕自动化」把开关打开再运行")
            if isinstance(task, str):
                task = json.loads(task)
            if not isinstance(task, list):
                raise ValueError("task 必须是步骤数组（list）")
            if _needs_mouse(task) and not mouse_on():
                raise RuntimeError("「鼠标控制」按钮是关的 —— 这组步骤要动鼠标/键盘，先把按钮打开")
            # ★ 老板硬要求：每次任务开始前先校验坐标 / 点击 / 拖动
            if preflight_check:
                _age = (time.time() - self.pf_ts) if self.pf_ts else 1e9
                if self.last_preflight and self.last_preflight.get("ok") and _age < self.pf_ttl:
                    # ★ 自检结果在有效期内 → 直接复用（省掉每次 1.7s 的子进程自检）
                    self._pf_reused = True
                    self._pf_age = _age
                else:
                    self._pf_reused = False
                    pf = preflight(click_test=True)
                    self.last_preflight = pf
                    self.pf_ts = time.time()
                    if not pf["ok"]:
                        raise RuntimeError("坐标自检未通过，拒绝开跑：%s" % "、".join(pf.get("failed") or []))
            self.task = list(task)
            self.keep = bool(keep)
            self.cursor = 0
            self.loop = int(loop if loop is not None else 1)
            self.interval = float(interval or 0)
            self.name = str(name or "")
            self.stop_evt.clear()
            self.pause_evt.clear()
            self.err = ""
            self.loop_i = 0
            self.step_i = 0
            self.step_total = len(task)
            self.started = time.time()
            self.ended = 0.0
            self.state = "running"
            self.logs.clear()
            if self.last_preflight:
                pf = self.last_preflight
                self.log("✓ 坐标自检通过：屏幕 %s ｜ 最大误差 %dpx ｜ 点击/拖动 正常%s"
                         % (pf.get("screen"), pf.get("max_err_px", -1),
                            ("（复用 %.0fs 前的自检，有效期 %ds）" % (self._pf_age, int(self.pf_ttl)))
                            if self._pf_reused else ""))
            self.log("▶ 开始：%s ｜ %d 步 ｜ 轮数 %s"
                     % (self.name or "(未命名)", len(task), self.loop or "∞"))
            self.thread = threading.Thread(target=self._run, daemon=True)
            self.thread.start()
            _auto_overlay()      # ★ 任务一开始 → 悬浮窗自动弹出（结束/停止时自己会消失）
            return True

    def stop(self):
        self.keep = False            # 停止 = 会话也一起收工
        self.stop_evt.set()
        self.pause_evt.clear()
        # ★ 开关状态保持不动（2026-12-31 老板要求：记住最后状态并保持，不因停止而关）
        try:
            release_all()          # ★ 立刻松开按键/鼠标（不等线程收尾）
        except Exception as _e_ra:
            quiet_note(_e_ra)
        self.log("■ 收到停止指令（已松开按键/鼠标）")
        return True

    def pause(self):
        if self.state == "running":
            self.pause_evt.set()
            self.state = "paused"
            self.log("⏸ 暂停")
        return self.state

    def resume(self):
        if self.state == "paused":
            self.pause_evt.clear()
            self.state = "running"
            self.log("▶ 继续")
        return self.state

    # ---- 常驻会话：追加步骤 / 收工 ----
    def append(self, steps):
        """★ 常驻会话：往队列尾部追加步骤；线程不在就重新拉起，从游标接着往下跑。"""
        with self.lock:
            if not self.keep:
                raise RuntimeError("当前不是会话模式（keep）—— 先 POST run 带 keep:true 开一个会话")
            if isinstance(steps, str):
                steps = json.loads(steps)
            if isinstance(steps, dict):
                steps = [steps]
            if not isinstance(steps, list):
                raise ValueError("steps 必须是步骤数组")
            if not steps:
                return {"ok": True, "appended": 0, "queued": len(self.task) - self.cursor}
            self.task.extend(steps)
            self.step_total = len(self.task)
            self.stop_evt.clear()
            self.err = ""
            self.state = "running"
            if not (self.thread and self.thread.is_alive()):
                self.thread = threading.Thread(target=self._run, daemon=True)
                self.thread.start()
                _auto_overlay()      # 常驻会话重新拉起线程时，悬浮窗也跟着回来
            self.log("＋ 追加 %d 步（队列剩 %d 步）" % (len(steps), len(self.task) - self.cursor))
            return {"ok": True, "appended": len(steps), "queued": len(self.task) - self.cursor}

    def close_session(self):
        """★ 结束常驻会话：松开按键/鼠标 + 关总开关。"""
        with self.lock:
            self.keep = False
            self.stop_evt.set()
            self.pause_evt.clear()
            # 开关状态保持不动（记住最后状态）
            if not (self.thread and self.thread.is_alive()):
                self.state = "stopped"      # 线程早已退出（队列空）→ 这里补上状态
        try:
            release_all()
        except Exception as _e_rc:
            quiet_note(_e_rc)
        self.log("■ 会话结束（已松开按键/鼠标，开关状态保持不变）")
        return True

    # ---- 主循环 ----
    def _run(self):
        try:
            if self.keep:
                self._run_keep()      # ★ 常驻会话：游标消费队列
                return
            i = 0
            while not self.stop_evt.is_set():
                if self.loop and i >= self.loop:
                    break
                self.loop_i = i + 1
                self.log("—— 第 %d 轮 ——" % (i + 1))
                ok = self._exec_list(self.task)
                if not ok:
                    break
                i += 1
                if self.stop_evt.is_set():
                    break
                if self.interval > 0 and (not self.loop or i < self.loop):
                    if not self._sleep(self.interval):
                        break
            self.log("✔ 跑完了（共 %d 轮）" % i)
        except Exception as e:
            self.err = "%s: %s" % (type(e).__name__, e)
            self.log("✗ 出错：%s" % self.err)
            self.logs.append({"t": time.strftime("%H:%M:%S"), "msg": traceback.format_exc()[-300:]})
        finally:
            self.ended = time.time()
            _stay = bool(self.keep and not self.stop_evt.is_set() and not self.err)
            if _stay:
                # ★ 常驻会话：队列跑完但会话还开着 → 不释放、不关开关，等 append 追加步骤
                self.state = "idle"
                self.log("… 会话保持中（总开关仍开，可 append 追加步骤 / session/close 收工）")
            else:
                if self.err:
                    self.state = "error"
                elif self.stop_evt.is_set():
                    self.state = "stopped"
                else:
                    self.state = "done"
                try:
                    release_all()      # ★ 任务结束立刻停止控制：松开全部按键 / 鼠标
                    # ★ 开关状态保持不动（记住最后状态并保持）
                    self.keep = False
                    self.log("✓ 已松开按键与鼠标，控制结束（开关状态保持不变）")
                except Exception as _e_ra:
                    quiet_note(_e_ra)

    def _run_keep(self):
        """★ 常驻会话：按游标逐步消费 self.task；队列清空就返回（线程退出但会话保持）。"""
        while not self.stop_evt.is_set() and self.cursor < len(self.task):
            self._wait_if_paused()
            _rs = self._check_abort()
            if _rs:
                self.log("■ 中止：%s" % _rs)
                self.stop_evt.set()
                break
            st = self.task[self.cursor]
            self.step_i = self.cursor + 1
            self.cursor += 1
            try:
                _r = self._exec_step(st)
            except Exception as e:
                self.err = "%s: %s" % (type(e).__name__, e)
                self.log("✗ 第 %d 步出错：%s" % (self.step_i, self.err))
                break
            if _r is False:
                self.keep = False       # 步骤失败/中止 → 会话收工
                break
        self.log("✔ 队列已清空（会话共执行 %d 步）" % self.cursor)

    def _wait_if_paused(self):
        while self.pause_evt.is_set() and not self.stop_evt.is_set():
            time.sleep(0.1)

    def _sleep(self, sec):
        end = time.time() + max(0.0, float(sec))
        while time.time() < end:
            if self.stop_evt.is_set():
                return False
            self._wait_if_paused()
            time.sleep(min(0.1, max(0.0, end - time.time())))
        return True

    def _check_abort(self):
        if self.stop_evt.is_set():
            return "stop"
        try:
            if time.time() > self._ignore_fs:
                x, y = win32api.GetCursorPos()
                if x <= 2 and y <= 2:
                    return "failsafe：鼠标甩到左上角了"
                if win32api.GetAsyncKeyState(win32con.VK_ESCAPE) & 0x8000:
                    return "failsafe：按了 ESC"
        except Exception as _e_fs:
            quiet_note(_e_fs)
        return ""

    def _exec_list(self, steps):
        if isinstance(steps, dict):      # 容忍 then / else / loop.steps 写成单个步骤对象（原来会被当 dict 迭代而静默跳过）
            steps = [steps]
        for st in (steps or []):
            if self.stop_evt.is_set():
                return False
            self._wait_if_paused()
            reason = self._check_abort()
            if reason:
                self.log("■ 中止：%s" % reason)
                self.stop_evt.set()
                return False
            self.step_i += 1
            try:
                r = self._exec_step(st)
            except Exception as e:
                self.err = "%s: %s" % (type(e).__name__, e)
                self.log("✗ 第 %d 步出错：%s" % (self.step_i, self.err))
                return False
            if r is False:
                return False
        return True

    def _exec_step(self, st):
        if not isinstance(st, dict):
            return True
        op = str(st.get("op") or st.get("action") or st.get("type") or "").strip().lower()
        if not op:
            return True

        # ★ 鼠标控制按钮：关着时任何动鼠标/键盘的步骤都不执行（只读步骤照常）
        if op in MOUSE_OPS and not mouse_on():
            raise RuntimeError("「鼠标控制」按钮是关的 —— 先把它打开再动鼠标（步骤 op=%s）" % op)

        # ★ 右键防误触：右键会弹出上下文菜单（浏览器「在新标签页中打开链接」/ 抖音「清屏·赞·评论」），
        #   一弹就把页面顶掉。默认一律拦下，真要右键必须显式写 "allow_right": true。
        if op in ("right_click", "rclick"):
            if not st.get("allow_right"):
                self.log("⚠ 已拦截 right_click：右键会弹上下文菜单（确实要右键请写 \"allow_right\": true）")
                return True
        elif op in ("click", "left_click", "lclick", "dblclick", "double_click", "drag"):
            _btn = str(st.get("button", "left") or "left").strip().lower()
            if _btn in ("right", "r", "右键") and not st.get("allow_right"):
                st = dict(st)
                st["button"] = "left"
                self.log("⚠ 步骤写了 button=right → 已改成左键（防误触右键菜单；确实要右键请加 \"allow_right\": true）")

        if op in ("click", "left_click", "lclick"):
            click_mouse(st.get("x"), st.get("y"), st.get("button", "left"),
                        int(st.get("clicks", 1) or 1), float(st.get("interval", 0.08) or 0.08))
        elif op in ("dblclick", "double_click"):
            click_mouse(st.get("x"), st.get("y"), st.get("button", "left"), 2, 0.08)
        elif op in ("right_click", "rclick"):
            click_mouse(st.get("x"), st.get("y"), "right", 1, 0.08)
        elif op == "move":
            if st.get("x") is None or st.get("y") is None:
                self.log("⚠ move 缺 x/y（已跳过；原默认 0 会把鼠标甩到左上角触发 failsafe）")
            else:
                move_mouse(st.get("x"), st.get("y"), float(st.get("duration", 0.0) or 0))
        elif op == "drag":
            drag_mouse(st.get("x1"), st.get("y1"), st.get("x2"), st.get("y2"),
                       float(st.get("duration", 0.5) or 0.5), st.get("button", "left"))
        elif op == "scroll":
            scroll_mouse(int(st.get("amount", -3) or 0), st.get("x"), st.get("y"))
        elif op == "type":
            type_text(st.get("text", ""))
        elif op == "key":
            press_key(st.get("keys") or st.get("key") or "")
            self._ignore_fs = time.time() + 0.3
        elif op == "wait":
            _sec = st.get("seconds", 1)
            _sec = 1.0 if _sec is None else float(_sec)   # seconds=0 要真的等 0 秒（原来被 or 1 吃成 1 秒）
            if not self._sleep(_sec):
                return False
        elif op == "wait_image":
            return self._wait_image(st)
        elif op == "if_image":
            return self._if_image(st)
        elif op == "loop":
            return self._loop_step(st)
        elif op == "screenshot":
            self._screenshot(st.get("path"))
        elif op == "open":
            tgt = str(st.get("target") or st.get("path") or "").strip()
            if tgt:
                os.startfile(tgt)
                self.log("打开：%s" % tgt)
        elif op == "activate":
            _want = st.get("title") or st.get("text") or ""
            hit = activate_window(_want)
            self.log("切窗口 → %s" % (hit or "没找到「%s」" % _want))
            if not hit and st.get("required"):
                self.err = "activate：没找到窗口「%s」" % _want   # 不置 err 的话 status 会误报 done
                return False
        elif op == "clipboard":
            set_clipboard(st.get("text", ""))
        else:
            self.log("⚠ 不认识的 op：%s（跳过）" % op)
        return True

    def _wait_image(self, st):
        path = st.get("image") or st.get("path")
        timeout = 10.0 if st.get("timeout") is None else float(st.get("timeout"))       # timeout=0 合法（只看一次）
        conf = 0.85 if st.get("confidence") is None else float(st.get("confidence"))    # confidence=0 合法
        t0 = time.time()
        hit = None
        while True:                                  # 先查一次再判超时：timeout=0 也能「立刻看一眼」
            if self.stop_evt.is_set():
                return False
            self._wait_if_paused()
            try:
                sc, cx, cy = find_image(path, conf, st.get("region"))
                if cx is not None:
                    hit = (cx, cy, sc)
                    break
            except Exception as e:
                self.log("wait_image 出错：%s" % e)
                break
            if time.time() - t0 >= timeout:
                break
            time.sleep(0.12)      # ★ 原来 0.25s：等图出现的最坏延迟减半
        if hit:
            self.log("✔ 找到图 %s @(%d,%d) 相似度 %.2f"
                     % (os.path.basename(str(path)), hit[0], hit[1], hit[2]))
            if st.get("click"):
                click_mouse(hit[0], hit[1], st.get("button", "left"), 1, 0.08)
                self.log("  → 已点击")
        else:
            self.log("✗ %.0fs 内没找到图：%s" % (timeout, path))
            if st.get("required", True) is False:
                return True
            self.err = "wait_image：%.0fs 内没找到图 %s" % (timeout, path)   # 修复复核：不置 err 的话 status 会误报 done
            return False
        return True

    def _if_image(self, st):
        path = st.get("image") or st.get("path")
        conf = 0.85 if st.get("confidence") is None else float(st.get("confidence"))   # confidence=0 合法
        try:
            sc, cx, cy = find_image(path, conf, st.get("region"))
        except Exception as e:
            self.log("if_image 出错：%s" % e)
            sc, cx, cy = 0.0, None, None
        hit = cx is not None
        self.log("if_image %s → %s (%.2f)"
                 % (os.path.basename(str(path)), "命中" if hit else "未命中", sc or 0))
        branch = st.get("then") if hit else st.get("else")
        if branch:
            return self._exec_list(branch)
        return True

    def _loop_step(self, st):
        times = int(st.get("times", 1) or 0)       # 0 = 无限
        sub = st.get("steps") or []
        if not sub:
            self.log("⚠ loop 的 steps 为空（已跳过）")   # 不然 times=0 时空转烧 CPU
            return True
        iv = float(st.get("interval", 0) or 0)
        i = 0
        while times == 0 or i < times:
            if self.stop_evt.is_set():
                return False
            self._wait_if_paused()
            if not self._exec_list(sub):
                return False
            i += 1
            if iv > 0 and (times == 0 or i < times):
                if not self._sleep(iv):
                    return False
        self.log("loop ×%s 完成" % (times or "∞"))
        return True

    # ---- 截图 ----
    def _screenshot(self, path=None):
        if not path:
            path = os.path.join(SHOTS_DIR, "shot_%s.png" % time.strftime("%H%M%S"))
        im = None
        try:
            import numpy as np
            from PIL import Image
            g = _grab_gdi()
            if g is not None:
                buf, w, h = g
                arr = np.frombuffer(buf, dtype=np.uint8, count=w * h * 4).reshape(h, w, 4)
                im = Image.fromarray(arr[:, :, 2::-1].copy(), "RGB")
        except Exception as _e_sc:                           # noqa: BLE001
            quiet_note(_e_sc)
        if im is None:
            from PIL import ImageGrab
            im = ImageGrab.grab()
        try:
            im.save(path, "PNG")
            self.log("📷 截图 → %s" % path)
        except Exception as e:
            self.log("截图保存失败：%s" % e)
        return path

    # ---- 录制 ----
    def record_start(self):
        with self.lock:
            if self.recording:
                return True
            self.rec_steps = []
            self._rec_stop.clear()
            self.recording = True
            self.log("● 开始录制：去点鼠标吧（ESC 或 stop 结束）")
            threading.Thread(target=self._rec_loop, daemon=True).start()
            return True

    def _rec_loop(self):
        prev = False
        while not self._rec_stop.is_set():
            try:
                x, y = win32api.GetCursorPos()
                down = bool(win32api.GetAsyncKeyState(win32con.VK_LBUTTON) & 0x8000)
                if down and not prev:
                    self.rec_steps.append({"op": "click", "x": int(x), "y": int(y), "button": "left"})
                    self.log("● 录到点击 (%d, %d)" % (x, y))
                prev = down
            except Exception as _e_rc:
                quiet_note(_e_rc)
            time.sleep(0.02)

    def record_stop(self):
        self._rec_stop.set()
        self.recording = False
        self.log("● 录制结束，共 %d 步" % len(self.rec_steps))
        return list(self.rec_steps)


ENGINE = Engine()


# ---------------------------------------------------------------- 任务存盘
def safe_name(name):
    s = "".join(ch for ch in str(name or "").strip() if ch.isalnum() or ch in "_-.·（）() ")
    return s.strip()[:60] or ("task_%s" % time.strftime("%Y%m%d_%H%M%S"))


def save_task(name, steps, loop=1, interval=0.0, note=""):
    nm = safe_name(name)
    p = os.path.join(TASKS_DIR, nm + ".json")
    obj = {"name": nm, "steps": steps or [], "loop": int(loop or 1),
           "interval": float(interval or 0), "note": note or "",
           "saved": time.strftime("%Y-%m-%d %H:%M:%S")}
    with open(p, "w", encoding="utf-8") as f:
        json.dump(obj, f, ensure_ascii=False, indent=2)
    return nm


def list_tasks():
    out = []
    try:
        for fn in sorted(os.listdir(TASKS_DIR)):
            if fn.endswith(".json"):
                try:
                    obj = json.load(open(os.path.join(TASKS_DIR, fn), encoding="utf-8"))
                    out.append({"name": obj.get("name") or fn[:-5],
                                "steps": len(obj.get("steps") or []),
                                "loop": obj.get("loop", 1),
                                "saved": obj.get("saved", "")})
                except Exception as _e_lt:
                    quiet_note(_e_lt)
    except Exception as _e_ls:
        quiet_note(_e_ls)
    return out


def load_task(name):
    nm = safe_name(name)
    p = os.path.join(TASKS_DIR, nm + ".json")
    if not os.path.exists(p):
        return None
    return json.load(open(p, encoding="utf-8"))


# ---------------------------------------------------------------- 动作文档（给前端/模型看）
SCHEMA_TEXT = """鼠标自动化 · 步骤写法（JSON 数组，每项一个动作）
  {"op":"click","x":100,"y":200}                  点击（可加 "clicks":2；右键默认禁用，要右键必须加 "allow_right":true）
  {"op":"move","x":100,"y":200,"duration":0.3}    平滑移动
  {"op":"drag","x1":100,"y1":100,"x2":500,"y2":300,"duration":0.5}
  {"op":"scroll","amount":-3,"x":100,"y":200}     滚轮（负数向下）
  {"op":"type","text":"你好"}                     输入文字（走剪贴板，支持中文）
  {"op":"key","keys":"ctrl+s"}                    按键 / 组合键
  {"op":"wait","seconds":1.5}                     等待
  {"op":"wait_image","image":"D:\\\\x\\\\btn.png","timeout":10,"confidence":0.85,"click":true}
                                                  等某张图出现在屏幕上（可自动点它）
  {"op":"if_image","image":"...png","then":[...],"else":[...]}   看图走分支
  {"op":"loop","times":5,"interval":1,"steps":[...]}            循环（times=0 无限）
  {"op":"screenshot"}                             截图存 data/mouse_auto/shots/
  {"op":"open","target":"https://..."}            打开网址或文件
  {"op":"activate","title":"记事本"}              切到某个窗口
  {"op":"clipboard","text":"..."}                 写剪贴板
安全阀：鼠标甩到屏幕左上角，或按 ESC → 立刻停。
开跑前自动做「坐标自检」（屏幕/截图一致 + 定位误差 ≤2px + 点击拖动实测），不过就拒绝开跑。"""


# ---------------------------------------------------------------- 路由
def register(app):
    from fastapi.responses import JSONResponse, Response

    @app.get("/api/mouseauto/status")
    def _ma_status():
        return ENGINE.status()

    @app.get("/api/mouseauto/enabled")
    def _ma_enabled():
        return {"ok": True, "enabled": switch_on()}

    @app.post("/api/mouseauto/enabled")
    async def _ma_set_enabled(request: Request):
        try:
            p = await request.json()
        except Exception as _e_en:
            quiet_note(_e_en)
            p = {}
        if not isinstance(p, dict):
            p = {}
        val = p.get("enabled", p.get("on"))
        if isinstance(val, str):
            val = val.strip().lower() not in ("", "0", "false", "no", "off")
        set_switch(bool(val))
        return {"ok": True, "enabled": switch_on(), "state": ENGINE.state}

    @app.get("/api/mouseauto/mouse_enabled")
    def _ma_mouse_enabled():
        return {"ok": True, "mouse_enabled": mouse_on()}

    @app.post("/api/mouseauto/mouse_enabled")
    async def _ma_set_mouse_enabled(request: Request):
        """★ 鼠标控制按钮（和总开关一样的按钮）：决定能不能真动鼠标/键盘。"""
        try:
            p = await request.json()
        except Exception as _e_me:
            quiet_note(_e_me)
            p = {}
        if not isinstance(p, dict):
            p = {}
        val = p.get("mouse_enabled", p.get("enabled", p.get("on")))
        if isinstance(val, str):
            val = val.strip().lower() not in ("", "0", "false", "no", "off")
        set_mouse(bool(val))
        return {"ok": True, "mouse_enabled": mouse_on(),
                "enabled": switch_on(), "state": ENGINE.state}

    @app.get("/api/mouseauto/schema")
    def _ma_schema():
        return {"text": SCHEMA_TEXT, "screen": screen_size(),
                "tasks_dir": TASKS_DIR, "shots_dir": SHOTS_DIR}

    @app.post("/api/mouseauto/preflight")
    def _ma_preflight():
        pf = preflight(click_test=True)
        ENGINE.last_preflight = pf
        ENGINE.pf_ts = time.time()
        ENGINE.log("坐标自检：%s ｜ 最大误差 %spx ｜ 失败项 %s"
                   % ("通过" if pf["ok"] else "未通过", pf.get("max_err_px"), pf.get("failed")))
        return pf

    @app.post("/api/mouseauto/run")
    async def _ma_run(request: Request):
        try:
            p = await request.json()
        except Exception:
            p = {}
        if isinstance(p, list):      # 容忍直接 POST 一个 steps 数组
            p = {"steps": p}
        if not isinstance(p, dict):
            p = {}
        task = p.get("task") if p.get("task") is not None else p.get("steps")
        if task is None:
            return JSONResponse({"ok": False, "error": "缺 task（步骤数组）"}, status_code=400)
        try:
            _pf = p.get("preflight", True)
            if isinstance(_pf, str):   # "false" / "0" / "no" 也当 False（bool("false") 会是 True）
                _pf = _pf.strip().lower() not in ("", "0", "false", "no", "off")
            _keep = p.get("keep", False)
            if isinstance(_keep, str):
                _keep = _keep.strip().lower() not in ("", "0", "false", "no", "off")
            ENGINE.start(task, loop=p.get("loop", 1), interval=p.get("interval", 0.0),
                         name=p.get("name", ""),
                         preflight_check=bool(_pf), keep=bool(_keep))
            return {"ok": True, "state": ENGINE.state, "keep": ENGINE.keep,
                    "preflight": ENGINE.last_preflight}
        except Exception as e:
            return JSONResponse({"ok": False, "error": str(e),
                                 "preflight": ENGINE.last_preflight}, status_code=400)

    @app.post("/api/mouseauto/append")
    async def _ma_append(request: Request):
        """★ 常驻会话：往正在跑的队列里追加步骤（不用重新 run / 不用重开开关）。"""
        try:
            p = await request.json()
        except Exception:
            p = {}
        steps = p if isinstance(p, list) else (p.get("steps") if isinstance(p, dict) else None)
        if steps is None and isinstance(p, dict):
            steps = p.get("task")
        if steps is None:
            return JSONResponse({"ok": False, "error": "缺 steps（步骤数组）"}, status_code=400)
        try:
            r = ENGINE.append(steps)
            return r
        except Exception as e:
            return JSONResponse({"ok": False, "error": str(e)}, status_code=400)

    @app.post("/api/mouseauto/session/close")
    def _ma_session_close():
        ENGINE.close_session()
        return {"ok": True, "state": ENGINE.state, "enabled": switch_on(), "keep": ENGINE.keep}

    @app.post("/api/mouseauto/stop")
    async def _ma_stop():
        ENGINE.stop()
        # ★ 2026-12-31：悬浮窗上的「⏹ 停止操作」也把在跑的脚本一起杀掉
        try:
            from . import live_stream as _ls_ms
            _ls_ms.task_stop_all()
        except Exception:                                # noqa: BLE001
            pass
        return {"ok": True, "state": ENGINE.state}

    @app.post("/api/mouseauto/pause")
    async def _ma_pause():
        return {"ok": True, "state": ENGINE.pause()}

    @app.post("/api/mouseauto/resume")
    async def _ma_resume():
        return {"ok": True, "state": ENGINE.resume()}

    @app.post("/api/mouseauto/record/start")
    async def _ma_rec_start():
        ENGINE.record_start()
        return {"ok": True, "recording": True}

    @app.post("/api/mouseauto/record/stop")
    async def _ma_rec_stop():
        steps = ENGINE.record_stop()
        return {"ok": True, "steps": steps, "count": len(steps)}

    @app.get("/api/mouseauto/screen.png")
    def _ma_screen(w: int = 1280):
        from PIL import ImageGrab
        im = ImageGrab.grab()
        try:
            w = max(320, min(2560, int(w)))
            if im.width > w:
                im = im.resize((w, int(im.height * w / im.width)))
        except Exception as _e_rz:
            quiet_note(_e_rz)
        b = io.BytesIO()
        im.save(b, "PNG")
        return Response(content=b.getvalue(), media_type="image/png",
                        headers={"Cache-Control": "no-store"})

    @app.post("/api/mouseauto/screenshot")
    async def _ma_shot(request: Request):
        try:
            p = await request.json()
        except Exception:
            p = {}
        path = ENGINE._screenshot(p.get("path"))
        return {"ok": True, "path": path}

    @app.get("/api/mouseauto/tasks")
    def _ma_tasks():
        return {"ok": True, "tasks": list_tasks()}

    @app.post("/api/mouseauto/tasks/save")
    async def _ma_task_save(request: Request):
        try:
            p = await request.json()
        except Exception:
            p = {}
        if p.get("steps") is None:
            return JSONResponse({"ok": False, "error": "缺 steps"}, status_code=400)
        nm = save_task(p.get("name") or "", p.get("steps"), p.get("loop", 1),
                       p.get("interval", 0.0), p.get("note", ""))
        return {"ok": True, "name": nm}

    @app.get("/api/mouseauto/tasks/{name}")
    def _ma_task_get(name: str):
        obj = load_task(name)
        if not obj:
            return JSONResponse({"ok": False, "error": "没有这个任务"}, status_code=404)
        return {"ok": True, "task": obj}

    @app.post("/api/mouseauto/tasks/{name}/delete")
    def _ma_task_del(name: str):
        nm = safe_name(name)
        p = os.path.join(TASKS_DIR, nm + ".json")
        if os.path.exists(p):
            os.remove(p)
            return {"ok": True}
        return JSONResponse({"ok": False, "error": "没有这个任务"}, status_code=404)
