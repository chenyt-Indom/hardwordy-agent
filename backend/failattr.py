# -*- coding: utf-8 -*-
"""失败归因表（Failure Attribution Table）。

为什么需要
----------
自动自迭代以前只记「这次失败了」+ 一句原始错误文本（actlog / rounds.jsonl），
**没有结构化的「为什么失败」和「为什么回滚」**。结果是同一类坑反复踩：
补丁锚点没命中、断言写得不可执行、改动过大导致回归失败、文件被 Office 占用…
下一次反思只拿到一句模糊错误，模型只能从零再猜一遍，等于每次都在重新学习。

这张表做三件事：
1. `record()` —— 每次失败 / 回滚落一条结构化记录：环节、归类、失败原因、
   回滚触发条件、可复用教训；
2. `brief()`  —— 把「Top 失败类型 + 最近几条原因与教训」压成一段塞进反思提示词，
   让自动自迭代**重点参考真实归因**，而不是凭感觉换方向；
3. `guard()`  —— 某类失败已重复 N 次时，明确告诉调用方「这条路已经走不通了」。

存储：data/self_iterate/fail_attribution.jsonl（一行一条，追加写）
"""
import os
import json
import re
import time
import threading

from . import config

_LOCK = threading.RLock()
_KEEP_LINES = 2000          # 超过这个行数就裁剪，只留最近 1200 条
# 补丁工具「find 命中多处被拒绝」的报错是动态数字（命中 3 处 / 命中 12 处），
# 子串规则表匹配不到，用正则单独认。
_MULTI_HIT_RE = re.compile(r"命中\s*\d+\s*处")

# ---------------------------------------------------------------------------
#  失败类型表：kind -> (中文名, 默认教训, 关键词)
#  ⚠️ 顺序有意义：越具体的规则排越前（No module named 要先于 ImportError 命中）。
# ---------------------------------------------------------------------------
_RULES = [
    ("missing_dep", "缺依赖 / 环境问题",
     "先用标准库绕开；确实要装依赖时先确认本机有没有，别假设",
     ("no module named", "缺依赖", "pip install", "modulenotfounderror",
      "cannot find module")),
    ("permission", "文件被占用 / 无权限",
     "文件可能正被 Office/WPS 打开；改成另存新文件，不要硬覆盖",
     ("permissionerror", "拒绝访问", "被占用", "permission denied",
      "access is denied", "winerror 32")),
    ("timeout", "执行超时 / 卡死",
     "把大改拆小；单步不要超过工具时限，长任务分批做并留检查点",
     ("超时", "timeout", "timed out", "超过 60 秒", "卡住", "deadline")),
    ("too_big", "改动过大 / 内容被截断",
     "一次只改一处；大改拆成能单独验证的几步，别一次甩整份重写",
     ("改动过大", "内容被截断", "truncat", "too large", "超出长度",
      "token 上限", "文件过大")),
    ("key_error", "字段名/键读错",
      "别凭印象取字段：先打印一次真实返回结构再写 key；不确定就用 .get(k, 默认值)，"
      "不要直接下标 —— 键名猜错会直接抛 KeyError",
      ("keyerror", "键不存在", "no such key", "字段不存在", "没有这个键",
       "缺少键", "missing key", "unknown key")),
    ("patch_not_found", "改动锚点没命中",
     "不要凭印象写 find 原文：先 read 目标段落，再复制真实文本；"
     "或改用整份重写 / 按行号插入",
     ("没找到要替换", "没找到这段原文", "这段原文", "未找到原文",
       "find 未命中", "锚点", "未找到匹配", "命中 0 处", "0 条命中",
      "no match", "not found", "找不到要")),
    ("syntax_error", "语法错误",
     "改完先跑 py_compile / node --check 再谈行为，语法不过等于没改",
     ("syntaxerror", "invalid syntax", "unexpected indent", "语法错误",
      "编译失败", "node --check")),
    ("import_error", "导入失败",
     "改模块接口时同步检查所有 import 处；新函数必须能被真实 import 到",
     ("importerror", "cannot import", "导入失败", "导入错误", "circular import")),
    ("assert_fail", "断言没过",
     "断言要写稳定可执行的判据（返回码 / 字段值 / 数量），不要写「看起来对」",
     ("断言", "assert", "校验没通过", "验收失败", "verify fail", "verify 未通过")),
    ("regression_fail", "行为回归失败",
     "改动前先跑基线，改完跑同一批用例对比；没有基线就没有「没搞坏」的证据",
     ("回归", "regression", "基线", "baseline")),
     # ★ 2026-11-23：scoredrop.py 一直在写 kind="score_regress"，但这里没登记，
     #   落进账本就成「未归类」、教训为空。跑分退步是独立一类：不是「改坏了」，
     #   而是「改了但没赚到分」，修法完全不同，不能混进 regression_fail。
     ("score_regress", "跑分退步（低于上一版）",
      "跑分退步 = 验收不通过，不算完成：先把掉的分补回来再谈新功能；"
      "别在同一轮里既加功能又改评分口径，否则分不清是哪个导致的",
      ("跑分退步", "评分退步", "分数比上一版低", "分数低于上一版",
       "分数掉了", "score_regress", "低于上个版本")),
    ("no_edit", "没产生实际改动",
     "先说清改哪个文件的哪个函数再动手；空转一轮等于失败，不如不跑",
     ("没有改动", "未产生改动", "无改动", "empty diff", "no changes",
      "没有做任何修改")),
    ("model_error", "模型输出不可用",
     "要求 JSON 时加容错解析；输出为空 / 被截断就重试一次，再不行换更小粒度",
     ("json", "解析失败", "返回为空", "空回复", "模型没返回", "输出为空")),
    ("manual_rollback", "人工回滚（效果不达标）",
     "用户主动回滚说明「自检通过但观感/效果不行」—— 下次先出小样给用户看，再全量改",
     ("人工回滚", "用户回滚", "效果不达标")),
]

_KIND_MAP = {k: (label, lesson) for k, label, lesson, _ in _RULES}

_STAGE_ZH = {
    "apply": "应用改动", "syntax": "语法校验", "import": "导入校验",
    "regression": "行为回归", "assert": "功能断言", "agent": "模型直接操作",
    "tool": "工具调用", "rollback": "回滚", "verify": "独立复核",
    "manual": "人工", "score": "跑分", "": "未标注",
}


def _dir() -> str:
    return os.path.join(config.data("data"), "self_iterate")


def _path() -> str:
    return os.path.join(_dir(), "fail_attribution.jsonl")


def _now() -> str:
    return time.strftime("%Y-%m-%d %H:%M:%S")


# ---------------------------------------------------------------------------
#  other 的二级细分（sub_kind）
#
#  ★ 为什么加：kind="other" 是「未归类」的兜底桶，实测它就是个垃圾桶 ——
#    「KeyError: 'items'」和「JSONDecodeError @ 某个 .json」都被压成同一句
#    「未归类」，反思端按 kind 聚类时只看见「other×7」，既不知道是哪种异常、
#    也不知道出在哪类文件，只能写一句「把原因写清楚」的废话。
#    这里在 classify 的兜底分支上再分一层：**异常类型 × 文件后缀**，
#    写进 fail_attribution.jsonl 的 sub_kind 字段（kind 仍然是 "other"，
#    所以按 kind 统计的老口径一个数都不会变）。
#
#  sub_kind 形状：`exc_<异常名小写>` / `ext_<后缀>`，两者都有用 `+` 拼起来，
#  取不到就只留抽到的那一半，两半都抽不到则是 "unknown"。例：
#      exc_keyerror+ext_py / ext_json / exc_typeerror / unknown
# ---------------------------------------------------------------------------

_SUB_EXT_NAMES = (
    "py", "js", "mjs", "ts", "jsx", "json", "jsonl", "md", "txt", "html",
    "css", "csv", "tsv", "log", "yaml", "yml", "toml", "ini", "cfg", "sql",
    "sh", "bat", "ps1", "xlsx", "xls", "docx", "doc", "pptx", "ppt", "pdf",
    "png", "jpg", "jpeg", "zip", "mp4", "mp3", "wav",
)
_SUB_EXT_RE = re.compile(
    r"\.(" + "|".join(_SUB_EXT_NAMES) + r")(?![A-Za-z0-9_])", re.IGNORECASE)

# 异常类型：Python 的 XxxError/XxxException、JS 的 XxxError 都长这样。
_SUB_EXC_RE = re.compile(
    r"\b([A-Za-z_][A-Za-z0-9_]{1,40}?(?:Error|Exception|Interrupt|Exit|Warning))\b",
    re.IGNORECASE)

# 只有「类名的标准写法」时用它纠回大小写（traceback 里是全大写的少见）。
_SUB_EXC_CANON = {n.lower(): n for n in (
    "AssertionError", "AttributeError", "BaseException", "BlockingIOError",
    "BrokenPipeError", "ChildProcessError", "ConnectionError",
    "ConnectionRefusedError", "ConnectionResetError", "EOFError",
    "Exception", "FileExistsError", "FileNotFoundError", "ImportError",
    "IndentationError", "IndexError", "IsADirectoryError", "KeyError",
    "KeyboardInterrupt", "LookupError", "MemoryError", "ModuleNotFoundError",
    "NameError", "NotADirectoryError", "NotImplementedError", "OSError",
    "OverflowError", "PermissionError", "RecursionError", "ReferenceError",
    "RuntimeError", "StopIteration", "SyntaxError", "SystemExit", "TabError",
    "TimeoutError", "TypeError", "UnboundLocalError", "UnicodeDecodeError",
    "UnicodeEncodeError", "ValueError", "ZeroDivisionError",
    "EvalError", "RangeError", "URIError",
)}

# 日志里常常只写短语、不抛类名的几种错误（按出现顺序取第一个命中的）。
_SUB_EXC_HINTS = (
    ("econnrefused", "ConnectionRefusedError"),
    ("connection refused", "ConnectionRefusedError"),
    ("econnreset", "ConnectionResetError"),
    ("connection reset", "ConnectionResetError"),
    ("eaddrinuse", "OSError"),
    ("enospc", "OSError"),
    ("errno 28", "OSError"),
    ("out of memory", "MemoryError"),
    ("cannot read propert", "TypeError"),
    ("is not a function", "TypeError"),
    ("unsupported operand", "TypeError"),
    ("is not defined", "ReferenceError"),
    ("invalid literal for int", "ValueError"),
    ("none object", "AttributeError"),
    ("nonetype", "AttributeError"),
    ("'none' object", "AttributeError"),
)

# 按异常给「下次怎么做」——二级细分的价值就在这里：同一句「未归类」，
# KeyError 和 JSONDecodeError 的修法完全不同。
_SUB_EXC_ADVICE = {
    "keyerror": "取字段前先打印一次真实结构；不确定就 .get(k, 默认值)，别直接下标",
    "typeerror": "先确认入参类型/签名：None 与 str/int 混用、参数个数不对最常见",
    "attributeerror": "对象可能是 None 或还没初始化；先打印真实类型再取属性",
    "valueerror": "入参格式和假设不符：用真实输入跑一次最小复现，再写解析",
    "indexerror": "列表/切片越界：先判空、先看长度再取下标",
    "zerodivisionerror": "除数可能为 0（或空列表求均值）：先判空再算",
    "filenotfounderror": "路径是拼出来的就打印出来看；别假设目录/文件已存在",
    "jsondecodeerror": "先看原始文本再解析（空文件 / HTML 错误页最常见），加容错解析",
    "connectionrefusederror": "服务没起或端口不对：先探一次端口再发请求",
    "connectionreseterror": "对端主动断开：加重试 + 超时，别一次失败就当没救",
    "timeouterror": "单步太长：拆小 + 加超时检查点，别把大活塞进一次调用",
    "memoryerror": "数据量太大：改流式/分批，别一次读整份",
    "recursionerror": "结构自引用或递归没收敛：加深度上限/改成迭代",
    "unicodeerror": "编码不一致：读写都显式 encoding='utf-8'，必要时再试 gbk",
    "oserror": "系统调用失败：先确认路径/权限/磁盘，再加有限重试",
    "runtimeerror": "看 traceback 里真正抛错的那一帧，别只看最后一行",
}

# 没有异常类型、只有文件后缀时的兜底教训（按后缀给方向）。
_SUB_EXT_ADVICE = {
    "py": "Python 侧：先 py_compile 过语法，再跑最小复现确认异常消失",
    "js": "前端 JS：先 node --check 过语法，再看浏览器控制台栈；改完刷新确认",
    "json": "json 读写前先 json.loads 校验格式，写完再读一次确认能解析",
    "jsonl": "jsonl 必须一行一条合法 JSON；写完逐行 json.loads 校验一遍",
    "md": "md/txt 读写注意编码（utf-8 / gbk）与被占用，别硬覆盖",
    "txt": "md/txt 读写注意编码（utf-8 / gbk）与被占用，别硬覆盖",
    "css": "样式问题先在页面上复现一次（元素截图）再改，别凭印象调",
    "html": "先确认选择器/节点真的存在（id、class 拼写），再改结构",
}

_SUB_UNKNOWN_LESSON = (
    "兜底类失败：把 traceback 末行（异常类型）和报错文件后缀写进原因，"
    "下次才能细分到 sub_kind")


def _sub_exc_of(err: str) -> str:
    """从错误文本里抽异常类型（取第一个像 XxxError 的 token），抽不到返回 ""。"""
    s = str(err or "")
    m = _SUB_EXC_RE.search(s)
    if m:
        raw = m.group(1)
        if raw.islower():                     # 'keyerror' -> 'KeyError'
            raw = raw[0].upper() + raw[1:]
        return _SUB_EXC_CANON.get(raw.lower(), raw)
    low = s.lower()
    for kw, name in _SUB_EXC_HINTS:
        if kw in low:
            return name
    return ""


def _sub_ext_of(err: str, files=None) -> str:
    """从错误文本（优先）或 files 里抽文件后缀（小写、不带点），抽不到返回 ""。"""
    m = _SUB_EXT_RE.search(str(err or ""))
    if m:
        return m.group(1).lower()
    cnt = {}
    for f in (files or []):
        m2 = _SUB_EXT_RE.search(str(f))
        if m2:
            e = m2.group(1).lower()
            cnt[e] = cnt.get(e, 0) + 1
    if cnt:
        return sorted(cnt.items(), key=lambda x: (-x[1], x[0]))[0][0]
    return ""


def sub_classify(err: str, files=None) -> tuple:
    """other 的二级细分：返回 (sub_kind, sub_zh, sub_lesson)。

    只给 kind="other" 用（其它 kind 已经有明确归类，不需要再分）。
    sub_kind 是机读的、可以直接按它 group by；sub_zh 是给人/提示词看的小标签。
    """
    s = str(err or "")
    exc = _sub_exc_of(s)
    ext = _sub_ext_of(s, files)
    parts = []
    if exc:
        parts.append("exc_" + exc.lower())
    if ext:
        parts.append("ext_" + ext)
    sub_kind = "+".join(parts) or "unknown"
    zh = " @ ".join(x for x in (exc, ("." + ext) if ext else "") if x) or "无特征"
    lesson = _SUB_EXC_ADVICE.get(exc.lower(), "") if exc else ""
    if not lesson and ext:
        lesson = _SUB_EXT_ADVICE.get(ext, "")
    if not lesson:
        lesson = _SUB_UNKNOWN_LESSON
    return (sub_kind, zh, lesson)


def classify(err: str, stage: str = "", files=None, with_sub: bool = False):
    """把一段错误文本归类成 (kind, 中文名, 教训)。

    没有命中任何规则时返回 ("other", "未归类", ...)，**不猜**。
    兜底的 other 会在内部再走一次二级细分（`sub_classify`：异常类型 × 文件后缀）：
      · with_sub=False（默认，向后兼容）—— 仍然返回 3 元组；
      · with_sub=True  —— 返回 4 元组 (kind, 中文名, 教训, sub_kind)，
        非 other 的 sub_kind 是 ""。
    files：本轮改动/报错涉及的文件（可空），用来在错误文本没写后缀时补后缀。
    """
    s = (err or "").lower()
    if not s.strip():
        _lbl, _lsn = "未归类", "先把失败原因写清楚，没有原因就无法归因"
        if with_sub:
            return ("other", _lbl, _lsn, sub_classify(err, files)[0])
        return ("other", _lbl, _lsn)
    for kind, label, lesson, keys in _RULES:
        for kw in keys:
            if kw.lower() in s:
                if with_sub:
                    return (kind, label, lesson, "")
                return (kind, label, lesson)
    # 补丁工具的另一类报错是「命中 3 处：…」（find 命中了多处被拒绝）。
    # 它是动态数字，子串规则匹配不到；不加这条会归成「未归类」，
    # 反思端按 kind 聚类时就聚不到「锚点没命中」这一类上。
    if _MULTI_HIT_RE.search(s):
        _lbl, _lsn = _KIND_MAP.get("patch_not_found", ("改动锚点没命中", ""))
        if with_sub:
            return ("patch_not_found", _lbl, _lsn, "")
        return ("patch_not_found", _lbl, _lsn)
    # ★ 兜底：other 再分一层，教训跟着细化（原来只有一句「把原因写清楚」）
    _sub_kind, _sub_zh, _sub_lesson = sub_classify(err, files)
    if with_sub:
        return ("other", "未归类", _sub_lesson, _sub_kind)
    return ("other", "未归类", _sub_lesson)


def record(kind: str = "", stage: str = "", title: str = "",
           why_failed: str = "", why_rollback: str = "", files=None,
           plan_id: str = "", action_id: str = "", model: str = "",
           lesson: str = "", extra=None, traceback_text: str = "",
           context: str = "") -> dict:
    """写一条失败归因记录。任何异常都不抛出（日志写不进去不能反过来搞挂主流程）。

    ★ 2026-11-22 用户强调「失败归因的原因**一定要详细记录**」：
      原来的上限是 why_failed 1200 字 / why_rollback 600 字，实测会把
      多行 traceback 的后半段（真正说明问题的那几行，如 `KeyError: 'items'`
      所在帧）截掉，只剩「Traceback (most recent call last):」这种没用的开头。
      现在放宽到 2400 / 1200，并且**单独收 traceback 与上下文**：
        · traceback_text —— 完整堆栈（不受 why_failed 长度影响）
        · context        —— 失败前在做什么（哪一步、什么输入、什么参数）
      原因写得太短（<24 字）时自动打 `too_vague` 标记，供反思端要求补全。
    """
    try:
        why_failed = str(why_failed or "")[:2400]
        _given_lesson = str(lesson or "").strip()
        _kind, _label, _lesson, _sub_kind = classify(
            why_failed, stage, files=files, with_sub=True)
        kind = str(kind or _kind).strip() or _kind
        label = _KIND_MAP.get(kind, ("", ""))[0] or _label
        lesson = _given_lesson or _KIND_MAP.get(kind, ("", ""))[1] or _lesson
        # ★ 2026-12-23：kind 落到兜底的 other 时才做二级细分（异常类型 × 文件后缀），
        #   写进 sub_kind 字段。异常类型基本只出现在完整堆栈里，所以这里把
        #   why_failed + traceback 合起来抽，比只抽 why_failed 准得多；
        #   教训也跟着细化（除非调用方自己给了 lesson）。
        sub_kind, sub_zh = "", ""
        if kind == "other":
            _stxt = why_failed
            if traceback_text:
                _stxt = _stxt + "\n" + str(traceback_text)[:4000]
            sub_kind, sub_zh, _sub_lesson = sub_classify(_stxt, files)
            if not _given_lesson:
                lesson = _sub_lesson
        rec = {
            "ts": time.time(),
            "iso": _now(),
            "plan_id": str(plan_id or ""),
            "action_id": str(action_id or ""),
            "title": str(title or "")[:120],
            "files": [str(f) for f in (files or [])][:8],
            "stage": str(stage or ""),
            "stage_zh": _STAGE_ZH.get(str(stage or ""), str(stage or "")),
            "kind": kind,
            "kind_zh": label,
            "why_failed": why_failed,
            "why_rollback": str(why_rollback or "")[:1200],
            "lesson": lesson[:400],
            # other 的二级细分（异常类型 × 文件后缀）。非 other 的 kind 已经是
            # 明确归类，这里写空串 —— 字段恒定存在，读的一端不用判 key 在不在。
            "sub_kind": sub_kind,
            "model": str(model or "")[:80],
        }
        if sub_zh:
            rec["sub_zh"] = sub_zh
        # 完整堆栈单独存，不吃 why_failed 的额度
        _tb = str(traceback_text or "")[:6000].strip()
        if _tb:
            rec["traceback"] = _tb
        # 失败前在做什么：哪一步、什么输入、什么参数 —— 只看错误文本看不出这个
        _ctx = str(context or "")[:800].strip()
        if _ctx:
            rec["context"] = _ctx
        # 原因太短 = 下次没法据此改进，明确标出来让反思端要求补全
        if len(why_failed.strip()) < 24:
            rec["too_vague"] = True
        if extra:
            rec["extra"] = extra
        with _LOCK:
            os.makedirs(_dir(), exist_ok=True)
            with open(_path(), "a", encoding="utf-8") as fh:
                fh.write(json.dumps(rec, ensure_ascii=False) + "\n")
            _maybe_trim()
        return rec
    except Exception as e:                                # noqa: BLE001
        return {"error": "%s: %s" % (type(e).__name__, e)}


def _maybe_trim() -> None:
    """行数超上限时裁掉最老的（在锁内调用）。"""
    p = _path()
    try:
        if not os.path.isfile(p):
            return
        with open(p, encoding="utf-8") as fh:
            lines = fh.readlines()
        if len(lines) <= _KEEP_LINES:
            return
        keep = lines[-1200:]
        tmp = p + ".tmp"
        with open(tmp, "w", encoding="utf-8") as fh:
            fh.writelines(keep)
        os.replace(tmp, p)
    except Exception:                                     # noqa: BLE001
        pass


# ---------------------------------------------------------------- 改进方法库
# ★ 2026-11-22 用户要求：「自动自迭代功能需要重点参考这份归因表，
#   以**不断构建思路**改进自身」。只记「为什么失败」不够 —— 还要记
#   「上次针对它想到了什么办法、后来有没有奏效」，否则每轮反思都在
#   从零重新构思同一个问题（等于没有积累）。
#   存 data/self_iterate/lessons.jsonl，按 kind 去重覆盖（保留最新想法）。

def _lessons_path() -> str:
    return os.path.join(_dir(), "lessons.jsonl")


def record_lessons(lessons, plan_id: str = "") -> dict:
    """把反思产出的 fail_lessons 写进改进方法库（按 kind 覆盖，保留最新）。

    ★ 2026-12-02：这里同时转投 expedger（结构化账本，唯一写入入口）。
      旧的 lessons.jsonl 仍照写 —— lessonloop.judge 还依赖它的字段，
      但「权威账本」变成 expedger.jsonl：带 dedupe_key / evidence / probe /
      status / progress，能回答「这条经验凭什么存在、修没修、能不能升级成技能」。
      原来两套写入方（本函数按 kind 覆盖 + lessonloop.record 追加）schema 不同，
      同一文件里混着两种记录，是「经验库零散」的直接来源。
    """
    try:
        arr = [x for x in (lessons or []) if isinstance(x, dict)]
        if not arr:
            return {"ok": True, "saved": 0}
        # ★ 2026-12-02 转投结构化账本：带 dedupe_key / evidence / probe / status。
        #   转投失败绝不影响旧链路（旧 jsonl 才是 lessonloop 的读取源）。
        try:
            try:
                from . import expedger as _expedger
            except ImportError:
                import expedger as _expedger
            _ex = []
            for x in arr:
                _k = str(x.get("kind") or "").strip()[:60]
                if not _k:
                    continue
                _ex.append({
                    "kind": _k,
                    "trigger": str(x.get("root_cause") or "")[:200],
                    "action": (str(x.get("fix") or "")[:400]
                               or "处理「%s」：先定位再修，改完跑验证" % _k),
                    "verify": str(x.get("verify") or "")[:300],
                    "probe": {"type": "recur", "kind": _k},
                    "evidence": [{"type": "reflect",
                                  "ref": str(plan_id or "manual")[:60],
                                  "at": time.time(),
                                  "detail": str(x.get("root_cause") or "")[:200]}],
                })
            if _ex:
                _expedger.upsert_many(_ex, source="failattr")
        except Exception as _e:                            # noqa: BLE001
            import logging as _lg
            _lg.getLogger(__name__).debug("expedger 转投失败", exc_info=True)
        with _LOCK:
            os.makedirs(_dir(), exist_ok=True)
            old = {}
            p = _lessons_path()
            if os.path.isfile(p):
                with open(p, encoding="utf-8") as fh:
                    for line in fh:
                        line = line.strip()
                        if not line:
                            continue
                        try:
                            r = json.loads(line)
                        except Exception:                 # noqa: BLE001
                            continue
                        k = str(r.get("kind") or "").strip()
                        if k:
                            old[k] = r
            for x in arr:
                k = str(x.get("kind") or "").strip()[:60]
                if not k:
                    continue
                # ★★ 2026-11-25 修（用户要求「解决所有问题」时查出的真 bug）：
                #   原来每条重记都把 ts 刷成当前时间，而 lessonloop.judge 拿 ts
                #   当「教训时间」算观察窗起点 → 每次反思都把进度清零。
                #   实测：4 条教训 edited_at 是 11-22~11-24，却一直显示「已过 9%」，
                #   教训落地率被钉在 0.33 上下（0.453 → 0.334 就是这么来的），
                #   RSI 跟着忽高忽低 —— 不是波动，是计时器被反复归零。
                #   现在保留 first_ts（首次记录），ts 只表示「最近一次重记」。
                _prev = old.get(k) or {}
                _first = (_prev.get("first_ts") or _prev.get("ts")
                          or time.time())
                old[k] = {
                    "kind": k,
                    "count": x.get("count"),
                    "root_cause": str(x.get("root_cause") or "")[:800],
                    "fix": str(x.get("fix") or "")[:800],
                    "verify": str(x.get("verify") or "")[:400],
                    "will_fix": bool(x.get("will_fix", True)),
                    "plan_id": str(plan_id or ""),
                    "first_ts": _first,
                    "iso": _now(),
                    "ts": time.time(),
                }
            tmp = p + ".tmp"
            with open(tmp, "w", encoding="utf-8") as fh:
                for r in old.values():
                    fh.write(json.dumps(r, ensure_ascii=False) + "\n")
            os.replace(tmp, p)
            return {"ok": True, "saved": len(arr), "total": len(old)}
    except Exception as e:                                # noqa: BLE001
        return {"ok": False, "error": "%s: %s" % (type(e).__name__, e)}


def load_lessons() -> dict:
    """读回改进方法库：kind -> 记录。"""
    p = _lessons_path()
    out = {}
    if not os.path.isfile(p):
        return out
    try:
        with open(p, encoding="utf-8") as fh:
            for line in fh:
                line = line.strip()
                if not line:
                    continue
                try:
                    r = json.loads(line)
                except Exception:                         # noqa: BLE001
                    continue
                k = str(r.get("kind") or "").strip()
                if k:
                    out[k] = r
    except Exception:                                     # noqa: BLE001
        return {}
    return out


def load(n: int = 0) -> list:
    """读回记录（新的在前）。n=0 表示全部。"""
    p = _path()
    if not os.path.isfile(p):
        return []
    rows = []
    try:
        with open(p, encoding="utf-8") as fh:
            for line in fh:
                line = line.strip()
                if not line:
                    continue
                try:
                    rows.append(json.loads(line))
                except Exception:                         # noqa: BLE001
                    continue
    except Exception:                                     # noqa: BLE001
        return []
    rows.reverse()
    return rows[:n] if n else rows


def stats(days: int = 30) -> dict:
    """按类型 / 文件 / 环节聚合，并标出「重复 ≥3 次」的高频坑。"""
    since = time.time() - max(1, int(days)) * 86400
    rows = [r for r in load() if float(r.get("ts") or 0) >= since]
    by_kind, by_file, by_stage, by_sub = {}, {}, {}, {}
    for r in rows:
        k = str(r.get("kind") or "other")
        by_kind[k] = by_kind.get(k, 0) + 1
        sub = str(r.get("sub_kind") or "").strip()
        if sub:
            by_sub[sub] = by_sub.get(sub, 0) + 1
        st = str(r.get("stage_zh") or r.get("stage") or "未标注")
        by_stage[st] = by_stage.get(st, 0) + 1
        for f in (r.get("files") or []):
            by_file[str(f)] = by_file.get(str(f), 0) + 1
    top_kind = sorted(by_kind.items(), key=lambda x: -x[1])
    top_file = sorted(by_file.items(), key=lambda x: -x[1])
    top_sub = sorted(by_sub.items(), key=lambda x: -x[1])
    return {
        "total": len(rows),
        "days": days,
        "by_kind": dict(top_kind),
        "by_kind_zh": {(_KIND_MAP.get(k, ("", ""))[0] or k): v
                       for k, v in top_kind},
        # ★ other 的二级细分（异常类型 × 文件后缀）：空串（非 other 记录）不计入
        "by_sub_kind": dict(top_sub),
        "by_file": dict(top_file[:10]),
        "by_stage": dict(sorted(by_stage.items(), key=lambda x: -x[1])),
        "repeat": [{"kind": k, "count": v,
                    "kind_zh": _KIND_MAP.get(k, ("", ""))[0] or k}
                   for k, v in top_kind if v >= 3],
        "rollback": len([r for r in rows if str(r.get("why_rollback") or "").strip()]),
    }


def guard(kind: str = "", files=None, n: int = 3, days: int = 30) -> dict:
    """某类失败已重复 ≥n 次时返回 blocked=True，并带上历史教训。

    调用方据此要求「先说清上次为什么没做对 + 这次根因」，避免在同一条路上叠加改动。
    """
    try:
        since = time.time() - max(1, int(days)) * 86400
        rows = [r for r in load() if float(r.get("ts") or 0) >= since]
        hit = [r for r in rows if kind and str(r.get("kind")) == str(kind)]
        if files:
            fs = {str(f) for f in files}
            hit = [r for r in hit if fs & set(r.get("files") or [])]
        if len(hit) >= int(n):
            return {"blocked": True, "count": len(hit), "kind": kind,
                    "kind_zh": _KIND_MAP.get(kind, ("", ""))[0] or kind,
                    "lessons": [str(r.get("lesson") or "") for r in hit[:3]
                                if r.get("lesson")],
                    "reason": "%s 近 %d 天已重复失败 %d 次"
                              % (_KIND_MAP.get(kind, ("", ""))[0] or kind,
                                 int(days), len(hit))}
        return {"blocked": False, "count": len(hit), "kind": kind}
    except Exception as e:                                # noqa: BLE001
        return {"blocked": False, "error": "%s: %s" % (type(e).__name__, e)}


def brief(limit: int = 8, days: int = 30, max_chars: int = 2400,
          query: str = "") -> str:
    """压成一段给反思提示词用的紧凑归因摘要（没有记录时返回空串）。

    query：本轮打算做的事（或召回的历史任务 + 执行统计）。给了就走
    `failvec` 的**语义相似检索**，把「换了说法但其实是同一个坑」的历史
    失败也带进提示词 —— 纯按 kind/files 聚类做不到这一点（用户 2026-11-22
    要求「加进去，而且要实现体系化完美运行」）。
    """
    try:
        st = stats(days)
        _empty = not st.get("total")
        if _empty and not load_lessons():
            return ""
        if _empty:
            # ★ 2026-11-22 修：原来这里直接 `return ""`，导致归因表为空期间
            #   「已经构思过的改进方法」永远送不进反思提示词 —— 而 lessons
            #   里恰恰积累着上一轮想好的办法。用户要求「不断积累改进经验」，
            #   空表不等于没经验，不能把整段吞掉。
            lines = ["归因表暂无记录（还没有真实失败被记下来）"]
        else:
            lines = ["共 %d 条失败/回滚记录（近 %d 天）" % (st["total"], days)]
        if st.get("by_kind_zh"):
            top = list(st["by_kind_zh"].items())[:6]
            lines.append("Top 失败类型：" + "、".join("%s×%d" % (k, v)
                                                    for k, v in top))
        # ★ 未归类（other）的二级细分：异常类型 × 文件后缀。不说出这一步，
        #   反思端看到的永远只是一句「未归类×N」，写不出针对性的修法。
        _subs = list((st.get("by_sub_kind") or {}).items())[:6]
        if _subs:
            lines.append("未归类的细分（异常类型 × 文件后缀）：" + "、".join(
                "%s×%d" % (k, v) for k, v in _subs))
        if st.get("by_stage"):
            lines.append("失败环节：" + "、".join(
                "%s×%d" % (k, v) for k, v in list(st["by_stage"].items())[:5]))
        if st.get("by_file"):
            lines.append("最常出问题的文件：" + "、".join(
                "%s×%d" % (k, v) for k, v in list(st["by_file"].items())[:5]))
        rep = st.get("repeat") or []
        if rep:
            lines.append("⚠️ 重复 ≥3 次的坑（这些路已经走不通，别再原样重试）："
                         + "、".join("%s(%d)" % (r["kind_zh"], r["count"])
                                    for r in rep[:5]))
        # ★ 语义相似检索（用户 2026-11-22：「加进去，而且要实现体系化完美运行」）。
        #   上面几段都是「按 kind/files 聚类统计」，能说「patch_not_found 失败了
        #   7 次」，但答不了更关键的一问：**我这次要做的事，和历史上哪一次踩的
        #   是同一个坑**。纯分类会把「锚点写太死」和「行号已变」算成同一类。
        #   这里按语义找近邻，把真正可复用的那条教训捞出来。
        _extra = 0
        _q = str(query or "").strip()
        if _q:
            try:
                from . import failvec as _FV
                _sim = _FV.brief_similar(_q, top_k=4,
                                         days=max(int(days), 90), max_chars=900)
                if _sim:
                    lines.append(_sim)
                    _extra = 900        # 给这段单独留额度，别把「最近几条」挤掉
            except Exception:                             # noqa: BLE001
                pass
        # ★ 已构思的改进方法（上一轮反思产出的）——直接给出来，别让模型
        #   每轮从零重新想同一个问题；但要提示「先判断还适用不适用」。
        _ls = load_lessons()
        if _ls:
            _rows = sorted(_ls.values(), key=lambda x: -float(x.get("ts") or 0))[:5]
            _segs = []
            for x in _rows:
                if not (x.get("fix") or x.get("root_cause")):
                    continue
                _segs.append("· [%s] 根因：%s ｜ 上次想到的办法：%s%s" % (
                    x.get("kind") or "-",
                    str(x.get("root_cause") or "-")[:110],
                    str(x.get("fix") or "-")[:150],
                    (" ｜ 验证：" + str(x.get("verify") or "")[:80])
                    if x.get("verify") else ""))
            if _segs:
                lines.append("🧠 已经构思过的改进方法（先判断是否仍然适用；"
                             "适用的直接沿用并落地，不适用的说明为什么变）：")
                lines.extend(_segs)
        # ★ 2026-11-22 修：原来这里直接 `load(limit)` —— 它取的是**文件里
        #   最后写入的 N 条**，完全不看 ts。一条 100 天前的记录只要写在后面，
        #   就会被当成「最近」喂给反思，和用户要求的「按时效性」正好相反。
        #   这里按 days 过滤，多取 3 倍再截断，避免过滤后条数不够。
        _since = time.time() - max(1, int(days)) * 86400
        rows = [r for r in load(max(int(limit) * 3, int(limit)))
                if float(r.get("ts") or 0) >= _since][:int(limit)]
        if rows:
            lines.append("最近 %d 条：" % len(rows))
            for i, r in enumerate(rows, 1):
                t = str(r.get("title") or r.get("action_id") or "未命名动作")[:40]
                seg = ["%d) [%s/%s] %s" % (i, r.get("kind_zh") or r.get("kind"),
                                           r.get("stage_zh") or r.get("stage") or "-", t)]
                # ★ 用户要求「原因一定要详细记录」，反思端就必须**看得到细节**：
                #   原来 why_failed 只截 160 字，traceback 后几行（真正说明问题的
                #   那几行）全被切掉，模型只能从「失败了」重新猜。现在放宽到
                #   400/240，并补上 context（失败前在做什么）和堆栈末行。
                wf = str(r.get("why_failed") or "").replace("\n", " ")[:400]
                wr = str(r.get("why_rollback") or "").replace("\n", " ")[:240]
                ls = str(r.get("lesson") or "").replace("\n", " ")[:200]
                if wf:
                    seg.append("   为什么失败：%s" % wf)
                _cx = str(r.get("context") or "").replace("\n", " ")[:200]
                if _cx:
                    seg.append("   失败时在做什么：%s" % _cx)
                _tb = str(r.get("traceback") or "").strip()
                if _tb:
                    # 堆栈末行 = 异常类型 + 消息，信息密度最高
                    _last = [x.strip() for x in _tb.splitlines() if x.strip()]
                    if _last:
                        seg.append("   堆栈末行：%s" % _last[-1][:200])
                if wr:
                    seg.append("   为什么回滚：%s" % wr)
                if ls:
                    seg.append("   教训：%s" % ls)
                _sk = str(r.get("sub_kind") or "").strip()
                if _sk:
                    # 未归类的二级细分（异常类型 × 文件后缀）：光说「未归类」
                    # 模型没法下手，带上它才知道该看哪类异常、哪类文件。
                    seg.append("   二级细分：%s（%s）"
                               % (r.get("sub_zh") or _sk, _sk))
                if r.get("too_vague"):
                    seg.append("   ⚠️ 这条原因写得过于笼统（不足 24 字），"
                               "下次遇到同类问题必须先补全具体错误再动手")
                lines.append("\n".join(seg))
        out = "\n".join(lines)
        if len(out) > max_chars + _extra:
            out = out[:max_chars + _extra] + (
                "\n…（归因表较长，已截断；完整内容在 "
                "data/self_iterate/fail_attribution.jsonl）")
        return out
    except Exception:                                     # noqa: BLE001
        return ""


def summary_text(n: int = 10) -> str:
    """给人看的纯文本摘要（前端 / 用户直接问「为什么失败」时用）。"""
    st = stats(30)
    if not st.get("total"):
        return "失败归因表是空的（近 30 天没有失败或回滚记录）。"
    lines = ["失败归因表：近 30 天 %d 条，其中回滚 %d 条"
             % (st["total"], st.get("rollback") or 0)]
    for k, v in list(st.get("by_kind_zh", {}).items()):
        lines.append("· %s：%d 次" % (k, v))
    rows = load(n)
    if rows:
        lines.append("\n最近 %d 条：" % len(rows))
        for i, r in enumerate(rows, 1):
            lines.append("%d) %s ｜%s｜%s" % (
                i, r.get("iso") or "", r.get("kind_zh") or r.get("kind") or "",
                str(r.get("title") or "")[:40]))
            if r.get("why_failed"):
                lines.append("   失败：%s" % str(r.get("why_failed"))[:200])
            if r.get("why_rollback"):
                lines.append("   回滚：%s" % str(r.get("why_rollback"))[:160])
    return "\n".join(lines)
