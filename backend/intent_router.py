# -*- coding: utf-8 -*-
"""意图路由 —— 用户**不点名**时，也能自动判断该用哪个技能 / 该不该查知识库。

## 为什么要有这个文件

原来的做法有两个洞：

1. **技能**：只有 `mode=auto` 的技能会进「可用技能目录」，由模型自己看着办要不要
   调 `load_skill`。但用户实际配的技能**几乎全是 manual**（本机实测 6 个全 manual），
   于是自动目录是空的 —— 模型压根没有"自动触发"的入口，只能等用户点。
   而且就算进了目录，靠"读一遍描述自己判断"这种自由裁量，触发率天然偏低
   （小模型倾向于不调用工具）。

2. **知识库**：`kb.build_rag_context` 只拿本轮原句检索一次，用户说「继续」
   「这个再改改」这类指代时，原句里没有任何可检索的内容 → 一条都召不回。

## 做法

不靠关键词字面匹配（换个说法就漏），而是**向量为主的三层融合**：

    score = VEC_W * 语义相似度 + COV_W * 词面覆盖率

- **语义**：把用户这句话和技能画像都过本地 embedding（bge-small-zh，512 维）。
  画像是**多条子文本**（名称 / 描述 / 触发词 / 正文分段）分别编码后取 max ——
  实测比"拼成一大段"区分度高得多（正例 abs 0.468~0.685 vs 0.463~0.589）。
- **词面**：2-gram 覆盖率兜底。专有名词、编号这类语义模型不敏感的东西靠它。

## 双档（这是"精准"的关键）

实测（本机 23 条正例 + 16 条负例）纯向量正负区间**有重叠**：
正例最低 0.468，负例最高 0.487 —— 单看一个绝对阈值必然要么漏要么误。

所以分成两档：

| 档位 | 条件 | 效果 |
|---|---|---|
| inject | score ≥ INJECT 且领先第二名 ≥ MARGIN | **直接把技能正文注入**，模型必须照做 |
| hint | score ≥ HINT | 只给一句「可能适用 XX 技能」的提示，模型自己决定 |
| 不触发 | 其余 | 一个字都不加 |

误触发的代价是"套了不该套的格式"，漏触发的代价是"用户得自己点"。
双档让高置信走强约束、中置信只做提示，两边都不难受。

## 另外两个必要的保护

- **短路**：`你好 / 可以 / 正常了 / 继续` 这种极短消息不做路由 ——
  实测「你好」和「文案润色」的相似度有 0.455，比某些真正例还高。
- **点名优先**：用户原话里直接出现了技能名或触发词（字面命中）→ 直接 inject，
  不再看分数。用户点名的意图永远最高。
"""
import os
import re
import threading
import logging

import numpy as np

from . import embed, kb, skills

_LOG = logging.getLogger("uvicorn.error")

# ---------------------------------------------------------------- 参数
# 融合权重：语义为主。实测 0.70/0.30 时正例 top1 正确率 20/23，
# 再抬词面权重会把"换个说法"的正例压下去（它们的覆盖率本来就低）。
VEC_W = 0.70
COV_W = 0.30

INJECT = 0.46      # 高置信：直接注入正文
HINT = 0.37        # 中置信：只给提示
MARGIN = 0.02      # inject 还要领先第二名，避免"两个技能都差不多"时乱套
# 「语义很明确但词面一个都没对上」的补充通道（实测：'这段话读起来别扭，帮我顺一顺'
# 融合分只有 0.349，但语义 0.498、且明显领先第二名 0.088 —— 这是典型的换个说法）。
# 单看融合分会漏掉它，所以给语义一条独立的低门槛，但要求**领先足够明显**。
VEC_ALONE = 0.47
VEC_MARGIN = 0.08

# 路由只看「这句话要干什么」，不需要整篇长文 —— 而且实测 5000 字的查询
# 向量化要 **5 秒**（bge 是 512 token 上限，长文被切成多段反而更慢），
# 直接把首字延迟拖死。取首尾各一段：开头通常是意图，结尾常带补充要求。
ROUTE_HEAD = 400
ROUTE_TAIL = 200


def _clip(text: str) -> str:
    t = text or ""
    if len(t) <= ROUTE_HEAD + ROUTE_TAIL:
        return t
    return t[:ROUTE_HEAD] + " " + t[-ROUTE_TAIL:]

# 极短消息 / 纯应答：不做路由（见模块说明的「短路」）
# ⚠️ 用「拆词」而不是一条正则：'嗯，就这样'、'行吧'、'好的谢谢' 这类组合说法
#    正则很难枚举全，拆成应答词能覆盖任意拼接，且不会把 '好办法' 误判成应答。
TRIVIAL_WORDS = (
    "你好", "您好", "hi", "hello", "在吗", "谢谢", "多谢", "好的", "好", "嗯", "啊",
    "哦", "行", "可以", "对", "是的", "没事", "收到", "继续", "正常了", "知道了",
    "明白了", "ok", "okay", "就这样", "不用了", "吧", "了", "呀", "呢",
)


def _is_trivial(text: str) -> bool:
    t = re.sub(r"[\s，,。.!！?？、~～…]+", "", text or "")
    if not t or len(t) > 12:
        return False
    i = 0
    words = sorted(TRIVIAL_WORDS, key=len, reverse=True)
    while i < len(t):
        for w in words:
            if t.startswith(w, i):
                i += len(w)
                break
        else:
            return False
    return True

_LOCK = threading.Lock()
_CACHE = {"sig": "", "vec": None, "owner": [], "tokens": [], "items": [],
          "subs": [], "prof": [], "built": False}


# ---------------------------------------------------------------- 画像
def _sub_texts(sk: dict) -> list[str]:
    """一个技能的**多条**子画像（各自编码，最后取 max）。

    为什么不拼成一大段：拼接会让 512 维向量被长正文稀释 ——
    实测「明天要给客户讲方案」对拼接画像只有 0.510，拆开后 0.594。
    """
    out = [str(sk.get("name") or "")]
    if sk.get("desc"):
        out.append(str(sk["desc"]))
    trig = [str(t) for t in (sk.get("triggers") or []) if str(t).strip()]
    if trig:
        out.append("、".join(trig))
    body = str(sk.get("content") or "").replace("\n", " ")
    for i in range(0, min(len(body), 600), 200):
        seg = body[i:i + 200].strip()
        if len(seg) > 15:
            out.append(seg)
    return [t for t in out if t.strip()]


def _sig() -> str:
    """缓存签名：技能文件改动 或 embedding 后端变化 → 重建画像。"""
    try:
        mt = os.path.getmtime(skills._path())
    except Exception:
        mt = 0.0
    return "%s|%.0f" % (embed.signature(), mt)


def _build():
    """构建（或复用）技能画像向量表。返回 dict。"""
    sig = _sig()
    with _LOCK:
        # 用 built 标志而不是 `vec is not None`：没有 embedding 模型时 vec 恒为 None，
        # 否则每一轮都会重建画像（白跑一遍分词和技能读盘）。
        if _CACHE["sig"] == sig and _CACHE.get("built"):
            return _CACHE
    items = [s for s in skills.load() if s.get("enabled")]
    subs, owner = [], []
    for si, sk in enumerate(items):
        for t in _sub_texts(sk):
            subs.append(t)
            owner.append(si)
    vec = None
    if subs and embed.available():
        try:
            vec = embed.embed_texts(subs)
        except Exception:
            _LOG.warning("技能画像向量化失败（退回词面匹配）", exc_info=True)
            vec = None
    toks = [set(kb._tokenize(t)) for t in subs]
    # 每个技能的**整体** token 集合（覆盖率用）
    prof = []
    for si in range(len(items)):
        s = set()
        for j, o in enumerate(owner):
            if o == si:
                s |= toks[j]
        prof.append(s)
    new = {"sig": sig, "vec": vec, "owner": owner, "tokens": toks,
           "items": items, "subs": subs, "prof": prof, "built": True}
    with _LOCK:
        # ⚠️ **不能先 clear 再 update**：并发的另一轮可能正好在两步之间
        #    读到空 dict（items KeyError），表现为"偶发不触发"。
        #    update 是原地覆盖，读者看到的要么是旧值、要么是新值，不会缺键。
        _CACHE.update(new)
    return _CACHE


def invalidate() -> None:
    """强制下次重建（测试 / 改完技能后调用）。"""
    with _LOCK:
        _CACHE["sig"] = ""


# ---------------------------------------------------------------- 路由
def _literal_hit(text: str, sk: dict) -> bool:
    """用户原话里直接出现了技能名或某个触发词（≥2 字）→ 视为点名。"""
    low = (text or "").lower()
    cand = [str(sk.get("name") or "")] + [str(t) for t in (sk.get("triggers") or [])]
    for c in cand:
        c = c.strip().lower()
        if len(c) >= 2 and c in low:
            return True
    return False


def route_skills(text: str, top: int = 2) -> dict:
    """判断这句话该不该用技能。返回：

        {"trivial": bool, "hit": [ {id,name,score,vec,cov,level,literal} ], "reason": str}
    """
    text = (text or "").strip()
    res = {"trivial": False, "hit": [], "reason": ""}
    if not text:
        res["reason"] = "空消息"
        return res
    if _is_trivial(text):
        res["trivial"] = True
        res["reason"] = "极短应答，不路由"
        return res

    C = _build()
    items = C["items"]
    if not items:
        res["reason"] = "没有启用的技能"
        return res

    # ① 点名优先（字面命中直接给满档）。用原文扫，长文里点名也能认出来。
    literal = [sk for sk in items if _literal_hit(text, sk)]
    lit_ids = {sk["id"] for sk in literal}

    # ② 向量 + 词面（只看首尾，见 _clip 的说明）
    probe = _clip(text)
    vec = np.zeros(len(items), dtype=np.float32)
    if C["vec"] is not None and len(C["vec"]):
        try:
            qv = embed.embed_texts([probe], is_query=True)
            if qv is not None and getattr(qv, "shape", (0,))[0] == 1:
                sim = C["vec"] @ qv[0]
                for j, si in enumerate(C["owner"]):
                    if sim[j] > vec[si]:
                        vec[si] = sim[j]
        except Exception:
            _LOG.warning("查询向量化失败（本轮只用词面）", exc_info=True)

    qt = set(kb._tokenize(probe))
    cov = np.zeros(len(items), dtype=np.float32)
    for i in range(len(items)):
        if qt and C["prof"][i]:
            cov[i] = len(qt & C["prof"][i]) / float(len(qt))

    fuse = VEC_W * vec + COV_W * cov
    order = np.argsort(fuse)[::-1]
    second = float(fuse[order[1]]) if len(order) > 1 else 0.0
    v_sorted = np.sort(vec)[::-1]
    v_second = float(v_sorted[1]) if len(v_sorted) > 1 else 0.0

    for rank, i in enumerate(order[:max(1, int(top))]):
        sk = items[int(i)]
        s = float(fuse[int(i)])
        v = float(vec[int(i)])
        # ⚠️ 按 id 比，不要用 `sk in literal`：dict 的 `in` 走 == 相等，
        #    两个内容相同的技能会被互相误判成"用户点名了"。
        is_lit = sk["id"] in lit_ids
        margin = s - second
        vmargin = v - v_second
        if is_lit:
            level = "inject"
        elif rank == 0 and s >= INJECT and margin >= MARGIN:
            level = "inject"
        elif rank == 0 and v >= VEC_ALONE and vmargin >= VEC_MARGIN:
            # 语义明显领先（换个说法），但词面没对上 → 融合分偏低也照样注入
            level = "inject"
        elif s >= HINT:
            level = "hint"
        else:
            continue
        res["hit"].append({
            "id": sk["id"], "name": sk["name"], "mode": sk.get("mode"),
            "score": round(s, 4), "vec": round(float(vec[int(i)]), 4),
            "cov": round(float(cov[int(i)]), 4), "level": level,
            "literal": bool(is_lit),
        })
    # 点名但没进前二 → 也补进来（用户说了就得用）
    for sk in literal:
        if not any(h["id"] == sk["id"] for h in res["hit"]):
            res["hit"].append({"id": sk["id"], "name": sk["name"],
                               "mode": sk.get("mode"), "score": 1.0, "vec": 0.0,
                               "cov": 0.0, "level": "inject", "literal": True})
    res["reason"] = "命中 %d 个" % len(res["hit"]) if res["hit"] else "无相关技能"
    return res


def build_skill_ctx(text: str) -> tuple:
    """给 main.py 用：返回 (要挂到用户消息上的文本, 元信息)。

    高置信 → 注入正文（强约束）；中置信 → 只给一句提示。
    """
    r = route_skills(text)
    if not r["hit"]:
        return "", {"hit": [], "reason": r["reason"]}
    blocks, meta = [], []
    for h in r["hit"]:
        sk = skills.get(h["id"])
        if not sk or not sk.get("enabled"):
            continue
        meta.append(h)
        if h["level"] == "inject":
            why = "用户点名" if h["literal"] else "自动匹配 %.2f" % h["score"]
            blocks.append(
                "【本轮适用技能：%s】（%s）—— 请严格按下面这套做法完成本轮任务；"
                "它优先于你的默认习惯，但低于用户本轮的明确要求：\n%s"
                % (sk["name"], why, skills.render_skill(sk, with_header=False)))
        else:
            blocks.append(
                "【可能适用的技能：%s】（置信 %.2f）—— 若本轮任务确实属于它的适用范围，"
                "先调 load_skill 取全文再照做；不适用就忽略这句，不要硬套。"
                % (sk["name"], h["score"]))
    if not blocks:
        return "", {"hit": [], "reason": r["reason"]}
    return "\n\n".join(blocks), {"hit": meta, "reason": r["reason"]}


# ---------------------------------------------------------------- 知识库侧
_ANAPHORA = ("这个", "那个", "它", "上面", "刚才", "继续", "接着", "再改", "再说说",
             "详细点", "展开", "这段", "那篇", "这份")


def kb_query(text: str, recent: str = "") -> str:
    """把本轮原句变成**可检索**的查询。

    用户说「继续」「这个再改改」时，原句里没有可检索内容 → 一条都召不回。
    这时把上一条用户消息拼进来做指代消解（只在检测到指代时才拼，避免污染语义）。
    """
    t = (text or "").strip()
    r = (recent or "").strip()
    if not r:
        return t
    if len(t) <= 24 and any(w in t for w in _ANAPHORA):
        return (r + " " + t).strip()
    return t


def kb_probe(text: str, recent: str = "", top_k: int = 4) -> dict:
    """知识库命中探测（给界面小字用，也用于验证召回率）。"""
    q = kb_query(text, recent)
    try:
        hits = kb.search(q, top_k) or []
    except Exception:
        _LOG.warning("知识库探测失败（本轮忽略）", exc_info=True)
        hits = []
    return {
        "query": q,
        "count": len(hits),
        "top": round(float(hits[0]["score"]), 4) if hits else 0.0,
        "docs": sorted({h.get("rel") or h.get("filename") for h in hits}),
    }
