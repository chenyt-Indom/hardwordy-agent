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
    for sent in re.split(r"(?<=[。！？；!?;\n])", par):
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


def split_paragraphs(text: str) -> list:
    """把正文拆成段落：空行 / Markdown 标题 / 编号大标题都算边界。"""
    text = (text or "").replace("\r\n", "\n").replace("\r", "\n")
    paras, buf = [], ""
    for line in text.split("\n"):
        s = line.strip()
        if not s:
            if buf.strip():
                paras.append(buf.strip())
            buf = ""
            continue
        # 标题行天然是语义边界，前面攒的内容先结块
        if re.match(r"^#{1,6}\s", s) or re.match(r"^[一二三四五六七八九十]+[、.]\s*\S", s):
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
    return [p for p in paras if p.strip()]


def _split_long(par: str, limit: int = TARGET) -> list:
    """超长段落按句末标点切成 <= limit 的片段（最后手段，尽量不走到）。"""
    out, buf = [], ""
    for sent in re.split(r"(?<=[。！？；!?;\n])", par):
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


def semantic_chunks(text: str, paras=None, vecs=None) -> list:
    """按内容关联性切块。返回 [{"text","i0","i1","sim"}]（i0/i1 是段落区间）。

    · 语义相近（余弦 ≥ SIM_TH）且不超长 → 合并；
    · 语义一断 → 另起一块；
    · 超长段落 → 按句拆；
    · 尾巴太短 → 并进前一块；
    · 没有向量后端 → 退回"按字数合并"（行为和旧版一致，不会崩）。
    """
    text = (text or "").replace("\r\n", "\n").replace("\r", "\n")
    if not text.strip():
        return []
    if paras is None:
        paras = split_paragraphs(text)
    if not paras:
        return []

    if vecs is None and len(paras) > 1:
        vecs = embed_texts(paras)

    def _pack(txt, i0, i1, sim):
        return {"text": txt, "i0": i0, "i1": i1, "sim": round(float(sim), 4)}

    # 没有向量（或只有一个段落）：按字数合并，保持旧行为
    if vecs is None or len(paras) <= 1:
        out, cur, i0 = [], "", 0
        for i, p in enumerate(paras):
            if len(p) > MAX_LEN:
                if cur:
                    out.append(_pack(cur, i0, i - 1, 0.0))
                    cur = ""
                for seg in _split_long(p):
                    out.append(_pack(seg, i, i, 0.0))
                i0 = i + 1
                continue
            if cur and len(cur) + len(p) + 1 > TARGET:
                out.append(_pack(cur, i0, i - 1, 0.0))
                cur, i0 = p, i
            else:
                cur = (cur + "\n" + p) if cur else p
        if cur:
            out.append(_pack(cur, i0, len(paras) - 1, 0.0))
        return out

    mat = np.asarray(vecs, dtype=np.float32)
    out = []
    cur_parts, cur_sum, i0 = [paras[0]], mat[0].copy(), 0
    cur_len = len(paras[0])
    for i in range(1, len(paras)):
        p = paras[i]
        sim = _cos(cur_sum / max(len(cur_parts), 1), mat[i])
        th = SIM_TH_SHORT if cur_len < MIN_LEN else SIM_TH
        too_long = cur_len + len(p) + 1 > TARGET
        if (not too_long) and (sim >= th or (cur_len < MIN_LEN and sim >= SIM_TH_SHORT)):
            cur_parts.append(p)
            cur_sum = cur_sum + mat[i]
            cur_len += len(p) + 1
            continue
        out.append(_pack("\n".join(cur_parts), i0, i - 1, sim))
        cur_parts, cur_sum, cur_len, i0 = [p], mat[i].copy(), len(p), i

    if cur_parts:
        out.append(_pack("\n".join(cur_parts), i0, len(paras) - 1, 1.0))

    # 超长块按句拆（语义块偶尔会拼过头）
    fixed = []
    for c in out:
        if len(c["text"]) > MAX_LEN:
            for seg in _split_long(c["text"]):
                fixed.append(_pack(seg, c["i0"], c["i1"], c["sim"]))
        else:
            fixed.append(c)

    # 尾巴太短（< MIN_LEN/2）并进前一块，别让它单独占一个 top_k 名额
    merged = []
    for c in fixed:
        if merged and len(c["text"]) < MIN_LEN // 2:
            merged[-1]["text"] = merged[-1]["text"] + "\n" + c["text"]
            merged[-1]["i1"] = c["i1"]
        else:
            merged.append(c)
    return merged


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


def topic_summary(chunks: list, labels: list, top_n: int = 6) -> list:
    """把聚类结果整理成可读的归类清单（界面 / 报告里给用户看）。"""
    groups = {}
    for i, c in enumerate(chunks):
        lb = labels[i] if i < len(labels) else -1
        g = groups.setdefault(lb, {"topic": int(lb), "chunks": 0, "files": [],
                                   "sample": ""})
        g["chunks"] += 1
        rel = c.get("rel") or ""
        if rel and rel not in g["files"]:
            g["files"].append(rel)
        if not g["sample"]:
            g["sample"] = (c.get("text") or "")[:60].replace("\n", " ")
    return sorted(groups.values(), key=lambda x: -x["chunks"])[:top_n]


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
