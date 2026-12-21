"""启动自检：每次启动异步验证「全部依赖是否接通」，并给出两份召回率。

用户 2026-11-29 要求（原话要点）：
  ① 每次启动自动验证接通 —— 范围是**全部依赖**：MCP + 向量 + 知识库索引 + 本地模型；
  ② 启动后**异步**跑，不阻塞界面，出结果再推一条提示；
  ③ 某项失败**自动重试**一次，前端给「一键重连」；
  ④ 同时报两份召回率：MCP 工具自动调用召回、技能 + 知识库向量召回；
  ⑤ 顶栏状态灯（绿/黄/红）+ 悬停明细 + 启动推卡片 + 落盘日志。

设计要点：
  · **结论只来自真实调用**：MCP 走 tools/list 真实握手（refresh=True 强制重连），
    向量真编码一句话，知识库真检索一次，模型查真实 health —— 不读缓存充数。
  · 召回率要几秒，**24 小时内复用缓存**（force=True 才重算），避免每次启动都烧时间。
  · 全流程 try/except 兜住：自检自己挂了不能影响对话。
"""

from __future__ import annotations

import json
import logging
import os
import threading
import time

from . import config

_LOG = logging.getLogger("uvicorn.error")

_LOCK = threading.Lock()
_STATE = {"running": False, "started_at": 0.0}

RECALL_TTL = 24 * 3600          # 召回率缓存有效期（秒）
CRITICAL = ("mcp", "vector", "llm")   # 这几项挂了 = 红；其余挂了 = 黄


# ---------------------------------------------------------------- 路径 / IO
# ★ 2026-11-29 修：测试会把**替身检查项**跑出来的 red/yellow 假报告写进生产
#   目录（bootcheck/latest.json + bootcheck.log），把真实的启动自检记录冲掉，
#   界面上就显示「自检未通过」。根因是输出目录写死成 config.data("bootcheck")，
#   测试没有隔离手段，只能往生产目录写。
#   现在给一个显式的输出目录覆盖：测试用 set_output_dir(临时目录)，跑完还原。
#   生产路径行为完全不变（没人调 set_output_dir 时还是 data/bootcheck）。
_OUT_DIR = {"dir": ""}


def set_output_dir(path: str = "") -> str:
    """临时把自检的落盘目录指到别处（测试用）；传空串 = 恢复生产目录。"""
    old = _OUT_DIR.get("dir") or ""
    _OUT_DIR["dir"] = str(path or "")
    return old


def _dir() -> str:
    d = _OUT_DIR.get("dir") or config.data("bootcheck")
    os.makedirs(d, exist_ok=True)
    return d


def _latest_path() -> str:
    return os.path.join(_dir(), "latest.json")


def _recall_path() -> str:
    return os.path.join(_dir(), "recall.json")


def _log_path() -> str:
    return os.path.join(_dir(), "bootcheck.log")


def _now() -> str:
    return time.strftime("%Y-%m-%d %H:%M:%S")


def _read(path: str, default):
    try:
        with open(path, "r", encoding="utf-8") as f:
            return json.load(f)
    except Exception:                                   # noqa: BLE001
        return default


def _write(path: str, obj) -> None:
    try:
        tmp = path + ".tmp"
        with open(tmp, "w", encoding="utf-8") as f:
            json.dump(obj, f, ensure_ascii=False, indent=2)
        os.replace(tmp, path)
    except Exception:                                   # noqa: BLE001
        _LOG.warning("启动自检结果写盘失败：%s", path, exc_info=True)


def _append_log(report: dict) -> None:
    """一行一条 JSONL，用户说「只写日志文件我自己去看」也要能查。"""
    try:
        line = json.dumps({
            "at": report.get("at"), "status": report.get("status"),
            "source": report.get("source") or "boot",
            "elapsed_ms": report.get("elapsed_ms"),
            "checks": [{"id": c.get("id"), "ok": c.get("ok"),
                        "ms": c.get("ms"), "detail": c.get("detail")}
                       for c in (report.get("checks") or [])],
            "recall": {k: (v or {}).get("rate") if isinstance(v, dict) else None
                       for k, v in (report.get("recall") or {}).items()},
        }, ensure_ascii=False)
        with open(_log_path(), "a", encoding="utf-8") as f:
            f.write(line + "\n")
    except Exception:                                   # noqa: BLE001
        _LOG.debug("启动自检日志追加失败", exc_info=True)


# ---------------------------------------------------------------- 单项检查
def _chk_mcp() -> dict:
    """MCP：对每个启用的服务器真实做一次 tools/list 握手。"""
    from . import mcp
    servers = [s for s in mcp.load_servers() if s.get("enabled", True)]
    if not servers:
        return {"id": "mcp", "name": "MCP 插件", "ok": True, "level": "skip",
                "detail": "没有配置 MCP 服务器（在「🔌 MCP」里加一个即可）", "ms": 0}
    t0 = time.time()
    good, bad = [], []
    for s in servers:
        sid = s["id"]
        try:
            tmo = min(int(s.get("timeout") or 30), 30)
            tools = mcp.list_tools(sid, refresh=True, timeout=tmo)
            good.append("%s（%d 个工具）" % (s.get("name") or sid, len(tools)))
        except Exception as e:                          # noqa: BLE001
            bad.append("%s：%s" % (s.get("name") or sid, str(e)[:160]))
    ms = int((time.time() - t0) * 1000)
    ok = not bad
    detail = "、".join(good) if ok else ("成功：" + "、".join(good) + "；失败：" + "；".join(bad)
                                        if good else "；".join(bad))
    return {"id": "mcp", "name": "MCP 插件", "ok": ok,
            "level": "ok" if ok else "fail", "detail": detail, "ms": ms,
            "servers": len(servers), "failed": len(bad)}


def _chk_vector() -> dict:
    """向量：后端就绪 + 真编码一句话拿到维度。"""
    from . import embed
    t0 = time.time()
    st = embed.probe()
    if not st.get("ready"):
        return {"id": "vector", "name": "向量检索后端", "ok": False, "level": "fail",
                "detail": st.get("error") or "没有可用的向量模型", "ms": int((time.time() - t0) * 1000)}
    dim = 0
    try:
        v = embed.embed_texts(["启动自检"], is_query=True)
        # ⚠️ 返回的是 numpy 数组：不能写 `if v`（多元素数组的布尔值会抛
        #    "truth value of an array ... is ambiguous"）—— 实测踩过。
        dim = len(v[0]) if (v is not None and len(v)) else 0
    except Exception as e:                              # noqa: BLE001
        return {"id": "vector", "name": "向量检索后端", "ok": False, "level": "fail",
                "detail": "编码失败：%s" % str(e)[:160], "ms": int((time.time() - t0) * 1000)}
    ok = dim > 0
    return {"id": "vector", "name": "向量检索后端", "ok": ok,
            "level": "ok" if ok else "fail",
            "detail": "%s / %s / %d 维" % (st.get("backend"), st.get("model"), dim),
            "ms": int((time.time() - t0) * 1000)}


def _chk_kb() -> dict:
    """知识库索引：有文档就必须有块，并真检索一次确认能查。"""
    from . import kb
    t0 = time.time()
    st = kb.index_status()
    docs = int(st.get("docs") or 0)
    chunks = int(st.get("chunks") or 0)
    ms = lambda: int((time.time() - t0) * 1000)         # noqa: E731
    if docs <= 0:
        return {"id": "kb", "name": "知识库索引", "ok": True, "level": "skip",
                "detail": "知识库还没导入资料", "ms": ms()}
    if not st.get("ready"):
        return {"id": "kb", "name": "知识库索引", "ok": False, "level": "fail",
                "detail": "有 %d 篇文档，但向量后端未就绪，检索用不了" % docs, "ms": ms()}
    if chunks <= 0:
        return {"id": "kb", "name": "知识库索引", "ok": False, "level": "fail",
                "detail": "有 %d 篇文档但索引是空的（在知识库面板点「🔍 深度阅读（知识库）」）" % docs,
                "ms": ms()}
    try:
        hits = kb.search("启动自检", top_k=1)
    except Exception as e:                              # noqa: BLE001
        return {"id": "kb", "name": "知识库索引", "ok": False, "level": "fail",
                "detail": "试检索报错：%s" % str(e)[:160], "ms": ms()}
    return {"id": "kb", "name": "知识库索引", "ok": True, "level": "ok",
            "detail": "%d 篇 / %d 块，试检索返回 %d 条" % (docs, chunks, len(hits or [])),
            "ms": ms()}


def _chk_llm() -> dict:
    """本地模型（或云端通道）：Ollama 在线 + 本轮要用的模型就绪。"""
    from . import ollama_client
    t0 = time.time()
    h = ollama_client.OllamaClient().health()
    ch = str(h.get("model_channel") or "local")
    ok = bool(h.get("model_ready")) and (bool(h.get("online")) or ch == "cloud")
    detail = "%s · %s · %s" % (h.get("model") or "（未设置）",
                               "云端" if ch == "cloud" else "本地",
                               "就绪" if ok else "未就绪")
    if not ok:
        if ch == "cloud":
            detail += "（云端 Key 没配或无效）"
        elif not h.get("online"):
            detail += "（Ollama 没在跑）"
        else:
            detail += "（模型没下载）"
    return {"id": "llm", "name": "对话模型", "ok": ok,
            "level": "ok" if ok else "fail", "detail": detail,
            "ms": int((time.time() - t0) * 1000)}


CHECKS = (
    ("mcp", _chk_mcp),
    ("vector", _chk_vector),
    ("kb", _chk_kb),
    ("llm", _chk_llm),
)


def _safe(cid: str, fn) -> dict:
    """单项检查自己崩了也要变成一条「失败」，不能把整轮自检带崩。"""
    try:
        return fn()
    except Exception as e:                              # noqa: BLE001
        _LOG.warning("启动自检项 %s 抛异常", cid, exc_info=True)
        return {"id": cid, "name": cid, "ok": False, "level": "fail",
                "detail": "检查本身报错：%s" % str(e)[:200], "ms": 0}


# ---------------------------------------------------------------- 召回率
def measure_recall() -> dict:
    """实测召回率：MCP 工具 / 技能 / 知识库，各自独立算，不混在一起。"""
    from . import recall_cases as RC
    out = {"ts": time.time(), "at": _now(), "cached": False}

    # ① MCP 工具召回 —— 走**生产路由** mcp.route()，不是另写一套
    try:
        from . import mcp
        enabled = {s["id"] for s in mcp.load_servers() if s.get("enabled", True)}
        cases = [c for c in RC.MCP_CASES if c[1] in enabled]
        if not cases:
            out["mcp"] = {"n": 0, "note": "没有配置 fetch / memory 这类 MCP 服务器，跳过"}
        else:
            hit, miss = 0, []
            for q, sid, tool in cases:
                r = mcp.route(q, top=5)
                if any(x.get("sid") == sid and x.get("tool") == tool for x in (r or [])):
                    hit += 1
                else:
                    miss.append(q[:22])
            out["mcp"] = {"n": len(cases), "hit": hit,
                          "rate": round(hit / len(cases), 3), "miss": miss[:6]}
    except Exception as e:                              # noqa: BLE001
        out["mcp"] = {"error": str(e)[:200]}

    # ② 技能召回
    try:
        from . import intent_router
        hit, miss = 0, []
        cases = RC.SKILL_CASES
        for q, expect in cases:
            r = intent_router.route_skills(q, top=2)
            names = [h.get("name") for h in (r.get("hit") or [])]
            if expect in names:
                hit += 1
            else:
                miss.append("%s→%s" % (q[:16], "/".join(names) or "无"))
        out["skill"] = {"n": len(cases), "hit": hit,
                        "rate": round(hit / len(cases), 3), "miss": miss[:6]}
    except Exception as e:                              # noqa: BLE001
        out["skill"] = {"error": str(e)[:200]}

    # ③ 知识库召回 —— 知识库是用户自己的资料，没有人工标注，
    #    用「文档标题当查询、看能否召回它自己」当**代理指标**（报告里会标 proxy）。
    try:
        from . import kb
        docs = [d for d in kb.list_documents() if d.get("indexed")][:30]
        hit, total, miss = 0, 0, []
        for d in docs:
            stem = os.path.splitext(d.get("filename") or "")[0]
            q = stem.replace("_", " ").replace("-", " ").strip()
            if len(q) < 2:
                continue
            total += 1
            hits = kb.search(q, top_k=4) or []
            names = [str(h.get("rel") or h.get("filename") or "") for h in hits]
            if any(d.get("rel") and (d["rel"] == n or d.get("filename") in n) for n in names):
                hit += 1
            else:
                miss.append(q[:20])
        out["kb"] = {"n": total, "hit": hit,
                     "rate": round(hit / total, 3) if total else 0.0,
                     "miss": miss[:6], "proxy": True}
    except Exception as e:                              # noqa: BLE001
        out["kb"] = {"error": str(e)[:200]}

    rates = [out.get(k, {}).get("rate") for k in ("skill", "kb")
             if isinstance(out.get(k, {}).get("rate"), (int, float))]
    out["skill_kb"] = round(sum(rates) / len(rates), 3) if rates else None
    return out


def get_recall(force: bool = False) -> dict:
    """24 小时内复用缓存；force=True 重算。"""
    d = _read(_recall_path(), {})
    if not force and d and (time.time() - float(d.get("ts") or 0) < RECALL_TTL):
        d["cached"] = True
        return d
    d = measure_recall()
    _write(_recall_path(), d)
    return d


# ---------------------------------------------------------------- 总流程
def run(retry: int = 1, with_recall: bool = True, force_recall: bool = False,
        source: str = "boot") -> dict:
    """跑一遍全量自检，返回报告并落盘。

    source="test" 表示这是回归测试跑的（配合 set_output_dir 隔离），
    正常启动/手动自检都是 "boot"。
    """
    t0 = time.time()
    results = []
    for cid, fn in CHECKS:
        r = _safe(cid, fn)
        if not r.get("ok") and retry > 0:
            time.sleep(1.2)                             # 给刚起来的进程一点时间
            r2 = _safe(cid, fn)
            r2["retried"] = True
            r = r2
        results.append(r)

    recall = None
    if with_recall:
        try:
            recall = get_recall(force=force_recall)
        except Exception as e:                          # noqa: BLE001
            recall = {"error": str(e)[:200]}

    bad = [r for r in results if not r.get("ok")]
    bad_crit = [r for r in bad if r.get("id") in CRITICAL]
    status = "red" if bad_crit else ("yellow" if bad else "green")
    passed = len(results) - len(bad)
    report = {
        "ok": True,
        "at": _now(),
        "boot_id": "%s-%d" % (time.strftime("%Y%m%d%H%M%S"), os.getpid()),
        "elapsed_ms": int((time.time() - t0) * 1000),
        "status": status,
        "source": source,
        "summary": "%d/%d 项通过" % (passed, len(results)),
        "checks": results,
        "recall": recall,
    }
    _write(_latest_path(), report)
    _append_log(report)
    _LOG.info("启动自检：%s（%s，%d ms）", report["summary"], status, report["elapsed_ms"])
    return report


def latest() -> dict:
    """给前端用：最近一次报告 + 是否正在跑。"""
    d = _read(_latest_path(), {})
    return {"ok": True, "running": bool(_STATE.get("running")), "report": d or None}


def _spawn(delay: float, force_recall: bool) -> bool:
    with _LOCK:
        if _STATE.get("running"):
            return False
        _STATE["running"] = True
        _STATE["started_at"] = time.time()

    def _go():
        try:
            if delay:
                time.sleep(delay)
            run(retry=1, with_recall=True, force_recall=force_recall)
        except Exception:                               # noqa: BLE001
            _LOG.warning("启动自检整体失败（不影响对话）", exc_info=True)
        finally:
            with _LOCK:
                _STATE["running"] = False
    threading.Thread(target=_go, daemon=True, name="bootcheck").start()
    return True


def start(delay: float = 2.5) -> bool:
    """应用启动时调它：等启动流程走完再跑，不抢 IO、不阻塞界面。"""
    return _spawn(delay, force_recall=False)


def run_async(force_recall: bool = True) -> bool:
    """前端「立即自检 / 一键重连」用：马上跑，不等。"""
    return _spawn(0.0, force_recall=force_recall)


def reconnect() -> dict:
    """一键重连：丢掉所有 MCP 连接、强制重探向量，再跑一遍全量自检。"""
    try:
        from . import mcp
        mcp.stop_all()
    except Exception:                                   # noqa: BLE001
        _LOG.debug("重连时停止 MCP 失败", exc_info=True)
    try:
        from . import embed
        embed.probe(force=True)
    except Exception:                                   # noqa: BLE001
        _LOG.debug("重连时重探向量失败", exc_info=True)
    return run(retry=1, with_recall=True, force_recall=True)
