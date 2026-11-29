# -*- coding: utf-8 -*-
"""全自动自我学习进化（RSI 闭环编排）—— 把「一轮一轮等触发」变成「自己跑闭环」。

闭环一共五步，缺一步就不算 RSI，只算「定时干活」：

    ① 选题  pick   从评分 v2 的**弱项维度 + 可见集失分**里取，不看留出集
    ② 生成  act    调 self_iterate.reflect 出计划（这一轮**先不执行**）
    ③ 闸门  gate   逐条动作过白/黑名单 + 风险级，只执行安全的那些
    ④ 度量  bench  改完触发尺子跑分（等新读数，不拿旧读数下结论）
    ⑤ 判定  judge  评分 v2 判 keep / rollback，然后更新「连续不涨」计数

五条硬闸（都是踩过的坑，不是凭空加的）：

  A. **只允许改安全文件**：main.py / self_iterate.py / iterloop.py / selfdev.py /
     holdout.py / rsi_score.py / rsi_auto.py / frontend/ 一律不许自动改。
     理由：度量尺子和编排器一旦能被自己改，「变好」就失去意义；main.py 是
     一万九千行的路由核心，改坏等于整个应用起不来。
  B. **不拿旧读数下结论**：改完必须出现**比改之前更新**的读数才判。
  C. **连续 MAX_NO_GAIN 轮不涨就自动停手**，并写清停手原因（不静默停）。
  D. **每天轮次上限 + 预算闸门**（evolve_budget），防止半夜烧 token。
  E. **黑名单兜底**：万一动作绕过了白名单（比如 agent 自己新建了文件再去改
     核心），判定阶段发现改动文件命中黑名单 → 立即回滚并暂停。

状态存在 data/rsi_auto.json；本模块不写任何业务代码，只写这一个状态文件。
"""
from __future__ import annotations

import json
import logging
import os
import subprocess
import sys
import time

logger = logging.getLogger(__name__)

_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))

# ── 节律（保守默认，用户没指定时按这套）──────────────────────────────
INTERVAL_ROUND_MIN = 180     # 两轮进化之间至少 3 小时
INTERVAL_BENCH_MIN = 60      # 尺子最多每小时跑一次
MAX_ROUNDS_PER_DAY = 6       # 一天最多 6 轮进化
MAX_NO_GAIN = 3              # 连续 3 轮综合分没涨 → 自动停手
FIRST_ROUND_DELAY_MIN = 30   # 首次启动后 30 分钟内不跑第一轮（避免重启就开干）
BENCH_LOCK_SEC = 3600        # 尺子锁：1 小时内认为还在跑
RETRY_AFTER_MIN = 12         # 等了 12 分钟还没新读数 → 补跑一次尺子
MAX_BENCH_RETRY = 3          # 最多补跑 3 次（跑分要十几分钟，不是秒回）
WAIT_MAX_H = 2.0             # 补跑 3 次仍无读数 → 2 小时后本轮作废（原为 6 小时，白等）

# ── 白/黑名单（A 闸）──────────────────────────────────────────────
FILE_DENY = (
    "backend/main.py",
    "backend/self_iterate.py",
    "backend/iterloop.py",
    "backend/selfdev.py",
    "backend/holdout.py",
    "backend/rsi_score.py",
    "backend/rsi_auto.py",
    "backend/scoregate.py",
    "backend/evolve_budget.py",
    "backend/hardguard.py",
    "backend/version.py",
    "backend/bootgate.py",
    "backend/bootaudit.py",
)
DIR_DENY = ("frontend/", "data/", "models/", "sessions/", "image_library/",
            ".git/", "_backup_out/", "_bench/")


def _now():
    return time.strftime("%Y-%m-%d %H:%M:%S")


def _ts():
    return time.time()


def _today():
    return time.strftime("%Y-%m-%d")


def _iso_ts(iso):
    try:
        return time.mktime(time.strptime(str(iso).replace("T", " ")[:19],
                                         "%Y-%m-%d %H:%M:%S"))
    except Exception:                       # noqa: BLE001
        return None


def _path():
    """状态文件路径。跟随 MM_DATA_DIR（测试不会写穿真实数据）。"""
    base = os.environ.get("MM_DATA_DIR")
    if base:
        return os.path.join(base, "rsi_auto.json")
    return os.path.join(_ROOT, "data", "rsi_auto.json")


def _blank():
    return {"enabled": True, "paused": False, "pause_reason": "",
            "created": _now(), "last_tick": "", "last_round_iso": "",
            "last_bench_ts": 0.0, "phase": "idle", "pending": None,
            "streak_no_gain": 0, "rounds": 0, "keeps": 0, "rollbacks": 0,
            "day": _today(), "rounds_today": 0, "history": [],
            "last_result": None, "note": ""}


def load():
    d = _blank()
    try:
        with open(_path(), encoding="utf-8") as fh:
            raw = json.load(fh)
        if isinstance(raw, dict):
            d.update(raw)
    except FileNotFoundError:
        pass
    except Exception:                       # noqa: BLE001
        logger.debug("rsi_auto 状态读取失败，按空状态继续", exc_info=True)
    if d.get("day") != _today():            # 跨天重置当日轮次
        d["day"] = _today()
        d["rounds_today"] = 0
    return d


def save(d):
    d["last_tick"] = _now()
    try:
        p = _path()
        os.makedirs(os.path.dirname(p), exist_ok=True)
        tmp = p + ".tmp"
        with open(tmp, "w", encoding="utf-8") as fh:
            json.dump(d, fh, ensure_ascii=False, indent=1)
        os.replace(tmp, p)
    except Exception:                       # noqa: BLE001
        logger.debug("rsi_auto 状态写入失败", exc_info=True)
    return d


def _hist_push(d, item):
    h = list(d.get("history") or [])
    h.append(item)
    d["history"] = h[-60:]
    d["last_result"] = item
    return d


# ────────────────────────────────────────────────── 安全闸（A / E）

def is_safe_file(rel):
    """这个文件允许自动改吗？返回 (ok, why)。"""
    s = str(rel or "").replace("\\", "/").strip()
    if not s:
        return False, "没写文件名"
    if s.startswith("/") or ".." in s or ":" in s:
        return False, "路径不合法（只接受项目内相对路径）"
    for d in DIR_DENY:
        if s.startswith(d):
            return False, "目录受保护：%s" % d
    for f in FILE_DENY:
        if s == f:
            return False, "核心/度量文件受保护：%s" % f
    if not s.endswith(".py"):
        return False, "只允许自动改 .py（其它类型需人工）"
    if not (s.startswith("backend/") or s.startswith("backend\\")):
        return False, "只允许改 backend 下的模块"
    return True, ""


def safe_action(a):
    """一条动作能不能自动执行：文件全安全 + 风险不是 high。"""
    a = a if isinstance(a, dict) else {}
    if str(a.get("risk") or "").lower() == "high":
        return False, "风险等级 high，留给人工"
    files = [str(f) for f in (a.get("files") or []) if f]
    if not files:
        return False, "没写要改哪个文件（无法判断安全）"
    for f in files:
        ok, why = is_safe_file(f)
        if not ok:
            return False, why
    return True, ""


# ────────────────────────────────────────────────── 尺子（④）

def _bench_script():
    return os.environ.get("HWA_BENCH", r"D:\hwa_bench\bench.py")


def _bench_lock():
    base = os.environ.get("MM_DATA_DIR") or os.path.join(_ROOT, "data")
    return os.path.join(base, "rsi_auto_bench.lock")


# ── git：把「自动改了什么」落成可追溯的快照 ─────────────────────────
#   bench 的 I4 规定：工作区有未提交的**已跟踪**改动 → 本轮 void（不可追溯）。
#   自动进化改完不提交，每一轮跑分都会被判 void —— 实测就卡在这（_diag_run.log：
#   「工作区有 8 个已跟踪文件未提交，I4 判定不可追溯：本轮 void」）。

def _git_exe():
    import shutil
    p = os.environ.get("HWA_GIT") or shutil.which("git")
    if p:
        return p
    for c in (r"C:\Program Files\Git\cmd\git.exe",
              r"C:\Program Files (x86)\Git\cmd\git.exe"):
        if os.path.exists(c):
            return c
    return ""


def _git(args, timeout=60):
    exe = _git_exe()
    if not exe:
        return 127, "", "找不到 git"
    try:
        r = subprocess.run([exe] + list(args), cwd=_ROOT,
                           capture_output=True, timeout=timeout)
        return (r.returncode,
                (r.stdout or b"").decode("utf-8", "replace"),
                (r.stderr or b"").decode("utf-8", "replace"))
    except Exception as e:                  # noqa: BLE001
        return 1, "", "%s: %s" % (type(e).__name__, e)


def _head():
    rc, o, _e = _git(["rev-parse", "--short", "HEAD"])
    return (o or "").strip() if rc == 0 else ""


def repo_commit(files=None, message=""):
    """提交改动，返回 {ok, commit, staged, why}。

    files=None → 提交全部**已跟踪**改动（跑分前置快照；未跟踪文件不影响 I4，不动它们）。
    files=[...] → 只提交这些文件（自动进化实际改过的）。
    """
    if not _git_exe():
        return {"ok": False, "why": "找不到 git，无法提交"}
    files = [str(f) for f in (files or []) if f]
    rc, o, e = _git(["add", "--"] + files) if files else _git(["add", "-u"])
    if rc != 0:
        return {"ok": False, "why": "git add 失败：%s" % (e or o)[:200]}
    rc, o, _e = _git(["diff", "--cached", "--name-only"])
    staged = [x for x in (o or "").splitlines() if x.strip()]
    if not staged:
        return {"ok": True, "why": "没有需要提交的改动", "commit": _head(), "staged": []}
    msg = message or "chore(auto-rsi): 自动进化快照"
    rc, o, e = _git(["-c", "user.name=hardwordy-rsi", "-c", "user.email=rsi@local",
                     "commit", "-m", msg])
    if rc != 0:
        return {"ok": False, "why": "git commit 失败：%s" % (e or o)[:200], "staged": staged}
    return {"ok": True, "commit": _head(), "staged": staged}


def _pid_alive(pid):
    """进程是否还活着。返回 True / False；拿不到 pid 返回 None（调用方按旧规则处理）。"""
    try:
        pid = int(pid)
    except (TypeError, ValueError):
        return None
    if pid <= 0:
        return None
    try:
        if os.name == "nt":
            import ctypes
            _PROC_QUERY = 0x1000
            h = ctypes.windll.kernel32.OpenProcess(_PROC_QUERY, False, pid)
            if not h:
                return False
            code = ctypes.c_ulong()
            ok = ctypes.windll.kernel32.GetExitCodeProcess(h, ctypes.byref(code))
            ctypes.windll.kernel32.CloseHandle(h)
            if not ok:
                return False
            return code.value == 259          # STILL_ACTIVE
        os.kill(pid, 0)
        return True
    except Exception:                         # noqa: BLE001
        return False


def _lock_owner(lock):
    """读锁文件里的 pid。老格式（只有时间字符串）返回 None。"""
    try:
        with open(lock, encoding="utf-8") as fh:
            parts = fh.read().split()
        for p in reversed(parts):
            if p.isdigit():
                return int(p)
    except (OSError, ValueError):
        pass
    return None


def bench_due(d=None, interval_min=None):
    d = d or load()
    gap = int(interval_min if interval_min is not None else INTERVAL_BENCH_MIN) * 60
    return (_ts() - float(d.get("last_bench_ts") or 0.0)) >= gap


def run_bench(force=False):
    """触发尺子跑分（异步子进程，不阻塞）。返回 {ok, why}。"""
    script = _bench_script()
    if not os.path.exists(script):
        return {"ok": False, "why": "找不到尺子脚本 %s" % script}
    lock = _bench_lock()
    try:
        if os.path.exists(lock):
            age = _ts() - os.path.getmtime(lock)
            owner = _lock_owner(lock)
            alive = _pid_alive(owner) if owner else None
            if alive is True:
                # ★ force 也不能在真有进程跑的时候再起一个：
                #   两个 bench 同时追加 scores.jsonl 会读到同一个 prev → 哈希链当场断裂。
                return {"ok": False, "why": "尺子正在跑（pid %s，%.0f 分钟前启动）"
                                            % (owner, age / 60)}
            if alive is None and age < BENCH_LOCK_SEC and not force:
                # 老格式锁（没有 pid）：没法判活，只能按时间保守处理
                return {"ok": False, "why": "尺子可能还在跑（%.0f 分钟前启动）" % (age / 60)}
            # alive is False → 进程已经没了，是陈旧锁。原来这里会把下一次阻塞
            # 整整 1 小时，加上「应用一重启就杀掉 bench」，两者叠加导致尺子永远
            # 跑不完（实测 86 小时零读数）。现在直接放行。
            logger.info("检测到陈旧尺子锁（pid %s 已退出，%.0f 分钟前），继续跑",
                        owner, age / 60)
    except Exception:                       # noqa: BLE001
        pass
    try:
        # ★ 2026-11-29：DETACHED_PROCESS | CREATE_NEW_PROCESS_GROUP。
        #   原来只用 CREATE_NO_WINDOW，子进程仍挂在父进程的作业里 ——
        #   实测 18:28 启动的 bench 被 18:33 的应用重启直接带走，
        #   而尺子要跑 30 分钟以上，等于永远跑不完。必须让它脱离父进程。
        flags = 0
        if os.name == "nt":
            flags = 0x00000008 | 0x00000200     # DETACHED_PROCESS | NEW_PROCESS_GROUP
        # ★ 2026-11-29 修：原来 stdout/stderr 丢 DEVNULL，跑分失败（void/锁/请求异常）
        #   一点痕迹都没有 —— 只能靠猜。现在落到 data/bench_run.log，可事后追。
        logdir = os.environ.get("MM_DATA_DIR") or os.path.join(_ROOT, "data")
        try:
            os.makedirs(logdir, exist_ok=True)
        except Exception:                   # noqa: BLE001
            pass
        logpath = os.path.join(logdir, "bench_run.log")
        logfh = open(logpath, "a", encoding="utf-8", buffering=1)
        logfh.write("\n===== %s 自动触发跑分 =====\n" % _now())
        try:
            proc = subprocess.Popen([sys.executable, script],
                                    cwd=os.path.dirname(script),
                                    creationflags=flags,
                                    close_fds=True,
                                    stdout=logfh, stderr=subprocess.STDOUT)
        finally:
            logfh.close()               # 父进程放掉句柄，子进程继续持有
        try:
            with open(lock, "w", encoding="utf-8") as fh:
                fh.write("%s %d" % (_now(), proc.pid))
        except Exception:                   # noqa: BLE001
            pass
        d = load()
        d["last_bench_ts"] = _ts()
        save(d)
        return {"ok": True, "why": "已触发", "script": script}
    except Exception as e:                  # noqa: BLE001
        return {"ok": False, "why": "%s: %s" % (type(e).__name__, e)}


# ────────────────────────────────────────────────── 选题（①）

def _focus(ev=None):
    """从评分 v2 生成这一轮的焦点（**绝不包含留出集题号**）。"""
    try:
        from . import rsi_score as RS
        from . import holdout as HO
    except Exception:                       # noqa: BLE001
        import rsi_score as RS              # type: ignore
        import holdout as HO                # type: ignore
    ev = ev or RS.evaluate()
    bits = []
    for w in (ev.get("weak") or [])[:3]:
        bits.append("%s（%.1f%%）" % (w.get("name"), float(w.get("pct") or 0)))
    if bits:
        head = "尺子弱项维度：" + "、".join(bits)
    else:
        head = "尺子当前满分，找通用能力上的边界问题"
    fails = [x for x in (ev.get("failed") or []) if not HO.is_holdout(x.get("id"))]
    if fails:
        head += "。可见集失分：" + "；".join(
            "%s —— %s" % (x.get("id"), (x.get("why") or "")[:60]) for x in fails[:3])
    head += "。要求：只修通用能力/边界，不要针对具体题号打补丁；留出集不可见。"
    # 顺带把 selfevolve 的缺口带上（读不到就算了）
    try:
        try:
            from . import selfevolve as SE
        except Exception:                   # noqa: BLE001
            import selfevolve as SE         # type: ignore
        g = SE.gaps(limit=3) or {}
        txt = str(g.get("summary") or "").strip()
        if txt:
            head += " 已知缺口：" + txt[:200]
    except Exception:                       # noqa: BLE001
        logger.debug("selfevolve.gaps 不可用", exc_info=True)
    # ★ 经验回灌（2026-11-29）：把「哪类改法真的涨过分 / 哪类是死路」带进选题。
    #   没有这一步，每轮都只看当前弱项，会把已经回滚过的改法原样再试一遍。
    try:
        try:
            from . import rsi_memory as RM
        except Exception:                   # noqa: BLE001
            import rsi_memory as RM         # type: ignore
        adv = RM.advice()
        if adv:
            head += " 历史经验（务必参考）：" + adv
    except Exception:                       # noqa: BLE001
        logger.debug("rsi_memory.advice 不可用", exc_info=True)
    return head[:1600]


# ────────────────────────────────────────────────── 闸门（C / D）

def gate(force=False, d=None):
    """现在能不能跑一轮进化？返回 {ok, why}。"""
    d = d or load()
    if not d.get("enabled"):
        return {"ok": False, "why": "自动进化已关闭"}
    if d.get("paused"):
        return {"ok": False, "why": "已暂停：%s" % (d.get("pause_reason") or "未知原因")}
    if int(d.get("streak_no_gain") or 0) >= MAX_NO_GAIN:
        d["paused"] = True
        d["pause_reason"] = "连续 %d 轮尺子没涨，自动停手等人工确认" % MAX_NO_GAIN
        save(d)
        return {"ok": False, "why": d["pause_reason"]}
    if int(d.get("rounds_today") or 0) >= MAX_ROUNDS_PER_DAY:
        return {"ok": False, "why": "今日已达 %d 轮上限" % MAX_ROUNDS_PER_DAY}
    if not force:
        last = _iso_ts(d.get("last_round_iso") or d.get("created"))
        if last is None:
            return {"ok": False, "why": "时间解析失败，保守跳过"}
        if not d.get("last_round_iso"):
            # ★ 2026-11-29 修：首轮只等 FIRST_ROUND_DELAY_MIN（30 分钟）。
            #   原来先判 180 分钟间隔、再判首轮，首轮分支永远走不到；
            #   而每次重启 created 都会重置 → 首轮被无限往后推 3 小时。
            #   实测：next_round_at 显示 20:27（created 17:27 + 180min），rounds 恒为 0。
            if _ts() - last < FIRST_ROUND_DELAY_MIN * 60:
                return {"ok": False, "why": "启动后 %d 分钟内不跑首轮" % FIRST_ROUND_DELAY_MIN}
        else:
            wait = INTERVAL_ROUND_MIN * 60
            if _ts() - last < wait:
                return {"ok": False, "why": "距上轮不足 %d 分钟" % INTERVAL_ROUND_MIN}
    # 预算闸门
    try:
        try:
            from . import evolve_budget as EB
        except Exception:                   # noqa: BLE001
            import evolve_budget as EB      # type: ignore
        if EB.left("plans") <= 0:
            return {"ok": False, "why": "今日改进计划预算已用完"}
    except Exception:                       # noqa: BLE001
        logger.debug("预算闸门不可用，按放行处理", exc_info=True)
    return {"ok": True, "why": ""}


# ────────────────────────────────────────────────── 执行一轮（②③）

def run_round(force=False, d=None):
    d = d or load()
    g = gate(force=force, d=d)
    if not g.get("ok"):
        return {"ok": False, "skipped": True, "why": g.get("why")}

    try:
        try:
            from . import rsi_score as RS
            from . import self_iterate as SI
        except Exception:                   # noqa: BLE001
            import rsi_score as RS          # type: ignore
            import self_iterate as SI       # type: ignore
        before = RS.evaluate()
        focus = _focus(before)
        rec = {"iso": _now(), "kind": "round", "phase": "reflect",
               "before_composite": before.get("composite"),
               "before_iso": (before.get("last") or {}).get("iso"),
               "focus": focus[:300], "ok": False}
        d["last_round_iso"] = _now()
        d["rounds"] = int(d.get("rounds") or 0) + 1
        d["rounds_today"] = int(d.get("rounds_today") or 0) + 1

        # ② 只出计划，不自动执行 —— 执行权在下面的白名单闸
        r = SI.reflect(trigger="auto_rsi", use_web=True, focus=focus,
                       auto_execute=False)
        if not isinstance(r, dict) or not r.get("ok"):
            rec["phase"] = "reflect_failed"
            rec["why"] = str((r or {}).get("error") or "反思没产出计划")[:300]
            _hist_push(d, rec)
            save(d)
            return {"ok": False, "why": rec["why"], "rec": rec}

        plan = r.get("plan") or {}
        pid = str(plan.get("id") or "")
        acts = plan.get("actions") or []
        safe, blocked = [], []
        for a in acts:
            ok, why = safe_action(a)
            (safe if ok else blocked).append({"id": (a or {}).get("id"),
                                              "title": str((a or {}).get("title") or "")[:60],
                                              "files": (a or {}).get("files") or [],
                                              "why": why})
        rec.update({"plan_id": pid, "actions": len(acts),
                    "safe": len(safe), "blocked": blocked[:6]})
        if not safe:
            rec["phase"] = "no_safe_action"
            rec["why"] = "计划里没有可自动执行的安全动作（共 %d 条，全被闸门挡下）" % len(acts)
            _hist_push(d, rec)
            save(d)
            return {"ok": False, "why": rec["why"], "rec": rec}

        # ③ 只批准安全动作
        ids = [x["id"] for x in safe if x.get("id")]
        SI.approve(pid, ids, note="auto_rsi：仅批准白名单内动作")
        ex = SI.execute_approved(pid, origin="auto_rsi")
        files = []
        for _r in ((ex or {}).get("results") or []):
            if isinstance(_r, dict) and _r.get("ok") and not _r.get("skipped"):
                files.extend([str(f) for f in (_r.get("files") or []) if f])
        files = list(dict.fromkeys(files))

        # E 闸兜底：实际改动里出现受保护文件 → 立即回滚 + 暂停
        bad = [f for f in files if not is_safe_file(f)[0]]
        if bad:
            try:
                SI.rollback(pid)
            except Exception:               # noqa: BLE001
                logger.debug("兜底回滚失败", exc_info=True)
            d["paused"] = True
            d["pause_reason"] = "检测到受保护文件被改动（%s），已回滚并暂停" % ", ".join(bad[:3])
            rec.update({"phase": "blocked_rollback", "files": files, "bad": bad,
                        "why": d["pause_reason"]})
            _hist_push(d, rec)
            save(d)
            return {"ok": False, "why": d["pause_reason"], "rec": rec}

        # ★ 2026-11-29：一个文件都没改动 → 这轮根本没有「改动」可验证，
        #   不该进 awaiting_bench 干等读数（实测 18:00 那轮 files=[] 却卡了 40 分钟）。
        if not files:
            rec.update({"phase": "no_change", "files": [], "ok": False,
                        "why": "计划执行完没有任何文件真的被改动（动作全被跳过或失败）—— 不触发尺子"})
            d["phase"] = "idle"
            d["pending"] = None
            _hist_push(d, rec)
            save(d)
            return {"ok": False, "why": rec["why"], "rec": rec}

        # ★ 2026-11-29：先把改动落成 commit，再触发尺子。
        #   不提交 → bench 的 I4「工作区有未提交的已跟踪改动」直接判 void，
        #   跑完也拿不到读数，闭环永远停在 awaiting_bench（实测）。
        c1 = repo_commit(files, "auto-rsi: %s（%d 个文件）" % (pid, len(files))) if files else {"ok": True}
        c2 = repo_commit(None, "chore(auto-rsi): 跑分前置快照 %s" % pid)
        rec["commit"] = c2.get("commit") or c1.get("commit") or ""
        rec["commit_ok"] = bool(c1.get("ok") and c2.get("ok"))
        if not rec["commit_ok"]:
            rec["commit_why"] = ((c1.get("why") or "") + " / " + (c2.get("why") or ""))[:300]

        rec.update({"phase": "awaiting_bench", "files": files,
                    "exec_ok": bool((ex or {}).get("done")), "ok": True})
        d["phase"] = "awaiting_bench"
        d["pending"] = {"pid": pid, "iso": rec["iso"], "files": files,
                        "before_iso": rec["before_iso"],
                        "before_composite": rec["before_composite"],
                        "focus": rec.get("focus") or "",
                        "rounds": 0}
        _hist_push(d, rec)
        save(d)
        # ④ 改完立刻触发一次尺子（等新读数，不拿旧的判）
        b = run_bench()
        return {"ok": True, "rec": rec, "bench": b}
    except Exception as e:                  # noqa: BLE001
        logger.debug("自动进化一轮失败", exc_info=True)
        rec = {"iso": _now(), "kind": "round", "phase": "error", "ok": False,
               "why": "%s: %s" % (type(e).__name__, e)}
        _hist_push(d, rec)
        save(d)
        return {"ok": False, "why": rec["why"], "rec": rec}


# ────────────────────────────────────────────────── 判定（⑤）

def _remember(rec):
    """把判定结果写进经验库；失败不影响主流程（经验是增强，不是依赖）。"""
    try:
        try:
            from . import rsi_memory as RM
        except Exception:                   # noqa: BLE001
            import rsi_memory as RM         # type: ignore
        return bool(RM.record(rec))
    except Exception:                       # noqa: BLE001
        logger.debug("写经验库失败", exc_info=True)
        return False


def judge_pending(d=None):
    """等新读数 → 判 keep / rollback。没有更新读数就什么都不做。"""
    d = d or load()
    p = d.get("pending") or {}
    if not p:
        d["phase"] = "idle"
        save(d)
        return {"ok": False, "why": "没有待判定的轮次"}
    try:
        try:
            from . import rsi_score as RS
            from . import self_iterate as SI
        except Exception:                   # noqa: BLE001
            import rsi_score as RS          # type: ignore
            import self_iterate as SI       # type: ignore
        ev = RS.evaluate()
        if not ev.get("ok"):
            return {"ok": False, "why": "读不到评分：%s" % ev.get("why")}
        last_iso = str((ev.get("last") or {}).get("iso") or "")
        if not last_iso or last_iso == str(p.get("before_iso") or ""):
            # 还没有比改之前更新的读数 —— 继续等；tick 会按 RETRY_AFTER_MIN 补跑尺子
            waited = _ts() - (_iso_ts(p.get("iso")) or _ts())
            if waited > WAIT_MAX_H * 3600:
                c1 = p.get("confirm1") or {}
                if c1:
                    # 已拿到一次支持读数、第二次迟迟没来（尺子没再跑）：
                    # 按「弱保留」落地并标注 weak —— 总比无限挂着、把改动悬在半空好。
                    rec = {"iso": _now(), "kind": "judge", "plan_id": p.get("pid"),
                           "bench_iso": c1.get("iso"), "composite": c1.get("composite"),
                           "before_composite": p.get("before_composite"),
                           "delta": c1.get("delta"), "trend": "up",
                           "verdict": "keep", "weak_confirm": True,
                           "files": p.get("files") or [], "focus": p.get("focus") or "",
                           "reasons": ["只拿到一次支持读数，第二次未到，按弱保留落地"],
                           "ok": True}
                    d["keeps"] = int(d.get("keeps") or 0) + 1
                    d["streak_no_gain"] = 0
                    d["phase"] = "idle"
                    d["pending"] = None
                    _hist_push(d, rec)
                    _remember(rec)
                    save(d)
                    return {"ok": True, "rec": rec}
                d["phase"] = "idle"
                d["pending"] = None
                rec = {"iso": _now(), "kind": "judge", "ok": False,
                       "why": "等了 %.1f 小时仍没有新读数，本轮作废（不算涨也不算跌）"
                              % (waited / 3600)}
                _hist_push(d, rec)
                save(d)
                return {"ok": False, "why": rec["why"]}
            return {"ok": False, "why": "还没有新读数，继续等"}

        v = ev.get("verdict")
        comp = ev.get("composite")
        delta = None
        try:
            delta = round(float(comp) - float(p.get("before_composite") or 0), 1)
        except Exception:                   # noqa: BLE001
            pass
        # ★ 2026-11-29：冻结期尺子只产 recheck 读数。它可以用来判定（它反映
        #   「改完还跑不跑得动」），但区分度低（容易满分），所以留个证据等级，
        #   免得事后翻账时把复核读数当成正式轮。
        _evid = "recheck" if (ev.get("last") or {}).get("kind") == "recheck" else "full"
        rec = {"iso": _now(), "kind": "judge", "plan_id": p.get("pid"),
               "evidence": _evid,
               "bench_iso": last_iso, "composite": comp,
               "before_composite": p.get("before_composite"), "delta": delta,
               "trend": ev.get("trend"), "verdict": v, "files": p.get("files") or [],
               "focus": p.get("focus") or "",
               "reasons": (ev.get("reasons") or [])[:4], "ok": True}
        # ★ keep 二次确认（2026-11-29）
        #   误 keep 的代价 = 无效改动永久留在代码里，比误 rollback 大得多；
        #   而留出集只有 5 题、单题 20 个百分点，一次「看起来涨了」很可能是波动。
        #   所以 keep 要求两次读数都支持；rollback / hold 仍然立即生效（宁可不留）。
        if v == "keep" and not p.get("confirm1"):
            p["confirm1"] = {"iso": last_iso, "composite": comp,
                             "delta": delta, "at": _now()}
            d["pending"] = p
            rec["kind"] = "judge_wait"
            rec["phase"] = "confirm_wait"
            rec["why"] = "首次读数支持保留，等下一次尺子读数复核（防单次波动误 keep）"
            _hist_push(d, rec)
            save(d)
            return {"ok": False, "why": rec["why"], "rec": rec}
        if v == "keep" and p.get("confirm1"):
            rec["confirmed"] = True
            rec["confirm1"] = p.get("confirm1")
        if v == "rollback":
            try:
                rb = SI.rollback(str(p.get("pid") or ""))
                rec["rollback"] = bool((rb or {}).get("ok", True))
            except Exception as e:          # noqa: BLE001
                rec["rollback"] = False
                rec["rollback_err"] = "%s: %s" % (type(e).__name__, e)
            d["rollbacks"] = int(d.get("rollbacks") or 0) + 1
            d["streak_no_gain"] = int(d.get("streak_no_gain") or 0) + 1
        elif v == "keep":
            d["keeps"] = int(d.get("keeps") or 0) + 1
            d["streak_no_gain"] = 0
        elif v == "promote":
            # ★ 2026-11-29 重构：晋级是**真实的进步**（能力下界越过了本档通关线），
            #   必须重置「连续没涨」计数 —— 否则满分饱和期每轮都 hold，
            #   streak 一路累加到 MAX_NO_GAIN 把体系自动暂停，这是停摆的另一半原因。
            d["keeps"] = int(d.get("keeps") or 0) + 1
            d["streak_no_gain"] = 0
            d["promotions"] = int(d.get("promotions") or 0) + 1
            pr = (ev.get("promote") or {})
            rec["promote"] = pr
            rec["level_from"] = ev.get("level")
            rec["level_to"] = int(ev.get("level") or 1) + 1
            rec["need_switch"] = True
            rec["why"] = ("已晋级：%s。需切换到下一档题库（当前题库已饱和），"
                          "否则新档分数无从产生" % (pr.get("why") or ""))
        else:
            d["streak_no_gain"] = int(d.get("streak_no_gain") or 0) + 1
        d["phase"] = "idle"
        d["pending"] = None
        _hist_push(d, rec)
        _remember(rec)                      # 沉淀成经验，供下一轮选题参考
        # C 闸：连续不涨到线 → 停手
        if int(d.get("streak_no_gain") or 0) >= MAX_NO_GAIN and not d.get("paused"):
            d["paused"] = True
            d["pause_reason"] = "连续 %d 轮尺子没涨，自动停手等人工确认" % MAX_NO_GAIN
        save(d)
        return {"ok": True, "rec": rec}
    except Exception as e:                  # noqa: BLE001
        logger.debug("判定失败", exc_info=True)
        return {"ok": False, "why": "%s: %s" % (type(e).__name__, e)}


# ────────────────────────────────────────────────── 节拍

def tick(force=False):
    """一次节拍：判上一轮 → 该跑尺子就跑 → 该进化就进化。给后台线程/接口调用。"""
    d = load()
    out = {"ok": True, "judge": None, "bench": None, "round": None,
           "enabled": bool(d.get("enabled")), "paused": bool(d.get("paused"))}
    if not d.get("enabled"):
        out["ok"] = False
        out["why"] = "自动进化已关闭"
        return out
    if d.get("phase") == "awaiting_bench":
        # ★ 2026-11-29：等不到读数**不能干等**。原实现只会一路等到 6 小时作废，
        #   而尺子可能因为 void / 锁 / 进程被杀根本没写盘 —— 实测就是这样卡住的。
        #   现在：等 RETRY_AFTER_MIN 还没有新读数就补跑一次，最多 MAX_BENCH_RETRY 次。
        p = d.get("pending") or {}
        if p:
            try:
                try:
                    from . import rsi_score as _RS
                except Exception:               # noqa: BLE001
                    import rsi_score as _RS       # type: ignore
                _ev = _RS.evaluate()
                _last = str(((_ev.get("last") or {}).get("iso")) or "")
                _waited = _ts() - (_iso_ts(p.get("iso")) or _ts())
                _no_new = (not _last) or _last == str(p.get("before_iso") or "")
                if _no_new and _waited > RETRY_AFTER_MIN * 60 \
                        and int(p.get("bench_tries") or 0) < MAX_BENCH_RETRY:
                    _r = run_bench(force=True)
                    p["bench_tries"] = int(p.get("bench_tries") or 0) + 1
                    p["last_retry"] = _now()
                    p["last_retry_why"] = str(_r.get("why") or "")[:200]
                    d["pending"] = p
                    save(d)
                    out["bench_retry"] = _r
                    logger.info("补跑尺子（第 %d 次）：%s", p["bench_tries"], _r.get("why"))
            except Exception:                   # noqa: BLE001
                logger.debug("补跑判定失败", exc_info=True)
        out["judge"] = judge_pending(d)
        d = load()
    if d.get("enabled") and not d.get("paused") and bench_due(d):
        out["bench"] = run_bench()
        # ★ 2026-11-29 修：run_bench 内部已经 save 了 last_bench_ts，
        #   这里不重读就会在函数末尾用旧 d 把它抹回 0 ——
        #   实测 last_bench_ts 恒为 0.0，而 lock 文件却每小时刷新一次。
        d = load()
    if d.get("enabled") and not d.get("paused"):
        g = gate(force=force, d=d)
        if g.get("ok"):
            out["round"] = run_round(force=force, d=d)
            # 同理：run_round 内部写了 rounds/history/phase，必须重读再 save。
            d = load()
        else:
            out["why"] = g.get("why")
    save(d)
    return out


def set_enabled(on, note=""):
    d = load()
    d["enabled"] = bool(on)
    if on:
        d["paused"] = False
        d["pause_reason"] = ""
        d["streak_no_gain"] = 0
        d["last_round_iso"] = _now()      # 打开后至少等一个间隔再跑
    d["note"] = str(note or "")[:200]
    save(d)
    return status(d)


def resume():
    d = load()
    d["paused"] = False
    d["pause_reason"] = ""
    d["streak_no_gain"] = 0
    d["last_round_iso"] = _now()
    save(d)
    return status(d)


def status(d=None):
    d = d or load()
    try:
        ensure_loop()                       # 线程死了就补起来（自愈）
    except Exception:                       # noqa: BLE001
        logger.debug("ensure_loop 失败", exc_info=True)
    try:
        try:
            from . import rsi_score as RS
        except Exception:                   # noqa: BLE001
            import rsi_score as RS          # type: ignore
        ev = RS.evaluate()
        score = {"composite": ev.get("composite"), "trend": ev.get("trend"),
                 "verdict": ev.get("verdict"), "confidence": ev.get("confidence"),
                 "last_iso": (ev.get("last") or {}).get("iso"),
                 "stale": ev.get("stale")}
    except Exception as e:                  # noqa: BLE001
        score = {"error": "%s: %s" % (type(e).__name__, e)}
    try:
        try:
            from . import rsi_memory as RM
        except Exception:                   # noqa: BLE001
            import rsi_memory as RM         # type: ignore
        mem = RM.stats(limit=8)
        mem["advice"] = RM.advice()
    except Exception as e:                  # noqa: BLE001
        mem = {"ok": False, "error": "%s: %s" % (type(e).__name__, e)}
    nxt = None
    try:
        last = _iso_ts(d.get("last_round_iso") or d.get("created"))
        if last:
            nxt = time.strftime("%Y-%m-%d %H:%M:%S",
                                time.localtime(last + INTERVAL_ROUND_MIN * 60))
    except Exception:                       # noqa: BLE001
        pass
    return {"ok": True, "enabled": bool(d.get("enabled")),
            "paused": bool(d.get("paused")),
            "pause_reason": d.get("pause_reason") or "",
            "phase": d.get("phase") or "idle",
            "pending": d.get("pending"),
            "streak_no_gain": int(d.get("streak_no_gain") or 0),
            "max_no_gain": MAX_NO_GAIN,
            "rounds": int(d.get("rounds") or 0),
            "keeps": int(d.get("keeps") or 0),
            "rollbacks": int(d.get("rollbacks") or 0),
            "rounds_today": int(d.get("rounds_today") or 0),
            "max_rounds_per_day": MAX_ROUNDS_PER_DAY,
            "interval_min": INTERVAL_ROUND_MIN,
            "next_round_at": nxt,
            "last_bench": d.get("last_bench_ts"),
            "last_tick": d.get("last_tick") or "",
            "last_error": d.get("last_error"),
            "loop_alive": loop_alive(),
            "score": score,
            "last_result": d.get("last_result"),
            "history": (d.get("history") or [])[-10:],
            "memory": mem,
            "rules": {"deny_files": list(FILE_DENY), "deny_dirs": list(DIR_DENY),
                      "only_py_in_backend": True}}


def brief():
    """给反思提示词的一行状态（避免它自己把「停手」当成「没在跑」）。"""
    s = status()
    sc = s.get("score") or {}
    bits = ["自动进化：%s" % ("开" if s.get("enabled") else "关")]
    if s.get("paused"):
        bits.append("已暂停（%s）" % (s.get("pause_reason") or ""))
    bits.append("阶段 %s" % s.get("phase"))
    bits.append("连续不涨 %d/%d" % (s.get("streak_no_gain"), s.get("max_no_gain")))
    if sc.get("composite") is not None:
        bits.append("评分 %.1f（%s）" % (float(sc["composite"]), sc.get("trend")))
    return "｜".join(bits)


# ────────────────────────────────────────────────── 后台节拍线程

_LOOP_STATE = {"thread": None}
_LOOP_STOP = {"on": False}


def _note_error(where, e):
    """把节拍异常落盘。

    只写 logger.debug 等于「静默失败」：线程活着、日志里什么都没有、
    面板上一切正常，实际一次都没跑 —— 这正是 2026-11-29 实测踩到的坑
    （created 与 last_tick 同一秒，rounds 一直是 0）。
    """
    try:
        d = load()
        d["last_error"] = {"at": _now(), "where": str(where)[:40],
                           "err": "%s: %s" % (type(e).__name__, e)}
        save(d)
    except Exception:                       # noqa: BLE001
        logger.debug("记录节拍异常失败", exc_info=True)


def loop_alive():
    t = _LOOP_STATE.get("thread")
    try:
        return bool(t is not None and t.is_alive())
    except Exception:                       # noqa: BLE001
        return False


def ensure_loop(interval_sec=300):
    """确保节拍线程活着。

    线程一旦意外退出（reload、未捕获异常、进程内热更新），
    下一次 status 调用就把它补起来 —— 否则「自动」会悄悄变成「永远不动」，
    而界面上还显示「运行中」。
    """
    if loop_alive():
        return {"ok": True, "why": "在跑"}
    return start_loop(interval_sec)


def start_loop(interval_sec=300):
    """启动后台节拍（每 5 分钟一次）。重复调用不会起两个线程。"""
    if loop_alive():
        return {"ok": True, "why": "已经在跑"}

    def _loop():
        time.sleep(20)                      # 让启动流程先跑完
        while not _LOOP_STOP.get("on"):
            try:
                if load().get("enabled"):
                    tick()
            except Exception as e:          # noqa: BLE001
                _note_error("loop", e)
                logger.warning("rsi_auto 节拍异常：%s", e)
            time.sleep(max(30, int(interval_sec)))

    import threading
    t = threading.Thread(target=_loop, daemon=True, name="rsi-auto")
    t.start()
    _LOOP_STATE["thread"] = t
    return {"ok": True, "why": "已启动"}


def main():
    cmd = (sys.argv[1] if len(sys.argv) > 1 else "status").strip().lower()
    if cmd == "status":
        print(json.dumps(status(), ensure_ascii=False, indent=2))
    elif cmd == "focus":
        print(_focus())
    elif cmd == "tick":
        print(json.dumps(tick(force="--force" in sys.argv), ensure_ascii=False, indent=2))
    elif cmd == "round":
        print(json.dumps(run_round(force=True), ensure_ascii=False, indent=2))
    elif cmd == "bench":
        print(json.dumps(run_bench(force=True), ensure_ascii=False, indent=2))
    elif cmd == "judge":
        print(json.dumps(judge_pending(), ensure_ascii=False, indent=2))
    elif cmd == "on":
        print(json.dumps(set_enabled(True), ensure_ascii=False, indent=2))
    elif cmd == "off":
        print(json.dumps(set_enabled(False), ensure_ascii=False, indent=2))
    elif cmd == "resume":
        print(json.dumps(resume(), ensure_ascii=False, indent=2))
    elif cmd == "gate":
        print(json.dumps(gate(), ensure_ascii=False, indent=2))
    else:
        print("用法：rsi_auto.py [status|focus|gate|tick|round|bench|judge|on|off|resume]")
        return 2
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
