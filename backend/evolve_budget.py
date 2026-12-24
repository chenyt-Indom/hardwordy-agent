# -*- coding: utf-8 -*-
"""进化预算（evolve budget）—— 给自动迭代装上「油表和油箱盖」。

为什么必须有它（专家 2026-11-24 指出的 L3 三缺之三）
----------------------------------------------------
  「没有预算和自动循环（进化靠用户叫一声才动，不是自己在跑）」

本机其实**已经有一半**：`selfloop` 的 `daily_plans=12` 管住了「一天生成几个计划」。
但它只管一个维度，而且散落在各处：

  · 计划数      → selfloop._quota_left（有）
  · 改动文件数  → 只在单轮里限 3 个（_over_cap），**一天总共改多少没人管**
  · 自动重启    → 完全没上限（理论上可以「改→重启→再改→再重启」整晚）
  · 花了多少    → 分散在 plans.json / actlog.jsonl / rsi_history.jsonl，没有一处能回答
                  「今天这套自动进化到底烧了多少」

于是出现两个极端：要么用户不敢开（怕失控），要么开了之后半夜把自己重启死。
这个模块把三类资源收进**一本账**，并且是「先问、再扣、扣不动就停」：

    status()          今天还剩多少（给人看 / 给面板看）
    gate(kind, n)     能不能再花 n 个（不能就返回中文原因）
    spend(kind, n)    真花了，记账

设计约束
--------
1. **手动永远豁免**：用户自己点「立即反思」不该被配额挡住（沿用 selfloop 的口径）。
2. **跨天自动重置**：按本地日期，不是 24 小时滚动窗 —— 否则「昨天 23:50 跑过」
   会让今天上午一直开不了工。
3. **坏文件不炸**：账本读坏了就当今天还没花过，并留一条 note（宁可从宽，
   也不能因为一个 json 坏了就让整套自动化瘫痪）。
4. **只写自己的文件** data/evolve_budget.json，不碰业务数据。
"""
from __future__ import annotations

import json
import logging
import os
import time

logger = logging.getLogger(__name__)

_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
_OVERRIDE = None      # 测试/临时实例注入用（set_path）；None = 走正常解析


def set_path(p):
    """临时改账本路径（传 None 恢复）。给测试用，避免写穿真实账本。"""
    global _OVERRIDE
    _OVERRIDE = str(p) if p else None
    return _path()


def _path() -> str:
    """账本路径。★ 必须跟随 MM_DATA_DIR，否则测试会写穿真实账本。

    2026-11-24 实测事故：PATH 在 import 时被定死成真实 data/ 下那一个，
    于是跑一轮 _feature_tests 就往真实账本里记了 12 笔「定时反思」，
    当天 plans 额度直接 12/12 花满 —— 之后定时反思被自己的预算挡死，
    test_selfiter_resilience 也跟着红。改成每次现算。
    """
    if _OVERRIDE:
        return _OVERRIDE
    base = os.environ.get("MM_DATA_DIR")
    if base:
        return os.path.join(base, "evolve_budget.json")
    return os.path.join(_ROOT, "data", "evolve_budget.json")


# 兼容旧引用（模块级常量在 import 时定值，仅供只读场景/调试打印用）
PATH = os.path.join(_ROOT, "data", "evolve_budget.json")

# 每日上限（默认值；可在账本的 limits 字段里覆盖，方便用户按机器调）
#   plans    一天最多生成几个改进计划（与 selfloop.daily_plans 同口径）
#   files    一天最多改几个文件（按「每轮 3 个 × 3 轮」估）
#   restarts 一天最多自动重启几次（重启会打断用户，必须最紧）
DEFAULT_LIMITS = {"plans": 12, "files": 9, "restarts": 6}
# ★ 2026-12-25：协同预算熔断（存在同一份账本的 limits 里，不占 KINDS 三类计数）
COLLAB_DEFAULTS = {"collab_max_cost_cny": 0, "collab_max_idle_minutes": 0}  # 两个 0 = 都不设硬熔断（2026-12-25 用户要求：撤掉限制，改用机制优化省钱）

KINDS = ("plans", "files", "restarts")

_LABEL = {"plans": "改进计划", "files": "改动文件", "restarts": "自动重启"}


def _today():
    return time.strftime("%Y-%m-%d")


def _blank():
    return {"date": _today(), "limits": {**DEFAULT_LIMITS, **COLLAB_DEFAULTS},
            "spent": {k: 0 for k in KINDS}, "history": [], "note": ""}


def load():
    """读账本；不存在/读坏都返回一份干净的空账（并写明原因）。"""
    d = _blank()
    try:
        with open(_path(), encoding="utf-8") as fh:
            raw = json.load(fh)
        if isinstance(raw, dict):
            d.update({k: v for k, v in raw.items()
                      if k in ("date", "limits", "spent", "history", "note",
                               "collab_base_cost", "collab_last_active")})
    # ★ 2026-11-25：账本还没生成过是**正常情况**（首次运行），不是「吞异常掩盖故障」。
    #   显式标 noqa 说明原因，避免静态自检把它算成 silent-except 压分点。
    except FileNotFoundError:  # noqa: BLE001 —— 首次运行没有账本，属正常，由 _blank() 兜住
        pass
    except Exception as e:                               # noqa: BLE001
        d["note"] = "账本读不出来（%s），按「今天还没花过」处理" % type(e).__name__
        logger.warning("evolve_budget 读取失败：%s", e)

    # 补齐结构（老版本 / 手工改坏时也能用）
    lim = d.get("limits") if isinstance(d.get("limits"), dict) else {}
    d["limits"] = {k: _int(lim.get(k), DEFAULT_LIMITS[k]) for k in KINDS}
    for _ck, _cd in COLLAB_DEFAULTS.items():
        d["limits"][_ck] = max(0, _int(lim.get(_ck), _cd))
    sp = d.get("spent") if isinstance(d.get("spent"), dict) else {}
    d["spent"] = {k: max(0, _int(sp.get(k), 0)) for k in KINDS}
    if not isinstance(d.get("history"), list):
        d["history"] = []

    # 跨天重置：只清「花了多少」，limits 保留（用户调过的上限不该被重置掉）
    if str(d.get("date") or "") != _today():
        d["date"] = _today()
        d["spent"] = {k: 0 for k in KINDS}
        d.pop("collab_base_cost", None)      # ★ 2026-12-25 跨天：花费基线作废
        d.pop("collab_last_active", None)
    return d


def _int(v, default=0):
    try:
        return int(v)
    except (TypeError, ValueError):
        return default


def save(d):
    d = d or _blank()
    d["date"] = str(d.get("date") or _today())
    try:
        pth = _path()
        os.makedirs(os.path.dirname(pth), exist_ok=True)
        try:
            from . import safeio
            safeio.atomic_write_json(pth, d, indent=1)
        except Exception:                                # noqa: BLE001
            with open(pth, "w", encoding="utf-8") as fh:
                json.dump(d, fh, ensure_ascii=False, indent=1)
    except Exception as e:                               # noqa: BLE001
        logger.warning("evolve_budget 写盘失败：%s", e)
    return d


def status():
    """今天的三类预算还剩多少（只读）。"""
    d = load()
    left = {k: max(0, d["limits"][k] - d["spent"][k]) for k in KINDS}
    return {"date": d["date"], "limits": d["limits"], "spent": d["spent"],
            "left": left, "note": d.get("note") or "",
            "exhausted": [k for k in KINDS if left[k] <= 0]}


def left(kind):
    return int(status()["left"].get(kind, 0))


def gate(kind, n=1, manual=False):
    """能不能再花 n 个。manual=True（用户手动点）永远放行。

    返回 {"ok": bool, "why": str, "left": int, "kind": str}
    """
    kind = str(kind or "")
    if kind not in KINDS:
        return {"ok": False, "why": "未知预算类型：%s" % kind, "left": 0, "kind": kind}
    n = max(1, _int(n, 1))
    st = status()
    lf = int(st["left"].get(kind, 0))
    if manual:
        return {"ok": True, "why": "", "left": lf, "kind": kind, "manual": True}
    if lf < n:
        return {"ok": False, "kind": kind, "left": lf,
                "why": ("今日「%s」预算不够了（还剩 %d，本次要 %d；上限 %d/天）。"
                        "明天 0 点自动重置；确实要现在做，请手动点一次。"
                        % (_LABEL.get(kind, kind), lf, n, int(st["limits"][kind])))}
    return {"ok": True, "why": "", "left": lf, "kind": kind}


def spend(kind, n=1, why="", manual=False):
    """记一笔消耗。manual=True 照记，但不受上限限制。"""
    kind = str(kind or "")
    if kind not in KINDS:
        return status()
    n = max(0, _int(n, 0))
    if n == 0:
        return status()
    d = load()
    d["spent"][kind] = d["spent"].get(kind, 0) + n
    d["history"].append({"ts": round(time.time(), 1), "iso": time.strftime("%Y-%m-%dT%H:%M:%S"),
                         "kind": kind, "n": n, "why": str(why or "")[:160],
                         "manual": bool(manual)})
    d["history"] = d["history"][-200:]
    save(d)
    return status()


def set_limits(**kw):
    """调上限（前端/命令行用）。只认已知键，负数当 0。"""
    d = load()
    for k, v in (kw or {}).items():
        if k in KINDS:
            d["limits"][k] = max(0, _int(v, d["limits"][k]))
    save(d)
    return status()


def brief():
    """一行中文摘要（面板 / 日志用）。"""
    st = status()
    parts = []
    for k in KINDS:
        parts.append("%s %d/%d" % (_LABEL[k], st["spent"][k], st["limits"][k]))
    txt = "今日进化预算（%s）：%s" % (st["date"], " · ".join(parts))
    if st["exhausted"]:
        txt += "\n⚠️ 已用完：%s —— 自动迭代会停在这里，等明天重置或你手动点。" % (
            "、".join(_LABEL[k] for k in st["exhausted"]))
    return txt


def _today_usage_cost_cny() -> float:
    """读当天 data/llm_usage/YYYY-MM-DD.jsonl，按 usage_ledger 同口径算累计花费（元）。"""
    try:
        from . import config as _cfg
        base = _cfg.data("data", "llm_usage")
    except Exception:                                   # noqa: BLE001
        base = os.path.join(_ROOT, "data", "llm_usage")
    pth = os.path.join(str(base), "%s.jsonl" % _today())
    try:
        from . import usage_ledger as _ul
        cost_fn = _ul._cost
    except Exception:                                   # noqa: BLE001
        cost_fn = lambda p, c, r: (max(0, int(p)) * 2.0 + (max(0, int(c)) + max(0, int(r))) * 8.0) / 1000000.0
    total = 0.0
    try:
        with open(pth, "r", encoding="utf-8") as fh:
            for line in fh:
                line = line.strip()
                if not line:
                    continue
                try:
                    rec = json.loads(line)
                except Exception:                       # noqa: BLE001 坏行跳过，不影响其余累计
                    continue
                total += cost_fn(rec.get("p", 0), rec.get("c", 0), rec.get("reason", 0))
    except FileNotFoundError:
        return 0.0
    except Exception as e:                              # noqa: BLE001
        logger.warning("evolve_budget 读用量账本失败：%s", e)
        return 0.0
    return round(total, 6)


def touch_collab():
    """记一次协同活动时间（空闲熔断用）。20 秒内重复调用不写盘（省 IO）。"""
    d = load()
    now = time.time()
    if (now - float(d.get("collab_last_active") or 0)) < 20:
        return float(d.get("collab_last_active") or now)
    d["collab_last_active"] = now
    save(d)
    return d["collab_last_active"]


def mark_collab_start() -> float:
    """★ 2026-12-25：记「本轮协作」的花费基线 —— 熔断按**单次任务**算（不是按全天），
    否则当天早先花过 15 元后，一整天都开不了协作。"""
    d = load()
    d["collab_base_cost"] = _today_usage_cost_cny()
    d["collab_last_active"] = time.time()
    save(d)
    return d["collab_base_cost"]


def check_collab_budget() -> dict:
    """协同预算熔断：**本轮**花费 >= collab_max_cost_cny 或空闲 >= collab_max_idle_minutes → ok=False。"""
    d = load()
    lim = d.get("limits") or {}
    max_cost = float(lim.get("collab_max_cost_cny", COLLAB_DEFAULTS["collab_max_cost_cny"]) or 0)
    max_idle = float(lim.get("collab_max_idle_minutes", COLLAB_DEFAULTS["collab_max_idle_minutes"]) or 0)
    _now_cost = _today_usage_cost_cny()
    _base = d.get("collab_base_cost")
    cost = round(max(0.0, _now_cost - float(_base)), 4) if _base is not None else _now_cost
    last = d.get("collab_last_active")
    idle_min = round((time.time() - float(last)) / 60.0, 1) if last else 0.0
    if max_cost > 0 and cost >= max_cost:
        return {"ok": False, "reason": "本轮 LLM 花费 %.2f 元已达协同上限 %.2f 元" % (cost, max_cost),
                "cost_cny": cost, "limit_cny": max_cost, "idle_minutes": idle_min}
    if max_idle > 0 and last and idle_min >= max_idle:
        return {"ok": False, "reason": "协同已空闲 %.0f 分钟（上限 %.0f 分钟）" % (idle_min, max_idle),
                "cost_cny": cost, "limit_cny": max_cost, "idle_minutes": idle_min}
    return {"ok": True, "reason": "", "cost_cny": cost,
            "limit_cny": max_cost, "idle_minutes": idle_min}


def main():
    print(brief())
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
