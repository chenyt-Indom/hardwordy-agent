# -*- coding: utf-8 -*-
"""coop_v3/review_precise_recheck.py —— 复核员「R1–R6 返工复验」脚本（沙箱、绝不动线上库）

用途：开发按 review_precise_check.md 的 R1–R6 改完 backend 之后，复核员用本脚本复验。
      现在（未返工）跑出来的就是「逐条报红」的基线。

用法（仓库根 D:/local-multimodal-src，或任意目录用绝对路径）：
    python coop_v3/review_precise_recheck.py
    python coop_v3/review_precise_recheck.py --only R1,R5
    python coop_v3/review_precise_recheck.py --json coop_v3/review_precise_recheck_result.json

隔离：每个用例在**独立子进程**里跑，MM_DATA_DIR=新建临时目录（拷一份 data/kb + data/rag_index.sqlite
      进去），子进程退出即删除 —— 线上库 / 知识库文档一个字节都不碰。
退出码：0 = 全部 PASS（返工验收通过）｜1 = 有 FAIL（未修完）｜2 = 脚本自身出错。
"""
import os
import sys
import json
import time
import shutil
import argparse
import subprocess
import tempfile

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
HERE = os.path.abspath(__file__)
TAG = "@@RC@@"

# 用例 -> (R 编号 / 缺陷, 一句话说明)（父进程展示用）
CASE_DESC = {
    "R1a": ("R1 / D2", "embed 不可用（embed_texts→None）时 run_kb 不得清空块库"),
    "R1b": ("R1 / D2", "读文失败（kb.read_doc→\"\"）时 run_kb 不得清空块库"),
    "R1c": ("R1 / D8", "读文抛异常 / 返回空时 verify_kb 必须报红（不得「校验 0 块」仍 True）"),
    "R2": ("R2 / D3", "reindex(force=True) 后内存索引 == SQLite 逐块一致（块数+text+s/e）+ 重启不回退"),
    "R4": ("R4 / D4", "verify_kb 校「块↔类中心」；旧类中心按 n_chunks 加权"),
    "R56": ("R5+R6", "R5 qa_kb 块 0 命中；R6 span 原文坐标 / 校准覆盖块尾 / 后端不可用 reason"),
    "PURE": ("R3 + D10/D11", "R3 块边界落句末；D10 合并后 ≤ MAX_LEN；D11 代表词首词互不相同"),
}


# =====================================================================
#  父进程：给每个用例起一个沙箱子进程
# =====================================================================
def _run_case(case):
    live_kb = os.path.join(ROOT, "data", "kb")
    tmp = tempfile.mkdtemp(prefix="recheck_%s_" % case)
    t0 = time.time()
    try:
        dst_kb = os.path.join(tmp, "data", "kb")
        os.makedirs(os.path.dirname(dst_kb), exist_ok=True)
        if os.path.isdir(live_kb):
            shutil.copytree(live_kb, dst_kb)
        for name in ("rag_index.sqlite", "rag_index.sqlite-wal", "rag_index.sqlite-shm"):
            src = os.path.join(ROOT, "data", name)
            if os.path.isfile(src):
                shutil.copy2(src, os.path.join(tmp, "data", name))
        env = dict(os.environ)
        env["MM_DATA_DIR"] = tmp
        env["PYTHONPATH"] = ROOT + os.pathsep + env.get("PYTHONPATH", "")
        p = subprocess.run([sys.executable, HERE, "--case", case],
                           cwd=ROOT, env=env, capture_output=True, text=True,
                           timeout=600, encoding="utf-8", errors="replace")
        pay = None
        for line in (p.stdout or "").splitlines():
            if line.startswith(TAG):
                try:
                    pay = json.loads(line[len(TAG):])
                except Exception:
                    pay = None
        if pay is None:
            pay = {"ok": False, "err": "子进程没有返回结果",
                   "stdout_tail": (p.stdout or "")[-800:],
                   "stderr_tail": (p.stderr or "")[-800:]}
        pay["rc"] = p.returncode
        pay["sec"] = round(time.time() - t0, 2)
        return pay
    finally:
        shutil.rmtree(tmp, ignore_errors=True)


# =====================================================================
#  子进程：各用例的检查逻辑（在 MM_DATA_DIR 沙箱里跑）
# =====================================================================
def _env():
    if ROOT not in sys.path:
        sys.path.insert(0, ROOT)
    os.chdir(ROOT)
    from backend import kb, ragstore, deepread, ragchunk  # noqa: F401
    return kb, ragstore, deepread, ragchunk


def _q(rags, sql, args=()):
    c = rags.conn()
    with rags._lock:
        return c.execute(sql, args).fetchall()


def _case_R1a():
    kb, rags, dr, rc = _env()
    rel = "入团申请书.pdf"

    def snap():
        rows = int(_q(rags, "SELECT COUNT(*) FROM kb_vec")[0][0])
        fr = _q(rags, "SELECT n_chunks, sha1 FROM kb_files WHERE rel=?", (rel,))
        return rows, (int(fr[0][0]) if fr else None), (fr[0][1] if fr else "")

    rows0, nch0, sha0 = snap()
    orig = rc.embed_texts
    rc.embed_texts = lambda *a, **k: None
    err, st_inj = "", None
    try:
        dr.run_kb(force=True, trigger="recheck_R1a")
        st = dr.status("kb") or {}
        st_inj = {"phase": st.get("phase"), "last_ok": st.get("last_ok")}
    except Exception as e:                                       # noqa: BLE001
        err = repr(e)
    finally:
        rc.embed_texts = orig
    rows1, nch1, sha1 = snap()
    v_after = dr.verify_kb(sample=4)
    ok = bool(rows1 == rows0 and rows1 >= 1 and nch1 == rows1 and sha1 == sha0
              and v_after.get("ok") is True)
    return {"ok": ok, "err": err,
            "rows_before": rows0, "rows_after": rows1,
            "n_chunks_after": nch1, "sha1_same": sha1 == sha0,
            "status_under_inject": st_inj,
            "verify_after_restore_ok": v_after.get("ok")}


def _case_R1b():
    kb, rags, dr, rc = _env()
    rel = "入团申请书.pdf"

    def snap():
        rows = int(_q(rags, "SELECT COUNT(*) FROM kb_vec")[0][0])
        fr = _q(rags, "SELECT n_chunks, sha1 FROM kb_files WHERE rel=?", (rel,))
        return rows, (int(fr[0][0]) if fr else None), (fr[0][1] if fr else "")

    rows0, nch0, sha0 = snap()
    orig = kb.read_doc
    kb.read_doc = lambda p, *a, **k: ("", "recheck：模拟读不出文字")
    err, v_inj = "", None
    try:
        dr.run_kb(force=True, trigger="recheck_R1b")
        v_inj = dr.verify_kb(sample=4)
    except Exception as e:                                       # noqa: BLE001
        err = repr(e)
    finally:
        kb.read_doc = orig
    rows1, nch1, sha1 = snap()
    v_after = dr.verify_kb(sample=4)
    ok = bool(rows1 == rows0 and rows1 >= 1 and nch1 == rows1 and sha1 == sha0
              and v_inj is not None and v_inj.get("ok") is False
              and v_after.get("ok") is True)
    return {"ok": ok, "err": err, "rows_before": rows0, "rows_after": rows1,
            "n_chunks_after": nch1, "sha1_same": sha1 == sha0,
            "verify_under_inject_ok": (v_inj or {}).get("ok"),
            "verify_after_restore_ok": v_after.get("ok")}


def _case_R1c():
    kb, rags, dr, rc = _env()
    orig = kb.read_doc

    def _boom(p, *a, **k):
        raise RuntimeError("recheck：模拟读文异常")

    out = {}
    for tag, fn in (("raise", _boom), ("empty", lambda p, *a, **k: ("", ""))):
        kb.read_doc = fn
        try:
            v = dr.verify_kb(sample=4)
        except Exception as e:                                   # noqa: BLE001
            v = {"ok": None, "err": repr(e)}
        finally:
            kb.read_doc = orig
        off = [c for c in (v.get("checks") or []) if "偏移" in (c.get("name") or "")]
        out[tag] = {"verify_ok": v.get("ok"),
                    "offset_check_ok": (off[0].get("ok") if off else None),
                    "offset_detail": (off[0].get("detail") if off else "")}
    ok = all(out[t]["verify_ok"] is False for t in ("raise", "empty"))
    return dict(out, **{"ok": ok})


def _case_R2():
    kb, rags, dr, rc = _env()
    dr.run_kb(force=False, trigger="recheck_R2_base")            # 先对齐到语义块基线
    rows = _q(rags, "SELECT rel, idx, text, s, e FROM kb_vec ORDER BY rel, idx")
    n_db = len(rows)

    def cmp_mem(tag):
        with kb._idx_lock:
            mem = [dict(c) for c in (kb._idx.get("chunks") or [])]
        same_n = len(mem) == n_db
        same_text = same_n and all((mem[i].get("text") or "") == (rows[i][2] or "")
                                   for i in range(n_db))
        same_se = same_n and all(mem[i].get("s") == rows[i][3] and mem[i].get("e") == rows[i][4]
                                 for i in range(n_db))
        return {"tag": tag, "mem_chunks": len(mem), "db_rows": n_db,
                "text_equal": bool(same_text), "se_equal": bool(same_se)}

    r = kb.reindex(force=True)
    after_reindex = cmp_mem("reindex")
    after_reindex["reindex_ret"] = {"ok": (r or {}).get("ok"), "chunks": (r or {}).get("chunks")}
    kb.reload_from_store()
    after_reload = cmp_mem("reload")
    ctx = kb.build_rag_context("入团申请", top_k=3) or ""
    warns = ctx.count("⚠")

    # 新进程（同一个 MM_DATA_DIR）重启后 ensure_index 读回什么
    env = dict(os.environ)
    p = subprocess.run([sys.executable, HERE, "--case", "RESTART"], cwd=ROOT, env=env,
                       capture_output=True, text=True, timeout=300,
                       encoding="utf-8", errors="replace")
    restart = None
    for line in (p.stdout or "").splitlines():
        if line.startswith(TAG):
            restart = json.loads(line[len(TAG):])
    ok = bool(after_reindex["text_equal"] and after_reindex["se_equal"]
              and after_reload["text_equal"] and after_reload["se_equal"]
              and restart and restart.get("text_equal") and restart.get("se_equal")
              and restart.get("mem_chunks") == n_db
              and warns == 0)
    return {"ok": ok, "n_db": n_db, "reindex": after_reindex, "reload": after_reload,
            "restart": restart, "warn_count": warns}


def _case_RESTART():
    """嵌套子进程：只调 kb.ensure_index()，看落盘索引读回的是不是语义块。"""
    kb, rags, dr, rc = _env()
    r = kb.ensure_index()
    with kb._idx_lock:
        mem = [dict(c) for c in (kb._idx.get("chunks") or [])]
    rows = _q(rags, "SELECT rel, idx, text, s, e FROM kb_vec ORDER BY rel, idx")
    same = len(mem) == len(rows) and all(
        (mem[i].get("text") or "") == (rows[i][2] or "") for i in range(len(rows)))
    same_se = len(mem) == len(rows) and all(
        mem[i].get("s") == rows[i][3] and mem[i].get("e") == rows[i][4] for i in range(len(rows)))
    return {"ok": bool(same and same_se), "mem_chunks": len(mem), "db_rows": len(rows),
            "text_equal": bool(same), "se_equal": bool(same_se),
            "ensure_ret": {"ok": (r or {}).get("ok"), "chunks": (r or {}).get("chunks")}}


def _case_R4():
    kb, rags, dr, rc = _env()
    import math
    import numpy as np
    rel = "入团申请书.pdf"
    dr.run_kb(force=False, trigger="recheck_R4_base")

    # ── R4a：把块 3 的归类记忆污染成 T1 → verify_kb 必须报红
    row = _q(rags, "SELECT sha1, topic FROM kb_vec WHERE rel=? AND idx=3", (rel,))
    sha3 = row[0][0] if row else ""
    topic3_before = row[0][1] if row else ""
    c = rags.conn()
    with rags._lock:
        cur = c.execute("UPDATE kb_topic_memo SET topic='T1' WHERE sha1=?", (sha3,))
        polluted = cur.rowcount
        c.commit()
    dr.apply_kb_topics()
    t3 = _q(rags, "SELECT topic FROM kb_vec WHERE rel=? AND idx=3", (rel,))
    v = dr.verify_kb(sample=4)
    fails = [{"name": x.get("name"), "detail": x.get("detail")}
             for x in (v.get("checks") or []) if not x.get("ok")]
    hits_centroid = any(("类中心" in ((f["name"] or "") + (f["detail"] or ""))) for f in fails)
    r4a = bool(v.get("ok") is False and hits_centroid)

    # ── R4b：旧类中心按 n_chunks 加权（合成数据，纯函数）
    e = np.zeros(4, dtype=np.float32)
    e[0] = 1.0
    a = np.array([1, 1, 0, 0], dtype=np.float32) / math.sqrt(2)
    b = np.array([1, -1, 0, 0], dtype=np.float32) / math.sqrt(2)
    r4b, r4b_note = False, ""
    try:
        rr = rc.classify_chunks([{"text": "块A"}, {"text": "块B"}], np.stack([a, b]),
                                prev={"T1": (e, 100)})
        labs = [x["label"] for x in rr["labels"]]
        r4b = bool(rr.get("n_new") == 0 and labs == ["T1", "T1"])
        r4b_note = "prev 传 (向量, 旧类块数=100)：labels=%s n_new=%s" % (labs, rr.get("n_new"))
    except Exception as ex:                                      # noqa: BLE001
        r4b_note = "classify_chunks 不接受带权 prev（%s）" % repr(ex)[:120]
    return {"ok": bool(r4a and r4b), "r4a": r4a, "r4b": r4b, "r4b_note": r4b_note,
            "topic3_before": topic3_before, "memo_rows_polluted": polluted,
            "topic3_after": (t3[0][0] if t3 else ""),
            "verify_ok": v.get("ok"), "fail_checks": fails}


def _case_R56():
    kb, rags, dr, rc = _env()
    rel = "入团申请书.pdf"
    kb.reload_from_store()
    out = {}

    # ── R5：qa_kb 块级命中（块 0 被 `or -1` 吃掉的老 bug）
    q = dr.qa_kb()
    d0 = (q.get("detail") or [{}])[0]
    out["R5"] = {"ok": bool(q.get("recall") == 1.0 and q.get("hits") == q.get("n")
                            and q.get("n", 0) >= 1 and d0.get("hit") is True),
                 "recall": q.get("recall"), "hits": q.get("hits"), "n": q.get("n"),
                 "detail0": d0}

    # ── R6a：span 用原文坐标系 + 全局位置
    rows = _q(rags, "SELECT rel, idx, text, s, e FROM kb_vec ORDER BY rel, idx")
    good, tot, samples = 0, 0, []
    for rl, idx, text, sv, ev in rows:
        p = os.path.join(kb.KB_DIR, rl.replace("/", os.sep))
        full, _ = kb.read_doc(p)
        full = (full or "").replace("\r\n", "\n").replace("\r", "\n")
        if sv is None or ev is None or (ev - sv) < 55:
            continue
        block = full[int(sv):int(ev)]
        quote = block[20:50]
        cal = dr.calibrate_cites([{"rel": rl, "idx": idx, "quote": quote}])[0]
        sp = cal.get("span")
        ok_i = False
        if cal.get("ok") and sp and len(sp) == 2:
            ok_i = (block[sp[0]:sp[1]] == quote
                    and full[int(sv) + sp[0]: int(sv) + sp[1]] == quote)
            if cal.get("gpos") is not None:
                ok_i = ok_i and (int(cal["gpos"]) == int(sv) + sp[0])
        tot += 1
        good += 1 if ok_i else 0
        if len(samples) < 3:
            samples.append({"idx": idx, "quote_len": len(quote), "span": sp,
                            "gpos": cal.get("gpos"), "ok_i": bool(ok_i)})
    out["R6a"] = {"ok": bool(tot > 0 and good == tot), "good": good, "tot": tot,
                  "samples": samples}

    # ── R6b：build_rag_context 传的 quote 必须覆盖块尾（不是只有前 60 字）
    res = kb.search("入团申请", top_k=3)
    cap = []
    orig = dr.calibrate_cites

    def spy(items):
        cap.extend(list(items))
        return orig(items)

    dr.calibrate_cites = spy
    try:
        kb.build_rag_context("入团申请", top_k=3)
    finally:
        dr.calibrate_cites = orig
    cover, pairs = 0, []
    for i, it in enumerate(cap):
        content = (res[i].get("content") or "") if i < len(res) else ""
        qq = it.get("quote") or ""
        ok_i = (qq == content) or (len(qq) >= 60 and bool(content) and qq.endswith(content[-40:]))
        cover += 1 if ok_i else 0
        if len(pairs) < 3:
            pairs.append({"content_len": len(content), "quote_len": len(qq),
                          "tail40": bool(content and qq.endswith(content[-40:])),
                          "ok_i": bool(ok_i)})
    out["R6b"] = {"ok": bool(cap and cover == len(cap)), "cover": cover, "n": len(cap),
                  "pairs": pairs}

    # ── R6c：向量后端不可用时 reason 要说「后端不可用」而不是「重算不一致 cos=0」
    first_text = (rows[0][2] or "")[:40] if rows else ""
    oe = rc.embed_texts
    rc.embed_texts = lambda *a, **k: None
    try:
        c1 = dr.calibrate_cites([{"rel": rel, "idx": 0, "quote": first_text}])[0]
    finally:
        rc.embed_texts = oe
    rsn = c1.get("reason") or ""
    out["R6c"] = {"ok": bool(c1.get("ok") is False
                             and ("不可用" in rsn or "后端" in rsn)
                             and "重算不一致" not in rsn),
                  "reason": rsn, "cos": c1.get("cos")}

    # ── R6d（信息项，不计入判定）：校准内部异常时是否逐条 ok=False 而不是抛出
    def _boom(*a, **k):
        raise RuntimeError("recheck：模拟向量后端异常")

    rc.embed_texts = _boom
    try:
        c2 = dr.calibrate_cites([{"rel": rel, "idx": 0, "quote": first_text}])[0]
        out["R6d_info"] = {"raised": False, "ok": c2.get("ok"), "reason": c2.get("reason")}
    except Exception as ex:                                      # noqa: BLE001
        out["R6d_info"] = {"raised": True, "err": repr(ex)[:160]}
    finally:
        rc.embed_texts = oe

    out["ok"] = bool(out["R5"]["ok"] and out["R6a"]["ok"] and out["R6b"]["ok"]
                     and out["R6c"]["ok"])
    return out


def _case_PURE():
    kb, rags, dr, rc = _env()
    rel = "入团申请书.pdf"
    out = {}

    # ── R3（D6）：块边界（前 n-1 块）必须落在句末标点；末块是文档结尾，只记录不判
    p = os.path.join(kb.KB_DIR, rel)
    text, _ = kb.read_doc(p)
    ch = rc.semantic_chunks(text or "")
    END = "。！？；!?;」”】"
    bad_idx, lens = [], []
    for i, c in enumerate(ch):
        t = (c.get("text") or "").rstrip()
        lens.append(len(t))
        if i < len(ch) - 1 and (not t or t[-1] not in END):
            bad_idx.append({"idx": i, "tail": t[-14:], "len": len(t)})
    last_tail = ((ch[-1].get("text") or "").rstrip()[-14:] if ch else "")
    out["R3"] = {"ok": bool(len(ch) >= 2 and not bad_idx), "chunks": len(ch),
                 "lens": lens, "cut_in_sentence": bad_idx, "last_tail": last_tail}

    # ── D10：短尾合并后仍须 ≤ MAX_LEN（前块 628 字 + 尾巴 14 字 = 643）
    s1 = "资产负债表反映企业某一时点的财务状况，资产等于负债加所有者权益。"
    par1 = s1 * 19 + "期初数与期末数的勾稽关系要逐项核对无误。"      # 628 字
    par2 = "资产负债表还要核对期初余额。"                            # 14 字（< 45，同话题）
    ch2 = rc.semantic_chunks(par1 + "\n\n" + par2)
    lens2 = [len(c.get("text") or "") for c in ch2]
    out["D10"] = {"ok": bool(lens2 and max(lens2) <= rc.MAX_LEN), "lens": lens2,
                  "max_len": rc.MAX_LEN}

    # ── D11：三类代表词首词互不相同（且非空）
    rows = _q(rags, "SELECT label, words FROM kb_topics ORDER BY label")
    firsts = [((w or "").split("、")[0] or "") for _l, w in rows]
    out["D11"] = {"ok": bool(rows and all((w or "").strip() for _l, w in rows)
                             and len(set(firsts)) == len(firsts)),
                  "topics": [{"label": l, "words": w} for l, w in rows],
                  "first_words": firsts}
    out["ok"] = bool(out["R3"]["ok"] and out["D10"]["ok"] and out["D11"]["ok"])
    return out


DISPATCH = {
    "R1a": _case_R1a, "R1b": _case_R1b, "R1c": _case_R1c,
    "R2": _case_R2, "RESTART": _case_RESTART, "R4": _case_R4,
    "R56": _case_R56, "PURE": _case_PURE,
}

DEFAULT_CASES = ["R1a", "R1b", "R1c", "R2", "R4", "R56", "PURE"]
GROUP = {                     # --only 用：组名 → 子用例
    "R1": ["R1a", "R1b", "R1c"], "R2": ["R2"], "R3": ["PURE"], "R4": ["R4"],
    "R5": ["R56"], "R6": ["R56"], "D10": ["PURE"], "D11": ["PURE"],
}


def _short(pay):
    """把子进程返回压成一行可读摘要。"""
    s = []
    for k in ("rows_before", "rows_after", "n_chunks_after", "sha1_same", "mem_chunks",
              "db_rows", "text_equal", "se_equal", "warn_count", "verify_ok",
              "recall", "hits", "n", "good", "tot", "cover", "chunks", "lens",
              "max_len", "first_words", "topic3_after", "verify_under_inject_ok",
              "verify_after_restore_ok"):
        if k in pay:
            v = pay[k]
            if isinstance(v, str) and len(v) > 40:
                v = v[:40] + "…"
            s.append("%s=%s" % (k, v))
    return " ".join(s)


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--case", default="", help="内部用：在沙箱里跑单个用例")
    ap.add_argument("--only", default="", help="只跑某些组：R1,R2,R3,R4,R5,R6,D10,D11")
    ap.add_argument("--json", default="", help="把完整结果另存 JSON")
    a = ap.parse_args()

    if a.case:
        fn = DISPATCH.get(a.case)
        if not fn:
            print(TAG + json.dumps({"ok": False, "err": "未知用例 %s" % a.case}, ensure_ascii=False))
            return 2
        try:
            pay = fn()
        except Exception as e:                                   # noqa: BLE001
            import traceback
            pay = {"ok": False, "err": repr(e), "tb": traceback.format_exc()[-1500:]}
        print(TAG + json.dumps(pay, ensure_ascii=False, default=str))
        return 0

    cases = list(DEFAULT_CASES)
    if a.only:
        want = []
        for g in a.only.replace(" ", "").split(","):
            if g:
                want += GROUP.get(g.upper(), [g])
        cases = [c for c in cases if c in want] or cases

    print("=" * 78)
    print("复核员 R1–R6 返工复验（沙箱 MM_DATA_DIR=tmp；线上库未动）  %s"
          % time.strftime("%Y-%m-%d %H:%M:%S"))
    print("=" * 78)
    results, t0 = {}, time.time()
    for c in cases:
        pay = _run_case(c)
        results[c] = pay
        tag, desc = CASE_DESC.get(c, (c, ""))
        print("\n[%s] %-11s %s   %s  (%.1fs)" % (
            "PASS" if pay.get("ok") else "FAIL", c, tag, desc, pay.get("sec", 0)))
        print("    " + _short(pay))
        if not pay.get("ok"):
            print("    detail: " + json.dumps(pay, ensure_ascii=False, default=str)[:1400])

    print("\n" + "=" * 78)
    print("汇总：")
    for c in cases:
        tag, desc = CASE_DESC.get(c, (c, ""))
        print("  %-5s %-11s %s  %s" % ("PASS" if results[c].get("ok") else "FAIL",
                                       c, tag, desc))
    allok = all(results[c].get("ok") for c in cases)
    print("\n总耗时 %.1fs ；结论：%s（退出码 %d）" % (
        time.time() - t0,
        "全部 PASS —— 返工验收通过" if allok else "有 FAIL —— 返工未完成 / 不通过",
        0 if allok else 1))
    if a.json:
        with open(a.json, "w", encoding="utf-8") as f:
            json.dump(results, f, ensure_ascii=False, indent=1, default=str)
        print("完整结果已存：%s" % a.json)
    return 0 if allok else 1


if __name__ == "__main__":
    sys.exit(main())
