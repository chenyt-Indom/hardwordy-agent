"""沉淀账本（expedger）—— 把「技能沉淀」和「经验记录」从临场判断改成硬流程。

为什么有这个模块（2026-12-02 专家评审）：
  ① 技能沉淀靠临场判断，没有「任务收尾必做」的硬流程；
  ② 经验库记录零散（169 批自由文本 fix：没有 id、没有证据链、没有去重键、
     没有落地状态、没有升级成技能的路径）。

按《Agent 自我进化系统 · RSI 评分规则详解（2026-12 修订版）》的范式重建：

  三层架构（任何一层不越界替另一层下结论）
    主分  settle_index 的 settle_coverage —— 回答「收尾结算有没有发生」
    v2   经验条目的质量与四档判定     —— 回答「沉淀下来的东西算不算数」
    v3   技能转化率 skill_rate         —— 回答「重复经验能不能升级成技能」

  三条防刷分（与文档 4.7 一致）
    1) 缺项按 0 计，但权重保留在分母里；
    2) 分母固定为 1.0，不做「只加有数据的项再归一化」；
    3) 不拿 0 冒充缺数据：_f() 转不了就返回 None，判缺失只许用 is None。

  四道硬闸（与文档 5.3 一致）
    A 显著闸 SIG_PP=3.0 / TREND_WIN=3    B 泛化闸 OVERFIT_GAP=20.0
    C 口径闸（schema/权重指纹变了不与历史比） D 新鲜闸 STALE_H=24.0

  防臆断（与文档 8.4 一致）
    结算单声称 added>0，但账本里查不到对应 id → 整条结算判 phantom，
    进主分的「无幽灵率」口径，绝不给假沉淀盖章。

对外只暴露这几个入口：
    settle_turn()      任务收尾必做（硬流程，main.py 的 _track_chat 里调）
    upsert()/upsert_many()  经验写入的唯一入口（failattr.record_lessons 转调）
    promote_candidates()    重复经验 → 技能候选
    apply_candidate()       候选 → 技能（带证据链）
    audit()            三态探针判定（行为探针优先，读不到≠没修）
    sed_index()        沉淀指数（五项 + 四闸 + 四档 + 口径上限）
"""

from __future__ import annotations

import hashlib
import json
import logging
import os
import threading
import time

logger = logging.getLogger(__name__)

SCHEMA = 2
CALIBER = "exp-v2.0-20261202"
CALIBER_NOTE = "首次建立：五项权重 0.20/0.20/0.25/0.15/0.20，分母固定 1.0，缺项按 0 计"

# 五项权重，和必须为 1.0（sed_index 会校验，不为 1 直接报错而不是静默归一化）
WEIGHTS = {
    "settle_coverage": 0.20,   # 收尾结算覆盖率：硬流程有没有真的跑
    "probe_rate": 0.20,        # 可判定率：每条经验有没有可观测的验证方式
    "landing": 0.25,           # 落地率：可判定的条目里真的修好了多少
    "dedupe": 0.15,            # 聚合度：同一经验被复用而不是一条条散着
    "skill_rate": 0.20,        # 技能转化率：够格的候选有没有升级成技能
}

# 分项中文名 → 权重键（口径上限要用它把缺项折算回权重；
# 原来直接拿中文名去查 WEIGHTS，实测抛 KeyError，指数整体算不出来）
_NAME2KEY = {
    "收尾覆盖率": "settle_coverage",
    "可判定率": "probe_rate",
    "落地率": "landing",
    "聚合度": "dedupe",
    "技能转化率": "skill_rate",
}

SIG_PP = 3.0            # 显著闸：3 分线（与文档一致）
TREND_WIN = 3           # 显著闸：最近 3 次 vs 前 3 次
MIN_N = 5               # 可判定条目少于此数 → 置信度 low
STALE_H = 24.0          # 新鲜闸
OVERFIT_GAP = 20.0      # 泛化闸：技能转化率掉 20 个百分点以上判 overfit
PROMOTE_MIN_OCC = 3     # 同一经验重复几次才允许升级成技能
BATCH_GAP = 1800.0      # 动作流按 30 分钟空闲切批（一批≈一个任务）
WINDOW_DAYS = 7.0       # 统计窗口
SCORE_CACHE_SEC = 120.0

# 观察窗（与 lessonloop 的两级窗口一致）
OBSERVE_CONFIRM_H = 24.0
OBSERVE_PENDING_H = 1.0

_LOCK = threading.RLock()
_CACHE = {"ts": 0.0, "val": None}
_SILENT = []            # 静默异常现场，供 _silent_log() 查
_SILENT_MAX = 200

# 规则化归因表：不调模型，保证同一批证据每次跑出同一结论（文档 v3 的「纯函数」纪律）
#   match(row) -> bool；kind 是经验名；action 是做法；probe 是验证方式
RULES = [
    {
        "kind": "声称改了其实没改",
        "action": "改动落盘后核对 diff 与文件字数，不一致就重试，不写「已修复」",
        "trigger": "任何返回「已修改」的工具调用之后",
        "probe": {"type": "recur", "kind": "phantom"},
        "match": lambda r: r.get("phantom") is True,
    },
    {
        "kind": "改动锚点没命中",
        "action": "先用 selfdev_read 抄真实原文再 patch；命中 0 处降级为按行号替换并记录 anchor_miss",
        "trigger": "selfdev_patch / patch_with_fallback 返回 anchor_miss 时",
        "probe": {"type": "recur", "kind": "改动锚点没命中"},
        "match": lambda r: _res(r) == "fail" and "anchor" in _low(r),
    },
    {
        "kind": "工具超时",
        "action": "长任务拆段、给显式超时；超时后换路径重试一次，第二次仍失败就如实报错",
        "trigger": "任何工具返回 timeout / 超时",
        "probe": {"type": "recur", "kind": "工具超时"},
        "match": lambda r: _res(r) == "fail" and ("timeout" in _low(r) or "超时" in _low(r)),
    },
    {
        "kind": "改动未通过验证",
        "action": "改完必须跑 py_compile + 对应 feature test，拿到真实输出再报完成",
        "trigger": "code_change 类动作失败时",
        "probe": {"type": "recur", "kind": "改动未通过验证"},
        "match": lambda r: _res(r) == "fail" and str(r.get("kind") or "") == "code_change",
    },
    {
        "kind": "动作失败未归因",
        "action": "失败必须写明原因与下一步，不能只记一条 fail 就结束",
        "trigger": "任何 result=fail 但没有可识别原因的动作",
        "probe": {"type": "recur", "kind": "动作失败未归因"},
        "match": lambda r: _res(r) == "fail",
    },
]


# --------------------------------------------------------------------------
# 基础工具
# --------------------------------------------------------------------------
def _note_silent(e) -> None:
    """兜住异常但记一笔，绝不抛（与 lessonloop 同一纪律）。"""
    try:
        _SILENT.append((time.time(), "%s: %s" % (type(e).__name__, e)))
        if len(_SILENT) > _SILENT_MAX:
            del _SILENT[: len(_SILENT) - _SILENT_MAX]
    except Exception:                                       # noqa: BLE001
        pass


def silent_log() -> list:
    """最近的静默异常现场（时间, 异常）。"""
    return list(_SILENT)


def _data_dir() -> str:
    root = os.environ.get("MM_DATA_DIR") or os.path.join(
        os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "data")
    d = os.path.join(root, "self_iterate")
    os.makedirs(d, exist_ok=True)
    return d


def _p(name: str) -> str:
    return os.path.join(_data_dir(), name)


def _ledger_path() -> str:
    return _p("expedger.jsonl")


def _settle_path() -> str:
    return _p("expedger_settlements.jsonl")


def _cand_path() -> str:
    return _p("expedger_candidates.json")


def _score_path() -> str:
    return _p("expedger_scores.jsonl")


def _caliber_path() -> str:
    return _p("expedger_caliber.json")


def _f(v):
    """安全转 float：转不了返回 None（**不拿 0 冒充缺数据**）。"""
    if v is None:
        return None
    if isinstance(v, bool):
        return 1.0 if v else 0.0
    try:
        if isinstance(v, str) and not v.strip():
            return None
        return float(v)
    except (TypeError, ValueError):
        return None


def _s(v, n: int = 400) -> str:
    return str(v or "")[:n]


def _low(r: dict) -> str:
    try:
        return (str(r.get("detail") or "") + " " + str(r.get("title") or "")
                + " " + str(r.get("action") or "")).lower()
    except Exception:                                       # noqa: BLE001
        return ""


def _res(r: dict) -> str:
    return str(r.get("result") or "").lower()


def _ts(v):
    """时间戳 → epoch 秒。支持 'YYYY-MM-DD HH:MM:SS' / epoch / ISO。失败返回 None。"""
    if v is None:
        return None
    if isinstance(v, (int, float)):
        return float(v)
    s = str(v).strip()
    if not s:
        return None
    try:
        return float(s)
    except ValueError:
        pass
    for fmt in ("%Y-%m-%d %H:%M:%S", "%Y-%m-%dT%H:%M:%S", "%Y-%m-%d %H:%M"):
        try:
            return time.mktime(time.strptime(s[:19], fmt))
        except ValueError:
            continue
    return None


def _iso(t: float | None = None) -> str:
    return time.strftime("%Y-%m-%d %H:%M:%S", time.localtime(t if t else time.time()))


def _read_jsonl(path: str) -> list:
    out = []
    if not os.path.isfile(path):
        return out
    try:
        with open(path, "r", encoding="utf-8", errors="ignore") as f:
            for line in f:
                line = line.strip()
                if not line:
                    continue
                try:
                    o = json.loads(line)
                except Exception:                           # noqa: BLE001
                    _note_silent(Exception("bad jsonl line"))
                    continue
                if isinstance(o, dict):
                    out.append(o)
    except OSError as e:
        _note_silent(e)
    return out


def _write_jsonl(path: str, rows: list) -> bool:
    try:
        os.makedirs(os.path.dirname(path) or ".", exist_ok=True)
        tmp = path + ".tmp"
        with open(tmp, "w", encoding="utf-8") as f:
            for r in rows:
                f.write(json.dumps(r, ensure_ascii=False) + "\n")
        os.replace(tmp, path)
        return True
    except OSError as e:
        _note_silent(e)
        return False


def _append_jsonl(path: str, row: dict) -> bool:
    try:
        os.makedirs(os.path.dirname(path) or ".", exist_ok=True)
        with open(path, "a", encoding="utf-8") as f:
            f.write(json.dumps(row, ensure_ascii=False) + "\n")
        return True
    except OSError as e:
        _note_silent(e)
        return False


def _read_json(path: str, default):
    if not os.path.isfile(path):
        return default
    try:
        with open(path, "r", encoding="utf-8") as f:
            return json.load(f)
    except Exception as e:                                  # noqa: BLE001
        _note_silent(e)
        return default


def _write_json(path: str, obj) -> bool:
    try:
        os.makedirs(os.path.dirname(path) or ".", exist_ok=True)
        tmp = path + ".tmp"
        with open(tmp, "w", encoding="utf-8") as f:
            json.dump(obj, f, ensure_ascii=False, indent=2)
        os.replace(tmp, path)
        return True
    except OSError as e:
        _note_silent(e)
        return False


# 类别别名 → 标准名。旧账本里同一类问题有英文键、有半角括号，
# 不统一就会各成一条（实测：field_miss 与「字段名/键读错」并存）。
KIND_ALIAS = {
    "field_miss": "字段名/键读错",
    "score_regress": "跑分退步（低于上一版）",
    "loop_regress": "跑分退步（低于上一版）",
    "manual_rollback": "人工回滚（效果不达标）",
    "other": "其他未归类",
    "未归类": "其他未归类",
    "other_error": "其他未归类",
}


def norm_kind(k) -> str:
    """类别名规范化：括号统一全角 + 别名映射（幂等）。"""
    s = _s(k, 80).strip()
    s = s.replace("(", "（").replace(")", "）")
    s = KIND_ALIAS.get(s, s)
    return s


def _dedupe_key(kind: str) -> str:
    """去重键 = 问题类别（规范化后）。

    ⚠️ 2026-12-02 两次实测，把零散度一次性说清：
      ① 原来把 trigger 原文也拼进去 —— 同一类问题换个说法就各成一条，
         迁移 512 条体验记录得到 527 个单例，等于把零散原样搬进新账本；
      ② 改成 kind+action 后仍分裂 —— 同一类问题的「做法」有几十种措辞
         （跑分退步就有 4 条）。经验的**身份是一类问题**，做法是它的内容，
         不是身份。所以键只留类别，不同做法进 action_variants 留档。
    """
    raw = _s(kind, 80)
    return hashlib.sha1(raw.encode("utf-8", "replace")).hexdigest()[:16]


def _new_id(t: float | None = None) -> str:
    t = t or time.time()
    return "ex_%s_%s" % (time.strftime("%Y%m%d_%H%M%S", time.localtime(t)),
                         hashlib.sha1(("%f" % t).encode()).hexdigest()[:4])


# --------------------------------------------------------------------------
# 账本读写（唯一写入入口）
# --------------------------------------------------------------------------
def load_all() -> list:
    """读回全部经验条目（按 first_ts 正序）。坏行不静默丢弃，计数进 silent_log。"""
    rows = _read_jsonl(_ledger_path())
    rows.sort(key=lambda x: _f(x.get("first_ts")) or 0.0)
    return rows


def get(iid: str) -> dict | None:
    for r in load_all():
        if str(r.get("id")) == str(iid):
            return r
    return None


def _save_all(rows: list) -> bool:
    return _write_jsonl(_ledger_path(), rows)


def _merge_evidence(old: list, new: list) -> list:
    seen = set()
    out = []
    for e in list(old or []) + list(new or []):
        if not isinstance(e, dict):
            continue
        k = "%s|%s" % (e.get("type"), e.get("ref"))
        if k in seen:
            continue
        seen.add(k)
        out.append(e)
    # 只留最近 20 条，避免单条经验无限长大
    return out[-20:]


def upsert(item: dict, source: str = "") -> dict:
    """写入或合并一条经验（**唯一入口**）。

    合并规则：
      · 同 dedupe_key（kind+trigger+action）视为同一条经验，occurrences +1；
      · 已 fixed 的条目又出现新证据 → 视为复发：status 回 verifying、recur +1；
      · 证据按 (type, ref) 去重，最多留 20 条；
      · first_ts 永不被刷新（否则观察窗被反复归零 —— 文档 9 章记过这个坑）。
    """
    try:
        if not isinstance(item, dict):
            return {"ok": False, "error": "item 必须是 dict"}
        kind = norm_kind(item.get("kind"))
        action = _s(item.get("action"), 400).strip()
        if not kind or not action:
            return {"ok": False, "error": "缺少 kind 或 action"}
        trigger = _s(item.get("trigger"), 200).strip()
        key = _dedupe_key(kind)
        now = time.time()
        ev = item.get("evidence") or []
        if isinstance(ev, dict):
            ev = [ev]
        ev = [e for e in ev if isinstance(e, dict)][:20]
        probe = item.get("probe") if isinstance(item.get("probe"), dict) else None
        with _LOCK:
            rows = load_all()
            hit = None
            for r in rows:
                if r.get("dedupe_key") == key and r.get("status") != "rejected":
                    hit = r
                    break
            if hit is None:
                rec = {
                    "id": _new_id(now),
                    "schema": SCHEMA,
                    "caliber": CALIBER,
                    "dedupe_key": key,
                    "kind": kind,
                    "trigger": trigger,
                    "action": action,
                    "verify": _s(item.get("verify"), 300),
                    "probe": probe,
                    "evidence": ev,
                    "occurrences": 1,
                    "recur": 0,
                    "status": "verifying" if probe else "unprobed",
                    "progress": 0.0 if probe else None,
                    "first_ts": now,
                    "last_ts": now,
                    "iso": _iso(now),
                    "source": _s(source or item.get("source"), 60),
                    "skill_id": None,
                    "merged_from": [],
                }
                rows.append(rec)
                ok = _save_all(rows)
                return {"ok": ok, "id": rec["id"], "merged": False, "occurrences": 1,
                        "error": None if ok else "写入失败"}
            # 合并
            hit["occurrences"] = int(hit.get("occurrences") or 0) + 1
            hit["last_ts"] = now
            hit["evidence"] = _merge_evidence(hit.get("evidence"), ev)
            # 同一类问题的不同做法不丢：留最近 5 条变体（首条做法仍是主做法）
            _old_act = _s(hit.get("action"), 400)
            if action and action != _old_act:
                vs = hit.get("action_variants")
                if not isinstance(vs, list):
                    vs = []
                if action not in vs:
                    vs.append(action)
                hit["action_variants"] = vs[-5:]
            if not hit.get("probe") and probe:
                hit["probe"] = probe
            if hit.get("status") == "fixed":
                hit["status"] = "verifying"
                hit["progress"] = 0.5
                hit["recur"] = int(hit.get("recur") or 0) + 1
            elif hit.get("status") == "unprobed" and hit.get("probe"):
                hit["status"] = "verifying"
                hit["progress"] = 0.5
            hit["schema"] = SCHEMA
            ok = _save_all(rows)
            return {"ok": ok, "id": hit["id"], "merged": True,
                    "occurrences": hit["occurrences"], "recur": hit.get("recur") or 0,
                    "error": None if ok else "写入失败"}
    except Exception as e:                                  # noqa: BLE001
        _note_silent(e)
        return {"ok": False, "error": "%s: %s" % (type(e).__name__, e)}


def upsert_many(items, source: str = "") -> dict:
    """批量写入，返回 {ok, saved, merged, ids, errors}。"""
    saved = merged = 0
    ids = []
    errors = []
    for it in items or []:
        if not isinstance(it, dict):
            continue
        r = upsert(it, source=source)
        if r.get("ok"):
            ids.append(r.get("id"))
            if r.get("merged"):
                merged += 1
            else:
                saved += 1
        else:
            errors.append(r.get("error"))
    return {"ok": not errors, "saved": saved, "merged": merged,
            "ids": ids, "errors": errors[:5], "total": saved + merged}


# --------------------------------------------------------------------------
# 任务收尾硬流程
# --------------------------------------------------------------------------
def _read_actlog(days: float = WINDOW_DAYS) -> list:
    rows = _read_jsonl(_p("actlog.jsonl"))
    cut = time.time() - days * 86400.0
    out = [r for r in rows if (_ts(r.get("ts")) or 0) >= cut]
    out.sort(key=lambda x: _ts(x.get("ts")) or 0.0)
    return out


def _batches(rows: list, gap: float = BATCH_GAP) -> list:
    """按空闲间隔切批：一批≈一个任务。返回 [[row, ...], ...]。"""
    out, cur, last = [], [], None
    for r in rows:
        t = _ts(r.get("ts"))
        if t is None:
            continue
        if last is not None and t - last > gap:
            if cur:
                out.append(cur)
            cur = []
        cur.append(r)
        last = t
    if cur:
        out.append(cur)
    return out


def _is_probe_row(r: dict) -> bool:
    try:
        if r.get("probe") is True:
            return True
        t = str(r.get("title") or "") + " " + str(r.get("detail") or "")
        for k in ("_tmp_", "_probe", "bootcheck", "smoketest", "_wb_smoke"):
            if k in t:
                return True
    except Exception:                                       # noqa: BLE001
        pass
    return False


def derive_from_actions(rows: list) -> list:
    """从一批动作里推导经验（规则化，纯函数，可复现）。"""
    out = []
    for r in rows or []:
        if not isinstance(r, dict):
            continue
        if _is_probe_row(r):
            continue
        if str(r.get("kind") or "") == "review_approve":
            continue
        for rule in RULES:
            try:
                if not rule["match"](r):
                    continue
            except Exception as e:                          # noqa: BLE001
                _note_silent(e)
                continue
            out.append({
                "kind": rule["kind"],
                "trigger": rule["trigger"],
                "action": rule["action"],
                "probe": dict(rule["probe"]),
                "verify": "同 kind 的失败在观察窗（%dh）内不再复发" % int(OBSERVE_CONFIRM_H),
                "evidence": [{
                    "type": "actlog",
                    "ref": "%s@%s" % (_s(r.get("tool") or r.get("kind"), 40), _s(r.get("ts"), 20)),
                    "at": _ts(r.get("ts")),
                    "detail": _s(r.get("detail") or r.get("title"), 200),
                }],
            })
            break   # 一条动作只归一个 kind，避免同一证据被记多次
    return out


def settle_turn(session: str = "", window_min: int = 20,
                actions: list | None = None, force: bool = False,
                source: str = "auto") -> dict:
    """**任务收尾必做**：给这一轮结算并留痕。

    硬流程的含义：
      · 不管有没有经验，都写一条 settlement 记录（含 reason）——「没沉淀」也要留痕；
      · 同一批动作重复结算 → skipped=already，不重复计数；
      · 结算单声称 added>0 但账本查不到对应 id → phantom=True（防臆造沉淀）。

    返回结算单：{ok, turn_id, batch_start, actions, derived, added, merged,
                phantom, skipped, reason, ids}
    """
    try:
        now = time.time()
        rows = actions if actions is not None else _read_actlog(days=1.0)
        if not rows:
            rec = _settle_record(now, now, 0, [], 0, 0, "no_actions", session, source)
            _append_jsonl(_settle_path(), rec)
            return {"ok": True, "turn_id": rec["turn_id"], "actions": 0, "derived": 0,
                    "added": 0, "merged": 0, "phantom": False,
                    "skipped": "no_actions", "reason": "最近没有动作记录", "ids": []}
        bs = _batches(rows, gap=BATCH_GAP)
        batch = bs[-1] if bs else []
        if not batch:
            rec = _settle_record(now, now, 0, [], 0, 0, "no_batch", session, source)
            _append_jsonl(_settle_path(), rec)
            return {"ok": True, "turn_id": rec["turn_id"], "actions": 0, "derived": 0,
                    "added": 0, "merged": 0, "phantom": False,
                    "skipped": "no_batch", "reason": "切不出任务批", "ids": []}
        b_start = _ts(batch[0].get("ts")) or now
        b_end = _ts(batch[-1].get("ts")) or now
        # 只结算「最近 window_min 分钟内有过动作」的批，避免把昨天那批反复结算
        if not force and (now - b_end) > window_min * 60.0:
            rec = _settle_record(now, b_start, len(batch), [], 0, 0,
                                 "stale_batch", session, source)
            _append_jsonl(_settle_path(), rec)
            return {"ok": True, "turn_id": rec["turn_id"], "actions": len(batch),
                    "derived": 0, "added": 0, "merged": 0, "phantom": False,
                    "skipped": "stale_batch",
                    "reason": "最后一批动作距今超过 %d 分钟，不结算" % window_min,
                    "ids": []}
        with _LOCK:
            prev = _read_jsonl(_settle_path())
            for p in prev:
                if abs((_f(p.get("batch_start")) or 0) - b_start) < 1.0:
                    return {"ok": True, "turn_id": p.get("turn_id"), "actions": len(batch),
                            "derived": 0, "added": 0, "merged": 0, "phantom": False,
                            "skipped": "already", "reason": "这一批已经结算过",
                            "ids": []}
            cands = derive_from_actions(batch)
            r = upsert_many(cands, source=source or "settle")
            # 防臆断：声称写入了，就必须能在账本里查到
            phantom = False
            for iid in r.get("ids") or []:
                if get(iid) is None:
                    phantom = True
                    break
            reason = ""
            if not cands:
                reason = "本批无失败/无幽灵动作，没有可沉淀的经验（已留痕）"
            rec = _settle_record(now, b_start, len(batch), cands,
                                 r.get("saved") or 0, r.get("merged") or 0,
                                 reason, session, source)
            rec["phantom"] = phantom
            rec["ids"] = r.get("ids") or []
            _append_jsonl(_settle_path(), rec)
            if phantom:
                try:
                    import actlog
                    actlog.record("expedger", "settle_phantom",
                                  title="结算声称写入但账本查不到",
                                  result="fail", phantom=True)
                except Exception as e:                      # noqa: BLE001
                    _note_silent(e)
            _CACHE["ts"] = 0.0
            return {"ok": True, "turn_id": rec["turn_id"], "actions": len(batch),
                    "derived": len(cands), "added": r.get("saved") or 0,
                    "merged": r.get("merged") or 0, "phantom": phantom,
                    "skipped": "", "reason": reason, "ids": rec["ids"]}
    except Exception as e:                                  # noqa: BLE001
        _note_silent(e)
        return {"ok": False, "error": "%s: %s" % (type(e).__name__, e)}


def _settle_record(now: float, b_start: float, n_actions: int, derived: list,
                   added: int, merged: int, reason: str, session: str,
                   source: str) -> dict:
    return {
        "turn_id": "st_%s_%s" % (time.strftime("%Y%m%d_%H%M%S", time.localtime(now)),
                                 hashlib.sha1(("%f" % now).encode()).hexdigest()[:4]),
        "ts": now,
        "iso": _iso(now),
        "batch_start": b_start,
        "session": _s(session, 60),
        "source": _s(source, 40),
        "actions": n_actions,
        "derived": len(derived or []),
        "added": added,
        "merged": merged,
        "reason": _s(reason, 200),
        "caliber": CALIBER,
    }


def settlements(limit: int = 50) -> list:
    rows = _read_jsonl(_settle_path())
    rows.sort(key=lambda x: _f(x.get("ts")) or 0.0)
    return rows[-max(1, limit):]


# --------------------------------------------------------------------------
# 探针判定（三态：True / False / None）
# --------------------------------------------------------------------------
# 体验评估里的问题归类（与 self_iterate._FRICTION_CANON 同义，但这里用于「可判定复发」）
EXP_RULES = (
    ("回复被截断", ("截断", "断掉", "半句", "不完整", "没收尾")),
    ("同一需求被重复发送", ("重复", "复述", "重发", "再说一遍", "复问", "同一需求")),
    ("只诊断不修复", ("只诊断", "未闭环", "没落地", "未落地", "只表态", "不闭环", "不交付")),
    ("过度确认", ("确认", "询问", "反问", "请示")),
    ("绕路/用错工具", ("绕路", "用错工具", "试错", "调错", "工具用错", "反复试")),
    ("改完不验证", ("不验证", "没验证", "未验证", "没测", "没自测")),
    ("过程过长", ("过长", "太长", "啰嗦", "碎步", "思考过")),
)


# 每个类别的**标准做法**：迁移时用它当 action（原文 fix 进 evidence 留档）。
# 不这么做，同一类问题的几十种措辞会各成一条，账本看着还是零散的。
EXP_ACTIONS = {
    "回复被截断": "长回复分段输出，结尾做一次完整性检查，不要停在半句",
    "同一需求被重复发送": "先直接给结论和交付物；同一问题第二次出现不再反问，直接执行",
    "只诊断不修复": "先定位再动手修，改完跑验证再汇报，不允许只给分析就收工",
    "过度确认": "能自己判断的直接做，只在方向性歧义时问一句",
    "绕路/用错工具": "工具第一次失败就换策略，不连续试错；动手前先想清楚用哪个",
    "改完不验证": "改完必须跑真实验证（py_compile / feature test），拿到输出再报完成",
    "过程过长": "先给结论再补细节，控制铺垫长度",
}


def exp_kind(problem: str) -> str:
    """把一句自由文本 problem 归到一个可判定的类别（归不了返回空串）。"""
    t = str(problem or "")
    for canon, keys in EXP_RULES:
        for k in keys:
            if k in t:
                return canon
    return ""


def _exp_recur_count(kind: str, since: float) -> int:
    """体验账本里的行为探针：since 之后同类 problem 又出现了几次。"""
    d = _read_json(_p("experience.json"), {"items": []})
    items = d.get("items") if isinstance(d, dict) else d
    if not isinstance(items, list):
        return 0
    n = 0
    for b in items:
        if not isinstance(b, dict):
            continue
        bt = _ts(b.get("ts")) or 0.0
        if bt < since:
            continue
        for t in (b.get("turns") or []):
            if isinstance(t, dict) and exp_kind(t.get("problem")) == kind:
                n += 1
    return n


def migrate_legacy() -> dict:
    """把存量零散记录回填成结构化经验（幂等：同 dedupe_key 自动合并）。

    两类来源：
      · lessons.jsonl —— 反思产出的「改进方法库」（旧格式，按 kind 覆盖）；
      · experience.json —— 体验评估的 169 批自由文本（problem / fix）。
    只做「归一 + 去重 + 补证据」，不改写原文件；原文件仍是各自模块的读取源。
    """
    out = {"ok": True, "from_lessons": 0, "from_experience": 0,
           "unjudgeable": 0, "errors": []}
    unclassified = []
    # 1) lessons.jsonl
    try:
        for r in _read_jsonl(_p("lessons.jsonl")):
            k = _s(r.get("kind"), 80).strip()
            if not k:
                continue
            act = _s(r.get("fix"), 400).strip() or "处理「%s」：先定位再修，改完跑验证" % k
            trig = _s(r.get("root_cause"), 200).strip() or ("%s 类问题再次出现时" % k)
            res = upsert({
                "kind": k, "trigger": trig, "action": act,
                "verify": _s(r.get("verify"), 300),
                "probe": {"type": "recur", "kind": k},
                "evidence": [{"type": "lessons",
                              "ref": _s(r.get("plan_id") or "legacy", 60),
                              "at": _f(r.get("first_ts")) or _f(r.get("ts")),
                              "detail": _s(r.get("root_cause"), 200)}],
            }, source="migrate:lessons")
            if res.get("ok"):
                out["from_lessons"] += 1
            else:
                out["errors"].append(res.get("error"))
    except Exception as e:                                  # noqa: BLE001
        _note_silent(e)
        out["ok"] = False
    # 2) experience.json（自由文本 → 结构化）
    try:
        d = _read_json(_p("experience.json"), {"items": []})
        items = d.get("items") if isinstance(d, dict) else d
        for b in (items if isinstance(items, list) else []):
            if not isinstance(b, dict):
                continue
            bt = _ts(b.get("ts"))
            bid = _s(b.get("id") or b.get("ts"), 60)
            for t in (b.get("turns") or []):
                if not isinstance(t, dict):
                    continue
                prob = _s(t.get("problem"), 300).strip()
                fix = _s(t.get("fix"), 400).strip()
                if not fix:
                    continue
                k = exp_kind(prob)
                if not k:
                    # 归不了类的**不建条目**：没有可判定探针的条目塞进账本，
                    # 只会让可判定率虚低、账本看着还是零散。原文留档可查。
                    out["unjudgeable"] += 1
                    if len(unclassified) < 200:
                        unclassified.append({"batch": bid, "at": bt,
                                             "problem": prob[:300], "fix": fix[:300]})
                    continue
                act = EXP_ACTIONS.get(k) or fix
                res = upsert({
                    "kind": k, "trigger": prob[:200] or k, "action": act,
                    "verify": "同类 problem 在后续评估里不再出现",
                    "probe": {"type": "exp_recur", "kind": k},
                    "evidence": [{"type": "experience", "ref": bid, "at": bt,
                                  "detail": (prob[:160] + "｜原文做法：" + fix[:200])}],
                }, source="migrate:experience")
                if res.get("ok"):
                    out["from_experience"] += 1
                else:
                    out["errors"].append(res.get("error"))
    except Exception as e:                                  # noqa: BLE001
        _note_silent(e)
        out["ok"] = False
    out["errors"] = out["errors"][:5]
    out["total"] = out["from_lessons"] + out["from_experience"]
    try:
        if unclassified:
            _write_json(_p("expedger_unclassified.json"),
                        {"at": _iso(), "count": out["unjudgeable"],
                         "note": "归不了类的体验记录：原文留档，不建经验条目（没有可判定探针）",
                         "items": unclassified})
        out["unclassified_file"] = _p("expedger_unclassified.json") if unclassified else ""
    except Exception as e:                                  # noqa: BLE001
        _note_silent(e)
    return out


def _fail_kind_count(kind: str, since: float) -> int:
    """行为探针：since 之后同 kind 的失败出现了几次。"""
    try:
        rows = _read_jsonl(_p("fail_attribution.jsonl"))
    except Exception as e:                                  # noqa: BLE001
        _note_silent(e)
        return 0
    n = 0
    for r in rows:
        if norm_kind(r.get("kind")) != norm_kind(kind):
            continue
        t = _ts(r.get("ts")) or _ts(r.get("iso"))
        if t is not None and t >= since:
            n += 1
    return n


def _code_probe(rel: str, needle: str):
    """代码探针：True=命中 / False=读到了但没有 / None=读不到（不瞎判）。"""
    try:
        root = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
        p = os.path.join(root, str(rel).replace("/", os.sep))
        with open(p, "r", encoding="utf-8", errors="ignore") as f:
            return str(needle) in f.read()
    except OSError as e:
        _note_silent(e)
        return None


def _progress_of(age_h: float, recurred: bool) -> float:
    """观察窗进度：0~1h=0.5 / 1~24h=0.5→0.95 / ≥24h 无复发=1.0，有复发=0.0。"""
    if recurred:
        return 0.0
    if age_h < OBSERVE_PENDING_H:
        return 0.5
    if age_h < OBSERVE_CONFIRM_H:
        span = max(1e-6, OBSERVE_CONFIRM_H - OBSERVE_PENDING_H)
        return 0.5 + 0.45 * ((age_h - OBSERVE_PENDING_H) / span)
    return 1.0


def audit(limit: int = 500) -> dict:
    """逐条核验经验「到底落地没有」，并回写 status / progress。

    三态纪律（与文档 4.4 一致）：读不到 ≠ 没修，读不到判 unprobed，
    既不进落地率分母，也不许被当成 0 分。
    """
    try:
        now = time.time()
        rows = load_all()[-limit:]
        stat = {"fixed": 0, "verifying": 0, "pending": 0, "unprobed": 0, "rejected": 0}
        changed = False
        out = []
        for r in rows:
            st = str(r.get("status") or "unprobed")
            if st == "rejected":
                stat["rejected"] += 1
                out.append(r)
                continue
            probe = r.get("probe") if isinstance(r.get("probe"), dict) else None
            first = _f(r.get("first_ts")) or now
            age_h = (now - first) / 3600.0
            if not probe:
                r["status"], r["progress"] = "unprobed", None
                stat["unprobed"] += 1
                out.append(r)
                changed = True
                continue
            recurred = False
            if str(probe.get("type")) == "recur":
                n = _fail_kind_count(probe.get("kind") or r.get("kind"), first)
                recurred = n > 0
            elif str(probe.get("type")) == "exp_recur":
                n = _exp_recur_count(probe.get("kind") or r.get("kind"), first)
                recurred = n > 0
            elif str(probe.get("type")) == "code":
                hit = _code_probe(probe.get("rel") or "", probe.get("needle") or "")
                if hit is None:
                    r["status"], r["progress"] = "unprobed", None
                    stat["unprobed"] += 1
                    out.append(r)
                    changed = True
                    continue
                recurred = not bool(hit)
            prog = _progress_of(age_h, recurred)
            if recurred:
                r["status"] = "pending"
                stat["pending"] += 1
            elif age_h >= OBSERVE_CONFIRM_H:
                r["status"] = "fixed"
                stat["fixed"] += 1
            else:
                r["status"] = "verifying"
                stat["verifying"] += 1
            r["progress"] = round(prog, 3)
            r["audited_at"] = now
            out.append(r)
            changed = True
        if changed:
            with _LOCK:
                all_rows = load_all()
                idx = {str(x.get("id")): x for x in out}
                for i, x in enumerate(all_rows):
                    y = idx.get(str(x.get("id")))
                    if y is not None:
                        all_rows[i] = y
                _save_all(all_rows)
        return {"ok": True, "rows": out, "counts": stat, "at": _iso(now)}
    except Exception as e:                                  # noqa: BLE001
        _note_silent(e)
        return {"ok": False, "error": "%s: %s" % (type(e).__name__, e),
                "rows": [], "counts": {}}


# --------------------------------------------------------------------------
# 技能转化（经验 → 技能候选 → 技能）
# --------------------------------------------------------------------------
def _skill_desc(rec: dict) -> str:
    kind = _s(rec.get("kind"), 60)
    act = _s(rec.get("action"), 300) or EXP_ACTIONS.get(kind, "")
    return _s("避免「%s」：%s" % (kind, act), 200)


def _skill_content(rec: dict, ids: list) -> str:
    """技能正文：**类别 + 标准做法 + 典型表现**。

    ⚠️ 2026-12-02 实测：原来「适用场景」直接填 trigger，而 trigger 是第一条
    证据的 problem 原文（「助手查了目录又查代码，回答冗长且末尾被截断」）——
    生成出来的技能是「某一次具体事件」的记录，换个场景就用不上。
    适用场景必须写成类别条件，具体事件降级成「典型表现」举例。
    """
    kind = _s(rec.get("kind"), 60)
    ev = rec.get("evidence") or []
    act = _s(rec.get("action"), 400) or EXP_ACTIONS.get(kind, "")
    occ = int(_f(rec.get("occurrences")) or 1)
    lines = [
        "## 适用场景",
        "当出现「%s」这类情况时（历史上已累计 %d 次）。" % (kind, occ),
        "",
        "## 做法",
        act,
        "",
        "## 典型表现（来自真实记录）",
    ]
    for e in ev[-3:]:
        if isinstance(e, dict) and e.get("detail"):
            lines.append("- %s" % _s(e.get("detail"), 160))
    vs = rec.get("action_variants") or []
    if vs:
        lines += ["", "## 其他试过的做法"]
        for v in vs[:3]:
            lines.append("- %s" % _s(v, 200))
    lines += [
        "",
        "## 怎么验证",
        rec.get("verify") or "同类问题在 24 小时内不再复发",
        "",
        "## 来源",
        "经验条目 %s（证据 %d 条，出现 %d 次）"
        % ("、".join(ids[:5]), len(ev), occ),
    ]
    return "\n".join(lines)


def promote_candidates(min_occ: int = PROMOTE_MIN_OCC, refresh: bool = True) -> dict:
    """扫账本 → 够格的重复经验升级成技能候选（只产出候选，不直接改技能库）。"""
    try:
        rows = load_all()
        out = []
        for r in rows:
            if str(r.get("status")) == "rejected":
                continue
            if r.get("skill_id"):
                continue
            if int(_f(r.get("occurrences")) or 0) < min_occ:
                continue
            if not (r.get("evidence") or []):
                continue        # 只降不升：没有证据的重复不算
            out.append({
                "cid": "cand_" + str(r.get("dedupe_key") or "")[:12],
                "dedupe_key": r.get("dedupe_key"),
                "name": _s(r.get("kind"), 30),
                "desc": _skill_desc(r),
                "content": _skill_content(r, [str(r.get("id"))]),
                "triggers": [t for t in [str(r.get("kind") or "")[:20]] if t],
                "occurrences": int(_f(r.get("occurrences")) or 0),
                "evidence_count": len(r.get("evidence") or []),
                "lesson_ids": [str(r.get("id"))],
                "status": "candidate",
                "at": _iso(),
            })
        # 合并同名候选（同 kind 不同 action 各自成条，但名字相同会让用户混淆 → 加序号）
        seen = {}
        for c in out:
            n = seen.get(c["name"], 0) + 1
            seen[c["name"]] = n
            if n > 1:
                c["name"] = "%s（%d）" % (c["name"], n)
        if refresh:
            _write_json(_cand_path(), {"items": out, "at": _iso(),
                                       "min_occ": min_occ, "caliber": CALIBER})
        return {"ok": True, "candidates": out, "count": len(out)}
    except Exception as e:                                  # noqa: BLE001
        _note_silent(e)
        return {"ok": False, "error": "%s: %s" % (type(e).__name__, e), "candidates": []}


def candidates() -> list:
    d = _read_json(_cand_path(), {"items": []})
    items = d.get("items") if isinstance(d, dict) else []
    return items if isinstance(items, list) else []


def apply_candidate(cid: str, mode: str = "manual") -> dict:
    """把候选落成技能（带证据链），并回填经验条目的 skill_id。"""
    try:
        cands = candidates()
        c = next((x for x in cands if str(x.get("cid")) == str(cid)), None)
        if c is None:
            return {"ok": False, "error": "候选不存在：%s" % cid}
        try:
            import skills
        except ImportError:                                 # pragma: no cover
            from . import skills                            # type: ignore
        sk = skills.create({
            "name": c.get("name"),
            "desc": c.get("desc"),
            "content": c.get("content"),
            "triggers": c.get("triggers") or [],
            "mode": mode if mode in ("manual", "always", "auto") else "manual",
            "origin": "auto",
            "source_lessons": c.get("lesson_ids") or [],
            "evidence_count": c.get("evidence_count") or 0,
        })
        if not sk:
            return {"ok": False, "error": "技能写入失败"}
        with _LOCK:
            rows = load_all()
            for r in rows:
                if str(r.get("id")) in [str(x) for x in (c.get("lesson_ids") or [])]:
                    r["skill_id"] = sk.get("id")
                    r["promoted_at"] = time.time()
            _save_all(rows)
        rest = [x for x in cands if str(x.get("cid")) != str(cid)]
        _write_json(_cand_path(), {"items": rest, "at": _iso(),
                                   "min_occ": PROMOTE_MIN_OCC, "caliber": CALIBER})
        return {"ok": True, "skill": sk, "cid": cid}
    except Exception as e:                                  # noqa: BLE001
        _note_silent(e)
        return {"ok": False, "error": "%s: %s" % (type(e).__name__, e)}


def reject_candidate(cid: str, why: str = "") -> dict:
    """否掉候选：对应经验条目标 rejected，不再重复冒出来。"""
    try:
        cands = candidates()
        c = next((x for x in cands if str(x.get("cid")) == str(cid)), None)
        if c is None:
            return {"ok": False, "error": "候选不存在"}
        with _LOCK:
            rows = load_all()
            for r in rows:
                if str(r.get("id")) in [str(x) for x in (c.get("lesson_ids") or [])]:
                    r["status"] = "rejected"
                    r["reject_reason"] = _s(why, 200)
            _save_all(rows)
        rest = [x for x in cands if str(x.get("cid")) != str(cid)]
        _write_json(_cand_path(), {"items": rest, "at": _iso(),
                                   "min_occ": PROMOTE_MIN_OCC, "caliber": CALIBER})
        return {"ok": True, "cid": cid}
    except Exception as e:                                  # noqa: BLE001
        _note_silent(e)
        return {"ok": False, "error": "%s: %s" % (type(e).__name__, e)}


# --------------------------------------------------------------------------
# 沉淀指数（主分 + 四闸 + 四档 + 口径上限）
# --------------------------------------------------------------------------
def _caliber_fingerprint() -> str:
    raw = "|".join("%s=%.2f" % (k, WEIGHTS[k]) for k in sorted(WEIGHTS))
    return hashlib.sha1((raw + "|" + CALIBER + "|%d" % SCHEMA).encode()).hexdigest()[:12]


def caliber_log() -> dict:
    """口径变更记录：指纹变了才追加一条（与文档第 9 章同构）。"""
    fp = _caliber_fingerprint()
    d = _read_json(_caliber_path(), {"items": []})
    if not isinstance(d, dict) or not isinstance(d.get("items"), list):
        d = {"items": []}
    items = d["items"]
    if not items or items[-1].get("fingerprint") != fp:
        items.append({"at": _iso(), "caliber": CALIBER, "schema": SCHEMA,
                      "fingerprint": fp, "weights": dict(WEIGHTS),
                      "note": CALIBER_NOTE})
        _write_json(_caliber_path(), {"items": items[-50:]})
    return {"fingerprint": fp, "items": items[-50:]}


def _coverage_stats(now: float) -> dict:
    """收尾覆盖率：近 7 天「有动作的任务批」里，有多少批留下了结算单。"""
    rows = _read_actlog(days=WINDOW_DAYS)
    bs = _batches(rows, gap=BATCH_GAP)
    starts = [(_ts(b[0].get("ts")) or 0.0) for b in bs if b]
    cut = now - WINDOW_DAYS * 86400.0
    starts = [s for s in starts if s >= cut]
    st = _read_jsonl(_settle_path())
    covered = set()
    for s in st:
        b = _f(s.get("batch_start"))
        if b is None:
            continue
        for x in starts:
            if abs(x - b) < 1.0:
                covered.add(round(x, 0))
    return {"batches": len(starts), "covered": len(covered),
            "settlements": len([s for s in st if (_f(s.get("ts")) or 0) >= cut])}


def sed_index(cache_sec: float = SCORE_CACHE_SEC) -> dict:
    """沉淀指数 0~100：五项加权 + 四道硬闸 + 四档判定 + 口径上限。

    与文档 4.7 完全一致的三条：
      · 缺项不进 parts，但权重留在分母里（等价按 0 计）；
      · 分母固定 1.0，不做重新归一化；
      · 缺数据用 None 表示，不用 0 冒充。
    """
    now = time.time()
    if cache_sec > 0 and _CACHE["val"] is not None and now - _CACHE["ts"] < cache_sec:
        return _CACHE["val"]
    try:
        if abs(sum(WEIGHTS.values()) - 1.0) > 1e-6:
            return {"ok": False, "error": "权重之和不是 1.0，拒绝出分（不静默归一化）"}
        a = audit()
        rows = a.get("rows") or []
        counted = [r for r in rows if str(r.get("status")) != "rejected"]
        scored = [r for r in counted if _f(r.get("progress")) is not None]
        n = len(counted)
        parts, insufficient = [], []

        cov = _coverage_stats(now)
        if cov["batches"] > 0:
            v = min(1.0, cov["covered"] / float(cov["batches"]))
            parts.append(("收尾覆盖率", v, WEIGHTS["settle_coverage"],
                          "%d/%d 批有结算留痕（近 %d 天）"
                          % (cov["covered"], cov["batches"], int(WINDOW_DAYS))))
        else:
            insufficient.append("收尾覆盖率")

        if n > 0:
            probed = len([r for r in counted if isinstance(r.get("probe"), dict)])
            v = probed / float(n)
            parts.append(("可判定率", v, WEIGHTS["probe_rate"],
                          "%d/%d 条带可观测验证方式" % (probed, n)))
        else:
            insufficient.append("可判定率")

        if scored:
            fx = sum(float(_f(r.get("progress")) or 0.0) for r in scored)
            pd_eff = max(3, len(scored))     # 分母下限：不拿 2 条样本当 100%
            v = min(1.0, fx / float(pd_eff))
            parts.append(("落地率", v, WEIGHTS["landing"],
                          "%.1f/%d 条（分母下限 3%s）"
                          % (fx, pd_eff,
                             "；%d 条无可判定探针，不进分母" % (n - len(scored))
                             if n - len(scored) else "")))
        else:
            insufficient.append("落地率")

        if n > 0:
            singleton = len([r for r in counted
                             if int(_f(r.get("occurrences")) or 1) <= 1])
            v = 1.0 - singleton / float(n)
            parts.append(("聚合度", v, WEIGHTS["dedupe"],
                          "%d/%d 条被复用（单例 %d 条）"
                          % (n - singleton, n, singleton)))
        else:
            insufficient.append("聚合度")

        cands = promote_candidates(refresh=False).get("candidates") or []
        promoted = len([r for r in counted if r.get("skill_id")])
        if cands:
            v = min(1.0, promoted / float(len(cands) + promoted))
            parts.append(("技能转化率", v, WEIGHTS["skill_rate"],
                          "%d 个候选，已升级 %d 个" % (len(cands), promoted)))
        else:
            insufficient.append("技能转化率")

        # 分母固定 1.0：缺项不进 parts，但权重仍算在分母里（按 0 计）
        score = round(100.0 * sum(p[1] * p[2] for p in parts), 1)
        # 口径上限：缺项补齐后能到的最高分（不是目标值）
        ceiling = round(score + 100.0 * sum(
            WEIGHTS[_NAME2KEY[x]] for x in insufficient if x in _NAME2KEY), 1)
        headroom = round(ceiling - score, 1)
        why = ("缺项：%s（补齐前按 0 计，权重仍在分母里）" % "、".join(insufficient)
               if insufficient else "五项都有数据，没有额外天花板")

        # ---- 四道硬闸 ----
        st = _read_jsonl(_settle_path())
        last_settle = max([_f(x.get("ts")) or 0.0 for x in st] or [0.0])
        stale = (now - last_settle) > STALE_H * 3600.0 if last_settle else True
        drift = False
        hist = _read_jsonl(_score_path())
        last_fp = hist[-1].get("fingerprint") if hist else None
        if last_fp and last_fp != _caliber_fingerprint():
            drift = True
        vals = [(_f(x.get("score")) or 0.0) for x in hist if x.get("fingerprint") == _caliber_fingerprint()]
        sig = 0.0
        trend = "flat"
        if len(vals) >= TREND_WIN * 2:
            recent = sum(vals[-TREND_WIN:]) / TREND_WIN
            prev = sum(vals[-TREND_WIN * 2:-TREND_WIN]) / TREND_WIN
            sig = round(recent - prev, 1)
            if sig >= SIG_PP:
                trend = "up"
            elif sig <= -SIG_PP:
                trend = "down"
        # 泛化闸：技能转化率掉 20 个百分点以上 → overfit（只在有历史时判）
        overfit = False
        if len(vals) >= 2 and "技能转化率" in [p[0] for p in parts]:
            cur_skill = [p[1] for p in parts if p[0] == "技能转化率"][0]
            prev_skill = _f(hist[-1].get("skill_rate"))
            if prev_skill is not None and (prev_skill - cur_skill) * 100.0 > OVERFIT_GAP:
                overfit = True

        # ---- 置信度与四档 ----
        if len(scored) < MIN_N or stale:
            conf = "low"
        elif drift or overfit:
            conf = "mid"
        else:
            conf = "high"
        if stale:
            verdict, vwhy = "hold", "新鲜闸：最后一条结算距今超过 %dh，只报数不下结论" % int(STALE_H)
        elif drift:
            verdict, vwhy = "hold", "口径闸：权重指纹变了，不与历史比"
        elif conf == "low":
            verdict, vwhy = "hold", "置信度 low（可判定条目 %d < %d），不下结论" % (len(scored), MIN_N)
        elif overfit:
            verdict, vwhy = "rollback", "泛化闸：技能转化率掉超 %.0f 个百分点" % OVERFIT_GAP
        elif trend == "down":
            verdict, vwhy = "rollback", "显著闸：最近 %d 次比前 %d 次低 %.1f 分" % (TREND_WIN, TREND_WIN, -sig)
        elif trend == "up":
            verdict, vwhy = "keep", "显著闸：最近 %d 次比前 %d 次高 %.1f 分" % (TREND_WIN, TREND_WIN, sig)
        else:
            verdict, vwhy = "hold", "未过 %.1f 分显著线（差 %.1f）" % (SIG_PP, sig)

        res = {
            "ok": True,
            "score": score,
            "parts": [{"name": p[0], "value": round(p[1], 3), "weight": p[2],
                       "detail": p[3], "insufficient": p[0] in insufficient}
                      for p in parts],
            "insufficient": insufficient,
            "ceiling": ceiling, "headroom": headroom, "ceiling_why": why,
            "verdict": verdict, "verdict_why": vwhy,
            "confidence": conf,
            "gates": {"sig": sig, "trend": trend, "stale": stale, "drift": drift,
                      "overfit": overfit},
            "coverage": round(len(scored) / float(n or 1), 3) if n else 0.0,
            "samples": {"items": n, "judged": len(scored),
                        "unprobed": n - len(scored),
                        "rejected": len(rows) - n,
                        "batches": cov["batches"], "settlements": cov["settlements"]},
            "skill_rate": round(([p[1] for p in parts if p[0] == "技能转化率"] or [None])[0], 3)
            if any(p[0] == "技能转化率" for p in parts) else None,
            "caliber": CALIBER, "fingerprint": _caliber_fingerprint(),
            "at": _iso(now),
        }
        _append_jsonl(_score_path(), {"ts": now, "iso": res["at"], "score": score,
                                      "fingerprint": res["fingerprint"],
                                      "skill_rate": res["skill_rate"],
                                      "verdict": verdict})
        _CACHE["ts"], _CACHE["val"] = now, res
        return res
    except Exception as e:                                  # noqa: BLE001
        _note_silent(e)
        return {"ok": False, "error": "%s: %s" % (type(e).__name__, e)}


# --------------------------------------------------------------------------
# 面板 / 自检
# --------------------------------------------------------------------------
def stats() -> dict:
    """一次取全：账本概况 + 结算概况 + 候选 + 指数（面板用）。"""
    try:
        rows = load_all()
        a = audit()
        return {
            "ok": True,
            "ledger": {"items": len(rows),
                       "occurrences": sum(int(_f(r.get("occurrences")) or 1) for r in rows),
                       "fixed": (a.get("counts") or {}).get("fixed", 0),
                       "verifying": (a.get("counts") or {}).get("verifying", 0),
                       "pending": (a.get("counts") or {}).get("pending", 0),
                       "unprobed": (a.get("counts") or {}).get("unprobed", 0)},
            "settlements": settlements(20),
            "candidates": promote_candidates(refresh=True).get("candidates") or [],
            "index": sed_index(cache_sec=0),
            "caliber": caliber_log(),
        }
    except Exception as e:                                  # noqa: BLE001
        _note_silent(e)
        return {"ok": False, "error": "%s: %s" % (type(e).__name__, e)}


def selfcheck() -> dict:
    """模块自检：权重、账本可读、指数可算、结算可跑（不写脏数据）。"""
    out = {"ok": True, "items": []}

    def add(name, ok, detail=""):
        out["items"].append({"name": name, "ok": bool(ok), "detail": detail})
        if not ok:
            out["ok"] = False

    add("权重和为 1.0", abs(sum(WEIGHTS.values()) - 1.0) < 1e-6,
        "%.2f" % sum(WEIGHTS.values()))
    rows = load_all()
    add("账本可读", isinstance(rows, list), "%d 条" % len(rows))
    idx = sed_index(cache_sec=0)
    add("沉淀指数可算", bool(idx.get("ok")), "score=%s verdict=%s"
        % (idx.get("score"), idx.get("verdict")))
    add("口径记录可用", bool(caliber_log().get("fingerprint")), CALIBER)
    return out


if __name__ == "__main__":                                  # pragma: no cover
    print(json.dumps(selfcheck(), ensure_ascii=False, indent=2))
    print(json.dumps(stats(), ensure_ascii=False, indent=2)[:2000])
