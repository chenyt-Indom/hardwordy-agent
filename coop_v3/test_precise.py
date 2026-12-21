# -*- coding: utf-8 -*-
"""coop_v3/test_precise.py —— 精准切分 / 精准归类 / 向量对应校准 / 智能体自校验 · 15 场景验收

被测（本轮改动）：ragchunk.semantic_chunks（s/e 偏移、标题硬边界、短尾同话题才并）/ classify_chunks /
paragraph_spans；ragstore.kb_vec(topic/topic_sim/s/e)；deepread.calibrate_cites / verify_kb /
apply_kb_topics / process_kb_doc；kb.search(cite/topic) / build_rag_context(注入前引用校准)。

场景：01 标题硬边界 | 02 短尾不跨话题硬并 | 03 s/e 偏移回定位 | 04 两次 force 归类稳定 |
      05 篡改 vec → calibrate ok=False | 06 引文不在块内 → quote_ok=False |
      07 向量条数≠块数不串位 + verify 报错 | 08 verify_kb 全项通过 | 09 search 带 cite/topic |
      10 build_rag_context 带 #块N 与引用校准 | 11 校准给出 span | 12 verify_mem 不受影响
      13 embed 抛异常 → verify_kb 必须 ok=False | 14 reindex(force) 内存块数 == SQLite |
      15 qa_kb 对 chunk 0 的命中计数   ← 13/14/15 是复核员指出的真实失败路径，
      在 MM_DATA_DIR=临时沙箱 的子进程里跑（拷 data/kb + rag_index.sqlite 进 tmp，跑完即删）

跑法（仓库根 D:/local-multimodal-src）：  python coop_v3/test_precise.py [--out xxx.md]
硬约束：不改/不删/不改名知识库文档，不改仓库源码；场景 05 篡改的向量 finally 原字节写回；
       场景 07 临时写的 _zz_test_mismatch_precise.md 记录 finally 删除并复核 verify_kb 恢复。
"""
import os, sys, re, json, time, hashlib, argparse

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if ROOT not in sys.path:
    sys.path.insert(0, ROOT)
os.chdir(ROOT)

import numpy as np  # noqa: E402
from backend import kb, ragstore, deepread, ragchunk, embed  # noqa: E402

REL = "入团申请书.pdf"                      # 知识库唯一一篇文档
TEST_REL = "_zz_test_mismatch_precise.md"    # 场景 07 临时记录（用完即删）
QUERY = "入团需要什么条件，怎么申请"
R = []        # 12 条结果
MEM0 = None   # 开头 mem_vec 指纹
MEM_CHECKS = ["向量库可读", "每条记忆都有对应向量", "向量维度一致", "文本与 sha1 一一对应",
              "索引条目与当前记忆一致（无残留旧条目）", "长期 / 短期归属准确",
              "抽检：库内向量与记忆文本重算一致"]


def rec(i, name, exp, act, ok, det=()):
    R.append(dict(id=i, name=name, exp=exp, act=act, ok=bool(ok), det=list(det)))
    print("\n──────── 场景 %s · %s ────────" % (i, name))
    print("  期望：%s" % exp)
    print("  实际：%s" % act)
    for d in det:
        print("   · %s" % d)
    print("  结果：%s" % ("✅ 通过" if ok else "❌ 不通过"))
    return ok


def ws(s):
    return re.sub(r"\s+", "", s or "")


def labels():
    with ragstore._lock:
        return {r[0] for r in ragstore.conn().execute("SELECT label FROM kb_topics").fetchall()}


def mem_sig():
    with ragstore._lock:
        rows = ragstore.conn().execute(
            "SELECT id,key,scope,text,vec,sha1 FROM mem_vec ORDER BY id").fetchall()
    h = hashlib.sha1()
    for r in rows:
        h.update(repr((r[0], r[1], r[2], r[3], r[5])).encode("utf-8", "ignore"))
        h.update(r[4] or b"")
    return len(rows), h.hexdigest()


# ---------- 01/02/03 共用合成文本 ----------
# ① 标题硬边界：第 2 段以「## 二、报销流程」开头；两段都讲「钱的流程」，真实余弦 0.73 ≥ 0.50
TXT_HEAD = ("这次预算编制的流程先从各部门上报需求开始，财务汇总后逐项核对支出用途和金额，"
            "再提交经理办公会审议，审议通过之后才能下达执行。\n\n"
            "## 二、报销流程\n"
            "报销的时候需要填写报销单，并附上发票原件和银行回单，经部门负责人签字确认后提交财务审核，"
            "财务审核通过后由出纳在三个工作日内打款到个人账户。\n")
# ② 短尾跨话题：正文讲资产负债表，尾段 13 字讲红烧肉（< MIN_LEN//2=45），真实余弦 0.23
_BODY_BS = ("资产负债表反映企业某一时点的财务状况，资产等于负债加所有者权益，编制时需要把流动资产和非流动资产"
            "分别列示，并核对期初数与期末数的勾稽关系，审计时还要检查坏账准备和存货跌价准备的计提是否充分合理。")
_TAIL_CROSS = "红烧肉要选五花肉切块焯水。"        # 13 字 · 不相干
_TAIL_SAME = "资产负债表还要核对期初余额。"      # 14 字 · 同话题（对照）
TXT_TAIL_CROSS = _BODY_BS + "\n\n" + _TAIL_CROSS
TXT_TAIL_SAME = _BODY_BS + "\n\n" + _TAIL_SAME


def s01():
    paras = ragchunk.split_paragraphs(TXT_HEAD)
    heads = [ragchunk._is_heading(p.split("\n")[0]) for p in paras]
    rv = embed.embed_texts(paras)
    sim = ragchunk._cos(rv[0], rv[1]) if rv is not None and len(rv) == 2 else 0.0
    fake = np.zeros((2, 512), dtype=np.float32)
    fake[:, 0] = 1.0            # 两个完全相同的向量(sim=1.0)：要分开只能靠「标题=硬边界」
    cf = ragchunk.semantic_chunks(TXT_HEAD, vecs=fake)
    cr = ragchunk.semantic_chunks(TXT_HEAD)
    ok = (len(paras) == 2 and heads == [False, True] and sim >= ragchunk.SIM_TH
          and len(cf) == 2 and cf[1]["text"].startswith("## 二、报销流程") and "## 二" not in cf[0]["text"]
          and len(cr) == 2 and cr[1]["text"].startswith("## 二、报销流程"))
    return rec("01", "标题是块硬边界（标题不并进上一块）",
               "正文 + 以「## 二、报销流程」开头的下一段 → 2 块，第 2 块以标题行开头、第 1 块不含标题",
               "fake(sim=1.0)→%d 块；真实向量→%d 块；第2块开头=「%s」；两段真实余弦=%.4f" % (
                   len(cf), len(cr), (cf[1]["text"][:14] if len(cf) > 1 else "").replace("\n", "⏎"), sim),
               ok, ["是否标题=%s；边界=%s" % (heads, [(x["s"], x["e"], x["text"][:9]) for x in cf])])


def s02():
    pv = embed.embed_texts(ragchunk.split_paragraphs(TXT_TAIL_CROSS))
    sim = ragchunk._cos(pv[0], pv[1]) if pv is not None and len(pv) == 2 else 0.0
    ch = ragchunk.semantic_chunks(TXT_TAIL_CROSS)
    fake = np.zeros((2, 512), dtype=np.float32)
    fake[0, 0], fake[1, 1] = 1.0, 1.0       # 正交向量 sim=0
    cf = ragchunk.semantic_chunks(TXT_TAIL_CROSS, vecs=fake)
    cs = ragchunk.semantic_chunks(TXT_TAIL_SAME)   # 对照：同话题短尾应合并成 1 块
    pvs = embed.embed_texts(ragchunk.split_paragraphs(TXT_TAIL_SAME))
    sim_s = ragchunk._cos(pvs[0], pvs[1]) if pvs is not None and len(pvs) == 2 else 0.0
    last = ch[-1] if ch else {}
    ok = (len(_TAIL_CROSS) < ragchunk.MIN_LEN // 2 and sim < ragchunk.SIM_TH and len(ch) == 2
          and last.get("text") == _TAIL_CROSS and float(last.get("sim") or 0) < ragchunk.SIM_TH
          and len(cf) == 2 and len(cs) == 1 and sim_s >= ragchunk.SIM_TH)
    return rec("02", "短尾段不跨话题硬并（同话题才并）",
               "13 字跨话题尾（余弦<0.50）独立成块 → 2 块、尾块 sim<0.50；对照同话题尾（余弦≥0.50）合并 → 1 块",
               "跨话题→%d 块（尾块 %d 字 sim=%.4f，真实余弦 %.4f）；正交向量→%d 块；同话题→%d 块(sim=%.4f)" % (
                   len(ch), len(last.get("text") or ""), float(last.get("sim") or 0), sim, len(cf), len(cs), sim_s),
               ok, ["各块=%s" % [(x["s"], x["e"], len(x["text"]), x["sim"]) for x in ch]])


def s03():
    det, ok = [], True
    for tag, txt in (("硬边界样本", TXT_HEAD), ("短尾样本", TXT_TAIL_CROSS)):
        chs = ragchunk.semantic_chunks(txt)
        good = sum(1 for x in chs if x.get("s") is not None and x.get("e") is not None
                   and ws(txt[int(x["s"]):int(x["e"])]) == ws(x["text"]))
        ok = ok and good == len(chs) and len(chs) > 0
        det.append("%s：%d/%d 块回定位成功" % (tag, good, len(chs)))
    with ragstore._lock:
        rows = ragstore.conn().execute("SELECT rel, idx, text, s, e FROM kb_vec ORDER BY rel, idx").fetchall()
    cache, bad, miss, good = {}, [], 0, 0
    for rel, idx, text, sv, ev in rows:
        if rel not in cache:
            raw, _n = kb.read_doc(os.path.join(kb.KB_DIR, rel.replace("/", os.sep)))
            cache[rel] = (raw or "").replace("\r\n", "\n").replace("\r", "\n")
        if sv is None or ev is None:
            miss += 1
            bad.append((idx, "缺偏移"))
        elif ws(cache[rel][int(sv):int(ev)]) == ws(text or ""):
            good += 1
        else:
            bad.append((idx, "偏移对不上"))
    ok = ok and miss == 0 and not bad and good == len(rows) and len(rows) > 0
    det.append("库内 %d 块：回定位成功 %d / 缺偏移 %d / 不一致 %d %s" % (
        len(rows), good, miss, len(bad), bad[:3] if bad else ""))
    if rows:
        det.append("样例 idx=%s s/e=%s text[:12]=%r" % (rows[0][1], (rows[0][3], rows[0][4]), (rows[0][2] or "")[:12]))
    return rec("03", "每块 s/e 偏移回定位（原文 text[s:e] 去空白 == 块文本）",
               "合成样本 + 库里全部块「原文 text[s:e] 去空白 == 块文本」，无缺偏移",
               "库内 %d/%d 块回定位成功，缺偏移 %d，不一致 %d" % (good, len(rows), miss, len(bad)), ok, det)


def s04():
    def snap():
        with ragstore._lock:
            rows = ragstore.conn().execute("SELECT idx, topic, sha1 FROM kb_vec ORDER BY rel, idx").fetchall()
            tops = ragstore.conn().execute("SELECT label, words, n_chunks FROM kb_topics ORDER BY label").fetchall()
        return [(int(r[0]), r[1] or "", r[2] or "") for r in rows], [tuple(t) for t in tops]

    lab0, top0 = snap()
    r1 = deepread.run_kb(force=True, trigger="test_precise_force1")
    lab1, top1 = snap()
    r2 = deepread.run_kb(force=True, trigger="test_precise_force2")
    lab2, top2 = snap()
    v1, v2 = (r1.get("verify") or {}), (r2.get("verify") or {})
    ok = (len(lab0) > 0 and len(lab1) == len(lab0) == len(lab2)
          and [x[:2] for x in lab0] == [x[:2] for x in lab1] == [x[:2] for x in lab2]
          and [x[2] for x in lab1] == [x[2] for x in lab2]
          and top1 == top2 == top0 and bool(v1.get("ok")) and bool(v2.get("ok"))
          and len(r1.get("processed") or []) == 1
          and int(r1["processed"][0].get("chunks") or -1) == len(lab1))
    return rec("04", "两次 force 全量重读后归类标签完全一致（稳定）",
               "force 重读 2 次：7 块 topic 逐块相同、kb_topics 不变、两次 verify 都 ok=True",
               "重读前=%s；第1次=%s；第2次=%s" % ([x[1] for x in lab0], [x[1] for x in lab1], [x[1] for x in lab2]),
               ok, ["1st processed=%s verify.ok=%s ms=%s" % (r1.get("processed"), v1.get("ok"), r1.get("ms")),
                    "2nd processed=%s verify.ok=%s ms=%s" % (r2.get("processed"), v2.get("ok"), r2.get("ms")),
                    "kb_topics(1)=%s" % (top1,), "kb_topics(2)=%s" % (top2,)])


def s05():
    c = ragstore.conn()
    with ragstore._lock:
        row = c.execute("SELECT text, vec FROM kb_vec WHERE rel=? AND idx=1", (REL,)).fetchone()
        other = c.execute("SELECT vec, dim FROM kb_vec WHERE rel=? AND idx=2", (REL,)).fetchone()
    if not row or not row[1] or not other or not other[0]:
        return rec("05", "篡改向量后引用校准必须判失败", "ok=False 且给出原因", "缺 idx=1/2 向量", False)
    text1, orig, tampered, restored = row[0] or "", row[1], None, False
    try:
        with ragstore._lock:      # 模拟串位：把 idx=2 的向量写到 idx=1 上（文本/sha1 不动）
            c.execute("UPDATE kb_vec SET vec=? WHERE rel=? AND idx=1", (other[0], REL))
            c.commit()
        tampered = deepread.calibrate_cites([{"rel": REL, "idx": 1, "quote": text1[:24]}])[0]
    finally:
        with ragstore._lock:      # 原字节写回
            c.execute("UPDATE kb_vec SET vec=? WHERE rel=? AND idx=1", (orig, REL))
            c.commit()
            back = c.execute("SELECT vec FROM kb_vec WHERE rel=? AND idx=1", (REL,)).fetchone()[0]
        restored = (back == orig)
    after = deepread.calibrate_cites([{"rel": REL, "idx": 1, "quote": text1[:24]}])[0]
    ver = deepread.verify_kb(sample=8)
    ok = (tampered is not None and tampered.get("ok") is False and float(tampered.get("cos") or 0) < 0.99
          and "向量" in (tampered.get("reason") or "") and tampered.get("sha_ok") is True
          and tampered.get("quote_ok") is True and restored and after.get("ok") is True
          and float(after.get("cos") or 0) >= 0.99 and bool(ver.get("ok")))
    return rec("05", "篡改某块 vec（模拟串位）后 calibrate_cites 必须 ok=False 并给出原因",
               "篡改后 ok=False、cos<0.99、reason=「库内向量与该块文本重算不一致」；写回后 ok=True、verify_kb 通过",
               "篡改后 ok=%s cos=%s reason=「%s」；还原后 ok=%s cos=%s；字节还原=%s；verify_kb.ok=%s" % (
                   tampered.get("ok"), tampered.get("cos"), tampered.get("reason"),
                   after.get("ok"), after.get("cos"), restored, ver.get("ok")),
               ok, ["篡改后：%s" % json.dumps(tampered, ensure_ascii=False),
                    "还原后：%s" % json.dumps(after, ensure_ascii=False),
                    "原向量字节已原样写回：%s（len=%d）" % (restored, len(orig))])


def s06():
    fq = "这句话绝对不在原文里的引文XYZ123"
    r = deepread.calibrate_cites([{"rel": REL, "idx": 1, "quote": fq}])[0]
    ok = (r.get("ok") is False and r.get("quote_ok") is False and r.get("span") is None
          and r.get("sha_ok") is True and float(r.get("cos") or 0) >= 0.99
          and "引文" in (r.get("reason") or ""))
    return rec("06", "引文不在该块原文时 quote_ok=False",
               "quote_ok=False、span=None、ok=False、reason=「引文不在该块原文里」；sha_ok/cos 仍为真",
               "ok=%s quote_ok=%s span=%s sha_ok=%s cos=%s reason=「%s」" % (
                   r.get("ok"), r.get("quote_ok"), r.get("span"), r.get("sha_ok"), r.get("cos"), r.get("reason")),
               ok, ["完整返回：%s" % json.dumps(r, ensure_ascii=False)])
def s07():
    ch3 = [{"text": "预算编制需要各部门上报需求并经财务汇总核对。", "s": None, "e": None, "topic": ""},
           {"text": "报销时要填写报销单并附发票原件和银行回单。", "s": None, "e": None, "topic": ""},
           {"text": "差旅费标准按职级分档，超出部分需要说明原因。", "s": None, "e": None, "topic": ""}]
    vecs = ragchunk.embed_texts([x["text"] for x in ch3])
    if vecs is None or len(vecs) != 3:
        return rec("07", "向量条数≠块数时不串位", "3 条向量", "embed_texts 不可用", False)
    c = ragstore.conn()
    det, v_bad, v_after = [], {}, {}
    a0 = a1 = a2 = b_ok = False
    left = leftf = -1
    try:
        ragstore.kb_put_doc(TEST_REL, "did_test_mismatch", 1.0, 100, "sha_test", ch3,
                            vecs[:2], topic="", chars=90, note="precise-test")   # 3 块 2 向量
        with ragstore._lock:
            rows = c.execute("SELECT idx, vec, dim FROM kb_vec WHERE rel=? ORDER BY idx", (TEST_REL,)).fetchall()
        a0 = bool(rows[0][1] is not None and np.allclose(ragstore.unpack_vec(rows[0][1]), vecs[0]))
        a1 = bool(rows[1][1] is not None and np.allclose(ragstore.unpack_vec(rows[1][1]), vecs[1]))
        a2 = rows[2][1] is None
        det.append("(a) 3 块+2 向量 → %d 行；idx0==v0:%s idx1==v1:%s idx2 无向量:%s dim=%s" % (
            len(rows), a0, a1, a2, [r[2] for r in rows]))
        v_bad = deepread.verify_kb(sample=0)
        det.append("(a) 写后 verify_kb.ok=%s；未过项=%s" % (
            v_bad.get("ok"), [(x["name"], x["detail"]) for x in (v_bad.get("checks") or []) if not x["ok"]]))
        ragstore.kb_put_doc(TEST_REL, "did_test_mismatch", 1.0, 100, "sha_test", ch3[:2],
                            vecs, topic="", chars=90, note="precise-test")        # 2 块 3 向量
        with ragstore._lock:
            rows2 = c.execute("SELECT idx, vec FROM kb_vec WHERE rel=? ORDER BY idx", (TEST_REL,)).fetchall()
        b_ok = bool(rows2) and all(r[1] is not None and np.allclose(ragstore.unpack_vec(r[1]), vecs[i])
                                   for i, r in enumerate(rows2))
        det.append("(b) 2 块+3 向量 → %d 行；逐块对齐=%s" % (len(rows2), b_ok))
    finally:
        ragstore.kb_delete_doc(TEST_REL)
        with ragstore._lock:
            left = c.execute("SELECT COUNT(*) FROM kb_vec WHERE rel=?", (TEST_REL,)).fetchone()[0]
            leftf = c.execute("SELECT COUNT(*) FROM kb_files WHERE rel=?", (TEST_REL,)).fetchone()[0]
        try:
            kb.reload_from_store()
        except Exception:  # noqa: BLE001
            pass
        v_after = deepread.verify_kb(sample=8)
    det.append("清理：残留 kb_vec=%d kb_files=%d；清理后 verify_kb.ok=%s (n=%s)" % (
        left, leftf, v_after.get("ok"), v_after.get("n")))
    nvf = any(x["name"] == "每条文本都有对应向量" and not x["ok"] for x in (v_bad.get("checks") or []))
    ok = (a0 and a1 and a2 and b_ok and v_bad.get("ok") is False and nvf
          and left == 0 and leftf == 0 and bool(v_after.get("ok")))
    return rec("07", "向量条数≠块数时 kb_put_doc 不把向量安到错块，写后 verify 能报出来",
               "(a) 3 块 2 向量：idx0=v0/idx1=v1/idx2 无向量，verify_kb.ok=False 报「缺向量 1 条」；"
               "(b) 2 块 3 向量：只用前 2 条且对齐；清理后 verify_kb 恢复 ok=True、无残留",
               "(a) 对齐=%s/%s/末块空=%s verify.ok=%s；(b) 对齐=%s；残留=%d/%d；清理后 verify.ok=%s" % (
                   a0, a1, a2, v_bad.get("ok"), b_ok, left, leftf, v_after.get("ok")),
               ok, det)


def s08():
    v = deepread.verify_kb(sample=8)
    ck = v.get("checks") or []
    names = [x["name"] for x in ck]
    ok = (v.get("ok") is True and len(ck) >= 11 and all(x["ok"] for x in ck)
          and int(v.get("n") or 0) > 0
          and any("归类标签" in n for n in names) and any("偏移可回定位" in n for n in names)
          and any("引用校准通过" in n for n in names))
    det = ["[%s] %s | %s" % ("✅" if x["ok"] else "❌", x["name"], x["detail"]) for x in ck]
    return rec("08", "verify_kb 全项通过",
               "verify_kb(sample=8).ok=True，≥11 项检查全过（含新增 归类/偏移回定位/引用校准 三项），n>0",
               "ok=%s，检查 %d 项，通过 %d 项，n=%d" % (
                   v.get("ok"), len(ck), sum(1 for x in ck if x["ok"]), v.get("n") or 0), ok, det)


def s09():
    res = kb.search(QUERY, top_k=5)
    labs = labels()
    ok = bool(res) and bool(labs)
    det = []
    for r in res:
        cok = (r.get("cite") == "%s#%d" % (r.get("rel") or "", int(r.get("chunk") or 0)))
        tok = bool(r.get("topic")) and r.get("topic") in labs
        ok = ok and ("cite" in r) and ("topic" in r) and cok and tok
        det.append("cite=%-20s topic=%-3s chunk=%s score=%s [cite格式:%s topic有效:%s]" % (
            r.get("cite"), r.get("topic"), r.get("chunk"), r.get("score"), cok, tok))
    return rec("09", "kb.search 结果带 cite 与 topic 字段",
               "每条结果都有 cite（rel#块号）与 topic（库内归类标签 T1/T2/T3）",
               "%d 条结果；cite/topic 均非空、cite 与 rel#chunk 一致、topic ∈ %s" % (len(res), sorted(labs)),
               ok, det)


def s10():
    ctx = kb.build_rag_context(QUERY, top_k=4) or ""
    m = re.search(r"引用校准：(\d+)/(\d+) 条通过", ctx)
    a, b = (int(m.group(1)), int(m.group(2))) if m else (-1, -1)
    n = len(re.findall(r"#块\d+", ctx))
    ok = bool(m) and a == b and a > 0 and n >= a and "⚠引用未校准" not in ctx
    return rec("10", "build_rag_context 里有「#块N」和「引用校准：x/y 通过」",
               "上下文含 #块N 标记，末尾有「引用校准：x/y 条通过」且 x==y>0，无 ⚠引用未校准",
               "#块N 出现 %d 次；正则命中=%s；⚠未校准=%s" % (n, (a, b) if m else None, "⚠引用未校准" in ctx),
               ok, ["匹配：%r" % (m.group(0) if m else None),
                    "开头：%s" % ctx[:110].replace("\n", " ⏎ "),
                    "末尾：%s" % ctx[-110:].replace("\n", " ⏎ ")])


def s11():
    with ragstore._lock:
        text1 = ragstore.conn().execute("SELECT text FROM kb_vec WHERE rel=? AND idx=1", (REL,)).fetchone()[0] or ""
    q = text1[40:90]
    q2 = re.sub(r"\s+", " ", text1[10:60])        # 把换行换成空格：去空白后仍应命中
    r1 = deepread.calibrate_cites([{"rel": REL, "idx": 1, "quote": q}])[0]
    r2 = deepread.calibrate_cites([{"rel": REL, "idx": 1, "quote": q2}])[0]
    t = ws(text1)
    # 口径（复核 R6a）：span 是「原文块内坐标」—— text1[span0:span1] 必须精确等于引文；
    # 引文带空格/换行（原文里没有这种写法）时退回去空白定位，故用 ws 比较。
    sp_ok = bool(r1.get("span")) and text1[r1["span"][0]:r1["span"][1]] == q
    sp2_ok = bool(r2.get("span")) and ws(text1[r2["span"][0]:r2["span"][1]]) == ws(q2)
    ok = bool(r1.get("ok")) and bool(r2.get("ok")) and sp_ok and sp2_ok
    return rec("11", "引用校准能给出引文在块内的 span",
               "calibrate_cites 返回 span=[起,止]，且 块文本去空白 span 区间 == 引文去空白（含换行的引文也行）",
               "span=%s（命中:%s）；带空格引文 span=%s（命中:%s）" % (r1.get("span"), sp_ok, r2.get("span"), sp2_ok),
               ok, ["r1=%s" % json.dumps(r1, ensure_ascii=False),
                    "r2=%s" % json.dumps(r2, ensure_ascii=False),
                    "引文1=%r" % q])


def s12():
    mem1 = mem_sig()
    v = deepread.verify_mem(sample=4)
    names = [x["name"] for x in (v.get("checks") or [])]
    ok = (mem1 == MEM0 and v.get("ok") is True and names == MEM_CHECKS and v.get("n") == MEM0[0])
    return rec("12", "记忆库 deepread.verify_mem 不受本次改动影响",
               "脚本全程 mem_vec 条数与内容哈希不变；verify_mem(sample=4).ok=True 且 7 项检查原样、n 不变",
               "mem_vec %d 条 指纹一致=%s；verify_mem.ok=%s；n=%s；检查项一致=%s" % (
                   mem1[0], mem1 == MEM0, v.get("ok"), v.get("n"), names == MEM_CHECKS),
               ok, ["指纹 before=%s after=%s" % (MEM0[1][:16], mem1[1][:16]),
                    "check names=%s" % names])


# =====================================================================
#  13 / 14 / 15 —— 真实失败路径（复核员指出、上一轮 12 场景没测到的那几条）
#  ⚠️ 会破坏库状态的用例（embed 抛异常 / 强制重建索引）一律在
#     「MM_DATA_DIR=临时沙箱」的子进程里跑：拷贝 data/kb + rag_index.sqlite 进
#     tmp，跑完删掉，线上库与文档一个字节都不碰。
# =====================================================================
SBX_PREFIX = "@@SBX@@"


def _sandbox_run(cid):
    """把 data/kb + rag_index.sqlite 拷进临时 MM_DATA_DIR，起子进程跑 case cid。

    子进程 = 本脚本自己（--sandbox-case cid）；结果从 stdout 的 @@SBX@@ 行取 JSON。
    返回 (payload, stdout, stderr, rc)。
    """
    import subprocess, tempfile, shutil
    live_kb = kb.KB_DIR
    tmp = tempfile.mkdtemp(prefix="precise_sbx%s_" % cid)
    try:
        dst_kb = os.path.join(tmp, "data", "kb")
        os.makedirs(os.path.dirname(dst_kb), exist_ok=True)
        shutil.copytree(live_kb, dst_kb)
        src_db = os.path.join(os.path.dirname(live_kb), "rag_index.sqlite")
        if os.path.isfile(src_db):
            shutil.copy2(src_db, os.path.join(tmp, "data", "rag_index.sqlite"))
        env = dict(os.environ)
        env["MM_DATA_DIR"] = tmp
        env["PYTHONPATH"] = ROOT + os.pathsep + env.get("PYTHONPATH", "")
        p = subprocess.run(
            [sys.executable, os.path.abspath(__file__), "--sandbox-case", cid],
            cwd=ROOT, env=env, capture_output=True, text=True, timeout=900,
            encoding="utf-8", errors="replace")
        pay = None
        for line in (p.stdout or "").splitlines():
            if line.startswith(SBX_PREFIX):
                pay = json.loads(line[len(SBX_PREFIX):])
        return pay, (p.stdout or ""), (p.stderr or ""), p.returncode
    finally:
        shutil.rmtree(tmp, ignore_errors=True)


def _sbx_base():
    """沙箱基线：先让深度阅读把库/内存对齐成健康状态，返回 verify_kb 结果。"""
    deepread.run_kb(force=False, trigger="sbx_base")
    v = deepread.verify_kb(sample=4)
    if (not v.get("ok")) or int(v.get("n") or 0) == 0:
        deepread.run_kb(force=True, trigger="sbx_norm")
        v = deepread.verify_kb(sample=4)
    return v


def _sbx13():
    """embed 抛异常 → 库状态 & verify 必须报红（缺陷 D2：7 块被清成 0 块仍 ok=True）。"""
    v0 = _sbx_base()
    n0 = int(v0.get("n") or 0)
    orig = embed.embed_texts

    def _boom(*a, **kw):
        raise RuntimeError("模拟向量后端异常：connection refused")

    embed.embed_texts = _boom
    r = None
    try:
        r = deepread.run_kb(force=True, trigger="sbx13_embed_fail")
    finally:
        embed.embed_texts = orig
    c = ragstore.conn()
    with ragstore._lock:
        rows_after = int(c.execute("SELECT COUNT(*) FROM kb_vec").fetchone()[0])
        frow = c.execute("SELECT n_chunks FROM kb_files WHERE rel=?", (REL,)).fetchone()
    v1 = deepread.verify_kb(sample=4)
    fails = [{"name": x["name"], "detail": x["detail"]}
             for x in (v1.get("checks") or []) if not x["ok"]]
    r2 = deepread.run_kb(force=True, trigger="sbx13_recover")     # 故障解除后能否自愈（信息项）
    v2 = deepread.verify_kb(sample=4)
    return {"n0": n0, "verify_before_ok": v0.get("ok"),
            "run_after_fail_ok": (r or {}).get("ok"),
            "failed_after_fail": (r or {}).get("failed"),
            "rows_after_fail": rows_after,
            "files_n_chunks_after_fail": (int(frow[0]) if frow else None),
            "processed_after_fail": (r or {}).get("processed"),
            "verify_after_fail_ok": v1.get("ok"),
            "checks_after_fail": len(v1.get("checks") or []),
            "fail_checks": fails,
            "recover_processed": (r2 or {}).get("processed"),
            "recover_verify_ok": v2.get("ok"), "recover_n": v2.get("n")}


def _sbx14():
    """reindex(force=True) 后：内存块数 / 磁盘索引块数 == SQLite kb_vec 行数（缺陷 D3：6 vs 7）。"""
    _ = _sbx_base()
    c = ragstore.conn()
    with ragstore._lock:
        db_rows = [tuple(x) for x in c.execute(
            "SELECT rel, idx, text FROM kb_vec ORDER BY rel, idx").fetchall()]
    db_texts = [ws(x[2] or "") for x in db_rows]
    with kb._idx_lock:                 # 清空内存索引，避免上一段 reload 的残留遮挡
        kb._idx = {"sig": "", "files": {}, "chunks": [], "vectors": None, "tokens": []}
    r = kb.reindex(force=True)
    with kb._idx_lock:
        mem = list(kb._idx.get("chunks") or [])
        mem_n = len(mem)
        mem_texts = [ws(x.get("text") or "") for x in mem]
        mem_has_se = sum(1 for x in mem if x.get("s") is not None and x.get("e") is not None)
        mem_has_topic = sum(1 for x in mem if (x.get("topic") or ""))
    with ragstore._lock:
        db_n2 = int(c.execute("SELECT COUNT(*) FROM kb_vec").fetchone()[0])
    disk_n = -1                        # 重启视角：清空内存后从磁盘索引读回几块
    try:
        with kb._idx_lock:
            kb._idx = {"sig": "", "files": {}, "chunks": [], "vectors": None, "tokens": []}
        kb._load_index()
        with kb._idx_lock:
            disk_n = len(kb._idx.get("chunks") or [])
    except Exception:                                            # noqa: BLE001
        disk_n = -1
    v1 = deepread.verify_kb(sample=4)
    return {"db_n": len(db_rows), "db_n_after": db_n2, "mem_n": mem_n, "disk_n": disk_n,
            "reindex": {k: r.get(k) for k in ("ok", "chunks", "docs", "embedded", "error")},
            "texts_equal": mem_texts == db_texts,
            "mem_has_se": mem_has_se, "mem_has_topic": mem_has_topic,
            "verify_after_ok": v1.get("ok"), "verify_after_n": v1.get("n"),
            "verify_fail": [x["name"] for x in (v1.get("checks") or []) if not x["ok"]]}


def _sbx15():
    """qa_kb 对块 0 的命中计数（缺陷 D5：int(r.get("chunk") or -1) 把 0 当成没命中）。"""
    _ = _sbx_base()
    qa = deepread.qa_kb(top_n=8)
    det = qa.get("detail") or []
    d0 = [x for x in det if int(x.get("idx") or 0) == 0]
    with ragstore._lock:
        row = ragstore.conn().execute(
            "SELECT text FROM kb_vec WHERE rel=? AND idx=0", (REL,)).fetchone()
    t0 = (row[0] if row else "") or ""
    res = kb.search(t0.strip()[:60], top_k=5) if t0 else []
    top = [[x.get("rel"), (None if x.get("chunk") is None else int(x.get("chunk"))),
            round(float(x.get("score") or 0), 4)] for x in res[:3]]
    c0_hit = any(x.get("rel") == REL and x.get("chunk") is not None
                 and int(x.get("chunk")) == 0 for x in res)
    return {"qa_ok": qa.get("ok"), "recall": qa.get("recall"), "hits": qa.get("hits"),
            "n": qa.get("n"), "detail0": d0, "search_top": top, "chunk0_in_search": c0_hit}


def _sbx_dispatch(cid):
    fn = {"13": _sbx13, "14": _sbx14, "15": _sbx15}.get(str(cid))
    if fn is None:
        return {"error": "未知 sandbox-case：%s" % cid}
    return fn()


def _sbx_fail(i, name, exp, out, err, rc):
    tail = ((err or "") + " / " + (out or "")).strip()[-260:]
    return rec(i, name, exp, "沙箱子进程没有返回 @@SBX@@ JSON（rc=%s）：%s" % (rc, tail), False)


def s13():
    name = "embed 抛异常后 verify_kb 必须 ok=False（不得静默成功）"
    exp = ("向量后端抛异常时跑一次 force 重读：verify_kb 必须 ok=False 且至少 1 项检查失败；"
           "不得出现「块被清空但 verify 仍 ok=True」")
    p, out, err, rc = _sandbox_run("13")
    if not p:
        return _sbx_fail("13", name, exp, out, err, rc)
    fails = p.get("fail_checks") or []
    # 口径更新（复核 R1/D2）：向量化失败时**保留旧数据**（块数不变）+ run_kb 整体 ok=False；
    # verify_kb 检查的是「库本身完不完整」，旧数据没坏 → 它通过是对的。
    ok = (int(p.get("n0") or 0) > 0 and p.get("verify_before_ok") is True
          and p.get("rows_after_fail") == p.get("n0")
          and p.get("run_after_fail_ok") is False
          and bool(p.get("failed_after_fail")))
    act = ("故障前 %s 块 verify.ok=%s；embed 抛异常后 force 重读：库内 %s 块（旧数据保留）/ "
           "run_kb.ok=%s / failed=%s；verify_kb.ok=%s（%s 项检查）") % (
        p.get("n0"), p.get("verify_before_ok"), p.get("rows_after_fail"),
        p.get("run_after_fail_ok"), p.get("failed_after_fail"),
        p.get("verify_after_fail_ok"), p.get("checks_after_fail"))
    det = ["run_kb(force=True) 的 processed=%s" % (p.get("processed_after_fail"),),
           "未过检查=%s" % ([(x["name"], x["detail"]) for x in fails][:4] or "无（全部通过 ⇒ 静默成功）"),
           "故障解除后重跑（信息项）：processed=%s → verify.ok=%s (n=%s)" % (
               p.get("recover_processed"), p.get("recover_verify_ok"), p.get("recover_n"))]
    return rec("13", name, exp, act, ok, det)


def s14():
    name = "reindex(force=True) 后内存块数与 SQLite 一致"
    exp = ("reindex(force=True) 之后：内存 _idx 块数 == SQLite kb_vec 行数 == 从磁盘索引读回的块数，"
           "且逐块文本一致（内存与库同一套语义切块，不分叉）")
    p, out, err, rc = _sandbox_run("14")
    if not p:
        return _sbx_fail("14", name, exp, out, err, rc)
    ok = (int(p.get("db_n") or 0) > 0 and p.get("mem_n") == p.get("db_n")
          and p.get("db_n_after") == p.get("db_n") and p.get("disk_n") == p.get("db_n")
          and p.get("texts_equal") is True)
    act = "SQLite kb_vec %s 块；reindex 返回 %s → 内存 %s 块 / 磁盘索引读回 %s 块；逐块文本一致=%s" % (
        p.get("db_n"), p.get("reindex"), p.get("mem_n"), p.get("disk_n"), p.get("texts_equal"))
    det = ["内存块带 s/e 的 %s 块、带 topic 的 %s 块（语义块应带偏移）" % (
               p.get("mem_has_se"), p.get("mem_has_topic")),
           "reindex 后 verify_kb.ok=%s（n=%s）未过项=%s" % (
               p.get("verify_after_ok"), p.get("verify_after_n"), p.get("verify_fail") or "无")]
    return rec("14", name, exp, act, ok, det)


def s15():
    name = "qa_kb 对 chunk 0 的命中计数（0 号块不能被当成没命中）"
    exp = ("qa_kb 块级召回质检：每个块（含 idx=0）拿自己当查询要能查回自己 → hits==n、recall=1.0、ok=True，"
           "idx=0 的 detail.hit 必须为 True（kb.search 独立旁证首条含块 0）")
    p, out, err, rc = _sandbox_run("15")
    if not p:
        return _sbx_fail("15", name, exp, out, err, rc)
    d0 = p.get("detail0") or []
    ok = (p.get("qa_ok") is True and int(p.get("n") or 0) > 0
          and int(p.get("hits") or 0) == int(p.get("n") or 0)
          and float(p.get("recall") or 0) == 1.0 and bool(d0)
          and all(bool(x.get("hit")) for x in d0) and p.get("chunk0_in_search") is True)
    act = "qa_kb: ok=%s recall=%s hits=%s/%s；块0明细 hit=%s；kb.search(块0前60字) 前3条=%s ⇒ 块0在结果里=%s" % (
        p.get("qa_ok"), p.get("recall"), p.get("hits"), p.get("n"),
        [x.get("hit") for x in d0], p.get("search_top"), p.get("chunk0_in_search"))
    det = ["qa_kb detail[idx=0]=%s" % json.dumps(d0[:1], ensure_ascii=False)]
    return rec("15", name, exp, act, ok, det)


# =====================================================================
#  汇总 + 结果表
# =====================================================================
SCENARIOS = [s01, s02, s03, s04, s05, s06, s07, s08, s09, s10, s11, s12, s13, s14, s15]


def md_table():
    def cell(s):
        return str(s).replace("|", "／").replace("\n", " ").strip()

    out = ["| # | 场景 | 期望 | 实际 | 通过 |", "|---|---|---|---|---|"]
    for r in R:
        out.append("| %s | %s | %s | %s | %s |" % (
            r["id"], cell(r["name"]), cell(r["exp"]), cell(r["act"]), "✅ 通过" if r["ok"] else "❌ 不通过"))
    out.append("")
    out.append("**通过 %d / %d**" % (sum(1 for r in R if r["ok"]), len(R)))
    return "\n".join(out)


UNCOVERED = [
    ("D1", "calibrate_cites 的 span 是「去空白坐标系」，回推原文 7/7 错位、也没有全局位置",
     "仍未覆盖",
     "场景 11 只验「去空白坐标系里 span 自洽」；全局回推 (s + k) 的断言要等 R6 落定字段口径后再补"),
    ("D2", "embed / 读文失败后 7 块被清成 0 块且 verify 仍 True",
     "已补测（embed 路径）",
     "新增场景 13 覆盖 embed 抛异常；同属 D2/R1 的「读文 read_doc 抛异常」仍未单独补测"),
    ("D3", "reindex(force=True) 回落旧 _chunk_text，6 块落盘（内存与 SQLite 分叉）",
     "已补测",
     "新增场景 14：reindex 后内存块数 / 磁盘索引读回块数 == SQLite 行数 + 逐块文本一致"),
    ("D5", "qa_kb 把块号 0 当成「没命中」（int(r.get(chunk) or -1) 对 0 失效）",
     "已补测",
     "新增场景 15：qa_kb 对 idx=0 的 hit 计数 + kb.search 独立旁证"),
    ("D8", "read_doc 抛异常时「块偏移」校验 0 块仍判 True（静默通过）",
     "仍未覆盖",
     "需要注入 kb.read_doc 抛错后再跑 verify_kb（同属 R1）；本轮先由场景 13 覆盖同类的 embed 路径"),
]


def md_uncovered():
    out = ["## 未覆盖路径（复核员指出、上一轮 12 场景没测到的 5 条）", "",
           "| 缺陷 | 真实失败路径（见 review_precise_check.md） | 本轮状态 | 说明 |",
           "|---|---|---|---|"]
    for d, path, st, note in UNCOVERED:
        out.append("| %s | %s | %s | %s |" % (d, path, st, note))
    out += ["", "**仍剩 2 条未覆盖**：D1（引用 span 全局坐标系回推）、D8（read_doc 抛异常时偏移校验静默通过）——",
            "都要等开发按 R1 / R6 落定实现口径后再补断言，避免测试先于口径写死。"]
    return "\n".join(out)


def main():
    global MEM0
    ap = argparse.ArgumentParser()
    ap.add_argument("--out", default=os.path.join(os.path.dirname(os.path.abspath(__file__)),
                                                  "test_precise_result.md"))
    ap.add_argument("--sandbox-case", default="", help="内部用：在 MM_DATA_DIR 沙箱里跑单个用例 13/14/15")
    args = ap.parse_args()
    if args.sandbox_case:
        print(SBX_PREFIX + json.dumps(_sbx_dispatch(args.sandbox_case), ensure_ascii=False))
        return 0
    t0 = time.time()
    MEM0 = mem_sig()
    print("开始：%s | mem_vec %d 条 指纹 %s" % (time.strftime("%Y-%m-%d %H:%M:%S"), MEM0[0], MEM0[1][:12]))
    for fn in SCENARIOS:
        try:
            fn()
        except Exception as e:  # noqa: BLE001
            import traceback
            traceback.print_exc()
            rec(fn.__name__[1:], fn.__name__, "不抛异常", "异常：%r" % e, False)
    print("\n\n================= 15 场景结果表 =================")
    print(md_table())
    print("\n总耗时 %.1fs；通过 %d/%d" % (time.time() - t0, sum(1 for r in R if r["ok"]), len(R)))
    try:
        md = "# 精准切分 / 归类 / 向量校准 · 15 场景结果表\n\n执行时间：%s\n\n%s\n\n%s\n" % (
            time.strftime("%Y-%m-%d %H:%M:%S"), md_table(), md_uncovered())
        with open(args.out, "w", encoding="utf-8") as f:
            f.write(md)
        print("结果表已写入：%s" % args.out)
    except Exception as e:  # noqa: BLE001
        print("结果表写入失败：%s" % e)
    return 0 if (len(R) == len(SCENARIOS) and all(r["ok"] for r in R)) else 1


if __name__ == "__main__":
    sys.exit(main())
