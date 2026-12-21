# -*- coding: utf-8 -*-
"""本地知识库 + RAG 轻量检索。

- 用户可把领域知识文档保存到本地知识库（data/kb/*.txt 或 .md）
- 采用轻量 TF-IDF（词频 + 逆文档频率）向量化 + 余弦检索，
  无需额外下载大模型，完全本地、离线、占用小。
- 前端通过 RAG 开关控制是否启用检索增强。
"""
import os
import re
import json
import math
import time
import threading
import logging
import unicodedata

import numpy as np

from . import config
from . import embed as embed_mod
logger = logging.getLogger(__name__)

KB_DIR = config.data("data", "kb")
INDEX_FILE = os.path.join(KB_DIR, "_index.json")

STOP_WORDS = set("的 了 在 是 和 与 我 你 他 她 它 们 一 有 也 都 要 把 让 这 那 就 吗 呢 啊 吧 很 会 可以 请 并 及 或 上 下 中 的 关于 什么是 如何 怎么".split())


def _tokenize(text):
    """轻量分词：英文/数字按字词，中文按 2-gram 切分。
    中文 2-gram 可让检索匹配短语而无需额外分词库，完全本地零依赖。"""
    tokens = []
    for ch in re.findall(r"[\u4e00-\u9fa5_a-zA-Z0-9]+", text.lower()):
        # 纯中文段：2-gram
        if re.fullmatch(r"[\u4e00-\u9fa5]+", ch):
            for i in range(len(ch) - 1):
                tokens.append(ch[i:i + 2])
            # 保留单字符边界，避免 2 字词内部信息丢失
            if len(ch) == 1:
                tokens.append(ch)
        else:
            tokens.append(ch)
    return [w for w in tokens if w not in STOP_WORDS and w.strip()]


def _ensure_dir():
    os.makedirs(KB_DIR, exist_ok=True)


def ensure_dir() -> str:
    """确保知识库目录存在并放一份说明，返回路径（启动时调用）。

    用户直接把 .txt / .md 拷进这个目录就行，**不需要任何导入操作** ——
    检索时 `_build_index` 会按目录实际内容重建索引，放进去就能被查到。
    """
    _ensure_dir()
    readme = os.path.join(KB_DIR, "_说明.txt")
    if not os.path.exists(readme):
        try:
            with open(readme, "w", encoding="utf-8") as f:
                f.write("把领域资料放进这个文件夹即可被检索到，不需要重新导入。\n"
                        "支持任意格式（txt / md / pdf / docx / xlsx / pptx…），\n"
                        "也支持子文件夹 —— 按课程、按项目分门别类放，检索时照样找得到。\n"
                        "以 _ 开头的文件或文件夹会被忽略（说明和索引就放在这类名字下）。\n")
        except Exception:
            logger.debug("silent-except", exc_info=True)
    return KB_DIR


def _rel(path: str) -> str:
    """取相对知识库根的路径（子文件夹用 / 分隔，跨平台一致）。"""
    return os.path.relpath(path, KB_DIR).replace(os.sep, "/")


def _is_hidden(rel: str) -> bool:
    """任意一段以 _ 开头就跳过（说明文件、索引、用户想忽略的东西）。"""
    return any(p.startswith("_") for p in rel.split("/"))


def _safe_rel(name: str) -> str:
    """把名字收敛成**库内**的安全相对路径（支持子文件夹）。

    和生成文库同一套规则：挡 `..`、挡盘符、非法字符替换成 _。
    盘符要**明确拒绝**而不是悄悄剥掉 —— 否则 `D:/笔记.md` 会变成库里的
    `笔记.md`，用户以为写到了 D 盘（生成文库那边踩过这个坑）。
    """
    raw = str(name or "").strip().replace("\\", "/")
    if not raw:
        raise ValueError("文件名不能为空")
    if re.match(r"^[A-Za-z]:", raw):
        raise ValueError("不要写盘符（如 D:）—— 只能填知识库目录内的相对路径")
    raw = raw.lstrip("/")
    parts = []
    for p in raw.split("/"):
        p = p.strip()
        if not p or p == ".":
            continue
        if p == "..":
            raise ValueError("路径里不允许出现 ..")
        parts.append(re.sub(r'[<>:"|?*\x00-\x1f]', "_", p))
    if not parts:
        raise ValueError("文件名不合法")
    rel = "/".join(parts)
    full = os.path.abspath(os.path.join(KB_DIR, rel))
    root = os.path.abspath(KB_DIR) + os.sep
    if not full.startswith(root):
        raise ValueError("路径越界（只能写在知识库目录里）")
    return rel


def _iter_docs():
    """递归遍历知识库，产出 (rel, 绝对路径)。

    ⚠️ 遍历只留这一处。原来是"列目录"和"建索引"各写一遍 os.listdir ——
    加子目录支持时最容易只改一处，结果列表里有、检索里没有（或反过来）。
    """
    _ensure_dir()
    for root, dirs, files in os.walk(KB_DIR):
        dirs[:] = [d for d in dirs if not d.startswith("_")]
        for fn in files:
            if fn.startswith("_") or fn.endswith(".json"):
                continue
            # ★ 2026-11-28：密钥 / 可执行 / 数据库 / 压缩包不进知识库。
            #   实测：hardwordy.pem（完整 RSA 私钥）原来被当普通文本收进来了。
            if os.path.splitext(fn)[1].lower() in _DENY_EXT:
                continue
            full = os.path.join(root, fn)
            rel = os.path.relpath(full, KB_DIR).replace(os.sep, "/")
            if _is_hidden(rel):
                continue
            yield rel, full


_CN_DIGITS = {"零": 0, "〇": 0, "一": 1, "二": 2, "两": 2, "三": 3, "四": 4,
              "五": 5, "六": 6, "七": 7, "八": 8, "九": 9}


def _cn_to_num(text: str) -> str:
    """把中文数字换成阿拉伯数字，**只用于排序**（不改变显示）。

    「第一章」→「第1章」。不这么做的话，按拼音排出来是
    二、九、六、七、三、十、四、五、一 —— 用户完全看不懂这个顺序。
    """
    def conv(m):
        t = m.group(0)
        if len(t) == 1:
            if t == "十":
                return "10"                 # 单字「十」是个坑：不特判就漏掉
            return str(_CN_DIGITS.get(t, t))
        if "十" in t:                       # 十一 / 二十 / 二十三
            parts = t.split("十")
            head = _CN_DIGITS.get(parts[0], 1) if parts[0] else 1
            tail = _CN_DIGITS.get(parts[1], 0) if len(parts) > 1 and parts[1] else 0
            return str(head * 10 + tail)
        return "".join(str(_CN_DIGITS.get(c, c)) for c in t)

    return re.sub(r"[零〇一二两三四五六七八九十]+", conv, text)


def _sort_key(rel: str):
    """目录排序键：中文数字转阿拉伯 + 所有数字零填充。

    零填充是必须的：排序是按字符串比的，"第10章" < "第2章"
    （'1' < '2'），必须变成 0010 vs 0002 才是人期待的顺序。
    """
    out = []
    for part in rel.split("/"):
        t = _cn_to_num(part)
        t = re.sub(r"\d+", lambda m: m.group(0).zfill(4), t)
        out.append(t)
    return "/".join(out)


def _doc_id(path):
    """doc_id = 相对路径去掉扩展名（支持子文件夹，如 `课程/讲义1`）。

    用相对路径而不是 basename：子文件夹里出现同名文件时
    （`第一章/讲义.pdf` 和 `第二章/讲义.pdf`），basename 会在索引里
    **互相覆盖**，最后只有一个能被检索到 —— 另一个等于白放。
    """
    return os.path.splitext(_rel(path))[0]


def find_doc_path(doc_id: str) -> str:
    """按 doc_id（不含扩展名）找到实际文件路径。

    ⚠️ 以前检索里写死了 `did + ".txt"`，找不到再试 `".md"` ——
    PDF / Word 文档两个都试不中，取回空文本，于是就"检索不到"。
    """
    want = str(doc_id or "").strip().replace("\\", "/").lstrip("/")
    stem = os.path.splitext(want)[0]          # 允许传带扩展名的名字
    for rel, full in _iter_docs():
        if os.path.splitext(rel)[0] == stem:
            return full
    return ""


# ---------- 文本规范化（2026-11-13）----------
# PDF 提取出来的正文里常有「康熙部首」字符：⼈(U+2F08)、⼊(U+2F0A)、⻘(U+2ED8)…
# 它们看起来和「人」「入」「青」一模一样，**码位却不同**，于是：
#   · 关键词检索（BM25 / 查询词覆盖率）完全匹配不上 —— 用户搜「入团」，
#     文档里存的其实是「⼊团」，两个字永远对不上；
#   · 喂给模型的上下文里也全是怪字。
# 实测这篇《入团申请书》PDF 有 288/2379 = **12.1%** 的字符是这种。
# 做法：NFKC 先解决 U+2F00~2FDF（部首区，能转掉 96%），
#      NFKC 管不到的 U+2E80~2EFF（部首补充区）用一张小表兜底。
# 表里只放**有把握**的对应关系：宁可漏转一个字，也不能把字转错。
_RADICAL_MAP = str.maketrans({
    "⺠": "民", "⺼": "月", "⺮": "竹", "⺾": "艹", "⺿": "艹", "⻀": "艹",
    "⻂": "衤", "⻄": "西", "⻅": "见", "⻆": "角", "⻉": "贝", "⻋": "车",
    "⻐": "钅", "⻓": "长", "⻔": "门", "⻗": "雨", "⻘": "青", "⻙": "韦",
    "⻚": "页", "⻛": "风", "⻜": "飞", "⻢": "马", "⻣": "骨", "⻤": "鬼",
    "⻥": "鱼", "⻦": "鸟", "⻧": "卤", "⻨": "麦", "⻩": "黄", "⻬": "齐",
    "⻮": "齿", "⻰": "龙", "⻳": "龟",
})


def _norm_text(text: str) -> str:
    """把 PDF 提取出的康熙部首等兼容字符转回正常汉字。

    ⚠️ **不能整篇 normalize("NFKC")**：NFKC 会顺手把中文全角标点
    （，。？！：）转成半角，RAG 上下文喂给模型后看起来就不像中文了。
    实测改完「敬爱的团组织：」变成「敬爱的团组织:」—— 检索没问题，
    但显示变味。所以只对 U+2E80~U+2FDF（部首 / 部首补充区）逐字转换。
    """
    if not text:
        return text or ""
    # 绝大多数文本里一个部首字符都没有，先整体判断一次，避免无谓的逐字循环
    if not any(0x2E80 <= ord(c) <= 0x2FDF for c in text):
        return text
    out = []
    for ch in text:
        o = ord(ch)
        if 0x2E80 <= o <= 0x2FDF:
            out.append(unicodedata.normalize("NFKC", ch))
        else:
            out.append(ch)
    return "".join(out).translate(_RADICAL_MAP)


# 文档内容缓存：{文件名: (mtime, 文本)}
# 解析 PDF/docx 比读 txt 贵得多，而检索每次都要遍历全部文档 ——
# 没有缓存的话每问一句都要把所有 PDF 重解析一遍，慢到不可用。
_text_cache: dict = {}


def read_doc(path: str) -> tuple:
    """读取文档正文，返回 (文本, 说明)。

    ⚠️ 以前这里是 `open(path, encoding="utf-8").read()` ——
    遇到 PDF / Word 会直接抛 UnicodeDecodeError，
    连累 list_documents 整个崩掉，用户放进去的文档"检索不到"。
    现在统一走 doc_extract，支持 txt/md/pdf/docx/xlsx/pptx。
    """
    from . import doc_extract
    try:
        mtime = os.path.getmtime(path)
    except Exception:
        mtime = 0
    key = os.path.abspath(path)
    hit = _text_cache.get(key)
    if hit and hit[0] == mtime:
        return hit[1], hit[2]
    text, note = doc_extract.extract_text(path)
    # 在这里统一规范化，而不是在检索里临时转：
    # read_doc 是**所有**取正文路径的收口（list_documents / tree_text /
    # 建索引 / RAG 上下文），一处修全部受益，也不会出现
    # "检索用规范化的、显示用原始的"这种两套文本打架的情况。
    text = _norm_text(text)
    _text_cache[key] = (mtime, text, note)
    return text, note


def _read(path):
    """兼容旧调用：只要文本。"""
    return read_doc(path)[0]


# ---------- 文档管理 ----------
def list_documents():
    """列出知识库文档。

    读不出文字的（例如旧版 .doc/.wps）也会列出来，但带上 note 说明原因 ——
    让用户知道"文件在，是格式读不了"，而不是"我明明放进去了怎么没有"。
    """
    _ensure_dir()
    docs = []
    for rel, path in _iter_docs():
        text, note = read_doc(path)
        ext = os.path.splitext(rel)[1].lower().lstrip(".")
        docs.append({
            "id": _doc_id(path),
            "rel": rel,                                   # 相对路径（含子文件夹）
            "folder": os.path.dirname(rel),               # "" = 根目录
            "filename": os.path.basename(rel),
            "ext": ext,
            "size": os.path.getsize(path),
            "chars": len(text),
            "indexed": bool(text.strip()),
            "note": note,
            "updated_at": os.path.getmtime(path),
        })
    # 能检索的排前面；再按"转数字后的路径"排 —— 同层内就是自然顺序
    # （第一章 < 第二章 < 第十章），前端直接照这个顺序分组显示
    docs.sort(key=lambda d: (not d["indexed"], _sort_key(d["rel"])))
    return docs


def save_document(name: str, content: str) -> dict:
    """保存一份**纯文本**知识文档（界面上粘贴文字用的）。"""
    _ensure_dir()
    # 名字为空才用默认名；名字**不合法**（含 ..、盘符）要直接报错 ——
    # 静默回退成 doc_<时间戳>.txt 的话，用户以为存下了、回头根本找不到。
    # 注意：字符串可能本来就是 str，不用考虑 None
    if not str(name or "").strip():
        rel = f"doc_{int(time.time())}.txt"
    else:
        rel = _safe_rel(name)
    if not rel.lower().endswith((".txt", ".md")):
        rel += ".txt"
    path = os.path.join(KB_DIR, rel.replace("/", os.sep))
    os.makedirs(os.path.dirname(path) or KB_DIR, exist_ok=True)
    with open(path, "w", encoding="utf-8") as f:
        f.write(content)
    _text_cache.pop(os.path.abspath(path), None)   # ★ 覆盖写入要清缓存（和 save_bytes 一致）
    out = {"id": _doc_id(path), "rel": rel, "filename": os.path.basename(rel),
           "size": len(content), "updated_at": os.path.getmtime(path)}
    out.update(_index_after_write(path))           # ★ 2026-12-22（C8）：写入即入索引
    return out


def _indexable_rel(rel: str) -> bool:
    """这篇文档会不会进检索 / 深度阅读（和 _iter_docs 同一套跳过规则）。"""
    if not rel or _is_hidden(rel):
        return False
    if rel.lower().endswith(".json"):
        return False
    return os.path.splitext(rel)[1].lower() not in _DENY_EXT


def _fill_index_gaps() -> int:
    """内存索引缺了磁盘上还有的文档（还没被深度阅读过的）→ 增量补建，别让它们查不到。

    为什么要有这一步：写入即入索引走的是 SQLite（kb_vec）→ reload_from_store，
    而 SQLite 里只有「深度阅读读过」的文档。全新库里第一次上传时若不补，
    内存索引就只剩刚存的那一篇，之前放在目录里的其他文档会查不到。
    _build_index 是增量的：已经在索引里的（含刚从 SQLite 载入的）按 mtime/size 复用，
    只给缺的那几篇重切 + 向量化。
    """
    try:
        with _idx_lock:
            have = {str(f.get("rel") or "") for f in (_idx.get("files") or {}).values()}
        missing = [rel for _did, rel, _p, _m, _s in _doc_scan() if rel not in have]
        if not missing:
            return 0
        _build_index()
        return len(missing)
    except Exception:                                        # noqa: BLE001
        logger.debug("补建知识库索引缺档失败", exc_info=True)
        return 0


def _index_after_write(path: str) -> dict:
    """★ 2026-12-22（C8 跨库不一致修复）：写入即入索引 —— 存完立刻能被搜到。

    问题（交叉验证 C8）：save_document / save_bytes 只把文件落盘、不入索引，
    新存的文档 kb.search 0 命中，要等下一次「深度阅读」才进库。

    做法（和 memory._write_json → _index_touch 同一套思路：在写入口收口）：
      ① 直接调 deepread.process_kb_doc —— 和深度阅读**同一套**语义切块（带 s/e 偏移）、
         同一套向量化、同一个 ragstore.kb_put_doc：**整篇替换**（先按 rel 删旧块再写新块）
         → 重复写同一篇不会产生重复块；
      ② kb_files 里记的指纹（sha1 = 文件字节 sha1 / mtime / size）就是磁盘真值，
         和深度阅读自己写的一模一样 → deepread.diff_kb 之后看这篇是「没变」，
         指纹没被伪造，也不会让深度阅读误判成「没读过」；
      ③ apply_kb_topics() 补归类标签（和深度阅读流程一致，否则 verify 的
         「每块都有归类标签」会挂）；
      ④ reload_from_store() 把内存检索索引换成 SQLite 最新那份 → 立刻搜得到。

    两道「不入索引」的护栏（原来只有建索引那条路有，写入这条路没有）：
      · 扩展名 / 隐藏文件：_indexable_rel() 直接挡（.pem/.key/.json/_ 开头…不进索引）；
      · 正文含私钥/密钥特征：交给 deepread.process_kb_doc 统一判（和深度阅读同一口径，
        返回 secret=True → 不切块、不入 kb_vec，只记一条 0 块「已跳过」指纹）。

    任何失败都**不影响存盘**（写盘已经成功了）：返回 index_synced=False + index_note。
    """
    out = {"index_synced": False, "index_chunks": 0, "index_note": ""}
    try:
        rel = _rel(path)
        if not _indexable_rel(rel):
            out["index_note"] = "按规则不进索引（_ 开头 / .json / 密钥等扩展名）"
            return out
        if not os.path.isfile(path):
            out["index_note"] = "文件不存在"
            return out
        from . import deepread, ragstore
        st = os.stat(path)
        f = {"rel": rel, "doc_id": _doc_id(path), "path": path,
             "mtime": float(st.st_mtime), "size": int(st.st_size),
             "sha1": ragstore.sha1_file(path)}
        r = deepread.process_kb_doc(f)          # 语义切块 + 向量 + kb_put_doc（整篇替换）
        if r.get("error"):
            out["index_note"] = str(r.get("error"))
            # 向量后端不可用 → 整库退化为纯关键词索引时至少还能按关键词搜到；
            # 已经有向量的库不动（混合模式下无向量的块会被丢，不硬塞）。
            try:
                if _idx.get("vectors") is None:
                    _build_index()
            except Exception:                                # noqa: BLE001
                logger.debug("写入后退化关键词索引失败", exc_info=True)
            return out
        if r.get("secret"):
            # 含私钥/密钥特征：deepread.process_kb_doc 已按统一口径（kb._SECRET_MARKS）
            # 跳过 —— 不切块、不入 kb_vec，只记一条 0 块「已跳过」指纹。这里照实回报，
            # 不算已入索引；下面 reload 仍要做（万一这篇以前有旧块，已被清掉）。
            out["index_note"] = str(r.get("note") or "含私钥/密钥特征，已跳过不入索引")
        else:
            out["index_synced"] = True
            out["index_chunks"] = int(r.get("chunks") or 0)
            try:
                _apply = getattr(deepread, "apply_kb_topics", None)
                if callable(_apply):
                    _apply()                                 # 和深度阅读一致：补归类标签
            except Exception:                                # noqa: BLE001
                logger.debug("写入后归类失败（不影响检索）", exc_info=True)
        rs = reload_from_store()
        if not rs.get("ok"):
            out["index_note"] = out["index_note"] or (
                "向量库同步失败：%s" % (rs.get("error") or ""))
        _fill_index_gaps()
    except Exception as e:                                   # noqa: BLE001
        logger.warning("写入后同步索引失败（文档已存盘，不影响使用）", exc_info=True)
        out["index_note"] = str(e)[:200]
    return out


def save_bytes(name: str, data: bytes) -> dict:
    """保存**任意格式**的文档（PDF / Word / Excel …）到知识库。

    必须按二进制原样落盘 —— 之前上传接口是
    `(await file.read()).decode("utf-8", errors="replace")`，
    这会把 PDF 这类二进制文件**解码坏掉**再存进去，存进去就是垃圾。
    原始字节存好，读取时交给 doc_extract 解析。
    """
    _ensure_dir()
    if not str(name or "").strip():
        rel = f"doc_{int(time.time())}.txt"
    else:
        rel = _safe_rel(name)          # 非法名直接抛错，不静默改名
    path = os.path.join(KB_DIR, rel.replace("/", os.sep))
    os.makedirs(os.path.dirname(path) or KB_DIR, exist_ok=True)
    with open(path, "wb") as f:
        f.write(data)
    _text_cache.pop(os.path.abspath(path), None)   # 覆盖了旧文件要清缓存
    text, note = read_doc(path)
    out = {"id": _doc_id(path), "rel": rel, "filename": os.path.basename(rel),
           "size": len(data),
           "chars": len(text), "indexed": bool(text.strip()), "note": note,
           "updated_at": os.path.getmtime(path)}
    out.update(_index_after_write(path))           # ★ 2026-12-22（C8）：写入即入索引
    return out


def delete_document(name: str) -> bool:
    """删除文档。name 可以是相对路径（含子文件夹），也可以只是文件名。

    只给文件名、而子文件夹里存在**多个同名文件**时**拒绝删除**并返回 False ——
    猜错就删掉别人一份资料，代价太大，宁可让调用方给全路径。
    """
    _ensure_dir()
    try:
        rel = _safe_rel(name)
    except ValueError:
        return False
    path = os.path.join(KB_DIR, rel.replace("/", os.sep))
    if os.path.isfile(path):
        return _remove_file(path)
    # 兜底：只给了文件名时，在子文件夹里找；有歧义就不动
    base = os.path.basename(rel)
    hits = [full for r, full in _iter_docs() if os.path.basename(r) == base]
    if len(hits) == 1:
        return _remove_file(hits[0])
    if not hits:
        # **一个都没找到 → 文件本来就不在，算成功**。
        # 实测踩过：用户先在资源管理器里把文件删了，界面上还留着旧列表，
        # 再点「删除」→ 原来是 404「文档不存在」，用户看着莫名其妙
        # （"我就是要删它，它没了不正是我要的结果吗"）。
        # 删除是**幂等**的：目标状态"这个文件不存在"已经达到，就该算成功。
        return True
    # 多个同名文件：猜错就删掉别人一份资料，宁可让调用方给全路径
    return False


def _remove_file(path: str) -> bool:
    """删掉一个知识库文件；**文件本来就不在也算成功**。

    ⚠️ 这里必须容错 —— 实测踩过（日志里那条 FileNotFoundError 就是它）：
      ① 用户**先在资源管理器里把文件删了**，再回应用界面点「删除」→
         `os.remove` 抛 FileNotFoundError → 整个 /api/kb/delete 返回 500。
         用户看到"删除失败"，可文件明明已经没了，只会一头雾水。
      ② 本机还有一层"删除走回收站"的拦截，回收站环节失败也会抛别的异常。

    删除应当是**幂等**的：目标状态是"这个文件不存在"，它已经达到了，就该算成功。
    """
    try:
        os.remove(path)
        return True
    except FileNotFoundError:
        return True            # 本来就不在了 = 用户的目的已达成
    except Exception:
        logging.getLogger("uvicorn.error").warning(
            "删除知识库文档失败：%s", path, exc_info=True)
        return False


# ---------- 分块 ----------
# 块大小的取舍：太小 → 语义不完整、块数暴增；太大 → 又回到"整篇稀释"。
# 400 字左右是中文检索的常用甜点区，配合 70 字重叠避免答案被切在边界上。
CHUNK_TARGET = 420
CHUNK_MIN = 180
CHUNK_MAX = 720
CHUNK_OVERLAP = 70

# 混合检索权重：向量为主（语义泛化），关键词为辅（专有名词/编号/数字更准）
VEC_WEIGHT = 0.65
KW_WEIGHT = 0.35

# 阈值：低于这个分的不返回（用户要求"分数太低的不给"）。
# 这几个数是**实测校准**出来的，不是拍脑袋。
# ⚠️ 2026-11-28 重新校准（用户报「RAG 触发率不行」）：
#   旧值 0.40 明显偏低 —— 真实知识库上实测，12 条无关问句里 **6 条被误召回**
#   （「你好」注入 1220 字、「继续」714 字），真正相关的问句却并没有多召。
#   逐档扫过（正 7 条 / 负 12 条，bge-small-zh-v1.5，6 个块）：
#     0.40 → 误召回 6/12，漏召 1/7
#     0.44 → 误召回 1/12，漏召 1/7
#     0.46 → 误召回 0/12，漏召 1/7   ← 取这一档
#     0.48 → 误召回 0/12，漏召 2/7
#   漏掉那条是「介绍人」（vec 0.394、覆盖率 0）—— 原文里本来就没这个词，
#   属于库里确实没有这条信息，不算误杀；需要时模型还能用 search_knowledge 主动查。
#   ⚠️ bge 对中文短句的余弦基线天生就在 0.40 上下，所以这个值**不能低于 0.45**，
#      否则等于"任何问句都能召回"。
MIN_VEC = 0.46          # 纯语义相似度下限
MIN_COV = 0.50          # 查询词覆盖率下限（专有名词/编号靠它）
MIN_FINAL = 0.30        # 融合分下限

_INDEX_META = os.path.join(KB_DIR, "_vec_meta.json")
_INDEX_VEC = os.path.join(KB_DIR, "_vec.npy")
# ★ 2026-11-28：版本升到 3，**强制重建一次索引**。
#   原因：v2 索引里混进了知识库目录下的 `hardwordy.pem` —— 实测是**完整的
#   RSA 私钥**，被切成 5 块进了检索库，任何问句都可能把它召回、经 RAG 注入
#   上下文（走云端通道就等于把私钥上传给第三方）。
#   ⚠️ 只加过滤、不升版本号是**无效的**：磁盘上的旧索引会被 `_load_index`
#   原样载入，过滤只作用于"新建索引"那条路径，旧块照样能召回。
_INDEX_VERSION = 3

# 这些扩展名**永不进知识库索引**：密钥/证书、可执行文件、数据库、压缩包。
# ⚠️ 光靠扩展名不够（改个后缀就绕过了），真正的兜底是 _chunk_text 里的
#   内容级私钥检测；这里是第一道，省得白读一遍二进制。
_DENY_EXT = {
    ".pem", ".key", ".crt", ".cer", ".p12", ".pfx", ".jks", ".keystore",
    ".env", ".ini", ".cfg", ".conf",
    ".exe", ".dll", ".so", ".dylib", ".bin", ".dat", ".db", ".sqlite",
    ".zip", ".rar", ".7z", ".tar", ".gz", ".pyc",
}
# 私钥 / 云厂商密钥的特征串：命中即视为敏感内容，不建索引、不检索、不注入。
_SECRET_MARKS = (
    "BEGIN RSA PRIVATE KEY", "BEGIN PRIVATE KEY", "BEGIN OPENSSH PRIVATE KEY",
    "BEGIN EC PRIVATE KEY", "BEGIN DSA PRIVATE KEY", "BEGIN ENCRYPTED PRIVATE KEY",
    "SSH-RSA AAAA", "AKIA",          # AWS AccessKeyId 前缀
)


def _split_long(par: str, limit: int):
    """把超长段落按句末标点切成 <= limit 的片段。"""
    out, buf = [], ""
    for sent in re.split(r"(?<=[。！？；!?;\n])", par):
        if not sent:
            continue
        if len(buf) + len(sent) > limit and buf:
            out.append(buf)
            buf = sent
        else:
            buf += sent
        # 单句本身就超长（没有标点的长串）时硬切
        while len(buf) > limit:
            out.append(buf[:limit])
            buf = buf[limit:]
    if buf.strip():
        out.append(buf)
    return out


def _chunk_text(text: str):
    """把一篇文档切成检索用的块。

    策略：语义边界优先 —— 先按空行 / Markdown 标题切段落，
    段落太短就往后合并、太长就按句号再切，最后相邻块保留 70 字重叠。

    ⚠️ 这是本次改造的核心。原来是**整篇文档一个向量**：
    34.5 万字的 PDF 里某一段的匹配，会被整篇的平均词频稀释到接近 0，
    于是"文件明明在库里、就是检索不出来"。切成 400 字左右的块之后，
    每个块只跟"这一段"比，召回率的提升是数量级的。
    """
    text = (text or "").replace("\r\n", "\n").replace("\r", "\n")
    if not text.strip():
        return []
    # ★ 2026-11-28：内容级敏感信息兜底 —— 扩展名能改，内容改不了。
    #   实测踩到：`hardwordy.pem` 是完整 RSA 私钥，被切成 5 块进检索库，
    #   命中后经 RAG 注入上下文（云端通道 = 外泄给第三方）。
    _up = text.upper()
    if any(m in _up for m in _SECRET_MARKS):
        logging.getLogger("uvicorn.error").warning(
            "知识库文档含私钥/密钥特征，已跳过不建索引（该文件不会被检索、不会被注入）")
        return []

    paras, buf = [], ""
    for line in text.split("\n"):
        s = line.strip()
        if not s:
            if buf.strip():
                paras.append(buf)
            buf = ""
            continue
        # 标题行天然是语义边界，前面攒的内容先结块
        if re.match(r"^#{1,6}\s", s) and buf.strip():
            paras.append(buf)
            buf = s + "\n"
            continue
        buf += line + "\n"
    if buf.strip():
        paras.append(buf)

    merged, cur = [], ""
    for p in paras:
        p = p.strip()
        if not p:
            continue
        if len(p) > CHUNK_MAX:
            if cur:
                merged.append(cur)
                cur = ""
            merged.extend(_split_long(p, CHUNK_TARGET))
            continue
        if len(cur) + len(p) + 1 <= CHUNK_TARGET:
            cur = (cur + "\n" + p) if cur else p
        else:
            if cur:
                merged.append(cur)
            cur = p
    if cur:
        merged.append(cur)

    # 末尾单句成块检索价值低，还占 top_k 名额，并进前一块
    chunks = []
    for c in merged:
        if chunks and len(c) < CHUNK_MIN // 2:
            chunks[-1] = chunks[-1] + "\n" + c
        else:
            chunks.append(c)

    out, prev_tail = [], ""
    for c in chunks:
        out.append(((prev_tail + "\n" + c).strip() if prev_tail else c))
        prev_tail = c[-CHUNK_OVERLAP:] if len(c) > CHUNK_OVERLAP else c
    return out


# ---------- 索引（分块 + 向量 + BM25 倒排）----------
# 结构：
#   files   {doc_id: {"mtime":..., "size":..., "n": 块数, "rel":...}}
#   chunks  [{"doc_id","rel","idx","text"}]
#   vectors np.float32 (N, dim) —— 已 L2 归一化，余弦即点积
#   tokens  [list[str]] —— 仅内存，用于 BM25，不落盘（能从 text 重算）
_idx = {"sig": "", "files": {}, "chunks": [], "vectors": None, "tokens": []}
_idx_lock = threading.RLock()
_idx_state = {"building": False, "last_ms": 0, "last_n": 0, "error": ""}


def _doc_scan():
    """扫描当前文档，返回 [(doc_id, rel, path, mtime, size)]。"""
    out = []
    for rel, path in _iter_docs():
        try:
            st = os.stat(path)
        except OSError:
            continue
        out.append((_doc_id(path), rel, path, st.st_mtime, st.st_size))
    return out


def _load_index():
    """从磁盘载入索引；签名不匹配（换模型/换维度）就当作没有。"""
    global _idx
    sig = embed_mod.signature()
    try:
        with open(_INDEX_META, "r", encoding="utf-8") as f:
            meta = json.load(f)
    except Exception:
        meta = None
    if not meta or meta.get("version") != _INDEX_VERSION:
        return False
    # ⚠️ 模型换了（维度不同）必须重建 —— 否则余弦拿两个不同空间的向量算，
    # 结果是错的，而且**不会报错**，最难查
    if str(meta.get("sig")) != str(sig):
        return False
    vec_path = meta.get("vec_file") or _INDEX_VEC
    try:
        vectors = np.load(vec_path).astype(np.float32)
    except Exception:
        return False
    chunks = meta.get("chunks") or []
    if vectors.ndim != 2 or vectors.shape[0] != len(chunks):
        return False
    _idx = {"sig": sig, "files": meta.get("files") or {}, "chunks": chunks,
            "vectors": vectors, "tokens": [_tokenize(c.get("text", "")) for c in chunks]}
    return True


def _save_index():
    _ensure_dir()
    with _idx_lock:
        vectors = _idx.get("vectors")
        if vectors is None:
            vectors = np.zeros((0, 0), dtype=np.float32)
        # .npy 单独存：向量是二进制，塞进 json 会膨胀十几倍
        tmp_vec = _INDEX_VEC + ".tmp.npy"
        np.save(tmp_vec, vectors)
        meta = {"version": _INDEX_VERSION, "sig": _idx.get("sig", ""),
                "dim": int(vectors.shape[1]) if vectors.ndim == 2 else 0,
                "files": _idx.get("files", {}), "chunks": _idx.get("chunks", []),
                "vec_file": _INDEX_VEC, "built_at": time.time()}
        tmp_meta = _INDEX_META + ".tmp"
        with open(tmp_meta, "w", encoding="utf-8") as f:
            json.dump(meta, f, ensure_ascii=False)
        os.replace(tmp_vec, _INDEX_VEC)
        os.replace(tmp_meta, _INDEX_META)


def _embed_chunks(texts):
    """把块文本向量化；后端不可用时返回 None。"""
    if not texts:
        return np.zeros((0, 0), dtype=np.float32)
    return embed_mod.embed_texts(texts, is_query=False)


def _build_index(force: bool = False):
    """构建/增量更新索引。返回统计 dict。

    增量规则：文档的 mtime + size 都没变，就**原样复用**它的块和向量；
    只有变过的文档才重新分块 + 向量化。这样往库里加一篇新文档时，
    不需要把已有几百块全部重算一遍。
    """
    global _idx
    with _idx_lock:
        if _idx_state.get("building"):
            return {"ok": False, "error": "索引正在构建中"}
        _idx_state["building"] = True
    t0 = time.time()
    try:
        sig = embed_mod.signature()
        with _idx_lock:
            if force or not _idx.get("chunks") and not _idx.get("files"):
                _idx = {"sig": sig, "files": {}, "chunks": [], "vectors": None, "tokens": []}
            elif _idx.get("sig") != sig:
                _idx = {"sig": sig, "files": {}, "chunks": [], "vectors": None, "tokens": []}

        scan = _doc_scan()
        old_files = dict(_idx.get("files") or {})
        old_chunks = list(_idx.get("chunks") or [])
        old_vec = _idx.get("vectors")

        # 按文档把旧块分组（保持顺序，便于复用）
        old_by_doc = {}
        if old_vec is not None and len(old_chunks) == len(old_vec):
            for i, c in enumerate(old_chunks):
                old_by_doc.setdefault(c.get("doc_id"), []).append((c, old_vec[i]))

        new_files, new_chunks, new_vecs, need = {}, [], [], []
        for did, rel, path, mtime, size in scan:
            rec = old_files.get(did)
            reused = False
            if (not force and rec and rec.get("mtime") == mtime
                    and rec.get("size") == size and did in old_by_doc):
                pairs = old_by_doc[did]
                if len(pairs) == int(rec.get("n") or 0):
                    for c, v in pairs:
                        new_chunks.append(c)
                        new_vecs.append(v)
                    new_files[did] = rec
                    reused = True
            if reused:
                continue
            text, _note = read_doc(path)
            pieces = _chunk_text(text)
            if not pieces:
                continue
            base = len(new_chunks)
            for i, p in enumerate(pieces):
                new_chunks.append({"doc_id": did, "rel": rel, "idx": i, "text": p})
                new_vecs.append(None)          # 占位，待向量化
            new_files[did] = {"mtime": mtime, "size": size, "n": len(pieces), "rel": rel}
            need.append((base, len(pieces)))

        # 向量化：只算新块
        if need:
            pending = []
            for base, n in need:
                pending.extend(range(base, base + n))
            vecs = _embed_chunks([new_chunks[i]["text"] for i in pending])
            if vecs is None:
                # 没有向量后端：索引照样建（关键词检索可用），但不落盘向量
                for i in pending:
                    new_vecs[i] = None
                _idx_state["error"] = embed_mod.info().get("error") or "向量后端不可用"
            else:
                for k, i in enumerate(pending):
                    new_vecs[i] = vecs[k]

        # 组装：有向量的块留在索引里；整库都没有向量时退化为纯关键词模式
        has_vec = any(v is not None for v in new_vecs)
        if has_vec and new_vecs:
            keep = [i for i, v in enumerate(new_vecs) if v is not None]
            chunks = [new_chunks[i] for i in keep]
            vectors = np.asarray([new_vecs[i] for i in keep], dtype=np.float32)
        else:
            chunks = new_chunks
            vectors = None

        with _idx_lock:
            _idx = {"sig": sig, "files": new_files, "chunks": chunks,
                    "vectors": vectors,
                    "tokens": [_tokenize(c.get("text", "")) for c in chunks]}
        if vectors is not None:
            _save_index()
        _idx_state["last_ms"] = int((time.time() - t0) * 1000)
        _idx_state["last_n"] = len(chunks)
        _idx_state["error"] = "" if vectors is not None else _idx_state.get("error", "")
        return {"ok": True, "chunks": len(chunks), "docs": len(new_files),
                "embedded": vectors is not None,
                "ms": _idx_state["last_ms"], "sig": sig,
                "note": "" if vectors is not None else
                        ("向量后端不可用，已退化为关键词检索：" +
                         (embed_mod.info().get("error") or ""))}
    except Exception as e:
        logging.getLogger("uvicorn.error").warning("构建知识库索引失败", exc_info=True)
        _idx_state["error"] = str(e)
        return {"ok": False, "error": str(e)}
    finally:
        _idx_state["building"] = False


def ensure_index():
    """确保索引可用（首次检索时自动构建）。"""
    with _idx_lock:
        ready = bool(_idx.get("chunks")) or bool(_idx.get("files"))
    if not ready:
        _load_index()
    with _idx_lock:
        if not _idx.get("chunks"):
            # 优先用「深度阅读」写进 SQLite 的语义块 —— 和 ragstore 保持一致。
            # 否则一旦索引文件缺失，这里会退回旧的 _chunk_text 重建（粗粒度），
            # 界面看着正常、检索却跟深度阅读核对过的那份分叉（复核 D1）。
            try:
                r = reload_from_store()
                if r.get("ok"):
                    return {"ok": True, "chunks": int(r.get("chunks") or 0),
                            "docs": int(r.get("docs") or 0), "embedded": True, "ms": 0}
            except Exception:                                    # noqa: BLE001
                logging.getLogger("uvicorn.error").debug("ensure_index 回退 build", exc_info=True)
            return _build_index()
        # ⚠️ 这里要**重新取** vectors：原来是在 _load_index() 之前取的，
        # 加载成功后 vectors 仍是 None → 又白跑一次 _build_index()，
        # 而 _build_index 见磁盘 mtime/size 没变就复用旧块（复核 D1 附带发现）。
        if _idx.get("vectors") is None:
            return _build_index()
    return {"ok": True, "chunks": len(_idx.get("chunks") or []),
            "docs": len(_idx.get("files") or {}), "embedded": True, "ms": 0}


def reindex(force: bool = True):
    """手动重建索引（界面按钮用）。

    ⚠️ 语义块（精准切分 + s/e 偏移 + 归类）只存在于 SQLite 的 kb_vec 里。
    原来这里无条件走 `_build_index(force=True)` → 用旧的 `_chunk_text` 粗切分重建，
    内存块数（6）跟库里（7）分叉、s/e 全丢（复核 D3/AC-22）。
    所以：库里**有**块就直接按库重载；库是空的才退回重建。
    """
    if force:
        embed_mod.probe(force=True)
    try:
        r = reload_from_store()
        if r.get("ok") and int(r.get("chunks") or 0) > 0:
            return r
    except Exception:                                            # noqa: BLE001
        logging.getLogger("uvicorn.error").debug("reindex 重载失败", exc_info=True)
    return _build_index(force=force)


def reload_from_store():
    """【深度阅读】写进 SQLite 向量库之后，把内存检索索引换成库里最新的那份。

    为什么要有这一条：检索走的是内存里的 _idx（块 + 向量 + 倒排），
    而深度阅读是直接往 ragstore（SQLite）里写的 —— 不换一遍的话，
    界面上显示"已更新"，检索却还是旧内容（实测最容易漏掉的一步）。
    """
    global _idx
    try:
        from . import ragstore
    except Exception:                                        # noqa: BLE001
        return {"ok": False, "error": "ragstore 不可用"}
    chunks, mat, fmap = ragstore.kb_load()
    if not chunks or mat is None:
        return {"ok": False, "error": "向量库里没有可用数据"}
    files = {}
    for rel, f in (fmap or {}).items():
        did = f.get("doc_id") or _doc_id(os.path.join(KB_DIR, rel))
        files[did] = {"mtime": f.get("mtime") or 0, "size": f.get("size") or 0,
                      "n": int(f.get("n_chunks") or 0), "rel": rel}
    with _idx_lock:
        _idx = {"sig": embed_mod.signature(), "files": files, "chunks": chunks,
                "vectors": np.asarray(mat, dtype=np.float32),
                "tokens": [_tokenize(c.get("text", "")) for c in chunks]}
    # ⚠️ 必须落盘（2026-12-21 复核发现 D1）：只改内存的话，应用一重启
    # _load_index() 找不到新索引 → 又用旧的 _chunk_text 重建，语义切块全丢
    # （实测：4 块 → 1 块 411 字，界面显示"已更新完毕"但检索回到旧粒度）。
    try:
        _save_index()
    except Exception:                                            # noqa: BLE001
        logging.getLogger("uvicorn.error").warning("reload_from_store 落盘失败", exc_info=True)
    return {"ok": True, "chunks": len(chunks), "docs": len(files)}


def index_status():
    """索引状态（前端显示用）。"""
    # ⚠️ 先尝试从磁盘加载：应用刚启动时内存里是空的，
    # 不加载就报 chunks=0，界面上会显示"索引未建立"——
    # 可实际上索引好好躺在磁盘上（实测踩到，纯属误导用户）。
    with _idx_lock:
        if not _idx.get("chunks"):
            _load_index()
    with _idx_lock:
        chunks = len(_idx.get("chunks") or [])
        vectors = _idx.get("vectors")
        files = len(_idx.get("files") or {})
        sig = _idx.get("sig", "")
    info = embed_mod.info()
    return {"chunks": chunks, "docs": files, "embedded": vectors is not None,
            "dim": int(vectors.shape[1]) if vectors is not None and vectors.ndim == 2 else 0,
            "sig": sig, "backend": info.get("backend"), "model": info.get("model"),
            "ready": bool(info.get("ready")), "error": info.get("error") or _idx_state.get("error", ""),
            "building": bool(_idx_state.get("building")),
            "last_ms": _idx_state.get("last_ms", 0),
            "hint": "" if info.get("ready") else embed_mod.install_hint()}


def chunk_counts():
    """每篇文档在向量索引里被切成了几块：{rel: n}。

    前端要显示「2.4k 字 · 6 块」—— 块数直接反映这篇在检索时有多少个
    独立可比对的位置，比字数更能说明"检索粒度细不细"。
    ⚠️ 用 rel 归并而不是 doc_id：doc_id 是路径哈希，文档改名/移动后会变，
    而 rel 是用户看得懂、也是 /api/kb 里对得上的那个键。
    """
    with _idx_lock:
        if not _idx.get("chunks"):
            _load_index()
    with _idx_lock:
        out = {}
        for f in (_idx.get("files") or {}).values():
            rel = f.get("rel") or ""
            if rel:
                out[rel] = out.get(rel, 0) + int(f.get("n") or 0)
    return out


def _build_postings(tokens_list):
    """BM25 倒排：{term: [(chunk_i, tf)]} + 各块长度。"""
    post, lens = {}, []
    for i, toks in enumerate(tokens_list):
        lens.append(len(toks))
        cnt = {}
        for t in toks:
            cnt[t] = cnt.get(t, 0) + 1
        for t, f in cnt.items():
            post.setdefault(t, []).append((i, f))
    return post, lens


def _bm25(q_tokens, tokens_list, post=None, lens=None, k1=1.5, b=0.75):
    """标准 BM25。只遍历查询词命中的倒排链，不全库扫。"""
    n = len(tokens_list)
    if n == 0:
        return np.zeros(0, dtype=np.float32)
    if post is None:
        post, lens = _build_postings(tokens_list)
    avgdl = max(sum(lens) / max(n, 1), 1.0)
    scores = np.zeros(n, dtype=np.float32)
    for t in set(q_tokens):
        plist = post.get(t)
        if not plist:
            continue
        df = len(plist)
        idf = math.log(1.0 + (n - df + 0.5) / (df + 0.5))
        for i, f in plist:
            denom = f + k1 * (1.0 - b + b * lens[i] / avgdl)
            scores[i] += idf * f * (k1 + 1.0) / denom
    return scores


def _coverage(q_tokens, n: int, post) -> np.ndarray:
    """查询词在每块里的**覆盖比例**（0~1，有绝对意义）。

    这是阈值判断的依据。为什么不用 BM25 归一化分：
    BM25 分是"相对当前查询最大值"归一化的，命中一个常见词就能拿满分，
    跟"这段真的回答了问题"没关系 —— 实测查「年龄要求」时，
    一段讲"我学的东西将来要用到什么地方去"的无关段落，因为撞上"要求"
    两个字拿了 kw=1.000 排到第一。覆盖率则要求**查询里的词真的都在**，
    命中越多分越高，才有资格当阈值。
    """
    qset = set(q_tokens)
    if not qset:
        return np.zeros(n, dtype=np.float32)
    hit = {}
    for t in qset:
        for idx, _f in post.get(t, ()):
            hit[idx] = hit.get(idx, 0) + 1
    cov = np.zeros(n, dtype=np.float32)
    for idx, h in hit.items():
        cov[idx] = h / float(len(qset))
    return cov


def search(query: str, top_k: int = 6, min_score: float = None):
    """混合检索（语义向量 + BM25），返回最相关的**文档片段**（块级）。

    召回率的提升来自三件事：
      ① **块级检索** —— 不再拿整篇文档的平均向量去比，长文档里的一段话
         不会被整篇稀释掉（这是原来最大的问题）；
      ② **语义向量** —— 「发动机」能召回「引擎」，换个说法问也不再漏；
      ③ **BM25 兜底** —— 专有名词、条款编号、数字这类语义模型反而不敏感，
         靠关键词精确匹配补回来。

    返回字段兼容旧版（doc_id / score / content / filename / rel / folder），
    另外新增 vec_score / kw_score / chunk，方便排查"为什么这条排第一"。
    """
    query = (query or "").strip()
    if not query:
        return []
    ensure_index()
    with _idx_lock:
        chunks = list(_idx.get("chunks") or [])
        vectors = _idx.get("vectors")
        tokens_list = list(_idx.get("tokens") or [])
    if not chunks:
        return []
    q_tokens = _tokenize(query)
    if not q_tokens:
        return []
    n = len(chunks)

    # ① 关键词：BM25 管排序细节，**覆盖率**管阈值
    post, lens = _build_postings(tokens_list)
    kw = _bm25(q_tokens, tokens_list, post, lens)
    kw_max = float(kw.max()) if kw.size else 0.0
    kw_norm = (kw / kw_max) if kw_max > 0 else kw
    cov = _coverage(q_tokens, n, post)

    # ② 语义分（向量已 L2 归一化，余弦 = 点积）
    vec = None
    if vectors is not None and len(vectors) == n:
        qv = embed_mod.embed_texts([query], is_query=True)
        if qv is not None and getattr(qv, "shape", (0,))[0] == 1:
            vec = vectors @ qv[0]

    # ③ 融合：语义为主、覆盖率兜底（专有名词/编号/数字靠它）
    if vec is not None:
        final = VEC_WEIGHT * vec + KW_WEIGHT * cov
    else:
        final = cov.copy()

    # ④ 阈值过滤：分数太低的不返回（用户要求）
    # ⚠️ 判据是「语义分达标 **或** 覆盖率达标」，**不能拿融合分当硬门槛**：
    # 实测查「怎么让背景虚化」，正确文档语义分 0.411（已过线），
    # 但查询词一个都没在原文出现（覆盖率 0），融合分只有 0.267，
    # 于是被 0.30 的融合门槛误杀 —— 这类"换个说法问"正是向量检索的价值所在。
    # 融合分只用来排序，不负责拦截。
    picked = []
    for i in range(n):
        base = float(final[i])
        v = float(vec[i]) if vec is not None else 0.0
        c = float(cov[i])
        if min_score is not None and base < float(min_score):
            continue
        if vec is not None:
            ok = (v >= MIN_VEC) or (c >= MIN_COV)
        else:
            ok = c >= MIN_COV
        if not ok:
            continue
        picked.append((base, i, v, c, float(kw_norm[i])))
    # 同分时用 BM25 打破平局（排序更稳定，结果可复现）
    picked.sort(key=lambda x: (x[0], x[4]), reverse=True)

    # 同一篇文档最多占 top_k 的一半名额：否则一个长文档的相邻块会把
    # 其他同样相关的文档全挤掉，用户看到"怎么全是同一篇"。
    # ⚠️ 但**库里只有一篇文档时不能这么限**：6 个块全是它的，
    # 限成 2 条等于把最相关的块直接截掉（实测就是这样漏掉第 0 块的）。
    cand_docs = len({chunks[i].get("doc_id") for _f, i, _v, _c, _b in picked})
    per_doc = int(top_k) if cand_docs <= 1 else max(2, int(top_k) // 2)
    used = {}
    picked_texts = []
    results = []
    for f, i, v, k, bm in picked:
        c = chunks[i]
        did = c.get("doc_id") or ""
        if used.get(did, 0) >= per_doc:
            continue
        txt = c.get("text", "")
        # 相邻块之间有 70 字重叠，top_k 小的时候会把"同一段话"返回两遍
        # （实测：查「入团需要什么条件」，第 1、2 条内容有一半是重复的）。
        # 开头 120 字相同就认为是同一段，跳过。
        if any(txt[:120] and (txt[:120] in pt or pt[:120] in txt)
               for pt in picked_texts):
            continue
        used[did] = used.get(did, 0) + 1
        picked_texts.append(txt)
        rel = c.get("rel") or ""
        results.append({
            "doc_id": did,
            "score": round(f, 4),
            "vec_score": round(v, 4),
            "kw_score": round(k, 4),      # 查询词覆盖率（0~1，绝对意义）
            "kw_bm25": round(bm, 4),      # BM25 归一化分（仅参考）
            "chunk": c.get("idx"),
            "cite": "%s#%d" % (rel, int(c.get("idx") or 0)),   # 引用号：文件名 + 块号
            "topic": c.get("topic") or "",                    # 按原意归的类标签
            "content": c.get("text", ""),
            "filename": os.path.basename(rel),
            "rel": rel,
            "folder": os.path.dirname(rel),
        })
        if len(results) >= int(top_k):
            break
    return results


def tree_text(max_items: int = 200, head_chars: int = 50) -> str:
    """给模型看的知识库目录树（按文件夹分组）。

    为什么要树形：用户是按课程 / 项目建子文件夹来组织资料的，
    平铺一串文件名会让模型**看不出结构**，也就想不到"去某个文件夹里找"。
    带上每篇开头几十个字，模型才好判断"这篇是不是我要的"。
    """
    _ensure_dir()
    docs = list_documents()
    if not docs:
        return "（知识库是空的）"
    groups: dict = {}
    for d in docs:
        groups.setdefault(d.get("folder") or "", []).append(d)
    lines = []
    shown = 0
    # 根目录排最后，子文件夹按名字排 —— 看起来就像资源管理器
    for folder in sorted(groups, key=lambda x: (x == "", x)):
        items = groups[folder]
        lines.append("【%s】%d 篇" % (folder or "根目录", len(items)))
        for d in items:
            if shown >= max_items:
                break
            full = os.path.join(KB_DIR, d["rel"].replace("/", os.sep))
            text, _note = read_doc(full)
            head = (text or "").strip().replace("\n", " ")[:head_chars]
            mark = "" if d.get("indexed") else "（读不出文字：%s）" % (d.get("note") or "格式不支持")
            lines.append("  · %s %s%s" % (d["filename"], mark, head))
            shown += 1
    if len(docs) > shown:
        lines.append("…… 还有 %d 篇" % (len(docs) - shown))
    return "\n".join(lines)


def build_rag_context(query: str, top_k: int = 4) -> str:
    """把检索结果拼成可注入 system 的 RAG 上下文。

    只在**真的命中**时才有内容（无关提问的分数是 0，`search` 会直接返回空），
    所以这相当于"自动检索"：相关就自动带上，不相关一点都不占上下文。

    同时在末尾告诉模型还能用 search_knowledge 工具继续深挖 ——
    自动检索只给最相关的几段，需要更多细节或想先看目录时由模型自己决定。
    """
    results = search(query, top_k)
    if not results:
        return ""
    # 引用校准（2026-12-21）：注入上下文的每条都要过「引文 ↔ 块 ↔ 向量」核对 ——
    # 引文必须是该块原文子串、块 sha1 对得上、库内向量与重算余弦 ≥0.99，
    # 没过就明确标 ⚠，不让模型拿一条对不上号的引用去答题。
    cal_map = {}
    try:
        from . import deepread
        # 校**整块**（不是前 60 字）：只校开头的话，块尾被改动/分叉照样「通过」（复核 D7）
        items = [{"rel": r.get("rel") or "", "idx": int(r.get("chunk") or 0),
                  "quote": (r.get("content") or "")} for r in results]
        for it, cr in zip(items, deepread.calibrate_cites(items)):
            cal_map[(it["rel"], it["idx"])] = cr
    except Exception:                                            # noqa: BLE001
        logging.getLogger("uvicorn.error").debug("引用校准失败", exc_info=True)
    lines = ["【知识库资料】（来自用户导入的领域文档，**优先于联网结果采信**；"
             "回答时注明出自哪一篇）"]
    n_ok = 0
    for i, r in enumerate(results, 1):
        # 显示完整相对路径（含文件夹），模型才能说清"出自哪一篇"，
        # 也能据此知道该去哪翻更多资料
        tag = r.get("rel") or r.get("filename")
        idx = int(r.get("chunk") or 0)
        ck = cal_map.get((r.get("rel") or "", idx)) or {}
        ok = bool(ck.get("ok"))
        n_ok += 1 if ok else 0
        mark = "" if (ok or not ck) else " ⚠引用未校准：%s" % (ck.get("reason") or "")
        lines.append(f"[资料{i}]({tag} #块{idx}{mark})\n{r['content']}")
    lines.append("\n（引用校准：%d/%d 条通过「引文↔块↔向量」核对；引用时请带上 文件名 + 块号。）"
                 % (n_ok, len(results)))
    lines.append("\n（以上是自动检索到的相关片段，通常够用。"
                 "若需要更多细节、或想先看看知识库里都有哪些资料，"
                 "可调用 search_knowledge 工具（list_all=true 列目录）；"
                 "需要时效性信息时也可同时调用 web_search。）")
    return "\n".join(lines)
