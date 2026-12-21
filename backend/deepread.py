# -*- coding: utf-8 -*-
"""深度阅读（Deep Read）—— 知识库 / 记忆库 的 RAG 更新编排器（2026-12-21）。

用户要求（原话要点）：
  · 知识库、记忆库各加一个【深度阅读】按钮；按下后**根据变化详情**自主决定要不要
    派子智能体协同阅读（这里给出 `suggest_subagent` 判断，真正派不派由主模型定）。
  · 重点看 **文件名 / 最后更新时间 / 详细大小**；只要有细微变化就**详细重读**。
  · **文件名可以变，但编号（doc_id）不变就是同一份文件** —— 按 doc_id 认人，
    认出来后走「改名」分支（删旧 rel、写新 rel），不会当成新文件重切一遍。
  · 先按片段切 → 读详细内容 → 归纳大意 → **按内容关联性切块**（ragchunk），
    不同文件里相近的话题归到同一类（cluster_topics），不混为一谈。
  · 向量化 → 向量 + 文本一起进向量库（ragstore）→ **逐条核对向量与文本一一对应** →
    再模拟用户做召回率 / 准确度质检。
  · 知识库（kb_vec）和记忆库（mem_vec）**分开存**，但机制一致。
  · 更新进行中允许继续写入（进 pending_write 待补队列，更新完统一补向量化）。
  · 每次更新都记进沙箱账本（sandbox_ledger），用户能在沙箱里点开看到。

对外接口：
  status(kind)               -> 当前状态（前端轮询用）
  deep_read_kb(force, ...)   -> 启动（或同步执行）知识库深度阅读
  deep_read_mem(force, ...)  -> 启动（或同步执行）记忆库深度阅读
  diff_kb()                  -> 只算差异不写库（排查用）
"""
import os
import re
import time
import threading
import logging
from collections import Counter

import numpy as np

from . import kb, ragstore, ragchunk, embed

logger = logging.getLogger(__name__)

_lock = threading.RLock()


def blank_state(kind):
    return {"kind": kind, "running": False, "phase": "idle", "trigger": "",
            "started_at": 0.0, "finished_at": 0.0, "last_ok": None,
            "result": None, "error": "", "step": 0, "total_steps": 0}


_state = {"kb": blank_state("kb"), "mem": blank_state("mem")}


# =====================================================================
#  状态
# =====================================================================
def set_state(kind, **kw):
    with _lock:
        _state.setdefault(kind, blank_state(kind)).update(kw)


def status(kind=""):
    """返回状态副本；kind 为空时两块都返回。"""
    with _lock:
        if kind:
            return dict(_state.get(kind) or blank_state(kind))
        return {k: dict(v) for k, v in _state.items()}


# =====================================================================
#  知识库：指纹比对
# =====================================================================
def scan_kb():
    """扫一遍知识库目录，返回每个文件的指纹（rel / doc_id / mtime / size / sha1）。"""
    out = []
    for rel, path in kb._iter_docs():
        try:
            st = os.stat(path)
        except OSError:
            continue
        out.append({"rel": rel, "doc_id": kb._doc_id(path), "path": path,
                    "mtime": float(st.st_mtime), "size": int(st.st_size),
                    "sha1": ragstore.sha1_file(path)})
    return out


# ⚠️ 编号最多 3 位，且 `1.5 xxx` 这种「小数版本号」不算编号（复核 D8：
# 原来 `1.5 预算说明.md` 和 `1.6 预算说明.md` 都被认成 N1 → 两份文件互相覆盖）。
_NO_LEAD = re.compile(
    r"^\s*[\[\(【（]?\s*(\d{1,3})\s*(?:[\]\)】）]\s*|[-_、\s]+|\.(?!\d)\s*)")
_NO_CN = re.compile(r"第\s*([0-9]{1,3}|[一二三四五六七八九十百]{1,4})\s*[章节篇部讲条课集]")


def doc_no(rel):
    """从文件名里取「编号」——**改名不改号**就靠它认人。

    认三种写法：`01_合同.md` / `[3] 发票.md` / `第2章 验收.md`。
    取不到就返回 ""（不参与编号匹配，免得误配）。
    """
    base = os.path.splitext(os.path.basename(str(rel or "")))[0].strip()
    m = _NO_LEAD.match(base + " ")
    if m:
        tail = base[m.end():m.end() + 1]
        if tail.isdigit():          # `1.5` 这类：数字后面紧跟数字，不是编号
            m = None
    if m:
        return "N" + str(int(m.group(1)))
    m = _NO_CN.search(base)
    if m:
        tok = m.group(1)
        if tok.isdigit():
            return "N" + str(int(tok))
        cn = {"一": 1, "二": 2, "三": 3, "四": 4, "五": 5, "六": 6, "七": 7,
              "八": 8, "九": 9, "十": 10}
        if tok in cn:
            return "N" + str(cn[tok])
        return "N" + tok
    return ""


def diff_kb():
    """比对「磁盘现状」和「上次深度阅读记下的指纹档案」。

    认同一份文件的顺序（**文件名可以变，编号不变就是同一份**）：
      1) doc_id 相同（相对路径去扩展名）
      2) **编号相同**（doc_no：`01_xxx.md` 的 01 / `第2章…` 的 2）—— 改名不改号
      3) 内容 sha1 相同（只改了名、正文一个字没动）
      4) rel 相同
    认出来之后：
      · rel 变了 -> renamed（删旧 rel、按新 rel 写，**不是**当新文件重切）
      · rel 没变、sha1/size 变了 -> changed
      · 只是 mtime 变了（sha1/size 没变）-> touched（**细微变化也要重读**）
      · 剩下的旧记录 -> deleted
    """
    old = ragstore.kb_file_map()
    cur = scan_kb()
    by_id, by_no, by_sha = {}, {}, {}
    for rel, f in old.items():
        by_id.setdefault(str(f.get("doc_id") or ""), []).append(rel)
        no = doc_no(rel)
        if no:
            by_no.setdefault(no, []).append(rel)
        sha = str(f.get("sha1") or "")
        if sha:
            by_sha.setdefault(sha, []).append(rel)

    cur_rels = {f["rel"] for f in cur}

    def _pick(lst, used, only_gone=False):
        """挑出唯一候选。only_gone=True 时**只认已经不在磁盘上的旧 rel** ——
        复核 D7：已有 `01_甲.md` 时新加一份 `01_丙.md`，不能把还在的甲当成
        「丙改名前的样子」（那样会 added 1 / renamed 1，还把甲的块删了重写）。"""
        c = [r for r in lst if r not in used]
        if only_gone:
            c = [r for r in c if r not in cur_rels]
        return c[0] if len(c) == 1 else None

    d = {"added": [], "changed": [], "renamed": [], "touched": [],
         "deleted": [], "unchanged": 0, "total": len(cur)}
    matched = set()
    for f in cur:
        old_rel = _pick(by_id.get(f["doc_id"], []), matched)
        if old_rel is None and doc_no(f["rel"]):
            old_rel = _pick(by_no.get(doc_no(f["rel"]), []), matched, only_gone=True)
        if old_rel is None:
            old_rel = _pick(by_sha.get(f["sha1"], []), matched, only_gone=True)
        if old_rel is None and f["rel"] in old and f["rel"] not in matched:
            old_rel = f["rel"]
        if old_rel is None:
            d["added"].append(f)
            continue
        matched.add(old_rel)
        o = old.get(old_rel) or {}
        rec = dict(f)
        rec["old_rel"] = old_rel
        rec["doc_no"] = doc_no(f["rel"])
        if old_rel != f["rel"]:
            d["renamed"].append(rec)
        elif (o.get("sha1") or "") != f["sha1"] or int(o.get("size") or 0) != f["size"]:
            d["changed"].append(rec)
        elif abs(float(o.get("mtime") or 0) - f["mtime"]) > 0.001:
            d["touched"].append(rec)
        else:
            d["unchanged"] += 1
    for rel in old:
        if rel not in matched:
            d["deleted"].append(rel)
    return d


def kb_todo(diff, force=False):
    """要重读的文件清单（去重，按 rel）。"""
    if force:
        return scan_kb()
    out, seen = [], set()
    for key in ("renamed", "changed", "touched", "added"):
        for f in diff.get(key) or []:
            if f["rel"] in seen:
                continue
            seen.add(f["rel"])
            out.append(f)
    return out


def process_kb_doc(f):
    """读一篇文档 → 语义切块 → 向量化 → 写进 ragstore。

    ⚠️ 向量化必须与块**一一对应**：先过滤空块（chunks 与 texts 同一份顺序），
    再校验 `len(vecs) == len(chunks)`，不相等就当作「没向量化成功」——
    绝不把第 i 个向量安到第 j 块文字上（那是最难查的错）。
    块里带着 s/e 字符偏移一并落库，供引用回定位校准。
    """
    text, note = kb.read_doc(f["path"])
    text = text or ""
    chunks = ragchunk.semantic_chunks(text) if text.strip() else []
    chunks = [c for c in chunks if str(c.get("text") or "").strip()]
    texts = [str(c.get("text") or "") for c in chunks]
    vecs = ragchunk.embed_texts(texts) if texts else None
    embedded = vecs is not None
    if embedded and len(vecs) != len(chunks):
        logger.warning("deepread %s：向量数 %d ≠ 块数 %d，本次不写向量",
                       f["rel"], len(vecs), len(chunks))
        vecs, embedded = None, False
    if not text.strip():
        # 读不出文字（格式不支持 / read_doc 返回空）：这篇原来有块的话，
        # 绝不能拿空结果去覆盖（会把这 7 块清成 0，复核 R1b）→ 保留旧数据。
        old = ragstore.kb_file_map().get(f["rel"]) or {}
        if int(old.get("n_chunks") or 0) > 0:
            return {"rel": f["rel"], "chunks": 0, "chars": 0, "embedded": False,
                    "error": "读不出文字（%s），保留旧数据未动" % (note or "空内容")}
    if chunks and not embedded:
        # ⚠️ 向量化失败（后端挂了 / 条数对不上）：**绝不能**照常写库 ——
        # kb_put_doc 会先 DELETE 这篇的旧块，结果是旧数据被清成 0 块，
        # 而 verify 在空集上全绿（复核 D2）。这里保留旧数据不动，把失败报出去。
        return {"rel": f["rel"], "chunks": 0, "chars": len(text), "embedded": False,
                "error": "向量化失败（%d 块），保留旧数据未动" % len(chunks)}
    old_rel = f.get("old_rel") or ""
    if old_rel and old_rel != f["rel"]:
        ragstore.kb_delete_doc(old_rel)          # 改名：旧 rel 的块一并清掉
    n = ragstore.kb_put_doc(f["rel"], f["doc_id"], f["mtime"], f["size"],
                            f["sha1"], chunks, vecs, topic="",
                            chars=len(text), note=note or "")
    return {"rel": f["rel"], "chunks": int(n), "chars": len(text),
            "embedded": embedded}


def apply_kb_topics():
    """全库按**原意**归类：块级标签 + 文档主类（跨文件同类同标签）。

    稳定化：沿用库里已有的类中心（kb_topics），新块相似度 ≥ TOPIC_TH 就归旧类，
    重跑不会把同一类改名叫 T3/T7；只有确实不像任何旧类才新建（T{n+1}）。
    """
    try:
        chunks, mat, _files = ragstore.kb_load()
        if mat is None or not len(chunks):
            return []
        prev = ragstore.kb_topics_load()
        # 旧类中心带上「类里有多少块」一起传（加权：大类中心不该被新块轻易拽偏，R4b）
        prev_c = {k: (v["centroid"], max(int(v.get("n_chunks") or 0), 1))
                  for k, v in prev.items() if v.get("centroid") is not None}
        words = {k: (v.get("words") or "") for k, v in prev.items()}
        memo = ragstore.kb_topic_memo()          # 块指纹 → 上次的标签
        labels = [None] * len(chunks)
        rest = []
        for i, ch in enumerate(chunks):
            lb = memo.get(ragstore.sha1_text(ch.get("text") or ""))
            cen = prev_c.get(lb) if lb else None
            if cen is not None:
                # 沿用 memo 前必须**核对**：这块跟该类的中心像不像。
                # 只看 memo 不看相似度的话，记忆被改坏/类中心漂了也照样沿用（复核 D4）。
                cv = cen[0] if isinstance(cen, (tuple, list)) else cen
                sim = cos_sim(np.asarray(mat[i], dtype=np.float32),
                              np.asarray(cv, dtype=np.float32))
                if sim >= ragchunk.TOPIC_TH - 0.02:
                    labels[i] = {"label": lb, "sim": round(float(sim), 4)}
                    continue
            rest.append(i)
        if rest:
            sub = [chunks[i] for i in rest]
            sm = np.asarray([mat[i] for i in rest], dtype=np.float32)
            r = ragchunk.classify_chunks(sub, sm, prev=prev_c)
            for k, i in enumerate(rest):
                labels[i] = r["labels"][k]
            for lb, cv in r["centers"].items():
                prev_c[lb] = cv
            words.update(r["words"] or {})
        ragstore.kb_set_topics(chunks, labels, prev_c, words)
        ragstore.kb_topic_memo_save(
            [(ragstore.sha1_text(ch.get("text") or ""), labels[i]["label"])
             for i, ch in enumerate(chunks)])
        per = {}
        for i, ch in enumerate(chunks):
            lb = labels[i]["label"] if i < len(labels) else ""
            per.setdefault(ch.get("rel") or "", Counter())[lb] += 1
        c = ragstore.conn()
        with ragstore._lock:
            for rel, cnt in per.items():
                c.execute("UPDATE kb_files SET topic=? WHERE rel=?",
                          (cnt.most_common(1)[0][0], rel))
            c.commit()
        return ragchunk.topic_summary(chunks, [x["label"] for x in labels],
                                      top_n=8, words=words)
    except Exception:                                            # noqa: BLE001
        logger.warning("deepread 话题归类失败", exc_info=True)
        return []


# =====================================================================
#  校验 + 质检
# =====================================================================
def cos_sim(a, b):
    na = float(np.linalg.norm(a)) if a is not None else 0.0
    nb = float(np.linalg.norm(b)) if b is not None else 0.0
    if na <= 0 or nb <= 0:
        return 0.0
    return float(np.dot(a, b) / (na * nb))


def _global_span(rel, quote, cache=None):
    """引文在**原文**（规范化文本）里的全局字符区间 [s, e]；找不到返回 None。

    复核 D1：块内 span 是「去空白坐标系」的，回推原文会错位。
    这里在原文去空白后的文本里定位引文，再用字符映射还原成原文坐标。
    """
    p = os.path.join(kb.KB_DIR, (rel or "").replace("/", os.sep))
    if not os.path.isfile(p):
        return None
    if cache is not None and rel in cache:
        ds, mp = cache[rel]
    else:
        raw, _n = kb.read_doc(p)
        t = (raw or "").replace("\r\n", "\n").replace("\r", "\n")
        buf, mp = [], []
        for i, ch in enumerate(t):
            if not ch.isspace():
                buf.append(ch)
                mp.append(i)
        ds = "".join(buf)
        if cache is not None:
            cache[rel] = (ds, mp)
    q = re.sub(r"\s+", "", quote or "")
    if not q:
        return None
    k = ds.find(q)
    if k < 0:
        return None
    return [mp[k], mp[k + len(q) - 1] + 1]


def calibrate_cites(items):
    """【引用校准】一条引用（rel + 块号 idx + 引文 quote）必须能对回库里那条向量。

    四道关：
      ① 块在库里（rel + idx 查得到）；
      ② 文本 sha1 与库里记录一致（防串位）；
      ③ 引文（去空白后）确实是这块原文的子串，并回定位出它在这块里的偏移
         （span=块内去空白坐标；gspan=原文里的全局字符区间）；
      ④ 用当前向量模型重算这块文本的向量，与库里存的向量余弦 ≥ 0.99
         （库里那条向量必须真的是这段文字的向量）。
    返回每条 {"ok","rel","idx","cos","sha_ok","quote_ok","span","gspan","reason"}。
    """
    res = []
    items = list(items or [])
    if not items:
        return res
    try:
        c = ragstore.conn()
    except Exception as e:                                       # noqa: BLE001
        return [{"ok": False, "reason": "读库失败：%s" % e} for _ in items]
    got = []
    with ragstore._lock:
        for it in items:
            rel = it.get("rel") or ""
            idx = int(it.get("idx") or 0)
            r = c.execute("SELECT text, vec, sha1, s, e FROM kb_vec WHERE rel=? AND idx=?",
                          (rel, idx)).fetchone()
            got.append((rel, idx, str(it.get("quote") or ""), r))
    vecs = {}
    need = [i for i, (_a, _b, _q, r) in enumerate(got) if r and r[1]]
    if need:
        try:
            vv = ragchunk.embed_texts([got[i][3][0] or "" for i in need])
        except Exception:                                        # noqa: BLE001
            vv = None
        if vv is not None and len(vv) == len(need):
            for k, i in enumerate(need):
                vecs[i] = vv[k]
    gcache, fcache = {}, {}
    for i, (rel, idx, quote, r) in enumerate(got):
        if not r:
            res.append({"ok": False, "rel": rel, "idx": idx, "cos": 0.0,
                        "sha_ok": False, "quote_ok": False, "span": None,
                        "gspan": None, "reason": "库里没有这块"})
            continue
        text, blob, sha = r[0] or "", r[1], r[2] or ""
        sv = r[3] if len(r) > 3 else None
        ev = r[4] if len(r) > 4 else None
        sha_ok = ragstore.sha1_text(text) == sha
        q = re.sub(r"\s+", "", quote)
        tx = re.sub(r"\s+", "", text)
        quote_ok, span, gpos, gspan = True, None, None, None
        if q:
            # span 用**原文坐标**（块内偏移），gpos 是引文在原文里的全局起点（复核 D1/R6a）
            full = fcache.get(rel)
            if full is None:
                try:
                    pp = os.path.join(kb.KB_DIR, rel.replace("/", os.sep))
                    raw2, _n2 = kb.read_doc(pp) if os.path.isfile(pp) else ("", "")
                    full = (raw2 or "").replace("\r\n", "\n").replace("\r", "\n")
                except Exception:                                # noqa: BLE001
                    full = ""
                fcache[rel] = full
            block = full[int(sv):int(ev)] if (sv is not None and ev is not None and full) else ""
            k = block.find(quote) if (block and quote) else -1
            if k >= 0:
                span = [k, k + len(quote)]
                gpos = int(sv) + k
                gspan = [gpos, gpos + len(quote)]
            else:
                # 引文与原文空白不一致（如传进来的是去空白版）→ 退回按去空白文本定位
                gs = None
                try:
                    gs = _global_span(rel, quote, gcache)
                except Exception:                                # noqa: BLE001
                    gs = None
                if gs is not None and sv is not None and ev is not None:
                    if int(sv) <= gs[0] and gs[1] <= int(ev):
                        gpos = int(gs[0])
                        span = [gpos - int(sv), int(gs[1]) - int(sv)]
                        gspan = gs
                    else:
                        quote_ok = False      # 引文在原文里，但不在这一块里
                else:
                    k2 = tx.find(q)
                    quote_ok = k2 >= 0
                    span = [k2, k2 + len(q)] if k2 >= 0 else None
        cos = 0.0
        if i in vecs and blob:
            cos = cos_sim(vecs[i], ragstore.unpack_vec(blob))
        vec_ok = cos >= 0.99
        ok = bool(sha_ok and quote_ok and vec_ok)
        reason = ""
        if not sha_ok:
            reason = "文本与库里记录的 sha1 不符（疑似串位）"
        elif not quote_ok:
            reason = "引文不在该块原文里"
        elif i not in vecs:
            reason = "向量后端不可用，无法重算向量做校准"
        elif not vec_ok:
            reason = "库内向量与该块文本重算不一致（cos=%.4f）" % cos
        res.append({"ok": ok, "rel": rel, "idx": idx, "cos": round(cos, 4),
                    "sha_ok": bool(sha_ok), "quote_ok": bool(quote_ok),
                    "span": span, "gpos": gpos, "gspan": gspan, "reason": reason})
    return res


def verify_kb(sample=8):
    """向量 ↔ 文本 一一对应校验。返回 {"ok", "checks":[{name,ok,detail}], "n"}。"""
    checks = []
    ok_all = True

    def chk(name, ok, detail=""):
        nonlocal ok_all
        ok_all = ok_all and bool(ok)
        checks.append({"name": name, "ok": bool(ok), "detail": str(detail)[:200]})

    try:
        c = ragstore.conn()
        with ragstore._lock:
            rows = c.execute(
                "SELECT rel, idx, text, vec, dim, sha1, topic FROM kb_vec "
                "ORDER BY rel, idx"
            ).fetchall()
            fmap = ragstore.kb_file_map()
            topics = ragstore.kb_topics_load()
    except Exception as e:                                       # noqa: BLE001
        return {"ok": False, "checks": [{"name": "读库", "ok": False, "detail": str(e)}],
                "n": 0}

    n = len(rows)
    chk("向量库可读", True, "%d 条" % n)
    no_vec = sum(1 for r in rows if not r[3])
    chk("每条文本都有对应向量", no_vec == 0, "缺向量 %d 条" % no_vec)
    dims = {int(r[4] or 0) for r in rows if r[3]}
    chk("向量维度一致", len(dims) <= 1, "dims=%s" % sorted(dims)[:3])
    try:
        edim = int((embed.info() or {}).get("dim") or 0)
        if edim and dims:
            chk("维度与当前向量模型一致", dims == {edim},
                "库 %s / 模型 %s" % (sorted(dims), edim))
    except Exception:                                            # noqa: BLE001
        pass
    bad_sha = sum(1 for r in rows if ragstore.sha1_text(r[2] or "") != (r[5] or ""))
    chk("文本与 sha1 一一对应（防串位）", bad_sha == 0, "不一致 %d 条" % bad_sha)
    cnt = Counter(r[0] for r in rows)
    bad = [rel for rel, f in fmap.items()
           if int(f.get("n_chunks") or 0) != cnt.get(rel, 0)]
    chk("档案块数 = 实际向量行数", not bad, "不一致：%s" % (bad[:3] or "无"))

    # 丢块检查（复核 D2）：有文字的文档必须至少切出 1 块。
    # 否则「向量化失败 → 块被清成 0」时，后面所有检查都在空集上判真。
    lost = []
    for rel, f in fmap.items():
        if int(f.get("n_chunks") or 0) > 0:
            continue
        p = os.path.join(kb.KB_DIR, rel.replace("/", os.sep))
        try:
            tx, _n = kb.read_doc(p) if os.path.isfile(p) else ("", "")
        except Exception:                                        # noqa: BLE001
            lost.append(rel)
            continue
        if (tx or "").strip():
            lost.append(rel)
    chk("有文字的文档都至少切出 1 块（防丢块静默通过）", not lost,
        "丢块文档：%s" % (lost[:3] or "无"))

    # 归类：每块都要有标签，且标签在 kb_topics 里查得到类中心
    notopic = [r for r in rows if not (r[6] or "")]
    orphan = sorted({r[6] for r in rows if (r[6] or "") and r[6] not in topics})
    chk("每块都有归类标签", not notopic, "无标签 %d 块" % len(notopic))
    chk("归类标签都能查到类中心", not orphan, "孤儿标签：%s" % (orphan[:5] or "无"))

    # 块 ↔ 类中心一致（复核 D4）：每块与所属类中心的余弦必须 ≥ TOPIC_TH − 0.02
    bad_cos = []
    for r in rows:
        lb = r[6] or ""
        cen = (topics.get(lb) or {}).get("centroid")
        if cen is None or not r[3]:
            continue
        cs = cos_sim(ragstore.unpack_vec(r[3]), cen)
        if cs < ragchunk.TOPIC_TH - 0.02:
            bad_cos.append("%s#%s(%s cos=%.3f)" % (r[0], r[1], lb, cs))
    chk("块与所属类中心一致（余弦 ≥ %.2f）" % (ragchunk.TOPIC_TH - 0.02),
        not bad_cos, "偏离 %d 块：%s" % (len(bad_cos), bad_cos[:3] or "无"))

    # 归类必须是「最像的那一类」（复核 D4）：所属类中心 == 相似度最高的类中心。
    # 只看「像不像」不够 —— 被 memo 带偏到次像的类，余弦也过线。
    bad_near = []
    for r in rows:
        lb = r[6] or ""
        if not r[3] or not topics:
            continue
        v = ragstore.unpack_vec(r[3])
        best, bs = "", -2.0
        for k, tv in topics.items():
            cen = tv.get("centroid")
            if cen is None:
                continue
            cs = cos_sim(v, cen)
            if cs > bs:
                best, bs = k, cs
        if best and lb and best != lb:
            bad_near.append("%s#%s 标%s 但最像%s(%.3f)" % (r[0], r[1], lb, best, bs))
    chk("每块归类都是最像的类中心（argmax 一致）", not bad_near,
        "不符 %d 块：%s" % (len(bad_near), bad_near[:3] or "无"))

    # 偏移回定位：去空白后 text[s:e] 必须与块文本完全一致（块边界落在原文真位置）
    bad_span, miss_span, checked = 0, 0, 0
    try:
        srows = {}
        with ragstore._lock:
            for rel, idx, text, sv, ev in c.execute(
                    "SELECT rel, idx, text, s, e FROM kb_vec").fetchall():
                srows.setdefault(rel, []).append((idx, text or "", sv, ev))
        for rel, lst in srows.items():
            p = os.path.join(kb.KB_DIR, rel.replace("/", os.sep))
            if not os.path.isfile(p):
                miss_span += len(lst)
                continue
            try:
                raw, _note = kb.read_doc(p)
            except Exception:                                    # noqa: BLE001
                bad_span += max(len(lst), 1)   # 读文失败 = 校验不通过（不许当空集真）
                continue
            t = (raw or "").replace("\r\n", "\n").replace("\r", "\n")
            for _idx, text, sv, ev in lst:
                if sv is None or ev is None:
                    miss_span += 1
                    continue
                checked += 1
                if re.sub(r"\s+", "", t[int(sv):int(ev)]) != re.sub(r"\s+", "", text):
                    bad_span += 1
    except Exception:                                            # noqa: BLE001
        logger.debug("deepread 偏移校验失败", exc_info=True)
    chk("块偏移可回定位（原文 text[s:e] 去空白 == 块文本）",
        bad_span == 0 and miss_span == 0 and (checked > 0 or n == 0),
        "校验 %d 块 / 不一致 %d / 缺偏移 %d" % (checked, bad_span, miss_span))

    if rows and sample > 0:
        step = max(1, len(rows) // int(sample))
        picks = rows[::step][:int(sample)]
        items = [{"rel": r[0], "idx": int(r[1] or 0),
                  "quote": (r[2] or "")[:40]} for r in picks]
        cal = calibrate_cites(items)
        nok = sum(1 for x in cal if x.get("ok"))
        bads = [x for x in cal if not x.get("ok")][:3]
        chk("抽检：引用校准通过（引文↔块↔向量）", nok == len(cal),
            "%d/%d 通过；失败样例：%s" % (nok, len(cal), bads or "无"))
        coss = [float(x.get("cos") or 0) for x in cal if x.get("cos")]
        if coss:
            chk("抽检：库内向量与文本重算一致", min(coss) >= 0.99,
                "抽 %d 条，最小余弦 %.4f" % (len(coss), min(coss)))
    return {"ok": bool(ok_all), "checks": checks, "n": n}


def qa_kb(top_n=8):
    """模拟用户做召回质检：拿库里的块当问题去查，看能不能查回它自己。"""
    try:
        c = ragstore.conn()
        with ragstore._lock:
            rows = c.execute(
                "SELECT rel, idx, text FROM kb_vec ORDER BY rel, idx").fetchall()
    except Exception:                                            # noqa: BLE001
        return {"ok": False, "recall": 0.0, "n": 0, "hits": 0, "detail": []}
    if not rows:
        return {"ok": True, "recall": 0.0, "n": 0, "hits": 0, "detail": []}
    step = max(1, len(rows) // max(1, int(top_n)))
    picks = rows[::step][:int(top_n)]
    hits, loose, detail = 0, 0, []
    for rel, idx, text in picks:
        q = (text or "").strip()[:60]
        if not q:
            continue
        try:
            res = kb.search(q, top_k=5)
        except Exception:                                        # noqa: BLE001
            res = []
        # 精准判据：要命中**这一块**（rel + 块号都对）才算命中；
        # 只命中同一篇的别的块记为 loose（参考值，不算命中）。
        # ⚠️ 不能用 `int(r.get("chunk") or -1)`：块号 0 是 falsy，会被当成 -1 →
        # 0 号块永远判"没命中"（复核 D5）。
        chunk_hit = any((r.get("rel") == rel and r.get("chunk") is not None
                         and int(r.get("chunk")) == int(idx or 0))
                        for r in res)
        doc_hit = any(r.get("rel") == rel for r in res)
        hits += 1 if chunk_hit else 0
        loose += 1 if (chunk_hit or doc_hit) else 0
        detail.append({"rel": rel, "idx": int(idx or 0), "hit": bool(chunk_hit),
                       "doc_hit": bool(doc_hit),
                       "top": (res[0].get("rel") if res else "")})
    n = len(picks)
    return {"ok": hits == n, "recall": round(hits / float(n), 3) if n else 0.0,
            "loose_recall": round(loose / float(n), 3) if n else 0.0,
            "n": n, "hits": hits, "loose_hits": loose, "detail": detail}


# =====================================================================
#  子智能体判断 + 沙箱记账
# =====================================================================
def suggest_subagent(n_docs, n_chars, kind="kb"):
    """根据「这次要读多少」决定要不要建议派子智能体协同阅读。"""
    try:
        if kind == "kb":
            if n_docs >= 5 or n_chars >= 20000:
                return True, "要重读 %d 篇 / %d 字，超过单智能体一轮舒适区" % (n_docs, n_chars)
            return False, "要重读 %d 篇 / %d 字，主智能体一轮就能读完" % (n_docs, n_chars)
        if n_chars >= 8000:
            return True, "记忆条目 %d 字，建议分块协同核对" % n_chars
        return False, "记忆条目 %d 字，体量不大" % n_chars
    except Exception:                                            # noqa: BLE001
        return False, ""


def sandbox_record(kind, trigger, t0, steps, artifacts=None, prompt=""):
    """把这次深度阅读记进沙箱账本（用户在沙箱里能点开看）。"""
    try:
        from . import sandbox_ledger
        sandbox_ledger.record_task({
            "task_id": "deepread_%s_%d" % (kind, int(t0)),
            "prompt": prompt or ("深度阅读 · %s（%s）" % (
                "知识库" if kind == "kb" else "记忆库", trigger)),
            "steps": steps,
            "artifacts": artifacts or [],
            "t0": int(t0), "endedAt": int(time.time()),
        })
    except Exception:                                            # noqa: BLE001
        logger.warning("deepread 写沙箱账本失败", exc_info=True)


# =====================================================================
#  知识库 深度阅读 主流程
# =====================================================================
def run_kb(force=False, trigger="manual"):
    t0 = time.time()
    job = ragstore.job_start("kb")
    steps = []
    set_state("kb", running=True, phase="扫描指纹", trigger=trigger,
              started_at=t0, finished_at=0.0, error="", result=None)
    try:
        diff = diff_kb()
        todo = kb_todo(diff, force=force)
        steps.append({"kind": "plan", "label": "扫描指纹",
                      "text": "共 %d 篇：新增 %d / 改动 %d / 改名 %d / 时间变动 %d / 删除 %d" % (
                          diff["total"], len(diff["added"]), len(diff["changed"]),
                          len(diff["renamed"]), len(diff["touched"]),
                          len(diff["deleted"]))})
        set_state("kb", total_steps=len(todo) + 2, step=0)
        processed = []
        for i, f in enumerate(todo):
            set_state("kb", phase="重读 %s" % f["rel"], step=i + 1)
            try:
                r = process_kb_doc(f)
                processed.append(r)
                if r.get("error"):
                    steps.append({"kind": "error", "label": f["rel"],
                                  "text": "失败：%s" % r["error"], "red": True})
                    continue
                steps.append({"kind": "read", "label": f["rel"],
                              "text": "重读 %s：%d 字 → %d 块（%s）" % (
                                  f["rel"], r["chars"], r["chunks"],
                                  "已向量化" if r["embedded"] else "无向量后端")})
            except Exception as e:                               # noqa: BLE001
                logger.warning("deepread 处理 %s 失败", f.get("rel"), exc_info=True)
                steps.append({"kind": "error", "label": f.get("rel") or "",
                              "text": "失败：%s" % e, "red": True})
        for rel in diff.get("deleted") or []:
            ragstore.kb_delete_doc(rel)
            steps.append({"kind": "delete", "label": rel, "text": "已删除：%s" % rel})

        total_chars = sum(int(r.get("chars") or 0) for r in processed)
        sug, why = suggest_subagent(len(todo), total_chars, "kb")

        set_state("kb", phase="话题归类", step=len(todo) + 1)
        topics = apply_kb_topics()

        # ⚠️ 更新期间新写进来的内容：**先补读、再核对**（复核 D4）。
        # 原来是先 verify/reload/qa 再处理 pending —— 补进去的块既不进本轮核对，
        # 也不重新 reload，检索查不到（实测：kb.search('会议室预订规则') → []）。
        pending_processed = []

        def drain_kb_pending():
            """把更新期间写进来的待补项补读掉（最多转 3 轮），返回补了几条。

            ⚠️ 补读的文档记进 `pending_processed`，**不混进 `processed`** ——
            `processed` 的语义是「按指纹比对判定要重读的文档」。
            """
            got = 0
            for _r in range(3):
                pend = ragstore.pending_take("kb")
                if not pend:
                    break
                for p in pend:
                    try:
                        item = p.get("payload") or {}
                        name = item.get("name") or ""
                        if not name:
                            continue
                        path = kb.find_doc_path(os.path.splitext(name)[0]) or os.path.join(
                            kb.KB_DIR, name)
                        if os.path.isfile(path):
                            st = os.stat(path)
                            r = process_kb_doc({"rel": kb._rel(path), "doc_id": kb._doc_id(path),
                                                "path": path, "mtime": float(st.st_mtime),
                                                "size": int(st.st_size),
                                                "sha1": ragstore.sha1_file(path)})
                            pending_processed.append(r)
                            steps.append({"kind": "pending", "label": name,
                                          "text": "补读更新期间写入的 %s：%d 块" % (
                                              name, r["chunks"])})
                    except Exception:                            # noqa: BLE001
                        logger.warning("deepread 补处理 pending 失败", exc_info=True)
                ragstore.pending_done([p["id"] for p in pend if p.get("id")])
                got += len(pend)
            return got

        if drain_kb_pending():
            topics = apply_kb_topics()

        set_state("kb", phase="核对向量", step=len(todo) + 2)
        ver = verify_kb()
        try:
            kb.reload_from_store()        # 内存检索索引同步成 SQLite 里最新的那份
        except Exception:                                        # noqa: BLE001
            logger.warning("deepread 同步 kb 内存索引失败", exc_info=True)
        qa = qa_kb()

        # 核对 / 质检这期间又写进来的（测试场景 12 就是这种时序）→ 再补一轮并重新核对，
        # 否则那一条要等下一次深度阅读才进库。
        if drain_kb_pending():
            topics = apply_kb_topics()
            ver = verify_kb()
            try:
                kb.reload_from_store()
            except Exception:                                    # noqa: BLE001
                logger.warning("deepread 同步 kb 内存索引失败", exc_info=True)
            qa = qa_kb()

        res = {"kind": "kb", "trigger": trigger, "force": bool(force),
               "total": diff["total"], "added": len(diff["added"]),
               "changed": len(diff["changed"]), "renamed": len(diff["renamed"]),
               "touched": len(diff["touched"]), "deleted": len(diff["deleted"]),
               "unchanged": diff["unchanged"],
               "processed": processed, "pending_processed": pending_processed,
               "topics": topics,
               "verify": ver, "qa": qa,
               "suggest_subagent": bool(sug), "subagent_reason": why,
               "ms": int((time.time() - t0) * 1000),
               "finished_at": time.time()}
        # 本次有文档没读成（向量化失败等）→ 整体算失败（复核 D2：不许静默成功）
        failed_docs = [x.get("rel") for x in processed if x.get("error")]
        res["failed"] = failed_docs
        # 质检也计入 ok（复核 D2b）：召回率 < 60% 不该显示「已更新完毕」
        # 块级召回 ≥60% 算过；块级没到但同篇命中 ≥90% 也放行（相邻块顶掉时仍算找得到）
        ok = (not failed_docs) and bool(ver.get("ok")) and (
            not qa.get("n")
            or float(qa.get("recall") or 0) >= 0.6
            or float(qa.get("loose_recall") or 0) >= 0.9)
        res["ok"] = bool(ok)        # 结果里带上成败，调用方（界面 / 测试）不用再猜
        # 增量没通过（换过向量模型 / 切块算法升级 → 旧向量维度对不上）→ 自动全量重读一次：
        # 「重建索引」已并进这一个按钮，不能只做增量、把全量重建的路丢了（复核 P1）
        if not ok and not force:
            ragstore.job_finish(job, False, res, "增量未通过，自动转全量重读")
            logger.warning("深度阅读（知识库）增量未通过，自动全量重读一次")
            return run_kb(force=True, trigger=str(trigger) + ":force")
        ragstore.job_finish(job, ok, res, "" if ok else "向量核对未通过")
        sandbox_record("kb", trigger, t0, steps,
                       artifacts=[{"type": "report", "title": "深度阅读报告",
                                   "path": "data/rag_index.sqlite"}])
        set_state("kb", running=False, phase="done" if ok else "failed",
                  finished_at=time.time(), last_ok=ok, result=res,
                  error="" if ok else "向量核对未通过")
        return res
    except Exception as e:                                       # noqa: BLE001
        logger.warning("深度阅读（知识库）失败", exc_info=True)
        ragstore.job_finish(job, False, None, str(e))
        sandbox_record("kb", trigger, t0,
                       steps + [{"kind": "error", "label": "异常", "text": str(e),
                                 "red": True}])
        set_state("kb", running=False, phase="failed", finished_at=time.time(),
                  last_ok=False, error=str(e))
        return {"ok": False, "error": str(e)}


def deep_read_kb(force=False, trigger="manual", blocking=False):
    """知识库深度阅读。blocking=True 时同步跑完返回结果。"""
    with _lock:
        if _state["kb"].get("running"):
            return {"ok": False, "busy": True, "status": dict(_state["kb"])}
        _state["kb"].update(running=True, phase="启动", trigger=trigger,
                            started_at=time.time(), finished_at=0.0,
                            error="", result=None)
    if blocking:
        return run_kb(force=force, trigger=trigger)
    t = threading.Thread(target=run_kb, kwargs={"force": force, "trigger": trigger},
                         daemon=True, name="deepread-kb")
    t.start()
    return {"ok": True, "started": True, "status": status("kb")}


# =====================================================================
#  记忆库 深度阅读 主流程
# =====================================================================
def mem_items():
    """收集记忆条目（长期 + 短期），返回 [{key, level, sid, section, text}]。"""
    from . import memvec
    return list(memvec._collect_items() or [])


def verify_mem(sample=8):
    checks = []
    ok_all = True

    def chk(name, ok, detail=""):
        nonlocal ok_all
        ok_all = ok_all and bool(ok)
        checks.append({"name": name, "ok": bool(ok), "detail": str(detail)[:200]})

    try:
        c = ragstore.conn()
        with ragstore._lock:
            rows = c.execute(
                "SELECT key, scope, text, vec, dim, sha1 FROM mem_vec ORDER BY id"
            ).fetchall()
    except Exception as e:                                       # noqa: BLE001
        return {"ok": False, "checks": [{"name": "读库", "ok": False, "detail": str(e)}],
                "n": 0}
    n = len(rows)
    chk("向量库可读", True, "%d 条" % n)
    no_vec = sum(1 for r in rows if not r[3])
    chk("每条记忆都有对应向量", no_vec == 0, "缺向量 %d 条" % no_vec)
    dims = {int(r[4] or 0) for r in rows if r[3]}
    chk("向量维度一致", len(dims) <= 1, "dims=%s" % sorted(dims)[:3])
    bad_sha = sum(1 for r in rows if ragstore.sha1_text(r[2] or "") != (r[5] or ""))
    chk("文本与 sha1 一一对应", bad_sha == 0, "不一致 %d 条" % bad_sha)
    try:
        items = mem_items()
        keys = {it.get("key") for it in items}
        stale = [r[0] for r in rows if r[0] not in keys]
        chk("索引条目与当前记忆一致（无残留旧条目）", not stale,
            "残留 %d 条：%s" % (len(stale), stale[:3]))
        # 长期 / 短期归属：scope 必须能对上条目所属（长期记 level，短期记 sid）
        bad_scope = 0
        sc = {it.get("key"): (it.get("sid") or it.get("level") or "") for it in items}
        for r in rows:
            if sc.get(r[0]) is not None and str(r[1] or "") != str(sc[r[0]]):
                bad_scope += 1
        chk("长期 / 短期归属准确", bad_scope == 0, "不符 %d 条" % bad_scope)
    except Exception:                                            # noqa: BLE001
        pass
    if rows and sample > 0:
        step = max(1, len(rows) // int(sample))
        picks = rows[::step][:int(sample)]
        texts = [r[2] or "" for r in picks]
        vecs = ragchunk.embed_texts(texts)
        if vecs is not None and len(vecs) == len(picks):
            sims = [cos_sim(vecs[i], ragstore.unpack_vec(picks[i][3]))
                    for i in range(len(picks)) if picks[i][3]]
            mn = min(sims) if sims else 0.0
            chk("抽检：库内向量与记忆文本重算一致", mn >= 0.99,
                "抽 %d 条，最小余弦 %.4f" % (len(sims), mn))
        else:
            chk("抽检：库内向量与记忆文本重算一致", False, "向量后端不可用，无法抽检")
    return {"ok": bool(ok_all), "checks": checks, "n": n}


def qa_mem(top_n=8):
    """模拟用户问记忆：拿一条记忆当问题，看能不能查回它自己。"""
    try:
        from . import memvec
        c = ragstore.conn()
        with ragstore._lock:
            rows = c.execute("SELECT key, scope, text FROM mem_vec ORDER BY id").fetchall()
    except Exception:                                            # noqa: BLE001
        return {"ok": False, "recall": 0.0, "n": 0, "hits": 0, "detail": []}
    if not rows:
        return {"ok": True, "recall": 0.0, "n": 0, "hits": 0, "detail": []}
    step = max(1, len(rows) // max(1, int(top_n)))
    picks = rows[::step][:int(top_n)]
    hits, detail = 0, []
    for key, scope, text in picks:
        q = (text or "").strip()[:40]
        if not q:
            continue
        try:
            # ⚠️ 短期记忆按 sid 隔离（sid="" 等价 NO_SESSION_SID）：不带 sid 去查，
            # 短期条目永远召回不到 → 质检恒不过（实测 qa_mem 2 条短期全丢，recall=0.714）。
            res = memvec.search(q, sid=(scope if scope and scope != "长期记忆" else ""),
                                top_k=5)
        except Exception:                                        # noqa: BLE001
            res = []
        # ⚠️ memvec.search 返回的字段是 content（不是 text），也不带 key ——
        # 原来拿 key 去比永远不中，召回率恒为 0（实测踩过）。这里按内容比。
        head = (text or "").strip()[:30]
        hit = False
        for r in (res or []):
            c = str(r.get("content") or r.get("text") or "")
            if c and (c == text or c[:30] == head or head in c):
                hit = True
                break
        hits += 1 if hit else 0
        detail.append({"key": key, "hit": bool(hit)})
    n = len(picks)
    return {"ok": hits == n, "recall": round(hits / float(n), 3) if n else 0.0,
            "n": n, "hits": hits, "detail": detail}


def run_mem(force=False, trigger="manual"):
    t0 = time.time()
    job = ragstore.job_start("mem")
    steps = []
    set_state("mem", running=True, phase="收集记忆条目", trigger=trigger,
              started_at=t0, finished_at=0.0, error="", result=None)
    try:
        items = mem_items()
        texts = [str(it.get("text") or "") for it in items]
        chars = sum(len(t) for t in texts)
        sug, why = suggest_subagent(len(items), chars, "mem")
        steps.append({"kind": "plan", "label": "收集记忆条目",
                      "text": "长期 + 短期共 %d 条 / %d 字" % (len(items), chars)})

        set_state("mem", phase="向量化", step=1, total_steps=4)
        vecs = ragchunk.embed_texts(texts) if texts else None
        n = ragstore.mem_replace(
            [{"key": it.get("key"), "scope": (it.get("sid") or it.get("level") or ""),
              "text": it.get("text")} for it in items], vecs)
        steps.append({"kind": "embed", "label": "向量化",
                      "text": "写入 %d 条向量（%s）" % (
                          n, "已向量化" if vecs is not None else "无向量后端")})

        groups = []
        if vecs is not None and len(vecs):
            try:
                groups = ragchunk.group_similar(vecs, 0.86)
            except Exception:                                    # noqa: BLE001
                groups = []
        dup = [{"keys": [items[i].get("key") for i in g],
                "text": (texts[g[0]] or "")[:40]} for g in groups[:10]]

        # 更新期间新写入的记忆：先补一次，再核对（复核 D4）
        pend = ragstore.pending_take("mem")
        if pend:
            try:
                items = mem_items()
                texts = [str(it.get("text") or "") for it in items]
                chars = sum(len(t) for t in texts)
                v2 = ragchunk.embed_texts(texts) if texts else None
                n = ragstore.mem_replace(
                    [{"key": it.get("key"),
                      "scope": (it.get("sid") or it.get("level") or ""),
                      "text": it.get("text")} for it in items], v2)
                steps.append({"kind": "pending", "label": "补处理更新期间的新写入",
                              "text": "补了 %d 条待处理写入，现共 %d 条" % (len(pend), n)})
            except Exception:                                    # noqa: BLE001
                logger.warning("deepread 补处理 mem pending 失败", exc_info=True)
            ragstore.pending_done([p["id"] for p in pend if p.get("id")])

        set_state("mem", phase="核对向量", step=2)
        ver = verify_mem()
        try:
            from . import memvec
            memvec.rebuild()          # 让 memvec 的检索索引跟 SQLite 保持一致
        except Exception:                                        # noqa: BLE001
            logger.warning("deepread 同步 memvec 索引失败", exc_info=True)
        qa = qa_mem()

        # 核对 / 质检期间又写进来的记忆 → 再补一轮并重新核对（时序同知识库）
        late = ragstore.pending_take("mem")
        if late:
            try:
                items = mem_items()
                texts = [str(it.get("text") or "") for it in items]
                chars = sum(len(t) for t in texts)
                v3 = ragchunk.embed_texts(texts) if texts else None
                n = ragstore.mem_replace(
                    [{"key": it.get("key"),
                      "scope": (it.get("sid") or it.get("level") or ""),
                      "text": it.get("text")} for it in items], v3)
                ragstore.pending_done([p["id"] for p in late if p.get("id")])
                steps.append({"kind": "pending", "label": "补处理核对期间的新写入",
                              "text": "补了 %d 条" % len(late)})
                from . import memvec
                memvec.rebuild()
                ver = verify_mem()
                qa = qa_mem()
            except Exception:                                    # noqa: BLE001
                logger.warning("deepread 补处理 mem late pending 失败", exc_info=True)

        res = {"kind": "mem", "trigger": trigger, "force": bool(force),
               "items": len(items), "written": n, "chars": chars,
               "dup_groups": dup, "verify": ver, "qa": qa,
               "suggest_subagent": bool(sug), "subagent_reason": why,
               "ms": int((time.time() - t0) * 1000),
               "finished_at": time.time()}
        ok = bool(ver.get("ok")) and (not qa.get("n") or float(qa.get("recall") or 0) >= 0.6)
        ragstore.job_finish(job, ok, res, "" if ok else "向量核对未通过")
        sandbox_record("mem", trigger, t0, steps,
                       artifacts=[{"type": "report", "title": "记忆库深度阅读",
                                   "path": "data/rag_index.sqlite"}])
        set_state("mem", running=False, phase="done" if ok else "failed",
                  finished_at=time.time(), last_ok=ok, result=res,
                  error="" if ok else "向量核对未通过")
        return res
    except Exception as e:                                       # noqa: BLE001
        logger.warning("深度阅读（记忆库）失败", exc_info=True)
        ragstore.job_finish(job, False, None, str(e))
        sandbox_record("mem", trigger, t0,
                       steps + [{"kind": "error", "label": "异常", "text": str(e),
                                 "red": True}])
        set_state("mem", running=False, phase="failed", finished_at=time.time(),
                  last_ok=False, error=str(e))
        return {"ok": False, "error": str(e)}


def deep_read_mem(force=False, trigger="manual", blocking=False):
    """记忆库深度阅读。blocking=True 时同步跑完返回结果。"""
    with _lock:
        if _state["mem"].get("running"):
            return {"ok": False, "busy": True, "status": dict(_state["mem"])}
        _state["mem"].update(running=True, phase="启动", trigger=trigger,
                             started_at=time.time(), finished_at=0.0,
                             error="", result=None)
    if blocking:
        return run_mem(force=force, trigger=trigger)
    t = threading.Thread(target=run_mem, kwargs={"force": force, "trigger": trigger},
                         daemon=True, name="deepread-mem")
    t.start()
    return {"ok": True, "started": True, "status": status("mem")}


def info():
    """给前端 / 排查用的一页总览。"""
    try:
        kbst = ragstore.kb_stats()
    except Exception:                                            # noqa: BLE001
        kbst = {}
    try:
        memst = ragstore.mem_stats()
    except Exception:                                            # noqa: BLE001
        memst = {}
    return {"kb": kbst, "mem": memst, "status": status()}
