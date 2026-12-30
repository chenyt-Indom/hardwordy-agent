# -*- coding: utf-8 -*-
"""磁盘清理中心（disk_cleanup）—— 把平时堆积的截图 / 备份 / 缓存一键释放，并支持定期自动清。

为什么要有它（2026-12-30 老板要求）：
  平时对话产生的截图、自迭代备份、图片缓存会一直堆在 data/ 里，
  实测 data/ 已到 28.4GB —— 其中 shots 1.38GB、self_backups 578MB、
  iter_backups 140MB、rescue_snapshots 307MB、image_cache 45MB。
  所以给两个键：① 一键释放（立刻清）② 定期清除（后台按天自动清）。

安全边界（白名单制，宁少删不多删）：
  · 只认下面 CATS 里列出的目录，别的一律不碰
  · 绝不碰：workspace（用户项目）、models（模型）、library（生成文库）、
    sessions / 记忆 / transcript / 配置 —— 那些不是"临时堆积"
  · keep_days：保留最近 N 天的文件（默认 0 = 全清；定期清除默认 7 天）
  · dry_run 只统计不删

路由：/api/cleanup/scan | run | config
"""

from __future__ import annotations

import json
import os
import threading
import time

# ★ 必须放在模块级：本文件开了 from __future__ import annotations，
#   注解会变成字符串，FastAPI 解析 "Request" 时只认模块级全局 —— 放在
#   register() 里 import 会导致 request 被当成 query 参数（实测 422）。
from fastapi import Request

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
DATA = os.path.join(ROOT, "data")
CONFIG_PATH = os.path.join(DATA, "cleanup_config.json")

# id, 标题, 相对 data/ 的目录, 是否默认勾选, 说明
CATS = [
    ("shots", "对话截图", "shots", True,
     "每轮对话/看图留下的截图（data/shots）"),
    ("mouse_shots", "鼠标自动化截图", os.path.join("mouse_auto", "shots"), True,
     "鼠标自动化引擎 op=screenshot 存的图"),
    ("image_cache", "图片缓存", "image_cache", True,
     "联网搜图 / 生图的下载缓存，删了会重新下"),
    ("docx_preview", "文档预览中间件", "_docx_preview", True,
     "docx 转预览图时的临时文件"),
    ("ref_report", "报告中间产物", "_ref_report", True,
     "生成报告时的中间稿与脚本产物"),
    ("self_backups", "自开发备份", "self_backups", False,
     "selfdev 改源码前的备份（留作回滚，可保留 7 天）"),
    ("iter_backups", "自迭代备份", "iter_backups", False,
     "迭代 agent 改代码前的备份"),
    ("rescue_snapshots", "回滚快照 zip", "rescue_snapshots", False,
     "出问题时的一键回滚包（救命用，建议保留最近几份）"),
]

DEFAULT_CFG = {
    "enabled": False,        # 定期清除默认关，用户点了才开
    "interval_hours": 24,    # 每隔多少小时清一次
    "keep_days": 7,          # 只清 N 天前的文件
    "cats": ["shots", "mouse_shots", "image_cache", "docx_preview"],
    "last_run": 0,
    "last_freed": 0,
    "last_files": 0,
}

_LOCK = threading.RLock()
_THREAD = None
_STOP = threading.Event()
ERR_LOG = []


def err_note(e):
    """记录清理过程中的小错误（不吞：留痕可查）。"""
    if len(ERR_LOG) > 200:
        del ERR_LOG[:100]
    ERR_LOG.append(repr(e)[:160])


def cat_path(cid):
    for c in CATS:
        if c[0] == cid:
            return os.path.join(DATA, c[2])
    return ""


def human(n):
    n = float(n or 0)
    for u in ("B", "KB", "MB", "GB"):
        if n < 1024 or u == "GB":
            return ("%.0f %s" % (n, u)) if u == "B" else ("%.1f %s" % (n, u))
        n /= 1024.0
    return "%.1f GB" % n


def dir_bytes(p):
    """递归统计一个目录占多少字节（只读）。"""
    t = 0
    for dp, dn, fn in os.walk(p):
        for f in fn:
            try:
                t += os.path.getsize(os.path.join(dp, f))
            except OSError as _e:
                err_note(_e)
    return t


def scan():
    """统计每个类别的文件数与占用（只读，不删）。"""
    out = []
    total = 0
    for cid, label, rel, default_on, note in CATS:
        p = os.path.join(DATA, rel)
        n = 0
        b = 0
        newest = 0.0
        oldest = 0.0
        if os.path.isdir(p):
            for dp, dn, fn in os.walk(p):
                for f in fn:
                    fp = os.path.join(dp, f)
                    try:
                        st = os.stat(fp)
                    except OSError as _e:
                        err_note(_e)
                        continue
                    n += 1
                    b += st.st_size
                    mt = st.st_mtime
                    if newest == 0.0 or mt > newest:
                        newest = mt
                    if oldest == 0.0 or mt < oldest:
                        oldest = mt
        total += b
        out.append({
            "id": cid, "label": label, "path": p, "default": default_on, "note": note,
            "files": n, "bytes": b, "human": human(b), "exists": os.path.isdir(p),
            "newest": time.strftime("%Y-%m-%d %H:%M", time.localtime(newest)) if newest else "",
            "oldest": time.strftime("%Y-%m-%d %H:%M", time.localtime(oldest)) if oldest else "",
        })
    out.sort(key=lambda x: -x["bytes"])
    return {"ok": True, "cats": out, "total_bytes": total, "total_human": human(total),
            "data_bytes": dir_bytes(DATA), "config": get_config()}


def run(ids=None, keep_days=0, dry_run=False):
    """一键释放：删掉指定类别里「早于 keep_days 天」的文件。

    ids=None → 用默认勾选的那几类（最安全的几个）。
    返回 {ok, freed_bytes, freed_files, by_cat, errors}
    """
    ids = list(ids or [c[0] for c in CATS if c[3]])
    ids = [i for i in ids if cat_path(i)]
    cutoff = time.time() - float(keep_days or 0) * 86400.0 if keep_days else 0.0
    freed_b = 0
    freed_n = 0
    by_cat = []
    errors = []
    for cid in ids:
        p = cat_path(cid)
        cb = 0
        cn = 0
        if os.path.isdir(p):
            for dp, dn, fn in os.walk(p, topdown=False):
                for f in fn:
                    fp = os.path.join(dp, f)
                    try:
                        st = os.stat(fp)
                        if cutoff and st.st_mtime > cutoff:
                            continue
                        if dry_run:
                            cb += st.st_size
                            cn += 1
                            continue
                        os.remove(fp)
                        cb += st.st_size
                        cn += 1
                    except OSError as e:
                        errors.append("%s: %s" % (f, e))
                # 顺手清空目录（不删目录本身）
                if not dry_run:
                    try:
                        if os.path.isdir(dp) and not os.listdir(dp):
                            os.rmdir(dp)
                    except OSError as _e:
                        err_note(_e)
        freed_b += cb
        freed_n += cn
        by_cat.append({"id": cid, "files": cn, "bytes": cb, "human": human(cb)})
    if not dry_run:
        cfg = get_config()
        cfg["last_run"] = int(time.time())
        cfg["last_freed"] = freed_b
        cfg["last_files"] = freed_n
        save_config(cfg)
    return {"ok": True, "dry_run": bool(dry_run), "keep_days": keep_days,
            "freed_bytes": freed_b, "freed_files": freed_n, "freed_human": human(freed_b),
            "by_cat": by_cat, "errors": errors[:20]}


# ---------------------------------------------------------------- 定期清除
def get_config():
    cfg = dict(DEFAULT_CFG)
    try:
        if os.path.exists(CONFIG_PATH):
            d = json.load(open(CONFIG_PATH, encoding="utf-8"))
            if isinstance(d, dict):
                cfg.update(d)
    except Exception as _e:
        err_note(_e)
    return cfg


def save_config(cfg):
    try:
        os.makedirs(DATA, exist_ok=True)
        with open(CONFIG_PATH, "w", encoding="utf-8") as f:
            json.dump(cfg, f, ensure_ascii=False, indent=2)
        return True
    except OSError as _e:
        err_note(_e)
        return False


def set_config(enabled=None, interval_hours=None, keep_days=None, cats=None):
    cfg = get_config()
    if enabled is not None:
        cfg["enabled"] = bool(enabled)
    if interval_hours is not None:
        cfg["interval_hours"] = max(1, min(720, int(interval_hours)))
    if keep_days is not None:
        cfg["keep_days"] = max(0, min(365, int(keep_days)))
    if cats is not None:
        cfg["cats"] = [c for c in cats if cat_path(c)]
    save_config(cfg)
    return cfg


def due(cfg=None, now=None):
    """判断定期清除是否到点。"""
    cfg = cfg or get_config()
    if not cfg.get("enabled"):
        return False
    now = now if now is not None else time.time()
    last = float(cfg.get("last_run") or 0)
    if last <= 0:
        return True
    return (now - last) >= float(cfg.get("interval_hours") or 24) * 3600.0


def tick():
    """后台循环调用一次：到点就按配置清一遍。返回本次结果或 None。"""
    with _LOCK:
        cfg = get_config()
        if not due(cfg):
            return None
        return run(ids=cfg.get("cats"), keep_days=cfg.get("keep_days", 7))


def sched_loop():
    while not _STOP.is_set():
        try:
            tick()
        except Exception as _e:
            err_note(_e)
        _STOP.wait(600)      # 每 10 分钟看一次是否到点


def start_scheduler():
    """启动定期清除的后台线程（幂等）。"""
    global _THREAD
    with _LOCK:
        if _THREAD and _THREAD.is_alive():
            return True
        _STOP.clear()
        _THREAD = threading.Thread(target=sched_loop, daemon=True, name="disk_cleanup")
        _THREAD.start()
        return True


def register(app):
    @app.get("/api/cleanup/scan")
    def _cl_scan():
        return scan()

    @app.post("/api/cleanup/run")
    async def _cl_run(request: Request):
        try:
            p = await request.json()
        except Exception:
            p = {}
        r = run(ids=p.get("ids"), keep_days=int(p.get("keep_days") or 0),
                dry_run=bool(p.get("dry_run")))
        return r

    @app.get("/api/cleanup/config")
    def _cl_cfg():
        cfg = get_config()
        cfg["due"] = due(cfg)
        cfg["next_in_hours"] = 0
        if cfg.get("enabled") and cfg.get("last_run"):
            nxt = float(cfg["last_run"]) + float(cfg.get("interval_hours") or 24) * 3600.0
            cfg["next_in_hours"] = round(max(0.0, (nxt - time.time()) / 3600.0), 1)
        return cfg

    @app.post("/api/cleanup/config")
    async def _cl_set(request: Request):
        try:
            p = await request.json()
        except Exception:
            p = {}
        cfg = set_config(enabled=p.get("enabled"), interval_hours=p.get("interval_hours"),
                         keep_days=p.get("keep_days"), cats=p.get("cats"))
        if cfg.get("enabled"):
            start_scheduler()
        return cfg

    start_scheduler()
    return True
