# -*- coding: utf-8 -*-
"""进化经验库 —— 让每一轮进化读得到「之前试过什么、有没有用」。

为什么必须有它（这是「会学习」和「一直在试」的分界）
----------------------------------------------------
rsi_auto 每轮都做：选题 → 出计划 → 执行 → 跑尺子 → 判 keep / rollback。
但判定完只留下两个计数器（keeps / rollbacks）和一条流水账，**下一轮选题时
它只知道现在哪里弱，不知道过去哪些改法试过、有没有用**。

结果就是：反复朝同一类文件、同一类改法下手，包括已经回滚过的那些。
预算烧掉了，分数不动 —— 看起来在进化，实际在原地打转。

这个模块把判定结果沉淀成「方向级」经验：

    方向 = 这一轮改动涉及的代码文件（按文件名归并，最多取 3 个）
    有效 = 该方向历史上 keep 过几次、平均涨了多少分
    死路 = 该方向历史上 rollback 过几次、最近一次为什么失败

选题时把「有效方向 / 死路 / 最近结论」塞进 focus，模型就能优先复用
验证过的路径、主动避开已知的死路。

设计上的三条约束
----------------
1. **只读不写业务代码**：本模块只读写 data/rsi_memory.json，不跑尺子、
   不改任何 .py，删掉它 rsi_auto 也能正常跑（只是少了记忆）。
2. **同一轮只记一次**：按 plan_id 去重，重试判定不会把一条经验记成三条。
3. **不留出集题号**：经验里只出现文件路径和分数，绝不写留出集内容 ——
   否则等于把答案抄进提示词，泛化分立刻失真。
"""
from __future__ import annotations

import json
import logging
import os
import time

logger = logging.getLogger(__name__)

_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
MAX_ITEMS = 200          # 最多留多少条经验（超出丢最老的）
DIR_MAX_FILES = 3        # 一个方向最多取几个文件名


def _now():
    return time.strftime("%Y-%m-%d %H:%M:%S")


def _path():
    """经验文件路径。跟随 MM_DATA_DIR，测试不会写穿真实数据。"""
    base = os.environ.get("MM_DATA_DIR")
    if base:
        return os.path.join(base, "rsi_memory.json")
    return os.path.join(_ROOT, "data", "rsi_memory.json")


def _blank():
    return {"created": _now(), "items": []}


def load():
    d = _blank()
    try:
        with open(_path(), encoding="utf-8") as fh:
            raw = json.load(fh)
        if isinstance(raw, dict) and isinstance(raw.get("items"), list):
            d.update(raw)
            d["items"] = [x for x in d["items"] if isinstance(x, dict)]
    except FileNotFoundError:
        pass
    except Exception:                       # noqa: BLE001
        logger.debug("rsi_memory 读取失败，按空经验继续", exc_info=True)
    return d


def save(d):
    try:
        p = _path()
        os.makedirs(os.path.dirname(p), exist_ok=True)
        tmp = p + ".tmp"
        with open(tmp, "w", encoding="utf-8") as fh:
            json.dump(d, fh, ensure_ascii=False, indent=1)
        os.replace(tmp, p)
    except Exception:                       # noqa: BLE001
        logger.debug("rsi_memory 写入失败", exc_info=True)
    return d


def direction(files):
    """把文件列表归并成一个「方向」签名。

    只用文件名（不含目录），因为同一类改动通常落在同一批文件上；
    取前 DIR_MAX_FILES 个并排序，保证顺序不同也算同一方向。
    """
    names = []
    for f in (files or []):
        s = str(f or "").replace("\\", "/").strip()
        if not s:
            continue
        names.append(os.path.basename(s))
    names = sorted(dict.fromkeys(names))[:DIR_MAX_FILES]
    return "+".join(names)


def record(rec):
    """把一条 judge 记录沉淀成经验。按 plan_id 去重，返回是否真的写入。

    rec 期望字段（缺了也能记，只是信息少）：
        kind=judge / plan_id / verdict / delta / composite /
        files / focus / reasons / bench_iso
    """
    if not isinstance(rec, dict):
        return False
    if str(rec.get("kind") or "") != "judge":
        return False
    verdict = str(rec.get("verdict") or "")
    # ★ 2026-11-29：加入 promote。晋级是「能力下界越过本档通关线」，
    #   比普通 keep 更强，丢掉它就等于经验库学不到「哪类改法能推动晋级」。
    if verdict not in ("keep", "rollback", "hold", "promote"):
        return False
    pid = str(rec.get("plan_id") or "")
    files = [str(f) for f in (rec.get("files") or []) if f]
    d = load()
    items = list(d.get("items") or [])
    if pid:                                  # 同一轮只记一次
        for it in items:
            if str(it.get("plan_id") or "") == pid:
                return False
    item = {"iso": str(rec.get("iso") or _now()),
            "plan_id": pid,
            "verdict": verdict,
            "delta": rec.get("delta"),
            "composite": rec.get("composite"),
            "direction": direction(files),
            "files": files[:6],
            "focus": str(rec.get("focus") or "")[:200],
            "why": "；".join(str(x) for x in (rec.get("reasons") or [])[:2])[:240],
            "weak": bool(rec.get("weak_confirm"))}
    items.append(item)
    d["items"] = items[-MAX_ITEMS:]
    save(d)
    return True


def stats(limit=20):
    """按方向汇总：每个方向 keep / rollback / hold 各几次、平均涨多少。"""
    d = load()
    items = [x for x in (d.get("items") or []) if isinstance(x, dict)]
    by = {}
    for it in items:
        k = str(it.get("direction") or "（未知）")
        b = by.setdefault(k, {"direction": k, "keep": 0, "rollback": 0,
                              "hold": 0, "promoted": 0, "deltas": [],
                              "last_iso": "", "last_verdict": "",
                              "files": it.get("files") or []})
        v = str(it.get("verdict") or "")
        if v == "promote":
            # 晋级算「有效」，并单独计数，方便看「这个方向能不能把档位顶上去」
            b["keep"] += 1
            b["promoted"] = int(b.get("promoted") or 0) + 1
        elif v in ("keep", "rollback", "hold"):
            b[v] += 1
        dv = it.get("delta")
        try:
            if dv is not None:
                b["deltas"].append(float(dv))
        except Exception:                    # noqa: BLE001
            pass
        b["last_iso"] = str(it.get("iso") or "")
        b["last_verdict"] = v
        b["files"] = it.get("files") or b["files"]
    out = []
    for b in by.values():
        ds = b.pop("deltas", [])
        b["avg_delta"] = round(sum(ds) / len(ds), 1) if ds else None
        b["n"] = b["keep"] + b["rollback"] + b["hold"]
        out.append(b)
    out.sort(key=lambda x: (-x["keep"], -x["rollback"], -x["n"]))
    return {"ok": True, "total": len(items), "directions": out[:limit],
            "recent": items[-8:][::-1]}


def advice(max_n=4):
    """给选题用的一段中文经验。没有经验就返回空串（绝不编）。"""
    s = stats()
    dirs = s.get("directions") or []
    if not dirs:
        return ""
    good = [x for x in dirs if x["keep"] > 0 and x["keep"] >= x["rollback"]]
    bad = [x for x in dirs if x["rollback"] > 0 and x["rollback"] > x["keep"]]
    bits = []
    if good:
        seg = []
        for x in good[:max_n]:
            seg.append("%s（keep %d 次，平均 %+.1f 分）" % (
                x["direction"], x["keep"],
                float(x["avg_delta"]) if x.get("avg_delta") is not None else 0.0))
        bits.append("已验证有效、可优先复用：" + "；".join(seg))
    if bad:
        seg = []
        for x in bad[:max_n]:
            seg.append("%s（rollback %d 次）" % (x["direction"], x["rollback"]))
        bits.append("已知死路、别再走：" + "；".join(seg))
    recent = (s.get("recent") or [])
    if recent:
        r = recent[0]
        bits.append("上一轮：%s → %s（%+.1f 分）" % (
            r.get("direction") or "未知方向", r.get("verdict") or "?",
            float(r.get("delta") or 0)))
    if not bits:
        return ""
    return "。".join(bits)[:600]


def main():
    import sys
    s = stats()
    if "--json" in sys.argv:
        print(json.dumps(s, ensure_ascii=False, indent=2))
        return 0
    print("经验条数：%d" % s.get("total", 0))
    adv = advice()
    print("选题建议：%s" % (adv or "（还没有经验）"))
    for x in s.get("directions") or []:
        print("  %-40s keep %d / rollback %d / hold %d  平均 %s" % (
            x["direction"], x["keep"], x["rollback"], x["hold"],
            x.get("avg_delta")))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
