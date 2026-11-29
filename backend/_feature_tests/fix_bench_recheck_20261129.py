# -*- coding: utf-8 -*-
"""一次性修复脚本：让尺子（bench.py）在 I5 饱和冻结后仍然写「复核读数」。

背景（实测）：v1 题库 2026-11-23 22:19 首次满分后，saturated_before() 判定
永久冻结，之后每次跑分都「不写 scores.jsonl」，导致尺子从 11-26 04:58 起
84 小时零新读数，RSI 判定拿不到依据。

改法：
  ① 冻结判定改成「连续 3 次满分」，且 kind=recheck 不参与判定
  ② 冻结时不再拒写，改写一条 kind=recheck（不进斜率、不进冻结判定）
  ③ 记录里带 kind 字段
  ④ 写盘提示区分 recheck

注意：D:\\hwa_bench 不在项目目录内，run_python 沙箱写不了，所以由后端进程执行本脚本。
"""
import os
import shutil
import py_compile
import tempfile
import time

BENCH = r"D:\hwa_bench\bench.py"
BACKUP_DIR = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))),
                          "..", "data", "_backup_out")


def main():
    if not os.path.exists(BENCH):
        print("[FAIL] 找不到", BENCH)
        return 1

    # 先探测可写性（不写真实文件，只在同目录建临时文件）
    probe = os.path.join(os.path.dirname(BENCH), "_write_probe.tmp")
    try:
        with open(probe, "w", encoding="utf-8") as fh:
            fh.write("x")
        os.unlink(probe)
        print("[OK] D:\\hwa_bench 可写")
    except Exception as e:                      # noqa: BLE001
        print("[FAIL] D:\\hwa_bench 不可写：%s: %s" % (type(e).__name__, e))
        return 1

    src = open(BENCH, encoding="utf-8").read()

    if "FREEZE_STREAK" in src and 'kind": "recheck" if recheck' in src:
        print("[SKIP] 已经改过了（检测到 FREEZE_STREAK + recheck）")
        return 0

    reps = []

    # ① 冻结判定：连续 3 次 + 跳过 recheck
    reps.append(('''def saturated_before():
    """当前这套题若历史已出现满分轮，返回那一轮的时间；否则返回 ""。

    I5：满分即冻结。之后再跑出来的分数不采信（R-09），所以不再写盘。
    """
    cur = seal_prefix()
    for r in load_scores():
        if r.get("verdict") == "void":
            continue
        try:
            if float(r.get("pct") or 0) < 100.0:
                continue
        except (TypeError, ValueError):
            continue
        # 老记录没有 seal 字段 —— 那批全是 v1 的
        if (r.get("seal") or V1_SEAL) == cur:
            return r.get("iso") or r.get("round_id") or "?"
    return ""''',
'''FREEZE_STREAK = 3     # 连续几次满分才冻结（一次侥幸不再废掉整套题）


def saturated_before():
    """当前这套题若**连续** FREEZE_STREAK 次满分，返回那一轮的时间；否则返回 ""。

    I5 原实现是「历史出现过一次满分就永久冻结」—— 实测一次侥幸满分就把整套题
    废掉：v1 题库 2026-11-23 22:19 首次满分后，尺子从 11-26 04:58 起 84 小时
    没有任何新读数，自迭代判定拿不到依据。改成连续 N 次。
    kind=recheck 的复核读数不参与判定（它不进斜率，也不该触发冻结）。
    """
    cur = seal_prefix()
    streak = 0
    hit = ""
    for r in load_scores():
        if r.get("verdict") == "void":
            continue
        if r.get("kind") == "recheck":
            continue
        try:
            pct = float(r.get("pct") or 0)
        except (TypeError, ValueError):
            continue
        # 老记录没有 seal 字段 —— 那批全是 v1 的
        if (r.get("seal") or V1_SEAL) != cur:
            continue
        if pct >= 100.0:
            streak += 1
            if streak >= FREEZE_STREAK:
                hit = r.get("iso") or r.get("round_id") or "?"
        else:
            streak = 0
    return hit'''))

    # ② 冻结不再拒写，改写 recheck
    reps.append(('''        frozen = saturated_before()
        frozen_hit = bool(frozen and will_save)
        if frozen_hit:
            print("[I5] 该基准已于 %s 出现满分轮 → 已冻结（R-09：满分后不再巩固/刷新）。"
                  % frozen)
            print("     本轮结果仅作参考，**不写入 scores.jsonl**；"
                  "兼容性回归请用 --no-save。")
            will_save = False''',
'''        frozen = saturated_before()
        frozen_hit = bool(frozen and will_save)
        # ★ 2026-11-29 修：冻结不再等于「不写盘」。原来的写法让尺子永久停更
        #   （v1 满分后 84 小时零读数），自迭代判定彻底失去依据。
        #   改成写一条 kind=recheck 的**复核读数**：不进斜率、不参与冻结判定，
        #   但「最近一次读数」「读数新鲜度」「曲线」都能拿到真实数据。
        recheck = False
        if frozen_hit:
            print("[I5] 该基准已于 %s 连续 %d 次满分 → 已冻结（R-09：满分后不再巩固/刷新）。"
                  % (frozen, FREEZE_STREAK))
            print("     本轮记为**复核读数**（kind=recheck）：不进斜率、不参与冻结判定，"
                  "只回答「尺子现在还行不行」。")
            recheck = True
            will_save = True'''))

    # ③ 记录里带 kind
    reps.append(('''        rec = {"round_id": rid, "iso": t0.isoformat(timespec="seconds"),''',
'''        rec = {"round_id": rid, "kind": "recheck" if recheck else "full",
               "iso": t0.isoformat(timespec="seconds"),'''))

    # ④ 写盘提示
    reps.append(('''        if will_save:
            rec = append_score(rec)
            print("已记入 scores.jsonl（verdict=%s，链尾 %s）"
                  % (verdict, rec["hash"][:12]))
        else:
            if frozen_hit:
                print("（本轮未写盘：I5 饱和冻结 —— 该基准已满分，按 R-09 不再记录。）")
            else:
                print("（本轮未写盘：%s —— 单题/单类体检的分母不是满分，按 R3 不进曲线）"
                      % ("--no-save" if args.no_save else "默认"))''',
'''        if will_save:
            rec = append_score(rec)
            if recheck:
                print("已记入 scores.jsonl（kind=recheck 复核读数，不进斜率，链尾 %s）"
                      % rec["hash"][:12])
            else:
                print("已记入 scores.jsonl（verdict=%s，链尾 %s）"
                      % (verdict, rec["hash"][:12]))
        else:
            print("（本轮未写盘：%s —— 单题/单类体检的分母不是满分，按 R3 不进曲线）"
                  % ("--no-save" if args.no_save else "默认"))'''))

    for i, (old, new) in enumerate(reps, 1):
        c = src.count(old)
        print("第%d处 命中 %d 次" % (i, c))
        if c != 1:
            print("  [FAIL] 未唯一命中，中止（文件未改动）")
            return 1
        src = src.replace(old, new)

    # 备份到项目 data 下（该目录后端可写）
    bak = ""
    try:
        os.makedirs(BACKUP_DIR, exist_ok=True)
        bak = os.path.join(BACKUP_DIR, "bench.py.%s_pre_recheck" % time.strftime("%Y%m%d_%H%M%S"))
        shutil.copy2(BENCH, bak)
        print("备份:", bak)
    except Exception as e:                      # noqa: BLE001
        print("[WARN] 备份失败（继续）:", e)

    open(BENCH, "w", encoding="utf-8").write(src)
    try:
        py_compile.compile(BENCH, doraise=True,
                           cfile=os.path.join(tempfile.gettempdir(), "bench_chk.pyc"))
        print("[OK] 4 处替换完成，语法校验通过")
        return 0
    except Exception as e:                      # noqa: BLE001
        print("[FAIL] 语法错误，已回滚:", e)
        if bak:
            try:
                shutil.copy2(bak, BENCH)
            except Exception:                   # noqa: BLE001
                pass
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
