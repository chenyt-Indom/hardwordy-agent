# -*- coding: utf-8 -*-
"""按「内容关联性」切块 + 跨文件归类（2026-12-21 用户要求）。

用户原话：**以内容关联性为主，不同文件如果有类似的内容也要能够精准无误切分归类或分类。**

所以这里有两件事，和原来的做法都不一样：

1) **语义切块（semantic_chunks）**
   原来的 `kb._chunk_text` 是按「字数凑够 400 字」硬拼：段落之间没关系也拼在一起，
   一个块里可能前半段讲电路、后半段讲报销 —— 检索命中后喂给模型的上下文是杂的，
   "精准"就无从谈起。
   现在改成：先按空行 / 标题拆成**段落**，给每个段落算向量，**相邻段落语义相近才合并**，
   语义一断（余弦相似度掉到阈值以下）就另起一块 —— 块边界落在"话题变了"的地方。

2) **跨文件归类（cluster_topics）**
   同一个话题的内容常常散在不同文件里（笔记 A 讲合同、笔记 B 也讲合同）。
   这里对**全库所有块**做一次贪心聚类（和已有簇中心的余弦 ≥ 阈值就归进去），
   给每个块打一个 `topic` 标号 —— 于是「不同文件里类似的内容」能归到同一类，
   检索时也能按类补充上下文。

全部纯本地计算（向量来自 embed 模块，onnx bge-small-zh），不联网。
"""
import re
import logging

import numpy as np

from . import embed as embed_mod

logger = logging.getLogger(__name__)

# 切块参数：目标 420 字（bge-small 的 512 token 上下文装得下，又够一段完整论述）
TARGET = 420
MAX_LEN = 640
MIN_LEN = 90
# 相邻段落"算同一话题"的余弦阈值。bge-small-zh 实测：同话题段落 0.55~0.80，
# 不同话题 0.20~0.42 —— 0.50 是分界。
SIM_TH = 0.50
# 段落太短时放宽一点（短句本身向量噪声大，容易误判成"换了话题"）。
# ⚠️ 2026-12-21 复核 D9：原来放到 0.38 太松 —— 「个人所得税汇算」83 字那段
# 和「篮球训练」相似度 0.419 也够线，两件不相干的事被并成 154 字一块。
# 收紧到 0.50（和 SIM_TH 同档）：短段照样能并，但必须是真同话题。
SIM_TH_SHORT = 0.50
# 跨文件归类阈值：≥0.70 视为同一类（比"同话题段落"更严，避免把整个库归成一类）
TOPIC_TH = 0.70


def split_sentences(par: str) -> list:
    """把一段超长文字按句末标点拆开。"""
    out, buf = [], ""
    for sent in re.split(r"(?<=[。！？；!?;])", par):
        if not sent:
            continue
        if len(buf) + len(sent) > TARGET and buf:
            out.append(buf.strip())
            buf = sent
        else:
            buf += sent
        while len(buf) > MAX_LEN:
            out.append(buf[:TARGET].strip())
            buf = buf[TARGET:]
    if buf.strip():
        out.append(buf.strip())
    return [x for x in out if x.strip()]


def _norm(text: str) -> str:
    """换行统一成 \\n（偏移以这份规范化文本为准）。"""
    return (text or "").replace("\r\n", "\n").replace("\r", "\n")


def _is_heading(line: str) -> bool:
    """这一行是不是标题（Markdown 标题 / 一、二、 / 第X章 节）。"""
    s = (line or "").strip()
    return bool(re.match(r"^#{1,6}\s", s)
                or re.match(r"^[一二三四五六七八九十]+[、.]\s*\S", s)
                or re.match(r"^第[一二三四五六七八九十百0-9]+[章节篇部]", s))


def split_paragraphs(text: str) -> list:
    """把正文拆成段落：空行 / Markdown 标题 / 编号大标题都算边界。"""
    text = _norm(text)
    paras, buf = [], ""
    for line in text.split("\n"):
        s = line.strip()
        if not s:
            if buf.strip():
                paras.append(buf.strip())
            buf = ""
            continue
        # 标题行天然是语义边界，前面攒的内容先结块
        if _is_heading(s):
            if buf.strip():
                paras.append(buf.strip())
            buf = s + "\n"
            continue
        buf += line + "\n"
    if buf.strip():
        paras.append(buf.strip())
    # 只有一个大段时再按句子拆，否则语义切块没得切
    if len(paras) == 1 and len(paras[0]) > MAX_LEN:
        paras = split_sentences(paras[0])
    # ⚠️ 段尾残句（PDF 抽取把一句话拆成好几段）不在段落层合并 ——
    # 段落层一合并会把整篇并成一段，语义边界全丢。
    # 改在 semantic_chunks 里做：块尾不是句末标点就继续并入下一段（need_more）。
    return [p for p in paras if p.strip()]


def _map_positions(t: str, content: str) -> list:
    """content 里每个字符 → 规范化原文 t 的下标（空白记 -1）。

    content 是「按 t 切出来的段落用 \\n 拼起来」的串 —— 两者的**非空白字符
    序列完全一致**，按顺序两指针匹配即可（O(n)）。
    这一步是偏移回填的地基：content 上任意切片 [a,b) 都能直接换算回原文
    text 偏移，不用再拿片段去 text.find()（重复片段会命错、跨 "\\n" 拼接
    的片段原文里根本找不到 —— 就是 2026-12-22 修掉的偏移回填 bug）。
    """
    pos = [-1] * len(content)
    i, n = 0, len(t)
    for k, ch in enumerate(content):
        if ch.isspace():
            continue
        while i < n and t[i].isspace():
            i += 1
        if i < n and t[i] == ch:
            pos[k] = i
            i += 1
        else:
            j = t.find(ch, i)
            if j < 0:
                continue
            pos[k] = j
            i = j + 1
    return pos


def _span_of(content: str, pos: list, a: int, b: int):
    """content[a:b] → 原文 span (s, e)；切片全是空白时 (None, None)。

    取「首个非空白字符的原文下标」→「末个非空白字符的原文下标 + 1」，
    所以去空白后 text[s:e] == content[a:b] 恒成立。
    """
    f = a
    while f < b and pos[f] < 0:
        f += 1
    l = b - 1
    while l >= a and pos[l] < 0:
        l -= 1
    if f > l:
        return None, None
    return pos[f], pos[l] + 1


def _layout(text: str) -> dict:
    """统一布局：段落 + 内容串 + 原文偏移映射。

    · paras   = split_paragraphs(t)
    · content = "\\n".join(paras)（语义切块在它上面做，下标可切片）
    · pos[k]  = content[k] 在原文 t 里的下标（空白 = -1）
    · ranges  = 每段在 content 里的 [a, b)
    · heads   = 每段是否标题开头
    """
    t = _norm(text)
    paras = split_paragraphs(t)
    content = "\n".join(paras)
    pos = _map_positions(t, content)
    heads, ranges, k = [], [], 0
    for p in paras:
        ranges.append((k, k + len(p)))
        k += len(p) + 1
        heads.append(_is_heading(p.split("\n")[0]))
    return {"paras": paras, "heads": heads, "content": content,
            "pos": pos, "ranges": ranges}


def paragraph_spans(text: str) -> list:
    """段落 + 它在规范化文本里的字符偏移：[{"s","e","text","head"}]。

    s/e 是「首行起点 → 末行终点」（中间含换行/空行）。
    回定位校准：去掉所有空白后，`text[s:e]` 必须与段落文本**完全相等** ——
    这样一条引用能一路对回原文的具体位置，而不是"大概在某篇里"。

    （2026-12-22 修复：偏移不再靠逐行 text.find 往后找 —— 重复行会命中
    前面那一行；现在统一走 _layout() 的字符级映射。）
    """
    lay = _layout(text)
    out = []
    for j, p in enumerate(lay["paras"]):
        a, b = lay["ranges"][j]
        s, e = _span_of(lay["content"], lay["pos"], a, b)
        if s is None:
            continue
        out.append({"s": s, "e": e, "text": p, "head": lay["heads"][j]})
    return out


def _split_long(par: str, limit: int = TARGET) -> list:
    """超长段落按句末标点切成 <= limit 的片段（最后手段，尽量不走到）。"""
    out, buf = [], ""
    for sent in re.split(r"(?<=[。！？；!?;])", par):
        if not sent:
            continue
        if len(buf) + len(sent) > limit and buf:
            out.append(buf.strip())
            buf = sent
        else:
            buf += sent
        while len(buf) > limit:
            out.append(buf[:limit].strip())
            buf = buf[limit:]
    if buf.strip():
        out.append(buf.strip())
    return [x for x in out if x.strip()]


def _cos(a, b) -> float:
    na = float(np.linalg.norm(a)) if a is not None else 0.0
    nb = float(np.linalg.norm(b)) if b is not None else 0.0
    if na <= 0 or nb <= 0:
        return 0.0
    return float(np.dot(a, b) / (na * nb))


def embed_texts(texts):
    """批量向量化；后端不可用返回 None（调用方自动退回按字数切）。"""
    if not texts:
        return None
    try:
        return embed_mod.embed_texts(list(texts), is_query=False)
    except Exception:
        logger.debug("ragchunk 向量化失败", exc_info=True)
        return None


def _split_long_spans(content: str, a: int, b: int, limit: int = TARGET) -> list:
    """content[a:b] 按句末标点切成 <= limit 的片段 → [(text, sa, sb)]。

    切法与 `_split_long()` 完全一致（直接复用它），区别是**同时给出每段
    在 content 上的起止区间** —— 偏移由 _span_of 换算，不再拿片段去原文
    text.find() 回填（2026-12-22 修的偏移 bug）：跨段落 "\n" 拼出的片段
    原文里不存在；重复片段又会命中靠前的旧位置。
    这里在 **content** 上 find 且游标单调前移（上一段尾之后只有空白），
    不会命错。
    """
    sub = content[a:b]
    out, cur = [], a
    for seg in _split_long(sub, limit):
        k = content.find(seg, cur, b)
        if k < 0:
            k = sub.find(seg)
            if k < 0:
                continue
            k += a
        out.append((seg, k, k + len(seg)))
        cur = k + len(seg)
    return out


def _clean_chunks(chunks: list) -> list:
    """去掉内部用的 _a/_b/_head 字段，只留对外的 text/i0/i1/sim/s/e。"""
    for c in chunks:
        c.pop("_a", None)
        c.pop("_b", None)
        c.pop("_head", None)
    return chunks


def semantic_chunks(text: str, paras=None, vecs=None) -> list:
    """按内容关联性切块。返回 [{"text","i0","i1","sim","s","e"}]。

    s/e = 这块在**规范化原文里的字符偏移**（首段起点 → 末段终点），
    **块文本就是原文严格切片 `text[s:e]`**（2026-12-22 起；去空白后自然还相等）。
    引用回定位校准（deepread.calibrate_cites）拿 quote=块文本[:40] 在
    `text[s:e]` 里 `find` 即可命中，不再回退 `_global_span` 的首次出现定位
    （周期重复文本会因此误判「引文不在该块」）。

    · 语义相近（余弦 ≥ SIM_TH）且不超长 → 合并；
    · 语义一断 → 另起一块；
    · **标题开头的小节不并进上一块**（块边界落在小节边界上，标题永远是块首）；
    · 超长段落 → 按句拆（拆出的片段重新定位偏移）；
    · 尾巴太短 → **只有跟前一块同话题（sim ≥ SIM_TH）才并**，不跨话题硬并；
    · 没有向量后端 → 退回"按字数合并"（行为和旧版一致，不会崩）。

    ⚠️ 2026-12-22 修复（偏移回填）：每个块都带着它在内容串 content 上的
    [_a, _b) 区间，s/e 由 _layout() 的字符级映射直接换算 —— 不再事后
    text.find(seg)（那是之前表格 / 中英混排 / 无标点长文偏移全错成
    整篇 span 的根因）。
    """
    text = _norm(text)
    if not text.strip():
        return []

    if paras is None:
        lay = _layout(text)
        paras, heads = lay["paras"], lay["heads"]
        content, pos, ranges = lay["content"], lay["pos"], lay["ranges"]
    else:
        paras = [p for p in (str(x) for x in paras) if p.strip()]
        if not paras:
            return []
        content = "\n".join(paras)
        pos = _map_positions(text, content)
        heads, ranges, k = [], [], 0
        for p in paras:
            ranges.append((k, k + len(p)))
            k += len(p) + 1
            heads.append(_is_heading(p.split("\n")[0]))

    def _pack_span(txt, i0, i1, sim, a, b, head=None):
        s, e = _span_of(content, pos, a, b)
        # 2026-12-22（监督员打回「_global_span 周期重复文本」项）：
        # 块文本用**原文严格切片** text[s:e]。content 是 "\n".join(paras)，
        # 多段/多句拼成一块时会带上原文里没有的 "\n"（4250 无标点样本 8/11 块如此）
        # → deepread.calibrate_cites 的 quote=text[:40] 在原文块里 find 不到
        #   → 回退 _global_span 的 ds.find() 取**首次**出现 → 误判「引文不在该块」。
        # 用原文切片后 block.find(quote)==0（引用校准 8/8），
        # 且「去空白后 text[s:e] == 块文本」的不变量不变（升级为逐字节相等）。
        body = text[s:e] if s is not None else txt
        return {"text": body, "i0": i0, "i1": i1, "sim": round(float(sim), 4),
                "s": s, "e": e, "_a": a, "_b": b,
                "_head": bool(heads[i0]) if head is None else bool(head)}

    def _pack(txt, i0, i1, sim):
        return _pack_span(txt, i0, i1, sim, ranges[i0][0], ranges[i1][1])

    if vecs is None and len(paras) > 1:
        vecs = embed_texts(paras)

    # 没有向量（或只有一个段落）：按字数合并，保持旧行为
    if vecs is None or len(paras) <= 1:
        out, cur, i0 = [], "", 0
        for i, p in enumerate(paras):
            if len(p) > MAX_LEN:
                if cur:
                    out.append(_pack(cur, i0, i - 1, 0.0))
                    cur = ""
                a, b = ranges[i]
                for k, (seg, sa, sb) in enumerate(_split_long_spans(content, a, b)):
                    out.append(_pack_span(seg, i, i, 0.0, sa, sb,
                                          head=(heads[i] and k == 0)))
                i0 = i + 1
                continue
            if cur and (len(cur) + len(p) + 1 > TARGET or heads[i]):
                out.append(_pack(cur, i0, i - 1, 0.0))
                cur, i0 = p, i
            else:
                cur = (cur + "\n" + p) if cur else p
        if cur:
            out.append(_pack(cur, i0, len(paras) - 1, 0.0))
        return _clean_chunks(out)

    mat = np.asarray(vecs, dtype=np.float32)
    out = []
    cur_parts, cur_sum, i0 = [paras[0]], mat[0].copy(), 0
    cur_len = len(paras[0])
    cur_sim = 1.0            # 当前块与**上一块**的分界相似度（首块记 1.0）
    for i in range(1, len(paras)):
        p = paras[i]
        sim = _cos(cur_sum / max(len(cur_parts), 1), mat[i])
        th = SIM_TH_SHORT if cur_len < MIN_LEN else SIM_TH
        too_long = cur_len + len(p) + 1 > TARGET
        # 块尾不是句末标点（残句，PDF 抽取常这样）= 必须继续并入下一段，
        # 这样块边界才落在句末（复核 D6）。上限 MAX_LEN*2 防止无限并。
        cur_tail = (cur_parts[-1] or "").rstrip()
        need_more = bool(cur_tail) and cur_tail[-1] not in "。！？；!?;…”\"）)】」』"
        if need_more and cur_len + len(p) + 1 > MAX_LEN * 2:
            need_more = False
        # 标题开头的小节 = 硬边界：一律另起一块，不并进上一块
        if (not heads[i]) and ((not too_long) or need_more) and ((sim >= th) or need_more):
            cur_parts.append(p)
            cur_sum = cur_sum + mat[i]
            cur_len += len(p) + 1
            continue
        out.append(_pack("\n".join(cur_parts), i0, i - 1, cur_sim))
        cur_parts, cur_sum, cur_len, i0 = [p], mat[i].copy(), len(p), i
        cur_sim = sim

    if cur_parts:
        # ⚠️ 这里原来写死 1.0 —— 于是「最后一块是短尾巴」时 sim 恒为 1.0，
        # 尾巴合并条件永远成立，短尾段会被硬并进一个**不相干**的话题块。
        out.append(_pack("\n".join(cur_parts), i0, len(paras) - 1, cur_sim))

    # 超长块按句拆（语义块偶尔会拼过头）；拆出来的片段沿 content 区间下刀
    fixed = []
    for c in out:
        if len(c["text"]) > MAX_LEN:
            for k, (seg, sa, sb) in enumerate(_split_long_spans(content, c["_a"], c["_b"])):
                fixed.append(_pack_span(seg, c["i0"], c["i1"], c["sim"], sa, sb,
                                        head=(c["_head"] and k == 0)))
        else:
            fixed.append(c)

    # 尾巴太短（< MIN_LEN/2）：**只有与前一块同话题才并**（不跨话题硬并）
    merged = []
    for c in fixed:
        # 合并后不能超 MAX_LEN（复核 D10：628 字前块 + 14 字同话题尾 → 643 > 640）
        # 2026-12-22：「标题开头的短小节」不并（原来连「## 二、收尾」这种
        # 短小节都并回上一块，标题硬边界被尾巴合并覆盖 —— verify 提示项）。
        if (merged and not c.get("_head")
                and len(c["text"]) < MIN_LEN // 2
                and float(c.get("sim") or 0) >= SIM_TH
                and len(merged[-1]["text"]) + len(c["text"]) + 1 <= MAX_LEN):
            merged[-1]["i1"] = c["i1"]
            merged[-1]["_b"] = c["_b"]
            # 块文本 = 合并后的**原文严格切片**（与 _pack_span 同口径；不再手工
            # +"\n" 拼，也不再取 content 区间 —— 那会带原文没有的 "\n"）
            merged[-1]["s"], merged[-1]["e"] = _span_of(
                content, pos, merged[-1]["_a"], merged[-1]["_b"])
            merged[-1]["text"] = text[merged[-1]["s"]:merged[-1]["e"]]
        else:
            merged.append(c)

    # 块尾残句收边（复核 D6）：非末块尾不是句末标点 → 并进下一块（再按句末重拆）。
    # 例：PDF 抽取把一句截在逗号，_split_long 拆出的最后一段就停在句中。
    sent = "。！？；!?;…”\"）)】」』"
    edge = []
    for c in merged:
        if (edge and not c.get("_head")
                and edge[-1]["text"].rstrip()
                and edge[-1]["text"].rstrip()[-1] not in sent):
            edge[-1]["i1"] = c["i1"]
            edge[-1]["_b"] = c["_b"]
            edge[-1]["s"], edge[-1]["e"] = _span_of(
                content, pos, edge[-1]["_a"], edge[-1]["_b"])
            edge[-1]["text"] = text[edge[-1]["s"]:edge[-1]["e"]]
        else:
            edge.append(c)
    refixed = []
    for c in edge:
        if len(c["text"]) > MAX_LEN:
            for k, (seg, sa, sb) in enumerate(_split_long_spans(content, c["_a"], c["_b"])):
                refixed.append(_pack_span(seg, c["i0"], c["i1"], c["sim"], sa, sb,
                                          head=(c["_head"] and k == 0)))
        else:
            refixed.append(c)
    return _clean_chunks(refixed)


def cluster_topics(vectors, threshold: float = TOPIC_TH) -> list:
    """对全库块做贪心聚类，返回每个块的话题编号（0 起）。

    「不同文件里类似的内容归到同一类」就靠它：聚类**不看文件**，只看向量。
    """
    n = len(vectors)
    if n == 0:
        return []
    mat = np.asarray(vectors, dtype=np.float32)
    norms = np.linalg.norm(mat, axis=1, keepdims=True)
    norms[norms == 0] = 1.0
    unit = mat / norms
    labels = [-1] * n
    cents = []
    for i in range(n):
        if cents:
            cm = np.asarray(cents, dtype=np.float32)
            cn = np.linalg.norm(cm, axis=1, keepdims=True)
            cn[cn == 0] = 1.0
            sims = (cm / cn) @ unit[i]
            j = int(np.argmax(sims))
            if float(sims[j]) >= threshold:
                labels[i] = j
                cents[j] = cents[j] + unit[i]
                continue
        labels[i] = len(cents)
        cents.append(unit[i].copy())
    return labels


def topic_summary(chunks: list, labels: list, top_n: int = 6, words=None) -> list:
    """把聚类结果整理成可读的归类清单（界面 / 报告里给用户看）。

    labels 可以是 int（旧聚类编号）也可以是 str（稳定标签 T1 / T2 …）。
    """
    groups = {}
    for i, c in enumerate(chunks):
        lb = labels[i] if i < len(labels) else "-1"
        g = groups.setdefault(lb, {"topic": str(lb), "chunks": 0, "files": [],
                                   "sample": "",
                                   "words": (words or {}).get(str(lb), "")})
        g["chunks"] += 1
        rel = c.get("rel") or ""
        if rel and rel not in g["files"]:
            g["files"].append(rel)
        if not g["sample"]:
            g["sample"] = (c.get("text") or "")[:60].replace("\n", " ")
    return sorted(groups.values(), key=lambda x: -x["chunks"])[:top_n]


# =====================================================================
#  按「原意」归类（稳定标签 + 代表词）
# =====================================================================
_STOP = set("的了在是我有和就不人都一个上也很到说要去你会着没看这那为对与及等中下之其或而但被把向从以于")


def _word_counts(texts):
    """中文 2-gram + 英文词的词频。"""
    from collections import Counter
    cnt = Counter()
    for tx in texts:
        s = re.sub(r"\s+", "", tx or "")
        for m in re.finditer(r"[\u4e00-\u9fff]{2,}", s):
            w = m.group(0)
            for i in range(len(w) - 1):
                g = w[i:i + 2]
                if g[0] in _STOP or g[1] in _STOP:
                    continue
                cnt[g] += 1
        for w in re.findall(r"[A-Za-z][A-Za-z0-9_\-]{2,}", tx or ""):
            cnt[w.lower()] += 1
    return cnt


def _top_words(cnt, docfreq=None, top_n: int = 4, n_classes: int = 0) -> str:
    """按「类内频次 ÷ (1 + 出现在几个类里)」排序取词。

    复核 D11：三类首词全是「自己」—— 一半以上类都有的词是通用词，
    直接剔掉（剔完为空才保留），再按加权分排序。
    """
    items = list(cnt.items())
    if docfreq:
        lim = max(2, (int(n_classes) + 1) // 2) if n_classes else 0
        if lim:
            items = [kv for kv in items if docfreq.get(kv[0], 0) < lim] or items
        items.sort(key=lambda kv: (-(kv[1] / (1.0 + float(docfreq.get(kv[0], 0)))), -kv[1]))
    else:
        items.sort(key=lambda kv: -kv[1])
    return "、".join([w for w, _ in items[:top_n]])


def label_words(texts, top_n: int = 4, docfreq=None) -> str:
    """从一类的块文本里抽代表词（中文 2-gram + 英文词），给类别一个可读名字。"""
    return _top_words(_word_counts(texts), docfreq, top_n)


def classify_chunks(chunks, mat, prev=None, threshold: float = TOPIC_TH) -> dict:
    """按「原意」给每个块归类，返回 {"labels","centers","words","n_new"}。

    稳定化（用户要求「精准归类」）：
      · 先拿库里**已有的类中心**（prev = {label: 中心向量}）比对，相似度 ≥ threshold
        就沿用旧标签 —— 重跑不会把同一类改名叫 T3/T7（旧版贪心聚类每次编号都会变）；
      · 都不像才新建一类，编号 = 已有最大编号 + 1（不回收旧号）；
      · 新类中心随归入的块滚动更新（均值）。
    """
    n = len(chunks)
    if n == 0:
        return {"labels": [], "centers": {}, "words": {}, "n_new": 0}
    m = np.asarray(mat, dtype=np.float32)
    norms = np.linalg.norm(m, axis=1, keepdims=True)
    norms[norms == 0] = 1.0
    unit = m / norms

    cents, sums, wts, members = {}, {}, {}, {}
    prev = prev or {}
    for k, v in prev.items():
        # prev 的值可以是纯向量，也可以是 (向量, 旧类块数) —— 后者按块数加权：
        # 100 块的大类中心不该被一个新块轻易拽偏（复核 R4b）。
        w = 1.0
        if isinstance(v, (tuple, list)) and len(v) == 2:
            v, w = v[0], float(v[1] or 1.0)
        arr = np.asarray(v, dtype=np.float32)
        nv = float(np.linalg.norm(arr)) or 1.0
        kk = str(k)
        cents[kk] = arr / nv
        sums[kk] = cents[kk] * max(w, 1.0)
        wts[kk] = max(w, 1.0)
        members[kk] = []
    maxno = 0
    for k in cents:
        mm = re.search(r"(\d+)$", str(k))
        if mm:
            maxno = max(maxno, int(mm.group(1)))
    labels = []
    for i in range(n):
        best, bsim = None, -1.0
        for k, cv in cents.items():
            sim = float(np.dot(cv, unit[i]))
            if sim > bsim:
                best, bsim = k, sim
        if best is not None and bsim >= threshold:
            labels.append({"label": best, "sim": round(bsim, 4)})
            members[best].append(i)
            sums[best] = sums[best] + unit[i]
            wts[best] = wts[best] + 1.0
            cents[best] = sums[best] / (float(np.linalg.norm(sums[best])) or 1.0)
        else:
            maxno += 1
            lb = "T%d" % maxno
            cents[lb] = unit[i].copy()
            sums[lb] = unit[i].copy()
            wts[lb] = 1.0
            members[lb] = [i]
            labels.append({"label": lb, "sim": 1.0})
    words = {}
    cnts = {}
    for lb, idxs in members.items():
        if idxs:
            cnts[lb] = _word_counts([chunks[j].get("text") or "" for j in idxs])
    docfreq = {}
    for c_ in cnts.values():
        for w in c_:
            docfreq[w] = docfreq.get(w, 0) + 1
    for lb, c_ in cnts.items():
        words[lb] = _top_words(c_, docfreq, 4, n_classes=len(cnts))
    return {"labels": labels, "centers": cents, "words": words,
            "n_new": sum(1 for lb in members if lb not in (prev or {}))}


def group_similar(vectors, threshold: float = 0.86) -> list:
    """把**高度相似**的条目分组（记忆库去重用）：返回 [[i, j, ...], ...]。

    阈值取 0.86：bge-small 上「同一条记忆换种说法」约 0.85~0.95，
    「相关但不同的两条」约 0.6~0.78。
    """
    n = len(vectors)
    if n == 0:
        return []
    mat = np.asarray(vectors, dtype=np.float32)
    norms = np.linalg.norm(mat, axis=1, keepdims=True)
    norms[norms == 0] = 1.0
    unit = mat / norms
    sims = unit @ unit.T
    used = [False] * n
    groups = []
    for i in range(n):
        if used[i]:
            continue
        grp = [i]
        used[i] = True
        for j in range(i + 1, n):
            if used[j]:
                continue
            if float(sims[i, j]) >= threshold:
                grp.append(j)
                used[j] = True
        if len(grp) > 1:
            groups.append(grp)
    return groups
