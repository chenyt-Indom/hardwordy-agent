# -*- coding: utf-8 -*-
"""统一 RAG 向量库（SQLite）—— 知识库 kb_vec / 记忆库 mem_vec 两张表**分开**存。

为什么要单独建这一层（2026-12-21 用户要求「质量优先，怎么稳怎么来」）：
  · 原来的知识库索引是 `_vec.npy` + `_vec_meta.json`（两份文件，要同步写）；
    记忆库是 `_vec.npy` + `_vec_meta.json`（另一套，另一份）。
    两份索引**互相看不见**，也记不住「这个块是从哪个文件的哪个版本来的」——
    文件改一个字，mtime 变了，但索引里没有任何「内容哈希」，没法判断
    「是真改了，还是只是被碰了一下」。
  · 这里用一张 SQLite（WAL）把**向量 + 来源 + 版本指纹**放在一起：
      kb_vec    : 知识库的块级向量（rel / idx / text / vec / sha1 / updated_at）
      kb_files  : 每篇文档的**指纹档案**（文件名 rel、最后更新时间 mtime、大小 size、
                  sha1、块数、字数、主题归类 topic）—— 深度阅读就靠它比对「细微变化」
      mem_vec   : 记忆库的条目级向量（key / scope / text / vec / sha1）
      pending_write : 深度阅读**进行中**新写入的内容先落这里（用户要求：先落盘，更新完统一补）
      deep_jobs : 每次深度阅读的记录（谁触发的、读了什么、结果如何）
  · 两张表分开，语义上互不干扰；共用一套读写与连接管理。

⚠️ 这一层**只做存取**，不做业务判断（切块、比对、要不要重读都在 deepread.py）。
⚠️ 任何函数都不允许把异常甩给调用方以外的路径：读失败就当作「没有」，别把主流程带崩。
"""
import os
import json
import time
import sqlite3
import hashlib
import threading
import logging

import numpy as np

from . import config

logger = logging.getLogger(__name__)

DB_FILE = "rag_index.sqlite"
_SCHEMA_VER = 1
_lock = threading.RLock()
_conn = None


def db_path() -> str:
    return os.path.join(config.data("data"), DB_FILE)


def init_schema(c):
    """建表（幂等）。"""
    try:
        c.executescript(_SCHEMA)
        c.execute("INSERT OR IGNORE INTO meta(k, v) VALUES('schema_ver', ?)",
                  (str(_SCHEMA_VER),))
        c.commit()
    except Exception:
        logger.warning("ragstore 初始化表结构失败", exc_info=True)


def _connect():
    global _conn
    if _conn is not None:
        return _conn
    p = db_path()
    os.makedirs(os.path.dirname(p), exist_ok=True)
    c = sqlite3.connect(p, check_same_thread=False, timeout=30.0)
    c.execute("PRAGMA journal_mode=WAL")
    c.execute("PRAGMA synchronous=NORMAL")
    _conn = c
    init_schema(c)
    return c


_SCHEMA = """
CREATE TABLE IF NOT EXISTS kb_vec (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    rel TEXT NOT NULL,
    doc_id TEXT,
    idx INTEGER,
    text TEXT,
    vec BLOB,
    dim INTEGER,
    sha1 TEXT,
    updated_at REAL
);
CREATE INDEX IF NOT EXISTS ix_kb_vec_rel ON kb_vec(rel);

CREATE TABLE IF NOT EXISTS kb_files (
    rel TEXT PRIMARY KEY,
    doc_id TEXT,
    mtime REAL,
    size INTEGER,
    sha1 TEXT,
    n_chunks INTEGER,
    chars INTEGER,
    topic TEXT,
    updated_at REAL,
    note TEXT
);

CREATE TABLE IF NOT EXISTS mem_vec (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    key TEXT NOT NULL,
    scope TEXT,
    text TEXT,
    vec BLOB,
    dim INTEGER,
    sha1 TEXT,
    updated_at REAL
);
CREATE INDEX IF NOT EXISTS ix_mem_vec_key ON mem_vec(key);

CREATE TABLE IF NOT EXISTS pending_write (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    kind TEXT NOT NULL,
    payload TEXT,
    created_at REAL,
    done INTEGER DEFAULT 0
);

CREATE TABLE IF NOT EXISTS deep_jobs (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    kind TEXT,
    status TEXT,
    started_at REAL,
    finished_at REAL,
    result TEXT,
    error TEXT
);

CREATE TABLE IF NOT EXISTS meta (
    k TEXT PRIMARY KEY,
    v TEXT
);
"""


def conn():
    """拿连接（线程安全：一把锁串行化所有 SQL）。"""
    with _lock:
        return _connect()


def reset_conn() -> None:
    """测试用：把连接丢掉，下次重新开（换库/删库后调用）。"""
    global _conn
    with _lock:
        try:
            if _conn is not None:
                _conn.close()
        except Exception:                                    # noqa: BLE001
            logger.debug("关闭旧连接失败", exc_info=True)
        _conn = None


# =====================================================================
#  序列化
# =====================================================================
def pack_vec(v) -> bytes:
    a = np.asarray(v, dtype=np.float32).reshape(-1)
    return a.tobytes()


def unpack_vec(b):
    return np.frombuffer(b, dtype=np.float32)


def sha1_text(text: str) -> str:
    return hashlib.sha1((text or "").encode("utf-8", "ignore")).hexdigest()


def sha1_file(path: str) -> str:
    h = hashlib.sha1()
    try:
        with open(path, "rb") as f:
            for blk in iter(lambda: f.read(1 << 20), b""):
                h.update(blk)
        return h.hexdigest()
    except Exception:
        return ""


# =====================================================================
#  知识库：kb_vec + kb_files
# =====================================================================
def kb_file_map() -> dict:
    """{rel: {rel, doc_id, mtime, size, sha1, n_chunks, chars, topic, updated_at}}"""
    try:
        c = conn()
        with _lock:
            rows = c.execute(
                "SELECT rel, doc_id, mtime, size, sha1, n_chunks, chars, topic, "
                "updated_at, note FROM kb_files").fetchall()
    except Exception:
        logger.debug("kb_file_map 读取失败", exc_info=True)
        return {}
    out = {}
    for r in rows:
        out[r[0]] = {"rel": r[0], "doc_id": r[1], "mtime": r[2], "size": r[3],
                     "sha1": r[4], "n_chunks": r[5], "chars": r[6],
                     "topic": r[7], "updated_at": r[8], "note": r[9]}
    return out


def kb_put_doc(rel: str, doc_id: str, mtime: float, size: int, sha1: str,
               chunks: list, vectors, topic: str = "", chars: int = 0,
               note: str = "") -> int:
    """整篇替换：先删掉这篇的旧块，再写新块 + 指纹档案。返回写入块数。"""
    n = 0
    c = conn()
    with _lock:
        c.execute("DELETE FROM kb_vec WHERE rel = ?", (rel,))
        now = time.time()
        if vectors is not None and len(chunks):
            mat = np.asarray(vectors, dtype=np.float32)
            for i, ch in enumerate(chunks):
                txt = ch.get("text", "") if isinstance(ch, dict) else str(ch)
                v = mat[i] if i < len(mat) else None
                c.execute(
                    "INSERT INTO kb_vec(rel, doc_id, idx, text, vec, dim, sha1, updated_at) "
                    "VALUES(?,?,?,?,?,?,?,?)",
                    (rel, doc_id, i, txt, pack_vec(v) if v is not None else None,
                     int(len(v)) if v is not None else 0, sha1_text(txt), now))
                n += 1
        c.execute(
            "INSERT OR REPLACE INTO kb_files(rel, doc_id, mtime, size, sha1, n_chunks, "
            "chars, topic, updated_at, note) VALUES(?,?,?,?,?,?,?,?,?,?)",
            (rel, doc_id, float(mtime), int(size), sha1, n, int(chars), topic or "",
             now, note or ""))
        c.commit()
    return n


def kb_delete_doc(rel: str) -> None:
    try:
        c = conn()
        with _lock:
            c.execute("DELETE FROM kb_vec WHERE rel = ?", (rel,))
            c.execute("DELETE FROM kb_files WHERE rel = ?", (rel,))
            c.commit()
    except Exception:
        logger.debug("kb_delete_doc 失败", exc_info=True)


def kb_load():
    """整库读回：(chunks, vectors, files)。

    chunks = [{"doc_id","rel","idx","text"}]（和 kb.py 里的结构一致）
    vectors = np.float32 (N, dim) 或 None
    """
    try:
        c = conn()
        with _lock:
            rows = c.execute(
                "SELECT rel, doc_id, idx, text, vec, dim FROM kb_vec "
                "ORDER BY rel, idx").fetchall()
    except Exception:
        logger.debug("kb_load 失败", exc_info=True)
        return [], None, {}
    if not rows:
        return [], None, {}
    chunks, vecs = [], []
    for rel, doc_id, idx, text, blob, dim in rows:
        chunks.append({"doc_id": doc_id, "rel": rel, "idx": idx or 0,
                       "text": text or ""})
        if blob:
            vecs.append(unpack_vec(blob))
        else:
            vecs.append(None)
    files = kb_file_map()
    if vecs and all(v is not None for v in vecs):
        mat = np.asarray(vecs, dtype=np.float32)
    else:
        mat = None
    return chunks, mat, files


def kb_replace_all(chunks: list, vectors, files: dict) -> None:
    """整体重写（kb.py 的 _save_index 镜像用）：把内存索引原样同步进 SQLite。"""
    try:
        c = conn()
        with _lock:
            c.execute("DELETE FROM kb_vec")
            now = time.time()
            if vectors is not None and len(chunks):
                mat = np.asarray(vectors, dtype=np.float32)
                for i, ch in enumerate(chunks):
                    rel = ch.get("rel") or ""
                    txt = ch.get("text", "")
                    c.execute(
                        "INSERT INTO kb_vec(rel, doc_id, idx, text, vec, dim, sha1, updated_at) "
                        "VALUES(?,?,?,?,?,?,?,?)",
                        (rel, ch.get("doc_id") or "", int(ch.get("idx") or 0), txt,
                         pack_vec(mat[i]), int(mat.shape[1]), sha1_text(txt), now))
            for rel, f in (files or {}).items():
                c.execute(
                    "INSERT OR REPLACE INTO kb_files(rel, doc_id, mtime, size, sha1, "
                    "n_chunks, chars, topic, updated_at, note) VALUES(?,?,?,?,?,?,?,?,?,?)",
                    (rel, f.get("doc_id") or "", float(f.get("mtime") or 0),
                     int(f.get("size") or 0), f.get("sha1") or "",
                     int(f.get("n") or 0), int(f.get("chars") or 0),
                     f.get("topic") or "", now, f.get("note") or ""))
            c.commit()
    except Exception:
        logger.warning("kb_replace_all 写 SQLite 失败（不影响内存索引）", exc_info=True)


def kb_stats() -> dict:
    try:
        c = conn()
        with _lock:
            n_vec = c.execute("SELECT COUNT(*) FROM kb_vec").fetchone()[0]
            n_file = c.execute("SELECT COUNT(*) FROM kb_files").fetchone()[0]
            dim = c.execute("SELECT MAX(dim) FROM kb_vec").fetchone()[0] or 0
    except Exception:
        return {"chunks": 0, "docs": 0, "dim": 0}
    return {"chunks": int(n_vec), "docs": int(n_file), "dim": int(dim)}


# =====================================================================
#  记忆库：mem_vec
# =====================================================================
def mem_replace(items: list, mat) -> int:
    """整体重写记忆条目向量。items=[{key,scope,text}]，mat=(N,dim)。"""
    try:
        c = conn()
        with _lock:
            c.execute("DELETE FROM mem_vec")
            now = time.time()
            n = 0
            if mat is not None and len(items):
                m = np.asarray(mat, dtype=np.float32)
                for i, it in enumerate(items):
                    if i >= len(m):
                        break
                    txt = it.get("text") or ""
                    c.execute(
                        "INSERT INTO mem_vec(key, scope, text, vec, dim, sha1, updated_at) "
                        "VALUES(?,?,?,?,?,?,?)",
                        (it.get("key") or str(i), it.get("scope") or "", txt,
                         pack_vec(m[i]), int(m.shape[1]), sha1_text(txt), now))
                    n += 1
            c.commit()
            return n
    except Exception:
        logger.warning("mem_replace 写 SQLite 失败", exc_info=True)
        return 0


def mem_load():
    try:
        c = conn()
        with _lock:
            rows = c.execute(
                "SELECT key, scope, text, vec, dim FROM mem_vec ORDER BY id").fetchall()
    except Exception:
        return [], None
    if not rows:
        return [], None
    items, vecs = [], []
    for key, scope, text, blob, dim in rows:
        items.append({"key": key, "scope": scope, "text": text})
        vecs.append(unpack_vec(blob) if blob else np.zeros(1, dtype=np.float32))
    return items, np.asarray(vecs, dtype=np.float32)


def mem_stats() -> dict:
    try:
        c = conn()
        with _lock:
            n = c.execute("SELECT COUNT(*) FROM mem_vec").fetchone()[0]
            dim = c.execute("SELECT MAX(dim) FROM mem_vec").fetchone()[0] or 0
    except Exception:
        return {"items": 0, "dim": 0}
    return {"items": int(n), "dim": int(dim)}


# =====================================================================
#  更新期间的新写入（待补队列）
# =====================================================================
def pending_add(kind: str, payload) -> int:
    """深度阅读进行中写入的内容 → 先落盘到这里，等更新结束统一补向量化。"""
    try:
        c = conn()
        with _lock:
            cur = c.execute(
                "INSERT INTO pending_write(kind, payload, created_at, done) VALUES(?,?,?,0)",
                (kind, json.dumps(payload, ensure_ascii=False), time.time()))
            c.commit()
            return int(cur.lastrowid or 0)
    except Exception:
        logger.warning("pending_add 失败", exc_info=True)
        return 0


def pending_take(kind: str = "", limit: int = 200) -> list:
    """取出待处理的（未标记完成）。"""
    try:
        c = conn()
        with _lock:
            if kind:
                rows = c.execute(
                    "SELECT id, kind, payload, created_at FROM pending_write "
                    "WHERE done=0 AND kind=? ORDER BY id LIMIT ?", (kind, limit)).fetchall()
            else:
                rows = c.execute(
                    "SELECT id, kind, payload, created_at FROM pending_write "
                    "WHERE done=0 ORDER BY id LIMIT ?", (limit,)).fetchall()
    except Exception:
        return []
    out = []
    for r in rows:
        try:
            p = json.loads(r[2] or "{}")
        except Exception:
            p = {}
        out.append({"id": r[0], "kind": r[1], "payload": p, "created_at": r[3]})
    return out


def pending_done(ids) -> None:
    if not ids:
        return
    try:
        c = conn()
        with _lock:
            c.executemany("UPDATE pending_write SET done=1 WHERE id=?",
                          [(int(i),) for i in ids])
            c.commit()
    except Exception:
        logger.debug("pending_done 失败", exc_info=True)


def pending_count() -> int:
    try:
        c = conn()
        with _lock:
            return int(c.execute(
                "SELECT COUNT(*) FROM pending_write WHERE done=0").fetchone()[0])
    except Exception:
        return 0


# =====================================================================
#  深度阅读任务记录
# =====================================================================
def job_start(kind: str) -> int:
    try:
        c = conn()
        with _lock:
            cur = c.execute(
                "INSERT INTO deep_jobs(kind, status, started_at) VALUES(?,?,?)",
                (kind, "running", time.time()))
            c.commit()
            return int(cur.lastrowid or 0)
    except Exception:
        return 0


def job_finish(job_id: int, ok: bool, result: dict = None, error: str = "") -> None:
    if not job_id:
        return
    try:
        c = conn()
        with _lock:
            c.execute(
                "UPDATE deep_jobs SET status=?, finished_at=?, result=?, error=? WHERE id=?",
                ("done" if ok else "failed", time.time(),
                 json.dumps(result or {}, ensure_ascii=False, default=str),
                 error or "", job_id))
            c.commit()
    except Exception:
        logger.debug("job_finish 失败", exc_info=True)


def job_list(limit: int = 10) -> list:
    try:
        c = conn()
        with _lock:
            rows = c.execute(
                "SELECT id, kind, status, started_at, finished_at, result, error "
                "FROM deep_jobs ORDER BY id DESC LIMIT ?", (limit,)).fetchall()
    except Exception:
        return []
    out = []
    for r in rows:
        try:
            res = json.loads(r[5] or "{}")
        except Exception:
            res = {}
        out.append({"id": r[0], "kind": r[1], "status": r[2], "started_at": r[3],
                    "finished_at": r[4], "result": res, "error": r[6] or ""})
    return out


def info() -> dict:
    """给界面/接口看的库状态。"""
    return {"db": db_path(), "schema_ver": _SCHEMA_VER,
            "kb": kb_stats(), "mem": mem_stats(),
            "pending": pending_count()}
