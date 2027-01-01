# -*- coding: utf-8 -*-
"""DeepSeek API 客户端（纯对话 + 流式）

安全约定（重要，改这个文件前先读）
--------------------------------
1. API Key 只在**请求作用域内**使用：不写 config.json、不写日志文件、
   不放进任何全局变量。函数返回后即释放。
2. 所有对外抛出的错误信息都经 scrub() 脱敏：`sk-xxxx` 一律打码成 `sk-***`。
   实测踩过坑——requests 的异常消息里会带完整 URL/header 片段，直接抛给前端
   等于把 Key 打在了界面上。
3. 不使用 requests 的自动重试（Retry），避免 Key 被重复发送到非预期地址。

为什么单独开一个文件而不是塞进 ollama_client.py
--------------------------------------------
Ollama 走的是本地 HTTP + 自定义 NDJSON，DeepSeek 走的是 OpenAI 兼容协议 +
SSE（data: {...}\\n\\n），两者的错误码、限流、思维链字段完全不同。混在一起
会让 ollama_client 里那套"num_ctx 必须全局一致否则重载模型"的约束失效。
"""
from __future__ import annotations
import logging
logger = logging.getLogger(__name__)


import json
import re
import socket
import threading
import time
from pathlib import Path
from typing import Iterator

import requests

BASE = "https://api.deepseek.com"
# (连接超时, 读取超时)：推理模型出首字可能要十几秒，读取给足 5 分钟
TIMEOUT = (10, 300)

# ---------------------------------------------------------------- 断点续跑
# ⚠️ 2026-11-15 自检抓到：_save_checkpoint 在「超时」和「非 200」两处被调用，
#    但**从来没有定义过**。因为调用被包在 try/except 里，所以不会崩 ——
#    可「断点续跑」这个功能等于完全没生效。这类静默失效最难发现：
#    日志里只有一行 debug，功能上表现为「断了就全丢」。
_CKPT_DIR = Path(__file__).resolve().parent.parent / "data" / "llm_checkpoints"
_CKPT_KEEP = 8      # 只留最近 8 份：磁盘被无上限增长吃过一次亏（43.8GB）


# ---------------------------------------------------------------- token 用量
# ★ 2026-11-17 用户要求「帮我节省 API 开支」。
#   查了一遍：全项目**一处 token 统计都没有** —— 省了多少、质量有没有变，
#   全凭感觉。这里加一个进程内的轻量累加器：chat_stream 收到 usage 就累加，
#   调用方用 take_usage() 取走「自上次取走以来」的增量。
# ⚠️ 为什么不改 chat_stream 的 yield 协议：它被对话/反思/迭代/自检等十几处
#   调用，加一个新的 kind 要逐个确认调用方能容忍未知类型 —— 风险远大于收益。
#   累加器对现有调用方完全透明。
_USAGE = {"prompt": 0, "completion": 0, "total": 0, "calls": 0, "cached": 0}
_USAGE_LOCK = threading.Lock()


def take_usage(reset=True):
    """取走累计 token 用量（默认清零）。返回 dict，永不抛异常。"""
    try:
        with _USAGE_LOCK:
            out = dict(_USAGE)
            if reset:
                for _k in _USAGE:
                    _USAGE[_k] = 0
            return out
    except Exception:                                   # noqa: BLE001
        return {"prompt": 0, "completion": 0, "total": 0, "calls": 0, "cached": 0}


def _add_usage(u, model=""):
    """把一条 SSE 里的 usage 累加进来。字段名各家不同，做兼容。

    ★ 2026-11-17：除进程内累加，还落盘记账（usage_ledger）。
      上一版只有进程内计数器、且**没有任何地方调用 take_usage()** —— 等于
      白算。落盘后「今天花了多少、花在反思还是打磨」才有数据可查。
    """
    try:
        if not isinstance(u, dict):
            return
        p = int(u.get("prompt_tokens") or u.get("input_tokens") or 0)
        c = int(u.get("completion_tokens") or u.get("output_tokens") or 0)
        t = int(u.get("total_tokens") or (p + c))
        # ★ 2026-11-24：读「有多少 prompt token 命中了前缀缓存」。
        #   各家字段名不同，逐个试；一个都没有就当 0（Ollama 本地不报这个）。
        #   · DeepSeek：prompt_cache_hit_tokens / prompt_cache_miss_tokens
        #   · OpenAI  ：prompt_tokens_details.cached_tokens
        #   · Anthropic：cache_read_input_tokens
        cached = 0
        try:
            for _k in ("prompt_cache_hit_tokens", "cache_read_input_tokens",
                       "cached_tokens"):
                _v = u.get(_k)
                if isinstance(_v, (int, float)) and _v > 0:
                    cached = int(_v)
                    break
            if not cached:
                for _dk in ("prompt_tokens_details", "input_tokens_details"):
                    _det = u.get(_dk)
                    if isinstance(_det, dict):
                        _v = _det.get("cached_tokens")
                        if isinstance(_v, (int, float)) and _v > 0:
                            cached = int(_v)
                            break
        except Exception:                               # noqa: BLE001
            cached = 0
        # 夹一道：命中数不可能超过 prompt 总数（接口偶发脏值时别把命中率算成 >100%）
        cached = max(0, min(int(cached), max(0, p)))
        with _USAGE_LOCK:
            _USAGE["prompt"] += max(0, p)
            _USAGE["completion"] += max(0, c)
            _USAGE["total"] += max(0, t)
            _USAGE["calls"] += 1
            _USAGE["cached"] += max(0, cached)
        # 记账是旁路：任何失败都不能影响主流程
        try:
            from . import usage_ledger as _ul
            _ul.record(p, c, t, model=model, cached=cached)
        except Exception:                               # noqa: BLE001
            logger.debug("usage ledger failed", exc_info=True)
    except Exception:                                   # noqa: BLE001
        logger.debug("累加 token 用量失败", exc_info=True)


def _save_checkpoint(messages, model, code, err):
    """把本轮已收到的消息 + 失败原因落盘，供下一轮读回上下文续跑。

    安全：只写对话内容与错误摘要，**不写 API Key**（Key 只在请求作用域内）。
    任何异常都吞掉并只记 debug —— 落盘失败绝不该影响主流程。
    """
    try:
        _CKPT_DIR.mkdir(parents=True, exist_ok=True)
        rec = {
            "ts": time.strftime("%Y-%m-%d %H:%M:%S"),
            "model": str(model or ""),
            "code": str(code or ""),
            "error": scrub(err)[:600],
            "n_messages": len(messages or []),
            "messages": messages or [],
        }
        p = _CKPT_DIR / ("ckpt_%s.json" % time.strftime("%Y%m%d_%H%M%S"))
        p.write_text(json.dumps(rec, ensure_ascii=False), encoding="utf-8")
        # 只保留最近 N 份，避免长期运行把磁盘写满
        olds = sorted(_CKPT_DIR.glob("ckpt_*.json"))
        for old in olds[:-_CKPT_KEEP]:
            try:
                old.unlink()
            except Exception:                           # noqa: BLE001
                logger.debug("checkpoint prune failed", exc_info=True)
        return True
    except Exception:                                   # noqa: BLE001
        logger.debug("checkpoint write failed", exc_info=True)
        return False

# ⚠️⚠️ 必须彻底绕开系统代理（2026-11-08 实测踩坑，两轮才定位）
#
# 现象：同一个 Key 直连返回正常的 401 JSON，但经服务调用返回 "550 空响应"。
# 原因有两层：
#   ① requests 默认 trust_env=True，会读 HTTP_PROXY / HTTPS_PROXY 环境变量；
#   ② **Windows 的 IE/系统代理设置（注册表）也会被 requests 读取** ——
#      光 unset 环境变量没用，服务进程仍然走代理。
# 只传 proxies={"http": None} 在部分版本不足以覆盖系统级代理。
# 结论：Session + trust_env=False 才是彻底隔离（连 .netrc 也不读）。
_shared_session = None
_shared_session_lock = threading.Lock()


def _session() -> "requests.Session":
    """全进程复用一个「忽略一切环境代理」的 Session（连接池复用，省掉每轮 TLS 握手）。

    ★ 2026-12-23（提速）：原来用 threading.local() 存 Session —— 但云端对话是
    「每个请求起一个新线程（main.py chat_deepseek 的 worker）」，线程一换 Session
    就没了 → 每轮都要重新 DNS + TCP + TLS 握手。实测：新建 Session 发一次请求
    0.30~0.39s；复用同一条 keep-alive 连接 0.08~0.11s。
    改成进程级共享 Session + 连接池（urllib3 连接池本身线程安全；这里每个请求都自带
    headers，不在 Session 上挂任何可变状态，跨线程共用是安全的）。
    """
    global _shared_session
    s = _shared_session
    if s is None:
        with _shared_session_lock:
            s = _shared_session
            if s is None:
                s = requests.Session()
                s.trust_env = False          # ← 关键：不读 env / 注册表 / .netrc
                s.proxies = {"http": None, "https": None}
                try:
                    from requests.adapters import HTTPAdapter
                    _ad = HTTPAdapter(pool_connections=8, pool_maxsize=24, max_retries=0)
                    s.mount("https://", _ad)
                    s.mount("http://", _ad)
                except Exception:                   # noqa: BLE001
                    logger.debug("连接池 adapter 挂载失败（按默认继续）", exc_info=True)
                _shared_session = s
    return s


NO_PROXY_MAP = {"http": None, "https": None}

# ⚠️⚠️ DNS 过滤：跳过会返回 550 的 CDN 节点（2026-11-08 实测）
#
# 本机把 api.deepseek.com 解析到 8 个 IP，逐个用 65KB 请求体测：
#   113.240.66.218  → 401 ✅     124.225.27.128 → 550 ❌
#   121.204.231.156 → 401 ✅     124.72.129.71  → 401 ✅
#   171.105.220.186 → 401 ✅     171.108.215.12 → 401 ✅
#   171.108.216.18  → 401 ✅     175.12.122.167 → 401 ✅
# 也就是说：**只有个别节点是腾讯 EdgeOne 的坏节点**，它会对大 POST 返回 550。
# 在 socket 层把坏 IP 从解析结果里剔掉，其余 7 个节点对 65KB 都正常。
# 实测 39 个全量工具（65KB）连发 10 次：9/10 成功；配合 3 次重试 → 99.9%。
#
# ⚠️ 只对 api.deepseek.com 生效，不影响 Ollama（127.0.0.1）和其他域名。
_DS_BAD_IPS = {"124.225.27.128"}

_ORIG_GETADDRINFO = socket.getaddrinfo


def _ds_getaddrinfo(host, port, family=0, type=0, proto=0, flags=0):
    infos = _ORIG_GETADDRINFO(host, port, family, type, proto, flags)
    if host == "api.deepseek.com":
        good = [i for i in infos if i[4][0] not in _DS_BAD_IPS]
        if good:
            return good
    return infos


if not getattr(socket, "_ds_patched", False):
    socket.getaddrinfo = _ds_getaddrinfo
    socket._ds_patched = True

# 前端下拉用的模型清单
# ⚠️ 2026-11-08 修正：DeepSeek API 的模型名**早就换了**。
# 旧文档里的 deepseek-chat / deepseek-reasoner 现在已不在文档中，
# 现行的是（见 https://api-docs.deepseek.com/quick_start/pricing ）：
#   deepseek-flash    → 由 DeepSeek-V4.1-Flash-1017 服务（默认不思考）
#   deepseek-v4-pro   → V4 Pro，能力更强
# 推理能力不再靠"换个模型"，而是请求体参数：
#   "thinking": {"type": "enabled"}   开关思考
#   "reasoning_effort": "low|medium|high"
# 旧名 deepseek-v4-flash / deepseek-v4-flash-vision-exp 仍被接受，
# 但对应模型已退役，请求会被路由到 V4.1-Flash-1017 并按 Flash 计费。
MODELS = [
    {
        "id": "deepseek-flash",
        "name": "DeepSeek V4.1 Flash",
        # ⚠️ 2026-11-08 改：原来默认不思考 → 前端**看不到任何思考过程**，
        #   用户以为"DeepSeek 不支持流式思考"。其实 V4.1 支持，只是没打开。
        #   现在默认开启（effort=medium），思考会以 reasoning_content 流式推给前端。
        #   想省钱/要更快，可以把这里改回 False（或选别的模型）。
        "desc": "V4.1 Flash，默认开启思考（可见思考过程），响应快、便宜",
        "thinking": True,
        "effort": "medium",
    },
    {
        "id": "deepseek-flash-think",
        "name": "DeepSeek V4.1 Flash（思考）",
        "desc": "同一模型开 thinking + reasoning_effort=medium，复杂问题更稳",
        "thinking": True,
        "effort": "medium",
        "wire_model": "deepseek-flash",      # 实际发给 API 的名字
    },
    {
        "id": "deepseek-v4-pro",
        "name": "DeepSeek V4 Pro",
        "desc": "V4 Pro，最强，适合复杂推理与长文",
        "thinking": True,
        "effort": "high",
    },
]

# Key 打码：sk- 后面跟 8 位以上字母数字
_SK_RE = re.compile(r"sk-[A-Za-z0-9_\-]{8,}")

# ===== 「回答是不是停在半句上」（2026-11-09，与 main.py 里同名函数保持一致）=====
# 云端偶尔 finish_reason="stop"（看起来正常结束）但正文停在半句上，
# 以前只认 finish_reason="length"，这种「假正常结束」既不续写也不提示。
_UNFINISHED_TAIL = set("，,、；;：:（(【[《<「『“‘")
_FINISHED_TAIL = set("。！？!?….\"'”』」）)】]》>`~*|")
# 双字连词/介词结尾同样是半句话（「…或者」「…但是」），endswith("或") 认不出来。
_CONNECTIVE_TAILS = ("或者", "还有", "还是", "但是", "不过", "可是", "然而",
                     "因此", "于是", "接着", "另外", "此外", "同时", "至于",
                     "关于", "对于", "除了", "无论", "不管", "即使", "虽然",
                     "尽管", "要么", "而是", "并非", "以便", "从而", "进而",
                     "一旦", "要是", "那么", "的话")
_DANGLING_WORDS = ("我", "你", "他", "她", "它", "的", "地", "得", "和", "与",
                   "或", "但", "而", "就", "也", "都", "所以", "因为", "如果",
                   "然后", "并且", "而且", "以及", "包括", "例如", "比如")


def looks_unfinished(text: str) -> bool:
    """正文是否明显停在半句上（宁可不续写，也不要把答完的内容重写一遍）。"""
    s = (text or "").rstrip()
    if not s:
        return False
    tail = s[-1]
    for w in _CONNECTIVE_TAILS:
        if s.endswith(w):
            return True
    if tail in _FINISHED_TAIL:
        return False
    if tail in _UNFINISHED_TAIL:
        return True
    for w in _DANGLING_WORDS:
        if s.endswith(w):
            return True
    if len(s) >= 200 and not any(ch in _FINISHED_TAIL for ch in s[-40:]):
        return True
    return False


def scrub(text: object) -> str:
    """把文本里可能出现的 API Key 打码。所有对外输出前必须过一遍。"""
    return _SK_RE.sub("sk-***", str(text))


class DeepSeekError(RuntimeError):
    """DeepSeek 调用失败。message 已脱敏。

    code 是结构化错误码，供调用方决定降级策略：
      "auth"      → 401，Key 无效（换 Key 或切本地）
      "balance"   → 402，余额不足（整轮报废，必须切本地/落盘续跑）
      "rate"      → 429，限流（可稍后重试）
      "timeout"   → 连接/读取超时（切本地或落盘续跑）
      "network"   → 其他网络异常
      "server"    → 5xx
      "http"      → 其他非 200
      "empty"     → 模型没返回内容
      "unknown"   → 兜底
    """

    def __init__(self, message: str, code: str = "unknown", status: int | None = None):
        super().__init__(message)
        self.code = code
        self.status = status


def _code_for_status(status: int) -> str:
    if status == 401:
        return "auth"
    if status == 402:
        return "balance"
    if status == 429:
        return "rate"
    if status >= 500:
        return "server"
    return "http"


def _code_for_exc(e: BaseException) -> str:
    """把 requests 异常归类成结构化错误码（超时单独拎出来）。"""
    if isinstance(e, requests.Timeout):
        return "timeout"
    if isinstance(e, requests.ConnectionError):
        return "network"
    if isinstance(e, requests.RequestException):
        return "network"
    return "unknown"


def _sanitize(obj):
    """把字符串里的**孤立代理字符**（半个 emoji）替换掉，返回清洗后的新对象。

    2026-11-23 实测真故障：每日自我反思（04:30）连续失败，DeepSeek 返回
    `400 ... messages[0].content: lone leading surrogate in hex escape`。
    根因是历史消息里混进了被截断的 emoji（surrogate pair 只剩前半），
    而 `json=` 走 requests 的默认序列化（ensure_ascii=True），会把它写成
    `\\ud83d` 这种非法转义，服务端直接拒收。

    这里用 utf-8 的 replace 编解码把它换成 `?`，**其余字符一个不动**。
    只清洗、不截断，也不改消息结构。
    """
    if isinstance(obj, str):
        try:
            obj.encode("utf-8")
            return obj
        except UnicodeEncodeError:
            return obj.encode("utf-8", "replace").decode("utf-8")
    if isinstance(obj, list):
        return [_sanitize(x) for x in obj]
    if isinstance(obj, tuple):
        return tuple(_sanitize(x) for x in obj)
    if isinstance(obj, dict):
        return {_sanitize(k): _sanitize(v) for k, v in obj.items()}
    return obj


def _vision_content(prompt: str, image_b64) -> list:
    """组装多模态 content。image_b64 可以是单张 base64，也可以是列表。

    ⚠️ 2026-11-15 修：原来这里**只拼一张图**，于是「把原图和修图结果一起发过去
    让模型对比」这类任务，模型从头到尾只看到第一张，验收/选片全部失效
    （它会说「只收到一张图，无法验收」）。多图时按顺序编号，方便 prompt 里指代。
    """
    imgs = image_b64 if isinstance(image_b64, (list, tuple)) else [image_b64]
    imgs = [x for x in imgs if x]
    text = prompt or "描述这张图片"
    if len(imgs) > 1:
        text = "下面依次是 %d 张图（图1、图2…）：\n" % len(imgs) + text
    content = [{"type": "text", "text": text}]
    for b in imgs[:4]:
        content.append({"type": "image_url",
                        "image_url": {"url": "data:image/png;base64," + str(b)}})
    return content


def vision_chat(prompt: str, image_b64, model: str, api_key: str,
                max_tokens: int = 900, timeout: tuple = (15, 180),
                temperature: float | None = None) -> str:
    """**看图**：把图片按 OpenAI 多模态格式发给模型，返回文字回答。

    2026-11-08 实测：DeepSeek（deepseek-chat / deepseek-flash）**接受 image_url**
    并能正确描述截图内容（问"顶栏有没有控件重叠"，回答与截图一致）。
    所以不需要绕道本地视觉模型 —— 直接把图给它看，反馈质量更好。
    """
    if not api_key:
        raise DeepSeekError("缺少 API Key")
    # ⚠️ 前端传的是**内部 id**（deepseek-flash），官方 API 只认 wire_model（deepseek-chat）。
    #   不映射的话这里会 400 model_not_found，然后静默回退本地视觉模型 —— 踩过。
    _conf = next((m for m in MODELS if m["id"] == model), None)
    wire = (_conf or {}).get("wire_model") or model or "deepseek-chat"
    body = {
        "model": wire,
        "max_tokens": max_tokens,
        # ⚠️ 看图**必须关思考**：实测开着 thinking 时，模型把内容全写进
        #   reasoning_content，content 为空 → 我们这边判定"模型没有返回内容"
        #   然后退回本地小模型（白瞎了 DS 的视力）。
        "thinking": {"type": "disabled"},
        "messages": [{"role": "user", "content": _vision_content(prompt, image_b64)}],
    }
    # 坐标/质检类任务要可复现：给了就带上（不给则沿用服务端默认）
    if temperature is not None:
        body["temperature"] = float(temperature)
    try:
        r = _session().post(f"{BASE}/chat/completions", json=_sanitize(body),
                            headers={"Authorization": f"Bearer {api_key}",
                                     "Content-Type": "application/json"},
                            timeout=timeout, proxies=NO_PROXY_MAP)
    except requests.RequestException as e:
        raise DeepSeekError("看图请求失败：%s" % scrub(e),
                            code=_code_for_exc(e)) from None
    if r.status_code != 200:
        raise DeepSeekError("看图返回 %s：%s" % (r.status_code, scrub((r.text or "")[:200])),
                            code=_code_for_status(r.status_code),
                            status=r.status_code)
    try:
        d = r.json()
    except Exception:
        raise DeepSeekError("看图返回的不是 JSON") from None
    msg = ((d.get("choices") or [{}])[0]).get("message") or {}
    txt = str(msg.get("content") or "").strip()
    if not txt:                                   # 有的实现只给 reasoning_content
        txt = str(msg.get("reasoning_content") or "").strip()
    if not txt:
        raise DeepSeekError("模型没有返回内容")
    return txt


def chat_stream(messages: list[dict], model: str, api_key: str,
                temperature: float = 0.7, max_tokens: int = 8192,
                thinking: bool | None = None,
                reasoning_effort: str | None = None,
                truncation_notice: bool = True) -> Iterator[tuple[str, str]]:
    """流式对话。

    参数
    ----
    messages : OpenAI 格式的消息列表 [{"role": "user", "content": "..."}]
    model    : MODELS 里的 id（deepseek-flash / deepseek-flash-think / deepseek-v4-pro）
               —— 前端下拉传的就是这个；实际发给 API 的名字由 wire_model 决定
    api_key  : 用户在前端输入的 Key（仅本次请求使用）
    thinking : 是否开思考。None = 按 MODELS 里该模型的默认值
    reasoning_effort : low / medium / high，None = 按模型默认值

    产出
    ----
    (kind, text) 元组：
      kind = "content"  → 正文增量
      kind = "thinking" → 思维链增量（开了 thinking 才有）
    """
    if not api_key:
        raise DeepSeekError("缺少 API Key")
    if not model:
        model = "deepseek-flash"

    # 查这个 id 的配置：wire_model（实际发给 API 的名字）、thinking、effort
    conf = next((m for m in MODELS if m["id"] == model), None)
    wire_model = (conf or {}).get("wire_model") or model
    if thinking is None:
        thinking = bool((conf or {}).get("thinking", False))
    if reasoning_effort is None:
        reasoning_effort = (conf or {}).get("effort")

    body: dict = {
        "model": wire_model,
        "messages": messages,
        "stream": True,
        # ★ 2026-11-17：不加这个，流式响应里**根本没有 usage** —— 想统计
        #   token 也就无从统计。加了之后最后一条 chunk 会带 usage。
        "stream_options": {"include_usage": True},
        "temperature": temperature,
        "max_tokens": max_tokens,
        # ⚠️ 2026-11 的新协议：思考是请求参数，不是模型名
        "thinking": {"type": "enabled" if thinking else "disabled"},
    }
    if thinking and reasoning_effort:
        body["reasoning_effort"] = reasoning_effort

    # ⚠️ 2026-11-18 修：这条路径**原来一次都不重试**。
    #   2026-11-18 12:39 的定时反思就是一次 ConnectTimeout 直接挂的
    #   （原话：「连接 DeepSeek 失败：... Max retries exceeded ... connect timeout=10」）。
    #   带工具的 chat_stream_with_tools 早就有 3 次重试，纯文本这条却没有 —— 纯属漏了。
    #   两条路径必须一致：550 换连接重试；连接类异常重试 2 次再放弃。
    resp = None
    last_exc = None
    # ★ 2026-12-24：和 with_tools 对齐 —— 纯对话这条路径也可能「写超时」
    #   （消息长了 POST 体大）。同样给 5 次、超时前压上下文、退避递增。
    _attempts = 5
    for _attempt in range(_attempts):
        try:
            resp = _session().post(
                f"{BASE}/chat/completions",
                headers={
                    "Authorization": f"Bearer {api_key}",
                    "Content-Type": "application/json",
                    "Accept": "text/event-stream",
                },
                json=_sanitize(body),
                stream=True,
                timeout=TIMEOUT,
                proxies=NO_PROXY_MAP,
            )
        except requests.RequestException as e:
            last_exc = e
            if _attempt < _attempts - 1:
                _msg = str(e).lower()
                if isinstance(e, (TimeoutError, socket.timeout)) or "timed out" in _msg \
                        or "timeout" in _msg:
                    _cut = slim_tool_msgs(messages, _budget=slim_budget_tokens(hard=True),
                                          _hard=True)
                    logger.warning("[ds] 连接超时(第 %d 次)，已压上下文 -%d 字后重试",
                                   _attempt + 1, _cut)
                    time.sleep(0.4 + 0.8 * _attempt)
                else:
                    # ★ 2026-12-23（提速）：连接类异常绝大多数是瞬时抖动，0.1s 足够
                    time.sleep(0.1)
                continue
            # 注意：异常消息里可能带 URL（不含 Key，但万一有 header 回显也要打码）
            # 超时单独归类：调用方据此切 ollama 或把中间结果落盘续跑
            _code = _code_for_exc(e)
            # 断点续跑：把本轮已收到的消息与失败原因落盘，下一轮可从这里读回上下文
            try:
                _save_checkpoint(messages, model, _code, str(e))
            except Exception:
                logger.debug("checkpoint save failed", exc_info=True)
            raise DeepSeekError(f"连接 DeepSeek 失败：{scrub(e)}",
                                code=_code) from None
        if resp.status_code == 550 and _attempt < _attempts - 1:
            # 同 with_tools：本机会随机落到腾讯 EdgeOne CDN，它对大 POST 概率性
            # 回 550（Content-Length: 0）。换一条连接常常就落到真实服务器。
            try:
                resp.close()
            except Exception:
                logger.debug("silent-except", exc_info=True)
            time.sleep(0.4)
            continue
        break
    if resp is None:
        _code = _code_for_exc(last_exc) if last_exc else "network"
        raise DeepSeekError(f"连接 DeepSeek 失败：{scrub(last_exc)}", code=_code)

    # 非 200：把响应体前 300 字符带出去（已脱敏），前端能看懂是余额不足还是 Key 错
    if resp.status_code != 200:
        try:
            detail = resp.text[:300]
        except Exception:
            detail = ""
        hint = ""
        if resp.status_code == 401:
            hint = "（Key 无效或已撤销，请到 platform.deepseek.com 重新创建）"
        elif resp.status_code == 402:
            hint = "（余额不足，请到 platform.deepseek.com/top_up 充值）"
        elif resp.status_code == 429:
            hint = "（请求太频繁或并发超限，稍后再试）"
        elif resp.status_code >= 500:
            hint = "（DeepSeek 服务端故障，稍后重试）"
        _code = _code_for_status(resp.status_code)
        # 402 余额不足 / 5xx 等整轮报废场景：落盘中间结果，下一轮从断点读回
        if _code in ("balance", "auth", "server"):
            try:
                _save_checkpoint(messages, model, _code, detail)
            except Exception:
                logger.debug("checkpoint save failed", exc_info=True)
        raise DeepSeekError(
            f"DeepSeek 返回 {resp.status_code}{hint}：{scrub(detail)}",
            code=_code,
            status=resp.status_code)

    try:
        for raw in resp.iter_lines(decode_unicode=True):
            if not raw:
                continue
            line = raw.strip()
            if not line.startswith("data:"):
                continue
            payload = line[5:].strip()
            if not payload or payload == "[DONE]":
                continue
            try:
                obj = json.loads(payload)
            except json.JSONDecodeError:
                # SSE 偶发半截包，跳过而不是整轮失败
                continue

            # ★ 2026-11-17：usage 可能出现两种位置 —— ① 空 choices 的独立分片；
            #   ② 带 finish_reason 的收尾分片。统一在**取 choices 之前**收一次，
            #   两种情况都不漏、也不会重复记。
            if obj.get("usage"):
                _add_usage(obj.get("usage"), wire_model)

            choices = obj.get("choices") or []
            if not choices:
                continue
            delta = choices[0].get("delta") or {}

            # 思维链（reasoner 专有字段）
            think = delta.get("reasoning_content")
            if think:
                yield ("thinking", think)

            content = delta.get("content")
            if content:
                yield ("content", content)

            finish = choices[0].get("finish_reason")
            if finish:
                # content_filter / length 这类要告诉用户，别静默截断。
                # ⚠️ 2026-11-16：这行是给**对话**看的；`_llm_text` 拿它去解析 JSON
                #   时，这串中文会被拼进 JSON 中间，结构直接坏掉、连截断修复都救不回。
                #   所以加开关，取结构化输出时关掉。
                if finish == "length":
                    if truncation_notice:
                        yield ("content", "\n\n（输出达到 max_tokens 上限被截断）")
                    else:
                        yield ("note", "输出达到 max_tokens 上限被截断")
                # ⚠️ 2026-11-17 实测（抓原始 SSE 确认）：DeepSeek 的 usage 与
                #   finish_reason **在同一个分片**里
                #   （"finish_reason":"stop","usage":{"prompt_tokens":9,...}）。
                #   所以只要在「取 choices 之前」先收 usage（本函数上方已做），
                #   这里照常 break 就不会漏记。
                #   ⚠️ 别改成 continue 去等「后面的 usage 分片」：那种分片本服务
                #   并不存在，继续读反而可能在半开连接上一直等到读超时（5 分钟）。
                break
    finally:
        try:
            resp.close()
        except Exception:
            logger.debug("silent-except", exc_info=True)


# ---------------------------------------------------------------- 上下文提炼（2027-01-01）
# ★ 用户要求（原话）：「压缩的时候有没有提炼信息，不会全部删除吧？」→「改，
#   然后要上下文机制确保能适应长难的等多轮任务，确保不会失忆」。
#   原来是把旧工具输出**硬砍**成「开头 600 字 + 一句提示」——结论/路径/数字要是在
#   后半段就真丢了。现在改成三步（纯本地规则，不调模型、零成本、永远可用）：
#     ① 全文落盘到 data/ctx_archive/<sha1>.txt —— 细节要的时候 read_file 就能取回
#     ② 正文压成「开头 + 关键行摘录 + 结尾」——关键行 = 报错 / 结论 / 路径 / 数字 / 标题
#     ③ 压缩后的文本里写明存档路径 → 不是「丢了」，是「换个地方放」
_CTX_ARCHIVE_DIR = Path(__file__).resolve().parent.parent / "data" / "ctx_archive"
_CTX_ARCHIVE_KEEP = 400          # 最多留 400 份；磁盘被无上限增长吃过一次亏（43.8GB）
_DISTILL_CAP = 900               # 一条工具输出提炼后的上限（原来硬砍只留 600 字）

_KEY_HINTS = ("错误", "失败", "报错", "异常", "error", "exception", "traceback",
              "not found", "warning", "警告", "结论", "结果", "通过", "已生成",
              "已保存", "已写入", "路径", "完成", "成功", "失败原因", "待办",
              "下一步", "todo", "总计", "合计", "共 ", "产出", "产物", "还剩",
              "口令", "密码", "编号", "要求", "必须", "记住")


def ctx_archive_save(_txt: str) -> str:
    """把被压缩的原文全文存到 data/ctx_archive/，返回路径。失败返回空串，绝不抛。"""
    try:
        import hashlib
        _CTX_ARCHIVE_DIR.mkdir(parents=True, exist_ok=True)
        _h = hashlib.sha1(_txt.encode("utf-8", "ignore")).hexdigest()[:12]
        _fp = _CTX_ARCHIVE_DIR / (_h + ".txt")
        if not _fp.exists():
            _fp.write_text(_txt, encoding="utf-8")
            try:                                    # 只留最近 N 份
                _all = sorted(_CTX_ARCHIVE_DIR.glob("*.txt"),
                              key=lambda p: p.stat().st_mtime)
                for _old in _all[:-_CTX_ARCHIVE_KEEP]:
                    _old.unlink()
            except Exception:                       # noqa: BLE001
                logger.debug("ctx_archive prune failed", exc_info=True)
        return str(_fp)
    except Exception:                               # noqa: BLE001
        logger.debug("ctx_archive save failed", exc_info=True)
        return ""


def distill_tool_text(_c: str, _cap: int = _DISTILL_CAP) -> str:
    """把一段很长的工具输出提炼成「开头 + 关键行摘录 + 结尾」（纯规则，不调模型）。

    目标：压缩后仍看得出「这段干了什么、成没成、产物在哪」，
    而不是只剩开头 600 字、把结论整段砍掉。
    """
    _c = str(_c or "")
    _n = len(_c)
    if _n <= _cap:
        return _c
    _cap = max(400, int(_cap))
    # 去空行 + 去重复行（同一条工具输出里经常有大段重复）
    _cand, _seen = [], set()
    for _ln in _c.splitlines():
        _ln = _ln.strip()
        if len(_ln) < 4:
            continue
        _k = _ln[:80]
        if _k in _seen:
            continue
        _seen.add(_k)
        _cand.append(_ln)
    # 打分：报错/结论/路径/数字/标题 优先
    _scored = []
    for _ln in _cand:
        _s, _low = 0, _ln.lower()
        if any(h in _ln or h in _low for h in _KEY_HINTS):
            _s += 3
        if _ln.startswith(("#", "【", "==", "---", "###")):
            _s += 2
        if any(x in _ln for x in (".py", ".json", ".md", ".png", ".docx", ".xlsx",
                                  "data/", "data\\", "http")):
            _s += 2
        if any(ch.isdigit() for ch in _ln):
            _s += 1
        if _ln.startswith(("-", "*", "·", "•")) or \
                (len(_ln) > 2 and _ln[0].isdigit() and _ln[1] in ".、"):
            _s += 1
        if 8 <= len(_ln) <= 160:
            _s += 1
        if _s >= 4:
            _scored.append((_s, _ln))
    _scored.sort(key=lambda x: -x[0])
    _order = {ln: i for i, ln in enumerate(_cand)}
    _picked = _scored[:14]
    _picked.sort(key=lambda x: _order.get(x[1], 0))   # 还原成原文顺序
    # 命中的关键词如果埋在长行后半段，就取它附近那一段（只给行首 = 只剩噪音）
    _clip = []
    for _s0, _ln in _picked:
        if len(_ln) > 120:
            _low = _ln.lower()
            _hits = [_low.find(h) for h in _KEY_HINTS if h in _low and _low.find(h) >= 0]
            if _hits:
                _st = max(0, min(_hits) - 20)
                _ln = _ln[_st:_st + 120]
            else:
                _ln = _ln[:120]
        _clip.append((_s0, _ln))
    _picked = _clip
    # 头尾也取「去重后的整行」，别再拿原文字符硬切（切出来的常是重复噪音）
    _head = "\n".join(x[:120] for x in _cand[:3])
    _tail = "\n".join(x[:120] for x in _cand[-2:])
    _out = ""
    for _k in range(len(_picked), -1, -1):            # 关键行太多就一条条减，直到放得下
        _body = "\n".join("  · " + ln[:120] for _, ln in _picked[:_k])
        _out = "【已提炼 · 原 %d 字】\n%s\n" % (_n, _head)
        if _body:
            _out += "…关键行：\n" + _body + "\n"
        _out += "…\n" + _tail
        if len(_out) <= _cap:
            return _out
    return _out[:_cap]


def _distill_and_archive(_c: str, _tag: str) -> str:
    """压缩一条工具输出：提炼要点 + 全文存档，并在文末写明存档路径（可回读）。"""
    _new = distill_tool_text(_c)
    _arc = ctx_archive_save(_c)
    _note = "\n…（%s已提炼，原 %d 字 → %d 字" % (_tag, len(_c), len(_new))
    if _arc:
        _note += "；全文存档 %s，要细节用 read_file 读" % _arc
    return _new + _note + "）"


def slim_tool_msgs(_ms, _budget=None, _keep_tail=4, _hard=False):
    """★ 2026-12-23（用户要求：token 太贵）：上下文超预算时把**较早的工具输出**压缩。

    只压 content、不删消息（保住 tool_call_id 的对应关系）；最近 _keep_tail 条工具结果
    原样保留。返回省下的字符数。预算内不动。

    ★ 2026-12-24：`_hard=True` 时**连尾部（最近几条）工具输出也压** —— 只有 1~4 条
    工具结果但每条几十万字时，原来 keep_tail 会全部放过 → 请求体照样巨大 →
    写超时重试还是失败（中层领导·2组 就是这么挂的）。只在超时重试路径用。

    ★ 2027-01-01：**不再硬砍**，改走 `_distill_and_archive` ——
    提炼「开头 + 关键行 + 结尾」并把全文存档到 data/ctx_archive/（要细节可 read_file 读回）。
    `_budget=None` 时自动取 slim_budget_tokens()（token 口径，与圆环同一把尺）。
    """
    if _budget is None:
        try:
            _budget = slim_budget_tokens(hard=bool(_hard))
        except Exception:                               # noqa: BLE001
            _budget = 20000
    _tot = sum(est_tok(m.get("content") or "") for m in _ms)
    if _tot <= _budget:
        return 0
    _idxs = [i for i, m in enumerate(_ms) if m.get("role") == "tool"]
    _cut = 0
    _tail = set(_idxs[-_keep_tail:]) if _keep_tail else set()
    for i in _idxs:
        if i in _tail:
            continue
        _c = str(_ms[i].get("content") or "")
        if len(_c) > 1200:
            _new = _distill_and_archive(_c, "早期工具输出")
            if len(_new) >= len(_c):
                continue                      # ★ 提炼后反而更长（短输出）→ 别动它
            _ms[i]["content"] = _new
            _cut += len(_c) - len(_new)
            _tot -= est_tok(_c) - est_tok(_new)
            if _tot <= _budget * 0.7:
                break
    if _hard and _tot > _budget:
        # 尾部（最近几条）也太大 → 再提炼一轮（同样保留关键行 + 存档）
        for i in _idxs:
            _c = str(_ms[i].get("content") or "")
            if len(_c) > 1500:
                _new = _distill_and_archive(_c, "超时重试")
                if len(_new) >= len(_c):
                    continue
                _ms[i]["content"] = _new
                _cut += len(_c) - len(_new)
                _tot -= est_tok(_c) - est_tok(_new)
                if _tot <= _budget * 0.7:
                    break
    if _tot > _budget:
        # ★ 2027-01-01：每条都不到门槛（1200/1500 字）但总量仍超预算 —— 预算调小后就会遇到，
        # 这时门槛降到 300 字再压一轮，否则一条都不动、压缩形同虚设。
        for i in _idxs:
            if (not _hard) and i in _tail:
                continue
            _c = str(_ms[i].get("content") or "")
            if len(_c) > 300:
                _new = _distill_and_archive(_c, "早期工具输出")
                if len(_new) >= len(_c):
                    continue
                _ms[i]["content"] = _new
                _cut += len(_c) - len(_new)
                _tot -= est_tok(_c) - est_tok(_new)
                if _tot <= _budget * 0.7:
                    break
    return _cut


def slim_budget_chars(eco: bool = False, hard: bool = False) -> int:
    """★ 2027-01-01：压缩阈值跟着「圆环那本账」走，不再写死字符数。

    原来写死 70000（满血）/ 30000（eco）/ 24000（超时重试）**字符**，
    而圆环的分母是 ctx_budget_eff（**token**）。窗口 395,264 token 时，
    7 万字符才 ~5 万 token → 圆环永远停在 15~20% 就开压，
    看起来就是「从没超过 20% 却老被压缩」。
    现在：预算(token) × 0.9 折成字符（中文约 1.2 字/token，取 1.1 保守）。
    读不到配置就退回原来的 7 万字符。
    """
    try:
        from . import perf as _perf
        lim = int((_perf.get(with_detect=False) or {}).get("ctx_budget_eff") or 0)
    except Exception:                                   # noqa: BLE001
        lim = 0
    if lim <= 0:
        lim = 60000                        # 兜底：约等于老的 7 万字符
    chars = int(lim * 1.1 * (0.35 if hard else 0.9))
    if eco:
        chars = int(chars * 0.6)
    return max(10000 if not hard else 6000, chars)


def est_tok(text) -> int:
    """★ 2027-01-01：与 main._est_tokens **同口径**（圆环就是按它算的）。

    中文 /1.2，其它字符 /3.5。原来压缩阈值拿「原始字数」比：纯中文时
    1 字≈0.83 token、纯代码时 1 字≈0.29 token —— 代码类内容会提前 3 倍触发
    （实测纯英文/代码在圆环 28% 就开压，纯中文 82%）。
    """
    if not text:
        return 0
    s = str(text)
    cn = sum(1 for c in s if "\u4e00" <= c <= "\u9fff")
    return int(cn / 1.2) + int((len(s) - cn) / 3.5) + 1


def ctx_overhead_tokens() -> int:
    """系统提示 + 工具定义占多少 token（圆环的 used 里已经算进去的那部分）。"""
    try:
        from . import main as _m
        return int((_m._ctx_overhead("") or {}).get("tokens") or 0)
    except Exception:                                   # noqa: BLE001
        return 0


def slim_budget_tokens(eco: bool = False, hard: bool = False) -> int:
    """★ 2027-01-01：按 **token** 计的压缩阈值 —— 与圆环同一个单位、同一把尺。

    圆环 used = 固定开销(系统提示+工具) + 历史。要「到 90% 才压」，阈值就该是
    0.9×预算 − 固定开销；之前拿 slim_budget_chars 的「字数」去比，单位对不上
    （纯中文 82%、纯代码 28% 就触发）。eco 档 ×0.6、超时重试 ×0.35 是应急通道，照旧。
    """
    try:
        from . import perf as _perf
        lim = int((_perf.get(with_detect=False) or {}).get("ctx_budget_eff") or 0)
    except Exception:                                   # noqa: BLE001
        lim = 0
    if lim <= 0:
        lim = 60000
    frac = 0.35 if hard else (0.6 if eco else 0.9)
    return max(2000, int(lim * frac) - ctx_overhead_tokens())


def chat_stream_with_tools(messages: list[dict], model: str, api_key: str,
                           tools: list[dict], tool_executor,
                           max_rounds: int = 500,
                           temperature: float = 0.7, max_tokens: int = 8192,
                           top_p: float | None = None,
                           thinking: bool | None = None,
                           reasoning_effort: str | None = None,
                            system_prompt: str | None = None,
                            guard=None, should_stop=None, steer=None,
                            steer_pending=None,
                            eco: bool = False):
    """**带工具调用**的流式对话（2026-11-08 新增）。

    为什么需要它
    ------------
    DeepSeek 这条通道原来是纯对话，用户反馈「接入 API 的模型无法调度其他工具」。
    官方 API 本身**支持 function calling**（OpenAI 兼容协议），只是我们没接。
    这里补上完整的工具循环：

        发请求(带 tools) → 模型返回 tool_calls → 本地执行 → 结果回填 → 再发请求
        直到模型不再调工具（或达到 max_rounds）。

    参数
    ----
    tools : OpenAI 格式的工具 schema 列表（tools.make_schemas() 的产物）
    tool_executor : callable(name: str, args: dict) -> str
                    由调用方注入（一般是 tools.dispatch 的包装），
                    这样本模块不依赖 tools.py，方便单测。
    max_rounds : 最多几轮工具调用（防死循环）。默认 120（服务器版改成"不轻易中断"）。
    guard : callable(used: set[str], final_text: str) -> str | None，可选。
            **「光嘴上说说」的兜底**：模型准备收官时调一次，返回非空字符串
            就把这段话当成用户消息再推给它，要求真正动手（只兜一次）。
            主通道（/api/chat）早就有这套兜底，DeepSeek 通道原来没有 ——
            用户实测「让它做 Excel，它把表格写在正文里就算完事」。

    产出（元组，和 chat_stream 相比多了几种 kind）
    ----
    ("content",    text)           正文增量
    ("thinking",   text)           思维链增量
    ("tool_start", name)           开始执行某个工具（前端据此弹工具卡片）
    ("tool_result", (name, ok, text))  工具执行完毕（ok=False 表示抛异常）
    ("note",       text)           过程提示（如「还没看到文件产出，我让它真做出来」）
    """
    if not api_key:
        raise DeepSeekError("缺少 API Key")
    if not model:
        model = "deepseek-flash"

    # ★ 2026-12-31（用户要求「把轮次上限去掉」）：max_rounds <= 0 或 None = 不限制。
    try:
        max_rounds = int(max_rounds or 0)
    except Exception:                                       # noqa: BLE001
        max_rounds = 0
    if max_rounds <= 0:
        max_rounds = 10 ** 9

    conf = next((m for m in MODELS if m["id"] == model), None)
    wire_model = (conf or {}).get("wire_model") or model
    if thinking is None:
        thinking = bool((conf or {}).get("thinking", False))
    if reasoning_effort is None:
        reasoning_effort = (conf or {}).get("effort")

    # 组装初始消息（系统提示统一放最前）
    msgs: list[dict] = []
    if system_prompt:
        msgs.append({"role": "system", "content": system_prompt})
    msgs.extend(messages)

    used: set[str] = set()      # 本会话真正调用过的工具（guard 要用）
    # ★ 2026-12-30 修（用户报「子智能体调用不稳定」）：原来 guard 整轮只许放 **1 次**，
    #   而 guard 里 office（快去生成文件）排在分诊（派子智能体）前面 ——
    #   「做个 Word/PPT」这类活第一次兜底就把机会用光，分诊兜底永远轮不到。
    #   现在最多放 3 次，具体「哪一类放没放过」由 guard 自己按 kind 记账去重。
    guard_used = 0
    # ★ 2026-12-30：guard 现在有 5 类（office / img / file / triage / mention），
    #   每类各放 1 次 → 上限必须 ≥5，否则排在后面的「老板点名」兜底永远轮不到。
    guard_max = 5
    cont_used = 0               # 被 max_tokens 截断后自动续写的次数（最多 2 次）
    # ★ 2026-12-21（用户报「子智能体又没产出」）：thinking 把 max_tokens 全吃光时
    #   （finish=length 且正文 0 字、工具 0 个），这一路要自动关掉思考重来一轮。
    _think_on = bool(thinking)
    # ★ 2026-12-25（用户要求）：老板中途指令（steer）注入后只回话没动手 → 退回一轮
    _steer_armed = False
    _steer_nudged = 0
    _used_before_round = 0
    # ★ 2026-12-25（用户要求「放宽执行步数，异常才停」）：
    #   云端通用循环的两道异常闸（本地/云端、主智能体/子智能体都走这里）：
    #   ① 连续 4 轮「工具名+参数+返回」完全相同 → 原地打转，停
    #   ② 连续 5 轮「所有工具都执行失败」 → 环境/参数出问题，停
    _np_sig = None
    _np_streak = 0
    _fail_streak = 0
    _st_chk = 0.0          # ★ 2026-12-25：上一次查「老板中途指令」的时刻（流式里节流用）

    for rnd in range(max_rounds):
        # ★ 2026-12-25：每轮开头重置「中途指令已注入」标记 + 记录本轮起始工具数
        _steer_armed = False
        _used_before_round = len(used)
        if rnd:
            try:
                # ★ 2026-12-24（省 token · eco）：省钱版压缩预算 7 万→3 万字、尾部保留 4→2 条
                #   （满血版 eco=False 时调用与原来完全一致）
                _sb = slim_budget_tokens(eco)
                if eco:
                    slim_tool_msgs(msgs, _budget=_sb, _keep_tail=2)
                else:
                    slim_tool_msgs(msgs, _budget=_sb)
            except Exception:                               # noqa: BLE001
                logger.debug("上下文压缩失败", exc_info=True)
        # ★ 2026-11-23：**用户点了「■ 终止」就立刻停** —— 云端通道原来完全没接终止，
        #   /api/chat/stop 只对本地通道有效，这条流照样跑到完（用户看到"点了没停"，
        #   而且还在继续烧 API 费用）。
        if should_stop is not None and should_stop():
            logger.warning("[ds] 轮次开始前已收到终止，直接收场")
            yield ("note", "已终止：不再继续调用模型。")
            return
        # ★ 2026-12-31 补（独立复核发现）：老板在协作室发来的中途指令（不打断）——
        #   每轮开头问一次 steer()：有新的就给模型追加一条「系统提示」用户消息。
        #   （原来云端通道 /api/chat/deepseek 完全没接，切到 DeepSeek 模型时主智能体收不到）
        if steer is not None:
            try:
                _st = steer()
            except Exception:                               # noqa: BLE001
                logger.debug("steer 回调失败", exc_info=True)
                _st = ""
            if _st:
                msgs.append({"role": "user", "content": str(_st)})
                _steer_armed = True          # 本轮刚注入过老板中途指令 → 必须真的动手
                yield ("note", "收到老板在协作室的新指令（不打断），这一轮按新要求调整并开会对齐。")
        body: dict = {
            "model": wire_model,
            "messages": msgs,
            "stream": True,
            # ★ 2026-11-17：迭代是 token 大户，这一路必须能统计。
            "stream_options": {"include_usage": True},
            "temperature": temperature,
            # ★ 2026-11-08：top_p 之前**完全没传** —— 前端那条采样滑杆对云端是死的。
            #   现在显式带上；None 表示"由模型默认"，不塞空值（有的网关会报错）。
            **({"top_p": top_p} if top_p is not None else {}),
            "max_tokens": max_tokens,
            "thinking": {"type": "enabled" if _think_on else "disabled"},
        }
        if _think_on and reasoning_effort:
            body["reasoning_effort"] = reasoning_effort
        if tools:
            body["tools"] = tools
            body["tool_choice"] = "auto"

        # ⚠️ 550 重试（2026-11-08 实测定位）：
        #   本机访问 api.deepseek.com 会随机落到腾讯 EdgeOne CDN，它对**大 POST**
        #   概率性返回 550（Content-Length: 0，Server: TencentEdgeOne）。
        #   换一条连接常常就落到 DeepSeek 真实服务器（openresty）上。
        #   配合 main.py 里把工具集压到 ~18KB，3 次重试实测成功率 99%+。
        resp = None
        last_exc = None
        # ★ 2026-12-24 硬修（中层领导·2组 报
        #   「连接 DeepSeek 失败：('Connection aborted.', TimeoutError('The write
        #   operation timed out'))」）：
        #   子智能体上下文大 → POST 体几百 KB → 弱网下**写超时**；原来只会原样重发
        #   同一份大包 3 次（间隔 0.4s），三次全败就整轮报废、组长直接标「已失败」。
        #   现在：① 请求体 >200KB 先压上下文再发；② 超时类异常**先压上下文再重试**；
        #   ③ 重试 3→5 次、退避 0.4s→1.2s 递增（给链路恢复时间）。
        _attempts = 5
        for _attempt in range(_attempts):
            try:
                # 用 data= 显式 UTF-8：json= 默认 ensure_ascii=True，
                # 中文工具描述会被转义，请求体膨胀 1.6 倍（65KB→105KB）
                _data = json.dumps(_sanitize(body), ensure_ascii=False).encode("utf-8")
                # ★ 2026-12-24（省 token · eco）：省钱版请求体超 120KB 就先压（满血版仍是 200KB）
                _body_lim = int(slim_budget_tokens(eco) * 3.5)   # token→UTF-8 字节约 ×3.5
                if len(_data) > _body_lim:
                    _cut0 = slim_tool_msgs(msgs, _budget=slim_budget_tokens(eco, hard=True),
                                           _hard=True)
                    if _cut0:
                        _data = json.dumps(_sanitize(body), ensure_ascii=False).encode("utf-8")
                        logger.warning("[ds] 请求体 %d 字节偏大，已压上下文 -%d 字",
                                       len(_data), _cut0)
                resp = _session().post(
                    f"{BASE}/chat/completions",
                    headers={
                        "Authorization": f"Bearer {api_key}",
                        "Content-Type": "application/json",
                        "Accept": "text/event-stream",
                    },
                    data=_data,
                    stream=True, timeout=TIMEOUT, proxies=NO_PROXY_MAP,
                )
            except requests.RequestException as e:
                last_exc = e
                if _attempt < _attempts - 1:
                    _msg = str(e).lower()
                    if isinstance(e, (TimeoutError, socket.timeout)) or "timed out" in _msg \
                            or "timeout" in _msg:
                        # 超时 → 压上下文再重发（原样重发大包只会再超时一次）
                        _cut = slim_tool_msgs(msgs, _budget=slim_budget_tokens(eco, hard=True),
                                              _hard=True)
                        logger.warning("[ds] 连接超时(第 %d 次)，已压上下文 -%d 字后重试",
                                       _attempt + 1, _cut)
                    time.sleep(0.4 + 0.8 * _attempt)
                    continue
                raise DeepSeekError(f"连接 DeepSeek 失败：{scrub(e)}",
                                    code=_code_for_exc(e)) from None
            if resp.status_code == 550 and _attempt < _attempts - 1:
                try:
                    resp.close()
                except Exception:
                    logger.debug("silent-except", exc_info=True)
                time.sleep(0.4)
                continue
            break
        if resp is None:
            raise DeepSeekError(f"连接 DeepSeek 失败：{scrub(last_exc)}",
                                code=_code_for_exc(last_exc))

        if resp.status_code != 200:
            try:
                detail = resp.text[:300]
            except Exception:
                detail = ""
            hint = ""
            if resp.status_code == 401:
                hint = "（Key 无效或已撤销）"
            elif resp.status_code == 402:
                hint = "（余额不足）"
            elif resp.status_code == 429:
                hint = "（请求太频繁）"
            # ⚠️ 2026-11-15 修：原来**没传 code**，于是 DeepSeekError.code 永远是
            #   "unknown" —— 调用方（llm_fallback 降级判断）根本分不清是余额不足
            #   还是 Key 错，降级因此完全不触发。chat_stream / vision_chat 都传了，
            #   只有这里漏了。
            raise DeepSeekError(
                f"DeepSeek 返回 {resp.status_code}{hint}：{scrub(detail)}",
                code=_code_for_status(resp.status_code),
                status=resp.status_code)

        content_buf: list[str] = []
        tool_calls: dict[int, dict] = {}
        finish = None

        try:
            for raw in resp.iter_lines(decode_unicode=True):
                # ★ 2026-11-23：**每收到一片就查一次终止令牌**。置位就 break，
                #   下面的 finally 会 resp.close() 掐掉上游连接 —— 云端立刻停止计费。
                if should_stop is not None and should_stop():
                    logger.warning("[ds] 流式接收中被终止，关闭上游连接")
                    finish = "aborted"
                    break
                # ★ 2026-12-25（用户要求）：老板在协作室 @ 了我 → **立刻停下手头这一轮**
                #   （不等它生成完），马上转入下一轮；下一轮开头 steer() 会把「老板刚说的」
                #   注入 → 主智能体立刻重新思考并行动（用户原话：不是等下一轮才加入行动）。
                #   每 0.4 秒查一次（只读判断，不消耗指令）。
                if steer_pending is not None and (time.time() - _st_chk) > 0.4:
                    _st_chk = time.time()
                    try:
                        _sp = bool(steer_pending())
                    except Exception:                       # noqa: BLE001
                        _sp = False
                    if _sp:
                        logger.info("[ds] 收到老板中途指令 → 立刻中断本轮输出，转入下一轮")
                        finish = "steer"
                        break
                if not raw:
                    continue
                line = raw.strip()
                if not line.startswith("data:"):
                    continue
                payload = line[5:].strip()
                if not payload or payload == "[DONE]":
                    continue
                try:
                    obj = json.loads(payload)
                except json.JSONDecodeError:
                    continue

                # ★ 2026-11-17：**迭代工具循环是最费钱的一条路**。usage 可能出现在
                #   空 choices 的独立分片，也可能在带 finish_reason 的收尾分片 ——
                #   统一在取 choices 前收一次，两种都不漏、也不会重复记。
                if obj.get("usage"):
                    _add_usage(obj.get("usage"), wire_model)

                choices = obj.get("choices") or []
                if not choices:
                    continue
                ch = choices[0]
                delta = ch.get("delta") or {}

                if delta.get("reasoning_content"):
                    yield ("thinking", delta["reasoning_content"])

                if delta.get("content"):
                    content_buf.append(delta["content"])
                    yield ("content", delta["content"])

                # 流式下 tool_calls 是**分片**的：name 只在第一片出现，
                # arguments 会分很多片，必须按 index 累加拼接。
                for tc in (delta.get("tool_calls") or []):
                    idx = int(tc.get("index") or 0)
                    slot = tool_calls.setdefault(
                        idx, {"id": "", "name": "", "args": ""})
                    if tc.get("id"):
                        slot["id"] = tc["id"]
                    fn = tc.get("function") or {}
                    if fn.get("name"):
                        slot["name"] += fn["name"]
                    if fn.get("arguments"):
                        slot["args"] += fn["arguments"]

                if ch.get("finish_reason"):
                    finish = ch["finish_reason"]
                    # ⚠️ 2026-11-17 实测：usage 与 finish_reason 同分片，已在
                    #   「取 choices 之前」收过 → 这里 break 不会漏记。别改成
                    #   继续读：半开连接上会一直等到读超时。
                    break
        finally:
            try:
                resp.close()
            except Exception:
                logger.debug("silent-except", exc_info=True)

        # ★ 2026-11-23：被终止的轮次**立刻收场** —— 绝不能往下走「截断续写」或
        #   工具循环，否则"点了终止"之后还会再发请求（用户点了停，账单继续涨）。
        if finish == "aborted":
            return

        # ★ 2026-12-25（用户要求）：被「老板中途指令」打断的这一轮 → 不当作正常结束，
        #   直接进下一轮（下一轮开头 steer() 会把「老板刚说的」注入 → 主智能体立刻按新要求行动）。
        #   已经吐出去的那部分正文留作 assistant 消息，别把上下文弄断。
        if finish == "steer":
            try:
                _part = "".join(content_buf).strip()
                if _part:
                    msgs.append({"role": "assistant", "content": _part})
                msgs.append({"role": "user", "content": (
                    "（系统提示）老板刚发来新指令 —— 上一轮的输出已被打断，没写完的部分作废。"
                    "立刻按老板的新指令行动。")})
            except Exception:                               # noqa: BLE001
                logger.debug("silent-except", exc_info=True)
            yield ("note", "老板新指令到了：已立刻停下当前输出，马上按新指令行动")
            continue

        try:
            _full_txt = "".join(content_buf)
            logger.warning("[ds] 本轮 finish=%s 正文=%d 字 工具=%d 个 尾=%r",
                        finish, len(_full_txt), len(tool_calls), _full_txt[-40:])
        except Exception:
            logger.debug("silent-except", exc_info=True)

        # ★ 被 max_tokens 截断（finish_reason=length）→ **自动续写**
        #   2026-11-08 用户报「思考过程有了，但输出被限制了」：
        #   开了 thinking 之后推理 token 也算进 max_tokens，正文很容易被截在半句。
        #   Ollama 那条通道早就有续写逻辑（见 tools._do_write_code），云端这条没有。
        # ★ 2026-11-09：**「假正常结束」也要续写**（用户反复报「回答只有一半」）。
        #   finish_reason="stop" 看起来正常收尾，正文却停在半句上 —— 以前什么都不做。
        # ★ 2026-12-21（用户报「子智能体又没产出」—— 实测根因就在这里）：
        #   finish=length 但**正文 0 字、工具 0 个** = 思考把 8192 的额度全吃光了。
        #   下面两个续写分支都要求 content_buf 非空 → 这种情况一个都不命中，
        #   于是静默 return：子智能体拿到空结论，还被记成「完成」，不重试也不报错。
        #   现在：自动关掉思考、重来一轮，让它直接给正文或直接调工具。
        if (not tool_calls and finish == "length" and not content_buf
                and cont_used < 6 and rnd + 1 < max_rounds):
            cont_used += 1
            _think_on = False
            msgs.append({"role": "assistant",
                         "content": "（上一轮思考被长度上限截断，没有输出正文）"})
            msgs.append({"role": "user", "content": (
                "（系统提示）你上一轮把全部输出额度都花在思考上了，**正文一个字都没写、"
                "也没有调用工具**。这一轮不要长篇推理，直接调用工具或直接给出结论。")})
            yield ("note", "思考把输出额度用光了，已关掉思考重来一轮…")
            continue
        if (not tool_calls and finish != "length" and content_buf
                and cont_used < 6 and rnd + 1 < max_rounds
                and looks_unfinished("".join(content_buf))):
            cont_used += 1
            msgs.append({"role": "assistant", "content": "".join(content_buf)})
            msgs.append({"role": "user", "content": (
                "（系统提示）你上一条输出**停在了半句话上**（没有写完）。"
                "现在**从断开的地方接着往下写**：不要重复已经写过的内容，"
                "不要重新开头，不要解释、不要道歉，直接续上正文；"
                "如果内容其实已经写完，就只把最后那句补完整。")})
            yield ("note", "回答停在半句上，正在自动续写…")
            continue
        if (not tool_calls and finish == "length" and content_buf
                and cont_used < 6 and rnd + 1 < max_rounds):
            cont_used += 1
            msgs.append({"role": "assistant", "content": "".join(content_buf)})
            msgs.append({"role": "user", "content": (
                "（系统提示）你上一条输出被长度上限截断了。"
                "**接着往下写**，从断开的地方继续，不要重复已经写过的内容，"
                "也不要重新开头。")})
            yield ("note", "输出被长度上限截断，正在自动续写…")
            continue

        # 这一轮没有工具调用 → 本该对话结束
        if not tool_calls:
            # 续写次数用完还是被长度截断 → 至少**告诉用户**，不要静默吞字
            if finish == "length":
                yield ("note", "输出达到长度上限，可能被截断；回一句「继续」我可以接着写。")
            # ★ 「光嘴上说说」兜底（2026-11-08）：
            #   用户要文件/图片，模型却把内容写在正文里就收工 —— 代码层退回一轮。
            #   只在**确实写了正文**（说明它自认为答完了）且没兜过时才触发。
            if guard is not None and guard_used < guard_max and content_buf:
                try:
                    tip = guard(used, "".join(content_buf))
                except Exception:                 # noqa: BLE001
                    tip = None
                if tip:
                    guard_used += 1
                    msgs.append({"role": "assistant",
                                 "content": "".join(content_buf) or "（无正文）"})
                    msgs.append({"role": "user", "content": tip})
                    yield ("note", "还没看到成品产出，我让它真正做出来。")
                    continue
            # ★ 2026-12-25（用户要求）：老板中途指令注入后，模型只回话没动手 →
            #   退回一轮，逼它当场调工具（最多 1 次）
            if (_steer_armed and _steer_nudged < 1 and content_buf
                    and len(used) == _used_before_round and rnd + 1 < max_rounds):
                _steer_nudged += 1
                _steer_armed = False
                msgs.append({"role": "assistant",
                             "content": "".join(content_buf) or "（无正文）"})
                msgs.append({"role": "user", "content": (
                    "（系统提示）你刚收到老板的中途指令，但这一轮**只回了一句话、没调用任何工具**，"
                    "这不算照办。现在**立刻调用工具动手**：被点名的员工就 add_work 派给它，"
                    "要查证就调 web_search / map_plan 等工具。不要再问老板截止时间之类的问题，直接做。")})
                yield ("note", "老板的中途指令我这就动手办，不是只回一句。")
                continue
            # ★ 2026-12-31 补（独立复核发现）：最终答复流式输出期间老板刚发来的指令，
            #   别等下一轮对话才补 —— 这里再问一次 steer()：有就再来一轮（下轮开头会注入它）。
            if steer is not None and rnd + 1 < max_rounds:
                try:
                    _st2 = steer()
                except Exception:                 # noqa: BLE001
                    _st2 = ""
                if _st2:
                    msgs.append({"role": "user", "content": str(_st2)})
                    yield ("note", "收到老板在协作室的新指令（不打断），这一轮按新要求调整并开会对齐。")
                    continue
            return

        # 把 assistant 的 tool_calls 消息补进历史（协议要求）
        assistant_calls = []
        for idx in sorted(tool_calls):
            tc = tool_calls[idx]
            assistant_calls.append({
                "id": tc["id"] or f"call_{rnd}_{idx}",
                "type": "function",
                "function": {
                    "name": tc["name"],
                    "arguments": tc["args"] or "{}",
                },
            })
        msgs.append({
            "role": "assistant",
            "content": "".join(content_buf) if content_buf else None,
            "tool_calls": assistant_calls,
        })

        # 逐个执行，结果以 role=tool 回填
        _round_sig_parts = []       # ★ 2026-12-25：本轮工具签名（异常才停用）
        _round_ok = []              # 本轮各工具是否成功
        for tc in assistant_calls:
            name = tc["function"]["name"]
            used.add(name)
            yield ("tool_start", name)
            try:
                args = json.loads(tc["function"]["arguments"] or "{}")
                if not isinstance(args, dict):
                    args = {}
            except json.JSONDecodeError:
                args = {}
            try:
                result = tool_executor(name, args)
                ok = True
            except Exception as e:                # noqa: BLE001
                result = f"工具执行失败：{type(e).__name__}: {e}"
                ok = False
            text = str(result)
            yield ("tool_result", (name, ok, text[:400]))
            # ★ 2026-12-25：记下本轮签名（工具名+参数+返回）与成败，供异常检测用
            try:
                _round_sig_parts.append(
                    "%s|%s|%s" % (name, json.dumps(args, sort_keys=True,
                                                   ensure_ascii=False)[:300],
                                  text[:300]))
                _round_ok.append(bool(ok) and not text.startswith("工具执行失败"))
            except Exception:                   # noqa: BLE001
                pass
            # ⚠️ 回填给模型的长度要卡住：某些工具（read_file / 网页正文）
            # 一次能吐几万字，直接塞回去会超上下文
            msgs.append({
                "role": "tool",
                "tool_call_id": tc["id"],
                "content": text[:12000],
            })

        # ★ 2026-12-25（用户要求「放宽步数，异常才停」）：两道异常闸
        #   ① 连续 4 轮「工具+参数+返回」完全相同（原地打转）
        #   ② 连续 5 轮「所有工具都执行失败」（环境/参数出问题）
        try:
            _sig = "||".join(_round_sig_parts)[:4000]
            if _sig and _sig == _np_sig:
                _np_streak += 1
            else:
                _np_streak = 1 if _sig else 0
            _np_sig = _sig or None
            _fail_streak = _fail_streak + 1 if (_round_ok and not any(_round_ok)) else 0
            if _np_streak >= 4:
                logger.warning("[ds] 连续 %d 轮工具调用与返回完全相同，提前收手", _np_streak)
                yield ("note", "我连续 %d 轮在做**完全相同的事**（参数和返回都没变），"
                               "再跑下去不会有新结果，所以先停在这里。" % _np_streak)
                return
            if _fail_streak >= 5:
                logger.warning("[ds] 连续 %d 轮工具全部执行失败，提前收手", _fail_streak)
                yield ("note", "我连续 %d 轮调用的工具**全部执行失败**（多半是环境或参数有问题），"
                               "再试下去也不会有结果，所以先停在这里。" % _fail_streak)
                return
        except Exception:                       # noqa: BLE001
            logger.debug("云端异常检测失败（忽略）", exc_info=True)

    # 轮次用尽：**先要一段收尾交代**，别让用户对着半截话。
    # 2026-11-09 用户报「任务跑到一半就停、模型也不知道刚刚改了什么」：
    # 原来这里只吐一句「已达上限」，用户既不知道改到哪一步，也看不到改过哪些文件。
    try:
        msgs.append({"role": "user", "content": (
            "（系统提示）工具轮次已用尽，现在**不能再调用任何工具**。"
            "请只用文字交代：① 已经改了/做了什么（逐个列出文件路径）；"
            "② 还差什么没做完；③ 下一步建议。直接说现状，不要写「我将要…」。")})
        _body = {
            "model": wire_model,
            "messages": msgs,
            "stream": True,
            "stream_options": {"include_usage": True},
            "temperature": temperature,
            **({"top_p": top_p} if top_p is not None else {}),
            "max_tokens": max(512, min(int(max_tokens or 1024), 2048)),
            "thinking": {"type": "disabled"},
        }
        _r = _session().post(
            f"{BASE}/chat/completions",
            headers={"Authorization": f"Bearer {api_key}",
                     "Content-Type": "application/json",
                     "Accept": "text/event-stream"},
            data=json.dumps(_sanitize(_body), ensure_ascii=False).encode("utf-8"),
            stream=True, timeout=TIMEOUT, proxies=NO_PROXY_MAP,
        )
        if _r.status_code == 200:
            try:
                for _raw in _r.iter_lines(decode_unicode=True):
                    if not _raw:
                        continue
                    _line = _raw.strip()
                    if not _line.startswith("data:"):
                        continue
                    _pl = _line[5:].strip()
                    if not _pl or _pl == "[DONE]":
                        continue
                    try:
                        _o = json.loads(_pl)
                    except json.JSONDecodeError:
                        continue
                    # ★ 2026-11-17：收尾交代也是一次真实调用，漏记会让账对不上。
                    _add_usage(_o.get("usage"), wire_model)
                    for _ch in (_o.get("choices") or []):
                        _d = _ch.get("delta") or {}
                        if _d.get("content"):
                            yield ("content", _d["content"])
                        if _ch.get("finish_reason"):
                            break
            finally:
                try:
                    _r.close()
                except Exception:
                    logger.debug("silent-except", exc_info=True)
    except Exception:                     # noqa: BLE001
        logger.debug("silent-except", exc_info=True)                              # 收尾失败也不能影响已完成的产物

    yield ("content", f"\n\n（已达工具调用轮次上限 {max_rounds}，停止继续调用）")


def list_models() -> list[dict]:
    """给前端下拉用的清单（不联网，静态定义）。"""
    return MODELS


def check_key(api_key: str) -> dict:
    """校验 Key 是否可用 + 查询余额（GET /user/balance）。

    返回 {"ok": bool, "balance": str, "currency": str, "msg": str}
    """
    if not api_key:
        return {"ok": False, "balance": "", "currency": "", "msg": "缺少 API Key"}
    try:
        r = _session().get(
            f"{BASE}/user/balance",
            headers={"Authorization": f"Bearer {api_key}", "Accept": "application/json"},
            timeout=(8, 20), proxies=NO_PROXY_MAP,
        )
    except requests.RequestException as e:
        return {"ok": False, "balance": "", "currency": "", "msg": f"连接失败：{scrub(e)}"}

    if r.status_code == 401:
        return {"ok": False, "balance": "", "currency": "", "msg": "Key 无效或已撤销"}
    if r.status_code != 200:
        return {"ok": False, "balance": "", "currency": "",
                "msg": f"HTTP {r.status_code}：{scrub(r.text[:200])}"}

    try:
        d = r.json()
    except Exception:
        return {"ok": False, "balance": "", "currency": "", "msg": "响应解析失败"}

    infos = d.get("balance_infos") or []
    if infos:
        b = infos[0]
        return {
            "ok": bool(d.get("is_available")),
            "balance": str(b.get("total_balance", "")),
            "currency": str(b.get("currency", "")),
            "msg": "可用" if d.get("is_available") else "余额不足",
        }
    return {"ok": bool(d.get("is_available")), "balance": "", "currency": "",
            "msg": "可用" if d.get("is_available") else "余额不足"}
