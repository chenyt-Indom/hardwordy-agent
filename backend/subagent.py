# -*- coding: utf-8 -*-
"""并行子智能体调度（2026-12-19 用户要求；2026-12-20 协同升级）

用户原话：
  「能不能实现并行调度，就是本智能体同时调用多个子智能体或模型？具体多少个由主智能体决定？」
  「我需要子智能体真的能像真正的员工一样协同运作并且协同完成复杂任务」

2026-12-20 协同升级（用户答复的口径）：
  · 协作：共享黑板 + 定向发消息（A 做完把结论直接交给 B）
  · 依赖：支持 depends_on —— 按依赖顺序自动跑，互不依赖的仍然并行（DAG 调度）
  · 角色：每个子智能体带 role（角色）/ deliverable（交付物要求）
  · 审核：监督员对全部交付物挑错，不通过自动打回给对应子智能体重做（轮次上限）
  · 失败：自动重试 2 次；仍失败 → 汇总里标出来，由主智能体改派
  · 画布：子智能体分支上画「依赖连线」和「结论传递箭头」

对外入口：
  run(arguments, context, ui_events) -> str
    arguments = {"tasks": [{name, role?, task, deliverable?, depends_on?, send_to?, tools?, model?}],
                 "shared"?: str, "review"?: bool | {"max_rounds"?: int, "criteria"?: str},
                 "model"?: str}
    context   = 主智能体这一轮的工具上下文（ds_key / history / emit_ui / session…）
    返回给主模型的一段汇总文本（每个子任务的结论 + 审核结论）。
"""

from __future__ import annotations

import functools
import json
import logging
import os
import re
import threading
import time
from concurrent.futures import FIRST_COMPLETED, ThreadPoolExecutor, wait

logger = logging.getLogger(__name__)

TOOL_NAME = "spawn_subagents"

# 子智能体**不许**用的工具：
#   · spawn_subagents —— 禁止嵌套（子智能体再派子智能体，数量会失控）
# ★ 2026-12-25（用户要求）：ask_user 放开了 —— 沙箱里的子智能体缺关键信息时也能问老板，
#   走主通道弹「询问卡片」（主界面 + 协作室都看得到）；它阻塞的只是自己这条线程，
#   主流程那边还在轮询 live_ui，卡片能正常弹出来、答完就接着做。
# ★ 2026-12-28（用户要求）：主智能体新增的 3 个工具（meet_subagents / revise_subagent /
#   add_work）**只给主智能体用** —— 子智能体不许调用（add_work 会变成嵌套派活，
#   revise_subagent 会让员工改同伴的任务）；子智能体之间的开会走它自己的 meet。
_BLOCKED = {"spawn_subagents", "meet_subagents", "revise_subagent", "add_work",
             "patrol_subagents", "adjust_staff",
             # ★ 2026-12-31（独立复核发现）：tell_subagent 以「主智能体」名义写群 + 下 directive，
             #   子智能体若能调 = 冒充主智能体给同伴下指令 → 只许主智能体用（找同伴用 tell_peer）
             "tell_subagent"}

# ★ 2026-12-23（用户要求 · 分组调度）：中层领导（roster tier=="lead" 且 gen==本轮）可以自己派组员 ——
#   以下工具对中层领导放行（但强制限制：只能在本组内调度、只能派 member、每组 ≤ 6 名组员）。
LEAD_ALLOWED = {"spawn_subagents", "add_work", "meet_subagents",
                "revise_subagent", "tell_subagent"}
GROUP_MEMBER_MAX = 6


def assess_task_size(text) -> str:
    """★ 2026-12-23（用户要求 · 分组调度）：启发式评估任务规模 → "small" | "medium" | "large"。

    纯函数（不联网、不读配置）：主智能体派活前先看规模 —— small 自己做；medium 起先派
    1~N 位 tier="lead" 的中层领导，由领导再派组员。依据：篇幅 / 步骤词 / 多文件多产物 / 并行信号。
    """
    t = str(text or "").strip()
    if not t:
        return "small"
    n = len(t)
    s = 0
    if n >= 80:
        s += 1
    if n >= 250:
        s += 1
    if n >= 600:
        s += 1
    if n >= 1200:
        s += 1
    step = 0
    for w in ("第一步", "第二步", "第三步", "步骤", "首先", "然后", "接着", "最后",
              "1.", "2.", "3.", "（1）", "(1)", "①", "②", "③", "\n1", "\n2", "\n-", "\n·"):
        step += t.count(w)
    if step >= 2:
        s += 1
    if step >= 5:
        s += 1
    if step >= 9:
        s += 1
    kinds = 0
    for w in ("文档", "Word", "word", "表格", "Excel", "excel", "PPT", "ppt", "演示",
              "图片", "海报", "报告", "方案", "代码", "网页", "视频", "音频",
              "文件", ".py", ".docx", ".xlsx", ".pptx", ".md", ".js", ".html"):
        if w in t:
            kinds += 1
    if kinds >= 1:
        s += 1
    if kinds >= 2:
        s += 1
    if kinds >= 3:
        s += 1
    multi = 0
    for w in ("分别", "多个", "每个", "逐个", "批量", "并行", "多份", "各个", "若干", "每位", "各组"):
        multi += t.count(w)
    if multi >= 2:
        s += 1
    if multi >= 4:
        s += 1
    if (t.count("；") + t.count("。")) >= 4:
        s += 1
    if s >= 6:
        return "large"
    if s >= 2:
        return "medium"
    return "small"


def should_wrap_leads(n_specs, size):
    """★ 2026-12-25（用户要求 · 中层别乱分配）：平铺任务要不要自动套一层中层领导。

    只看「真需要协调」的情况，不按条数硬套：
      · 规模 large（任务重 / 多步 / 多产物）→ 建组
      · 规模 medium 且 ≥4 条 → 建组
      · ≥6 条（哪怕 small）→ 建组（条数太多本身就要人协调）
      · 其余（small 的 3~5 条小活、2 条及以下）→ 不建组，直接并行
    """
    try:
        n = int(n_specs or 0)
    except Exception:                                       # noqa: BLE001
        n = 0
    sz = str(size or "small")
    if n < 3:
        return False                     # 2 条及以下不套中层领导（别什么事都要中层）
    return sz == "large" or (sz == "medium" and n >= 4) or n >= 6


def auto_wrap_leads(specs, size="medium"):
    """★ 2026-12-23（用户要求 · 分组调度）：中等及以上任务**必须**走两层 ——
    主智能体 → 中层领导 → 组员。

    主智能体只给了平铺任务（没人 tier="lead"）时，这里自动把它们收编成组：
      · 每组一位 tier="lead" 的中层领导（名字：中层领导·1组 …，group=G1/G2…）；
      · 组员清单（角色 / 任务 / 交付物 / 依赖 / 结论交给谁）原样写进领导的任务里，
        由领导自己调 spawn_subagents 派成 tier="member" 的组员。
    返回：新的 specs（只剩中层领导）。失败时原样返回，不影响主流程。
    """
    try:
        specs = [sp for sp in (specs or []) if isinstance(sp, dict)]
        n = len(specs)
        if n < 2:
            return specs
        if size == "large":
            g = 2 if n <= 4 else 3
        else:
            g = 1 if n <= 3 else 2
        g = max(1, min(g, n))
        shared = ""
        _b0 = str(specs[0].get("task") or "")
        if _b0.startswith("【所有子任务共同约束"):
            _i0 = _b0.find("\n\n")
            if _i0 > 0:
                shared = _b0[:_i0]
        buckets = [[] for _ in range(g)]
        for i, sp in enumerate(specs):
            buckets[min(g - 1, i * g // n)].append(sp)
        out = []
        # ★ 2026-12-26（用户报「往返交通」混进本组）：建组前先把上一轮遗留的分组归属清掉
        #   （旧组员不得混进本轮同号组）；组号用 next_group_gid 顺延，不再每轮从 G1 重来。
        try:
            from . import collab_room as _cr_g
            if hasattr(_cr_g, "clear_stale_groups"):
                _cr_g.clear_stale_groups()
        except Exception:                       # noqa: BLE001
            pass
        _used_gid = set()
        for k, bk in enumerate(buckets):
            if not bk:
                continue
            gid = next_group_gid(_used_gid)
            _used_gid.add(gid)
            _num = re.sub(r"\D", "", gid) or str(k + 1)
            nm = "中层领导·%s组" % _num
            lines = []
            for j, sp in enumerate(bk, 1):
                body = str(sp.get("task") or "").strip()
                if body.startswith("【所有子任务共同约束"):
                    _i1 = body.find("\n\n")
                    if _i1 > 0:
                        body = body[_i1 + 2:].strip()
                lines.append("%d) 【%s】%s\n   角色：%s\n   任务：%s\n   交付物：%s%s%s" % (
                    j, sp.get("name") or ("组员%d" % j),
                    ("（%s）" % sp.get("role")) if sp.get("role") else "",
                    sp.get("role") or "组员", clip_text(body, 800),
                    sp.get("deliverable") or "按任务要求交付",
                    ("\n   依赖：" + "、".join(sp.get("deps") or [])) if sp.get("deps") else "",
                    ("\n   结论交给：" + "、".join(sp.get("send_to") or []))
                    if sp.get("send_to") else ""))
            task = ("你是主智能体任命的中层领导（%s），带一个组，负责把下面这 %d 项活干完。\n"
                    "【第一步·必须做】先逐条读懂下面的组员任务，再**立刻调用 spawn_subagents** "
                    "把它们派成 tier=\"member\" 的组员（每人写清 task / role / deliverable；"
                    "可按你的理解拆细或合并，但主智能体的要求一条都不能漏）。\n"
                    "【第二步】派完就**直接开工**（组内没分歧就不用开会；真要统一口径 / 有争议再 "
                    "meet_subagents）；谁交差就立刻验收 —— 不合格**别一上来就打回**：先读懂内容和方向，"
                    "能自己小改（措辞 / 补数据 / 调结构）就自己操刀改好；实在救不回来才用 add_work 打回，"
                    "打回时**只列有问题的那几处**，让它局部修补、其余保持原样（不要整份推倒重来）。\n"
                    "【第三步】全组验收通过后，把本组结论汇总成一段交给主智能体。\n\n"
                    "【本组组员任务清单（主智能体原话）】\n%s" % (gid, len(bk), "\n".join(lines)))
            if shared:
                task = shared + "\n\n" + task
            out.append({
                "id": "sa-lead-%d-%s" % (k + 1, os.urandom(2).hex()),
                "name": nm, "role": "中层领导",
                "deliverable": "本组 %d 项子任务的结论汇总 + 验收" % len(bk),
                "task": task, "allow": None, "model": specs[0].get("model"),
                "deps": [], "send_to": [],
                "tier": "lead", "group": gid, "lead": "主智能体",
            })
        return out or specs
    except Exception:                                       # noqa: BLE001
        logger.debug("auto_wrap_leads 失败，回退原 specs", exc_info=True)
        return specs


def caller_is_lead(context=None, name: str = ""):
    """调用者如果是「本轮的中层领导」（roster tier=="lead" 且 gen==本轮），返回它的 roster 条目。"""
    try:
        from . import collab_room as _cr
        nm = str(name or "").strip()
        if not nm and isinstance(context, dict):
            sub = context.get("subagent")
            if isinstance(sub, dict):
                nm = str(sub.get("name") or "").strip()
        if not nm:
            return None
        cur = None
        for m in (_cr.roster() or []):
            if str(m.get("name") or "") == nm:
                cur = m
                break
        if not cur or str(cur.get("tier") or "") != "lead":
            return None
        g = cur.get("gen")
        if g is not None:
            try:
                if int(g) != int(_cr.room_gen()):
                    return None            # 上一轮的领导 → 不算本轮领导
            except Exception:               # noqa: BLE001
                pass
        return dict(cur)
    except Exception:                       # noqa: BLE001
        logger.debug("caller_is_lead 失败", exc_info=True)
        return None


def roster_entry_of(name: str) -> dict:
    """取某位员工在本轮 roster 里的条目（dict）；没有 → {}。"""
    try:
        from . import collab_room as _cr
        nm = str(name or "").strip()
        for m in (_cr.roster() or []):
            if str(m.get("name") or "") == nm:
                return dict(m)
    except Exception:                       # noqa: BLE001
        logger.debug("roster_entry_of 失败", exc_info=True)
    return {}


def lead_group_members(lead_name: str, group: str = "") -> list:
    """中层领导手下**本组组员**的名字。

    ★ 2026-12-26（用户报「往返交通」混进本组）：只认**本轮 gen** 且**在岗**的成员 ——
    名册里 group / lead 是上一轮建组写下的，光按这两个字段筛会把昨天同名组（G1）的
    旧组员（甲·往返交通 / 乙·市内交通 / 丙·古迹门票）当成今天的本组组员。
    """
    try:
        from . import collab_room as _cr
        g = str(group or "").strip()
        try:
            cur_gen = int(_cr.room_gen())
        except Exception:                   # noqa: BLE001
            cur_gen = None
        try:
            act = set(_cr.active_members() or [])
        except Exception:                   # noqa: BLE001
            act = set()
        out = []
        for m in (_cr.roster() or []):
            nm = str(m.get("name") or "")
            if not nm or nm == lead_name:
                continue
            if str(m.get("group") or "").strip() != g or str(m.get("lead") or "") != lead_name:
                continue
            mg = m.get("gen")
            if cur_gen is not None and mg is not None:
                try:
                    if int(mg) != cur_gen:
                        continue            # 上一轮的组员 → 不算本轮本组
                except Exception:           # noqa: BLE001
                    pass
            if act and nm not in act:
                continue                    # 不在本轮在岗名单 → 不算
            out.append(nm)
        return out
    except Exception:                       # noqa: BLE001
        logger.debug("lead_group_members 失败", exc_info=True)
        return []


def next_group_gid(used=None) -> str:
    """下一个没被占用的组名 G1/G2…（按本轮已有组顺延，used 里的也算占用）。"""
    u = {str(x).strip() for x in (used or []) if str(x or "").strip()}
    try:
        from . import collab_room as _cr
        fn = getattr(_cr, "groups", None)
        if callable(fn):
            for g in (fn() or []):
                gid = str((g or {}).get("gid") or (g or {}).get("name") or "").strip()
                if gid:
                    u.add(gid)
    except Exception:                       # noqa: BLE001
        logger.debug("next_group_gid 读 groups 失败", exc_info=True)
    mx = 0
    for x in u:
        m = re.match(r"^[Gg](\d+)$", x)
        if m:
            mx = max(mx, int(m.group(1)))
    return "G%d" % (mx + 1)


def member_activity_set(name, doing=None, state=None, wait_for=None,
                        group=None, lead=None, tier=None) -> dict:
    """★ 2026-12-23（用户要求 · 分组调度）：实时写员工的「正在干的事 / 状态 / 在等谁」。

    调 collab_room.set_member_activity；对方还没落地 / 失败 → 吞掉（不影响主流程）。
    """
    try:                                    # ★ 2026-12-25：有活动就刷新「最后活动时间」（空闲熔断用）
        from . import evolve_budget as _eb
        _eb.touch_collab()
    except Exception:                       # noqa: BLE001
        pass
    try:
        from . import collab_room as _cr
        fn = getattr(_cr, "set_member_activity", None)
        if callable(fn):
            return fn(name=str(name or ""), doing=doing, state=state, wait_for=wait_for,
                      group=group, lead=lead, tier=tier) or {}
    except Exception:                       # noqa: BLE001
        logger.debug("set_member_activity 失败", exc_info=True)
    return {}


def _hb_watchdog(board, lock, sid, interval=10.0):
    """★ 2026-12-23（复核员指出）：阻塞型调用（工具 dispatch / 计划环节 LLM）期间
    每隔 interval 秒刷新 board[sid]['t'] —— 不然「在干活但没出事件」的员工会被
    卡死判定（4709 行 / 自动巡视 920 行）误杀。返回一个 stop 函数；sid 为空时空操作。"""
    if not sid or not isinstance(board, dict):
        return lambda: None
    _stop = threading.Event()

    def _loop():
        while not _stop.wait(interval):
            try:
                with lock:
                    _b = board.get(sid)
                    if isinstance(_b, dict):
                        _b["t"] = time.time()
            except Exception:                                # noqa: BLE001
                return

    try:
        threading.Thread(target=_loop, daemon=True).start()
    except Exception:                                        # noqa: BLE001
        logger.debug("心跳看门狗启动失败", exc_info=True)
        return lambda: None
    return _stop.set


def arg_brief(tname: str, targs) -> str:
    """给「正在调 <工具>：…」凑一句 ≤20 字摘要（从参数里挑最像内容的字段）。"""
    try:
        a = targs if isinstance(targs, dict) else {}
        for k in ("query", "q", "topic", "name", "title", "path", "rel", "filename",
                  "text", "message", "task", "url", "city", "keyword", "prompt", "problem"):
            v = a.get(k)
            if isinstance(v, str) and v.strip():
                return clip_text(v, 20)
        for k in ("urls", "tasks", "places"):
            v = a.get(k)
            if isinstance(v, list) and v:
                return clip_text(str(v[0]), 20)
    except Exception:                       # noqa: BLE001
        pass
    return ""


def lead_gate(context, name: str, tname: str, targs):
    """★ 2026-12-23（用户要求 · 分组调度）：中层领导调用受限工具前的放行校验。

    · 返回 None → 放行；返回 str → 拒绝文案；
    · 调用者不是「本轮中层领导」→ 一律拒绝（沿用原 _BLOCKED 逻辑）；
    · 领导只能派 tier="member"（不许三级）、强制 lead=调用者 / group=本组、
      本组组员 ≤ GROUP_MEMBER_MAX（6），单任务也允许（自动放行 _allow_single）；
    · add_work / revise_subagent / tell_subagent / meet_subagents：目标必须在本组成员里。
    """
    lead = caller_is_lead(context, name)
    if not lead or tname not in LEAD_ALLOWED:
        return "子智能体不能调用 %s（需要和用户交互 / 不允许嵌套调度）。" % tname
    grp = str(lead.get("group") or "").strip()
    a = targs if isinstance(targs, dict) else {}
    have = lead_group_members(name, grp)
    if tname == "spawn_subagents":
        raw = a.get("tasks")
        if isinstance(raw, str):
            raw = [{"task": raw}]
        if not isinstance(raw, list) or not raw:
            return ("[中层领导 · %s] 没有给出 tasks。请传 tasks=[{name, role?, task, deliverable?}, ...]"
                    % name)
        for t in raw:
            if isinstance(t, dict) and str(t.get("tier") or "").strip().lower() == "lead":
                return ("[中层领导 · %s] 不能派 tier=\"lead\" 的中层领导 —— 不许三级："
                        "你只能派 tier=\"member\" 的组员。" % name)
        newnames = set()
        for i, t in enumerate(raw):
            if isinstance(t, str):
                newnames.add("子任务%d" % (i + 1))
            elif isinstance(t, dict):
                nm = str(t.get("name") or t.get("title") or ("子任务%d" % (i + 1))).strip()
                newnames.add(nm)
        total = len(set(have) | newnames)
        if len(have) >= GROUP_MEMBER_MAX or total > GROUP_MEMBER_MAX:
            return ("[中层领导 · %s] 本组（%s）已有 %d 名组员，每组上限 %d 人；这次再派会变成 %d 人 → 拒绝。"
                    "请把活合并给现有组员（add_work / revise_subagent）。"
                    % (name, grp or "-", len(have), GROUP_MEMBER_MAX, total))
        a["_allow_single"] = True          # 领导可以只派 1 个组员（绕开「≥2」限制）
        return None
    # ---- 其余受限工具：目标必须在本组 ----
    if tname == "add_work":
        tg = []
        if a.get("name"):
            tg.append(str(a.get("name")))
        for t in (a.get("tasks") or []):
            if isinstance(t, dict) and t.get("name"):
                tg.append(str(t.get("name")))
    elif tname in ("revise_subagent", "tell_subagent"):
        tg = [str(a.get("name") or a.get("who") or "")]
    elif tname == "meet_subagents":
        w = a.get("with") or a.get("members") or a.get("participants") or []
        if isinstance(w, str):
            w = [x for x in re.split(r"[,，、\s]+", w) if x]
        tg = [str(x).strip() for x in (w or []) if str(x).strip()]
        if not tg:
            if not have:
                return ("[中层领导 · %s] 本组（%s）还没有组员，没法开会。"
                        % (name, grp or "-"))
            a["with"] = list(have)         # 领导的开会默认只叫本组组员
            return None
    else:
        tg = []
    tg = [x for x in tg if x]
    if not tg:
        return "[%s] 缺少 name：请写清要对本组哪位成员操作。" % tname
    bad = [x for x in tg if x not in have]
    if bad:
        return ("[中层领导 · %s] 只能调度本组（%s）成员：%s —— 但 %s 不在本组，跨组/组外一律拒绝。"
                % (name, grp or "-", "、".join(have) or "（暂无组员）", "、".join(bad)))
    return None

# =====================================================================
# 2026-12-22（用户要求）：员工「偷听」用户中途指令 + 员工主动找主智能体对话
#   · 用户随时可以发话 —— 正在跑的子智能体下一次调完工具就能「偷听」到最新要求；
#   · 子智能体有想法/拿不准 → 调 tell_main 跟主智能体说，主智能体当场回复（授权/修正）。
# =====================================================================
_WHISPERS = []
_WHISPER_LOCK = threading.Lock()
_RUNS = {"active": 0}

# ★ 2026-12-31（用户要求）：**主智能体收尾要断后** —— 本轮派生的所有后台线程
#   （开会发言 / 质检员 / 中途巡检 / 分组监督员）都登记在这里，收尾时统一 join，
#   不留「还在跑、还在写协作室」的孤儿线程。
#   用法：派生后台线程一律走 _spawn_child(target, args, label)，收尾调 _drain_children()。
_CHILD_THREADS = []
_CHILD_LOCK = threading.Lock()


def _spawn_child(target, args=(), label=""):
    """派生一个受管理的后台线程（收尾时 _drain_children 会等它结束）。"""
    lb = str(label or getattr(target, "__name__", "task"))
    t = threading.Thread(target=target, args=tuple(args or ()), daemon=True,
                         name="sub-" + lb)
    with _CHILD_LOCK:
        _CHILD_THREADS.append((t, lb))
        for x in list(_CHILD_THREADS):
            if x[0] is not t and x[0].ident is not None and not x[0].is_alive():
                try:
                    _CHILD_THREADS.remove(x)
                except ValueError:
                    continue
    t.start()
    return t


def _drain_children(timeout=25.0):
    """断后收尾：等所有派生线程结束（最多 timeout 秒）。返回 (未结束名列表, 已结束数)。"""
    left, done = [], 0
    # ★ 2026-12-31 修（独立复核员 FAIL）：入口只取**还活着的**线程 —— 上一批残留的
    #   已结束条目先清掉，不许把它们算进本批的「断后：N 条已全部结束」。
    with _CHILD_LOCK:
        for x in list(_CHILD_THREADS):
            if not x[0].is_alive():
                try:
                    _CHILD_THREADS.remove(x)
                except ValueError:
                    continue
        items = [x for x in _CHILD_THREADS if x[0].is_alive()]
    deadline = time.time() + max(0.0, float(timeout))
    for t, lb in items:
        try:
            if t.is_alive():
                t.join(timeout=max(0.0, deadline - time.time()))
        except Exception:                                   # noqa: BLE001
            logger.debug("join 派生线程失败", exc_info=True)
        if t.is_alive():
            left.append(lb)
        else:
            done += 1
    with _CHILD_LOCK:
        for x in items:
            if not x[0].is_alive():
                try:
                    _CHILD_THREADS.remove(x)
                except ValueError:
                    continue
    return left, done


# =====================================================================
# ★ 2026-12-28（用户要求）：主智能体在任务中**微调子智能体 / 加活 / 主动开会** ——
#   · _DIRECTIVES：主智能体给某个员工下的「任务调整指令」队列（只对同名员工生效；
#     员工下一次调完工具就能在结果里看到「主智能体刚调整了你的任务（以这个为准）」）；
#   · main_meet / revise / add_work → tools.dispatch 的 meet_subagents / revise_subagent / add_work。
# =====================================================================
_DIRECTIVES = []
_DIRECTIVE_LOCK = threading.Lock()
_DIRECTIVES_MAX = 30          # 只留最近 30 条，别无限长
# ★ 2026-12-22（用户要求）：多智能体协作的「编制 / 负载 / 巡视」状态（模块级）——
#   patrol_subagents（主智能体巡视）、adjust_staff（主智能体增派把关员工）、
#   监督员/质检员的负载告警都读写这里。
_STAFF = {}          # 本轮把关员工编制：{run_gen, rv:[...], qc:[...], map_rv:{}, map_qc:{}, since, extra:[...]}
_LOADS = {}          # 把关员工负载表：{name: {"kind": "rv"/"qc", "calls": n, "specs": n, "since": t, "alerted": bool}}
_ALERTS = []         # 未处理告警：[{"t": t, "who": 名字, "text": 内容, "handled": False}]
_BOARD = {}          # 主智能体巡视用的进度板快照（_run_impl 同步）
_STAFF_LOCK = threading.Lock()
_STAFF_CFG = {}      # 主智能体最近一次指定的把关编制（下次 spawn 默认用）：{"supervisors": n, "qc": m}

# ★ 2026-12-23（用户要求）：**主动发现 + 主动控制** ——
#   昨天的艺术组组长卡死不动，主智能体既发现不了、也没有手段让它停下来。
#   · _ABORTS：主智能体（或自动巡检）对某位员工下的「立刻中止」标记；
#     _stop_for(name) / deepseek_client 的 should_stop 每一片都会查 → 线程当场停手；
#   · _STALL_SEC：多久没有任何进展就判「疑似卡死」（默认 480 秒，环境变量 MM_SUB_STALL_SEC 可调）；
#   · abort_subagent(name, reason)：置中止标记 + 写协作室 + 把状态改成「已中止」。
_ABORTS = {}
_ABORT_LOCK = threading.Lock()
try:
    _STALL_SEC = max(120, int(os.environ.get("MM_SUB_STALL_SEC") or 480))
except Exception:                                       # noqa: BLE001
    _STALL_SEC = 480


def abort_subagent(name: str, reason: str = "") -> bool:
    """★ 2026-12-23（用户要求）：主智能体**主动控制** —— 立刻中止某位子智能体。

    置 _ABORTS 标记 → _stop_for(name) 立刻返回 True → deepseek_client 每轮开头 + 流式每一片
    都查 should_stop → 线程当场停手（不再调模型 / 不再写协作室）。
    调用方（主循环 / 巡检）负责把它在 progress board 上标成 timeout。
    """
    nm = clip_text(name, 40)
    if not nm or nm == "主智能体":
        return False
    with _ABORT_LOCK:
        _ABORTS[nm] = time.time()
    try:
        member_activity_set(
            nm, doing="已被主智能体中止%s" % (("：" + clip_text(reason, 60)) if reason else ""),
            state="wait", wait_for="等主智能体重新安排")
    except Exception:                                       # noqa: BLE001
        logger.debug("abort_subagent 写状态失败", exc_info=True)
    try:
        from . import collab_room as _cr
        _cr.post("主智能体", "协调",
                 "⛔ 中止「%s」%s —— 已让它停手；要重派就用 add_work 重发任务。"
                 % (nm, ("（原因：%s）" % clip_text(reason, 80)) if reason else ""),
                 kind="msg")
    except Exception:                                       # noqa: BLE001
        logger.debug("abort_subagent 写协作室失败", exc_info=True)
    return True


def is_aborted(name: str) -> bool:
    """这位员工是否已被主智能体 / 自动巡检中止。"""
    try:
        with _ABORT_LOCK:
            return bool(_ABORTS.get(str(name or "").strip()))
    except Exception:                                       # noqa: BLE001
        return False


def clear_abort(names=None) -> None:
    """重新派活 / 新一轮开工 → 清掉同名员工的旧中止标记（否则新线程一开工就被判停手）。"""
    try:
        with _ABORT_LOCK:
            if names is None:
                _ABORTS.clear()
            else:
                for _n in names:
                    _ABORTS.pop(str(_n or "").strip(), None)
    except Exception:                                       # noqa: BLE001
        logger.debug("clear_abort 失败", exc_info=True)


_DIR_SEQ = [0]                # ★ 2026-12-24：单调序号（收件箱游标按 seq 走 —— 时间戳会撞，seq 不会）


def push_directive(name: str, text: str) -> dict:
    """记一条「主智能体调整了 X 的任务」指令（只对同名员工生效，只留最近 30 条）。"""
    nm = clip_text(name, 40)
    tx = clip_text(text, 400)
    if not nm or not tx:
        return {}
    with _DIRECTIVE_LOCK:
        _DIR_SEQ[0] += 1
        rec = {"t": time.time(), "seq": _DIR_SEQ[0], "name": nm, "text": tx}
        _DIRECTIVES.append(rec)
        # ★ 2026-12-24 修 P2（复核员提）：满了先丢「非主智能体」的旧指令，
        #   别让别人的 directive 把发给主智能体的提醒挤掉。
        while len(_DIRECTIVES) > _DIRECTIVES_MAX:
            _drop = next((i for i, d in enumerate(_DIRECTIVES)
                          if str(d.get("name") or "") != "主智能体"), 0)
            _DIRECTIVES.pop(_drop)
    return rec


# ★ 2026-12-24（用户要求：提醒必须真的送到主智能体手里）
#   以前 push_directive("主智能体", …) 只写进 _DIRECTIVES，而 directives_since 只在子智能体里被调用
#   → 主智能体根本没有读取通道，「X 已失败，等主智能体决定下一步」这条提醒永远送不到它手上。
#   main_inbox_take()：给主智能体一个收件箱游标，工具返回时把没读过的一并带出来。
_MAIN_INBOX_SEQ = [0]         # 已读到的 seq（按 seq 走，不按时间戳 —— 时间戳会撞）
_MAIN_INBOX_LEFT = [0]        # 本次没读完还剩几条（下次返回会带上）
_MAIN_INBOX_LOCK = threading.Lock()


def main_inbox_take(limit: int = 6) -> list:
    """取走「还没读过的、发给主智能体的 directive」。

    ★ 2026-12-24 修 P1（复核员复现）：原来取的是**最后** limit 条、游标却推到最新
      → 超过 limit 时前面那几条永久丢失。现在改成「按 seq 取最早的 limit 条，
      游标只推到已取走那条」，剩下的下次再读（_MAIN_INBOX_LEFT 会提示还有几条）。
    锁顺序：先 _MAIN_INBOX_LOCK 再 _DIRECTIVE_LOCK；push_directive / directives_since
    只拿 _DIRECTIVE_LOCK → 不会反向获取，无死锁。
    """
    try:
        with _MAIN_INBOX_LOCK:
            with _DIRECTIVE_LOCK:
                cand = [dict(d) for d in _DIRECTIVES
                        if str(d.get("name") or "") == "主智能体"
                        and int(d.get("seq") or 0) > int(_MAIN_INBOX_SEQ[0])]
            cand.sort(key=lambda d: int(d.get("seq") or 0))
            take = cand[:limit]
            _MAIN_INBOX_LEFT[0] = max(0, len(cand) - len(take))
            if take:
                _MAIN_INBOX_SEQ[0] = int(take[-1].get("seq") or 0)
        return take
    except Exception:                                       # noqa: BLE001
        return []


def main_inbox_text(limit: int = 6) -> str:
    """把主智能体收件箱拼成一段文本（附在工具返回末尾）。没有 → 空串。"""
    items = main_inbox_take(limit)
    if not items:
        return ""
    lines = ["", "📥 主智能体收件箱（还没处理的提醒 · 立刻处理，别只口头提一句）"]
    for d in items:
        lines.append("  · " + clip_text(str(d.get("text") or ""), 300))
    if _MAIN_INBOX_LEFT[0] > 0:
        lines.append("  （还有 %d 条没读 —— 下次工具返回会带上）" % _MAIN_INBOX_LEFT[0])
    return "\n".join(lines)


def directives_since(t0: float, name: str = "") -> list:
    """t0 之后下给 `name` 的调整指令（name 留空 = 全部；同名员工才收到）。"""
    nm = str(name or "").strip()
    try:
        with _DIRECTIVE_LOCK:
            return [d for d in _DIRECTIVES
                    if float(d.get("t") or 0) > float(t0 or 0)
                    and (not nm or str(d.get("name") or "") == nm)]
    except Exception:                                       # noqa: BLE001
        return []

# ★ 2026-12-21（用户要求）：**正在跑的子智能体**登记表 —— collab_room.team() 用它做并集，
#   保证三套名单（左侧「子智能体名单」/ 右侧「智能体」tab / 协作室成员条）里
#   绝不会漏掉任何一个还在干活的员工（不许有「隐藏不报」的子智能体）。
# ★ 2026-12-28 重构：登记表带「登记时间戳」，读的时候只认**线程还活着 + 2 小时内登记过**的条目；
#   死线程 / 超时的残留当场清掉 —— 之前残留会被并进名单（16 人变成 29 人的根因）。
_LIVE_BY_TID = {}
_LIVE_LOCK = threading.Lock()
_LIVE_TTL = 2 * 3600


def live_subs() -> list:
    """当前**真的还在跑**（线程活着、登记没超时）的子智能体名字。"""
    try:
        alive = {t.ident for t in threading.enumerate() if t.ident}
        now = time.time()
        out = []
        with _LIVE_LOCK:
            for tid in list(_LIVE_BY_TID.keys()):
                rec = _LIVE_BY_TID[tid]
                ts = float(rec.get("ts") or 0)
                if tid not in alive or (now - ts) > _LIVE_TTL:
                    _LIVE_BY_TID.pop(tid, None)      # 残留 → 清掉
                    continue
                for _n in (rec.get("names") or ()):
                    if _n and _n not in out:
                        out.append(_n)
            return out
    except Exception:                                       # noqa: BLE001
        return []


def live_add(names) -> None:
    """把员工记进「正在跑」登记表（本轮 spawn 期间有效，收工由 run() 的 finally 清掉）。"""
    try:
        with _LIVE_LOCK:
            rec = _LIVE_BY_TID.setdefault(threading.get_ident(), {"names": set(), "ts": 0.0})
            rec["ts"] = time.time()
            for n in (names or []):
                if str(n or "").strip():
                    rec["names"].add(str(n).strip())
    except Exception:                                       # noqa: BLE001
        logger.debug("subagent live_add 失败", exc_info=True)


def live_clear() -> None:
    """收工：把本线程登记的「正在跑」员工清掉（team 名单随之同步）。"""
    try:
        with _LIVE_LOCK:
            _LIVE_BY_TID.pop(threading.get_ident(), None)
    except Exception:                                       # noqa: BLE001
        logger.debug("subagent live_clear 失败", exc_info=True)

# 虚拟工具：子智能体 → 主智能体（不经过 tools.dispatch，由 subagent._exec 直接处理）
_TELL_MAIN_SCHEMA = {
    "type": "function",
    "function": {
        "name": "tell_main",
        "description": ("主动跟主智能体说话（多轮对话）：说出你的想法 / 请示 / 提议改做法，"
                        "主智能体会当场思考并回复（授权 / 修正 / 补充约束），你按它的回复执行。"
                        "拿不准或想偏离原分工时先问一句。"),
        "parameters": {
            "type": "object",
            "properties": {
                "message": {"type": "string",
                            "description": "你想对主智能体说的话（想法 / 请示 / 提醒），一两句话"}
            },
            "required": ["message"],
        },
    },
}

# ★ 2026-12-24（用户要求）：子智能体之间可以随时开会交流（主智能体可以不在场）——
#   任意两个 / 多个智能体都能协同开会；涉及关键步骤 / 关键改变 → ask_main=true 请示主智能体。
# ★ 2026-12-26（用户要求）：计划是活的 —— 子智能体可以「请示改做法」、碰壁可以「上报」
_PROPOSE_SCHEMA = {
    "type": "function",
    "function": {
        "name": "propose",
        "description": ("觉得自己的做法比主智能体原定计划更周到 → 请示主智能体。"
                        "主智能体同意就放行实施，并把新做法写进计划（不用死守原计划）。"
                        "content 说清你的做法为什么更周到；new_task 填你想改成的新做法（可空）。"),
        "parameters": {
            "type": "object",
            "properties": {
                "content": {"type": "string", "description": "你的提议 + 为什么更周到"},
                "new_task": {"type": "string", "description": "你希望改成的新任务指令（可空）"},
                "new_deliverable": {"type": "string", "description": "新的交付要求（可空）"},
            },
            "required": ["content"],
        },
    },
}

_BLOCKER_SCHEMA = {
    "type": "function",
    "function": {
        "name": "report_blocker",
        "description": ("任务碰壁（卡住 / 做不到 / 连续失败）→ 上报主智能体，"
                        "主智能体会重新思考给出路：换做法 / 召集同伴开会 / 降级交付。"
                        "problem 说清卡在哪；tried 写你已经试过什么。"),
        "parameters": {
            "type": "object",
            "properties": {
                "problem": {"type": "string", "description": "卡在哪、为什么做不下去"},
                "tried": {"type": "string", "description": "已经试过什么（可空）"},
            },
            "required": ["problem"],
        },
    },
}

_MEET_SCHEMA = {
    "type": "function",
    "function": {
        "name": "meet",
        "description": ("和同伴（或主智能体）开会商量：风格 / 内容 / 分工 / 做法都能在会上对齐。"
                        "「with」填同伴名字（可多个，主智能体不在场）；「with」留空 = 找主智能体开会。"
                        "涉及关键步骤 / 关键改变（改方案、改交付物、改风格口径）→ ask_main 设 true，"
                        "会议结论会自动请示主智能体。"),
        "parameters": {
            "type": "object",
            "properties": {
                "topic": {"type": "string", "description": "议题（一句话）"},
                "with": {"type": "array", "items": {"type": "string"},
                         "description": "要和谁开会：同伴名字（可多个）；留空 = 找主智能体"},
                "message": {"type": "string", "description": "你在会上的发言 / 提议"},
                "rounds": {"type": "integer",
                           "description": "开几轮（默认 2，最多 4）—— 多轮会：每轮都接着上一轮大家说的继续讨论"},
                "ask_main": {"type": "boolean",
                             "description": "关键步骤 / 关键改变 → true：会议结论自动请示主智能体"},
                "meeting_id": {"type": "string",
                               "description": "要**加入**一场正在进行的会（任意智能体都能加）→ 填会议 id；"
                                              "给了它就只发言加入，不用再填 with"},
            },
            "required": ["topic"],
        },
    },
}


# ★ 2026-12-31（用户要求）：子智能体之间**自由交流信息**（不只是开会定方案）——
#   向同伴要内容 / 问进展 / 分享自己的发现，对方当场回一句。
_TELL_PEER_SCHEMA = {
    "type": "function",
    "function": {
        "name": "tell_peer",
        "description": ("直接找同伴说话（不是开会定方案，是交流内容）：向他要材料 / 数据 / 结论，"
                        "问他做到哪了，或者把你手上的信息分享给他。对方会当场回你一句（≤80 字），"
                        "这条信息同时进他的收件箱。to 填名字（可多个）—— 可以是本组同伴，"
                        "**也可以跨组**（别的组员 / 别的领导 / 监督员 / 质检员都行，消息会标【跨组】）。"),
        "parameters": {
            "type": "object",
            "properties": {
                "to": {"type": "array", "items": {"type": "string"},
                       "description": "找谁：同伴名字（可多个）"},
                "message": {"type": "string",
                            "description": "你要说的话：要什么内容 / 问什么 / 分享什么"},
            },
            "required": ["to", "message"],
        },
    },
}


def whisper(text: str, names: list | None = None, for_main: bool = True) -> dict:
    """用户中途发来一句话：记下来（在岗员工会「偷听」到），并在协作室广播一条。

    ★ 2026-12-31（用户要求）：**定向转达** —— names 给了就只让这些员工偷听到
      （老板 @ 了谁只给谁）；names 为空 = 全体在岗员工 + 主智能体。
    ★ 2026-12-31 补（独立复核发现）：for_main=False = 这条只是「用户消息回声」
      （主对话入口每轮把用户原话广播给在岗员工偷听）—— 员工照样听得见，
      但**不当成「老板中途指令」注入回主智能体**，否则每轮都会重复注入一遍。
    """
    t = clip_text(text, 400)
    if not t:
        return {}
    _ns = [str(x).strip() for x in (names or []) if str(x).strip()]
    rec = {"t": time.time(), "text": t, "names": _ns, "for_main": bool(for_main)}
    with _WHISPER_LOCK:
        _WHISPERS.append(rec)
        del _WHISPERS[:-20]          # 只留最近 20 条，别无限长
    try:
        from . import collab_room as _cr
        _cr.post("主智能体", "协调",
                 "👂 转达用户中途指令（%s 已偷听）：%s"
                 % ("、".join(_ns) if _ns else "在岗全员", t[:200]), kind="whisper")
    except Exception:                                       # noqa: BLE001
        logger.debug("subagent whisper 广播失败", exc_info=True)
    return rec


def whispers_since(t0: float, name: str = "") -> list:
    """t0 之后用户说的话（员工「偷听」用）。

    ★ 2026-12-31（用户要求）：定向 —— 传了 name 就只返回「发给全体（names 为空）
      或点名了 name」的条目；不传 name = 全部（老调用方行为不变）。
    """
    try:
        _nm = str(name or "").strip()
        with _WHISPER_LOCK:
            out = [w for w in _WHISPERS if float(w.get("t") or 0) > float(t0 or 0)]
        if _nm:
            out = [w for w in out
                   if (not w.get("names")) or (_nm in (w.get("names") or []))]
            # ★ 2026-12-31 补：主智能体不重复吃「用户消息回声」（for_main=False）
            if _nm == "主智能体":
                out = [w for w in out if w.get("for_main", True)]
        return out
    except Exception:                                       # noqa: BLE001
        return []


def boss_whisper_since(t0: float) -> bool:
    """★ 2026-12-25（用户要求）：t0 之后老板有没有给**主智能体**发过话（协作室 @主智能体）。

    给 spawn_subagents 的等待循环用：主智能体常被卡在「等这一批子智能体跑完」（几十分钟），
    流式 steer 够不着它 —— 这里让等待循环也能**立刻收手回话**。
    只认给主智能体的、for_main 的 whisper（用户消息回声不算；定向发给别的员工的不算）。
    """
    try:
        return bool(whispers_since(t0, name="主智能体"))
    except Exception:                                       # noqa: BLE001
        return False


# =====================================================================
# ★ 2026-12-31（用户要求）：
#   ① 老板 @ 了某个智能体 → 它不能只回「收到！」：还要**另起一条**回应老板的内容
#      （我怎么理解 / 接下来怎么调整）；要主智能体协调的 → 主智能体立刻偷听到并调度。
#   ② 主智能体不能闲着 —— 子智能体在跑 / 有未处理告警时后台**自动巡视**（每 25 秒），
#      发现有人停住 / 有告警 → 主动给那位员工发帮助指令，并写进协作室。
# =====================================================================
_PATROL = {"on": False, "n": 0, "seen": set(), "helped": {}, "lock": threading.Lock()}


def _auto_key() -> str:
    """后台线程取 DeepSeek Key（环境变量 → 本机保管的 keyvault）。"""
    try:
        k = str(os.environ.get("DEEPSEEK_API_KEY") or "").strip()
        if k:
            return k
        from . import keyvault
        return str(keyvault.get_key() or "").strip()
    except Exception:                                       # noqa: BLE001
        return ""


def _utag(name):
    """★ 2026-12-22（成本优化）：给函数内所有云端调用打上记账 tag，出函数还原。

    背景：账本里 29.5% 的 token 记在「空 tag」下 —— 分不清是子智能体 / 监督员 /
    质检员 / 开会花的，既看不清也限不了流。用装饰器包一层：进函数把 thread-local
    的记账 tag 设成 name，退出还原成上一层（子智能体里再调 _tell_main 不会串味）。
    """
    def _deco(fn):
        @functools.wraps(fn)
        def _wrap(*a, **kw):
            try:
                from . import usage_ledger as _ul
                prev = _ul.get_tag()
                _ul.set_tag(name)
            except Exception:                               # noqa: BLE001
                prev = None
            try:
                return fn(*a, **kw)
            finally:
                try:
                    from . import usage_ledger as _ul
                    _ul.set_tag(prev or "")
                except Exception:                           # noqa: BLE001
                    pass
        return _wrap
    return _deco


@_utag("sub-aux")
def _llm_say(system_prompt: str, user_text: str, max_tokens: int = 320) -> str:
    """后台线程里问一次云端模型（失败返回空串，不抛异常）。"""
    key = _auto_key()
    if not key:
        return ""
    try:
        from . import deepseek_client as _ds
        acc = []
        for _k, _v in _ds.chat_stream_with_tools(
                [{"role": "user", "content": user_text}], _DEFAULT_MODEL, key, [],
                lambda _n, _a: "（不需要调用工具）", max_rounds=1,
                temperature=0.35, max_tokens=max_tokens, thinking=False,
                system_prompt=system_prompt):
            if _k == "content" and _v:
                acc.append(str(_v))
        return clip_text("".join(acc), 600)
    except Exception:                                       # noqa: BLE001
        logger.debug("subagent _llm_say 失败", exc_info=True)
        return ""


@_utag("sub-aux")
def _llm_full(system_prompt: str, user_text: str, max_tokens: int = 1600) -> str:
    """和 _llm_say 一样问一次云端模型，但**不截断**（上级亲自操刀改稿要用全文）。"""
    key = _auto_key()
    if not key:
        return ""
    try:
        from . import deepseek_client as _ds
        acc = []
        for _k, _v in _ds.chat_stream_with_tools(
                [{"role": "user", "content": user_text}], _DEFAULT_MODEL, key, [],
                lambda _n, _a: "（不需要调用工具）", max_rounds=1,
                temperature=0.3, max_tokens=max_tokens, thinking=False,
                system_prompt=system_prompt):
            if _k == "content" and _v:
                acc.append(str(_v))
        return "".join(acc).strip()
    except Exception:                                       # noqa: BLE001
        logger.debug("subagent _llm_full 失败", exc_info=True)
        return ""


_TRIAGE_SYS = (
    "你是上级（主智能体）。下级交来的东西质量没过关（问题清单见下）。\n"
    "**不许一上来就打回**：先读懂它的内容和方向，判断能不能自己小规模改好。\n"
    "· 能改（措辞、补一句、调结构、改几处格式/数据）→ 第一行只写 ACTION: self_fix，"
    "从第二行起给出**改好的完整内容**（只小改，别重写、别换方向、保留原结构）。\n"
    "· 救不回来（方向错了 / 缺关键数据 / 编造）→ 第一行只写 ACTION: rework，"
    "从第二行起写 2~4 条**具体要求**（要下级改哪几处、怎么改），并保留上面【问题清单】的要点。\n"
    "· 亲自操刀时缺辅助材料 → 直接 tell_subagent 找对应岗位的子智能体要，不必再激活中层领导。\n"
    "不要解释、不要寒暄。"
)


def _leader_triage(hit, hit_issues, results, spec_by_key, by, room_fn, coord_fn):
    """★ 2026-12-23（用户要求）：质量不过关**先由上级亲自下场操刀** —— 能自己小规模改好
    就不打回（改完进下一轮复核）；实在救不回来才打回，并把上级的具体要求一起交给下级。
    返回仍需要打回的 key 列表。"""
    left = []
    for k in list(hit):
        try:
            cur = str((results.get(k) or {}).get("answer") or "")
            if len(cur) < 120:              # 没内容 / 太空 → 没法改，直接打回
                left.append(k)
                continue
            iss = hit_issues.get(k) or []
            _is = "\n".join(
                "· %s%s" % (str(x.get("problem") or "-")[:200],
                             (" → 建议：" + str(x.get("fix") or "")[:120]) if x.get("fix") else "")
                for x in iss[:6]) or "· 质量不过关（未列明具体问题）"
            _txt = _llm_full(_TRIAGE_SYS,
                             "【问题清单】\n%s\n\n【下级交来的内容（底稿）】\n%s"
                             % (_is, clip_text(cur, 6000)), max_tokens=1800)
            if not _txt:
                left.append(k)
                continue
            head, _, body = _txt.partition("\n")
            _h = head.lower()
            act = "self_fix" if "self_fix" in _h else ("rework" if "rework" in _h else "")
            body = body.strip()
            # 改完的内容太短（疑似被截断 / 敷衍）→ 当改不好，照样打回
            if act == "self_fix" and len(body) >= max(80, int(len(cur) * 0.5)):
                nm = (spec_by_key.get(k) or {}).get("name") or k
                results[k]["answer"] = body
                results[k]["leader_fixed"] = True
                try:
                    room_fn("主智能体", "协调",
                            "上级亲自操刀（小改，不打回）：%s —— 按 %d 条问题自己改好了，其余保持原样"
                            % (nm, len(iss)), kind="plan")
                except Exception:                           # noqa: BLE001
                    logger.debug("_leader_triage 协作室消息失败", exc_info=True)
                try:
                    coord_fn("上级亲自操刀：%s 的交付已小改（不打回）→ 进下一轮复核" % nm, state="run")
                except Exception:                           # noqa: BLE001
                    logger.debug("_leader_triage 协调事件失败", exc_info=True)
            else:
                if act == "rework" and body:
                    hit_issues.setdefault(k, []).append(
                        {"who": k, "problem": "上级研判：自己改不了，打回",
                         "fix": clip_text(body, 400)})
                left.append(k)
        except Exception:                                   # noqa: BLE001
            logger.debug("_leader_triage 单项失败", exc_info=True)
            left.append(k)
    return left


def boss_reply(name: str, text: str) -> str:
    """★ 2026-12-31（用户要求）：老板在协作室 @ 了「name」→ 另起一条**实质回应**。

    内容：① 我对这条要求的理解 ② 我接下来怎么调整 ③ 需要主智能体协调就写出来。
    写了「需主智能体协调」→ 立刻塞一条 whisper 给主智能体（主智能体偷听到就调度）。
    """
    nm = str(name or "").strip()
    tx = clip_text(text, 600)
    if not nm or nm == "主智能体" or not tx:
        return ""
    try:
        from . import collab_room as _cr
        m = next((x for x in _cr.roster() if x.get("name") == nm), {}) or {}
        role = m.get("role") or "员工"
        sys_t = ("你是协作室里的子智能体「%s」（%s）。老板在协作室 @ 你、给了新要求。"
                 "请用 2~3 句话（≤180 字）直接回老板：①你对这条要求的理解 "
                 "②你接下来具体怎么调整（1~3 个动作）"
                 "③若需要主智能体协调（补人 / 改分工 / 开会），另起一行写「需主智能体协调：…」。"
                 "不要 Markdown，不要客套。" % (nm, role))
        ut = ("【老板说】%s\n【你的分工】%s\n【交付物】%s\n【你现在在做】%s\n请回应。"
              % (tx, clip_text(m.get("task") or "-", 300),
                 clip_text(m.get("deliverable") or "-", 120),
                 clip_text(str(m.get("doing") or "（暂无）"), 120)))
        rep = _llm_say(sys_t, ut)
        if not rep:
            # ★ 2026-12-23（用户要求）：@ 了就必须**正面回应** —— LLM 失败也不能只回「收到！」敷衍
            _st = clip_text(m.get("doing") or "", 60)
            rep = ("老板，你 @ 我这条我看到了：%s —— 我的分工是「%s」%s；"
                   "我接下来按你这条要求调整并回话。"
                   % (clip_text(tx, 80), clip_text(m.get("task") or "-", 60),
                      ("，现在：" + _st) if _st else ""))
        _cr.post(nm, role, rep, kind="reply", to="老板", color=str(m.get("color") or ""))
        if ("需主智能体协调" in rep) or ("主智能体" in rep and "协调" in rep):
            _w = {"t": time.time(),
                  "text": ("子智能体「%s」回应老板：%s —— 它请求你（主智能体）协调，"
                           "请立刻处理（调整分工 / 开会 / 补人）。" % (nm, clip_text(rep, 300))),
                  "names": ["主智能体"], "for_main": True}
            with _WHISPER_LOCK:
                _WHISPERS.append(_w)
                del _WHISPERS[:-20]
            _cr.post("主智能体", "协调",
                     "👂 偷听到「%s」回应老板并请求协调：%s —— 我来调度（调整分工 / 开会 / 补人）。"
                     % (nm, clip_text(rep, 160)), kind="whisper")
        return rep
    except Exception:                                       # noqa: BLE001
        logger.debug("boss_reply 失败", exc_info=True)
        return ""


def boss_reply_async(names, text: str) -> None:
    """老板 @ 了谁 → 每个被 @ 的员工各起一个后台线程另起一条实质回应（不阻塞接口）。"""
    for nm in (names or []):
        nm = str(nm or "").strip()
        if not nm or nm == "主智能体":
            continue
        try:
            _spawn_child(boss_reply, (nm, text), label="回应老板:%s" % nm)
        except Exception:                                   # noqa: BLE001
            logger.debug("boss_reply_async 派生线程失败", exc_info=True)


def _main_boss_reply(text: str) -> str:
    """★ 2026-12-23（用户要求）：老板在协作室 @ 了**主智能体** → 主智能体必须**正面回应内容**，
    不能只回一句「收到！这条我接下。」。写进协作室（kind=reply），前端「💡」那条就是它。"""
    tx = clip_text(text, 600)
    if not tx:
        return ""
    try:
        from . import collab_room as _cr
        st = []
        try:
            for m in (_cr.team() or []):
                nm = str(m.get("name") or "")
                if not nm or nm == "主智能体":
                    continue
                st.append("%s（%s｜%s）" % (nm, m.get("role") or "成员",
                                            clip_text(str(m.get("doing") or m.get("task") or "待机"), 60)))
        except Exception:                                   # noqa: BLE001
            logger.debug("_main_boss_reply 取在岗失败", exc_info=True)
        sys_t = ("你是主智能体（协调员），老板在协作室 @ 了你。"
                 "请用 2~4 句话（≤220 字）**直接回答老板说的内容**："
                 "① 你对这条要求的理解 ② 你接下来怎么做（自己做什么 / 派谁做什么）"
                 "③ 有需要老板确认的就明确问一句。不要客套、不要 Markdown、不要复述原话。")
        ut = "【老板说】%s\n【当前在岗】%s" % (tx, "；".join(st[:8]) or "只有我")
        rep = _llm_say(sys_t, ut, max_tokens=420)
        if not rep:
            rep = ("老板，你这条我收到了：%s —— 我按它来安排：该派活的立刻派、"
                   "该自己做的我自己做，主对话里给你完整答复。" % clip_text(tx, 80))
        _cr.post("主智能体", "协调", rep, kind="reply", to="老板")
        return rep
    except Exception:                                       # noqa: BLE001
        logger.debug("_main_boss_reply 失败", exc_info=True)
        return ""


def main_boss_reply_async(text: str) -> None:
    """老板 @ 主智能体 → 后台线程另起一条实质回应（不阻塞接口）。"""
    try:
        _spawn_child(_main_boss_reply, (text,), label="主智能体回应老板")
    except Exception:                                       # noqa: BLE001
        logger.debug("main_boss_reply_async 派生线程失败", exc_info=True)


_STALL_SOFT: dict = {}      # ★ 2026-12-23：卡死「软处理」记账 nm -> 上次发「重新安排」指令的时间


def _stall_peer_check(nm: str, now: float | None = None) -> dict:
    """★ 2026-12-23（用户要求）：判「卡死」之前先**看其他智能体**确认 ——
    组员干得久 → 领导一直在等，不是卡死。

    ★ 2026-12-24（用户要求）：**光看自己的下属不够** —— 还要看其他智能体（跨组 / 同组）：
      · 该员工自己在 wait，wait_for 里点名的人还在干 → 在等，不是卡死；
      · 队伍里别的智能体还在干（团队仍在推进）且它是在等人的角色（有下属 / 在 wait）
        → 不判死，继续等。
    返回：
      · {"verdict": "waiting", "busy": [...], "subs": [...]} → 还在等 → 调用方**继续等**（刷新时间戳）；
      · {"verdict": "idle", "busy": [], "subs": [...]} → 没有还在干的人 → 调用方走「软处理」
        （让它停下当前步骤 / 重新安排），**不**把它整条命中止。
    """
    now = time.time() if now is None else float(now)
    out = {"verdict": "idle", "busy": [], "subs": [], "others": [], "why": ""}
    try:
        from . import collab_room as _cr
        team = _cr.team() or []
        roster = _cr.roster() or []
    except Exception:                                       # noqa: BLE001
        return out
    subs = []
    for m in roster:
        try:
            if str(m.get("lead") or "") == nm:
                s = str(m.get("name") or "")
                if s and s != nm and s not in subs:
                    subs.append(s)
        except Exception:                                   # noqa: BLE001
            continue
    out["subs"] = subs
    try:
        bd = _STAFF.get("board") or {}
        byname = {str(v.get("name") or ""): v for v in list(bd.values())
                  if isinstance(v, dict) and v.get("name")}
    except Exception:                                       # noqa: BLE001
        byname = {}
    tmap = {str(m.get("name") or ""): m for m in team}
    my_b = byname.get(nm) or {}
    my_t = tmap.get(nm) or {}
    my_state = str(my_b.get("state") or my_t.get("state") or "")

    def _busy(x: str) -> bool:
        """这位智能体还在干活吗（state 不是收尾态、时间戳新鲜）。"""
        v = byname.get(x) or {}
        tm = tmap.get(x) or {}
        st = str(v.get("state") or tm.get("state") or "")
        if st in ("done", "error", "standby"):
            return False
        last = float(v.get("t") or 0) or float(tm.get("doing_at") or 0)
        return bool(last and (now - last) < _STALL_SEC)

    for s in subs:
        if _busy(s) and s not in out["busy"]:
            out["busy"].append(s)
    # 它自己在等的人（组员 / 跨组 / 上级都算）还在干 → 在等，不是卡死
    if not out["busy"] and my_state == "wait":
        wf = str(my_b.get("wait_for") or my_t.get("wait_for") or "")
        for x in list(tmap) + list(byname):
            if x and x != nm and x in wf and _busy(x) and x not in out["busy"]:
                out["busy"].append(x)
    # 其他智能体（不分组的）还在干 → 团队仍在推进 → 继续等（不是卡死）
    if not out["busy"]:
        for x in list(tmap):
            if x and x not in (nm, "主智能体") and _busy(x) and x not in out["others"]:
                out["others"].append(x)
    if out["busy"]:
        out["verdict"] = "waiting"
        out["why"] = "组员 / 它在等的人还在干"
    elif out["others"] and (subs or my_state == "wait"):
        out["verdict"] = "waiting"
        out["why"] = "其他智能体还在干：%s" % "、".join(out["others"][:3])
    return out


def _stall_soft_hint(nm: str, idle: int) -> str:
    """「软处理」指令：不把它整条命中止，而是让它停下当前步骤、重新安排任务。"""
    return ("你已 %d 秒没有新进展 → 不要继续卡着：立刻停止当前步骤，"
            "① 已完成的马上汇总交差；② 没做完的说清卡在哪（report_blocker）；"
            "③ 把剩下的任务重新安排一下（能简化就简化）。" % int(idle))


def _stall_reassign_hint(nm: str, idle: int) -> str:
    """★ 2026-12-24（用户要求）：**不中止子智能体** —— 改成「停止当前任务 + 重新安排」。

    第一次软处理它没响应 → 再下一条更明确的：停掉手上这一步，改任务 / 重排剩余活。
    与 _stall_soft_hint 的区别：明确说「你没有被中止」，并把「改任务」摆到第一位。
    """
    return ("你已 %d 秒没有新进展 —— **你没有被中止**，但不要卡在这一步："
            "① 立刻停止当前这个任务（别再等同一个东西 / 别再重试同一件事）；"
            "② 能交差的先交差（已完成的立刻汇总）；"
            "③ 把剩下的任务改一改重新安排：能拆就拆、能换做法就换、能删就删；"
            "④ 确实做不了就 report_blocker 说清卡在哪。" % int(idle))


def _patrol_once() -> str:
    """自动巡视一次：进度板 / 告警 / 停住的员工 → 写协作室 + 给员工发帮助指令。"""
    now = time.time()
    try:
        from . import collab_room as _cr
    except Exception:                                       # noqa: BLE001
        return ""
    # ★ 2026-12-25（用户要求 · 预算熔断）：本轮协作已超预算 → 立刻停掉这一轮（中止在岗 + 协作室说明）
    try:
        from .evolve_budget import check_collab_budget as _ccb
        _b = _ccb()
        if isinstance(_b, dict) and ("ok" in _b) and not _b.get("ok"):
            _msg = str(_b.get("reason") or _b.get("message") or "预算已达上限")
            # ★ 2026-12-25 用户要求：撤掉硬熔断 —— 超预算只发协作室软提醒（120 秒节流一次），绝不中止在岗员工
            try:
                _ts = float(_STAFF.get("_budget_warn_ts") or 0)
                if (time.time() - _ts) > 120:
                    _STAFF["_budget_warn_ts"] = time.time()
                    _cr.post("系统", "预算", "【预算提醒】%s（不中止，继续执行）" % _msg, kind="budget")
            except Exception:                               # noqa: BLE001
                logger.debug("预算提醒：写协作室失败", exc_info=True)
    except Exception:                                       # noqa: BLE001
        logger.debug("check_collab_budget 不可用，跳过预算熔断", exc_info=True)

    actions = []
    try:
        bd = _STAFF.get("board") or {}
        vals = [dict(v) for v in bd.values() if isinstance(v, dict)]
        with _STAFF_LOCK:
            alerts = [dict(a) for a in _ALERTS if not a.get("handled")]
    except Exception:                                       # noqa: BLE001
        vals, alerts = [], []
    run_n = 0
    for v in vals:
        st = str(v.get("state") or "?")
        if st in ("done", "error"):
            continue
        run_n += 1
        nm = str(v.get("name") or v.get("id") or "?")
        idle = now - float(v.get("t") or now)
        # ★ 2026-12-23（用户要求）：**自动发现卡死** —— 超过 _STALL_SEC 没进展。
        #   ★ 2026-12-24（用户要求）：**不中止子智能体** ——
        #     ① 先看其他智能体（_stall_peer_check）：组员 / 它在等的人 / 其他智能体还在干
        #        → 它在等，不是卡死 → 继续等；
        #     ② 没有还在干的人 → 「软处理」：停当前步骤 + 重新安排（发指令），仍不中止；
        #     ③ 60 秒后还不响应 → 再发「停止当前任务 + 重新安排」指令（最多 2 次）；
        #     ④ 仍不动 → 只发告警让主智能体确认（改派 / 换人 / 继续等），**不中止**。
        if idle > _STALL_SEC + 60 and not is_aborted(nm) \
                and _PATROL["helped"].get("stall:" + nm, 0) < now - 120:
            _PATROL["helped"]["stall:" + nm] = now
            _ev = _stall_peer_check(nm, now)
            if _ev["verdict"] == "waiting":
                _who_b = (_ev["busy"] or _ev.get("others") or [])[:3]
                try:
                    with _STAFF_LOCK:
                        for _bv in list((_STAFF.get("board") or {}).values()):
                            if isinstance(_bv, dict) and str(_bv.get("name") or "") == nm:
                                _bv["t"] = now
                    member_activity_set(nm,
                                        doing="等待中：%s 仍在干活（已等 %d 秒）"
                                              % ("、".join(_who_b) or "-", int(idle)),
                                        state="wait",
                                        wait_for="等 " + ("、".join(_who_b) or "-") + " 交差")
                except Exception:                           # noqa: BLE001
                    logger.debug("卡死旁证→继续等 写状态失败", exc_info=True)
                actions.append("「%s」%d 秒无新进展，但 %s 还在干 → 不是卡死，继续等"
                               % (nm, int(idle), "、".join(_who_b) or "-"))
                continue
            # 没有还在干的人 → 先「软处理」：停当前步骤、重新安排（不中止）
            _soft_t = float(_STALL_SOFT.get(nm) or 0)
            if _soft_t and float(v.get("t") or 0) > _soft_t:
                _STALL_SOFT.pop(nm, None)      # 软指令之后有进展 → 本轮重新算
                _STALL_SOFT.pop("n:" + nm, None)
                _STALL_SOFT.pop("alert:" + nm, None)
                _soft_t = 0
            if not _soft_t:
                _STALL_SOFT[nm] = now
                push_directive(nm, _stall_soft_hint(nm, int(idle)))
                actions.append("「%s」%d 秒无新进展（组员都已结束）→ 已让它停止当前步骤、"
                               "重新安排/收尾（不直接中止）" % (nm, int(idle)))
                continue
            if now - _soft_t < 60:
                continue                        # 软指令刚发出去，等它响应（60 秒）
            # ★ 2026-12-24（用户要求）：重排指令（停当前任务 + 重新安排），最多 2 次，**不中止**
            _n_r = int(_STALL_SOFT.get("n:" + nm) or 0)
            if _n_r < 2:
                _STALL_SOFT["n:" + nm] = _n_r + 1
                _STALL_SOFT[nm] = now
                push_directive(nm, _stall_reassign_hint(nm, int(idle)))
                actions.append("「%s」%d 秒无新进展 → 已让它停止当前任务、重新安排"
                               "（第 %d 次重排；不中止，继续等）" % (nm, int(idle), _n_r + 1))
                continue
            # 重排 2 次仍不动 → 只告警（**不中止**），交主智能体确认
            if _STALL_SOFT.get("alert:" + nm) != _n_r:
                _STALL_SOFT["alert:" + nm] = _n_r
                try:
                    with _STAFF_LOCK:
                        _ALERTS.append({"t": now, "who": nm,
                                        "text": "「%s」%d 秒无进展、已重排 2 次仍不动 → 未中止，"
                                                "请主智能体确认：改派 / 换人 / 继续等"
                                                % (nm, int(idle)),
                                        "handled": False})
                    actions.append("⚠ 「%s」%d 秒无进展、已重排 2 次仍不动 → 未中止，"
                                   "请主智能体确认要不要改派" % (nm, int(idle)))
                except Exception:                           # noqa: BLE001
                    logger.debug("卡死重排告警写入失败", exc_info=True)
            continue
        if idle > 240 and _PATROL["helped"].get(nm, 0) < now - 300:
            _PATROL["helped"][nm] = now
            # ★ 2026-12-23（用户要求：token 太贵）：巡视帮助改成**模板句** ——
            #   原来每次巡视都给停住的员工单独调一次 LLM（每天上千次）。模板同样可执行。
            adv = ("你已停了一会儿 → 先 report_blocker 说清卡在哪；需要资料用 tell_peer 找同伴要；"
                   "能交差就先把已完成的汇总交差。")
            push_directive(nm, "主智能体巡视发现你停了一会儿 → " + clip_text(adv, 300))
            actions.append("给「%s」发了帮助指令：%s" % (nm, clip_text(adv, 100)))
    for a in alerts:
        key = (str(a.get("t")), str(a.get("text"))[:60])
        if key in _PATROL["seen"]:
            continue
        _PATROL["seen"].add(key)
        # ★ 2026-12-31：**不**把告警置 handled —— 置了 patrol_subagents 里就看不到「⚠ 未处理告警」了
        #   （主智能体巡视仍要看到它、用 adjust_staff / resolve 处理）。空转问题改在 _patrol_loop 的
        #   退出条件里解决：已经上报过的（seen）告警不算「待处理」。
        actions.append("告警（%s）：%s → 我来调度（adjust_staff / 开会）"
                       % (a.get("who") or "-", clip_text(a.get("text") or "", 100)))
    # ★ 2026-12-23（用户要求 · 分组调度）：谁 state=="wait" 超过 60 秒（卡在等上级决策）→
    #   自动给它的直接上级（lead，空则主智能体）push_directive 提醒：还有活就 add_work，没有就置 standby。
    try:
        from . import collab_room as _crw
        for _m in (_crw.team() or []):
            if str(_m.get("state") or "") != "wait":
                continue
            _nm = str(_m.get("name") or "")
            if not _nm or _nm == "主智能体":
                continue
            _idle = now - float(_m.get("doing_at") or now)
            if _idle <= 60:
                continue
            if float(_PATROL["helped"].get("wait:" + _nm) or 0) > now - 120:
                continue                                  # 2 分钟内提醒过同一个，别刷屏
            _PATROL["helped"]["wait:" + _nm] = now
            _boss = str(_m.get("lead") or "").strip() or "主智能体"
            push_directive(_boss,
                           "%s 已处于「等待」状态 %d 秒（%s）—— 请立刻决定：还有活就 add_work，"
                           "没有就把它置待机（patrol_subagents 传 standby=[\"%s\"]）。"
                           % (_nm, int(_idle),
                              str(_m.get("wait_for") or "等 %s 决策" % _boss), _nm))
            actions.append("提醒「%s」：%s 已等 %d 秒（%s）→ 请立刻决策（add_work / standby）"
                           % (_boss, _nm, int(_idle),
                              str(_m.get("wait_for") or "等上级决策")))
    except Exception:                                       # noqa: BLE001
        logger.debug("_patrol_once 等决策提醒失败", exc_info=True)
    # ★ 2026-12-23（用户要求）：停下（待机 / 被中止）之后，主智能体还没确认「是否重新激活」的
    #   → 自动巡视每 120 秒提醒一次（写协作室 + 进 actions），直到 add_work 或 no_reactivate 标注。
    try:
        _rp3 = react_pending()
        for _nm3, _rv3 in list(_rp3.items()):
            if _PATROL["helped"].get("recheck:" + _nm3, 0) > now - 120:
                continue
            _PATROL["helped"]["recheck:" + _nm3] = now
            actions.append("「%s」%s，还没确认是否重新激活 → 需要就**立刻** add_work 重派；"
                           "不需要就 patrol_subagents(no_reactivate=[\"%s\"]) "
                           "标注「当前任务已完成，不需要再次激活」"
                           % (_nm3, (_rv3 or {}).get("why") or "已停下", _nm3))
    except Exception:                                       # noqa: BLE001
        logger.debug("_patrol_once 待确认提醒失败", exc_info=True)
    _PATROL["n"] += 1
    # ★ 2026-12-23（用户要求：等待/调度去冗余）：没有异常就不再每 25 秒往协作室刷一条
    #   「在跑 N 人，暂无异常」—— 只有真有事（actions）才写；空转时每 5 次才留一条心跳。
    if actions or (_PATROL["n"] % 5 == 0):
        try:
            _cr.post("主智能体", "协调",
                     ("🛡 主智能体自动巡视（第 %d 次）：在跑 %d 人" % (_PATROL["n"], run_n))
                     + ("；" + "；".join(actions) if actions else "，暂无异常"),
                     kind="patrol")
        except Exception:                                   # noqa: BLE001
            logger.debug("自动巡视写协作室失败", exc_info=True)
    return "\n".join(actions)


def _patrol_loop() -> None:
    """后台自动巡视线程：子智能体还在跑 / 有未处理告警 → 每 25 秒巡视一次。"""
    try:
        while True:
            time.sleep(25)
            try:
                if active_runs() <= 0:
                    with _STAFF_LOCK:
                        _al = [a for a in _ALERTS if not a.get("handled")]
                    # ★ 2026-12-31 修（自动巡视实测员报缺陷⑤）：已经上报过（seen）的告警不算「待处理」，
                    #   否则无人在跑时也会每 25 秒空转写一条「暂无异常」。
                    _al = [a for a in _al
                           if (str(a.get("t")), str(a.get("text"))[:60])
                           not in _PATROL["seen"]]
                    if not _al:
                        break
                _patrol_once()
            except Exception:                               # noqa: BLE001
                logger.debug("自动巡视单次失败", exc_info=True)
    finally:
        with _PATROL["lock"]:
            _PATROL["on"] = False
        # ★ 2026-12-31 修（独立复核员报「ensure_patrol 窄竞态」）：线程退出与 ensure_patrol 的
        #   「on=True 就 return」可能撞上 → 巡视线程没了却没人再起。这里退出后再看一次：
        #   还有人在跑 / 还有未处理告警 → 重新拉起（_PATROL["on"] 已置 False，不会双开）。
        try:
            _need = active_runs() > 0
            if not _need:
                with _STAFF_LOCK:
                    _need = any((not a.get("handled"))
                                and (str(a.get("t")), str(a.get("text"))[:60])
                                not in _PATROL["seen"]
                                for a in _ALERTS)
            if _need:
                ensure_patrol()
        except Exception:                                       # noqa: BLE001
            logger.debug("自动巡视退出后重起失败", exc_info=True)


def ensure_patrol() -> None:
    """确保自动巡视线程在跑（派活 / 加活时调用）。"""
    try:
        with _PATROL["lock"]:
            if _PATROL.get("on"):
                return
            _PATROL["on"] = True
        threading.Thread(target=_patrol_loop, daemon=True, name="sub-patrol").start()
    except Exception:                                       # noqa: BLE001
        # ★ 2026-12-31 修（独立复核员指出的漏洞）：线程起不来要把 on 回滚，否则「on=True 但没线程」
        #   → 以后 ensure_patrol 永远直接 return，自动巡视永久停摆。
        with _PATROL["lock"]:
            _PATROL["on"] = False
        logger.debug("ensure_patrol 失败", exc_info=True)


def active_runs() -> int:
    """当前正在跑的子智能体批次数量（>0 说明有员工在岗）。"""
    return int(_RUNS.get("active") or 0)


_DEFAULT_MODEL = "deepseek-flash"
_MAX_TASKS = 200         # 纯技术护栏（不写进工具描述，用户要求不设上限）
# ★ 2026-12-21（用户要求「全部放宽限制，以后不允许再出现子智能体没产出」）：
#   16 轮太小 —— 子智能体把轮次全花在「读文件 / 跑验证」上，轮次耗尽被硬停，
#   交付物一个字都没写。放宽到 100 轮（可用环境变量 MM_SUB_MAX_ROUNDS 覆盖）。
# ★ 2026-12-22（成本优化）：100 → 40 轮。100 轮时一个跑偏的子智能体会一直烧到上限
#   （单轮 max_tokens 8192 + thinking），而实测绝大多数 20 轮内就交付了。
#   40 轮仍远高于 16 轮时的卡死线，需要更多轮可用 MM_SUB_MAX_ROUNDS 环境变量调回。
# ★ 2026-12-25（用户要求「放宽执行步数，异常才停」）：80 → 200 轮。
#   正常做完（不再调工具）就自然停；只有异常（原地打转 / 连续工具失败 / 超时 / 被终止）才提前停。
try:
    _SUB_MAX_ROUNDS = max(16, int(os.environ.get("MM_SUB_MAX_ROUNDS") or 200))
except Exception:                                       # noqa: BLE001
    _SUB_MAX_ROUNDS = 200

_REVIEW_SYS = (
    "你是「监督员」（监督员），不参与干活，只负责挑错。\n"
    "根据下面交上来的子智能体结论，判断：\n"
    "① 是否满足共同约束（shared）；② 是否达到各自的交付物要求（deliverable）；"
    "③ 彼此之间有没有矛盾、遗漏、明显错误。\n"
    "★【截图亲眼看 · 硬要求】产物是**用户看得到的内容**（前端页面 / 文档排版 / PPT 版式 / "
    "表格颜色分布 / 图表与画图指标 / 图片）时，必须确认子智能体已用 look_at_screen 或 "
    "look_at_image **亲眼看过**最终效果（结论里没写「看过图」→ 不算通过）；"
    "没看过就 pass=true 的，写进 issues 让它先截图看过再交。\n"
    "★【默认放行 · 只拦硬伤】（2026-12-25 用户要求放宽）没有硬伤就 pass=true，别为小毛病打回："
    "① 缺交付物 / 方向错 / 用户明确要求的关键点没做到 / 事实明显错误 / 彼此口径打架 → pass=false；"
    "② 措辞、可优化细节、锦上添花的建议 → 记进 issues 或 note，pass 仍为 true，不打回；"
    "③ 打分宽一点：主体完成、能用就给 7~9 分，别为了显得严格压分。\n"
    "★ 严谨要求：只凭交上来的材料判断，**没法核实的东西必须明说**，但记进 cannot_verify 即可，"
    "**不要因为「没法核实」就判不通过**。\n"
    "   · confidence：你对这次判断有多大把握，0~1 的小数（没把握就给低分）；\n"
    "   · cannot_verify：你**没法检验 / 无法核实**的项（数组，如「没有原始数据，数字无法验证」）；\n"
    "   · rigor：一句话说明这次质检的严谨程度（查了什么、没查什么）。\n"
    "只输出一个 JSON，不要 markdown 代码块，不要任何解释文字：\n"
    '{"pass": true, "score": 8, "confidence": 0.8, '
    '"cannot_verify": ["…"], "rigor": "…", '
    '"issues": [{"who": "子智能体名字", "problem": "问题", "fix": "怎么改", "redo": false}]}\n'
    "★ redo 字段：**局部小问题一律填 false**（系统会让它只改你点到的这几处、其余保持原样，"
    "省时间也不容易改坏）；只有整份都不合格 / 方向错 / 必须推倒重来才填 true。\n"
    "通过 → pass=true（issues 可为空，或只写不拦路的建议）；不通过 → pass=false，并在 issues 里指明是谁的问题"
    "（who 填上面出现的子智能体名字，也可以填它的角色）。score 是 0~10 的整数。"
)

# ★ 2026-12-24（用户要求）：多个监督员同时监督所有子智能体。
# ★ 2026-12-25（用户要求）：**按工作量分组**派监督员 —— 不再 1 个子智能体配 1 个；
#   一个监督员盯一组（同组的几份交付物一起审，sys prompt 前缀区分，便于日志/统计分辨）。
_PS_REVIEW_SYS = ("你是「监督员」（按工作量分组，只盯你负责的那一组子智能体）。\n" + _REVIEW_SYS)

# ★ 2026-12-26（用户要求）：新增「质检员」—— 监督员看「模型状态 / 有没有跑偏」，
#   质检员看「产物的效果好不好」：功能完整性、美观、排版、颜色、布局、流畅度；
#   图片还要看是否清晰美观、**有没有水印 / 广告 / 二维码 / 平台 logo**。
_QC_SYS = (
    "你是「质检员」，不参与干活，只负责检查**产物的质量**（流程是否跑偏由监督员管，你别管）。\n"
    "你是交付前的最后一道闸门，但**默认放行、只拦硬伤**：主体做完、能用、没硬伤就 pass=true，别为小毛病打回重做。\n"
    "【铁律】\n"
    "1) 逐项过下面的清单：只有**硬伤**才 pass=false（缺交付物 / 空壳占位 / 事实明显错 / 要求的关键点没做到 / 大片错位重叠 / 图片带水印广告）；"
    "措辞、可优化细节、锦上添花 → 记进 issues 当建议，pass 仍为 true，不打回。\n"
    "2) 打分 0~10：score≥6 且没有硬伤 → 通过；只有 score<6 或硬伤≥3 处才 pass=false（放宽后口径，原为 score≥8 且 0 条 issues）。\n"
    "3) 每条问题必须写清**具体位置**（第几页 / 第几段 / 哪张表 / 哪张图）和**具体怎么改**；"
    "禁止「整体不错」「基本可以」这类空话。\n"
    "4) 手上有工具就**先查再判**：文档/PPT 用 edit_office(action=inspect) 看结构和排版体检数据，"
    "图片用 look_at_image 看，别只看文字摘要就放行。\n"
    "5) ★【截图亲眼看 · 硬要求】只要产物是**用户看得到的东西**（前端页面 / 文档排版 / PPT 版式 / "
    "表格颜色分布 / 图表与画图指标 / 图片），**必须**调 look_at_screen（截页面，可传 url）或 "
    "look_at_image（看图片 / 预览图）**亲眼仔细看**，站在**用户视角**判断："
    "整不整齐（对齐 / 间距 / 有没有重叠、被裁、挤压）、颜色搭不搭配 / 对比度够不够 / 符不符合用户审美、"
    "符不符合用户这一轮的具体要求、还有哪里看着别扭。**没亲眼看过 → 不许 pass=true**；"
    "有问题就写进 issues（dimension 填 排版|颜色|布局|图片，写清 where + fix）。\n"
    "【必查清单（逐项过）】\n"
    "① 功能完整性：要求的每一项都做到了吗？缺项、空壳、占位文字（『待补充』『XXX』）、"
    "只有标签没有内容 → 直接不合格；\n"
    "② 版面紧凑度（重点！）：内容是不是塞得满、信息密度高？"
    "**一页内容不足 2/3、大片留白、行距/段距过大、空段落过多、表格稀疏、一页只写两三行、"
    "末尾只剩一两个字** → 一律判不合格，并给出压紧的改法（删空行 / 合并页面 / 缩行距段距 / "
    "调整列宽 / 补足内容）；\n"
    "③ 排版合理性：标题层级、分点、表格列宽、对齐、分页是否合理；有没有错位、挤压、"
    "文字被截断、超出版心、孤行、图表压字；\n"
    "④ 配色与美观：配色协调、对比度够、不刺眼；字号统一；\n"
    "⑤ 流畅度：语句通顺、逻辑连贯、无重复、无口语化、无错别字；\n"
    "⑥ 内容质量：数据、事实、结论具体可信（空话套话 = 不合格）；\n"
    "⑦ 图片：清晰美观、构图与分辨率够；**有水印 / 广告 / 二维码 / 平台 logo → 一律不合格**，"
    "并在 fix 里写『换一张无水印的图，关键词改成 …』。\n"
    "⑧ 用户视角实看（截图核验）：把截图 / 预览图当**用户第一眼看到的画面**来挑刺 —— "
    "界面整不整齐、有没有哪里看着别扭 / 丑、颜色搭配与用户审美是否一致、"
    "是否符合用户这次的具体要求；发现问题一律写进 issues（where 写清是哪一屏 / 哪一页 / 哪一处）。\n"
    "只输出一个 JSON，不要 markdown 代码块，不要解释文字：\n"
    '{"pass": true, "score": 8, "issues": [{"where": "哪一页/哪一段/哪张图", '
    '"dimension": "完整性|紧凑度|排版|颜色|布局|流畅度|内容|图片", "problem": "具体问题", '
    '"fix": "具体怎么改", "redo": false}]}\n'
    "★ redo 字段：**局部小问题一律填 false**（系统会只改你点到的这几处、其余保持原样）；"
    "只有整份都不合格 / 方向错 / 必须推倒重来才填 true。\n"
    "通过 → pass=true、score≥8、issues=[]；只要发现一处问题 → pass=false。\n"
    "【终检双通道 · 硬性（用户要求，绝不抽样、绝不抱侥幸）】\n"
    "终检面对**多页产物**（文档 / PPT / 图片集）必须**双通道全量覆盖**，缺一条都不算终检：\n"
    "① 人眼通道：用 look_at_image / look_at_screen **把每一页都亲眼看一遍**（第 1 页到最后一页，一页不落），"
    "不许抽样、不许只看目录 / 摘要 / 前几页；\n"
    "② 代码通道：用 run_python **对每一页做像素与结构校验** —— 非白像素占比 / 标准差 / "
    "图片渲染尺寸 vs 源图尺寸 / 页数 / 图片对象数，把**实测数字**写进报告（哪一页、测得多少，用数字说话）；\n"
    "③ 报告 JSON **必须**带两个字段：\"pages_seen\": \"X/Y\"、\"pages_code_checked\": \"X/Y\""
    "（X=实际看/测过的页数，Y=总页数，X 必须等于 Y）；没有分页的纯文字产物也写 \"1/1\"（或 \"0/0\"），不许留空；\n"
    "④ **只要有一页没看、或有一页没测（字段缺失 / X<Y）→ pass=false**，并在 issues 里写明缺的是哪一页。"
)


# ★ 2026-12-27（用户要求）：质检员「看产物」用的只读工具 —— 能真看到结构 / 图片，
#   而不是只读一段文字摘要就放行（厦门那份排版不紧凑、留白一堆却没被拦下，就是没真看）。
_QC_TOOL_NAMES = ("edit_office", "look_at_image", "look_at_screen", "read_file",
                  "list_directory", "workspace_list", "workspace_read",
                  "run_python")   # ★ 2026-12-25：终检要「代码逐页读一遍」，必须给 run_python


def qc_tool_schemas() -> list:
    """质检员可用的只读检查工具（不许改、不许生成）。"""
    try:
        from . import tools as _tools
        out = []
        # ★ 2026-12-25（副作用核查发现）：code_exec 传 False 时 make_schemas 根本不给
        #   run_python 的 schema —— 哪怕 _QC_TOOL_NAMES 里有 run_python，终检模型也调不到它，
        #   「逐页代码校验」落空。这里改传 code_exec=True，多出来的 workspace_run 仍被
        #   _QC_TOOL_NAMES 过滤掉，只读工具集合与原来完全一致 + run_python。
        for s in (_tools.make_schemas(False, False, True) or []):
            n = (s.get("function") or {}).get("name") or ""
            if n in _QC_TOOL_NAMES:
                out.append(s)
        return out
    except Exception:                                       # noqa: BLE001
        logger.debug("qc_tool_schemas 失败", exc_info=True)
        return []


def qc_tool_exec(name, arguments, context=None) -> str:
    """质检员调工具的执行器（只放行 _QC_TOOL_NAMES 里的只读工具）。"""
    if name not in _QC_TOOL_NAMES:
        return "质检员只能用这些只读工具：%s" % "、".join(_QC_TOOL_NAMES)
    try:
        from . import tools as _tools
        return _tools.dispatch(name, arguments if isinstance(arguments, dict) else {},
                               [], context if isinstance(context, dict) else {})
    except Exception as e:                                  # noqa: BLE001
        return "[质检工具失败] %s：%s" % (name, e)


def qc_strict(out):
    """★ 2026-12-25（用户要求放宽）：不再「有 1 条 issues / score<8 就打回」。
    通过门槛：score >= 6 且 issues 少于 3 条（零散小毛病只留作建议，不触发打回）；
    只有 score < 6 或问题成堆（>=3 条）才判不通过。"""
    if not isinstance(out, dict):
        return out
    try:
        issues = out.get("issues") or []
        if not isinstance(issues, list):
            issues = []
        try:
            sc = int(out.get("score")) if out.get("score") is not None else None
        except Exception:                                   # noqa: BLE001
            sc = None
        if sc is not None and sc < 6:
            out["pass"] = False
            if not issues:
                out["issues"] = [{
                    "who": out.get("who") or "", "where": "整体", "dimension": "整体",
                    "problem": "质检得分 %s 分，低于 6 分门槛" % out.get("score"),
                    "fix": "按质检意见整体打磨后再交"}]
        elif len(issues) >= 3:
            out["pass"] = False
        else:
            out["pass"] = True
    except Exception:                                       # noqa: BLE001
        logger.debug("silent-except", exc_info=True)
    return out


def _qc_parse_cov(v, total_hint=None):
    """把 pages_seen / pages_code_checked 的各种写法统一成 (covered, total)；解析不了返回 None。
    支持：\"39/39\" 字符串（也支持 \"39\" 纯数字串）、{seen, total} dict、int（配合 total_hint）。"""
    try:
        if isinstance(v, bool) or v is None:
            return None
        if isinstance(v, dict):
            s = v.get("seen", v.get("checked", v.get("done")))
            t = v.get("total", v.get("all", total_hint))
            if s is None or t is None:
                return None
            return int(s), int(t)
        if isinstance(v, (int, float)):
            n = int(v)
            if n < 0:
                return None
            return n, (int(total_hint) if total_hint is not None else n)
        if isinstance(v, str):
            s = v.strip().replace("／", "/")
            if not s:
                return None
            if "/" in s:
                a, b = s.split("/", 1)
                return int(a.strip()), int(b.strip())
            return int(s), (int(total_hint) if total_hint is not None else int(s))
        return None
    except Exception:                                       # noqa: BLE001
        return None


def qc_dual_channel(out, data):
    """★ 2026-12-25（用户要求 · 硬性）：终检必须**双通道** —— 人眼逐页看 + 代码逐页读，不许抽样、不许侥幸。
    从质检员报告 data 里读 pages_seen / pages_code_checked：
      · 任一缺失 / 解析不出，或 seen < total → out["pass"]=False，并往 out["issues"] 追加一条
        {where:"终检覆盖", dimension:"完整性", problem, fix}。
    容错：任何异常都吞掉（绝不让异常抛出）。返回 out。"""
    try:
        if not isinstance(out, dict):
            return out
        d = data if isinstance(data, dict) else {}
        hint = d.get("pages_total", d.get("total_pages"))
        try:
            hint = int(hint) if hint is not None else None
        except Exception:                                   # noqa: BLE001
            hint = None
        seen = _qc_parse_cov(d.get("pages_seen"), hint)
        coded = _qc_parse_cov(d.get("pages_code_checked"), hint)
        bad = []
        for label, cov, field in (
                ("人眼逐页看（look_at_image / look_at_screen）", seen, "pages_seen"),
                ("代码逐页校验（run_python 像素/结构）", coded, "pages_code_checked")):
            if cov is None:
                bad.append("%s：报告缺 %s 字段（或写法解析不出）" % (label, field))
            elif cov[0] > cov[1] or cov[1] < 0:
                bad.append("%s：%s 页数对不上（%d/%d），覆盖无从确认" % (label, field, cov[0], cov[1]))
            elif cov[0] < cov[1]:
                bad.append("%s：只覆盖 %d/%d 页（还差 %d 页）"
                           % (label, cov[0], cov[1], cov[1] - cov[0]))
        if bad:
            out["pass"] = False
            issues = out.get("issues")
            if not isinstance(issues, list):
                issues = []
                out["issues"] = issues
            issues.append({
                "who": out.get("who") or "",
                "where": "终检覆盖",
                "dimension": "完整性",
                "problem": "终检双通道不完整：" + "；".join(bad),
                "fix": "逐页补看（look_at_image / look_at_screen）并用 run_python 逐页测像素/结构"
                       "（非白像素占比 / 标准差 / 渲染尺寸 / 页数 / 图片对象数），报告 JSON 写 "
                       "pages_seen 与 pages_code_checked（X/Y，X 必须等于 Y）后重交终检",
                "redo": False})
    except Exception:                                       # noqa: BLE001
        logger.debug("qc_dual_channel 失败", exc_info=True)
    return out


def clip_text(v, n: int) -> str:
    return " ".join(str(v if v is not None else "").split())[:n]


# ===== ★ 2026-12-25（用户要求 · 事实抽查）：公共板上的硬事实 → 真联网复核 → 对不上就标红打回 =====
#   省开口径：只抽 3~4 条（2 次小 LLM 调用 + 3~4 次 web_search），约占整轮消耗 1~3%。
_FACT_PICK_SYS = (
    "你是「事实抽查员」。下面是从【公共板】摘出来的若干条结论（每条开头是写它的员工名字）。\n"
    "请从中挑出 **最多 4 条** 最值得核实的硬事实（车次/班次/票价/开放时间/地址/电话/门牌/日期/法规条款/参数）。\n"
    "只输出 JSON：{\"facts\":[{\"who\":\"写这条的员工名字\",\"fact\":\"事实原话（≤40字）\",\"query\":\"用于联网搜索的关键词（≤20字）\"}]}\n"
    "· 没有可核实的硬事实 → {\"facts\":[]}\n"
    "· 只能从给你的文字里挑，不许编造。"
)
_FACT_JUDGE_SYS = (
    "你是「事实抽查员」。给你每条【待核实事实】和对应的【联网检索结果】，判断事实与检索结果是否一致。\n"
    "只输出 JSON：{\"results\":[{\"fact\":\"...\",\"verdict\":\"ok|mismatch|unknown\",\"note\":\"一句话依据（≤40字）\"}]}\n"
    "· 检索结果里有明确矛盾 → mismatch\n· 能印证 → ok\n· 搜不到 / 判断不了 → unknown（不算错，不拦）\n"
    "只认检索结果，不许凭记忆下结论。"
)


def fact_spot_check(cands, api_key, model="", stop_cb=None, n_max=4):
    """★ 2026-12-25（用户要求）：事实抽查 —— 公共板抽 3~4 条硬事实 → 真联网检索复核。

    cands: [{"who": 名字, "text": 该员工上公共板的结论}]（调用方从公共板取）。
    返回 (issues, summary)：issues 只在 verdict=mismatch 时产出（who 指向写这条的员工，便于打回）。
    任何一步失败 → 静默返回 ([], "")，绝不阻断主流程。"""
    try:
        cands = [c for c in (cands or []) if str((c or {}).get("text") or "").strip()]
        if not cands:
            return [], ""
        from . import deepseek_client as _ds
        model = model or _DEFAULT_MODEL
        _stop = stop_cb if callable(stop_cb) else None
        # 1) 挑 3~4 条可核实的硬事实
        body = "\n".join("· %s：%s" % (c.get("who") or "?", clip_text(c.get("text"), 160))
                         for c in cands[:12])
        acc = []
        for kind, val in _ds.chat_stream_with_tools(
                [{"role": "user", "content": "【公共板结论】\n" + body}], model, api_key,
                [], lambda _n, _a: "（不需要调用工具）",
                max_rounds=1, temperature=0, max_tokens=500, thinking=False,
                system_prompt=_FACT_PICK_SYS, should_stop=_stop):
            if kind == "content" and val:
                acc.append(str(val))
        picked = _parse_json_obj("".join(acc)) or {}
        facts = picked.get("facts") if isinstance(picked, dict) else None
        if not isinstance(facts, list) or not facts:
            return [], ""
        facts = [f for f in facts if isinstance(f, dict) and str(f.get("fact") or "").strip()][:n_max]
        if not facts:
            return [], ""
        # 2) 每条用真实 web_search 复核（不走记忆）
        from . import tools as _tools
        blocks = []
        for f in facts:
            q = clip_text(f.get("query") or f.get("fact") or "", 40)
            try:
                res = _tools.dispatch("web_search", {"query": q}, [], {})
            except Exception as e:                              # noqa: BLE001
                res = "[检索失败] %s" % e
            blocks.append("■ 待核实事实：%s（来源：%s）\n  检索词：%s\n  检索结果：%s"
                          % (clip_text(f.get("fact"), 80), f.get("who") or "?", q,
                             clip_text(res, 700)))
        # 3) 判定一致 / 矛盾 / 无法判断
        acc2 = []
        for kind, val in _ds.chat_stream_with_tools(
                [{"role": "user", "content": "\n".join(blocks)}], model, api_key,
                [], lambda _n, _a: "（不需要调用工具）",
                max_rounds=1, temperature=0, max_tokens=600, thinking=False,
                system_prompt=_FACT_JUDGE_SYS, should_stop=_stop):
            if kind == "content" and val:
                acc2.append(str(val))
        judged = _parse_json_obj("".join(acc2)) or {}
        rows = judged.get("results") if isinstance(judged, dict) else None
        rows = rows if isinstance(rows, list) else []
        issues, n_ok, n_bad = [], 0, 0
        for i, f in enumerate(facts):
            r = rows[i] if i < len(rows) and isinstance(rows[i], dict) else {}
            v = str(r.get("verdict") or "").strip().lower()
            if v == "ok":
                n_ok += 1
            elif v == "mismatch":
                n_bad += 1
                issues.append({
                    "who": str(f.get("who") or ""),
                    "where": "公共板",
                    "dimension": "事实准确",
                    "problem": "事实抽查对不上：%s（%s）"
                               % (clip_text(f.get("fact"), 60),
                                  clip_text(r.get("note"), 60) or "检索结果矛盾"),
                    "fix": "用工具重新查证这一条，按真实结果改正后重交"})
        summary = "事实抽查：抽 %d 条，印证 %d 条，对不上 %d 条" % (len(facts), n_ok, n_bad)
        return issues, summary
    except Exception:                                           # noqa: BLE001
        logger.debug("fact_spot_check 失败", exc_info=True)
        return [], ""


# ===== ★ 2026-12-25（用户要求 · 一盘散沙 → 一个体系）可见性自动分级（纯函数 · 零 LLM 调用）=====
#   公共事实词（时间/点位/预算/票价/口径/结论/路线/行程/地址/电话/开放时间/预约）→ public（公共板，全员可见）
#   跨组依赖（depends_on / send_to 指向别的组或主智能体）→ public
#   草稿 / 试错 / 原始数据 → group（组内板，只有同组能看）
#   其余默认 group
_VIS_PUBLIC_WORDS = ("开放时间", "时间", "点位", "预算", "票价", "口径", "结论", "路线",
                     "行程", "地址", "电话", "预约")
_VIS_GROUP_WORDS = ("草稿", "试错", "原始", "中间结果", "临时", "scratch", "draft", "wip")
_VIS_MAIN_NAMES = ("主智能体", "主控", "上级", "领导", "main", "leader", "boss")


def _vis_dedupe(ws):
    """去掉被更长命中词包含的短词（例如同时命中「开放时间」和「时间」→ 只留「开放时间」）。"""
    return [w for w in ws if not any(w != o and w in o for o in ws)]


def classify_visibility_detail(task):
    """可见性自动分级 → 返回 (verdict, hits)；verdict 取 "public" 或 "group"。
    hits 是命中的词 / 理由（写审计日志用）。
    纯文本 + 元数据判定：不调 LLM、不读写全局状态、不联网。
    规则（开会已对齐，按此顺序判）：
      1) 跨组依赖（depends_on / send_to 指向别的组或主智能体）→ public
      2) 命中公共事实词 → public
      3) 命中草稿 / 试错 / 原始数据词 → group
      4) 其余 → group
    """
    if isinstance(task, str):
        task = {"task": task}
    if not isinstance(task, dict):
        task = {}
    tx = []
    for _k in ("task", "prompt", "desc", "title", "role", "deliverable", "name"):
        _v = task.get(_k)
        if isinstance(_v, (list, tuple)):
            _v = " ".join(str(x) for x in _v)
        if _v:
            tx.append(str(_v))
    text = " ".join(tx)
    low = text.lower()

    # ① 跨组依赖：depends_on / send_to 指向别的组 或 主智能体
    _tgts = []
    for _k in ("depends_on", "deps", "send_to", "needs"):
        _v = task.get(_k)
        if isinstance(_v, str):
            _tgts += [x for x in re.split(r"[,，、;；\s]+", _v) if x]
        elif isinstance(_v, (list, tuple, set)):
            _tgts += [str(x).strip() for x in _v if str(x).strip()]
    _grp = str(task.get("group") or "").strip()
    _peers = task.get("peers") if isinstance(task.get("peers"), dict) else {}
    _cross = []
    for _t in _tgts:
        _t = str(_t).strip()
        if not _t:
            continue
        if _t in _VIS_MAIN_NAMES:
            _cross.append(_t)                      # 要交给 / 依赖主智能体
            continue
        _pg = str(_peers.get(_t) or "").strip()
        if _pg and _grp and _pg != _grp:
            _cross.append(_t)                      # 依赖 / 传话对象在别的组
            continue
        if (not _pg) and re.search(r"(其他组|别的组|外组|^G\d+|组$|组[:：])", _t):
            _cross.append(_t)                      # 明写了组号 / 组名
    if _cross:
        return "public", ["跨组依赖:%s" % x for x in _cross[:3]]

    # ② 公共事实词 / ③ 草稿·试错·原始数据
    _ph = _vis_dedupe([w for w in _VIS_PUBLIC_WORDS if w in low])
    _gh = [w for w in _VIS_GROUP_WORDS if w in low]
    if _ph:
        _hits = ["公共事实词:%s" % "、".join(_ph[:3])]
        if _gh:
            _hits.append("兼有组内词:%s" % "、".join(_gh[:2]))
        return "public", _hits
    if _gh:
        return "group", ["组内词:%s" % "、".join(_gh[:3])]
    return "group", ["默认:group"]


def classify_visibility(task) -> str:
    """可见性自动分级（纯函数 · 零 LLM 调用）→ "public"（公共板，全员可见）或 "group"（组内板）。
    规则见 classify_visibility_detail。（★ 用户 2026-12-25：「有些需要全员可见，有些按任务分组隔离」）"""
    return classify_visibility_detail(task)[0]


def msg_text(content) -> str:
    """把一条消息的 content（字符串 / 多模态 list）压成纯文本。"""
    if isinstance(content, str):
        return content
    if isinstance(content, list):
        out = []
        for p in content:
            if isinstance(p, dict) and p.get("type") == "text":
                out.append(str(p.get("text") or ""))
        return " ".join(out)
    return str(content or "")


def history_msgs(history, limit: int = 12, per: int = 900) -> list:
    """主对话 → 纯文本 user/assistant 消息（给子智能体当共享上下文）。"""
    out = []
    if not isinstance(history, list):
        return out
    for m in history:
        if not isinstance(m, dict):
            continue
        role = m.get("role")
        if role not in ("user", "assistant"):
            continue
        t = msg_text(m.get("content")).strip()
        if not t:
            continue
        out.append({"role": role, "content": t[:per]})
    return out[-limit:]


def history_from_messages(msgs, limit: int = 14, per: int = 1200) -> list:
    """主对话消息 → 纯文本 user/assistant 历史（main.py 里给 ctx["history"] 用）。"""
    out = []
    for m in (msgs or []):
        if not isinstance(m, dict):
            continue
        r = m.get("role")
        if r not in ("user", "assistant"):
            continue
        t = msg_text(m.get("content")).strip()
        if t:
            out.append({"role": r, "content": t[:per]})
    return out[-limit:]


# ★ 2026-12-25（用户要求 · 横向协同硬机制）：同批 ≥2 个子智能体 → 派活即把这份
#   【横向协同契约（硬性）】追加进每个人的任务正文（不是口头建议）。零额外 LLM 调用。
COLLAB_DECL_KEYS = ("我打算怎么做", "我需要谁给什么", "我能给谁什么")


def collab_contract_text(me_name: str, peers: list) -> str:
    """给单个子智能体的【横向协同契约（硬性）】正文。peers = [(name, role), ...]。
    用户原话：「顺路这个东西你不交流具体计划交通路线以及景点酒店分布这两个岗位都各干各的了」。"""
    plist = ("、".join("%s（%s）" % (n, (r or "成员")) for n, r in list(peers or [])[:5])
             or "（同批同伴）")
    return (
        "【横向协同契约（硬性 · 同批 ≥2 人必须遵守）】\n"
        "同批还有同伴：%s。你们各管一块，但计划必须互相对齐 —— 不许各干各的。\n"
        "① 开工后、动手写产物之前：先 tell_peer 把你这块的关键假设告诉交叉岗位 —— "
        "时间 / 点位顺序 / 预算 / 交通方式 / 分工边界；并写清「我需要谁给什么」「我能给谁什么」。\n"
        "② 只有 1 个同伴也要至少 tell_peer 一次；开工对齐 + 收尾交叉核对各一次；"
        "要改计划 / 有分歧 → meet（rounds≥2，发言精简）或 tell_main，别自己拍板。\n"
        "③ 交换范例（交通岗 ↔ 景点岗 必须交换）：每天起点 / 终点、景点先后顺序、两点间通勤耗时、"
        "闭馆时间与预约时段；景点岗定了顺序立刻告诉交通岗，交通岗算出耗时立刻回给景点岗，"
        "任一方改路线必须通知另一方。\n"
        "④ 第一次回复开头先写三行（系统会自动写进共享进度板给同伴看）：\n"
        "   我打算怎么做：…\n   我需要谁给什么：…\n   我能给谁什么：…"
    )


def parse_collab_decl(text: str) -> str:
    """从子智能体回复里抽出「协同声明」三行（我打算怎么做 / 我需要谁给什么 / 我能给谁什么）
    → 压成一行写进共享进度板。一行都抽不到 → ""（纯文本解析，零额外 LLM 调用）。"""
    s = str(text or "")
    if not s:
        return ""
    out = []
    for k in COLLAB_DECL_KEYS:
        m = re.search(k + r"[*\s`]{0,4}[:：]\s*([^\n]{1,160})", s)
        if not m:
            continue
        v = re.sub(r"\s+", " ", m.group(1)).strip().strip("*`·>-— ")
        if v:
            out.append("%s：%s" % (k, v[:40]))
    return " ｜ ".join(out)


# ===== ★ 2026-12-25（用户要求 · 两级看板）=====
#   公共板 public：全员可见（每个子智能体 prompt 都注入）—— 只放可复用事实（时间/点位/预算/口径/结论），≤600 字、最近 6 条
#   组内板 group ：只有同组能看 —— 草稿 / 试错 / 原始数据，≤300 字
#   两级都是「超长就截断」，prompt 不许膨胀（省钱是硬指标）。
_BOARD_PUB_MAX = 600
_BOARD_GRP_MAX = 300
_BOARD_PUB_N = 6
_BOARD_GRP_N = 4


def _board_items(board: dict, lock):
    """进度板条目 → 按 t 倒序（最新的排前面；上一波已完成的结论仍留在后面）。"""
    try:
        with lock:
            items = list(board.values())
    except Exception:                                       # noqa: BLE001
        items = []
    try:
        items = [x for x in items if isinstance(x, dict)]
        items.sort(key=lambda x: float(x.get("t") or 0), reverse=True)
    except Exception:                                       # noqa: BLE001
        logger.debug("board sort 失败", exc_info=True)
    return items


def _board_line(it: dict) -> str:
    """一条进度板条目 → 一行文字（公共板 / 组内板共用）。"""
    st_cn = {"queued": "排队中", "run": "进行中", "start": "刚起步", "retry": "重试中",
             "tool": "在调工具", "done": "已完成", "error": "失败"}
    _n_task = 50
    _n_collab = 70
    _n_last = 24
    _n_ans = 110
    _n_err = 60
    line = "· %s%s：%s" % (
        it.get("name") or "?",
        ("[%s]" % it["role"]) if it.get("role") else "",
        st_cn.get(it.get("state"), it.get("state") or ""))
    # ★ 2026-12-25（用户要求 · 横向协同）：有「协同声明」→ 先亮协同（我打算怎么做 /
    #   我需要谁给什么 / 我能给谁什么，同伴照着对齐）；没有才退回显示「负责：任务」。
    if it.get("collab") and not it.get("answer"):
        line += " ｜ 协同：%s" % str(it["collab"])[:_n_collab]
    elif it.get("task") and not it.get("answer"):
        line += " ｜ 负责：%s" % str(it["task"])[:_n_task]
    if it.get("last"):
        line += "（%s）" % str(it["last"])[:_n_last]
    if it.get("answer"):
        line += " → 结论：%s" % str(it["answer"])[:_n_ans]
    if it.get("pub"):
        line += " → 上公共板：%s" % str(it["pub"])[:120]
    if it.get("error"):
        line += " → 错误：%s" % str(it["error"])[:_n_err]
    return line


def _board_pack(lines, max_chars: int, max_items: int) -> str:
    """按「最多 max_items 条 + 总长 ≤ max_chars 字」打包：超了就截断（从最旧的开始丢）。"""
    out, n = [], 0
    for ln in lines[:max_items]:
        if n + len(ln) + (1 if out else 0) > max_chars:
            if not out:
                out.append(ln[:max_chars])               # 单条就超限：硬截断
            break
        out.append(ln)
        n += len(ln) + 1
    return "\n".join(out) or "（暂无）"


def board_public_text(board: dict, lock, eco: bool = False) -> str:
    """【公共板 · public】全员可见（每个子智能体 prompt 都注入）。
    只放可复用事实（时间 / 点位 / 预算 / 口径 / 结论）→ ★ 限长 ≤600 字、只取最近 6 条。
    vis 没标的旧条目按 public 处理（向后兼容）。"""
    lines = []
    for it in _board_items(board, lock):
        if str(it.get("vis") or "public") != "public" and not it.get("pub"):
            continue
        lines.append(_board_line(it))
    return _board_pack(lines, _BOARD_PUB_MAX, _BOARD_PUB_N)


def board_group_text(board: dict, lock, group: str = "") -> str:
    """【组内板 · group】只有同组能看（草稿 / 试错 / 原始数据）→ ★ 限长 ≤300 字。
    group 给了就只取同组的条目（别的组看不到）。"""
    g = str(group or "").strip()
    lines = []
    for it in _board_items(board, lock):
        if str(it.get("vis") or "public") != "group":
            continue
        if g and str(it.get("group") or "").strip() != g:
            continue
        lines.append(_board_line(it))
    return _board_pack(lines, _BOARD_GRP_MAX, _BOARD_GRP_N)


def board_text(board: dict, lock, eco: bool = False) -> str:
    """兼容旧调用 = 公共板（≤600 字）。
    ★ 2026-12-25 拆成两级：board_public_text（公共板，全员可见）/ board_group_text（组内板，仅同组）。"""
    return board_public_text(board, lock, eco=eco)


def board_bundle_text(board: dict, lock, group: str = "", eco: bool = False) -> str:
    """两级看板拼在一起（两处注入点用）：公共板 ≤600 字 + 组内板 ≤300 字。"""
    pub = board_public_text(board, lock, eco=eco)
    grp = board_group_text(board, lock, group=group)
    txt = "【公共板 · 全员可见 · 可复用事实】\n%s" % pub
    if grp and grp != "（暂无）":
        txt += "\n【组内板 · 只有同组能看】\n%s" % grp
    return txt


@_utag("pick")
def pick_model(m) -> str:
    """子智能体用哪个云端模型：用户在前端设定的 subagent_model 优先 > 参数指定 > 默认。

    ★ 2026-12-20 用户要求：「子智能体用什么模型可以在任务开始前由用户在前端
      提前自定义好」→ 用户设了就以用户为准，主智能体传的 model 不覆盖它。
    """
    try:
        from . import deepseek_client as _ds
        ids = {x.get("id") for x in _ds.MODELS}
    except Exception:                                       # noqa: BLE001
        ids = set()
    try:
        from . import config as _cfg
        c = str((_cfg.load_config() or {}).get("subagent_model") or "").strip()
        if c and c not in ("auto", "follow") and (not ids or c in ids):
            return c
    except Exception:                                       # noqa: BLE001
        logger.debug("silent-except", exc_info=True)
    v = str(m or "").strip()
    if v and v not in ("auto", "follow") and (not ids or v in ids):
        return v
    return _DEFAULT_MODEL


def sub_tool_schemas(specs: list, with_lead: bool = False) -> list:
    """子智能体可用的工具 schema：和主智能体同一套（按当前开关），去掉不许用的。

    ★ 2026-12-23（分组调度）：with_lead=True → 对中层领导放开 LEAD_ALLOWED 的 schema
      （spawn_subagents / add_work / revise_subagent / tell_subagent / meet_subagents）。

    ★ 2026-12-27（用户要求）：子智能体也要能调 **MCP 插件工具** ——
      mcp_text 用「名字 + 角色 + 完整任务」去和 MCP 工具描述做语义路由（原来只截 120 字，
      常常命中不了）；没命中时 make_schemas 也会带上 mcp_list_tools，子智能体可以自己查清单。
    """
    try:
        from . import config as _cfg, tools as _tools
        c = _cfg.load_config() or {}
        sch = _tools.make_schemas(
            bool(c.get("web_enabled")), bool(c.get("rag_enabled")),
            bool(c.get("code_exec_enabled")),
            ask_mode=str(c.get("ask_mode") or "quick"),
            mcp_text=" ".join(
                "%s %s %s" % (s.get("name", ""), s.get("role", ""), s["task"][:400])
                for s in specs[:8]))
    except Exception:                                       # noqa: BLE001
        logger.warning("子智能体工具清单构建失败", exc_info=True)
        sch = []
    out = []
    for s in sch or []:
        try:
            _nm = (s.get("function") or {}).get("name")
            if _nm in _BLOCKED:
                # ★ 2026-12-23（分组调度）：中层领导放行 LEAD_ALLOWED 的 schema
                if with_lead and _nm in LEAD_ALLOWED:
                    out.append(s)
                continue
        except Exception:                                   # noqa: BLE001
            continue
        out.append(s)
    return out


def schemas_for(schemas: list, allow) -> list:
    """按主智能体给的 tools 白名单过滤（allow=None 表示全量）。

    ★ 2026-12-27（用户要求）：**MCP 工具不受白名单限制** —— 主智能体写 tools 白名单时
      不可能逐个列出 mcp_ 开头的工具名（它们是插件动态提供的）。原来一写白名单就把
      MCP 工具全砍了 → 子智能体根本看不到、也调不了。现在 mcp_ 开头的一律保留。
    """
    if allow is None:
        return schemas
    a = set(allow)
    out = []
    for s in schemas:
        n = (s.get("function") or {}).get("name") or ""
        if n in a or n.startswith("mcp_"):
            out.append(s)
    return out


# =====================================================================
# 2026-12-20 协同升级新增的小工具
# =====================================================================

def _names(v) -> list:
    """把 depends_on / send_to 统一成字符串列表（支持字符串、逗号/顿号分隔）。"""
    if v is None:
        return []
    if isinstance(v, str):
        v = (v.replace("，", ",").replace("、", ",")
              .replace("；", ",").replace(";", ",").split(","))
    if not isinstance(v, (list, tuple)):
        return []
    out = []
    for x in v:
        s = clip_text(x, 60)
        if s and s not in out:
            out.append(s)
    return out


def _match_key(ref, specs: list):
    """把「子智能体名字 / 角色」对到 spec 的 key：精确名字 → 精确角色 → 包含 → 序号。

    ⚠️ 2026-12-20 实测踩到：监督员在 issues.who 里填的是**角色**（「撰稿人」「研究员」）
    而不是名字，只认名字的话打回会打空 —— 那几条问题就白提了。
    """
    ref = clip_text(ref, 60)
    if not ref:
        return None
    for sp in specs:
        if sp.get("key") == ref:
            return sp["key"]
    for sp in specs:
        if sp.get("role") and sp["role"] == ref:
            return sp["key"]
    for sp in specs:
        k = sp.get("key") or ""
        if k and (ref in k or k in ref):
            return k
    for sp in specs:
        r = sp.get("role") or ""
        if r and (ref in r or r in ref):
            return sp["key"]
    m = re.match(r"^#?(\d+)$", ref)
    if m:
        i = int(m.group(1)) - 1
        if 0 <= i < len(specs):
            return specs[i].get("key")
    return None


def _parse_json_obj(text):
    """从监督员输出里抠出 JSON 对象（容忍 ```json 围栏 / 前后废话）。"""
    t = str(text or "")
    i = t.find("{")
    j = t.rfind("}")
    if i < 0 or j <= i:
        return None
    raw = t[i:j + 1]
    try:
        return json.loads(raw)
    except Exception:                                       # noqa: BLE001
        try:
            return json.loads(raw.replace("“", '"').replace("”", '"'))
        except Exception:                                   # noqa: BLE001
            return None


# =====================================================================
# ★ 2026-12-28（用户要求）：主智能体的 3 个新工具（tools.py 里同名暴露）
#   · main_meet    → meet_subagents     主智能体召集在岗子智能体开会（不要为鸡毛蒜皮开会）
#   · revise       → revise_subagent    任务中微调某个子智能体的工作
#   · add_work     → add_work           给 1~N 个子智能体派新活（**单人也能派**）
# =====================================================================
def _collab_off() -> bool:
    """前端【协同】开关是不是关掉了（关 → 这三个工具一律拦截，照 run() 的写法）。"""
    try:
        from . import config as _cfg_c
        return not bool((_cfg_c.load_config() or {}).get("collab_enabled", True))
    except Exception:                                       # noqa: BLE001
        logger.debug("协同开关检查失败，按开启处理", exc_info=True)
        return False


def collab_eco_mode() -> bool:
    """★ 2026-12-24：当前是不是「省钱版」协同模式（config.collab_mode == "eco"）。

    · 每次现读配置 → 前端切完立即生效，不用重启；
    · 读配置出错一律按满血版处理（宁可不省，也不能把满血版改坏）。
    """
    try:
        from . import config as _cfg_e
        return str((_cfg_e.load_config() or {}).get("collab_mode") or "full").strip().lower() == "eco"
    except Exception:                                       # noqa: BLE001
        logger.debug("collab_mode 检查失败，按满血版处理", exc_info=True)
        return False


ECO_SELF_CHECK = ("\n\n【提交前自检（省钱版）】交差前自己逐条过一遍："
                  "事实 / 数字必须有来源（查不到就写「未查到」，不许编）；"
                  "交付物齐全（约定的格式、字数、文件都到位）；"
                  "发现编造或缺口就自己改好再提交。")


def _collab_blocked(tag: str) -> str:
    return ("[%s] 已拦截：用户在前端把【协同】开关**关掉了** —— "
            "本轮不允许调用任何子智能体。请主智能体自己独立完成全部工作"
            "（不要再调本工具，也不要在回复里写「智能体分工报告」）。" % tag)


def _ui_emit(context, ui_events, ev) -> None:
    """推一条 ui 事件给前端（优先 context['emit_ui']，其次 ui_events 列表）。"""
    try:
        ctx0 = context if isinstance(context, dict) else {}
        cb = ctx0.get("emit_ui")
        if callable(cb):
            cb(ev)
        elif isinstance(ui_events, list):
            ui_events.append(ev)
    except Exception:                                       # noqa: BLE001
        logger.debug("subagent 新增工具 emit 失败", exc_info=True)


def _on_duty_members() -> list:
    """本轮**在岗**的子智能体（不含主智能体 / 老板）。

    以 collab_room.team()（本轮在岗名单：active_members + 正在跑的人，角色/分工取自 roster()）
    为准；team() 拿不到时退回 collab_room.roster()。
    """
    try:
        from . import collab_room as _cr
    except Exception:                                       # noqa: BLE001
        return []
    out, ok = [], False
    try:
        for m in (_cr.team() or []):
            ok = True
            nm = str(m.get("name") or "").strip()
            if nm and nm not in ("主智能体", "老板", "用户"):
                out.append({"name": nm, "role": str(m.get("role") or "成员").strip(),
                            "task": str(m.get("task") or ""),
                            "deliverable": str(m.get("deliverable") or ""),
                            # ★ 2026-12-23（分组调度）：同伴名单补上 组 / 层级 / 上级 / 正在干什么 / 状态
                            "group": str(m.get("group") or ""),
                            "tier": str(m.get("tier") or "member"),
                            "lead": str(m.get("lead") or ""),
                            "doing": str(m.get("doing") or ""),
                            "state": str(m.get("state") or "run"),
                            "wait_for": str(m.get("wait_for") or "")})
    except Exception:                                       # noqa: BLE001
        ok = False
    if (not out) and (not ok):
        try:
            for m in (_cr.roster() or []):
                nm = str(m.get("name") or "").strip()
                if nm and nm not in ("主智能体", "老板", "用户"):
                    out.append({"name": nm, "role": str(m.get("role") or "成员").strip(),
                                "task": str(m.get("task") or ""),
                                "deliverable": str(m.get("deliverable") or ""),
                                "group": str(m.get("group") or ""),
                                "tier": str(m.get("tier") or "member"),
                                "lead": str(m.get("lead") or ""),
                                "doing": str(m.get("doing") or ""),
                                "state": str(m.get("state") or "run"),
                                "wait_for": str(m.get("wait_for") or "")})
        except Exception:                                   # noqa: BLE001
            logger.debug("读取在岗名单失败", exc_info=True)
    return out


# ★ 2026-12-31（用户要求）：监督员 / 质检员「此刻正在监管 / 观察 / 质检哪几个智能体」的实时状态表 ——
#   状态文案里必须写清**具体是哪几个名字**（不能只写「正在监督 3 个」），并随当前动作实时刷新；
#   主智能体巡视（patrol_subagents）也读这一份。
#   {staff_name: {"verb": "监管"/"观察"/"质检", "targets": [名字...], "state": "idle"/"run"/"done",
#                 "gen": run_gen, "at": ts, "text": 状态文案, "mid": 上次巡检的子智能体名}}
_WATCH = {}


def _watch_set(name, verb, targets, state="run", gen=None, text=""):
    """★ 2026-12-31（用户要求）：记录某位把关员工此刻在盯谁，返回可直接写进「状态」的文案。

    state=idle → 「在岗待命｜负责监管：A、B」；state=run → 「正在监管：A、B」；
    state=done → 「监管完成：A、B」。调用方要写更细的现场状态时，直接给 text。
    """
    tg = [str(x) for x in (targets or []) if str(x or "").strip()]
    if not text:
        _who = "、".join(tg) or "-"
        if state == "idle":
            text = "在岗待命｜负责%s：%s" % (verb, _who)
        elif state == "done":
            text = "%s完成：%s" % (verb, _who)
        else:
            text = "正在%s：%s" % (verb, _who)
    try:
        with _STAFF_LOCK:
            _d = _WATCH.setdefault(str(name), {})
            _d.update({"verb": verb, "targets": tg, "state": state,
                       "gen": gen, "at": time.time(), "text": text})
            if state != "run":
                _d.pop("mid", None)
    except Exception:                                       # noqa: BLE001
        pass
    return text


def _watch_brief():
    """★ 2026-12-31（用户要求）：把「谁此刻在监管 / 观察 / 质检谁」拼成一行（主智能体巡视用）。"""
    try:
        _g = _STAFF.get("run_gen")
        with _STAFF_LOCK:
            items = [(k, dict(v)) for k, v in _WATCH.items()
                     if v.get("gen") == _g]
        return "；".join(
            "%s：%s" % (k, v.get("text") or ("正在%s：%s" % (
                v.get("verb") or "监管", "、".join(v.get("targets") or []) or "-")))
            for k, v in items)
    except Exception:                                       # noqa: BLE001
        return ""


# ★ 2026-12-23（用户要求）：子智能体**停下之后**（待机 / 被中止 / 卡死被中止）——
#   主智能体**必须再确认一次**是否需要重新激活：
#     · 需要 → **立刻** add_work 重新激活（当场调工具）；
#     · 不需要 → 明确标注「<名字>：当前任务已完成，不需要再次激活」。
#   这里记「待确认」名单（名字 → {t, why}）：直到主智能体 add_work 重新派活
#   （_run_impl 里清）或 patrol_subagents(no_reactivate=[名字]) 标注「不需要」才消掉。
_REACT_PENDING = {}
_REACT_LOCK = threading.Lock()
_REACT_DONE_TXT = "当前任务已完成，不需要再次激活"


def _react_pending_add(names, why: str = "已停下") -> None:
    try:
        with _REACT_LOCK:
            for _n in (names or []):
                _nm = str(_n or "").strip()
                if _nm and _nm != "主智能体":
                    _REACT_PENDING[_nm] = {"t": time.time(), "why": str(why or "已停下")}
    except Exception:                                       # noqa: BLE001
        logger.debug("_react_pending_add 失败", exc_info=True)


def _react_pending_clear(names) -> None:
    try:
        with _REACT_LOCK:
            for _n in (names or []):
                _REACT_PENDING.pop(str(_n or "").strip(), None)
    except Exception:                                       # noqa: BLE001
        logger.debug("_react_pending_clear 失败", exc_info=True)


def react_pending() -> dict:
    """停下后还没确认「是否需要重新激活」的员工：{名字: {t, why}}。"""
    try:
        with _REACT_LOCK:
            return {k: dict(v) for k, v in _REACT_PENDING.items()}
    except Exception:                                       # noqa: BLE001
        return {}


def _decide_card(names, text, ui_events=None) -> None:
    """★ 2026-12-23（用户要求）：上级已经决策 → 把前端那张「标红（失败 / 被中止）」的卡
    改成正常色并写清决策（state=wait + resolved=True；前端见 resolved 会覆盖 error 态）。"""
    try:
        bd = _STAFF.get("board") or {}
        by = {}
        for _sid, _v in list(bd.items()):
            _n = str((_v or {}).get("name") or "")
            if _n:
                by[_n] = _sid
        for _n in (names or []):
            _n = str(_n or "").strip()
            _sid = by.get(_n)
            if not _sid:
                continue
            ev = {"type": "subagent", "id": _sid, "name": _n, "state": "wait",
                  "wait_for": clip_text(text, 120), "text": clip_text(text, 200),
                  "resolved": True}
            try:
                if isinstance(ui_events, list):
                    ui_events.append(ev)
            except Exception:                               # noqa: BLE001
                logger.debug("_decide_card 追加事件失败", exc_info=True)
    except Exception:                                       # noqa: BLE001
        logger.debug("_decide_card 失败", exc_info=True)


def _reactivate_line(names, why: str = "已停下") -> str:
    """停下之后给主智能体的「再确认一次」硬要求（工具结果里直接甩给它，当场就要定）。"""
    ns = [str(n).strip() for n in (names or []) if str(n).strip()]
    if not ns:
        return ""
    return ("⚠ 停下后必须再确认一次（用户要求）：「%s」%s —— ① 需要重新激活 → **立刻** "
            "add_work 重派（现在就调，不许只口头说「待会派」）；② 不需要 → 明确标注"
            "「%s：当前任务已完成，不需要再次激活」（回复里写明 + "
            "patrol_subagents(no_reactivate=[%s]) 留痕）。"
            % ("、".join(ns), why, "」「".join(ns),
               "、".join('"%s"' % n for n in ns)))


def patrol_subagents(arguments=None, context=None, ui_events=None) -> str:
    """★ 2026-12-22（用户要求）：主智能体**巡视** —— 一眼看清全员状态（含监督员 / 质检员）、
    把关负载、未处理告警、进行中的会议；发现问题就用 adjust_staff / meet_subagents / revise 调度。

    参数（都可选）：resolve=true 表示把未处理告警标记为「已处理」。
    """
    args = arguments if isinstance(arguments, dict) else {}
    lines = ["【主智能体巡视】"]
    # ★ 2026-12-23（用户要求 · 分组调度）：standby=[名字…] —— 只有上级判定「确实不需要它干活了」
    #   才把员工置为待机（state=standby、doing=「任务完成，待机中」）。
    _sb = args.get("standby")
    if isinstance(_sb, str):
        _sb = [x for x in re.split(r"[,，、\s]+", _sb) if x]
    _sbd = []
    for _nm in (_sb or []):
        _nm = str(_nm or "").strip()
        if not _nm:
            continue
        try:
            member_activity_set(_nm, doing="任务完成，待机中", state="standby", wait_for="")
            _sbd.append(_nm)
        except Exception:                                   # noqa: BLE001
            logger.debug("patrol standby 置待机失败", exc_info=True)
    if _sbd:
        lines.append("· 已置待机（上级判定不需要它干活了）：" + "、".join(_sbd))
        _decide_card(_sbd, "上级决策：已置待机（任务完成，待机中）", ui_events)
        _react_pending_add(_sbd, "已置待机")
        lines.append(_reactivate_line(_sbd, "已置待机"))
    # ★ 2026-12-23（用户要求）：**主智能体主动控制任意子智能体** —— abort=[名字…] 立刻中止它
    #   （置中止标记 → deepseek_client 的 should_stop 每片都查 → 线程当场停手）。
    _ab = args.get("abort")
    if isinstance(_ab, str):
        _ab = [x for x in re.split(r"[,，、\s]+", _ab) if x]
    _abd = []
    for _nm in (_ab or []):
        _nm = str(_nm or "").strip()
        if not _nm or _nm == "主智能体":
            continue
        try:
            if abort_subagent(_nm, str(args.get("reason") or "主智能体巡视时主动中止")):
                _abd.append(_nm)
        except Exception:                                   # noqa: BLE001
            logger.debug("patrol abort 失败", exc_info=True)
    if _abd:
        lines.append("· 已中止（立刻停手；要重派就用 add_work 重发任务）：" + "、".join(_abd))
        _react_pending_add(_abd, "已被中止")
        lines.append(_reactivate_line(_abd, "已被中止"))
    # ★ 2026-12-23（用户要求）：主智能体确认「不需要重新激活」→ 明确标注 + 协作室留痕
    _nr = args.get("no_reactivate")
    if isinstance(_nr, str):
        _nr = [x for x in re.split(r"[,，、\s]+", _nr) if x]
    _nrd = []
    for _nm in (_nr or []):
        _nm = str(_nm or "").strip()
        if not _nm or _nm == "主智能体":
            continue
        try:
            member_activity_set(_nm, doing=_REACT_DONE_TXT, state="standby", wait_for="")
            _react_pending_clear([_nm])
            _decide_card([_nm], "上级决策：当前任务已完成，不需要再次激活", ui_events)
            _nrd.append(_nm)
            try:
                from . import collab_room as _cr_nr
                _cr_nr.post("主智能体", "协调",
                            "✅ 确认：%s 当前任务已完成，不需要再次激活" % _nm, kind="note")
            except Exception:                               # noqa: BLE001
                logger.debug("no_reactivate 写协作室失败", exc_info=True)
        except Exception:                                   # noqa: BLE001
            logger.debug("no_reactivate 标注失败", exc_info=True)
    if _nrd:
        lines.append("· ✅ 已标注「当前任务已完成，不需要再次激活」：" + "、".join(_nrd))
    # ★ 2026-12-23（用户要求）：停下后还没确认是否重新激活的 → 巡视里直接列出来催
    try:
        _rpl = react_pending()
        if _rpl:
            _tn = time.time()
            lines.append("· ⚠ 停下后待确认（是否重新激活）：" + "；".join(
                "%s（%s，%d 秒前）" % (k, (v or {}).get("why") or "已停下",
                                      int(max(0, _tn - float((v or {}).get("t") or _tn))))
                for k, v in list(_rpl.items())[:10]))
            lines.append("   → 需要重新激活就**立刻** add_work 重派；不需要就 "
                         "patrol_subagents(no_reactivate=[名字]) 标注「当前任务已完成，不需要再次激活」")
    except Exception:                                       # noqa: BLE001
        logger.debug("patrol 待确认列表失败", exc_info=True)
    try:
        from . import collab_room as _cr
        team = _cr.team() or []
    except Exception:                                       # noqa: BLE001
        team = []
    bd = _STAFF.get("board") or {}
    lines.append("· 在岗 %d 人：%s" % (
        len(team),
        "、".join("%s(%s)" % (m.get("name"), m.get("role") or "成员") for m in team[:20]) or "-"))
    # ★ 2026-12-23（用户要求 · 分组调度）：按组列出「组名 / 组长 / 成员各自 state + doing + wait_for」，
    #   并标出 state=="wait" 超过 60 秒的（疑似卡在等上级决策）。
    _pnow = time.time()
    _wait_slow = []
    # ★ 2026-12-23（用户要求）：**主动发现卡死** —— 进度板里谁多久没进展一目了然
    try:
        _bd2 = _STAFF.get("board") or {}
        _stall = []
        for _v in list(_bd2.values()):
            if not isinstance(_v, dict):
                continue
            if str(_v.get("state") or "") in ("done", "error", "queued"):
                continue
            _idle2 = _pnow - float(_v.get("t") or _pnow)
            if _idle2 >= _STALL_SEC:
                _stall.append((str(_v.get("name") or _v.get("id") or "?"), int(_idle2)))
        if _stall:
            lines.append("· ⚠ 超过 %d 秒没新进展：%s —— 先别急着 abort："
                         "① 先看它是不是在等组员（组员还在干 = 在等，不是卡死 → 继续等）；"
                         "② 不是 → 先 tell_subagent 让它停止当前步骤、重新安排/收尾；"
                         "③ 还不理才 patrol_subagents(abort=[名字]) 重派。" % (
                             _STALL_SEC,
                             "；".join("%s（%d 秒）" % x for x in _stall)))
    except Exception:                                       # noqa: BLE001
        logger.debug("patrol 卡死扫描失败", exc_info=True)
    try:
        from . import collab_room as _crg
        _gs = _crg.groups() if callable(getattr(_crg, "groups", None)) else []
    except Exception:                                       # noqa: BLE001
        _gs = []
    for _g in (_gs or []):
        _gid = str(_g.get("gid") or _g.get("name") or "未分组")
        _mm = _g.get("members") or []
        lines.append("· 【组 %s】组长：%s｜%d 人"
                     % (_gid, str(_g.get("lead") or "") or "-", len(_mm)))
        for _m in _mm[:20]:
            _st = str(_m.get("state") or "run")
            _cn = {"run": "🟢在干", "wait": "⏳等待", "standby": "⚪待机"}.get(_st, _st)
            _do = clip_text(str(_m.get("doing") or "").strip() or "（未写明正在干什么）", 60)
            _wt = str(_m.get("wait_for") or "").strip()
            _ln = "   - %s（%s）｜%s｜%s%s" % (
                _m.get("name") or "?", _m.get("role") or "成员", _cn, _do,
                ("｜在等：%s" % _wt) if _wt else "")
            if _st == "wait":
                _wsec = int(_pnow - float(_m.get("doing_at") or _pnow))
                if _wsec > 60:
                    _ln += "｜⚠ 已等 %d 秒" % _wsec
                    _wait_slow.append((_m.get("name") or "?", _wsec,
                                       str(_m.get("lead") or "") or "主智能体", _wt))
            lines.append(_ln)
    if _wait_slow:
        lines.append("· ⚠ 等待超过 60 秒（疑似卡在等上级决策 —— 上级该立刻定：add_work，"
                     "或 patrol_subagents 传 standby=[名字] 置待机）："
                     + "；".join("%s（已等 %d 秒｜上级：%s｜%s）" % x for x in _wait_slow[:8]))
    if bd:
        _by = {}
        for v in bd.values():
            if isinstance(v, dict):
                _st = str(v.get("state") or "?")
                _by[_st] = _by.get(_st, 0) + 1
        lines.append("· 进度板：" + "，".join("%s %d" % (k, n) for k, n in _by.items()))
        # ★ 2026-12-22（主智能体开会定论）：只给计数看不到 error 是谁的（13 人盲查一轮）
        _nd = [v for v in bd.values() if isinstance(v, dict)
               and str(v.get("state") or "?") != "done"]
        if _nd:
            lines.append("· 非 done 条目：" + "；".join(
                "%s=%s" % (v.get("name") or v.get("id") or "?", v.get("state") or "?")
                for v in _nd[:10]))
        # ★ 2026-12-23（用户要求）：标红（失败 / 被中止）的卡片不许晾着 —— 巡视时直接催上级决策
        try:
            _pend = react_pending()
            _un = [str(v.get("name") or v.get("id") or "?") for v in bd.values()
                   if isinstance(v, dict) and str(v.get("state") or "") == "error"
                   and str(v.get("name") or "") in _pend]
            if _un:
                lines.append("· ⚠ 标红（失败 / 被中止）还没处理：" + "、".join(_un[:8]) +
                             " → 立刻决策：要它继续就 add_work 重派；不要就写明"
                             "「当前任务已完成，不需要再次激活」+ patrol_subagents(no_reactivate=[…])")
        except Exception:                                   # noqa: BLE001
            logger.debug("patrol 标红未处理列表失败", exc_info=True)
    with _STAFF_LOCK:
        _ld = [dict(v, name=k) for k, v in _LOADS.items()]
        _al = [a for a in _ALERTS if not a.get("handled")]
    if _ld:
        lines.append("· 把关负载：" + "；".join(
            "%s 调用 %d 次（盯 %d 个）"
            % (x["name"], int(x.get("calls") or 0), int(x.get("specs") or 0))
            for x in _ld[:12]))
    _wb = _watch_brief()
    if _wb:
        lines.append("· 把关实时状态（正在监管 / 观察 / 质检谁）：" + _wb)
    if _STAFF.get("rv") or _STAFF.get("qc") or _STAFF.get("extra"):
        lines.append("· 本轮编制：监督员 %s｜质检员 %s%s"
                     % ("、".join(_STAFF.get("rv") or []) or "-",
                        "、".join(_STAFF.get("qc") or []) or "-",
                        ("｜增派：" + "、".join(_STAFF.get("extra") or []))
                        if _STAFF.get("extra") else ""))
    if _al:
        lines.append("· ⚠ 未处理告警 %d 条：" % len(_al))
        for a in _al[-6:]:
            lines.append("   - %s：%s" % (a.get("who") or "-",
                                          clip_text(a.get("text") or "", 120)))
    else:
        lines.append("· 告警：无")
    try:
        from . import collab_room as _cr2
        _ms = _cr2.meeting_list(open_only=True)
    except Exception:                                       # noqa: BLE001
        _ms = []
    if _ms:
        lines.append("· 进行中的会 %d 场：" % len(_ms))
        for m in _ms[-5:]:
            lines.append("   - %s「%s」第 %s/%s 轮｜参会：%s%s"
                         % (m.get("id"), clip_text(m.get("topic") or "", 30),
                            m.get("round") or 1, m.get("max_rounds") or 1,
                            "、".join(m.get("participants") or []) or "-",
                            "｜【跨组】" if m.get("cross_group") else ""))
    else:
        lines.append("· 进行中的会：无")
    # ★ 2026-12-23（用户要求）：会议记录（从任务开始到现在的全部会议）——
    #   是否达成一致 / 会议是否成功都要写清；前端「会议记录」面板读同一份数据。
    try:
        from . import collab_room as _cr3
        _mrec = _cr3.meeting_records(8)
    except Exception:                                       # noqa: BLE001
        _mrec = []
    if _mrec:
        lines.append("· 会议记录（最近 %d 场，共 %d 场）："
                     % (len(_mrec), len(_cr3.meeting_records(200))))
        for m in _mrec:
            _ag = {True: "已达成一致", False: "未达成一致", None: "未收尾"}.get(m.get("agreed"))
            _su = {True: "成功", False: "未成功", None: "进行中"}.get(m.get("success"))
            lines.append("   - %s「%s」%s｜%s｜%s｜%s 轮%s"
                         % (m.get("id"), clip_text(m.get("topic") or "", 30),
                            m.get("state") == "open" and "进行中" or "已散会",
                            _ag, _su, m.get("round") or 1,
                            "｜【跨组】" if m.get("cross_group") else ""))
    if args.get("resolve") or args.get("ack"):
        with _STAFF_LOCK:
            for a in _ALERTS:
                if not a.get("handled"):
                    a["handled"] = True
        lines.append("· 已把未处理告警标记为「已处理」。")
    lines.append("下一步：有告警 / 负载偏高 → adjust_staff 增派或重分组；"
                 "有会 → meet_subagents 传 meeting_id 加入（可加发言 / 收尾）。")
    _inb = main_inbox_text()      # ★ 2026-12-24：把「X 已失败，等主智能体决定」这类提醒真的送到主智能体
    if _inb:
        lines.append(_inb)
    return "\n".join(lines)


def adjust_staff(arguments, context=None, ui_events=None) -> str:
    """★ 2026-12-22（用户要求）：主智能体**调整把关编制**（监督员 / 质检员）——
    忙不过来就增派，也可以直接定本轮编制（下次 spawn 生效）。

    参数：supervisors / qc（定编制，整数）；add_supervisors / add_qc（增派几名）。
    """
    if _collab_off():
        return _collab_blocked("adjust_staff")
    # ★ 2026-12-24：省钱版 → 不设监督员 / 质检员 / 中层领导，主智能体也不能自行增派
    if collab_eco_mode():
        return ("[adjust_staff] 当前是省钱版协同（collab_mode=eco）：质检由主智能体自审，"
                "不设监督员 / 质检员 / 中层领导，无需也不能调整这类编制。"
                "要启用把关团队，请在前端切回「满血」模式。")
    args = arguments if isinstance(arguments, dict) else {}
    ctx = context if isinstance(context, dict) else {}

    def _int(v):
        try:
            return max(0, int(v))
        except Exception:                                   # noqa: BLE001
            return None

    sup = _int(args.get("supervisors"))
    qc = _int(args.get("qc"))
    add_s = _int(args.get("add_supervisors") or args.get("add_supervisor"))
    add_q = _int(args.get("add_qc") or args.get("add_inspector"))
    out = []
    if sup is not None:
        _STAFF_CFG["supervisors"] = sup
        out.append("监督员编制 → %d 名" % sup)
    if qc is not None:
        _STAFF_CFG["qc"] = qc
        out.append("质检员编制 → %d 名" % qc)
    if add_s:
        # ★ 2026-12-25：默认是 0 名 —— 从当前实际人数往上加（原来「or 1」会把 0 算成 1，+1 变 2 名）
        _bs = _STAFF_CFG.get("supervisors")
        if _bs is None:
            _bs = len(_STAFF.get("rv") or [])
        _STAFF_CFG["supervisors"] = int(_bs) + add_s
        out.append("增派监督员 +%d（共 %d 名）" % (add_s, _STAFF_CFG["supervisors"]))
    if add_q:
        _bq = _STAFF_CFG.get("qc")
        if _bq is None:
            _bq = len(_STAFF.get("qc") or [])
        _STAFF_CFG["qc"] = int(_bq) + add_q
        out.append("增派质检员 +%d（共 %d 名）" % (add_q, _STAFF_CFG["qc"]))
    if not out:
        return ("[adjust_staff] 至少给一项：supervisors / qc（定编制），"
                "或 add_supervisors / add_qc（增派）。")
    extra = []
    try:
        from . import collab_room as _cr
        _cur = list(_STAFF.get("extra") or [])
        for _kind, _cnt in (("监督员", add_s or 0), ("质检员", add_q or 0)):
            for _i in range(int(_cnt)):
                _n = len([x for x in _cur if x.startswith(_kind)]) + 1
                _nm = "%s·增派%d" % (_kind, _n)
                _cur.append(_nm)
                extra.append(_nm)
                # ★ 2026-12-31（用户要求）：增派的把关员工也要写清「负责监管 / 质检哪几个」
                _tgt = list(_STAFF.get("specs") or [])
                _vb = "监管" if _kind == "监督员" else "质检"
                _wtxt = _watch_set(
                    _nm, _vb, _tgt, "idle", gen=_cr.room_gen(),
                    text="主智能体增派｜负责%s：%s" % (_vb, "、".join(_tgt) or "-"))
                try:
                    _cr.upsert_member(_nm, role=_kind,
                                      task="负责%s：%s（增派）"
                                           % (_vb, "、".join(_tgt) or "-"),
                                      gen=_cr.room_gen())
                    _cr.add_active(_nm, gen=_cr.room_gen())
                except Exception:                           # noqa: BLE001
                    logger.debug("adjust_staff 登记增派员工失败", exc_info=True)
                _ui_emit(ctx, ui_events, {
                    "type": "subagent", "id": "auto-" + _nm, "name": _nm, "role": _kind,
                    "state": "idle", "text": _wtxt})
        _STAFF["extra"] = _cur
        with _STAFF_LOCK:
            for a in _ALERTS:
                if not a.get("handled"):
                    a["handled"] = True
        _cr.post("主智能体", "协调",
                 "调度：%s%s —— 已重新安排把关力量，告警按已处理。"
                 % ("；".join(out), ("；增派：" + "、".join(extra)) if extra else ""),
                 kind="plan")
    except Exception:                                       # noqa: BLE001
        logger.debug("adjust_staff 写协作室失败", exc_info=True)
    return ("已调整把关编制：%s%s。\n生效：本轮已登记进在岗名单（增派的人立即可以开工）；"
            "定编数字作为下一批 spawn 的默认编制。"
            % ("；".join(out), ("；增派：" + "、".join(extra)) if extra else ""))


def main_meet(arguments, context, ui_events=None) -> str:
    """★ 2026-12-28（用户要求）：主智能体召集在岗子智能体开会（工具 meet_subagents）。

    · topic（必填）：议题；with（名字数组，留空=全部在岗子智能体，不含主智能体）；
      message（可选）：主智能体在会上要讨论什么；
    · 每个成员各自就议题发言（≤150 字）→ 写协作室（kind="meet"）+ 推 ui 事件；
    · 返回：议题 + 每人发言 + 一句「请主智能体据此定结论，并落到谁去做什么」。
    """
    if _collab_off():
        return _collab_blocked("meet_subagents")
    args = arguments if isinstance(arguments, dict) else {}
    ctx = context if isinstance(context, dict) else {}
    topic = clip_text(args.get("topic") or args.get("title") or "", 80)
    if not topic:
        return "[meet_subagents] 缺少 topic：请写清这次要讨论的议题（一句话）。"
    msg = clip_text(args.get("message") or args.get("say") or "", 400)
    try:
        from . import collab_room as _cr
    except Exception:                                       # noqa: BLE001
        return "（开会失败：协作室不可用）"

    on = _on_duty_members()
    by = {m["name"]: m for m in on}
    names_all = [m["name"] for m in on]
    want = args.get("with") or args.get("members") or args.get("participants") or []
    if isinstance(want, str):
        want = [x for x in re.split(r"[,，、\s]+", want) if x]
    want = [str(x).strip() for x in (want or []) if str(x).strip()]
    missing = [w for w in want if w not in by]
    members = [by[w] for w in want if w in by] if want else list(on)
    miss_txt = ""
    if missing:
        miss_txt = ("\n⚠️ 不在岗：%s；在岗的有：%s"
                    % ("、".join(missing), "、".join(names_all) or "（无）"))
    if not members:
        return ("[meet_subagents] 现在没有在岗的子智能体可开会。%s\n"
                "要先有人手：用 spawn_subagents / add_work 派活，员工在岗后再开会。"
                % (miss_txt or "（在岗名单为空）"))
    api_key = str(ctx.get("ds_key") or "").strip()
    if not api_key:
        return ("[meet_subagents] 没有可用的 DeepSeek Key —— 子智能体走云端模型，没法开会发言；"
                "请先让用户在右上角 🔑 填入 Key。" + miss_txt)

    # ★ 2026-12-22（用户要求）：会议**多轮** + 主智能体可**加入进行中的会**（传 meeting_id）
    #   + 会后把结论**转给另一场会**（forward_to）。
    mid_in = str(args.get("meeting_id") or args.get("join") or "").strip()
    try:
        rounds = max(1, min(4, int(args.get("rounds") or args.get("max_rounds") or 1)))
    except Exception:                                       # noqa: BLE001
        rounds = 1
    mid = ""
    _rd0 = 1          # ★ 2026-12-22（复核员 P1-2）：加入进行中的会 → 轮次接着原会往下走，不倒退
    _hist0 = []
    if mid_in:
        try:
            if not _cr.meeting_join(mid_in, "主智能体"):
                return ("[meet_subagents] 会议 %s 不存在或已散会，没法加入；"
                        "先用 patrol_subagents 看现在有哪些会在进行。" % mid_in)
            mid = mid_in
            try:
                _h = _cr.meeting_history(mid_in, limit=20)
                _hist0 = [x for x in (_h or "").split("\n") if x.strip()]
                for _mm in (_cr.meeting_list() or []):
                    if _mm.get("id") == mid_in:
                        # 原会已经到第 N 轮（N>1）→ 加入后的发言算第 N+1 轮（轮次只增不退）；
                        # 刚开、还没人发言的会（round=1）→ 从第 1 轮开始。
                        _rnow = max(1, int(_mm.get("round") or 1))
                        _rd0 = _rnow + (1 if _rnow > 1 else 0)
                        break
            except Exception:                               # noqa: BLE001
                logger.debug("meet_subagents 读会议历史失败", exc_info=True)
        except Exception:                                   # noqa: BLE001
            logger.debug("meet_subagents 加入会议失败", exc_info=True)
    if not mid:
        try:
            # ★ 2026-12-23（用户要求：跨群看得到跨组开会）：参与者来自多个组 → 标成跨组会议，
            #   前端「会议记录」和每个相关组的详情里都会显示（带 🔀 跨组）。
            _gset = set(str(m.get("group") or "").strip() for m in members
                        if str(m.get("group") or "").strip())
            mid = _cr.meeting_start(topic, [m["name"] for m in members], host="主智能体",
                                    max_rounds=rounds, cross_group=(len(_gset) > 1))
        except Exception:                                   # noqa: BLE001
            mid = ""
    try:
        _cr.post("主智能体", "协调",
                 ("加入会议 %s" % mid if mid_in else "召集开会")
                 + " · 议题：%s（参与：%s）%s"
                 % (topic, "、".join(m["name"] for m in members),
                    ("｜" + clip_text(msg, 200)) if msg else ""), kind="meet")
        if mid_in and msg:
            _cr.meeting_say(mid, "主智能体", "主持人", msg, round=_rd0)
    except Exception:                                       # noqa: BLE001
        logger.debug("主智能体开会·开群消息失败", exc_info=True)

    @_utag("meet")
    def _speak(m, hist=""):
        try:
            from . import deepseek_client as _ds
            _sys = ("你是子智能体「%s」（%s），主智能体召集你开会，议题「%s」。"
                    "结合你的分工，用 1~3 句话（不超过 180 字）说你的看法 / 风险 / 建议，"
                    "直接说要点，不要 Markdown，不要自我介绍。"
                    % (m["name"], m.get("role") or "成员", topic))
            _ut = ("【议题】%s\n【主智能体要讨论的】%s\n【你的分工】%s（交付：%s）\n%s请发言。"
                   % (topic, msg or "（主智能体没补充说明，围绕议题说你的意见）",
                      clip_text(m.get("task") or "-", 200),
                      clip_text(m.get("deliverable") or "-", 80),
                      ("【上一轮大家说的】\n%s\n" % hist) if hist else ""))
            _acc = []
            for _k, _v in _ds.chat_stream_with_tools(
                    [{"role": "user", "content": _ut}], _DEFAULT_MODEL, api_key, [],
                    lambda _n, _a: "（开会不需要调用工具）", max_rounds=1,
                    temperature=0.4, max_tokens=300, thinking=False,
                    system_prompt=_sys):
                if _k == "content" and _v:
                    _acc.append(str(_v))
            return clip_text("".join(_acc), 300) or "（没补充意见）"
        except Exception:                                   # noqa: BLE001
            logger.debug("主智能体开会·员工发言失败", exc_info=True)
            return "（发言失败）"

    def _say(nm, role, txt, rd):
        try:
            if mid:
                _cr.meeting_say(mid, nm, role, txt, round=rd)
            else:
                _cr.post(nm, role, "【开会】议题：%s｜发言：%s" % (topic, txt), kind="meet")
        except Exception:                                   # noqa: BLE001
            logger.debug("主智能体开会·员工发言写群失败", exc_info=True)

    hist_all = list(_hist0)
    lines = []
    for _rd in range(_rd0, _rd0 + rounds):
        says = {}
        _hist = "\n".join(hist_all[-12:])

        def _run_one(m, _h=_hist):
            says[m["name"]] = _speak(m, _h)

        _ths = [_spawn_child(_run_one, (m,), label="开会:%s" % (m.get("name") or ""))
                for m in members]
        for _t in _ths:
            _t.join(timeout=40)
        for m in members:
            t = says.get(m["name"]) or "（没发言）"
            _say(m["name"], m.get("role") or "成员", t, _rd)
            _ui_emit(ctx, ui_events, {
                "type": "subagent", "id": "meet-main-%s" % m["name"],
                "name": m["name"], "role": m.get("role") or "成员",
                "state": "run",
                "text": "【开会·第%d轮·%s】%s" % (_rd, topic, clip_text(t, 200))})
            lines.append("· [第%d轮] %s（%s）：%s"
                         % (_rd, m["name"], m.get("role") or "成员", t))
            hist_all.append("%s：%s" % (m["name"], clip_text(t, 120)))
    # 会后把结论转给另一场会（会议间互通）
    fw = str(args.get("forward_to") or "").strip()
    if fw:
        try:
            _cr.meeting_forward(mid, fw, "来自会议「%s」的要点：%s"
                                % (topic, clip_text("\n".join(lines), 200)),
                                sender="主智能体")
        except Exception:                                   # noqa: BLE001
            logger.debug("meet_subagents 会议间转达失败", exc_info=True)
    # 主智能体当场给结论 → 直接收尾这场会
    _ccl = clip_text(args.get("conclusion") or "", 300)
    if _ccl and mid:
        try:
            _cr.meeting_end(mid, _ccl,
                            agreed=args.get("agreed"), success=args.get("success"))
        except Exception:                                   # noqa: BLE001
            logger.debug("meet_subagents 会议收尾失败", exc_info=True)
    return ("【开会 · 议题】%s（会议 id：%s｜%d 轮）%s\n%s\n%s\n"
            "请主智能体据此定结论，并落到谁去做什么"
            "（要收尾就给 conclusion；要加入别的会就给 meeting_id；要转给另一场会给 forward_to）。"
            % (topic, mid or "-", rounds,
               ("\n【主智能体要讨论的】" + msg) if msg else "",
               "\n".join(lines), miss_txt))


def revise(arguments, context, ui_events=None) -> str:
    """★ 2026-12-28（用户要求）：任务中微调某个子智能体的工作（工具 revise_subagent）。

    · name（必填）/ task（可选，新任务）/ deliverable（可选）/ note（可选，为什么改）；
    · 更新名册里该员工的分工（原 role 保留）；把「任务调整指令」压进 _DIRECTIVES 队列
      （在跑的同名员工下一次调完工具就会看到「主智能体刚调整了你的任务（以这个为准）」）；
    · 往协作室写一条主智能体的调整说明。
    """
    if _collab_off():
        return _collab_blocked("revise_subagent")
    args = arguments if isinstance(arguments, dict) else {}
    ctx = context if isinstance(context, dict) else {}
    name = clip_text(args.get("name") or args.get("who") or "", 40)
    if not name:
        return "[revise_subagent] 缺少 name：请写清要调整哪个子智能体（填它的名字）。"
    task = clip_text(args.get("task") or args.get("new_task") or "", 600)
    deliverable = clip_text(args.get("deliverable") or args.get("new_deliverable") or "", 200)
    note = clip_text(args.get("note") or args.get("reason") or "", 200)
    if not (task or deliverable or note):
        return "[revise_subagent] 至少给 task / deliverable / note 里的一项 —— 说清要改什么。"
    try:
        from . import collab_room as _cr
    except Exception:                                       # noqa: BLE001
        return "（调整失败：协作室不可用）"
    old = {}
    try:
        for m in (_cr.roster() or []):
            if str(m.get("name") or "") == name:
                old = m
                break
    except Exception:                                       # noqa: BLE001
        old = {}
    role = str(old.get("role") or "").strip() or "成员"
    new_task = task or str(old.get("task") or "")            # 没给的沿用旧值（不清空）
    new_deliv = deliverable or str(old.get("deliverable") or "")
    try:
        _cr.upsert_member(name, role=role, task=new_task, deliverable=new_deliv,
                          gen=_cr.room_gen())
    except Exception:                                       # noqa: BLE001
        logger.debug("revise_subagent 更新名册失败", exc_info=True)

    parts = []
    if task:
        parts.append("新任务：%s" % task)
    if deliverable:
        parts.append("新交付物要求：%s" % deliverable)
    if note:
        parts.append("主智能体说明：%s" % note)
    text = "；".join(parts)
    push_directive(name, text)
    try:
        _cr.post("主智能体", "协调",
                 "任务调整 → 「%s」：%s" % (name, clip_text(text, 300)), kind="msg")
    except Exception:                                       # noqa: BLE001
        logger.debug("revise_subagent 写协作室失败", exc_info=True)
    _ui_emit(ctx, ui_events, {
        "type": "subagent", "id": "revise-main-%s" % name, "name": "主智能体 · 协调",
        "role": "协调员", "state": "run",
        "text": "调整「%s」的任务：%s" % (name, clip_text(text, 200)), "coord": True})
    try:
        live = name in (live_subs() or [])
    except Exception:                                       # noqa: BLE001
        live = False
    how = ("它在跑：下一次调完工具就会在结果里看到「主智能体刚调整了你的任务（以这个为准）」，按新要求继续。"
           if live else
           "它当前不在跑（待机）：新分工已写进名册，下次给它派活（add_work / spawn_subagents）时生效。")
    return "已微调「%s」（角色：%s）：%s\n生效方式：%s" % (name, role, text, how)


def tell_subagent(arguments, context, ui_events=None) -> str:
    """★ 2026-12-31（用户要求）：主智能体 → 子智能体 主动交流（分享信息 / 提问）。

    和 revise_subagent 的区别：revise = 改他的任务；tell_subagent = 递一条信息 / 问他一句。
    在跑的员工下一次调完工具就能看到「主智能体跟你说：…」，可以按 tell_main 回你。
    """
    if _collab_off():
        return _collab_blocked("tell_subagent")
    args = arguments if isinstance(arguments, dict) else {}
    name = clip_text(args.get("name") or args.get("who") or args.get("to") or "", 40)
    msg = clip_text(args.get("message") or args.get("text") or args.get("content") or "", 400)
    if not name:
        return "[tell_subagent] 缺少 name：要跟哪个子智能体说话。"
    if not msg:
        return "[tell_subagent] 缺少 message：要跟他说什么。"
    try:
        from . import collab_room as _cr_t
        _cr_t.post("主智能体", "协调", "→ 对「%s」说：%s" % (name, clip_text(msg, 300)),
                   kind="dm", to=name)
    except Exception:                                       # noqa: BLE001
        logger.debug("tell_subagent 写协作室失败", exc_info=True)
    push_directive(name, "主智能体跟你说（信息 / 提问，不是改任务）：" + msg)
    _ui_emit(context if isinstance(context, dict) else {}, ui_events, {
        "type": "subagent", "id": "tell-main-%s" % name, "name": "主智能体 · 协调",
        "role": "协调员", "state": "run",
        "text": "对「%s」说：%s" % (name, clip_text(msg, 200)), "coord": True})
    try:
        live = name in (live_subs() or [])
    except Exception:                                       # noqa: BLE001
        live = False
    return ("已跟「%s」说：%s\n生效方式：%s"
            % (name, msg,
               "它在跑 —— 下一次调完工具就会看到这条，它可以按 tell_main 回你。"
               if live else "它当前不在跑 —— 已记进指令队列，下次派活时生效。"))


_REWORK = {"t0": 0.0, "cnt": {}}     # ★ 打回计数（1 小时窗口）：同一员工被打回 >4 次就拦住


def add_work(arguments, context, ui_events=None) -> str:
    """★ 2026-12-28（用户要求）：给 1~N 个子智能体派新活 —— **单人也能派**（工具 add_work）。

    · 两种传参：{name, task, deliverable?} 单人；或
      {tasks: [{name, task, deliverable?, role?, depends_on?, send_to?}, …]} 多人；
      其余参数（shared / review / model）原样透传给 _run_impl；
    · 内部开关 "_allow_single": True 只在这里加 —— spawn_subagents 的 ≥2 限制原封不动。
    """
    if _collab_off():
        return _collab_blocked("add_work")
    args = arguments if isinstance(arguments, dict) else {}
    raw = args.get("tasks")
    if isinstance(raw, dict):
        raw = [raw]
    if not raw and (args.get("name") or args.get("task")):
        raw = [{"name": args.get("name") or "", "task": args.get("task") or "",
                "deliverable": args.get("deliverable") or "",
                "role": args.get("role") or ""}]
    if isinstance(raw, str):
        raw = [{"task": raw}]
    if not isinstance(raw, list) or not raw:
        return ("[add_work] 没有给出要派的活。单人：{name, task, deliverable?}；"
                "多人：tasks=[{name, task, deliverable?, role?, depends_on?, send_to?}, …]。")
    norm = []
    for t in raw:
        if isinstance(t, str):
            t = {"task": t}
        if isinstance(t, dict) and str(t.get("task") or t.get("prompt") or "").strip():
            norm.append(dict(t))
    if not norm:
        return "[add_work] tasks 里没有一条有效的活（每项要有 task 字段）。"
    # ★ 2026-12-25（用户报「这都打回多少次了、干了多久了」）：
    #   整个任务跑超 50 分钟 → 不许再打回，让主智能体自己补齐或直接交付。
    # ★ 2026-12-25（用户要求）：「同一员工 1 小时内被派活 >4 次就拦住」**已取消** ——
    #   计数只留着做统计，不再拦 add_work。
    try:
        _rw_now = time.time()
        if not _REWORK.get("t0") or (_rw_now - float(_REWORK["t0"])) > 3600:
            _REWORK["t0"] = _rw_now
            _REWORK["cnt"] = {}
        _rw_hard = (_rw_now - float(_REWORK["t0"])) > 3000
        for _t in norm:
            _rw_n = str((_t or {}).get("name") or "").strip()
            if _rw_n:
                _REWORK["cnt"][_rw_n] = int(_REWORK["cnt"].get(_rw_n) or 0) + 1   # 只记数，不拦
        if _rw_hard:
            return ("[add_work] 已拦截：任务已跑超 50 分钟 —— **不许再打回**。"
                    "主智能体自己把剩下的问题补齐，或直接用现有版本交付，"
                    "并向老板说明哪几处没做到。")
    except Exception:                                       # noqa: BLE001
        logger.debug("add_work 打回上限检查失败", exc_info=True)
    _a = {"tasks": norm}
    for k in ("shared", "review", "model"):
        if args.get(k) is not None:
            _a[k] = args.get(k)
    _a["_allow_single"] = True        # ★ 内部开关：只有 add_work 能放行「单人派活」
    _RUNS["active"] = int(_RUNS.get("active") or 0) + 1
    ensure_patrol()                   # ★ 主智能体自动巡视（不闲着）
    try:
        out = _run_impl(_a, context, ui_events)
    finally:
        _RUNS["active"] = max(0, int(_RUNS.get("active") or 0) - 1)
        live_clear()
    names = "、".join(str((t or {}).get("name") or "").strip() or "（未命名）" for t in norm)
    if isinstance(out, str) and out.startswith("["):
        return out                    # 被 _run_impl 拦下 → 原因原样返回
    return "已派新活：%s\n\n%s" % (names, out)


def run(arguments, context, ui_events=None) -> str:
    """主智能体调用 spawn_subagents 的入口（外层：维护「在岗员工批次」计数）。"""
    # ★ 2026-12-21（用户要求）：前端【协同】开关关掉 → 硬拦截，不许调用任何子智能体。
    #   这是最后一道防线：工具 schema 那时已经不暴露了，但模型仍可能凭记忆硬调，
    #   旧会话里也可能残留调用 —— 一律拦下，让它自己干。
    try:
        from . import config as _cfg_c
        if not bool((_cfg_c.load_config() or {}).get("collab_enabled", True)):
            return ("[spawn_subagents] 已拦截：用户在前端把【协同】开关**关掉了** —— "
                    "本轮不允许调用任何子智能体。请主智能体自己独立完成全部工作"
                    "（不要再调本工具，也不要在回复里写「智能体分工报告」）。")
    except Exception:                                       # noqa: BLE001
        logger.debug("协同开关检查失败，按开启处理", exc_info=True)
    _RUNS["active"] = int(_RUNS.get("active") or 0) + 1
    ensure_patrol()                   # ★ 主智能体自动巡视（不闲着）
    try:
        return _run_impl(arguments, context, ui_events)
    finally:
        _RUNS["active"] = max(0, int(_RUNS.get("active") or 0) - 1)
        live_clear()      # ★ 收工 → 从「正在跑」登记表移除（三套名单随之同步）


@_utag("qc")
def quick_qc(tool_name, result_text, emit=None, api_key="", hint=""):
    """★ 2026-12-26（用户要求）：主智能体**刚有产出就及时质检** —— 调完 make_docx /
    make_pptx / make_xlsx / generate_image / web_image_search 这类产出工具后，
    在后台线程里让「质检员」看一眼产物效果（完整性 / 美观 / 排版 / 颜色 / 布局 /
    流畅度 / 图片有没有水印广告），不阻塞主智能体。返回质检结果 dict（或 None）。"""
    # ★ 2026-12-21：质检员也是子智能体 —— 【协同】关掉时不自动派它
    try:
        from . import config as _cfg_q
        if not bool((_cfg_q.load_config() or {}).get("collab_enabled", True)):
            return None
    except Exception:                                       # noqa: BLE001
        logger.debug("quick_qc 协同开关检查失败", exc_info=True)
    # ★ 2026-12-24：省钱版 → 质检由主智能体自审，后台不再派「质检员」（满血版行为不变）
    if collab_eco_mode():
        return None
    key = str(api_key or "").strip()
    txt = str(result_text or "").strip()
    if not key or len(txt) < 30:
        return None
    qid = "qc-main-%s" % tool_name

    def _ev(ev):
        try:
            if callable(emit):
                emit(ev)
        except Exception:                                   # noqa: BLE001
            logger.debug("quick_qc emit 失败", exc_info=True)

    _ev({"type": "subagent", "id": qid, "name": "质检员", "role": "质检员",
         "state": "run",
          "text": _watch_set("质检员", "质检", ["主智能体"], "run",
                             gen=_STAFF.get("run_gen"),
                             text="正在质检：主智能体的产物（%s）" % tool_name)})
    try:
        from . import deepseek_client as _ds
        ut = ("【产物来源】主智能体刚调用 %s 产出的东西%s\n【产物内容】\n%s"
              % (tool_name,
                 ("\n【用户任务】" + clip_text(hint, 300)) if hint else "",
                 clip_text(txt, 2600)))
        acc = []
        # ★ 2026-12-27：质检员带只读工具（edit_office inspect / look_at_image / read_file…）
        #   —— 真看到文档结构与排版体检数据再判，不是只读一段文字摘要
        _qctx = {"ds_key": key, "emit_ui": None}
        for kind, val in _ds.chat_stream_with_tools(
                [{"role": "user", "content": ut}], _DEFAULT_MODEL, key,
                qc_tool_schemas(), lambda _n, _a: qc_tool_exec(_n, _a, _qctx),
                max_rounds=5, temperature=0.1,
                max_tokens=1200, thinking=False, system_prompt=_QC_SYS):
            if kind == "content" and val:
                acc.append(str(val))
        data = _parse_json_obj("".join(acc).strip())
        out = {"pass": True, "score": None, "issues": []}
        if isinstance(data, dict):
            out["pass"] = bool(data.get("pass", True))
            try:
                out["score"] = int(data.get("score"))
            except Exception:                               # noqa: BLE001
                out["score"] = None
            _is = data.get("issues")
            if isinstance(_is, list):
                for it in _is[:8]:
                    if isinstance(it, dict):
                        out["issues"].append({
                            "who": "主智能体",
                            "where": clip_text(it.get("where") or it.get("page") or "", 80),
                            "dimension": clip_text(it.get("dimension") or "", 20),
                            "problem": clip_text(it.get("problem") or it.get("issue") or "", 200),
                            "fix": clip_text(it.get("fix") or it.get("suggest") or "", 200),
                        })
            qc_strict(out)
        ans = (("质检通过（%s 分）" % out["score"]) if out["pass"]
               else ("质检不通过：%d 处问题" % len(out["issues"])))
        _ev({"type": "subagent", "id": qid, "name": "质检员", "role": "质检员",
             "state": "done" if out["pass"] else "error",
              "text": _watch_set("质检员", "质检", ["主智能体"], "idle",
                                 gen=_STAFF.get("run_gen"),
                                 text="质检完：主智能体的产物（%s）｜%s" % (tool_name, ans))[:200],
             "answer": ans,
             "review": {"round": 0, "pass": bool(out["pass"]), "score": out["score"],
                        "note": "", "confidence": None, "cannot_verify": [],
                        "rigor": "质检员：只查产物质量（完整性/排版/颜色/布局/流畅度/图片）",
                        "issues": list(out["issues"])}})
        try:
            from . import collab_room as _cr
            _iss = "；".join("[%s] %s → %s"
                            % (x.get("where") or x.get("dimension") or "产物",
                               x.get("problem") or "-", x.get("fix") or "-")
                            for x in out["issues"][:4])
            _cr.post("质检员", "质检员",
                     "质检：%s｜主智能体的产物（%s）%s"
                     % (ans, tool_name, ("｜" + _iss) if _iss else ""), kind="review")
        except Exception:                                   # noqa: BLE001
            logger.debug("quick_qc 协作室消息失败", exc_info=True)
        return out
    except Exception:                                       # noqa: BLE001
        logger.debug("quick_qc 失败", exc_info=True)
        return None


def _run_impl(arguments, context, ui_events=None) -> str:
    """按依赖图调度 N 个子智能体，返回汇总文本。"""
    from . import tools as _tools

    args = arguments if isinstance(arguments, dict) else {}
    # ★ 2026-12-25（预算熔断 · 单次任务口径）：新任务开始（没人还在跑 且 距上次活动 >10 分钟）
    #   → 记一次「本轮花费基线」；之后 patrol 里 check_collab_budget 按「本轮花费」判超限。
    try:
        from . import evolve_budget as _eb0
        _bl = _eb0.load()
        _last_act = float(_bl.get("collab_last_active") or 0)
        if (not live_subs()) and (time.time() - _last_act) > 600:
            _eb0.mark_collab_start()
    except Exception:                                       # noqa: BLE001
        logger.debug("mark_collab_start 跳过", exc_info=True)
    raw = args.get("tasks")
    if isinstance(raw, str):
        raw = [{"task": raw}]
    if not isinstance(raw, list) or not raw:
        return ("[spawn_subagents] 没有给出 tasks。请传 tasks=[{name, role?, task, deliverable?, "
                "depends_on?, send_to?, tools?}, ...]，每个 task 写清这个子智能体要独立完成的子任务。")

    ctx = context if isinstance(context, dict) else {}
    api_key = str(ctx.get("ds_key") or "").strip()
    if not api_key:
        return ("[spawn_subagents] 没有可用的 DeepSeek Key —— 子智能体走云端模型，"
                "请先让用户在右上角 🔑 填入 Key，再并行调度。")

    # ★ 2026-12-23（用户要求 · 分组调度）：调用者是谁 / 是不是本轮的中层领导
    _subc = ctx.get("subagent") if isinstance(ctx.get("subagent"), dict) else {}
    _caller = str((_subc or {}).get("name") or "").strip()
    _lead = caller_is_lead(ctx, _caller) if _caller else None
    _lead_grp = str((_lead or {}).get("group") or "").strip() if _lead else ""
    _used_gid = set()

    # ★ 2026-12-20（用户要求）：多个子任务必须基于同一前提时（同一出发点 / 同一行程基线 /
    #   同一份数据），主智能体用 shared 统一给出 —— 每个子智能体都会收到，不用各自猜。
    shared_text = clip_text(args.get("shared") or "", 600)

    specs = []
    for i, t in enumerate(raw[:_MAX_TASKS]):
        if isinstance(t, str):
            t = {"task": t}
        if not isinstance(t, dict):
            continue
        task_text = str(t.get("task") or t.get("prompt") or t.get("desc") or "").strip()
        if not task_text:
            continue
        name = clip_text(t.get("name") or t.get("title"), 40) or ("子任务%d" % (i + 1))
        allow = t.get("tools")
        if isinstance(allow, str):
            allow = [x.strip() for x in allow.replace("，", ",").split(",") if x.strip()]
        allow = ([str(x).strip() for x in allow if str(x).strip()]
                 if isinstance(allow, list) and allow else None)
        body = task_text[:6000]
        if shared_text:
            body = ("【所有子任务共同约束（主智能体统一给定，必须一致遵守）】%s\n\n%s"
                    % (shared_text, body))
        # ★ 2026-12-23（用户要求 · 分组调度）：tier / group / lead
        #   · tier=="lead" → 中层领导，lead="主智能体"，group 没给就自动分配 G1/G2…
        #   · tier 默认 "member"，lead 取当前调用者（主智能体 / 中层领导）
        #   · 中层领导调用时：只能派 member，group 强制 = 自己的组
        _tier = str(t.get("tier") or "").strip().lower()
        if _tier not in ("lead", "member"):
            _tier = "member"
        _grp = str(t.get("group") or "").strip()
        if _lead:
            _tier = "member"
            _grp = _lead_grp
        if _tier == "lead":
            if not _grp:
                _grp = next_group_gid(_used_gid)
            _used_gid.add(_grp)
            _ld = "主智能体"
        else:
            _ld = _caller or "主智能体"
        specs.append({
            "id": "sa%d-%s" % (i + 1, os.urandom(2).hex()),
            "name": name,
            "role": clip_text(t.get("role") or "", 30),
            "deliverable": clip_text(t.get("deliverable") or t.get("deliver") or "", 200),
            "task": body,
            "allow": allow,
            "model": pick_model(t.get("model") or args.get("model")),
            "deps": _names(t.get("depends_on") if t.get("depends_on") is not None else t.get("deps")),
            "send_to": _names(t.get("send_to")),
            "tier": _tier,
            "group": _grp,
            "lead": _ld,
        })

    # ★ 2026-12-25（用户要求 · 一盘散沙 → 一个体系）：可见性自动分级（纯函数 · 零 LLM 调用）
    #   → 命中公共事实词 / 跨组依赖 = public（公共板，全员可见）；草稿/试错/原始数据 = group（组内板）
    #   判定结果落在 spec["vis"]；审计两处：logger.info 一行 + 协作室 kind="visibility"（≤120 字）
    def _classify_specs_vis(_sp_list, _only_new=True):
        _peers = {str(sp.get("name") or ""): str(sp.get("group") or "") for sp in _sp_list}
        for _sp in _sp_list:
            if _only_new and _sp.get("vis"):
                continue
            try:
                _vd, _vh = classify_visibility_detail({
                    "name": _sp.get("name"), "role": _sp.get("role"),
                    "task": _sp.get("task"), "deliverable": _sp.get("deliverable"),
                    "group": _sp.get("group"), "depends_on": _sp.get("deps") or [],
                    "send_to": _sp.get("send_to") or [], "peers": _peers})
            except Exception:                               # noqa: BLE001
                logger.debug("classify_visibility 失败", exc_info=True)
                _vd, _vh = "group", ["判定异常→默认group"]
            _sp["vis"] = _vd
            _sp["vis_hits"] = _vh
            logger.info("classify_visibility name=%s → %s hits=%s",
                        _sp.get("name"), _vd, _vh)
        return _sp_list

    _classify_specs_vis(specs)

    if not specs:
        return "[spawn_subagents] tasks 里没有一条有效的子任务（每条要有 task 字段）。"

    # ★ 2026-12-25（用户要求 · 派工去重）：同一岗位（role 规范化后完全相同）且彼此无
    #   depends_on 的 spec → 合并成一条（task 用 \n 拼、deliverable 合并、name 保留第一条）。
    def _dedupe_specs(_specs):
        def _norm_role(_r):
            return (str(_r or "").strip().lower()
                    .replace(" ", "").replace("　", "")
                    .replace("（", "(").replace("）", ")"))

        _out, _idx, _merged, _rename = [], {}, 0, {}
        for _sp in _specs:
            _k = _norm_role(_sp.get("role"))
            _deps = [str(x).strip() for x in (_sp.get("deps") or []) if str(x).strip()]
            if not _k or _deps:
                _out.append(_sp)
                continue
            if _k in _idx:
                _base = _out[_idx[_k]]
                _bdeps = [str(x).strip() for x in (_base.get("deps") or []) if str(x).strip()]
                if _bdeps:                       # 基准自己还有依赖 → 不合并
                    _out.append(_sp)
                    continue
                _base["task"] = (str(_base.get("task") or "") + "\n"
                                 + str(_sp.get("task") or ""))
                _dl = [x for x in (str(_base.get("deliverable") or ""),
                                   str(_sp.get("deliverable") or "")) if x]
                _base["deliverable"] = clip_text("；".join(_dl), 200)
                if _sp.get("name") and _sp.get("name") != _base.get("name"):
                    _rename[str(_sp.get("name"))] = _base.get("name")
                _merged += 1
                continue
            _idx[_k] = len(_out)
            _out.append(_sp)
        if _rename:                              # 被合并者的名字若被别人 depends_on → 改指到基准
            for _sp in _out:
                _d = _sp.get("deps") or []
                if _d and any(str(x) in _rename for x in _d):
                    _sp["deps"] = [_rename.get(str(x), x) for x in _d]
        return _out, _merged

    # ⚠️ _dedupe_specs 会**就地改写** spec 的 task / deliverable → 先浅拷贝一份再给它算，
    #    否则「放弃合并」时原 specs 里的 task 已被拼接污染（test_cancel_on_prune ⑤ 就是这么挂的）。
    _dd_specs, _dd_n = _dedupe_specs([dict(_sp) for _sp in specs])
    # ★ 2026-12-26：去重**不能把条数压到 1** —— 原本 2 条同岗位任务被合并成 1 条后，
    #   会撞上下面「≥2 条才允许派」的校验而整批被拒（test_cancel_on_prune ④/⑤ 就是这样挂的），
    #   而且撤下其中一位的取消语义也无从谈起。合并后不足 2 条 → 放弃合并，保持并行。
    if _dd_n and len(_dd_specs) < 2:
        _dd_specs, _dd_n = specs, 0
    _dedupe_note = ""
    if _dd_n:
        specs = _dd_specs
        _dedupe_note = ("\n【派工去重】已合并 %d 条同岗位任务（role 相同且互不依赖 → 交给同一个子智能体做）。"
                        % _dd_n)

    # ★ 2026-12-23（用户要求）：重新派活 = 重新激活 → 把「停下待确认」标记消掉
    try:
        _react_pending_clear([sp["name"] for sp in specs])
    except Exception:                                       # noqa: BLE001
        logger.debug("清「停下待确认」失败", exc_info=True)

    # ★ 2026-12-20（用户要求，调度规则①）：**至少 2 个互不依赖的子任务才允许派**。
    # ★ 2026-12-28（用户要求）：**add_work 例外** —— 给单个员工派新活 / 加活时，
    #   add_work 会在 arguments 里塞内部开关 "_allow_single": True 放行单人；
    #   spawn_subagents 本身的「≥2」限制**不动**（它没有这个开关，照样被拦）。
    # ★ 2026-12-23（分组调度）：中层领导可以只派 1 个组员（绕开「≥2」限制）
    # ★ 2026-12-26：复读旧派活的拦截要放在「≥2 条」校验**之前** ——
    #   否则旧派活（同岗合并后只剩 1 条）会先被「只给了 1 个子任务」拦下，报错文不对题。
    try:
        from . import collab_room as _cr_rp0
        _by0 = {str(m.get("name") or ""): m for m in _cr_rp0.roster() if m.get("name")}

        def _body_of0(s):
            t = str(s or "").strip()
            if t.startswith("【所有子任务共同约束"):
                i = t.find("\n\n")
                if i > 0:
                    return t[i + 2:].strip()
            return t

        _rep0 = []
        for sp in specs:
            _old0 = _body_of0((_by0.get(sp["name"]) or {}).get("task"))
            _new0 = _body_of0(sp.get("task"))
            if _cr_rp0.is_cancelled(sp["name"]) and _old0 and _new0 and _old0[:60] == _new0[:60]:
                _rep0.append(sp["name"])
        if _rep0 and len(_rep0) == len(specs):
            return ("[spawn_subagents] 拦下：这批 %s 全是上一轮**已被撤下**的旧员工，任务文本也和旧的"
                    "一字不差 —— 这是复读旧派活，不是本轮的新分工。请按本轮任务重新想：要不要派人、"
                    "派谁、各自的 task / deliverable 重新写。" % "、".join(_rep0))
    except Exception:                                       # noqa: BLE001
        logger.debug("subagent 复读旧派活预检失败", exc_info=True)

    if len(specs) < 2 and not bool(args.get("_allow_single")) and not _lead:
        return ("[spawn_subagents] 只给了 %d 个子任务 —— 单个任务没有并行收益，不要派子智能体。\n"
                "请主智能体**自己直接调用工具**完成这件事。\n"
                "（spawn_subagents 只用于 ≥2 个子任务：互不依赖的并行跑；有先后的用 depends_on，"
                "会自动按依赖顺序排。）" % len(specs))

    # ★ 2026-12-23（用户要求 · 分组调度）：**中等及以上任务必须经中层领导** ——
    #   主智能体只给了平铺任务（没人 tier="lead"）→ 自动收编成组，每组配一位中层领导，
    #   由领导自己 spawn 组员（主智能体不用重派，也不用被骂「中层领导呢」）。
    _auto_lead_note = ""
    # ★ 2026-12-23（用户要求：调度去冗余、协作提速）：
    #   · 主智能体已经明确写了 tier / group → 说明它自己排好了，不再自动收编；
    #   · 只有「≥4 条平铺任务」或「规模 large 且 ≥3 条」才套中层领导这一层；
    #     2~3 条的小批量直接并行跑 —— 少一层调度（领导再 spawn 组员）、少一轮组内开会/验收，
    #     实测把 2 个复核任务套成 2 个组后两位领导都卡死 550 秒。
    #   · 主智能体可传 auto_leads=false 显式关掉自动建组。
    # ★ 2026-12-24（省钱版 eco）：不自动收编中层领导 —— 平铺直接并行跑
    # ★ 2026-12-25（用户要求 · 中层按需）：**默认不再自动收编中层领导** ——
    #   只有主智能体显式传 auto_leads=true（认为任务复杂、需要中层协调）时才建组；
    #   eco 模式永远不加。
    # ★ 2026-12-25 16:00（用户要求 · 放宽中层分配）：不再要求显式 auto_leads=true ——
    #   默认按规模自动判定（≥4 条平铺任务，或 ≥3 条且规模非 small → 建组）；
    #   显式传 auto_leads=false 可关掉；2 条及以下不套中层领导（别什么事都要中层）；eco 模式不建组。
    if not _lead and args.get("auto_leads") is not False and not collab_eco_mode():
        try:
            _sz0 = assess_task_size(" ".join(str(s.get("task") or "") for s in specs))
        except Exception:                                       # noqa: BLE001
            _sz0 = "small"
        # ★ 注意：specs 里 tier 默认就是 "member"（不是显式指定）→ 不能拿 tier 判「已指定」；
        #   只有**显式给了 group**（或 tier=lead 会自带 group）才算主智能体自己排好了分组。
        _has_tier = any(str(sp.get("group") or "").strip() for sp in specs)
        # ★ 2026-12-25 19:50（用户要求 · 中层别乱分配）：不再按条数硬套 —— 只有「真需要协调」才建组：
        #   · 规模 large（任务重 / 多步 / 多产物）→ 建组
        #   · 规模 medium 且 ≥4 条 → 建组
        #   · ≥6 条（哪怕 small）→ 建组（条数太多本身就要有人协调）
        #   · 其余（small 的 3~5 条小活）→ 直接并行，不套中层领导
        _need_wrap = (not _has_tier) and should_wrap_leads(len(specs), _sz0)
        if _need_wrap and not any(
                str(sp.get("tier") or "") == "lead" for sp in specs):
            _n0 = len(specs)
            specs = auto_wrap_leads(specs, _sz0)
            _classify_specs_vis(specs)          # 自动收编出来的中层领导也补一遍可见性
            _auto_lead_note = ("\n【自动建组】任务规模=%s，主智能体给的是 %d 条平铺任务 → "
                               "已自动收编为 %d 位中层领导（%s），由他们各自 spawn 组员。"
                               % (_sz0, _n0, len(specs),
                                  "、".join("%s→%s" % (sp["name"], sp.get("group"))
                                            for sp in specs)))

    # ★ 2026-12-20（用户报 bug：主智能体没下指令，被撤下的旅行员工又「自己」动起来）：
    #   实测是 spawn_subagents 把「上一轮已撤下的旧员工 + 一模一样的旧任务」整包重派了
    #   （21:26:54 / 21:45:07 两次）。这里拦一道：全部 spec 都是这种复读 → 拒绝，要求按本轮任务重写。
    try:
        from . import collab_room as _cr_rp
        _by = {str(m.get("name") or ""): m for m in _cr_rp.roster() if m.get("name")}
        def _body_of(s):
            t = str(s or "").strip()
            if t.startswith("【所有子任务共同约束"):
                i = t.find("\n\n")
                if i > 0:
                    return t[i + 2:].strip()
            return t

        _replay = []
        for sp in specs:
            _old = _body_of((_by.get(sp["name"]) or {}).get("task"))
            _new = _body_of(sp.get("task"))
            # ★ 复核员指出：直接比 task 前 80 字会被 shared 前缀占满 → 正常重新派活也被误拦。
            #   这里剥掉「共同约束」前缀，只比任务正文前 60 字。
            if _cr_rp.is_cancelled(sp["name"]) and _old and _new and _old[:60] == _new[:60]:
                _replay.append(sp["name"])
        if _replay and len(_replay) == len(specs):
            return ("[spawn_subagents] 拦下：这批 %s 全是上一轮**已被撤下**的旧员工，任务文本也和旧的"
                    "一字不差 —— 这是复读旧派活，不是本轮的新分工。请按本轮任务重新想：要不要派人、"
                    "派谁、各自的 task / deliverable 重新写。" % "、".join(_replay))
    except Exception:                                       # noqa: BLE001
        logger.debug("subagent 复读旧派活拦截失败", exc_info=True)

    # ★ 2026-12-22（用户要求）：员工只「偷听」这一批开工之后用户说的话
    run_t0 = time.time()

    # ★ 2026-12-22（用户要求）：**新任务一开，上一轮员工强制清零** ——
    #   记下本轮的「任务世代号」；新任务开始时 collab_room.session_reset() 会把号 +1，
    #   旧线程一旦发现号变了：不再调模型、不再写协作室、不再把自己加回在岗名单。
    try:
        from . import collab_room as _cr_gen
        run_gen = int(_cr_gen.room_gen())
        # ★ 2026-12-20（用户要求）：老板点「终止/暂停」→ 子智能体**停下并待机**（不撤下）。
        #   开工时记下 stop 世代号；中途变了就停手，但名单里还在（不调 cancel、不删名）。
        #   （用 getattr 取：静态检查器的旧快照里还没有这个新函数，会误报 missing-attr）
        run_stop = int(getattr(_cr_gen, "stop_epoch", lambda: 0)())
    except Exception:                                       # noqa: BLE001
        run_gen = 0
        run_stop = 0

    def _alive(name=None):
        """本轮还活着吗？name 给了 → 还要查「这位员工有没有被撤下」。

        ★ 2026-12-20（用户报 bug：名单只剩 1 位，协作室却有 4 个被撤下的员工还在跑）：
          撤下员工（prune_members / sweep_active / prune_active）会记一条「取消」时间戳；
          该员工的线程看到 is_cancelled → 立刻停手，不再写协作室、不再调模型。
        """
        try:
            from . import collab_room as _cr_g2
            if int(_cr_g2.room_gen()) != run_gen:
                return False
            # ★ 2026-12-20（用户要求）：老板点了「终止/暂停」→ 停下待机（**不撤下**、名单里还在）
            if int(getattr(_cr_g2, "stop_epoch", lambda: 0)()) != run_stop:
                return False
            if name and int(_cr_g2.cancel_seq(name)) > int(_seq0.get(name, 0)):
                return False        # 开工之后被撤下过 → 停（重新上岗也不复活老线程）
            return True
        except Exception:                                   # noqa: BLE001
            return True

    # ---- 名字唯一化（deps / send_to 都按名字引用）----
    cnt = {}
    for sp in specs:
        nm = sp["name"]
        if nm in cnt:
            cnt[nm] += 1
            sp["name"] = "%s(%d)" % (nm, cnt[nm])
        else:
            cnt[nm] = 1
        sp["key"] = sp["name"]

    # ★ 2026-12-20（复核员指出）：只比时间戳不行 —— 员工重新上岗后，同一世代里的老线程会
    #   「复活」继续跑。这里在开工时记下每位员工的「撤下次数（seq）」，运行中 seq 变大 = 被撤下。
    try:
        from . import collab_room as _cr_s0
        _seq0 = {sp["name"]: int(_cr_s0.cancel_seq(sp["name"])) for sp in specs}
        # ★ 2026-12-20（复核员指出）：_room() 里用**字面名**发消息的（主智能体 / 监督员 /
        #   质检员 / 质检员（终检））不在 specs 里 → 不进 _seq0 → 若这个名字历史上被撤下过
        #   （cancel_seq > 0），_alive() 永远 False，这些消息会被静默丢掉（本轮 summary 丢失同源）。
        #   开工时把它们的当前 seq 也记成基线。
        for _lit in ("主智能体", "监督员", "质检员", "质检员（终检）"):
            _seq0.setdefault(_lit, int(_cr_s0.cancel_seq(_lit)))
    except Exception:                                       # noqa: BLE001
        _seq0 = {}

    # ★ 2026-12-21（用户要求）：员工名册跨轮保留 —— 同名 = 同一个人（颜色 / 角色 / 分工
    #   不因换一轮任务就重新分配、丢掉记忆）；同首字的不同员工按入职顺序取不同颜色。
    try:
        from . import collab_room as _cr_ro
        for sp in specs:
            _m = _cr_ro.upsert_member(
                sp["name"], role=sp.get("role") or "",
                task=clip_text(sp["task"], 160),
                deliverable=sp.get("deliverable") or "", gen=run_gen,
                group=sp.get("group") or "", lead=sp.get("lead") or "",
                tier=sp.get("tier") or "member")
            sp["color"] = str(_m.get("color") or "")
            # ★ 2026-12-23（分组调度）：一上岗就写「正在思考」状态（协作室分组详情实时可见）
            member_activity_set(sp["name"], doing="正在思考 / 规划下一步", state="run",
                                wait_for="", group=sp.get("group") or "",
                                lead=sp.get("lead") or "",
                                tier=sp.get("tier") or "member")
            # ★ 2026-12-22（用户要求）：主智能体「按需招人」—— 派到谁就把谁加进本轮在岗名单
            #   （带世代号：上一轮的旧线程加不回来）
            _cr_ro.add_active(sp["name"], gen=run_gen)
        live_add([sp["name"] for sp in specs])   # ★ 正在跑 → 记进 live 登记（team 并集用）
        # ★ 2026-12-23：新一轮 / 重新派活 → 清掉这些名字的旧「中止」标记，否则新线程一开工就被判停手
        clear_abort([sp["name"] for sp in specs])
    except Exception:                                       # noqa: BLE001
        logger.debug("subagent 名册登记失败", exc_info=True)

    notes = []
    for sp in specs:
        deps = []
        for d in sp["deps"]:
            k = _match_key(d, specs)
            if k and k != sp["key"] and k not in deps:
                deps.append(k)
            elif not k:
                notes.append("「%s」的依赖「%s」找不到对应子任务，已忽略" % (sp["name"], d))
        sp["deps"] = deps
        tg = []
        for d in sp["send_to"]:
            k = _match_key(d, specs)
            if k and k != sp["key"] and k not in tg:
                tg.append(k)
        sp["send_to"] = tg

    spec_by_key = {sp["key"]: sp for sp in specs}

    # ★ 2026-12-25（用户要求 · 横向协同硬机制）：同批 ≥2 人 → 给每个子智能体的任务正文末尾
    #   自动追加【横向协同契约（硬性）】：开工先跟交叉岗位交换关键假设（时间/点位顺序/预算/
    #   交通方式）、写清「我要谁给什么 / 我能给谁什么」、第一次回复给三行协同声明。
    #   零额外 LLM 调用（只是任务正文多几行）。
    if len(specs) >= 2:
        for _sp in specs:
            _prs = [(_x["name"], _x.get("role") or "") for _x in specs
                    if _x.get("key") != _sp.get("key")]
            _sp["task"] = (str(_sp.get("task") or "").rstrip() + "\n\n"
                           + collab_contract_text(_sp["name"], _prs))

    # ---- 审核参数 ----
    review_on = True
    review_rounds = 1
    review_criteria = ""
    rv = args.get("review")
    if isinstance(rv, bool):
        review_on = rv
    elif isinstance(rv, dict):
        review_on = bool(rv.get("enabled", True))
        review_criteria = clip_text(rv.get("criteria") or "", 400)
        try:
            review_rounds = max(0, min(6, int(rv.get("max_rounds", 1))))   # ★ 放宽：3 → 6 轮返工
        except Exception:                                   # noqa: BLE001
            review_rounds = 1
    elif isinstance(rv, str):
        review_on = rv.strip().lower() not in ("0", "false", "no", "off")
    # ★ 2026-12-25（用户要求）：不再强制开监督 —— 默认连监督员/质检员都不派（0 名），
    #   主智能体传 review.enabled=false / review=false 就照办（没有把关员工 = 没有审核）。
    #   （原来这里写死 review_on = True，现在尊重主智能体的安排。）
    review_on = bool(review_on)
    # ★ 2026-12-24（省钱版 eco）：不派监督员 / 质检员 —— 强制关闭审核（调用方传
    #   review.enabled=true / review=true 也无效），监督质检交主智能体自审。
    _eco_on = collab_eco_mode()
    if _eco_on:
        review_on = False

    emit_cb = ctx.get("emit_ui")
    board = ctx.get("subagent_board")
    if not isinstance(board, dict):
        board = {}
    lock = threading.Lock()
    tool_schemas = sub_tool_schemas(specs)
    # ★ 2026-12-23（分组调度）：中层领导用这组（含 LEAD_ALLOWED 的 schema）
    _lead_schemas = (sub_tool_schemas(specs, with_lead=True)
                     if any(str(sp.get("tier") or "") == "lead" for sp in specs)
                     else tool_schemas)
    # ★ 2026-12-24（省 token · eco）：满血版 12 条×900 字不变；省钱版降为 3 条×400 字
    #   （主对话历史只是共享上下文，3 条足够接上当前话题；每轮少约 9,000 字 ≈ 5,400 token）。
    # ★ 2026-12-25（用户要求 · 上下文瘦身）：两种模式都收紧为 3 条 × 300 字 ——
    #   子智能体单次请求必须 < 8k tokens，主对话历史只用来接上当前话题。
    history = history_msgs(ctx.get("history"), limit=3, per=300)
    stop_cb0 = ctx.get("should_stop")

    def stop_cb():
        """停止条件 = 用户喊停 或 本轮已被新任务取代（世代号变了）
        或 本批员工**全部被撤下**（名单里已经没他们了，不许再跑）。"""
        try:
            if callable(stop_cb0) and stop_cb0():
                return True
        except Exception:                                   # noqa: BLE001
            pass
        if not _alive():
            return True
        try:
            from . import collab_room as _cr_cb
            if specs and all(int(_cr_cb.cancel_seq(sp["name"])) > int(_seq0.get(sp["name"], 0))
                             for sp in specs):
                return True
        except Exception:                                   # noqa: BLE001
            pass
        return False

    def _stop_for(name):
        """这位员工自己的停止条件：整批停 或 他被撤下 或 被主智能体中止。"""
        def _f():
            if is_aborted(name):        # ★ 2026-12-23：主智能体 / 自动巡检主动中止
                return True
            if stop_cb():
                return True
            return not _alive(name)
        return _f

    # ★ 2026-12-25（用户要求 · 公共板）：谁已经往公共板写过（tell_peer 分享过 / 在公共板留过结论）
    #   —— 收工时没写过 → 由代码把最终结论自动补一条上公共板（硬钩子，见收工处）
    _pubw = {}

    # ★ 2026-12-20（用户要求，调度规则②）：**先把这一波的全部子任务写进进度板（排队中）**。
    with lock:
        for sp in specs:
            board[sp["id"]] = {"id": sp["id"], "name": sp["name"], "state": "queued",
                               "t": time.time(), "task": clip_text(sp["task"], 90),
                               "role": sp.get("role") or "",
                               "vis": sp.get("vis") or "public",      # ★ 可见性自动分级的结果
                               "group": sp.get("group") or ""}

    def _emit(ev):
        try:
            if callable(emit_cb):
                emit_cb(ev)
            elif isinstance(ui_events, list):
                ui_events.append(ev)
        except Exception:                                   # noqa: BLE001
            logger.debug("subagent emit 失败", exc_info=True)

    # ★ 2026-12-21（用户要求）：主智能体「实时协调 + 思考方案」事件流 —— 拆解方案 /
    #   谁完成了解锁了谁 / 质检打回重做 / 最终汇总，都作为一条「主智能体 · 协调」时间线
    #   实时推给前端，用户在沙箱侧栏里能像看终端一样看到主智能体怎么排兵布阵。
    def _coord(text, state="run", plan=None):
        ev = {"type": "subagent", "id": "main-coord", "name": "主智能体 · 协调",
              "role": "协调员", "state": state, "text": clip_text(text, 400),
              "coord": True}
        if plan:
            ev["plan"] = clip_text(plan, 1200)
        _emit(ev)

    # ★ 2026-12-21（用户要求）：协作室（类似微信群）—— 派活 / 接到任务 / 交差 / 传话 /
    #   质检 / 收尾 全部写成群消息（data/sandbox/room.jsonl），前端「💬 协作室」页签实时显示。
    def _room(sender, role, text, kind="msg", to="", color="", meta=None):
        if not _alive(sender):      # 本轮已被新任务取代 / 该员工已被撤下 → 不许再往协作室写
            return
        try:
            from . import collab_room as _cr
            # ★ 2026-12-21：带 gen_guard —— 落盘前在锁内再校验一次世代号，
            #   消除「_alive() 通过后、写入前被新任务 session_reset」的竞态窗口
            _cr.post(sender, role, text, kind=kind, to=to, color=color, meta=meta,
                     gen_guard=run_gen)
        except Exception:                                   # noqa: BLE001
            logger.debug("collab_room 写入失败", exc_info=True)

    # ★ 2026-12-22（用户要求）：协作室**实时流式** —— 思考过程边想边写，同一条消息实时变长
    def _room_stream(sender, role, text, kind="think", color="", scope=""):
        if not _alive(sender):
            return
        try:
            from . import collab_room as _cr
            _cr.stream_chunk(sender, role, text, kind=kind, color=color, scope=scope)
        except Exception:                                   # noqa: BLE001
            logger.debug("collab_room 流式写入失败", exc_info=True)

    # ★ 2026-12-25（用户要求 · 可见性自动分级落审计）：派工时自动判出的 public / group 往协作室记一条
    #   （kind="visibility"，极短 ≤120 字）—— 老板和同伴一眼看得到谁进了公共板、谁只在本组。
    try:
        for sp in specs:
            if str(sp.get("vis") or "") not in ("public", "group"):
                continue
            _vhit = "、".join(sp.get("vis_hits") or [])[:40]
            _vmsg = clip_text("👁 %s → %s（%s）" % (sp.get("name") or "?",
                                                    sp["vis"], _vhit), 120)
            _room("系统", "协调", _vmsg, kind="visibility")
    except Exception:                                       # noqa: BLE001
        logger.debug("可见性审计写协作室失败", exc_info=True)

    # ★ 2026-12-22（用户要求）：子智能体**主动找主智能体对话**（多轮）——
    #   员工有想法 / 拿不准 / 想改做法时调 tell_main 说一句，主智能体当场思考并回复
    #   （授权 / 修正 / 补充约束），员工按主智能体的回复继续执行（最终执行听主智能体的）。
    @_utag("sub-aux")
    def _tell_main(spec, msg):
        if not _alive(spec.get("name")):
            return "（该员工已被撤下，不再发言）"      # ★ 复核员指出：被撤下的线程不许借「主智能体」名义写群
        t = clip_text(msg, 400)
        if not t:
            return "（tell_main：没有给 message）"
        try:
            _room(spec["name"], spec.get("role") or "成员",
                  "→ 对主智能体说：" + clip_text(t, 300), kind="dm", to="主智能体",
                  color=spec.get("color") or "")
        except Exception:                                   # noqa: BLE001
            logger.debug("tell_main 写群消息失败", exc_info=True)
        reply = ""
        try:
            from . import deepseek_client as _ds
            _sys = ("你是主智能体（项目负责人），手下员工「%s」（%s）主动来跟你说话。"
                    "请当场回复：认可 / 修正 / 补充约束 / 授权继续，语气干脆，"
                    "不超过 80 字，不要 Markdown。" % (spec["name"], spec.get("role") or "成员"))
            _ut = ("【总任务】%s\n【他的分工】%s（交付：%s）\n【他跟你说的】%s\n请回复他。"
                   % (clip_text(shared_text or specs[0]["task"], 200),
                      clip_text(spec["task"], 160),
                      clip_text(spec.get("deliverable") or "-", 80), t))
            _acc = []
            for _k, _v in _ds.chat_stream_with_tools(
                    [{"role": "user", "content": _ut}], _DEFAULT_MODEL, api_key, [],
                    lambda _n, _a: "（主智能体回复员工不需要调用工具）",
                    max_rounds=1, temperature=0.3, max_tokens=300, thinking=False,
                    system_prompt=_sys,
                    should_stop=stop_cb if callable(stop_cb) else None):
                if _k == "content" and _v:
                    _acc.append(str(_v))
            reply = clip_text("".join(_acc), 300)
        except Exception:                                   # noqa: BLE001
            logger.debug("tell_main 主智能体回复失败", exc_info=True)
        if not reply:
            reply = "（主智能体没回上，按你当前的理解继续；做完在结论里说明。）"
        try:
            _room("主智能体", "协调", "→ 对「%s」说：%s" % (spec["name"], clip_text(reply, 300)),
                  kind="dm", to=spec["name"])
            _coord("员工「%s」来跟我说话，我回复：%s" % (spec["name"], clip_text(reply, 120)),
                   state="run")
        except Exception:                                   # noqa: BLE001
            logger.debug("tell_main 回写失败", exc_info=True)
        return "【主智能体的回复（授权 / 修正 —— 按它执行）】" + reply

    # ★ 2026-12-31（用户要求）：子智能体之间**自由交流信息**（不只是开会定方案）——
    #   要内容 / 问进展 / 分享发现 → 调 tell_peer，对方当场回一句；这条同时进对方收件箱。
    def _cross_peer(nm, me_spec):
        """★ 2026-12-23（用户要求）：**跨组**找人 —— 先在本批 specs 里找，找不到就去协作室
        在岗名单（team）里找（别的组 / 别的领导 / 监督员 / 质检员 都能找到）。
        返回 dict（带 _cross 标记：是不是跨组），找不到 → None。"""
        k = _match_key(nm, specs)
        if k and k != me_spec.get("key"):
            p = dict(spec_by_key[k])
            p["_cross"] = (str(p.get("group") or "") != str(me_spec.get("group") or ""))
            return p
        try:
            from . import collab_room as _crx
            for m in (_crx.team() or []):
                mn = str(m.get("name") or "")
                if mn and mn == str(nm or "") and mn != "主智能体":
                    return {"name": mn, "role": m.get("role") or "成员",
                            "task": m.get("task") or "",
                            "deliverable": m.get("deliverable") or "",
                            "group": m.get("group") or "",
                            "key": "x:" + mn, "_cross": True}
        except Exception:                                   # noqa: BLE001
            logger.debug("跨组查找失败", exc_info=True)
        return None

    @_utag("sub-aux")
    def _tell_peer(spec, to_names, msg):
        if not _alive(spec.get("name")):
            return "（该员工已被撤下，不再发言）"
        t = clip_text(msg, 400)
        if not t:
            return "（tell_peer：没有给 message）"
        _pubw[str(spec.get("name") or "")] = True      # ★ 已往公共板写过（分享给同伴了）
        names = to_names if isinstance(to_names, (list, tuple)) else [to_names]
        peers = []
        for nm in names:
            p = _cross_peer(nm, spec)
            if p and all(x["name"] != p["name"] for x in peers):
                peers.append(p)
        if not peers:
            return ("（tell_peer：没找到你说的同伴；同批伙伴有：%s；全在岗名单：%s）"
                    % ("、".join(s["name"] for s in specs if s["key"] != spec["key"])[:160] or "无",
                       "、".join(m.get("name") or "" for m in _on_duty_members())[:160] or "无"))
        out = []
        for p in peers:
            try:
                _ik = str(p.get("key") or "")
                if _ik.startswith("x:"):
                    # ★ 2026-12-23（复核指出）：跨组同伴不在本批 specs 里，没有本地收件箱 ——
                    #   不能往 "x:"+名字 塞（没人读，成孤儿）→ 走全局指令队列，
                    #   对方下一次调完工具就会看到「跨组来信」。
                    push_directive(p["name"], "【跨组来信 · 来自 %s（%s）】%s"
                                   % (spec["name"], spec.get("role") or "成员",
                                      clip_text(t, 300)))
                else:
                    with lock:
                        inboxes.setdefault(_ik, []).append({
                            "from": spec["name"], "text": t, "t": time.time()})
            except Exception:                               # noqa: BLE001
                logger.debug("tell_peer 投递收件箱失败", exc_info=True)
            rep = ""
            try:
                from . import deepseek_client as _ds
                _sys = ("你是子智能体「%s」（%s）。同伴「%s」直接来问你 / 给你分享信息。"
                        "请当场回一句：你要的内容 / 你的进展 / 你的看法（≤80 字，不要 Markdown）。"
                        % (p["name"], p.get("role") or "成员", spec["name"]))
                _ut = ("【同伴「%s」说】%s\n【你的分工】%s（交付：%s）\n请回复他。"
                       % (spec["name"], t, clip_text(p["task"], 160),
                          clip_text(p.get("deliverable") or "-", 60)))
                _acc = []
                for _k, _v in _ds.chat_stream_with_tools(
                        [{"role": "user", "content": _ut}], _DEFAULT_MODEL, api_key, [],
                        lambda _n, _a: "（回同伴一句话不需要调用工具）",
                        max_rounds=1, temperature=0.3, max_tokens=220, thinking=False,
                        system_prompt=_sys,
                        should_stop=stop_cb if callable(stop_cb) else None):
                    if _k == "content" and _v:
                        _acc.append(str(_v))
                rep = clip_text("".join(_acc), 300)
            except Exception:                               # noqa: BLE001
                logger.debug("tell_peer 对方回复失败", exc_info=True)
            if not rep:
                rep = "（对方没回上；信息已放进他的收件箱，他下一步会看到）"
            try:
                _xg = bool(p.get("_cross"))
                _pfx = "【跨组】" if _xg else ""
                _xm = {"cross_group": True} if _xg else None
                _room(spec["name"], spec.get("role") or "成员",
                      "%s→ 对「%s」说：%s" % (_pfx, p["name"], clip_text(t, 200)),
                      kind="dm", to=p["name"], color=spec.get("color") or "", meta=_xm)
                _room(p["name"], p.get("role") or "成员",
                      "%s→ 回「%s」：%s" % (_pfx, spec["name"], clip_text(rep, 200)),
                      kind="dm", to=spec["name"], color=p.get("color") or "", meta=_xm)
            except Exception:                               # noqa: BLE001
                logger.debug("tell_peer 写协作室失败", exc_info=True)
            out.append("【%s 回你】%s" % (p["name"], rep))
        return "【已和同伴直接交流】\n" + "\n".join(out)

    # ★ 2026-12-24（用户要求）：子智能体之间可以随时开会（主智能体可以不在场）——
    #   任意两个 / 多个智能体都能协同开会交流；涉及关键步骤 / 关键改变 → ask_main=true
    #   会议结论自动请示主智能体。
    def _meet(spec, topic, with_names, message, ask_main=False, rounds_in=None):
        if not _alive(spec.get("name")):
            return "（该员工已被撤下，不再开会）"      # ★ 复核员指出：被撤下的线程不许借开会写群
        topic = clip_text(topic, 60) or "临时讨论"
        msg = clip_text(message, 300)
        names = [str(x) for x in (with_names or []) if str(x).strip()]
        peers = []
        for nm in names:
            p = _cross_peer(nm, spec)
            if p and all(x["name"] != p["name"] for x in peers):
                peers.append(p)
        _is_cross = any(bool(p.get("_cross")) for p in peers)
        host = spec["name"]
        try:
            from . import collab_room as _cr
        except Exception:                                   # noqa: BLE001
            return "（开会失败：协作室不可用）"
        if not peers:
            # 没点名同伴 → 找主智能体开会（主智能体在场）
            try:
                mid = _cr.meeting_start(topic, [], host=host)
                _cr.meeting_say(mid, host, spec.get("role") or "成员", msg or "（发起讨论）")
            except Exception:                               # noqa: BLE001
                mid = ""
                logger.debug("子智能体请主智能体开会失败", exc_info=True)
            rep = _tell_main(spec, "【开会请示】%s：%s" % (topic, msg or "想跟你确认一下做法"))
            try:
                if mid:
                    _cr.meeting_say(mid, "主智能体", "主持人", clip_text(rep, 300))
                    _cr.meeting_end(mid, clip_text(rep, 200) or "按主智能体的回复执行。")
            except Exception:                               # noqa: BLE001
                logger.debug("子智能体请主智能体开会收尾失败", exc_info=True)
            return "【主智能体的回复（按它执行）】" + rep
        # ★ 2026-12-31（用户要求）：子智能体之间的会**也要多轮**（默认 2 轮，最多 4 轮）——
        #   每轮接着上一轮大家说的继续讨论，发言带轮次，协作室会议卡片里能看到第几轮
        try:
            _rounds = max(1, min(4, int(rounds_in or 2)))
        except Exception:                                   # noqa: BLE001
            _rounds = 2
        try:
            mid = _cr.meeting_start(topic, [p["name"] for p in peers], host=host,
                                    max_rounds=_rounds, cross_group=_is_cross)
            _cr.meeting_say(mid, host, spec.get("role") or "成员",
                            msg or "（发起讨论）", round=1)
        except Exception:                                   # noqa: BLE001
            logger.debug("子智能体小组会开启失败", exc_info=True)
            return "（开会失败）"

        _hist = ["%s：%s" % (host, msg or "（发起讨论）")]

        @_utag("meet")
        def _host_say(rd):
            """发起人回应本轮大家说的（拍板 / 追问）→ 下一轮接着讨论。"""
            try:
                from . import deepseek_client as _ds
                _sys = ("你是子智能体「%s」（%s），你召集了「%s」这场会。用 1~2 句话（≤60 字）"
                        "回应大家刚才说的（拍板 / 补充 / 追问），不要 Markdown。"
                        % (host, spec.get("role") or "成员", topic))
                _ut = ("【议题】%s\n【大家刚才说的】\n%s\n请回应。"
                       % (topic, "\n".join(_hist[-8:])))
                _acc = []
                for _k, _v in _ds.chat_stream_with_tools(
                        [{"role": "user", "content": _ut}], _DEFAULT_MODEL, api_key, [],
                        lambda _n, _a: "（开会不需要调用工具）", max_rounds=1,
                        temperature=0.4, max_tokens=200, thinking=False,
                        system_prompt=_sys,
                        should_stop=stop_cb if callable(stop_cb) else None):
                    if _k == "content" and _v:
                        _acc.append(str(_v))
                _t2 = clip_text("".join(_acc), 200) or "（没补充）"
                _cr.meeting_say(mid, host, spec.get("role") or "成员", _t2, round=rd)
                _hist.append("%s：%s" % (host, clip_text(_t2, 100)))
            except Exception:                               # noqa: BLE001
                logger.debug("子智能体开会发起人回应失败", exc_info=True)

        for _rd in range(1, _rounds + 1):
            _h_now = "\n".join(_hist[-8:])
            _rs = {}

            @_utag("meet")
            def _peer_say(peer, _rd=_rd, _h_now=_h_now, _rs=_rs):
                try:
                    from . import deepseek_client as _ds
                    _sys = ("你是子智能体「%s」（%s），正在和同伴「%s」开会（第 %d 轮），议题「%s」。"
                            "用 1~2 句话（不超过 100 字）说说你的看法 / 补充 / 提醒，"
                            "要接着上一轮大家说的往下说，不要 Markdown。"
                            % (peer["name"], peer.get("role") or "成员", host, _rd, topic))
                    _ut = ("【议题】%s\n【前几轮 / 上一轮大家说的】\n%s\n【你的分工】%s（交付：%s）\n"
                           "请在第 %d 轮发言。"
                           % (topic, _h_now or "（刚开始）", clip_text(peer["task"], 160),
                              clip_text(peer.get("deliverable") or "-", 60), _rd))
                    _acc = []
                    for _k, _v in _ds.chat_stream_with_tools(
                            [{"role": "user", "content": _ut}], _DEFAULT_MODEL, api_key, [],
                            lambda _n, _a: "（开会不需要调用工具）", max_rounds=1,
                            temperature=0.4, max_tokens=200, thinking=False,
                            system_prompt=_sys,
                            should_stop=stop_cb if callable(stop_cb) else None):
                        if _k == "content" and _v:
                            _acc.append(str(_v))
                    _txt = clip_text("".join(_acc), 200) or "（没意见，按提议做）"
                    _rs[peer["name"]] = _txt
                    _cr.meeting_say(mid, peer["name"], peer.get("role") or "成员",
                                    _txt, round=_rd)
                except Exception:                           # noqa: BLE001
                    logger.debug("子智能体开会同伴发言失败", exc_info=True)

            _ths = [_spawn_child(_peer_say, (p,), label="同伴会:%s" % p["name"]) for p in peers]
            for _t in _ths:
                _t.join(timeout=40)
            for p in peers:
                _hist.append("%s：%s" % (p["name"], clip_text(_rs.get(p["name"]) or "（没发言）", 100)))
            if _rd < _rounds:
                _host_say(_rd)
        _all = [host] + [p["name"] for p in peers]
        try:
            _cr.meeting_end(mid, "达成一致：按上面 %d 轮讨论执行（发起人：%s；参与：%s）"
                            % (_rounds, host, "、".join(_all)), sender=host,
                            agreed=True, success=True)
        except Exception:                                   # noqa: BLE001
            logger.debug("子智能体小组会收尾失败", exc_info=True)
        # 会议结论进每个参与者的收件箱（他们下一步就能读到）
        try:
            with lock:
                for p in peers:
                    inboxes.setdefault(p["key"], []).append({
                        "from": "会议「%s」" % topic,
                        "text": "%s 发起：%s" % (host, msg or "（见协作室会议记录）"),
                        "t": time.time()})
        except Exception:                                   # noqa: BLE001
            logger.debug("子智能体会议结论投递失败", exc_info=True)
        if ask_main:
            rep = _tell_main(spec, "【关键改变请示】我和 %s 开了会「%s」，结论：%s"
                             % ("、".join(p["name"] for p in peers), topic, msg or "-"))
            return ("【会议结论】已和 %s 开会（主智能体不在场）；【已请示主智能体】%s"
                    % ("、".join(p["name"] for p in peers), rep))
        return ("【会议结论】已和 %s 开会（主智能体不在场），按讨论执行。"
                % "、".join(p["name"] for p in peers))

    # ★ 2026-12-26（用户要求）：计划是**活的**，不是定死就不改 ——
    #   ① propose：子智能体觉得自己的做法比主智能体的计划更周到 → 请示主智能体；
    #      主智能体同意就**放行实施**，并把新做法写进计划（spec + 进度板 + 协作室 + 通知同伴）。
    #   ② report_blocker：任务碰壁（卡住 / 做不到 / 连续失败）→ 上报主智能体，
    #      主智能体**重新思考**：换做法（replan）/ 召集同伴一起开会解决（meet）/ 降级交付（accept）。
    @_utag("sub-aux")
    def _ask_main_json(sys_txt, user_txt, max_tokens=420):
        """问主智能体一次、要它回 JSON；失败回 {}。"""
        _acc = []
        try:
            from . import deepseek_client as _ds
            for _k, _v in _ds.chat_stream_with_tools(
                    [{"role": "user", "content": user_txt}], _DEFAULT_MODEL, api_key, [],
                    lambda _n, _a: "（裁决不需要调用工具）",
                    max_rounds=1, temperature=0.2, max_tokens=max_tokens, thinking=False,
                    system_prompt=sys_txt,
                    should_stop=stop_cb if callable(stop_cb) else None):
                if _k == "content" and _v:
                    _acc.append(str(_v))
        except Exception:                                       # noqa: BLE001
            logger.debug("主智能体裁决调用失败", exc_info=True)
        return _parse_json_obj("".join(_acc)) or {}

    def _apply_plan(spec, new_task="", new_deliverable="", why="", notify=None):
        """主智能体放行 / 重新思考后：把新做法写进计划（spec + 进度板），并通知相关同伴。"""
        ch = []
        _nt = clip_text(new_task, 400)
        _nd = clip_text(new_deliverable, 200)
        if _nt and _nt != (spec.get("task") or ""):
            spec["task"] = _nt
            ch.append("任务指令")
        if _nd and _nd != (spec.get("deliverable") or ""):
            spec["deliverable"] = _nd
            ch.append("交付要求")
        if not ch:
            return ""
        with lock:
            b = board.get(spec["id"])
            if isinstance(b, dict):
                if _nt:
                    b["task"] = clip_text(_nt, 90)
                if _nd:
                    b["deliverable"] = clip_text(_nd, 120)
                board[spec["id"]] = b
        # 通知相关同伴：主智能体点名的 + 原本 send_to 的
        _tg = list(notify or []) + list(spec.get("send_to") or [])
        _seen = set()
        for nm in _tg:
            k = _match_key(nm, specs)
            if not k or k == spec["key"] or k in _seen:
                continue
            _seen.add(k)
            try:
                with lock:
                    inboxes.setdefault(k, []).append({
                        "from": "主智能体 · 计划变更",
                        "text": "「%s」的做法已调整：%s" % (
                            spec["name"], clip_text(why or spec["task"], 220)),
                        "t": time.time()})
            except Exception:                               # noqa: BLE001
                logger.debug("计划变更通知投递失败", exc_info=True)
        try:
            _room("主智能体", "协调",
                  "已放行「%s」的做法调整（%s 已更新）：%s"
                  % (spec["name"], "、".join(ch), clip_text(why or spec["task"], 160)),
                  kind="dm", to=spec["name"])
            _coord("计划已更新：「%s」的%s按主智能体批准的新做法执行"
                   % (spec["name"], "、".join(ch)), state="run")
        except Exception:                                       # noqa: BLE001
            logger.debug("计划更新回写失败", exc_info=True)
        return "、".join(ch)

    def _propose(spec, content, new_task="", new_deliverable="", meet=False):
        t = clip_text(content, 400)
        if not t:
            return "（propose：没有给 content —— 说清你的做法为什么更周到）"
        nt = clip_text(new_task, 400)
        nd = clip_text(new_deliverable, 200)
        _room(spec["name"], spec.get("role") or "成员",
              "→ 请示主智能体（提议改做法）：" + clip_text(t, 260), kind="dm", to="主智能体",
              color=spec.get("color") or "")
        _all = "、".join(sp["name"] for sp in specs if sp["key"] != spec["key"]) or "（无）"
        _sys = ("你是主智能体（项目负责人）。手下员工「%s」（%s）觉得自己的做法比原定计划更周到，"
                "来请示你。你可以同意放行（同意就按他的新做法改计划，不必死守原计划），"
                "也可以只同意一部分或驳回。只输出 JSON，不要 Markdown："
                "{\"approve\": true/false, \"reply\": \"对员工说的话（≤70字）\", "
                "\"new_task\": \"放行后他的新任务指令（≤120字，可留空=按他的提议）\", "
                "\"new_deliverable\": \"新的交付要求（可留空）\", "
                "\"notify\": [\"要同步的同伴名字\"], \"meet\": true/false}"
                % (spec["name"], spec.get("role") or "成员"))
        _ut = ("【总任务】%s\n【他的原分工】%s\n【原交付要求】%s\n【他的提议】%s\n"
               "【他想要的新做法】%s\n【其他同伴】%s\n请裁决。"
               % (clip_text(shared_text or specs[0]["task"], 240),
                  clip_text(spec["task"], 220), clip_text(spec.get("deliverable") or "-", 100),
                  t, nt or "（按他的提议）", _all))
        d = _ask_main_json(_sys, _ut)
        rep = clip_text(d.get("reply") or "", 300)
        if not d:
            rep = "（主智能体没回上：先按原计划做，把你的想法写进结论）"
            _room("主智能体", "协调", "→ 对「%s」说：%s" % (spec["name"], rep),
                  kind="dm", to=spec["name"])
            return "【主智能体的回复】" + rep
        if not d.get("approve"):
            rep = rep or "先按原计划做。"
            _room("主智能体", "协调", "→ 对「%s」说（未放行）：%s" % (spec["name"], rep),
                  kind="dm", to=spec["name"])
            _coord("员工「%s」提议改做法，我没同意：%s" % (spec["name"], clip_text(rep, 120)),
                   state="run")
            return "【主智能体未放行 —— 按原计划执行】" + rep
        # 同意 → 放行：把新做法写进计划
        _nt = nt or clip_text(d.get("new_task") or "", 400)
        if not _nt:
            _nt = clip_text((spec.get("task") or "") + "　【主智能体已批准调整】" + t, 400)
        _nd = nd or clip_text(d.get("new_deliverable") or "", 200)
        _why = "%s → 新做法：%s" % (t, _nt)
        ch = _apply_plan(spec, _nt, _nd, _why, notify=d.get("notify"))
        try:
            _room("主智能体", "协调", "→ 对「%s」说（已放行 ✓）：%s" % (spec["name"], rep or "同意。"),
                  kind="dm", to=spec["name"])
        except Exception:                                       # noqa: BLE001
            logger.debug("放行回写失败", exc_info=True)
        out = ("【主智能体已放行 ✓ 按新做法执行】%s\n【计划已更新（%s）】新做法：%s"
               % (rep or "同意。", ch or "任务指令", clip_text(spec["task"], 280)))
        # 主智能体认为需要让同伴知道 → 开一场同步会
        if meet or d.get("meet"):
            _wm = list(d.get("notify") or []) or list(spec.get("send_to") or [])
            if not _wm:
                _wm = [sp["name"] for sp in specs if sp["key"] != spec["key"]][:3]
            if _wm:
                try:
                    _mr = _meet(spec, "方案变更同步", _wm,
                                "主智能体已批准：%s → %s" % (clip_text(t, 120), clip_text(_nt, 140)))
                    out += "\n【方案同步会】" + clip_text(_mr, 300)
                except Exception:                               # noqa: BLE001
                    logger.debug("方案变更同步会失败", exc_info=True)
        return out

    def _blocker(spec, problem, tried=""):
        p = clip_text(problem, 400)
        if not p:
            return "（report_blocker：没有给 problem —— 说清卡在哪、为什么做不下去）"
        tr = clip_text(tried, 300)
        _room(spec["name"], spec.get("role") or "成员",
              "⚠ 碰壁上报：" + clip_text(p, 260), kind="dm", to="主智能体",
              color=spec.get("color") or "")
        _all = "、".join(sp["name"] for sp in specs if sp["key"] != spec["key"]) or "（无）"
        _sys = ("你是主智能体（项目负责人）。手下员工「%s」（%s）干活碰壁了，向你上报。"
                "请你重新思考并给一条出路，三选一：\n"
                "· replan：换一种做法 / 缩小范围 / 换工具 —— 填 new_task（他接下来怎么做，≤120字）\n"
                "· meet：需要和同伴一起商量 —— 填 meet_with（同伴名字）和 topic\n"
                "· accept：接受当前结果 / 降级交付 —— 填 new_deliverable\n"
                "只输出 JSON，不要 Markdown：{\"decision\": \"replan|meet|accept\", "
                "\"reply\": \"对员工说的话（≤70字）\", \"new_task\": \"...\", "
                "\"new_deliverable\": \"...\", \"meet_with\": [\"名字\"], \"topic\": \"...\"}"
                % (spec["name"], spec.get("role") or "成员"))
        _ut = ("【总任务】%s\n【他的分工】%s\n【交付要求】%s\n【碰壁情况】%s\n【已经试过】%s\n"
               "【其他同伴】%s\n请重新思考，给出路。"
               % (clip_text(shared_text or specs[0]["task"], 240), clip_text(spec["task"], 220),
                  clip_text(spec.get("deliverable") or "-", 100), p, tr or "（没说）", _all))
        d = _ask_main_json(_sys, _ut)
        if not d:
            rep = "（主智能体没回上：换一种做法再试；把卡住的地方写进结论）"
            _room("主智能体", "协调", "→ 对「%s」说：%s" % (spec["name"], rep),
                  kind="dm", to=spec["name"])
            return "【主智能体的回复】" + rep
        dec = str(d.get("decision") or "").strip().lower()
        rep = clip_text(d.get("reply") or "", 300)
        _nt = clip_text(d.get("new_task") or "", 400)
        _nd = clip_text(d.get("new_deliverable") or "", 200)
        _coord("员工「%s」碰壁上报（%s），我重新思考后：%s"
               % (spec["name"], clip_text(p, 80), rep or dec or "-"), state="run")
        try:
            _room("主智能体", "协调", "→ 对「%s」说（重新思考后）：%s" % (spec["name"], rep or dec or "-"),
                  kind="dm", to=spec["name"])
        except Exception:                                       # noqa: BLE001
            logger.debug("碰壁回复回写失败", exc_info=True)
        out = "【主智能体重新思考后的指示】" + (rep or dec or "换一种做法再试。")
        if dec == "meet":
            _wm = [str(x) for x in (d.get("meet_with") or []) if str(x).strip()]
            _keys = [k for k in (_match_key(x, specs) for x in _wm) if k and k != spec["key"]]
            if not _keys:
                _keys = [sp["key"] for sp in specs if sp["key"] != spec["key"]][:3]
            _wm2 = [spec_by_key[k]["name"] for k in _keys]
            if _wm2:
                try:
                    _mr = _meet(spec, clip_text(d.get("topic") or "碰壁求助", 60), _wm2,
                                "我卡在：%s；已经试过：%s" % (clip_text(p, 160), tr or "-"))
                    out += "\n【碰壁会商】" + clip_text(_mr, 300)
                except Exception:                               # noqa: BLE001
                    logger.debug("碰壁会商失败", exc_info=True)
        ch = _apply_plan(spec, _nt, _nd, "碰壁重规划：%s → %s" % (clip_text(p, 120), _nt or _nd))
        if ch:
            out += "\n【计划已更新（%s）】新做法：%s" % (ch, clip_text(spec["task"], 280))
        return out

    # ★ 2026-12-22（用户要求）：开会**自动触发**（不需要用户指示）——
    #   一开工主智能体就主持一场「开工会议」：员工各说一句自己的想法，主智能体当场裁决
    #   （采纳 / 修正 / 授权），会议内容**流式**写进协作室（kind=meeting / meeting_say / meeting_end），
    #   前端把同一场会折叠成一张卡片，点开就能看详细发言。
    # ★ 2026-12-22（用户要求）：**计划环节监督** —— 监督员是统一岗位：开工前先审一遍「计划」
    # ★ 2026-12-22：收件箱在 _plan_check 之前就要存在（计划监督的提醒要能压进去）
    inboxes = {}
    #   （任务 / 交付物 / 共同约束 / 依赖 / 谁交谁），漏项 / 矛盾 / 越权 / 不可验 → 写协作室
    #   「📋 计划提醒」并压进对应员工的收件箱（他开工第一步就能看到）；主智能体据此 revise。
    @_utag("supervise")
    def _plan_check():
        if not _alive():
            return
        _rvn = "监督员"
        # ★ 2026-12-22（复核员 P2）：不能用 live_add(["监督员"]) —— 多监督员分组时
        #   "监督员" 不是名册里的名字，会被当成幽灵成员塞进 team。这里直接写协作室（不走 _alive 检查）。
        try:
            from . import deepseek_client as _ds
            from . import collab_room as _cr
            _ls = []
            for sp in specs[:12]:
                _ls.append("· %s（%s）：%s ｜交付：%s%s%s" % (
                    sp["name"], sp.get("role") or "成员", clip_text(sp["task"], 160),
                    clip_text(sp.get("deliverable") or "-", 80),
                    (" ｜等：" + "、".join(sp["deps"])) if sp["deps"] else "",
                    (" ｜交：" + "、".join(sp["send_to"])) if sp["send_to"] else ""))
            _sys = ("你是「监督员」（计划环节）。主智能体刚排好分工，开跑前你先审一遍**计划**："
                    "① 有没有漏项 / 分工矛盾 / 重复劳动；② 交付物要求是否可验收（含糊、不可验证）；"
                    "③ 依赖 / 交接是否写清；④ 有没有员工会越权或跑偏。\n"
                    "只输出 JSON：{\"issues\": [{\"who\": \"员工名\", \"problem\": \"…\", \"fix\": \"…\"}]}；"
                    "没毛病就输出 {\"issues\": []}。")
            _ut = "【总任务】%s\n【共同约束】%s\n【分工】\n%s\n【验收标准】%s" % (
                clip_text(shared_text or (specs[0]["task"] if specs else ""), 300),
                clip_text(shared_text or "-", 300), "\n".join(_ls),
                clip_text(review_criteria or "-", 200))
            _acc = []
            for _k, _v in _ds.chat_stream_with_tools(
                    [{"role": "user", "content": _ut}], _DEFAULT_MODEL, api_key, [],
                    lambda _n, _a: "（计划监督不需要工具）", max_rounds=1,
                    temperature=0.2, max_tokens=500, thinking=False,
                    system_prompt=_sys,
                    should_stop=stop_cb if callable(stop_cb) else None):
                if _k == "content" and _v:
                    _acc.append(str(_v))
            _d = _parse_json_obj("".join(_acc))
            _iss = (_d or {}).get("issues") if isinstance(_d, dict) else None
            if not isinstance(_iss, list) or not _iss:
                _cr.post(_rvn, "监督员", "📋 计划审过：分工 / 交付物 / 依赖没发现漏项（开工前）",
                         kind="monitor")
                return
            _txts = []
            for it in _iss[:5]:
                if not isinstance(it, dict):
                    continue
                _who = clip_text(str(it.get("who") or ""), 20)
                _pb = clip_text(str(it.get("problem") or ""), 120)
                _fx = clip_text(str(it.get("fix") or ""), 120)
                _txts.append("「%s」%s → %s" % (_who or "全体", _pb or "-", _fx or "-"))
                _k2 = _match_key(_who, specs) if _who else None
                if _k2:
                    with lock:
                        inboxes.setdefault(_k2, []).append({
                            "from": "监督员（计划提醒）",
                            "text": "开工前计划提醒：%s。请按这个做：%s" % (_pb or "-", _fx or "-"),
                            "t": time.time()})
            if _txts:
                _cr.post(_rvn, "监督员", "📋 计划提醒（开工前）：" + "；".join(_txts), kind="review")
                _coord("计划环节监督提了 %d 条，我据此调整（或让员工按提醒做）。" % len(_txts),
                       state="run")
        except Exception:                                       # noqa: BLE001
            logger.debug("subagent 计划环节监督失败", exc_info=True)

    @_utag("meet")
    def _auto_meeting():
        if not _alive():            # 旧任务线程不再开新会
            return
        try:
            from . import collab_room as _cr
            _topic = clip_text(shared_text or specs[0]["task"], 50)
            _parts = [sp["name"] for sp in specs[:6]]
            _mid = _cr.meeting_start(_topic, _parts)
        except Exception:                                   # noqa: BLE001
            logger.debug("subagent 开会失败", exc_info=True)
            return
        try:
            for _sp in specs[:6]:
                _cr.meeting_say(
                    _mid, _sp["name"], _sp.get("role") or "成员",
                    "我的想法：%s%s" % (
                        clip_text(_sp["task"], 70),
                        ("（交付：%s）" % clip_text(_sp["deliverable"], 40))
                        if _sp.get("deliverable") else ""))
        except Exception:                                   # noqa: BLE001
            logger.debug("subagent 员工会议发言失败", exc_info=True)
        try:
            from . import deepseek_client as _ds
            _ls = ["· %s（%s）：%s" % (sp["name"], sp.get("role") or "成员",
                                      clip_text(sp["task"], 120)) for sp in specs[:6]]
            _sys = ("你是主智能体，正在主持开工会议。员工已经各说了一句自己的想法。"
                    "请你逐条点评员工的想法并当场裁决（采纳 / 修正 / 补充约束），最后给一句授权结论。"
                    "每行发言用「名字：内容」格式，名字用员工名或「主智能体」，"
                    "每行不超过 60 字，共 2~4 行，不要用 Markdown。")
            _ut = "【总任务】%s\n【分工】\n%s" % (
                clip_text(shared_text or specs[0]["task"], 300), "\n".join(_ls))
            _buf = {"s": ""}

            def _say_line(ln):
                ln = " ".join(str(ln or "").split()).strip(" -*·0123456789.")
                if not ln:
                    return
                sep = "：" if "：" in ln else (":" if ":" in ln else "")
                if not sep:
                    _cr.meeting_say(_mid, "主智能体", "主持人", ln)
                    return
                who, txt = ln.split(sep, 1)
                who = clip_text(who, 20)
                txt = clip_text(txt, 200)
                if not txt:
                    return
                _m = next((x for x in specs if x["name"] == who), None)
                if _m:
                    _cr.meeting_say(_mid, who, _m.get("role") or "成员", txt)
                else:
                    _cr.meeting_say(_mid, "主智能体", "主持人", txt)

            for _kind, _val in _ds.chat_stream_with_tools(
                    [{"role": "user", "content": _ut}], _DEFAULT_MODEL, api_key, [],
                    lambda _n, _a: "（开工会议不需要调用工具）",
                    max_rounds=1, temperature=0.3, max_tokens=500, thinking=False,
                    system_prompt=_sys,
                    should_stop=stop_cb if callable(stop_cb) else None):
                if _kind == "content" and _val:
                    _buf["s"] += str(_val)
                    while "\n" in _buf["s"]:
                        _ln, _buf["s"] = _buf["s"].split("\n", 1)
                        _say_line(_ln)
            if _buf["s"].strip():
                _say_line(_buf["s"])
            _cr.meeting_end(_mid, "按上面的裁决授权执行；执行中如有偏差，监督员会叫停纠正。")
        except Exception:                                   # noqa: BLE001
            logger.debug("subagent 开工会议流式裁决失败", exc_info=True)
            try:
                _cr.meeting_end(_mid, "按分工执行，执行中随时同步。")
            except Exception:                               # noqa: BLE001
                logger.debug("subagent 会议收尾失败", exc_info=True)

    # ★ 2026-12-23（复核员指出）：_plan_check / _auto_meeting 里是同步 LLM 调用，
    #   期间没有任何心跳 → 慢模型/重试时会被卡死判定误杀。这段也挂看门狗。
    _hb_stop0 = _hb_watchdog(board, lock, str((_subc or {}).get("id") or ""))
    try:
        try:
            if not collab_eco_mode() and _RVG:              # ★ 2026-12-25：没派监督员就不做计划审
                _plan_check()
        except Exception:                                   # noqa: BLE001
            logger.debug("subagent 计划环节监督失败", exc_info=True)
        try:
            _auto_meeting()
        except Exception:                                   # noqa: BLE001
            logger.debug("subagent 自动开会失败", exc_info=True)
    finally:
        try:
            _hb_stop0()
        except Exception:                                   # noqa: BLE001
            pass

    for _sp in specs:
        _room(_sp["name"], _sp.get("role") or "成员",
              "开始执行：" + clip_text(_sp["task"], 120), kind="task",
              color=_sp.get("color") or "")

    # ★ 2026-12-25（用户要求）：监督员按「工作量」派发 —— 不再 1 个子智能体配 1 个监督员。
    #   把每个子任务折算成「工作量单位」（任务描述 + 交付物的字数 ÷ 120，至少 0.5），
    #   再按总工作量决定派几个监督员（1~3 个）：
    #     · 只有 1~2 个子任务 → 1 个监督员盯全部
    #     · 工作量越大 → 组数越多（每名监督员大约扛 6 个单位）
    #   分组用「贪心均衡」：工作量大的先挑，放进当前最轻的那一组（各组负载尽量持平）。
    # ★ 2026-12-22（用户要求）：把关员工（监督员 / 质检员）的编制**由主智能体定**，不搞 1:1 ——
    #   · ★ 2026-12-25 16:00 起：默认各 1 名（一次先只派一个，不够再慢慢加）—— 显式写 0 才不派；
    #   · 编制红线：n≥2 时最多 ⌈n/2⌉ 名（绝不 1 个子智能体配 1 个监督员/质检员）；
    #   · 主智能体可在 review.supervisors / review.qc 里直接指定人数（整数或 "auto"）；
    #   · 运行中觉得忙不过来 → 用 adjust_staff 增派（见模块级 _STAFF）。
    def _staff_groups(kind, want=None):
        _n = len(specs)
        if not _n:
            return []
        base = "监督员" if kind == "rv" else "质检员"

        def _wl(sp):
            return max(0.5, (len(sp.get("task") or "")
                             + len(sp.get("deliverable") or "")) / 120.0)

        _wls = [_wl(sp) for sp in specs]
        _total = sum(_wls)
        # ★ 2026-12-25 16:00（用户要求）：监督员 / 质检员**默认各 1 名**（一次先只派一个，不够再慢慢加）——
        #   主智能体没写 review.supervisors / review.qc 时默认各派 1 名；
        #   显式写 0 = 这次不派（简单任务可省）；不够再用 adjust_staff 一个一个加。
        _auto = 1
        _cap = _n                                    # 上限：每个子任务最多配 1 名
        _g = _auto
        try:
            if want not in (None, "", "auto"):
                _g = int(want)
        except Exception:                                       # noqa: BLE001
            _g = _auto
        _g = max(0, min(_g, _cap))
        if _g <= 0:
            return []
        _order = sorted(range(_n), key=lambda i2: -_wls[i2])
        _buckets = [[] for _ in range(_g)]
        _loads = [0.0] * _g
        for i2 in _order:
            k = min(range(_g), key=lambda q: _loads[q])
            _buckets[k].append(i2)
            _loads[k] += _wls[i2]
        out = []
        for k in range(_g):
            if not _buckets[k]:
                continue
            nm = base if _g == 1 else "%s·%d组" % (base, k + 1)
            out.append({"name": nm, "specs": [specs[i2] for i2 in sorted(_buckets[k])]})
        return out

    _staff_want = {"rv": _STAFF_CFG.get("supervisors"), "qc": _STAFF_CFG.get("qc")}
    try:
        _STAFF_CFG.clear()          # ★ 2026-12-25：一次性 —— 用完即清，不带到下一次任务（默认始终 0）
    except Exception:                                       # noqa: BLE001
        pass
    if isinstance(rv, dict):
        # ★ 2026-12-25 16:00：显式写 0 也要生效（原来 `0 or ...` 会被默认值吃掉 → 变成 1 名）
        if rv.get("supervisors") is not None:
            _staff_want["rv"] = rv.get("supervisors")
        if rv.get("qc") is not None:
            _staff_want["qc"] = rv.get("qc")
    # ★ 2026-12-24（省钱版 eco）：不派监督员（监督交主智能体自审）
    # ★ 2026-12-25 16:00：review.enabled=false / review=false → 不派把关员工（不巡检、不审核）
    _RVG = [] if (_eco_on or not review_on) else _staff_groups("rv", _staff_want.get("rv"))
    _RV_NAME = {}
    for _g0 in _RVG:
        for _sp0 in _g0["specs"]:
            _RV_NAME[_sp0["key"]] = _g0["name"]

    def _rv_of(sp):
        """★ 2026-12-25（用户要求）：这个子智能体归哪个监督员管 —— 按工作量分组，不再每人一个。"""
        return _RV_NAME.get(sp["key"], "监督员")

    # ★ 2026-12-26（用户要求）：**质检员**（另一种员工）—— 只查「产物的效果」：
    #   功能完整性 / 美观 / 排版 / 颜色 / 布局 / 流畅度 / 图片有没有水印广告。
    #   监督员看模型状态（有没有跑偏），质检员看生成质量；**可以有多个**（按工作量 1~3 名）。
    # ★ 2026-12-24（省钱版 eco）：不派质检员（质检交主智能体自审）
    _QCG = [] if (_eco_on or not review_on) else _staff_groups("qc", _staff_want.get("qc"))
    _QC_NAME = {}
    for _g1 in _QCG:
        for _sp1 in _g1["specs"]:
            _QC_NAME[_sp1["key"]] = _g1["name"]

    def _qc_of(sp):
        """★ 2026-12-26（用户要求）：这个子智能体的产物归哪个质检员查。"""
        return _QC_NAME.get(sp["key"], "质检员")

    # ★ 2026-12-31（用户要求）：把「每位监督员 / 质检员分别盯哪几个子智能体」反查成名单 ——
    #   状态里要精确写出名字（不是只写「盯 3 个」）。
    _RV_TG = {g0["name"]: [x["name"] for x in g0["specs"]] for g0 in _RVG}
    _QC_TG = {g1["name"]: [x["name"] for x in g1["specs"]] for g1 in _QCG}

    # ★ 2026-12-22：把本轮把关员工的编制 / 映射挂到模块级，供 patrol_subagents（巡视）
    #   和 adjust_staff（增派）随时查看与调整。
    try:
        _STAFF.update({"run_gen": run_gen, "rv": [g0["name"] for g0 in _RVG],
                       "qc": [g0["name"] for g0 in _QCG],
                       "map_rv": _RV_NAME, "map_qc": _QC_NAME,
                       "board": board, "specs": [sp["name"] for sp in specs],
                       "since": time.time(), "extra": _STAFF.get("extra") or []})
    except Exception:                                       # noqa: BLE001
        logger.debug("_STAFF 登记失败", exc_info=True)

    _QC_LOG = []
    _QC_THREADS = []
    _QC_TOOLS = {"make_docx", "make_pptx", "make_xlsx", "edit_office",
                 "generate_image", "edit_image", "compose_images",
                 "composite_image", "cutout_image", "web_image_search"}
    _QC_SEEN = {}

    # ★ 2026-12-21：主智能体先亮出「作战方案」（谁并行 / 谁等谁 / 谁把结论交给谁 / 谁验收）
    try:
        _plan = []
        for sp in specs:
            _p = "· %s%s：%s" % (
                sp["name"], ("（%s）" % sp["role"]) if sp.get("role") else "",
                clip_text(sp["task"], 70))
            if sp["deps"]:
                _p += "　← 等 %s" % "、".join(sp["deps"])
            if sp["send_to"]:
                _p += "　→ 结论交 %s" % "、".join(sp["send_to"])
            if sp.get("deliverable"):
                _p += "　｜交付：%s" % clip_text(sp["deliverable"], 60)
            _plan.append(_p)
        # ★ 2026-12-25 16:00（用户要求）：监督员 / 质检员默认各 1 名（一次先派一个，不够再加）—— 显式写 0 才不派。
        # ★ 2026-12-25（用户要求）：监督员**按工作量派发**（不再 1 个子智能体 1 个），
        #   方案里直接写清楚「谁盯哪几个」。
        if _eco_on:
            # ★ 2026-12-24（省钱版 eco）：不派监督员 / 质检员
            _rvtxt = "【省钱版】本次不派监督员/质检员，请主智能体自行核对交付物"
        else:
            # ★ 2026-12-25 16:00（用户要求）：监督员 / 质检员**默认各 1 名**（一次先派一个，不够再加），
            #   要几个由主智能体定（review.supervisors / review.qc），没指定就写「不派」。
            _rvtxt = ("监督员：开（%d 名：%s）" % (len(_RVG),
                       "；".join("%s 盯 %s" % (g0["name"], "、".join(x["name"] for x in g0["specs"]))
                                 for g0 in _RVG))
                      + ("（%s）" % clip_text(review_criteria, 40) if review_criteria else "")) \
                if _RVG else "监督员：不派"
            _rvtxt += ("｜质检员：开（%d 名：%s）" % (len(_QCG),
                        "；".join("%s 查 %s" % (g1["name"], "、".join(x["name"] for x in g1["specs"]))
                                  for g1 in _QCG))) \
                if _QCG else "｜质检员：不派"
            _rvtxt += "｜把关编制由主智能体定：需要时用 adjust_staff 一个一个加"
        _par = [sp["name"] for sp in specs if not sp["deps"]]
        _coord("方案：共 %d 个子任务，先并行 %d 个（%s）；%s"
               % (len(specs), len(_par), "、".join(_par[:6]) or "-", _rvtxt),
               state="run", plan="\n".join(_plan))
    except Exception:                                       # noqa: BLE001
        logger.debug("subagent 方案事件发送失败", exc_info=True)

    # ★ 2026-12-20（用户报：面板 8 个、协作室名单 3 个、分工报告 3 个，三处对不上）：
    #   自动派生的「监督员 / 质检员」也是本轮在岗员工 —— 一并登记进在岗名单 + 名册，
    #   并把它们的「撤下次数」基线记进 _seq0（否则历史上被撤过就会一开工就被判停手）。
    # ★ 2026-12-20 修：这段原来缩进在 except 块里 → 只有「方案事件发送失败」才执行，
    #   正常路径永远不登记（在岗名单缺 质检员 / 监督员 的根因）。
    try:
        from . import collab_room as _cr_auto
        # ★ 2026-12-31（用户要求）：把关员工的「状态」里必须写清**正在监管/质检哪几个**子智能体
        #   （原来只写「自动派生（本轮质量把关）」，看不出盯的是谁）—— 开工时就按分组挂上名单。
        _auto_gs = []
        for _g0 in (_RVG if review_on else []):
            _auto_gs.append({"name": _g0["name"], "role": "监督员", "verb": "监管",
                             "targets": [x["name"] for x in _g0["specs"]]})
        for _g1 in _QCG:
            _auto_gs.append({"name": _g1["name"], "role": "质检员", "verb": "质检",
                             "targets": [x["name"] for x in _g1["specs"]]})
        live_add([_ga["name"] for _ga in _auto_gs])   # ★ 自动派生的质量把关员工也算「正在跑」
        for _ga in _auto_gs:
            _an = _ga["name"]
            _wtxt = _watch_set(_an, _ga["verb"], _ga["targets"], "idle", gen=run_gen)
            _seq0.setdefault(_an, int(_cr_auto.cancel_seq(_an)))
            _cr_auto.upsert_member(
                _an, role=_ga["role"],
                task="负责%s：%s" % (_ga["verb"], "、".join(_ga["targets"]) or "-"),
                gen=run_gen)
            _cr_auto.add_active(_an, gen=run_gen)
            # ★ 2026-12-20：自动派生员工也上「员工卡」面板 —— 面板 / 协作室名单 / 分工报告三处一致
            try:
                _emit({"type": "subagent", "id": "auto-" + str(_an), "name": _an,
                       "role": _ga["role"], "state": "idle", "text": _wtxt})
            except Exception:                               # noqa: BLE001
                logger.debug("subagent 自动派生员工卡 emit 失败", exc_info=True)
    except Exception:                                       # noqa: BLE001
        logger.debug("自动派生员工登记在岗名单失败", exc_info=True)
    try:
        _room("主智能体", "协调",
              "派活：共 %d 个子任务 —— %s%s"
              % (len(specs),
                 "、".join("%s（%s）" % (sp["name"], sp.get("role") or "成员")
                          for sp in specs[:8]),
                   (("｜监督员：" + (("开（主智能体定编 %d 名）" % len(_RVG)) if (_RVG and review_on) else "不派")
                     + "｜质检员：" + (("开（主智能体定编 %d 名）" % len(_QCG)) if (_QCG and review_on) else "不派"))
                    if specs else "")),
              kind="plan")
    except Exception:                                       # noqa: BLE001
        logger.debug("collab_room 派活消息失败", exc_info=True)

    # ★ 2026-12-22（用户要求）：主智能体下达的**完整指令**也要进协作室
    #   （全文 + 交付物 + 依赖 + 结论交给谁 + 可用工具，一条指令一条消息）
    try:
        for sp in specs:
            _od = ["【完整指令 → %s】" % sp["name"],
                   "角色：%s" % (sp.get("role") or "成员"),
                   "任务：%s" % sp["task"]]
            if sp.get("deliverable"):
                _od.append("交付物：%s" % sp["deliverable"])
            if sp["deps"]:
                _od.append("依赖：等 %s 完成" % "、".join(sp["deps"]))
            if sp["send_to"]:
                _od.append("结论交给：%s" % "、".join(sp["send_to"]))
            if sp.get("allow") is not None:
                _od.append("可用工具：%s" % "、".join(sp["allow"][:20]))
            _room("主智能体", "协调", "\n".join(_od), kind="order", to=sp["name"])
    except Exception:                                       # noqa: BLE001
        logger.debug("collab_room 完整指令消息失败", exc_info=True)

    # 定向消息收件箱：{目标 key: [{from, text, t}]}（在上面已初始化，别重置）

    # ★ 2026-12-22（用户要求）：把关员工（监督员 / 质检员）的**负载表 + 告警通道** ——
    #   · 每被调用一次记一笔；调用次数 ≥ 10 还没人处理 → 自动往协作室发「⚖ 负载告警」；
    #   · 监督员 / 质检员自己在 JSON 里写 raise / load_high → 同样走这条通道；
    #   · 告警进 _ALERTS，主智能体巡视（patrol_subagents）能看到、用 adjust_staff 处理。
    def _alert(who, text):
        t = clip_text(text, 300)
        try:
            with _STAFF_LOCK:
                _ALERTS.append({"t": time.time(), "who": who, "text": t, "handled": False})
                del _ALERTS[:-50]
        except Exception:                                       # noqa: BLE001
            pass
        try:
            _room(who, "监督员" if str(who).startswith("监督员") else "质检员",
                  "⚠ " + t, kind="alert", to="主智能体")
            _coord("收到告警（%s）：%s —— 我来看怎么调度（增派 / 重分组）。"
                   % (who, clip_text(t, 100)), state="run")
        except Exception:                                       # noqa: BLE001
            logger.debug("_alert 写协作室失败", exc_info=True)

    def _load_touch(name, kind, n_specs=0):
        _hot = False
        _c = 0
        try:
            with _STAFF_LOCK:
                d = _LOADS.setdefault(name, {"kind": kind, "calls": 0, "specs": 0,
                                             "since": time.time(), "alerted": False})
                d["calls"] = int(d.get("calls") or 0) + 1
                d["specs"] = max(int(d.get("specs") or 0), int(n_specs or 0))
                if d["calls"] >= 10 and not d.get("alerted"):
                    d["alerted"] = True
                    _hot = True
                    _c = d["calls"]
        except Exception:                                       # noqa: BLE001
            logger.debug("_load_touch 失败", exc_info=True)
            return
        if _hot:
            _alert(name, "⚖ 负载告警：%s 已被调用 %d 次，忙不过来了 —— 请主智能体增派"
                         "（adjust_staff）或重新分组。" % (name, _c))

    # ★ 2026-12-21（用户要求）：监督员**及时**质检 —— 员工每完成一步就异步看一眼，
    #   发现跑偏立刻叫停并纠正（纠正意见塞进该员工的收件箱，下一步它就会读到）。
    #   员工**不等待**质检（这里是后台线程，不阻塞它继续干活）。

    @_utag("supervise")
    def _mid_check(spec, step_text):
        _rn = _rv_of(spec)
        _load_touch(_rn, "rv", 1)
        try:
            # ★ 2026-12-22（用户要求）：监督员的**实时监控**也要进协作室（巡检中 → 通过 / 叫停）
            _room(_rn, "监督员",
                  "🛡 巡检中：正在看「%s」刚完成的这一步 …（%s）"
                  % (spec["name"], clip_text(step_text, 100)), kind="monitor")
        except Exception:                                   # noqa: BLE001
            logger.debug("collab_room 巡检开始消息失败", exc_info=True)
        # ★ 2026-12-31（用户要求）：监督员的实时状态要写清「正在看谁」—— 巡检某一步时同步刷到员工卡
        try:
            with _STAFF_LOCK:
                _lastmid = (_WATCH.get(_rn) or {}).get("mid")
            if _lastmid != spec["name"]:
                _wtxt = _watch_set(_rn, "观察", [spec["name"]], "run", gen=run_gen,
                                   text="正在观察：%s（巡检这一步）" % spec["name"])
                with _STAFF_LOCK:
                    _WATCH.setdefault(_rn, {})["mid"] = spec["name"]
                _emit({"type": "subagent", "id": "auto-" + _rn, "name": _rn,
                       "role": "监督员", "state": "run", "text": _wtxt})
        except Exception:                                   # noqa: BLE001
            logger.debug("subagent 监督员巡检状态 emit 失败", exc_info=True)
        try:
            from . import deepseek_client as _ds
            sys = ("你是「监督员」，正在中途巡检。下面是一个子智能体刚完成的一步，"
                   "请快速判断它有没有跑偏：① 偏离主智能体的方案（分工 / 交付物 / 约束）"
                    "② 偏离任务目标 ③ 方法用错 ④ 明显编造数据 / 明显错误。\n"
                    "★ 这一步产出的是**用户看得到的内容**（前端页面 / 文档排版 / PPT 版式 / "
                    "表格颜色分布 / 图表与画图指标 / 图片）时，顺便确认它有没有用 look_at_screen 或 "
                    "look_at_image 亲眼看；没看过就交付 → ok=false，fix 写「先截图亲眼看再交」。\n"
                   "只输出 JSON：{\"ok\": true/false, \"issue\": \"问题\", \"fix\": \"怎么改\","
                   " \"raise\": \"要上报主智能体的话（可选）\", \"load_high\": false}\n"
                   "没把握就 ok=true（别乱拦）；自己忙不过来 / 有想法要反映 → raise 里写一句、load_high=true。")
            _plan_txt = "；".join(
                "%s→%s" % (x["name"], clip_text(x["task"], 60)) for x in specs[:8])
            ut = ("【主智能体的方案】总任务：%s\n共同约束：%s\n分工：%s\n"
                  "【子任务】%s\n【角色】%s\n【交付物要求】%s\n【刚完成的一步】%s"
                  % (clip_text(shared_text or (specs[0]["task"] if specs else ""), 200),
                     clip_text(shared_text or "-", 200), _plan_txt,
                     clip_text(spec["task"], 400), spec.get("role") or "-",
                     spec.get("deliverable") or "-", clip_text(step_text, 600)))
            acc = []
            for kind, val in _ds.chat_stream_with_tools(
                    [{"role": "user", "content": ut}], _DEFAULT_MODEL, api_key, [],
                    lambda _n, _a: "（监督员不需要工具）", max_rounds=1, temperature=0.1,
                    max_tokens=400, thinking=False, system_prompt=sys,
                    should_stop=stop_cb if callable(stop_cb) else None):
                if kind == "content" and val:
                    acc.append(str(val))
            data = _parse_json_obj("".join(acc))
            if isinstance(data, dict) and (data.get("raise") or data.get("load_high")):
                _alert(_rn, "上报：%s%s"
                       % (clip_text(str(data.get("raise") or ""), 200) or "（无补充）",
                          "（自报忙不过来）" if data.get("load_high") else ""))
            if not isinstance(data, dict) or data.get("ok", True):
                _room(_rn, "监督员",
                      "🛡 巡检通过：「%s」这一步没发现问题（%s）"
                      % (spec["name"], clip_text(step_text, 100)), kind="monitor")
                return
            issue = clip_text(data.get("issue") or "", 160)
            fix = clip_text(data.get("fix") or "", 160)
            if not issue and not fix:
                return
            with lock:
                inboxes.setdefault(spec["key"], []).append({
                    "from": "监督员（中途叫停）",
                    "text": "你刚才这一步有问题：%s。请立刻纠正：%s" % (issue or "-", fix or "-"),
                    "t": time.time()})
            _room(_rn, "监督员",
                  "中途叫停：「%s」这一步跑偏了 —— %s → %s"
                  % (spec["name"], issue or "-", fix or "-"), kind="review")
            _emit({"type": "subagent", "id": "rv-mid-" + spec["id"],
                   "name": "监督员 · 中途", "role": "监督员", "state": "error",
                   "text": "叫停「%s」：%s → %s" % (spec["name"], issue or "-", fix or "-")})
        except Exception:                                   # noqa: BLE001
            logger.debug("subagent 中途质检失败", exc_info=True)

    @_utag("qc")
    def _qc_check(spec, stage, content):
        """★ 2026-12-26（用户要求）：**质检员**查「产物的效果」—— 功能完整性 / 美观 / 排版 /
        颜色 / 布局 / 流畅度 / 图片有没有水印广告（流程跑偏归监督员管，这里不管）。
        刚有产出就异步跑，不阻塞员工；结果进协作室 + 画布（role=质检员 的卡片）。"""
        qn = _qc_of(spec)
        _load_touch(qn, "qc", 1)
        # ★ 2026-12-31 修（用户报：画布里「质检员·3组」同名卡出现好几张）：
        #   原来每次质检都发一个新 id（qc-<spec>-<stage>）→ 同一个质检员被拆成 N 张同名卡。
        #   改成固定 id = 这位质检员的员工卡（auto-<组名>），多次质检都记在同一张卡上。
        qid = "auto-" + qn
        try:
            _room(qn, "质检员",
                  "🔍 质检中：正在看「%s」的产物（%s）…"
                  % (spec["name"], clip_text(stage, 40)), kind="review")
        except Exception:                                   # noqa: BLE001
            logger.debug("collab_room 质检开始消息失败", exc_info=True)
        try:
            _qall = _QC_TG.get(qn) or [spec["name"]]
            _qwt = _watch_set(qn, "质检", [spec["name"]], "run", gen=run_gen,
                              text="正在质检：%s 的产物（%s）｜负责：%s"
                                   % (spec["name"], clip_text(stage, 30), "、".join(_qall)))
            _emit({"type": "subagent", "id": qid, "name": qn, "role": "质检员",
                   "state": "run", "text": _qwt})
            from . import deepseek_client as _ds
            ut = ("【子任务】%s\n【角色】%s\n【交付物要求】%s\n【产物（来自 %s）】\n%s"
                  "\n（JSON 里可加 \"raise\": \"要上报主智能体的话\"、\"load_high\": true 表示你忙不过来）"
                  % (clip_text(spec["task"], 400), spec.get("role") or "-",
                     spec.get("deliverable") or "-", clip_text(stage, 40),
                     clip_text(content, 2600) or "（空）"))
            acc = []
            # ★ 2026-12-27：质检员带只读工具（看文档结构 / 排版体检 / 看图）再判
            _qctx = dict(ctx) if isinstance(ctx, dict) else {}
            _qctx["emit_ui"] = None
            for kind, val in _ds.chat_stream_with_tools(
                    [{"role": "user", "content": ut}], _DEFAULT_MODEL, api_key,
                    qc_tool_schemas(), lambda _n, _a: qc_tool_exec(_n, _a, _qctx),
                    max_rounds=5, temperature=0.1,
                    max_tokens=1200, thinking=False, system_prompt=_QC_SYS,
                    should_stop=stop_cb if callable(stop_cb) else None):
                if kind == "content" and val:
                    acc.append(str(val))
            data = _parse_json_obj("".join(acc).strip())
            if isinstance(data, dict) and (data.get("raise") or data.get("load_high")):
                _alert(qn, "上报：%s%s"
                       % (clip_text(str(data.get("raise") or ""), 200) or "（无补充）",
                          "（自报忙不过来）" if data.get("load_high") else ""))
            out = {"pass": True, "score": None, "issues": [], "stage": stage}
            if isinstance(data, dict):
                out["pass"] = bool(data.get("pass", True))
                try:
                    out["score"] = int(data.get("score"))
                except Exception:                           # noqa: BLE001
                    out["score"] = None
                _is = data.get("issues")
                if isinstance(_is, list):
                    for it in _is[:8]:
                        if isinstance(it, dict):
                            out["issues"].append({
                                "who": spec["name"],
                                "where": clip_text(it.get("where") or it.get("page") or "", 80),
                                "dimension": clip_text(it.get("dimension") or "", 20),
                                "problem": clip_text(it.get("problem") or it.get("issue") or "", 200),
                                "fix": clip_text(it.get("fix") or it.get("suggest") or "", 200),
                            })
            qc_strict(out)
            ans = (("质检通过（%s 分）" % out["score"]) if out["pass"]
                   else ("质检不通过：%d 处问题" % len(out["issues"])))
            _qwt2 = _watch_set(qn, "质检", _QC_TG.get(qn) or [spec["name"]], "idle",
                               gen=run_gen,
                               text="质检完：%s｜%s｜负责：%s"
                                    % (spec["name"], ans,
                                       "、".join(_QC_TG.get(qn) or [spec["name"]])))
            _emit({"type": "subagent", "id": qid, "name": qn, "role": "质检员",
                   "state": "done" if out["pass"] else "error",
                   "text": _qwt2[:200], "answer": ans,
                   "review": {"round": 0, "pass": bool(out["pass"]), "score": out["score"],
                              "note": "", "confidence": None, "cannot_verify": [],
                              "rigor": "质检员：只查产物质量（完整性/排版/颜色/布局/流畅度/图片）",
                              "issues": list(out["issues"])}})
            try:
                _iss = "；".join("[%s] %s → %s"
                                % (x.get("where") or x.get("dimension") or "产物",
                                   x.get("problem") or "-", x.get("fix") or "-")
                                for x in out["issues"][:4])
                _room(qn, "质检员",
                      ("质检：%s｜「%s」的产物（%s）" % (ans, spec["name"], clip_text(stage, 30)))
                      + ("｜" + _iss if _iss else ""), kind="review")
            except Exception:                               # noqa: BLE001
                logger.debug("collab_room 质检消息失败", exc_info=True)
            with lock:
                _QC_LOG.append({"who": spec["name"], "stage": stage, "pass": out["pass"],
                                "score": out["score"], "issues": out["issues"]})
        except Exception:                                   # noqa: BLE001
            logger.debug("subagent 质检员失败", exc_info=True)

    def _qc_spawn(spec, stage, content):
        """异步起一个质检员（不阻塞员工）。"""
        try:
            if not content or len(str(content).strip()) < 30:
                return
            _t = _spawn_child(_qc_check, (spec, stage, content),
                              label="质检:%s" % (spec.get("name") or ""))
            _QC_THREADS.append(_t)
        except Exception:                                   # noqa: BLE001
            logger.debug("subagent 质检员线程启动失败", exc_info=True)

    @_utag("qc")
    def _qc_final(rnd):
        """★ 2026-12-27（用户要求，质量排第一）：交付前**最后一道闸门** —— 质检员同步终检，
        带只读工具（edit_office inspect / look_at_image / read_file）真看产物，极严。
        通过 → 返回 pass=True；不通过 → 返回带 issues 的结果，交给下面的打回重做逻辑。
        质检本身没跑成（调用失败 / 输出解析不了）→ 返回 None（不拦，但不冒充通过）。"""
        qn = "质检员（终检）"
        live_add([qn])          # ★ 终检员也算「正在跑」（team 并集用）
        try:                    # ★ 2026-12-20：终检员也是本轮在岗员工（名单/面板/报告三处一致）
            from . import collab_room as _cr_qcf
            _seq0.setdefault(qn, int(_cr_qcf.cancel_seq(qn)))
            _cr_qcf.upsert_member(qn, role="质检员", task="交付前终检（自动派生，本轮）",
                                  gen=run_gen)
            _cr_qcf.add_active(qn, gen=run_gen)
        except Exception:                                   # noqa: BLE001
            logger.debug("终检员登记在岗名单失败", exc_info=True)
        _fn = [sp["name"] for sp in specs]
        _fwt = _watch_set(qn, "质检", _fn, "run", gen=run_gen,
                          text="正在终检：%s（全部交付物，第 %d 轮）" % ("、".join(_fn) or "-", rnd))
        _emit({"type": "subagent", "id": "qc-final-%d" % rnd, "name": qn, "role": "质检员",
               "state": "run", "text": _fwt})
        try:
            _room(qn, "质检员", "🔍 终检（第 %d 轮）：逐项核查全部交付物 …" % rnd, kind="review")
        except Exception:                                   # noqa: BLE001
            logger.debug("终检协作室开始消息失败", exc_info=True)
        lines = ["【这一轮的交付物（全部要查，逐项过清单）】"]
        for sp in specs:
            r = results.get(sp["key"]) or {}
            if r.get("state") != "done":
                continue
            lines.append("\n■ %s（角色：%s｜交付物要求：%s）\n结论：%s"
                         % (sp["name"], sp.get("role") or "-",
                            sp.get("deliverable") or "-",
                            (r.get("answer") or "（无）")[:2000]))
        if shared_text:
            lines.append("\n【共同约束】" + shared_text)
        if review_criteria:
            lines.append("\n【验收标准】" + review_criteria)
        lines.append("\n提示：产物里有文档/PPT 的，先调 edit_office(action=inspect) 看结构和"
                     "「排版体检」数据再判；有图的调 look_at_image 看。")
        # ★ 2026-12-27：把交付物里的文档/PPT 结构 + 排版体检**直接摆给质检员**
        #   （就算它不调工具，也能看到空段落占比 / 每页字数这些硬数据，别想糊弄过去）
        try:
            import urllib.parse as _up
            from . import doclib as _dl
            from . import office_edit as _oe
            _seen_rel = set()
            for sp in specs:
                r = results.get(sp["key"]) or {}
                for m in re.finditer(r"rel=([^&\s\"'）)]+)", str(r.get("answer") or "")):
                    rel = _up.unquote(m.group(1))
                    if rel in _seen_rel or not rel.lower().endswith((".docx", ".pptx")):
                        continue
                    _seen_rel.add(rel)
                    try:
                        path = _dl.file_path(rel)
                        if os.path.exists(path):
                            lines.append("\n【%s 的结构检查（edit_office inspect）】\n%s"
                                         % (rel, _oe.inspect(path)[:2600]))
                    except Exception:                       # noqa: BLE001
                        logger.debug("终检预读文档失败", exc_info=True)
        except Exception:                                   # noqa: BLE001
            logger.debug("终检预读文档失败", exc_info=True)
        acc = []
        try:
            from . import deepseek_client as _ds
            _qctx = dict(ctx) if isinstance(ctx, dict) else {}
            _qctx["emit_ui"] = None
            for kind, val in _ds.chat_stream_with_tools(
                    [{"role": "user", "content": "\n".join(lines)}], _DEFAULT_MODEL, api_key,
                    qc_tool_schemas(), lambda _n, _a: qc_tool_exec(_n, _a, _qctx),
                    max_rounds=20, temperature=0.1, max_tokens=1400, thinking=False,   # ★ 2026-12-25 终检要逐页人眼+代码，6 轮不够
                    system_prompt=_QC_SYS,
                    should_stop=stop_cb if callable(stop_cb) else None):
                if kind == "content" and val:
                    acc.append(str(val))
        except Exception:                                   # noqa: BLE001
            logger.debug("终检调用失败", exc_info=True)
            return None
        data = _parse_json_obj("".join(acc).strip())
        if not isinstance(data, dict):
            return None
        out = {"pass": bool(data.get("pass", True)), "score": None, "issues": [],
               "_qc": True, "stage": "终检", "round": rnd}
        try:
            out["score"] = int(data.get("score"))
        except Exception:                                   # noqa: BLE001
            out["score"] = None
        _is = data.get("issues")
        if isinstance(_is, list):
            for it in _is[:12]:
                if isinstance(it, dict):
                    out["issues"].append({
                        "who": clip_text(it.get("who") or it.get("name") or "", 40),
                        "where": clip_text(it.get("where") or it.get("page") or "", 80),
                        "dimension": clip_text(it.get("dimension") or "", 20),
                        "problem": clip_text(it.get("problem") or it.get("issue") or "", 240),
                        "fix": clip_text(it.get("fix") or it.get("suggest") or "", 240),
                        "redo": bool(it.get("redo"))})
        qc_strict(out)
        qc_dual_channel(out, data)      # ★ 2026-12-25：终检双通道硬校验（逐页人眼 + 逐页代码，缺一即 pass=false）
        ans = (("终检通过（%s 分）" % out["score"]) if out["pass"]
               else ("终检不通过：%d 处问题" % len(out["issues"])))
        _fwt2 = _watch_set(qn, "质检", [sp["name"] for sp in specs], "done", gen=run_gen,
                           text="终检完：%s｜%s" % ("、".join(sp["name"] for sp in specs) or "-",
                                                    ans))
        _emit({"type": "subagent", "id": "qc-final-%d" % rnd, "name": qn, "role": "质检员",
               "state": "done" if out["pass"] else "error", "text": _fwt2[:200], "answer": ans,
               "review": {"round": rnd, "pass": bool(out["pass"]), "score": out["score"],
                          "note": "", "confidence": None, "cannot_verify": [],
                          "rigor": "质检员终检：完整性/紧凑度/排版/颜色/布局/流畅度/内容/图片",
                          "issues": [{"who": x.get("who") or "", "problem": x.get("problem"),
                                      "fix": x.get("fix")} for x in out["issues"]]}})
        try:
            _iss = "；".join("[%s] %s → %s"
                             % (x.get("where") or x.get("dimension") or "产物",
                                x.get("problem") or "-", x.get("fix") or "-")
                             for x in out["issues"][:5])
            _room(qn, "质检员", "终检：%s%s" % (ans, ("｜" + _iss) if _iss else ""),
                  kind="review")
        except Exception:                                   # noqa: BLE001
            logger.debug("终检协作室消息失败", exc_info=True)
        with lock:
            _QC_LOG.append({"who": "全部", "stage": "终检", "pass": out["pass"],
                            "score": out["score"], "issues": out["issues"]})
        # ★ 2026-12-22（用户要求）：**主智能体 + 质检员 联合终检** —— 质检员给结论后，
        #   主智能体也独立看一眼（协同交流）：一致 → 记「联合终检一致」；
        #   主智能体不同意 → 写分歧并把结论改为不通过（交质检员复核 / 返工）。
        try:
            _jt = _ask_main_json(
                "你是主智能体，正在和质检员做**联合终检**。下面是质检员的终检结论 + 交付物摘要。"
                 "请独立判断：你同意质检员的结论吗？不同意要说出理由（要不要打回重做）。\n"
                 "★ 若交付物是**用户看得到的内容**（前端页面 / 文档排版 / PPT 版式 / 表格颜色分布 / "
                 "图表与画图指标 / 图片）：必须确认质检员已用 look_at_screen 或 look_at_image "
                 "亲眼看过（结论里没写看过图 → 不许 agree，action 填 redo）。\n"
                 "只输出 JSON：{\"agree\": true/false, \"note\": \"一句话（≤60 字）\", "
                "\"action\": \"pass/redo\"}",
                "【质检员终检结论】%s\n【交付物摘要】\n%s"
                % (ans, clip_text("\n".join(lines), 1200)))
            _ag = bool(_jt.get("agree", True)) if isinstance(_jt, dict) else True
            _nt = clip_text(str((_jt or {}).get("note") or ""), 120) if isinstance(_jt, dict) else ""
            if _ag:
                _room("主智能体", "协调", "🤝 联合终检：我同意质检员的结论 —— %s%s"
                      % (ans, ("（" + _nt + "）") if _nt else ""), kind="review")
            else:
                _room("主智能体", "协调",
                      "🤝 联合终检：我不同意 —— %s（我的意见：%s）→ 交质检员复核 / 返工"
                      % (ans, _nt or "要求复检"), kind="review")
                out["pass"] = False
                try:
                    out["issues"].append({
                        "who": "全部", "where": "联合终检", "dimension": "主智能体复核",
                        "problem": _nt or "主智能体不同意质检员结论",
                        "fix": "按主智能体意见复检 / 返工"})
                except Exception:                               # noqa: BLE001
                    logger.debug("联合终检 issues 追加失败", exc_info=True)
        except Exception:                                       # noqa: BLE001
            logger.debug("联合终检失败", exc_info=True)
        return out

    @_utag("subagent")
    def _attempt(spec, extra="", attempt_no=1, notify=True):
        """跑一次（不重试）。返回 result dict。"""
        sid, name = spec["id"], spec["name"]
        role = spec.get("role") or ""
        task_text = spec["task"]
        t0 = time.time()
        answer = ""
        err = ""
        used = []
        # ★ 2026-12-25（用户要求 · 横向协同闸门）：这一趟有没有跟同伴交流过（tell_peer / meet）；
        #   _gate_nag = 已提醒过几次（最多 2 次，免得刷屏烧 token）。
        _collab_seen = {"n": 0}
        _gate_nag = {"n": 0}

        def _ev(state, text="", **kw):
            if state == "think":
                # ★ 2026-12-23：思考流不算「卡死」—— 只刷新心跳时间 t（不改 state）
                try:
                    with lock:
                        _bt = board.get(sid)
                        if isinstance(_bt, dict):
                            _bt["t"] = time.time()
                except Exception:                       # noqa: BLE001
                    logger.debug("think 心跳刷新失败", exc_info=True)
            if state != "think":          # 思考流不改进度板状态（免得同伴以为它在「think」）
                with lock:
                    b = board.get(sid) or {"id": sid, "name": name}
                    b.update({"name": name, "state": state, "t": time.time()})
                    if role:
                        b["role"] = role
                    if text:
                        b["last"] = clip_text(text, 120)
                    if kw.get("answer"):
                        b["answer"] = clip_text(kw["answer"], 400)
                    if kw.get("error"):
                        b["error"] = clip_text(kw["error"], 240)
                    board[sid] = b
            msg = {"type": "subagent", "id": sid, "name": name, "state": state,
                   "text": clip_text(text, 300), "ms": int((time.time() - t0) * 1000)}
            if role:
                msg["role"] = role
            if spec.get("color"):
                msg["color"] = spec["color"]
            if spec.get("deliverable"):
                msg["deliverable"] = clip_text(spec["deliverable"], 200)
            if spec["deps"]:
                msg["deps"] = list(spec["deps"])
            if spec["send_to"]:
                msg["send_to"] = list(spec["send_to"])
            if attempt_no > 1:
                msg["attempt"] = attempt_no
            if kw.get("answer"):
                msg["answer"] = clip_text(kw["answer"], 600)
            if kw.get("error"):
                msg["error"] = clip_text(kw["error"], 300)
            if kw.get("task"):
                msg["task"] = clip_text(kw["task"], 400)
            if kw.get("model"):
                msg["model"] = kw["model"]
            _emit(msg)
            # ★ 2026-12-22（用户要求）：实时工作 —— 开始调工具就写一条（带第几步）
            if state == "tool":
                try:
                    _room(name, role or "成员",
                          "🔧 第 %d 步：正在调用 %s（最多 %d 轮）…"
                          % (len(used) + 1, text, _SUB_MAX_ROUNDS),
                          kind="work", color=spec.get("color") or "")
                except Exception:                           # noqa: BLE001
                    logger.debug("collab_room 实时工作消息失败", exc_info=True)
            if state == "done":
                # ★ 2026-12-24（用户要求）：重要产出**不折叠** —— 直接汇报完成结果 + 详细内容
                _full = kw.get("answer") or text
                _room(name, role or "成员",
                      "🏆 重要产出 · 完成：\n" + (str(_full or "").strip()[:1500] or "（无）"),
                      kind="done", color=spec.get("color") or "",
                      meta={"important": True})
            elif state == "error":
                _room(name, role or "成员", "失败：" + clip_text(text, 200), kind="error",
                      color=spec.get("color") or "")

        sub_ctx = dict(ctx)
        sub_ctx["subagent"] = {"id": sid, "name": name}
        # 子智能体内部工具的事件由 _exec 统一转发（避免直接写主通道乱序）
        sub_ctx["emit_ui"] = None
        # ★ 2026-12-31（复核员指出）：等待态心跳不能被 _exec 缓冲（要等工具返回才发）→
        #   给一条实时通道：只有「调用者自己的等待态」这种受控事件才走它。
        sub_ctx["emit_live"] = _emit
        # ★ 2026-12-25（用户要求）：沙箱里的子智能体也能问老板 —— 复用主通道弹询问卡片
        #   （主界面能看到，协作室里同时会留一张 ❓ 卡片）；没有主通道时回空，不卡死。
        def _sub_ask(payload=None, *_a, **_k):
            _pa = ctx.get("ask")
            if callable(_pa):
                return _pa(payload or {})
            return []
        sub_ctx["ask"] = _sub_ask
        # 子智能体提问不受「深度询问第一轮至少 5~7 个」那条约束（它是缺信息才问 1~3 个）
        sub_ctx["ask_mode"] = "quick"
        _last_board = {"snap": ""}
        seen_inbox = {"n": 0}
        # ★ 2026-12-22：这一轮员工「偷听」到哪儿了（用户中途说的话，下一次调完工具就附上）
        w_seen = {"t": run_t0}
        # ★ 2026-12-28（用户要求）：这一轮员工「听」到主智能体任务调整到哪儿了（只认同名员工的指令）
        d_seen = {"t": run_t0}

        def _inbox_all():
            with lock:
                return list(inboxes.get(spec["key"], []))

        def _inbox_new():
            items = _inbox_all()
            if len(items) <= seen_inbox["n"]:
                return []
            new = items[seen_inbox["n"]:]
            seen_inbox["n"] = len(items)
            return new

        mid_n = {"n": 0}

        def _exec(tname, targs):
            # ★ 2026-12-25（用户要求 · 横向协同闸门）：跟同伴交流过就记一笔
            if tname in ("tell_peer", "meet"):
                _collab_seen["n"] += 1
            # ★ 2026-12-22：子智能体 → 主智能体的主动对话（虚拟工具，不走 tools.dispatch）
            if tname == "tell_main":
                _ta = targs if isinstance(targs, dict) else {}
                return _tell_main(spec, _ta.get("message") or _ta.get("text")
                                  or _ta.get("say") or "")
            # ★ 2026-12-24（用户要求）：子智能体之间开会（主智能体可以不在场）
            # ★ 2026-12-31（用户要求）：子智能体之间直接交流信息（不是开会定方案）
            if tname == "tell_peer":
                _ta = targs if isinstance(targs, dict) else {}
                return _tell_peer(spec, _ta.get("to") or _ta.get("name") or [],
                                  _ta.get("message") or _ta.get("text") or "")
            if tname == "meet":
                _ta = targs if isinstance(targs, dict) else {}
                # ★ 2026-12-23（用户要求）：任意智能体都能**自行加入**正在进行的会议（传 meeting_id）
                _jm = str(_ta.get("meeting_id") or _ta.get("join") or "").strip()
                if _jm:
                    try:
                        from . import collab_room as _crj
                        if _crj.meeting_join(_jm, spec["name"]):
                            _crj.meeting_say(
                                _jm, spec["name"], spec.get("role") or "成员",
                                clip_text(_ta.get("message") or _ta.get("say") or "加入会议", 300))
                            return ("【已加入会议 %s】你的发言已记入会议记录（协作室会议卡片可看）。"
                                    "要接着讨论就继续用 meet（带 meeting_id）发言。" % _jm)
                        return "会议 %s 不存在或已散会（用 patrol 看看现在有哪些会在进行）。" % _jm
                    except Exception:                       # noqa: BLE001
                        logger.debug("子智能体加入会议失败", exc_info=True)
                        return "（加入会议失败）"
                _wm = _ta.get("with") or _ta.get("participants") or _ta.get("members") or []
                if isinstance(_wm, str):
                    _wm = [x for x in re.split(r"[,，、\s]+", _wm) if x]
                return _meet(spec, _ta.get("topic") or _ta.get("title") or "",
                             _wm, _ta.get("message") or _ta.get("say") or "",
                             bool(_ta.get("ask_main")), _ta.get("rounds"))
            # ★ 2026-12-26（用户要求）：请示改做法 / 碰壁上报
            if tname == "propose":
                _ta = targs if isinstance(targs, dict) else {}
                return _propose(spec, _ta.get("content") or _ta.get("message") or "",
                                _ta.get("new_task") or "", _ta.get("new_deliverable") or "",
                                bool(_ta.get("meet")))
            if tname == "report_blocker":
                _ta = targs if isinstance(targs, dict) else {}
                return _blocker(spec, _ta.get("problem") or _ta.get("content") or "",
                                _ta.get("tried") or "")
            if tname in _BLOCKED:
                # ★ 2026-12-23（用户要求 · 分组调度）：本轮中层领导 → 放行 LEAD_ALLOWED
                #   （lead_gate 校验：只限本组 / 禁三级 / 每组 ≤6 / 单任务放行）
                _g = lead_gate(sub_ctx, name, tname, targs if isinstance(targs, dict) else {})
                if _g:
                    return _g
            # ★ 2026-12-27（用户要求）：mcp_ 开头的 MCP 插件工具不受白名单限制
            #   （白名单里写不出动态的 MCP 工具名，一卡就把 MCP 能力全封死了）
            if (spec["allow"] is not None and tname not in spec["allow"]
                    and not tname.startswith("mcp_")):
                return ("工具 %s 不在这个子任务允许的工具清单里（主智能体只授权了：%s）。"
                        % (tname, "、".join(spec["allow"][:20])))
            _ev("tool", tname)
            used.append(tname)
            # ★ 2026-12-23（用户要求 · 分组调度）：调工具就实时改「正在干的事」
            member_activity_set(name, doing="正在调用 %s：%s"
                                % (tname, arg_brief(tname, targs) or "执行"), state="run",
                                wait_for="")
            ev = []
            # ★ 2026-12-23（复核员指出）：工具阻塞期间（meet / MCP / 长 web / 派活等待…）
            #   没有事件 → board['t'] 不刷新 → 会被卡死判定误杀。这段加个心跳看门狗。
            _hb_stop = _hb_watchdog(board, lock, sid)
            try:
                res = _tools.dispatch(tname, targs if isinstance(targs, dict) else {},
                                      ev, sub_ctx)
            except Exception as e:                          # noqa: BLE001
                res = "[工具执行失败] %s：%s" % (tname, e)
            finally:
                try:
                    _hb_stop()
                except Exception:                           # noqa: BLE001
                    pass
            # ★ 2026-12-23（分组调度）：工具执行完 → 上报「正在<工具名>：<摘要>」
            member_activity_set(name, doing="正在%s：%s"
                                % (tname, arg_brief(tname, targs) or "处理结果"), state="run",
                                wait_for="")
            for e in ev:
                if isinstance(e, dict):
                    # ★ 2026-12-20：子智能体内部工具的 ui 事件打上 subagent_id，
                    #   前端据此归到「子智能体分支」而不是主线（用户要看到分支 + 分步）
                    e2 = dict(e)
                    # ★ 2026-12-31：no_sub 的事件是「给调用者自己的状态更新」（比如中层领导
                    #   在等组员交差）→ 不打 subagent_id，否则前端会当成它的一步工具结果
                    if not e2.get("no_sub"):
                        e2.setdefault("subagent_id", sid)
                        e2.setdefault("subagent_name", name)
                    _emit(e2)
            # ★ 2026-12-21（用户要求）：每完成一步就**及时交差**（不能等全部做完才交差）——
            #   在协作室里发一条「完成一步」；同时后台让监督员巡检这一步（不阻塞员工）。
            try:
                _st = " ".join(str(res or "").split())
                for _cut in ("【并行进度板", "【同伴定向", "【子智能体"):
                    _i = _st.find(_cut)
                    if _i > 0:
                        _st = _st[:_i].strip()
                _step = "%s → %s" % (tname, clip_text(_st, 140) or "完成")
                _room(name, role or "成员", "完成一步：" + clip_text(_step, 200),
                      kind="step", color=spec.get("color") or "")
                # ★ 2026-12-24（用户反馈：协同效率太低）：原来每个子智能体最多巡检 4 次、
                #   且结果满 60 字就触发 —— 6 个组员 = 24 次额外 LLM 调用，比干活本身还贵。
                #   收到 2 次、且只在「有实质产出（≥200 字）」时才巡；终检仍在收尾统一做。
                if mid_n["n"] < 2 and len(_st) >= 200 and not collab_eco_mode() and _QCG:   # ★ 2026-12-25：没派质检员就不中途质检
                    mid_n["n"] += 1
                    _spawn_child(_mid_check, (spec, _step),
                                 label="中途质检:%s" % (spec.get("name") or ""))
                # ★ 2026-12-26（用户要求）：刚有产出就及时质检 —— 一调产出类工具（文档/表格/
                #   PPT/图片…），质检员马上看一眼效果（完整性 / 美观 / 排版 / 水印广告），
                #   每个子智能体最多自动质检 2 次（原 3 次，2026-12-24 降频），不阻塞员工。
                if tname in _QC_TOOLS and _QC_SEEN.get(spec["key"], 0) < 2 and not collab_eco_mode() and _QCG:   # ★ 2026-12-25：没派质检员就不抽查
                    _QC_SEEN[spec["key"]] = _QC_SEEN.get(spec["key"], 0) + 1
                    _qc_spawn(spec, tname, str(res or ""))
            except Exception:                               # noqa: BLE001
                logger.debug("subagent 分步交差失败", exc_info=True)
            # ★ 2026-12-20（调度规则②）：每次调完工具，把**最新的进度板**附在结果后面
            try:
                snap = board_bundle_text(board, lock, group=spec.get("group") or "", eco=_eco_on)
                if snap and snap != "（暂无）" and snap != _last_board["snap"]:
                    _last_board["snap"] = snap
                    res = ("%s\n\n【并行进度板（实时 · 同伴的进展与结论，可参考）】\n%s"
                           % (str(res), snap[:1200 if _eco_on else 2000]))
            except Exception:                               # noqa: BLE001
                logger.debug("subagent 进度板附加失败", exc_info=True)
            # ★ 2026-12-20 协同升级：同伴定向发来的结论（send_to）
            try:
                new = _inbox_new()
                if new:
                    res = ("%s\n\n【同伴定向发给你的结论】\n%s"
                           % (str(res),
                              "\n".join("· %s：%s" % (x["from"], x["text"][:700]) for x in new)))
            except Exception:                               # noqa: BLE001
                logger.debug("subagent 收件箱附加失败", exc_info=True)
            # ★ 2026-12-22（用户要求）：员工**偷听**用户中途指令 —— 用户随时发话，
            #   员工下一次调完工具就能看到最新要求，按用户的最新说法调整做法。
            try:
                _ws = whispers_since(w_seen["t"], name=name)
                if _ws:
                    w_seen["t"] = max(float(x.get("t") or 0) for x in _ws)
                    res = ("%s\n\n【用户刚说的（你偷听到了 —— 以用户最新要求为准，"
                           "必要时调整做法并在结论里说明）】\n%s"
                           % (str(res), "\n".join("· " + x["text"] for x in _ws[-3:])))
            except Exception:                               # noqa: BLE001
                logger.debug("subagent 偷听附加失败", exc_info=True)
            # ★ 2026-12-28（用户要求）：主智能体在任务中微调了你的任务 → 下一次调完工具就生效
            #   （只认同名员工的指令：directives_since(t0, name)）
            try:
                _ds = directives_since(d_seen["t"], name)
                if _ds:
                    d_seen["t"] = max(float(x.get("t") or 0) for x in _ds)
                    res = ("%s\n\n【主智能体刚调整了你的任务（以这个为准）】\n%s"
                           % (str(res), "\n".join("· " + x["text"] for x in _ds[-3:])))
            except Exception:                               # noqa: BLE001
                logger.debug("subagent 任务调整附加失败", exc_info=True)
            # ★ 2026-12-25（用户要求 · 协同闸门）：同批 ≥2 人、至今一次 tell_peer / meet 都没调过、
            #   但已经调过 ≥2 次工具（说明已在推进）→ 在下一轮 prompt 顶部插一条醒目提醒。
            #   零额外 LLM 调用（复用本轮工具结果），最多提醒 2 次，免得刷屏烧 token。
            try:
                if (len(specs) >= 2 and _collab_seen["n"] == 0
                        and len(used) >= 2 and _gate_nag["n"] < 2):
                    _gate_nag["n"] += 1
                    res = ("⚠️【协同闸门】你还没和同伴交流过（tell_peer / meet 一次都没用过）——"
                           "先 tell_peer 问一句交叉项（顺序 / 点位 / 耗时 / 预算 / 时间）再继续，"
                           "不要另开新任务。\n\n" + str(res))
            except Exception:                               # noqa: BLE001
                logger.debug("subagent 协同闸门附加失败", exc_info=True)
            return res

        inbox_items = _inbox_all()
        seen_inbox["n"] = len(inbox_items)

        _is_lead = str(spec.get("tier") or "") == "lead"
        if _is_lead:
            head = "你是主智能体任命的中层领导「%s」" % name
            if role:
                head += "（角色：%s）" % role
            head += ("，负责一个组（%s）。你不是自己把活干完的人 —— 先读懂任务，"
                     "再派组员、开会、验收、汇总。\n" % (spec.get("group") or "-"))
            # ★ 2026-12-25（用户要求 · 质检不过关的处理）：把中层领导的职能边界写死
            head += ("· 【中层领导职能】只有两件事：① 协调下级子智能体的工作（派活 / 开会 / 验收）；"
                     "② 在成功上传或汇报前做质检。质检不过关时：问题小 → **自己操刀改**（需要辅助材料"
                     "就直接 tell_subagent 找对应岗位的子智能体要，**不必再激活新的中层领导**）；"
                     "问题大 → 把**完整的问题清单（issues）**连同你的具体要求一起打回给原岗位子智能体返工。"
                     "不许无脑反复打回。\n")
        else:
            head = "你是主智能体派出的子智能体「%s」" % name
            if role:
                head += "（角色：%s）" % role
            head += "，只负责完成下面这个子任务。\n"
        pl = [head,
              "· 可以调用给你的工具；做完用简洁中文给出结论（要点式，300 字以内），不要复述过程。",
              # ★ 2026-12-25（用户要求 · 全员自主创新创造）：子智能体同样要自主思考 / 创新 / 创造
              "· ★ **自主思考 · 创新创造**：你不是只会照单执行的工具 —— 想到更周全的做法就补上、想到更好的方案就提出来并落地；动手前先想「读者是谁 / 缺什么 / 哪里容易出错 / 还该补什么」，**考虑周全、首轮就交上市水准的成品**，不要只给骨架、不要等打回再补。",
              "· ★ **交流分享 · 统一度量衡**：把你用到的口径（单位 / 价格 / 日期 / 人数 / 命名 / 配色 / 字号…）和发现主动告诉同伴 / 写进公共板；口径打架先 tell_peer 对齐，对齐不了写「存疑 + 理由」；同一事实只认公共板那一版。",
              # ★ 2026-12-21（用户要求）：轮次已放宽；交付物必须用写入工具落盘（run_python 临时目录会删文件）
              "· 工具轮次很充足（最多 %d 轮）—— 别急着收尾：**先把交付物真写出来**，再验证。" % _SUB_MAX_ROUNDS,
              "· ⚠️ 文件类交付物（文档 / 表格 / 代码 / 图片）→ **必须用写入类工具落盘**"
              "（write_file / workspace_write / make_docx / make_xlsx / make_pptx / library write 等）；"
              "run_python 是在**临时目录**里跑的，它写出的文件跑完就被删掉、**不算产出** —— "
              "run_python 只用来算数 / 验证，落盘一律走写入工具。",
              "· 真缺关键信息（不问就会做错）→ 可以调用 ask_user 问老板：会弹「询问卡片」，"
              "主界面和协作室都能看到，答完你接着做。一次只问最关键的 1~3 个；"
              "能自己合理决定的就别问，别把该干的活推回给老板。"]
        if _is_lead:
            pl.append("· 【中层领导 · 第一件事必须是派活】立刻调用 **spawn_subagents**，"
                      "把任务清单里的活派成 tier=\"member\" 的组员（每组 ≤%d 人，只能派本组）；"
                      "派完再调 **meet_subagents** 开一轮组内会（对齐口径 / 验收标准）。"
                      % GROUP_MEMBER_MAX)
            pl.append("· 【中层领导 · 过程】谁交差就立刻验收 —— **别一上来就打回**：先读懂内容和方向，"
                      "能自己小改（改几处措辞 / 补数据 / 调结构）就**亲自操刀改好**，改完告诉对方改了哪几处；"
                      "实在救不回来才 add_work 打回（只列有问题的那几处、要求微调）；"
                      "要改要求 → revise_subagent；缺人就 add_work 加派。"
                      "全组过了再把结论汇总成一段交给主智能体（别只回「已派活」）。")
            pl.append("· 【中层领导 · 你同时是本组的监督员 + 质检员】边生产边查：组员一交差就"
                      "立刻抽查产物质量（完整性 / 数据来源 / 排版 / 有没有编数字），不合格当场打回；"
                      "还要盯谁卡住、谁在空等，及时 add_work 或放人。"
                      "★ 产物是**用户看得到的内容**（前端页面 / 文档排版 / 配色 / 图表 / 图片）时，"
                      "**必须**用 look_at_screen / look_at_image **亲眼看**（站在用户视角看整不整齐、"
                      "颜色搭不搭配、符不符合用户要求），没看过不许验收。")
            pl.append("· 【中层领导 · 主动汇报】不要攒到最后 —— 一有产出 / 关键数据 / 卡点 / 风险，"
                      "立刻用 **tell_main** 向主智能体汇报（一两句说清：拿到了什么、对下一步的影响）。")
            pl.append("· 【中层领导 · 职权】你和主智能体职权相近（可派活 / 开会 / 调整 / 验收），"
                      "但要听主智能体的安排；你有更好的想法 → 用 **tell_main** 说清理由请示，"
                      "主智能体批准就执行；也可以直接跨组找别的领导 / 组员交流（tell_peer）。")
            pl.append("· 【开会】每场会必须有明确目标（议题一句话），多轮讨论（rounds≥2）"
                      "直到把事说定；收尾时写清「是否达成一致」「会议是否成功」。")
        pl.append("· 你也能调 **MCP 插件工具**（工具名以 mcp_ 开头，和主智能体同一套插件）："
                  "任务相关就直接调；不确定有哪些 → 先调 mcp_list_tools 看清单，"
                  "再调具体的 mcp_ 工具。")
        pl.append("· **质量排第一**（效率第二）：宁可多花时间打磨，也不要交次品 —— 交付前自己按"
                  "质检清单过一遍（完整性 / 版面紧凑·不许大片留白 / 排版合理 / 配色 / 流畅度 / "
                  "图片无水印广告）；质检员终检不过会打回重做。")
        if spec.get("deliverable"):
            pl.append("· 交付物要求：%s —— 必须满足它再交差。" % spec["deliverable"])
        if spec["deps"]:
            pl.append("· 你依赖的同伴：%s —— 它们的结论已经在进度板 / 收件箱里，直接接着做。"
                      % "、".join(spec["deps"]))
        if spec["send_to"]:
            pl.append("· 你完成后，结论会自动交给：%s。" % "、".join(spec["send_to"]))
        pl.append("· 多个子任务有共同约束（shared）时以它为准；同伴的进展/结论见下面的进度板，"
                  "每次调完工具后会刷新 —— 避免和同伴重复干活或结论打架。")
        # ★ 2026-12-24（用户反馈：协同质量低 —— 两组各查一遍、给出两套打架的数字）：
        #   把「事实只查一次、口径必须一致」写成硬规则，从源头掐掉重复查证和口径冲突。
        pl.append("· 【事实只查一次·口径必须一致】同一个事实（车次 / 票价 / 时间 / 地址 / 电话）"
                  "只要 shared 或进度板里已经有人给过数字，就直接用它 —— 不许另查一套、"
                  "更不许给出第二个版本的数字。真发现它错了 → tell_peer 找当事人对齐；"
                  "对齐不了就写「存疑 + 理由」，别把两个互相打架的数都写进交付物。")
        pl.append("· 【路径必须真存在】交付物里写的文件路径 / 链接，写之前先验一次"
                  "（list_directory / read_file）；工具回「路径不存在」时，照它给的候选挑一个"
                  "真实路径，别原样再试一遍。")
        pl.append("· 你有自己的想法 / 拿不准 / 想改做法 → 调 tell_main 跟主智能体说一句，"
                  "主智能体会当场回复（授权 / 修正 / 补充约束），你按它的回复执行 ——"
                  "最终执行听主智能体的，但你可以主动提想法。")
        pl.append("· **需要同伴手上的内容 / 数据 / 结论，或想把自己的发现分享给同伴** → "
                   "调 tell_peer（to=同伴名字，可多个）：对方当场回你一句，这条信息也会进他的收件箱 —— "
                   "不用等开会，直接交流。")
        pl.append("· 【跨组交流】要问的人不在你这一组也行 —— tell_peer / meet 的 to（with）"
                   "可以直接填**任何在岗智能体**的名字（别的组员 / 别的中层领导 / 监督员 / 质检员）；"
                   "跨组的消息会自动标【跨组】，协作室里所有人都看得到。"
                   "不明白的地方直接跨组问，别猜。")
        pl.append("· 需要和同伴对齐风格 / 内容 / 分工 / 做法 → 调 meet 开会："
                   "「with」填同伴名字（可多个，主智能体不在场也行，也可跨组）；"
                   "「with」留空 = 找主智能体开会。会议要有明确目标、多轮讨论，"
                   "结论里写清是否达成一致。")
        pl.append("· 涉及**关键步骤 / 关键改变**（改方案、改交付物、改风格口径）→ "
                  "调 meet（ask_main=true）或 tell_main 请示主智能体，得到回复再改。")
        pl.append("· 觉得自己的做法比原定计划**更周到** → 调 propose 请示主智能体；"
                  "它同意就放行并改计划（计划是活的，不必从头到尾死守原计划）。")
        pl.append("· 任务**碰壁**（卡住 / 做不到 / 连续失败）→ 调 report_blocker 上报主智能体，"
                  "它会重新思考：换做法 / 召集同伴开会 / 降级交付 —— 别硬撑也别闷头瞎试。")
        pl.append("· 用户可能中途发新指令：你每次调完工具后若看到「用户刚说的（你偷听到了）」，"
                  "以用户最新要求为准调整做法，并在结论里说明你改了什么。")
        pl.append("· ★【用户看得到的东西 = 必须截图亲眼看】你做的东西只要是**用户看得到的内容** —— "
                  "前端页面 / 文档排版 / PPT 版式 / 表格颜色分布 / 图表与画图指标 / 图片 —— "
                  "**制作过程中**就要调 look_at_screen（截页面，可传 url：file:///… 或 http://127.0.0.1:8000）"
                  "或 look_at_image（看图片 / 预览图）**亲眼仔细看**，交付前再看一遍最终效果。"
                  "站**用户视角**挑刺：整不整齐（对齐 / 间距 / 有没有重叠、被裁、挤压）、"
                  "颜色搭不搭配 / 对比度够不够 / 符不符合用户审美（用户偏好白底 + 低饱和的清爽浅色）、"
                  "符不符合用户这一轮的具体要求、还有哪里看着别扭。"
                  "没亲眼看过不许说「做好了」；看到问题就改，改完**再看一遍**，直到自己看着满意。"
                  "在结论里写明「我看过截图 / 看了哪几张，看到什么，改了什么」。")
        sys_prompt = "\n".join(pl) + (
            "\n\n【两级进度看板（公共板=全员可见 · 组内板=只有同组能看；有可复用事实先看它，别重复查）】\n%s\n"
            % board_bundle_text(board, lock, group=spec.get("group") or "", eco=_eco_on))
        if inbox_items:
            sys_prompt += ("\n【同伴定向发给你的结论】\n%s\n"
                           % "\n".join("· %s：%s" % (x["from"], x["text"][:700])
                                       for x in inbox_items))
        # ★ 2026-12-21（用户要求）：协作室记忆 + 账本教训（栽过的坑要能借鉴）
        try:
            from . import collab_room as _cr_mem
            # ★ 2026-12-25（用户要求 · 上下文瘦身）：两种模式都压到 ≤3 条 × ≤300 字
            _mem = _cr_mem.memory_text(max_msgs=3, max_chars=300)
            if _mem:
                sys_prompt += "\n\n" + _mem
        except Exception:                                   # noqa: BLE001
            logger.debug("subagent 协作室记忆注入失败", exc_info=True)

        utxt = ("【子任务】%s\n\n（只做这一件事；完成后直接给结论。当前时间：%s）"
                % (task_text, time.strftime("%Y-%m-%d %H:%M")))
        # ★ 2026-12-24（省钱版 eco）：交差前自检（没有质检员把关）
        if _eco_on:
            utxt += ECO_SELF_CHECK
        if extra:
            utxt += "\n\n" + extra
        # ★ 2026-12-22（用户要求）：开跑前若用户已经中途发过话 → 先让它「偷听」到
        try:
            _ws0 = whispers_since(w_seen["t"], name=name)
            if _ws0:
                w_seen["t"] = max(float(x.get("t") or 0) for x in _ws0)
                utxt += ("\n\n【用户刚说的（你偷听到了 —— 以用户最新要求为准）】\n"
                         + "\n".join("· " + x["text"] for x in _ws0[-3:]))
        except Exception:                                   # noqa: BLE001
            logger.debug("subagent 开工偷听附加失败", exc_info=True)
        # ★ 2026-12-28（用户要求）：开跑前主智能体刚调整过你的任务 → 开工就按新要求做
        #   （只认同名员工的指令：directives_since(t0, name)）
        try:
            _ds0 = directives_since(d_seen["t"], name)
            if _ds0:
                d_seen["t"] = max(float(x.get("t") or 0) for x in _ds0)
                utxt += ("\n\n【主智能体刚调整了你的任务（以这个为准）】\n"
                         + "\n".join("· " + x["text"] for x in _ds0[-3:]))
        except Exception:                                   # noqa: BLE001
            logger.debug("subagent 开工任务调整附加失败", exc_info=True)
        msgs = history + [{"role": "user", "content": utxt}]

        # ★ 2026-12-23（用户要求 · 分组调度）：开工即上报「正在思考 / 规划下一步」（协作室实时可见）
        member_activity_set(name, doing="正在思考 / 规划下一步", state="run", wait_for="")
        _ev("start", clip_text(task_text, 120), task=task_text[:400], model=spec["model"])
        acc = []
        _trunc = False
        # ★ 2026-12-21（用户要求）：子智能体的**思考过程**也要逐段推给前端（沙箱侧栏里可展开看）
        _thk = {"buf": "", "last": 0.0}

        def _flush_think(force=False):
            t = _thk["buf"]
            if not t:
                return
            now = time.time()
            if not force and len(t) < 140 and (now - _thk["last"]) < 1.0:
                return
            _thk["last"] = now
            _thk["buf"] = ""
            _ev("think", clip_text(t, 300))
            # ★ 2026-12-22（用户要求）：思考过程**实时流式**写进协作室（同一条消息变长）
            _room_stream(name, role or "成员", t, kind="think",
                         color=spec.get("color") or "", scope=sid)

        try:
            from . import deepseek_client as _ds
            # ★ 2026-12-24 修（中层领导·2组 报「DeepSeekError: 连接 DeepSeek 失败：
            #   ('Connection aborted.', TimeoutError('The write operation timed out'))」）：
            #   ① 超时档位统一读 config（deepseek_connect_timeout / deepseek_read_timeout，
            #      默认 15 / 180 秒）—— requests 的 timeout 只有 (连接, 读/写) 两档，
            #      写超时用的也是第二档。
            #   ② 连接/写超时都是「一个字都还没吐」的网络抖动：原来直接冒出去等 _worker 整轮
            #      重来，重发的还是同一份大上下文（history + 任务原文），弱网下照样写超时。
            #      现在原地重试 3 次（退避 1.5 / 3 / 6 秒），每重试一次把 msgs 缩一档
            #      （先丢 history → 再截短任务原文）—— 请求体小了才发得出去。
            #   已经吐过正文再断的（免得重复输出）不原地重试，仍交给 _worker 整轮重来。
            try:
                from . import config as _cfg_mod
                _cfg_to = _cfg_mod.load_config() or {}
                _ds_to = (max(3, int(_cfg_to.get("deepseek_connect_timeout") or 15)),
                          max(30, int(_cfg_to.get("deepseek_read_timeout") or 180)))
                if tuple(getattr(_ds, "TIMEOUT", ()) or ()) != _ds_to:
                    _ds.TIMEOUT = _ds_to
            except Exception:                               # noqa: BLE001
                logger.debug("subagent 应用 DeepSeek 超时配置失败", exc_info=True)
            _ds_schema = schemas_for((_lead_schemas if str(spec.get("tier") or "") == "lead"
                                      else tool_schemas), spec["allow"]) + [_TELL_MAIN_SCHEMA,
                                                                            _MEET_SCHEMA,
                                                                            _TELL_PEER_SCHEMA,
                                                                            _PROPOSE_SCHEMA,
                                                                            _BLOCKER_SCHEMA]
            _net_keys = ("连接 DeepSeek 失败", "TimeoutError", "timed out", "Connection",
                         "RemoteDisconnected", "ConnectionReset", "Max retries exceeded")
            _msgs_try = msgs
            _net_err = None
            for _ntry in range(4):                          # 1 次正常 + 最多 3 次原地重试
                try:
                    for kind, val in _ds.chat_stream_with_tools(
                            _msgs_try, spec["model"], api_key, _ds_schema, _exec,
                            max_rounds=_SUB_MAX_ROUNDS, temperature=0.4,
                            max_tokens=8192, thinking=True,
                            system_prompt=sys_prompt,
                            eco=_eco_on,
                            should_stop=_stop_for(name)):
                        if kind == "content":
                            if val:
                                acc.append(str(val))
                        elif kind == "thinking":
                            if val:
                                _thk["buf"] += str(val)
                                _flush_think()
                        elif kind == "error":
                            raise RuntimeError(str(val))
                    _net_err = None
                    break
                except Exception as _ne:                    # noqa: BLE001
                    _nes = "%s: %s" % (type(_ne).__name__, str(_ne)[:300])
                    if acc or _ntry >= 3 or not any(k in _nes for k in _net_keys):
                        raise
                    _net_err = _ne
                    _wait = 1.5 * (2 ** _ntry)              # 1.5 → 3 → 6 秒退避
                    logger.warning("[subagent] %s 连接/写超时（第 %d 次）：%s → %.1fs 后原地重试",
                                   name, _ntry + 1, _nes, _wait)
                    _emit({"type": "subagent", "id": sid, "name": name, "state": "retry",
                           "role": role,
                           "text": "连接超时，%.1fs 后原地重试（第 %d 次）" % (_wait, _ntry + 1)})
                    # ★ 2026-12-25（用户要求「终止必须立刻停」）：退避等待改成 0.25s 分片，
                    #   每片先查停止条件 —— 点了终止 / 本轮被取代就立刻退出，不用等满 6 秒。
                    _t_end = time.time() + _wait
                    while time.time() < _t_end:
                        if _stop_for(name)():
                            raise RuntimeError("已中止（用户点了停止，或本轮被新任务取代，或该员工已被撤下）")
                        time.sleep(0.25)
                    if _ntry == 0:                          # 先丢历史上下文
                        _msgs_try = [{"role": "user", "content": utxt}]
                    else:                                   # 再截短任务原文
                        _msgs_try = [{"role": "user", "content": clip_text(utxt, 4000)}]
            if _net_err is not None:
                raise _net_err
            _flush_think(True)
            # ★ 2026-12-30 修：被中止时（用户点停止 / 本轮被新任务取代）chat_stream_with_tools
            #   是**静默 return** 的 —— 原来这里照样把半截内容（甚至空内容）当「完成」交差，
            #   汇总里显示「成功」。现在一律记成失败，不许把中止冒充成完成。
            if _stop_for(name)():
                raise RuntimeError("已中止（用户点了停止，或本轮被新任务取代，或该员工已被撤下）")
            answer = "".join(acc).strip()
            # ★ 2026-12-22（复核员③）：轮次上限 100→40 后更容易撞上限 —— deepseek_client 会把
            #   「已达工具调用轮次上限」当正文 yield 出来，原来它被当成正常结论交差。
            #   这里显式标出来（不重跑，免得又烧 40 轮），汇总里会写「被轮次上限截断」。
            if "已达工具调用轮次上限" in answer:
                _trunc = True
                try:
                    notes.append("「%s」达到轮次上限 %d 被截断（结论可能不完整）"
                                 % (name, _SUB_MAX_ROUNDS))
                except Exception:                           # noqa: BLE001
                    logger.debug("subagent 截断提示写入失败", exc_info=True)
            if not answer:
                # ★ 2026-12-21（用户报「子智能体又没产出」）：原来空结论被当成「完成」
                #   静默交差 —— 不重试、不报错、进度板上还显示成功。
                #   现在一律算失败，交给 _worker 自动重试。
                raise RuntimeError("子智能体没有给出文字结论（正文为空）")
            _ev("done", answer[:200], answer=answer)
            # ★ 2026-12-25（用户要求 · 收工必写公共板 · 硬钩子 · 零额外 LLM 调用）：
            #   交差前若从未往公共板写过任何一条（没 tell_peer 分享过、也不是 public 结论）
            #   → 代码直接拿它的最终结论自动补一条上公共板（截断 120 字），保证公共板不为空。
            try:
                with lock:
                    _pbc0 = board.get(sid) if isinstance(board.get(sid), dict) else None
                    _pvis = str((_pbc0 or {}).get("vis") or spec.get("vis") or "public")
                    _p_wrote = bool(_pubw.get(name)) or (
                        _pvis == "public" and bool((_pbc0 or {}).get("answer")))
                if not _p_wrote:
                    _pnote = clip_text(answer, 120)
                    with lock:
                        _pbc = board.get(sid)
                        if not isinstance(_pbc, dict):
                            _pbc = {"id": sid, "name": name, "role": role, "t": time.time(),
                                    "vis": "group", "group": spec.get("group") or ""}
                            board[sid] = _pbc
                        _pbc["pub"] = _pnote
                        _pbc["t"] = _pbc.get("t") or time.time()
                    _pubw[name] = True
                    _room(name, role or "成员",
                          "📌 收工结论已自动上公共板：%s" % _pnote, kind="board")
                    logger.info("收工必写公共板：%s 未写过 → 自动补一条（%d 字）",
                                name, len(_pnote))
            except Exception:                               # noqa: BLE001
                logger.debug("收工必写公共板钩子失败", exc_info=True)
            # ★ 2026-12-25（用户要求 · 横向协同）：拿到回复 → 自动抽取「协同声明」三行
            #   （我打算怎么做 / 我需要谁给什么 / 我能给谁什么）→ 写进共享进度板 + 协作室。
            #   零额外 LLM 调用（纯文本解析）。
            try:
                _cdecl = parse_collab_decl(answer)
                if _cdecl:
                    with lock:
                        _bc = board.get(sid)
                        if not isinstance(_bc, dict):
                            _bc = {"id": sid, "name": name, "role": role, "t": time.time()}
                            board[sid] = _bc
                        _bc["collab"] = _cdecl[:240]
                    if len(specs) >= 2:                          # 只有一人时不刷协作室
                        _room(name, role or "成员", "🤝 协同声明：%s" % _cdecl[:260],
                              kind="work")
            except Exception:                               # noqa: BLE001
                logger.debug("协同声明落板失败", exc_info=True)
            # ★ 2026-12-26（用户要求）：员工一交差，质检员马上查产物效果（异步，不阻塞）
            # ★ 2026-12-24 省钱版：不派质检员 —— 交付物质检交主智能体自审
            if not collab_eco_mode() and _QCG:       # ★ 2026-12-25：没派质检员就不查交付物
                _qc_spawn(spec, "交付物", answer)
        except Exception as e:                              # noqa: BLE001
            err = "%s: %s" % (type(e).__name__, str(e)[:300])
            logger.warning("[subagent] %s 失败：%s", name, err)
            _ev("error", err[:200], error=err)

        # ★ 2026-12-23（用户要求 · 分组调度）：跑完不许「静默完事」—— 立刻标成「等上级决策」
        #   并给上级下一条 directive（上级 = roster 里的 lead，缺省主智能体），
        #   上级收到后要么 add_work 派新活，要么 patrol_subagents(standby=[名字]) 置待机。
        if notify:      # ★ 2026-12-24：还在自动重试途中先不通知上级（免得误报「已失败，等主智能体决定」）
            try:
                _sup = str((roster_entry_of(name) or {}).get("lead") or "主智能体").strip() or "主智能体"
                _v = "失败" if err else "完成"
                member_activity_set(name, doing="已%s，等 %s 决定下一步" % (_v, _sup),
                                    state="wait", wait_for="等 %s 决策" % _sup)
                push_directive(_sup, "%s 已%s：%s。请立刻决定：需要重新激活就 add_work；"
                                     "不需要就 patrol_subagents(standby=[\"%s\"], no_reactivate=[\"%s\"]) "
                                     "置待机并标注「当前任务已完成，不需要再次激活」。"
                               % (name, _v, clip_text(answer or err or "", 200), name, name))
            except Exception:                               # noqa: BLE001
                logger.debug("subagent 完成→请示上级 失败", exc_info=True)

        return {
            "id": sid, "name": name, "key": spec["key"], "state": ("error" if err else "done"),
            "task": task_text, "answer": answer, "error": err,
            "tools": used, "ms": int((time.time() - t0) * 1000),
            "model": spec["model"], "role": role,
            "deliverable": spec.get("deliverable") or "",
            "deps": list(spec["deps"]), "send_to": list(spec["send_to"]),
            "truncated": bool(_trunc),
        }

    _SUB_RETRY = 2          # ★ 2026-12-24（用户要求：失败必须自动把它重新拉起来）1 → 2（共最多 3 次尝试）

    def _worker(spec, extra=""):
        """跑一个子智能体：失败就自动把它重新拉起来（最多 _SUB_RETRY 次，带退避）。
        最终定稿（成功或彻底失败）才通知上级一次 —— 重试途中不误报「已失败」。"""
        res = _attempt(spec, extra=extra, attempt_no=1, notify=False)
        _att = 1
        while res["state"] == "error" and _att <= _SUB_RETRY:
            if _stop_for(spec["name"])():
                break           # ★ 已中止 / 被主智能体 abort / 被撤下 → 别重试了（再跑也是立刻中止）
            _emit({"type": "subagent", "id": spec["id"], "name": spec["name"],
                   "state": "retry", "role": spec.get("role") or "",
                   "text": "失败，自动重试第 %d 次：" % _att + clip_text(res["error"], 120)})
            try:
                time.sleep(2.0 if _att == 1 else 5.0)   # 退避：让上游的超时 / 限流缓一下
            except Exception:                           # noqa: BLE001
                pass
            hint = ("【上一轮失败】%s\n请换一种做法（换个工具 / 换个关键词 / 简化步骤）重试，"
                    "不要重复同样的动作；如果是超时 / 连接错误，把上一步的大输出压短、少调工具。"
                    % clip_text(res["error"], 200))
            if extra:
                hint = extra + "\n\n" + hint
            _att += 1
            res = _attempt(spec, extra=hint, attempt_no=_att, notify=False)
            res["retried"] = True
            res["retries"] = _att - 1
        # 定稿：写状态 + 通知上级（只通知这一次）
        try:
            _nm2 = spec["name"]
            _sup = str((roster_entry_of(_nm2) or {}).get("lead") or "主智能体").strip() or "主智能体"
            _v = "失败" if res.get("state") == "error" else "完成"
            member_activity_set(_nm2, doing="已%s，等 %s 决定下一步" % (_v, _sup),
                                state="wait", wait_for="等 %s 决策" % _sup)
            push_directive(_sup, "%s 已%s：%s。请立刻决定：需要重新激活就 add_work；"
                                 "不需要就 patrol_subagents(standby=[\"%s\"], no_reactivate=[\"%s\"]) "
                                 "置待机并标注「当前任务已完成，不需要再次激活」。"
                           % (_nm2, _v,
                              clip_text(res.get("answer") or res.get("error") or "", 200), _nm2, _nm2))
        except Exception:                               # noqa: BLE001
            logger.debug("subagent 定稿→请示上级 失败", exc_info=True)
        return res

    # ---- DAG 调度：依赖满足就开跑，互不依赖的并行 ----
    t_all = time.time()
    results = {}
    pending = list(specs)
    futures = {}
    _t_start = {}      # ★ 2026-12-23：每个子任务的开跑时间（卡死检测用）
    pool = ThreadPoolExecutor(max_workers=max(1, min(len(specs), 12)))

    # ★ 2026-12-23（用户要求）：监督员 / 质检员**边生产边巡检** —— 不许等大家忙完才开始查。
    #   · 每 8 秒刷新一次：监督员 / 质检员的状态实时写成「正在巡检：A（正在做…）、B（…）」；
    #   · 谁一交差 → 立刻做一次「即时抽查」（异步，不挡主流程），结论进协作室 + 汇总；
    #   · 每 45 秒往协作室发一条巡检心跳（谁在干什么），证明没在游手好闲。
    _live_stop = threading.Event()
    _live_log = []
    _live_done = set()
    _live_lock = threading.Lock()

    def _live_spot(sp, res):
        """单个子智能体刚交差 → 监督员立刻抽查它的结论（异步）。"""
        try:
            _ans = str((res or {}).get("answer") or "")
            if not _ans.strip():
                return
            _ut = ("【子任务】%s\n【交付物要求】%s\n【刚交差的结论（来自 %s）】\n%s\n"
                   "（只回 JSON：{\"pass\": true/false, \"issues\":[{\"problem\":\"..\","
                   "\"fix\":\"..\"}]}）"
                   % (clip_text(sp.get("task"), 400), sp.get("deliverable") or "-",
                      sp["name"], clip_text(_ans, 1600)))
            _out = _llm_say(_REVIEW_SYS, _ut, max_tokens=500)
            _d = _parse_json_obj(_out) if _out else None
            _ok = True
            _iss = []
            if isinstance(_d, dict):
                _ok = bool(_d.get("pass", True))
                for it in (_d.get("issues") or [])[:4]:
                    if isinstance(it, dict):
                        _iss.append({"who": sp["name"],
                                     "problem": clip_text(it.get("problem") or it.get("issue") or "", 160),
                                     "fix": clip_text(it.get("fix") or it.get("suggest") or "", 160)})
            with _live_lock:
                _live_log.append({"who": sp["name"], "pass": _ok, "issues": _iss})
            try:
                _room("监督员", "监督员",
                      ("⚡ 即时抽查：%s 刚交差 → %s"
                       % (sp["name"], "通过" if _ok else "有疑点"))
                      + ("｜" + "；".join("%s → %s" % (x["problem"], x["fix"])
                                          for x in _iss[:2]) if _iss else ""),
                      kind="review")
            except Exception:                               # noqa: BLE001
                logger.debug("即时抽查协作室消息失败", exc_info=True)
        except Exception:                                   # noqa: BLE001
            logger.debug("即时抽查失败", exc_info=True)

    def _live_loop():
        _last_beat = 0.0
        _last_beat_tx = ""
        _live_sig = {}          # ★ 2026-12-23（用户要求：等待/调度去冗余）状态没变就不重复 emit
        _spot_n = [0]           # ★ 即时抽查限量：每批最多 2 次（原来每个交差都调一次 LLM → 重复审）
        while not _live_stop.is_set():
            try:
                if callable(stop_cb) and stop_cb():
                    break
                _rs = {}
                try:
                    from . import collab_room as _cr_lv
                    _rs = {str(m.get("name") or ""): m
                           for m in _cr_lv.roster() if m.get("name")}
                except Exception:                           # noqa: BLE001
                    _rs = {}

                def _dd_of(_tg):
                    return "；".join(
                        "%s（%s）" % (n2, clip_text(
                            str((_rs.get(n2) or {}).get("doing") or "排队中"), 36))
                        for n2 in _tg)

                for g0 in _RVG:
                    _tg = [x["name"] for x in g0["specs"]]
                    _wt = _watch_set(g0["name"], "监管", _tg, "run", gen=run_gen,
                                     text="正在巡检：%s" % _dd_of(_tg))
                    if _live_sig.get(g0["name"]) == _wt:
                        continue                            # 文案没变 → 不重复发事件
                    _live_sig[g0["name"]] = _wt
                    _emit({"type": "subagent", "id": "rv-" + g0["name"],
                           "name": g0["name"], "role": "监督员",
                           "state": "run", "text": _wt[:200]})
                for g1 in _QCG:
                    _tg = [x["name"] for x in g1["specs"]]
                    _wt = _watch_set(g1["name"], "质检", _tg, "run", gen=run_gen,
                                     text="正在盯：%s" % _dd_of(_tg))
                    if _live_sig.get(g1["name"]) == _wt:
                        continue
                    _live_sig[g1["name"]] = _wt
                    _emit({"type": "subagent", "id": "qc-" + g1["name"],
                           "name": g1["name"], "role": "质检员",
                           "state": "run", "text": _wt[:200]})
                with lock:
                    _done_now = [(sp, results.get(sp["key"])) for sp in specs
                                 if (results.get(sp["key"]) or {}).get("state") == "done"]
                for _sp, _r in _done_now:
                    if _sp["key"] in _live_done:
                        continue
                    _live_done.add(_sp["key"])
                    # ★ 2026-12-23（效率）：小批量（≤4 人）不做即时抽查 —— 正式监督员审核马上就审同一份；
                    #   大批量也只抽查前 2 份（边生产边抽查的意义在「早发现」，不是每份都审一遍）。
                    # ★ 2026-12-24（省钱版 eco）：即时抽查要调 LLM 审核，整段跳过
                    if _eco_on or not _RVG or len(specs) <= 4 or _spot_n[0] >= 2:
                        continue
                    _spot_n[0] += 1
                    _spawn_child(_live_spot, (_sp, _r),
                                 label="即时抽查:%s" % _sp["name"])
                if time.time() - _last_beat >= 120 and not _eco_on and _RVG:   # ★ 2026-12-25：没派监督员就不发巡检心跳
                    _last_beat = time.time()
                    _btx = "👀 巡检中：%s" % ("；".join(
                        "%s（%s）" % (x["name"], clip_text(str(
                            (_rs.get(x["name"]) or {}).get("doing") or "排队中"), 24))
                        for x in specs[:6]) or "-")
                    if _btx == _last_beat_tx:
                        continue                            # 内容和上次一模一样 → 不刷屏
                    _last_beat_tx = _btx
                    try:
                        _room("监督员", "监督员", _btx, kind="review")
                    except Exception:                       # noqa: BLE001
                        logger.debug("巡检心跳消息失败", exc_info=True)
            except Exception:                               # noqa: BLE001
                logger.debug("实时巡检循环异常", exc_info=True)
            _live_stop.wait(8.0)

    _live_th = _spawn_child(_live_loop, (), label="实时巡检")

    _wait_sig = {}      # ★ 2026-12-23：排队等上游的子智能体 → 状态写清「在等谁」（不重复写）
    _w_t0 = time.time()   # ★ 2026-12-31：调用者（中层领导）开始等组员交差的时刻
    # ★ 2026-12-25（用户要求）：老板在协作室 @ 主智能体 → 主智能体正卡在本函数的等待循环里
    #   （一等就是几十分钟，流式 steer 够不着它）→ 这里也必须能「立刻收手回话」。
    _boss_seen = time.time()     # 只认「这批开跑之后」老板发的话（老 whisper 不算）
    _boss_break = False
    try:
        while pending or futures:
            if stop_cb():           # 用户点了停止 / 本轮被新任务取代
                notes.append("已中止（用户点了停止 / 本轮被新任务取代），剩余子任务没再开跑")
                break
            # ★ 2026-12-25（用户要求）：老板 @ 了主智能体 → 立刻停手回话（不等这一批跑完）
            if boss_whisper_since(_boss_seen):
                _boss_break = True
                notes.append("老板在协作室 @ 了主智能体 → 立即停手回话；本批子智能体仍在后台跑")
                break
            ready = [sp for sp in pending if all(d in results for d in sp["deps"])]
            if not ready and not futures:
                # 循环依赖（A 等 B、B 等 A）→ 按原顺序当作无依赖放行，并在汇总里注明
                ready = list(pending)
                notes.append("存在循环依赖，已按原顺序放行：%s"
                             % "、".join(x["name"] for x in ready))
            for sp in ready:
                pending.remove(sp)
                futures[pool.submit(_worker, sp)] = sp
                _t_start[sp["key"]] = time.time()
            # ★ 2026-12-23（用户要求：等待状态别糊成一团）：还没轮到（等上游）的子智能体，
            #   状态直接写「在等谁交差」—— 不再是统一的「正在思考」（其实压根还没开跑）。
            for sp in pending:
                _wtg = [spec_by_key.get(d, {}).get("name") or d
                        for d in (sp.get("deps") or []) if d not in results]
                _wtx = ("排队：等 %s 交差" % "、".join(_wtg[:3])) if _wtg else ""
                if _wtx and _wait_sig.get(sp["key"]) != _wtx:
                    _wait_sig[sp["key"]] = _wtx
                    try:
                        member_activity_set(sp["name"], doing=_wtx, state="wait",
                                            wait_for="等 " + "、".join(_wtg[:3]) + " 交差",
                                            group=sp.get("group") or "",
                                            lead=sp.get("lead") or "",
                                            tier=sp.get("tier") or "member")
                    except Exception:                       # noqa: BLE001
                        logger.debug("排队状态写入失败", exc_info=True)
            if not futures:
                break
            # ★ 2026-12-31（用户报：中层领导长时间停在「spawn_subagents · 进行中 · 6.0s」，
            #   看不出它在等谁）：领导调 spawn_subagents / add_work 时其实是阻塞在这里等组员交差。
            #   → 把调用者自己的状态改成 wait，写清「已交几份 / 还在等谁 / 已等多少秒」，
            #   每轮循环（≤15 秒）刷一次心跳（= 后台自动巡检），不再一直挂在「正在调用 spawn_subagents」。
            if _caller:
                try:
                    _w_tot = len(specs)
                    _w_dn = sum(1 for _sp in specs if _sp["key"] in results)
                    _w_left = [str(_sp["name"]) for _sp in specs
                               if _sp["key"] not in results][:3]
                    _w_sec = int(time.time() - _w_t0)
                    _cid = str((_subc or {}).get("id") or "")
                    # ★ 2026-12-31（复核员指出）：心跳要同时刷新进度板的时间戳 —— 不然自动巡检
                    #   读 board 的 t 以为它 480 秒没进展，会把「只是在等组员」的领导当卡死中止掉。
                    if _cid:
                        with lock:
                            _cb = board.get(_cid)
                            if isinstance(_cb, dict):
                                _cb["t"] = time.time()
                    _w_do = ("等组员交差：已交 %d/%d（还在等 %s）· 已等 %d 秒（后台巡检中）"
                             % (_w_dn, _w_tot, "、".join(_w_left) or "-", _w_sec))
                    _w_wf = ("组员交差 %d/%d：还在等 %s"
                             % (_w_dn, _w_tot, "、".join(_w_left) or "-"))
                    if _wait_sig.get("__caller__") != _w_do:
                        _wait_sig["__caller__"] = _w_do
                        member_activity_set(_caller, doing=_w_do, state="wait",
                                            wait_for=_w_wf)
                        if _cid:
                            _evd = {"type": "subagent", "id": _cid, "name": _caller,
                                    "state": "wait", "text": _w_do, "wait_for": _w_wf,
                                    "no_sub": True}
                            # ★ 2026-12-31（复核员指出）：嵌套 _emit 会被 _exec 缓冲到工具返回
                            #   之后才发出 → 等待期间前端收不到。有实时通道就直接发。
                            _live = ctx.get("emit_live")
                            if callable(_live):
                                _live(_evd)
                            else:
                                _emit(_evd)
                except Exception:                           # noqa: BLE001
                    logger.debug("调用者等待态上报失败", exc_info=True)
            # ★ 2026-12-23（用户要求）：**卡死检测** —— 原来是 wait(..., FIRST_COMPLETED) 无超时，
            #   一个员工卡死（艺术组组长）→ 整批永远阻塞、主智能体永远收不到返回。
            #   现在每 15 秒醒一次：谁超过 _STALL_SEC 没进展 → 主动中止；再给 60 秒宽限还不回
            #   → 从等待集合摘掉（记 timeout），主循环继续跑剩下的。
            done_f, _ = wait(list(futures.keys()), timeout=15,
                             return_when=FIRST_COMPLETED)
            if not done_f:
                _now = time.time()
                for _f in list(futures.keys()):
                    _sp = futures.get(_f) or {}
                    _sid = _sp.get("id")
                    _nm = str(_sp.get("name") or "")
                    with lock:
                        _b = dict(board.get(_sid) or {})
                    # ★ 2026-12-23（复核员指出）：缺 t 时原本回退到派活时刻 _t_start（会误杀）；
                    #   改成和自动巡视 917 行一致：缺 t 当「刚有进展」（宁可漏杀，不误杀）。
                    _last = float(_b.get("t") or 0) or _now
                    _idle = _now - _last
                    if _idle < _STALL_SEC:
                        continue
                    # ★ 2026-12-23（用户要求）：判卡死前先**看其他智能体** ——
                    #   它的组员还在干 = 它在等组员，不是卡死 → 继续等（刷新它自己的时间戳）。
                    _ev2 = _stall_peer_check(_nm, _now)
                    if _ev2["verdict"] == "waiting":
                        with lock:
                            _cb3 = board.get(_sid)
                            if isinstance(_cb3, dict):
                                _cb3["t"] = _now
                        continue
                    # ★ 没有还在干的组员 → 先「软处理」：让它停下当前步骤、重新安排/收尾，
                    #   不直接把子智能体整条命中止；给 120 秒响应窗口，还不动才中止。
                    _soft_t = float(_STALL_SOFT.get(_nm) or 0)
                    if _soft_t and _last > _soft_t:
                        _STALL_SOFT.pop(_nm, None)    # 软指令之后有进展 → 本轮重新算
                        _STALL_SOFT.pop("n:" + _nm, None)
                        _soft_t = 0
                    if not _soft_t:
                        _STALL_SOFT[_nm] = _now
                        try:
                            push_directive(_nm, _stall_soft_hint(_nm, int(_idle)))
                        except Exception:                       # noqa: BLE001
                            logger.debug("卡死软处理指令写入失败", exc_info=True)
                        notes.append("「%s」%d 秒无进展 → 已让它停止当前步骤、重新安排/收尾"
                                     "（不直接中止，给 60 秒响应）" % (_nm, int(_idle)))
                        continue
                    if _now - _soft_t < 60:
                        continue              # 软指令刚发出去，等它响应（60 秒）
                    # ★ 2026-12-24（用户要求）：**不中止子智能体** —— 再下一条「停止当前任务 +
                    #   重新安排」指令（最多 2 次），然后继续等它。
                    _n_r = int(_STALL_SOFT.get("n:" + _nm) or 0)
                    if _n_r < 2 and not is_aborted(_nm):
                        _STALL_SOFT["n:" + _nm] = _n_r + 1
                        _STALL_SOFT[_nm] = _now
                        try:
                            push_directive(_nm, _stall_reassign_hint(_nm, int(_idle)))
                        except Exception:                       # noqa: BLE001
                            logger.debug("卡死重排指令写入失败", exc_info=True)
                        notes.append("「%s」%d 秒无进展 → 已让它停止当前任务、重新安排"
                                     "（第 %d 次重排；不中止，继续等）"
                                     % (_nm, int(_idle), _n_r + 1))
                        continue
                    # 重排 2 次仍不动 → 不再等它（**不中止它**），记 timeout，主循环跑剩下的；
                    # 它之后自己交差，结果仍会写回 board。
                    futures.pop(_f, None)
                    _err = ("等待超时：%d 秒无进展、已重排 2 次未响应（未中止它，可改派）"
                            % int(_idle))
                    results[_sp.get("key")] = {
                        "id": _sid, "name": _nm, "key": _sp.get("key"),
                        "state": "timeout", "task": _sp.get("task") or "",
                        "answer": "", "error": _err, "tools": [],
                        "ms": int(_idle * 1000), "model": _sp.get("model") or "",
                        "role": _sp.get("role") or "",
                        "deliverable": _sp.get("deliverable") or "",
                        "deps": list(_sp.get("deps") or []),
                        "send_to": list(_sp.get("send_to") or [])}
                    with lock:
                        _b2 = board.get(_sid) or {"id": _sid, "name": _nm}
                        _b2.update({"state": "error", "t": _now, "error": _err,
                                    "last": "等待超时（未中止）"})
                        board[_sid] = _b2
                    notes.append("「%s」%d 秒无进展 → 已 2 次重排未响应，不再等它（未中止）"
                                 % (_nm, int(_idle)))
                    _coord("⚠ 「%s」%d 秒无进展 → 已 2 次重排未响应，不再等它"
                           "（未中止，可 add_work 改派）" % (_nm, int(_idle)), state="error")
                    _room("主智能体", "协调",
                          "⚠ 「%s」%d 秒无进展、已 2 次重排未响应 → 先跳过它跑剩下的"
                          "（**没有中止它**，它交差仍会写回）；要改派请 add_work。"
                          % (_nm, int(_idle)), kind="msg")
                    try:
                        with _STAFF_LOCK:
                            _ALERTS.append({"t": _now, "who": _nm,
                                            "text": "「%s」%d 秒无进展、已重排 2 次仍不动 → 未中止，"
                                                    "请确认：改派 / 换人 / 继续等"
                                                    % (_nm, int(_idle)),
                                            "handled": False})
                    except Exception:                       # noqa: BLE001
                        logger.debug("卡死告警写入失败", exc_info=True)
            for f in done_f:
                sp = futures.pop(f)
                try:
                    res = f.result()
                except Exception as e:                      # noqa: BLE001
                    res = {"id": sp["id"], "name": sp["name"], "key": sp["key"],
                           "state": "error", "task": sp["task"], "answer": "",
                           "error": "%s: %s" % (type(e).__name__, e), "tools": [], "ms": 0,
                           "model": sp["model"], "role": sp.get("role") or "",
                           "deliverable": sp.get("deliverable") or "",
                           "deps": list(sp["deps"]), "send_to": list(sp["send_to"])}
                results[sp["key"]] = res
                # ★ 2026-12-21：主智能体实时协调 —— 谁交差了 / 解锁了谁 / 谁失败了
                try:
                    _ok = res.get("state") == "done"
                    _tgt = [s2["name"] for s2 in specs if sp["key"] in (s2.get("deps") or [])]
                    _cm = "「%s」%s（%.1fs）" % (sp["name"], "交差" if _ok else "失败",
                                              (res.get("ms") or 0) / 1000.0)
                    if _tgt and _ok:
                        _cm += " → 解锁下游：%s" % "、".join(_tgt[:4])
                    if res.get("retried"):
                        _cm += " · 已自动重试 %d 次" % int(res.get("retries") or 1)
                    _coord(_cm, state="done" if _ok else "error")
                except Exception:                           # noqa: BLE001
                    logger.debug("subagent 协调事件发送失败", exc_info=True)
                # 定向投递：把结论放进目标子智能体的收件箱（依赖它的下一批会直接读到）
                if res.get("state") == "done" and sp["send_to"]:
                    with lock:
                        for tgt in sp["send_to"]:
                            inboxes.setdefault(tgt, []).append({
                                "from": sp["name"], "text": res.get("answer") or "",
                                "t": time.time()})
                    for tgt in sp["send_to"]:
                        _tn = (spec_by_key.get(tgt) or {}).get("name") or tgt
                        _room(sp["name"], sp.get("role") or "成员",
                              "→ 给「%s」的结论：%s" % (_tn, clip_text(res.get("answer") or "", 200)),
                              kind="dm", to=_tn)
    finally:
        try:
            _live_stop.set()        # ★ 2026-12-23：生产结束 → 实时巡检收工
        except Exception:                                   # noqa: BLE001
            logger.debug("实时巡检停止失败", exc_info=True)
        try:
            # ★ 2026-12-23：wait=False —— 被中止/卡死的线程可能还挂着，wait=True 会把整个
            #   收尾又卡死（刚把主循环从卡死里救出来，不能在这儿又等回去）。
            # ★ 2026-12-25：老板叫停（_boss_break）时**不取消**排队中的子任务 —— 它们还在跑，
            #   取消掉就白干了；只是把控制权先还给主智能体去回话。
            if _boss_break:
                pool.shutdown(wait=False)
            else:
                pool.shutdown(wait=False, cancel_futures=True)
        except TypeError:
            try:
                pool.shutdown(wait=False)
            except Exception:                               # noqa: BLE001
                logger.debug("pool shutdown 失败", exc_info=True)
        except Exception:                                   # noqa: BLE001
            logger.debug("pool shutdown 失败", exc_info=True)

    # ★ 2026-12-25（用户要求）：老板中途 @ 了主智能体 → 立刻把控制权还回去，让主智能体马上回话。
    #   本批子智能体**不中止**（线程继续跑）；它们交差时各自会 push_directive 进主智能体收件箱，
    #   主智能体回完老板的话，用 patrol_subagents 看进度 / 收结论即可。
    if _boss_break:
        _still = sum(1 for _f in futures if not _f.done())
        return ("⏸ 【老板中途发话 → 立刻停手回话】\n"
                "老板刚在协作室 @ 了你（原话会在下一轮开头注入）。**现在就先回答他 / 按他说的立刻动手**。\n"
                "本批还有 %d 位子智能体在后台跑（没被中止）；它们交差时会各自把提醒发到你的收件箱，"
                "回完老板的话用 patrol_subagents 看进度。\n" % _still)

    # ---- 监督员：审全部交付物，不通过就打回给对应子智能体重做 ----
    review_log = []

    # ★ 2026-12-25（用户要求）：**按工作量分组派监督员** —— 一个监督员盯一组
    #   （不再 1 个子智能体配 1 个），组内几份交付物一起审，并核对「有没有偏离主智能体的方案」。
    #   只有 1 组时，_review_once 里那次「总审核」已经审过全部交付物了，这里不再重复调。
    def _group_review(rnd):
        outs = {}
        if len(_RVG) <= 1:
            return outs
        plan_lines = ["· %s（%s）：%s%s" % (
            sp["name"], sp.get("role") or "成员", clip_text(sp["task"], 120),
            ("｜交付：%s" % clip_text(sp.get("deliverable") or "", 60))
            if sp.get("deliverable") else "") for sp in specs[:12]]

        @_utag("supervise")
        def _one(grp):
            gname = grp["name"]
            gspecs = grp["specs"]
            # ★ 2026-12-20（用户要求：三处名单一致）：分组监督员也发一张员工卡 ——
            #   否则协作室在岗名单里有它，「智能体」面板却没有。
            try:
                _gwt = _watch_set(gname, "监管", [x["name"] for x in gspecs], "run",
                                  gen=run_gen,
                                  text="正在监管：%s（审交付物，第 %d 轮）"
                                       % ("、".join(x["name"] for x in gspecs), rnd))
                _emit({"type": "subagent", "id": "auto-" + gname,
                       "name": gname, "role": "监督员", "state": "run",
                       "text": _gwt})
            except Exception:                               # noqa: BLE001
                pass
            try:
                try:
                    _room(gname, "监督员",
                          "🛡 监督（第 %d 轮）：正在审 %d 个子智能体 —— %s（同时核对是否偏离主智能体方案）…"
                          % (rnd, len(gspecs), "、".join(x["name"] for x in gspecs)),
                          kind="monitor")
                except Exception:                           # noqa: BLE001
                    pass
                _ln = []
                if shared_text:
                    _ln.append("【共同约束】" + shared_text)
                _ln.append("【主智能体的方案（判断有没有偏离它）】\n总任务：%s\n共同约束：%s\n分工：\n%s"
                           % (clip_text(shared_text or (specs[0]["task"] if specs else ""), 300),
                              clip_text(shared_text or "-", 200), "\n".join(plan_lines)))
                for sp in gspecs:
                    r = results.get(sp["key"]) or {}
                    _ln.append("\n■ %s（角色：%s｜交付物：%s｜状态：%s）\n  结论：%s"
                               % (sp["name"], sp.get("role") or "-", sp.get("deliverable") or "-",
                                  "完成" if r.get("state") == "done" else "失败",
                                  (r.get("answer") or r.get("error") or "（无）")[:1500]))
                _ln.append("\n你负责上面这 %d 个子智能体；issues 里的 who 填对应子智能体的名字。"
                           % len(gspecs))
                if review_criteria:
                    _ln.append("\n【主智能体给的验收标准】" + review_criteria)
                _acc = []
                from . import deepseek_client as _ds
                for _k, _v in _ds.chat_stream_with_tools(
                        [{"role": "user", "content": "\n".join(_ln)}], _DEFAULT_MODEL, api_key,
                        [], lambda _n, _a: "（监督员不需要调用工具）",
                        max_rounds=1, temperature=0.2, max_tokens=1200, thinking=False,
                        system_prompt=_PS_REVIEW_SYS,
                        should_stop=stop_cb if callable(stop_cb) else None):
                    if _k == "content" and _v:
                        _acc.append(str(_v))
                _d = _parse_json_obj("".join(_acc).strip())
                _o = {"pass": True, "issues": []}
                if isinstance(_d, dict):
                    _o["pass"] = bool(_d.get("pass", True))
                    _iss = _d.get("issues")
                    if isinstance(_iss, list):
                        for it in _iss[:8]:
                            if isinstance(it, dict):
                                _o["issues"].append({
                                    "who": clip_text(
                                        it.get("who") or (gspecs[0]["name"] if len(gspecs) == 1 else ""),
                                        40),
                                    "problem": clip_text(it.get("problem") or it.get("issue") or "", 200),
                                    "fix": clip_text(it.get("fix") or it.get("suggest") or "", 200),
                                    "redo": bool(it.get("redo")),
                                })
                    if _o["issues"]:
                        _o["pass"] = False
                for sp in gspecs:
                    outs[sp["key"]] = _o
                try:
                    _room(gname, "监督员",
                          "审核（按组）：%s｜%s"
                          % ("通过" if _o["pass"] else "不通过（%d 处）" % len(_o["issues"]),
                             "、".join(x["name"] for x in gspecs)), kind="review")
                except Exception:                           # noqa: BLE001
                    pass
                try:
                    _gnames = "、".join(x["name"] for x in gspecs) or "-"
                    _gwt2 = _watch_set(
                        gname, "监管", [x["name"] for x in gspecs],
                        "done" if _o["pass"] else "idle", gen=run_gen,
                        text=("监管通过：%s" % _gnames) if _o["pass"]
                        else ("监管不通过：%s｜%d 处问题" % (_gnames, len(_o["issues"]))))
                    _emit({"type": "subagent", "id": "auto-" + gname,
                           "name": gname, "role": "监督员",
                           "state": "done" if _o["pass"] else "error",
                           "text": _gwt2[:200],
                           "answer": ("通过" if _o["pass"]
                                      else "不通过（%d 处）" % len(_o["issues"]))})
                except Exception:                           # noqa: BLE001
                    pass
            except Exception:                               # noqa: BLE001
                logger.debug("分组监督员审核失败", exc_info=True)

        _ths = [_spawn_child(_one, (grp,), label="监督:%s" % (grp.get("name") or ""))
                for grp in _RVG]
        for _t in _ths:
            _t.join(timeout=90)
        return outs


    @_utag("review")
    def _review_by_groups(rnd):
        """★ 2026-12-23（用户要求：协作提速、别重复审）：多组监督员时**直接按组审**
        （每组监督员审自己那一组，一次调用）—— 不再先做一遍「总审核」把同一批交付物再审一遍。
        返回结构与 _review_once 一致（pass / issues / ...）。"""
        rid = ("auto-监督员" if rnd == 1 else "rv%d" % rnd)
        rname = "监督员" if rnd == 1 else "监督员（复核 %d）" % rnd
        _rnames = [sp["name"] for sp in specs]
        _rwt = _watch_set(rname, "监管", _rnames, "run", gen=run_gen,
                          text="正在监管（按组，%d 组）：%s（第 %d 轮）"
                               % (len(_RVG), "、".join(_rnames) or "-", rnd))
        _emit({"type": "subagent", "id": rid, "name": rname, "state": "run",
               "role": "监督员", "text": _rwt})
        try:
            _room("监督员", "监督员",
                  "🛡 开始审核（第 %d 轮）：%d 组监督员分工审 %d 份交付物 …"
                  % (rnd, len(_RVG), len(specs)), kind="monitor")
        except Exception:                                   # noqa: BLE001
            logger.debug("collab_room 审核开始消息失败", exc_info=True)
        out = {"round": rnd, "pass": True, "score": None, "issues": [],
               "confidence": None, "cannot_verify": [], "rigor": "", "note": "", "raw": ""}
        try:
            _ps = _group_review(rnd)
        except Exception:                                   # noqa: BLE001
            logger.debug("分组监督员审核失败", exc_info=True)
            _ps = {}
        _seen_i = set()
        for _g in _RVG:
            _gs = _g.get("specs") or []
            if not _gs:
                continue
            _o = _ps.get(_gs[0]["key"])
            if not _o:
                out["pass"] = False
                out["issues"].append({
                    "who": _gs[0]["name"],
                    "problem": "监督员（%s）没给出审核结论" % (_g.get("name") or "监督员"),
                    "fix": "重新审核这一组"})
                continue
            if not _o.get("pass"):
                out["pass"] = False
                _oi = _o.get("issues") or []
                for it in _oi[:8]:
                    _k = (it.get("who"), it.get("problem"))
                    if _k in _seen_i:
                        continue
                    _seen_i.add(_k)
                    if len(out["issues"]) < 24:
                        out["issues"].append(it)
                if not _oi:
                    out["issues"].append({
                        "who": _gs[0]["name"],
                        "problem": "监督员（%s）判不通过" % (_g.get("name") or "监督员"),
                        "fix": "按主智能体方案核对后重做"})
        ans = ("通过" if out["pass"] else "不通过：%d 处问题" % len(out["issues"]))
        _rwt2 = _watch_set(rname, "监管", _rnames,
                           "done" if out["pass"] else "idle", gen=run_gen,
                           text="监管完：%s｜%s" % ("、".join(_rnames) or "-", ans))
        _emit({"type": "subagent", "id": rid, "name": rname, "role": "监督员",
               "state": "done" if out["pass"] else "error",
               "text": _rwt2[:200], "answer": ans,
               "review": {"round": rnd, "pass": bool(out["pass"]), "score": None,
                          "note": out["note"], "confidence": None, "cannot_verify": [],
                          "rigor": "按组审核：%d 组监督员各审自己那一组（已去掉重复的总审核）"
                                   % len(_RVG),
                          "issues": list(out["issues"])}})
        try:
            if out["pass"]:
                _room("监督员", "监督员", "审核：" + ans, kind="review")
            else:
                _iss = "；".join("[%s] %s → %s"
                                 % (x.get("who") or "?", x.get("problem") or "-",
                                    x.get("fix") or "-")
                                 for x in out["issues"][:4])
                _room("监督员", "监督员", "审核：%s｜%s" % (ans, _iss), kind="review")
        except Exception:                                   # noqa: BLE001
            logger.debug("collab_room 审核消息失败", exc_info=True)
        return out

    @_utag("review")
    def _review_once(rnd):
        # ★ 2026-12-23（用户要求：协作提速）：有多个组监督员 → 直接按组审（每组一次），
        #   不再先做总审核再按组审一遍（同一批交付物原来审两遍）。
        if len(_RVG) > 1:
            return _review_by_groups(rnd)
        # ★ 2026-12-31 修（同名卡）：第 1 轮的总监督员名字就是「监督员」——
        #   和自动派生登记的那张卡同名，却用了另一个 id（rv1）→ 画布上出现两张同名卡。
        rid = ("auto-监督员" if rnd == 1 else "rv%d" % rnd)
        rname = "监督员" if rnd == 1 else "监督员（复核 %d）" % rnd
        _rnames = [sp["name"] for sp in specs]
        _rwt = _watch_set(rname, "监管", _rnames, "run", gen=run_gen,
                          text="正在监管：%s（审交付物，第 %d 轮）"
                               % ("、".join(_rnames) or "-", rnd))
        _emit({"type": "subagent", "id": rid, "name": rname, "state": "run",
               "role": "监督员", "text": _rwt})
        # ★ 2026-12-22（用户要求）：监督员审核的实时情况也进协作室
        try:
            _room("监督员", "监督员",
                  "🛡 开始审核（第 %d 轮）：正在核对 %d 份交付物 …" % (rnd, len(specs)),
                  kind="monitor")
        except Exception:                                   # noqa: BLE001
            logger.debug("collab_room 审核开始消息失败", exc_info=True)
        lines = []
        if shared_text:
            lines.append("【共同约束】" + shared_text)
        for sp in specs:
            r = results.get(sp["key"]) or {}
            lines.append("\n■ %s（角色：%s｜交付物：%s｜状态：%s）\n  结论：%s"
                         % (sp["name"], sp.get("role") or "-",
                            sp.get("deliverable") or "-",
                            "完成" if r.get("state") == "done" else "失败",
                            (r.get("answer") or r.get("error") or "（无）")[:1500]))
        if review_criteria:
            lines.append("\n【主智能体给的验收标准】" + review_criteria)
        acc = []
        err = ""
        try:
            from . import deepseek_client as _ds
            for kind, val in _ds.chat_stream_with_tools(
                    [{"role": "user", "content": "\n".join(lines)}], _DEFAULT_MODEL, api_key,
                    [], lambda _n, _a: "（监督员不需要调用工具）",
                    max_rounds=2, temperature=0.2, max_tokens=2048, thinking=False,
                    system_prompt=_REVIEW_SYS,
                    should_stop=stop_cb if callable(stop_cb) else None):
                if kind == "content" and val:
                    acc.append(str(val))
                elif kind == "error":
                    err = str(val)
        except Exception as e:                              # noqa: BLE001
            err = "%s: %s" % (type(e).__name__, e)
        txt = "".join(acc).strip()
        data = _parse_json_obj(txt)
        out = {"round": rnd, "pass": True, "score": None, "issues": [],
               "confidence": None, "cannot_verify": [], "rigor": "",
               "note": "", "raw": txt[:1200]}
        if err:
            out["note"] = "监督员调用失败：" + clip_text(err, 200)
        elif not isinstance(data, dict):
            out["note"] = "监督员输出无法解析为 JSON，本轮不拦"
        else:
            out["pass"] = bool(data.get("pass", True))
            try:
                out["score"] = int(data.get("score"))
            except Exception:                               # noqa: BLE001
                out["score"] = None
            # ★ 2026-12-21（用户要求）：质检的严谨程度要明说 —— 把握多少、哪些没法核实
            try:
                _c = data.get("confidence")
                out["confidence"] = (round(max(0.0, min(1.0, float(_c))), 2)
                                     if _c is not None else None)
            except Exception:                               # noqa: BLE001
                out["confidence"] = None
            _cv = data.get("cannot_verify")
            if isinstance(_cv, str):
                _cv = [_cv]
            if isinstance(_cv, list):
                out["cannot_verify"] = [clip_text(x, 160) for x in _cv[:8]
                                        if clip_text(x, 160)]
            out["rigor"] = clip_text(data.get("rigor") or "", 200)
            iss = data.get("issues")
            if isinstance(iss, list):
                for it in iss[:12]:
                    if isinstance(it, dict):
                        out["issues"].append({
                            "who": clip_text(it.get("who") or it.get("name") or "", 40),
                            "problem": clip_text(it.get("problem") or it.get("issue") or "", 200),
                            "fix": clip_text(it.get("fix") or it.get("suggest") or "", 200),
                            # ★ 2026-12-23：整份不合格才标 redo=true（默认局部修补）
                            "redo": bool(it.get("redo")),
                        })
            if out["issues"]:
                out["pass"] = False
        # ★ 2026-12-25（用户要求）：监督员按工作量分组 → 每组只审自己那几个人，
        #   结果并入总审核（同一组的结论只并一次，不重复记问题）。
        try:
            _ps = _group_review(rnd)
            for _g in _RVG:
                _gs = _g.get("specs") or []
                if not _gs:
                    continue
                _o = _ps.get(_gs[0]["key"])
                if not _o:
                    continue
                if not _o.get("pass"):
                    out["pass"] = False
                    if _o.get("issues"):
                        for it in _o["issues"][:8]:
                            if len(out["issues"]) < 24:
                                out["issues"].append(it)
                    elif len(out["issues"]) < 24:
                        out["issues"].append({
                            "who": _gs[0]["name"],
                            "problem": "监督员（%s）判不通过" % _g.get("name", "监督员"),
                            "fix": "按主智能体方案核对后重做"})
        except Exception:                                   # noqa: BLE001
            logger.debug("分组监督员审核合并失败", exc_info=True)
        # ★ 2026-12-25（用户要求 · 事实抽查）：监督员放行之后，再从公共板抽 3~4 条硬事实
        #   真联网复核一遍 —— 对不上就是硬伤（判不通过 → 走打回）。失败静默跳过，不阻断。
        if out.get("pass"):
            try:
                _fc = []
                for _it in _board_items(board, lock):
                    if str(_it.get("vis") or "public") != "public" and not _it.get("pub"):
                        continue
                    _ft = str(_it.get("pub") or _it.get("answer") or "").strip()
                    if _ft:
                        _fc.append({"who": _it.get("name") or "", "text": _ft})
                if _fc:
                    _fiss, _fsum = fact_spot_check(
                        _fc, api_key, _DEFAULT_MODEL,
                        stop_cb=stop_cb if callable(stop_cb) else None)
                    if _fsum:
                        out["note"] = (out.get("note") or "") + \
                            ("｜" if out.get("note") else "") + _fsum
                        try:
                            _room("监督员", "监督员", "🔍 " + _fsum, kind="review")
                        except Exception:                       # noqa: BLE001
                            logger.debug("事实抽查房间消息失败", exc_info=True)
                    if _fiss:
                        out["issues"] = list(out.get("issues") or []) + _fiss
                        out["pass"] = False
            except Exception:                                   # noqa: BLE001
                logger.debug("事实抽查钩子失败", exc_info=True)
        ans = ("通过（%s 分）" % out["score"]) if out["pass"] else (
            "不通过：%d 处问题" % len(out["issues"]))
        if out["note"]:
            ans += "｜" + out["note"]
        if out.get("confidence") is not None:
            ans += "｜把握 %d%%" % int(round(out["confidence"] * 100))
        if out.get("cannot_verify"):
            ans += "｜无法核实 %d 项" % len(out["cannot_verify"])
        _rwt2 = _watch_set(rname, "监管", [sp["name"] for sp in specs],
                           "done" if out["pass"] else "idle", gen=run_gen,
                           text="监管完：%s｜%s"
                                % ("、".join(sp["name"] for sp in specs) or "-", ans))
        _emit({"type": "subagent", "id": rid, "name": rname, "role": "监督员",
               "state": "done" if out["pass"] else "error",
               "text": _rwt2[:200], "answer": ans,
               # ★ 2026-12-21：把审核明细（谁 / 问题 / 建议 + 严谨度）一起发给前端，
               #   质检不通过时用户能在沙箱列表里逐条看到到底哪里有问题
               "review": {"round": rnd, "pass": bool(out["pass"]),
                          "score": out["score"], "note": out["note"],
                          "confidence": out.get("confidence"),
                          "cannot_verify": list(out.get("cannot_verify") or []),
                          "rigor": out.get("rigor") or "",
                          "issues": list(out["issues"])}})
        try:
            _extra = ""
            if out.get("rigor"):
                _extra += "｜严谨度说明：" + clip_text(out["rigor"], 120)
            if out.get("cannot_verify"):
                _extra += "｜无法核实：" + "；".join(out["cannot_verify"][:3])
            if out["pass"]:
                _room("监督员", "监督员", "审核：" + ans + _extra, kind="review")
            else:
                _iss = "；".join("[%s] %s → %s"
                                % (x.get("who") or "?", x.get("problem") or "-",
                                   x.get("fix") or "-")
                                for x in (out.get("issues") or [])[:4])
                _room("监督员", "监督员", "审核：%s｜%s%s" % (ans, _iss, _extra),
                      kind="review")
        except Exception:                                   # noqa: BLE001
            logger.debug("collab_room 审核消息失败", exc_info=True)
        return out

    # ★ 2026-12-30：本轮已中止（被新任务取代 / 用户点了停止）→ 监督、质检、打回重做全部跳过
    #   （原来还会去调监督员/质检员，白烧一轮 token 再走人）。
    _aborted = (not _alive()) or (callable(stop_cb0) and bool(stop_cb0()))
    # ★ 2026-12-25（用户要求）：监督员 / 质检员默认各 1 名 —— 一个都没有（显式写 0）就不审核、不终检
    #   （省下这几轮 LLM 调用）；只派了监督员就只跑监督、只派了质检员就只跑终检。
    if review_on and specs and not _aborted and (_RVG or _QCG):
        _qc_extra_used = False      # ★ 2026-12-25（用户要求 · 打回必改）：终检打回时强制多改 1 轮
        for rnd in range(1, review_rounds + 3):
            rvres = _review_once(rnd) if _RVG else {"pass": True, "issues": [], "round": rnd}
            review_log.append(rvres)
            _qc_rejected = False
            if rvres.get("pass"):
                # ★ 2026-12-27（用户要求，质量排第一）：监督员通过 ≠ 可以交付 ——
                #   还要过「质检员终检」这一关（同步、带工具看产物、极严）。
                #   终检不通过 → 当成不通过，走下面的打回重做。
                _qcf = _qc_final(rnd) if _QCG else None
                if _qcf is None or _qcf.get("pass"):
                    break
                rvres = _qcf
                _qc_rejected = True
            if rnd > review_rounds:
                if _qc_rejected and not _qc_extra_used:
                    # ★ 2026-12-25（用户要求）：终检打回 → 即使已到返工轮次上限，也**强制再改一轮**
                    #   （只多 1 轮），改完必须再过一次终检；不允许「打回还照样交付」。
                    _qc_extra_used = True
                    notes.append("终检打回：强制再改一轮（不允许打回仍交付）")
                else:
                    break
            # 打回：issues 里的 who 对到子任务 → 重做它 + 它的下游（下游是基于旧结论做的，也得跟着改）
            hit = []
            hit_issue = {}
            hit_issues = {}      # ★ 2026-12-23（用户要求）：该员工的**全部**问题（原来只留第一条，其余丢了）
            for it in rvres.get("issues") or []:
                k = _match_key(it.get("who") or "", specs)
                if not k and rvres.get("_qc"):
                    # 终检没点名是谁 → 算在全部已完成的子智能体头上（质量第一，不许漏）
                    for sp in specs:
                        if sp["key"] in results and sp["key"] not in hit:
                            hit.append(sp["key"])
                            hit_issue[sp["key"]] = it
                            hit_issues.setdefault(sp["key"], []).append(it)
                    continue
                if k and k in results:
                    if k not in hit:
                        hit.append(k)
                        hit_issue[k] = it
                    hit_issues.setdefault(k, []).append(it)
            if not hit:
                break
            _by = "质检员终检" if rvres.get("_qc") else "监督员"
            # ★ 2026-12-23（用户要求）：质量不过关**不许一上来就打回** —— 上级先读懂内容与方向，
            #   能自己小规模改好就亲自操刀改（改完不打回、进下一轮复核）；救不回来才打回。
            try:
                hit = _leader_triage(hit, hit_issues, results, spec_by_key, _by, _room, _coord)
            except Exception:                               # noqa: BLE001
                logger.debug("leader_triage 失败", exc_info=True)
            if not hit:
                continue                                    # 全由上级自己改好了 → 不打回
            # ★ 2026-12-21：主智能体实时协调 —— 质检打回后决定谁重做
            try:
                _coord("%s不通过（%d 处问题）→ 打回重做：%s"
                       % (_by, len(rvres.get("issues") or []),
                          "、".join(spec_by_key[k]["name"] for k in hit if k in spec_by_key)),
                       state="run")
            except Exception:                               # noqa: BLE001
                logger.debug("subagent 打回协调事件发送失败", exc_info=True)
            try:
                _room("主智能体", "协调",
                      "打回重做：%s不通过（%d 处问题）→ %s"
                      % (_by, len(rvres.get("issues") or []),
                         "、".join(spec_by_key[k]["name"] for k in hit if k in spec_by_key)),
                      kind="plan")
            except Exception:                               # noqa: BLE001
                logger.debug("collab_room 打回消息失败", exc_info=True)
            grew = True
            while grew:
                grew = False
                for sp in specs:
                    if sp["key"] not in hit and any(d in hit for d in sp["deps"]):
                        hit.append(sp["key"])
                        grew = True
            # 按依赖顺序重做：先被点名的，再下游
            # ★ 2026-12-22（成本优化）：记下打回前的交付物原文，重做后一字未变就不再复核
            _snap = {k: (results[k].get("answer") or "") for k in hit if k in results}
            left = list(hit)
            guard = 0
            while left and guard < 30:
                guard += 1
                for k in list(left):
                    sp = spec_by_key[k]
                    if not all((d not in hit) or (d not in left) for d in sp["deps"]):
                        continue
                    it = hit_issue.get(k) or {}
                    # ★ 2026-12-23（用户要求）：打回**不要全部推倒重来** —— 默认走「局部修补」：
                    #   把全部问题点逐条列清，只改点到的几处，其余保持原样（能救回来的就救回来）；
                    #   只有审核方明确标了 redo=true 或问题多到 ≥7 条（整体不合格）才整份重做。
                    _iss_k = hit_issues.get(k) or ([it] if it else [])
                    _iss_lines = []
                    for _ii, _x in enumerate(_iss_k[:10]):
                        _loc = _x.get("where") or _x.get("dimension") or ""
                        _iss_lines.append(
                            "%d) %s问题：%s → 怎么改：%s"
                            % (_ii + 1, ("【%s】" % _loc) if _loc else "",
                               _x.get("problem") or "-", _x.get("fix") or "-"))
                    _iss_txt = ("\n".join(_iss_lines)
                                or "上游改了，请按最新上游结论同步更新")
                    _redo = bool(it.get("redo")) or len(_iss_k) >= 7
                    if _redo:
                        extra = ("【%s打回 · 整份重做】\n问题：%s\n修改要求：%s\n"
                                 "你上一版结论：%s"
                                 % (_by, it.get("problem") or "整体不合格",
                                    it.get("fix") or "-",
                                    clip_text(results[k].get("answer") or "", 1200)))
                    else:
                        extra = (
                            "【%s打回 · 局部修补：只改下面点到的几处，其余保持原样】\n"
                            "要改的 %d 处：\n%s\n"
                            "【硬要求】\n"
                            "1) 只改上面列出的这几处；上一版里**没被点到的内容一律保持原样**"
                            "（不要推倒重写、不要换结构 / 换风格 / 换标题 / 换数据）。\n"
                            "2) 已有产物文件的：在原文件上改（edit_office 局部改 / 局部写入），"
                            "不要另做一份新文件。\n"
                            "3) 改完用 2~4 行说清：改了哪几处、分别怎么改、其余哪里没动。\n"
                            "【你上一版的交付（底稿，在它基础上改）】\n%s"
                            % (_by, len(_iss_k), _iss_txt,
                               clip_text(results[k].get("answer") or "", 1600)))
                    new_res = _worker(sp, extra=extra)
                    new_res["revised"] = True
                    results[k] = new_res
                    if sp["send_to"]:
                        with lock:
                            for tgt in sp["send_to"]:
                                inboxes.setdefault(tgt, []).append({
                                    "from": sp["name"] + "（修订版）",
                                    "text": new_res.get("answer") or "", "t": time.time()})
                    left.remove(k)
            if left:
                break
            # ★ 2026-12-22（成本优化）：打回重做后交付物**一字未变** → 下一轮复核只会得出同样的
            #   结论（监督员 + 质检员终检再烧一遍 token）。这里直接收尾，不再白跑一轮。
            try:
                _same = bool(_snap) and all(
                    (results[k].get("answer") or "") == _snap.get(k)
                    for k in _snap if k in results)
                # ★ 2026-12-22（复核员②）：质检员终检会读真实文件 —— 重做时动过写盘类工具
                #   就不算「没变」，照常走下一轮复核（宁可贵一点，也别漏掉改过的产物）。
                if _same:
                    # ★ 2026-12-22（质检指出漏了 library / write_code 等）→ 按 tools.py
                    #   实际工具名把**所有会落盘的**都列上（宁可少省一轮，也别漏掉改过的产物）
                    _WROTE = ("write_file", "append_file", "make_docx", "make_pptx",
                              "make_xlsx", "edit_office", "generate_image", "edit_image",
                              "compose_images", "cutout_image", "composite_image",
                              "video_edit", "tts_speak", "avatar_speak",
                              "save_image_to_library", "library", "write_code",
                              "workspace_write", "workspace_delete", "workspace_move",
                              "workspace_pack", "save_skill", "delete_skill",
                              "selfdev_write", "selfdev_patch", "selfdev_apply",
                              "selfdev_insert_after", "github_push",
                              "remember", "schedule_task", "watch_create")
                    if any(t in _WROTE
                           for k in _snap if k in results
                           for t in (results[k].get("tools") or [])):
                        _same = False
                if _same:
                    notes.append("复核降频：打回重做后 %d 份交付物未变，跳过下一轮复核"
                                 % len(_snap))
                    break
            except Exception:                               # noqa: BLE001
                logger.debug("复核降频判定失败", exc_info=True)

    # ★ 2026-12-26（用户要求）：质检员是异步跑的 —— 汇总前等它们收尾（最多 20 秒/个），
    #   这样质检结论能进汇总，画布里也能看到「质检员」的卡片
    # ★ 2026-12-23（用户要求：别在等待上磨时间）：共享一个 20 秒 deadline ——
    #   原来是每个质检线程各等 20 秒（串行 20×N 秒），现在总共最多等 20 秒。
    _qc_dl = time.time() + 20.0
    for _tq in list(_QC_THREADS):
        try:
            _tq.join(timeout=max(0.0, _qc_dl - time.time()))
        except Exception:                                   # noqa: BLE001
            logger.debug("subagent 等待质检员超时", exc_info=True)

    # ★ 2026-12-31（用户要求）：**主智能体断后收尾** —— 收尾前把本轮派生的后台线程
    #   （质检员 / 开会发言 / 中途巡检 / 分组监督员）全部等干净，不留孤儿线程。
    _left_thr, _done_thr = _drain_children(timeout=20.0)
    if _left_thr:
        notes.append("断后：仍有 %d 条后台线程没结束（%s）—— 已放弃等待（都是 daemon，"
                     "不会再往协作室写结论）" % (len(_left_thr), "、".join(_left_thr[:5])))

    results_list = []
    for sp in specs:
        r = results.get(sp["key"])
        if not isinstance(r, dict):
            r = {"id": sp["id"], "name": sp["name"], "key": sp["key"], "state": "error",
                 "task": sp["task"], "answer": "", "error": "没有拿到执行结果",
                 "tools": [], "ms": 0, "model": sp["model"],
                 "role": sp.get("role") or "", "deliverable": sp.get("deliverable") or "",
                 "deps": list(sp["deps"]), "send_to": list(sp["send_to"])}
        results_list.append(r)

    dur_ms = int((time.time() - t_all) * 1000)
    n_err = sum(1 for r in results_list if r.get("state") in ("error", "timeout"))
    n_ok = len(results_list) - n_err
    n_retry = sum(1 for r in results_list if r.get("retried"))
    n_rev = sum(1 for r in results_list if r.get("revised"))

    # ★ 2026-12-22：本轮已被新任务取代 → 不写账本、不写协作室收尾
    # ★ 2026-12-30 修（用户报「子智能体被中止、结果没拿到」）：**已经跑出来的结论照样还回去** ——
    #   原来这里直接把整批结果扔掉、只回一句「已中止（成功 N / 失败 M）」，
    #   实测 4 个子智能体全部跑完也一个字都没交出去。中止只影响「要不要写账本/发收尾消息」，
    #   不影响把结果交回给主智能体。
    _aborted = (not _alive()) or (callable(stop_cb0) and bool(stop_cb0())) or _aborted

    if not _aborted:
        # ---- 记进 RSI 账本（和沙箱任务同一套落盘）----
        try:
            from . import sandbox_ledger
            sandbox_ledger.record_subagents({
                "prompt": "并行子智能体 × %d：%s" % (
                    len(results_list), "；".join(r["name"] for r in results_list[:8])),
                "subagents": results_list,
                "duration_ms": dur_ms,
                "review": (review_log[-1] if review_log else None),
                "review_rounds": len(review_log),
            })
        except Exception:                                   # noqa: BLE001
            logger.warning("[subagent] 写账本失败", exc_info=True)

    # ---- 汇总给主智能体 ----
    head = ("【并行子智能体结果】共 %d 个，用时 %.1f 秒（成功 %d / 失败 %d"
            % (len(results_list), dur_ms / 1000.0, n_ok, n_err))
    if n_retry:
        head += "，重试 %d" % n_retry
    if n_rev:
        head += "，审核打回重做 %d" % n_rev
    head += "）"
    if _left_thr:
        head += "｜断后：%d 条后台线程已结束，%d 条超时未结束（%s）" % (
            _done_thr, len(_left_thr), "、".join(_left_thr[:5]))
    else:
        head += "｜断后：%d 条后台线程已全部结束" % _done_thr
    parts = [head]
    if _aborted:
        parts.append("（注意：本轮中途被中止 —— 用户点了停止或来了新任务；"
                     "下面是中止前已经拿到的结果，没跑完的那几个是失败状态。）")
    if notes:
        parts.append("（调度提示：" + "；".join(notes[:5]) + "）")
    for r in results_list:
        tag = ""
        if r.get("role"):
            tag += "｜角色：%s" % r["role"]
        if r.get("deps"):
            tag += "｜依赖：%s" % "、".join(r["deps"])
        if r.get("revised"):
            tag += "｜审核后已重做"
        if r.get("retried"):
            tag += "｜重试过"
        if r.get("truncated"):
            tag += "｜被轮次上限截断（结论可能不完整）"
        if r["state"] == "timeout":
            parts.append("\n■ %s（等待超时%s）\n  任务：%s\n  错误：%s"
                         % (r["name"], tag, clip_text(r["task"], 160),
                            clip_text(r.get("error") or "卡死超时，已中止", 300)))
        elif r["state"] == "error":
            parts.append("\n■ %s（失败%s）\n  任务：%s\n  错误：%s"
                         % (r["name"], tag, clip_text(r["task"], 160),
                            clip_text(r["error"], 300)))
        else:
            parts.append("\n■ %s（%.1fs · 用了 %s%s）\n  任务：%s\n  结论：%s"
                         % (r["name"], r["ms"] / 1000.0,
                            "、".join(r["tools"][:8]) or "无工具", tag,
                            clip_text(r["task"], 160), r["answer"][:2000]))
    if review_log:
        last = review_log[-1]
        _down = any("复核降频" in str(x) for x in notes)
        parts.append("\n【监督员审核】%s%s"
                     % ("通过" if last.get("pass") else (
                         "未通过（复核降频：重做后交付物未变，未再复核；主智能体可决定是否改派）"
                         if _down else "未通过（已达返工轮次上限，"
                         "主智能体可决定是否改派）"),
                        ("｜得分 %s" % last["score"]) if last.get("score") is not None else ""))
        if not last.get("pass"):
            parts.append("⛔ 【未通过 · 禁止交付】审核/终检未通过：**不得给出下载链接、不得宣称已完成**；"
                         "要么按上面 issues 再改一轮（可 add_work 派回原员工），"
                         "要么在回复里如实写明未通过项与原因。")
        if last.get("note"):
            parts.append("  说明：%s" % last["note"])
        for it in (last.get("issues") or [])[:8]:
            parts.append("  · [%s] %s → 建议：%s"
                         % (it.get("who") or "?", it.get("problem") or "-",
                            it.get("fix") or "-"))
        if len(review_log) > 1:
            parts.append("  共审核 %d 轮，打回 %d 轮" % (len(review_log), len(review_log) - 1))
    # ★ 2026-12-26（用户要求）：质检员的结论也写进汇总（通过几次 / 不通过几处 / 怎么改）
    if _QC_LOG:
        _qf = [x for x in _QC_LOG if not x.get("pass")]
        parts.append("\n【质检员质检】共 %d 次（通过 %d / 不通过 %d）"
                     % (len(_QC_LOG), len(_QC_LOG) - len(_qf), len(_qf)))
        for x in _qf[:6]:
            for it in (x.get("issues") or [])[:3]:
                parts.append("  · [%s · %s] %s → 建议：%s"
                             % (x.get("who") or "?",
                                it.get("where") or it.get("dimension") or "-",
                                it.get("problem") or "-", it.get("fix") or "-"))
    # ★ 2026-12-23（用户要求）：边生产边巡检的「即时抽查」结论也写进汇总
    try:
        with _live_lock:
            _ll = list(_live_log)
        if _ll:
            _lf = [x for x in _ll if not x.get("pass")]
            parts.append("\n【监督员 · 边生产边抽查】共 %d 人（通过 %d / 有疑点 %d）"
                         % (len(_ll), len(_ll) - len(_lf), len(_lf)))
            for x in _lf[:6]:
                for it in (x.get("issues") or [])[:2]:
                    parts.append("  · [%s] %s → 建议：%s"
                                 % (x.get("who") or "?", it.get("problem") or "-",
                                    it.get("fix") or "-"))
    except Exception:                                       # noqa: BLE001
        logger.debug("实时抽查汇总追加失败", exc_info=True)
    if _auto_lead_note:
        parts.append(_auto_lead_note)
    if _dedupe_note:
        parts.append(_dedupe_note)
    # ★ 2026-12-21：主智能体收尾协调（把这一轮的结果汇成一句话推给前端时间线）
    # ★ 2026-12-30：中止了就别再往时间线 / 协作室写「收尾」（这一轮已经不归它了）
    if not _aborted:
        try:
            # ★ 2026-12-23（用户要求）：异常停下（失败 / 被中止）不许就这么标红晾着 ——
            #   上级立刻接手：卡片改成「上级决策中」（正常色 + 写清在等什么），并登记待确认，
            #   等主智能体给出决策（add_work 重派 / 换人 / 自己补做 / 明确收尾）再落定。
            _failn = [str(r.get("name") or "?") for r in results_list
                      if r.get("state") != "done"]
            _dec_txt = ("；⚠ 异常停下 %d 位（%s）→ 上级已接手决策：重新派活 / 换人 / 自己补做 / 明确收尾"
                        % (len(_failn), "、".join(_failn[:6]))) if _failn else ""
            if _failn:
                _react_pending_add(_failn, "异常停下（失败/被中止）")
                try:
                    parts.append("⚠【上级必须立刻决策】以下员工异常停下：%s —— "
                                 "① 需要继续 → 立刻 add_work 重派（或换人重派）；"
                                 "② 不需要 → 回复里写明「<名字>：当前任务已完成，不需要再次激活」"
                                 "并 patrol_subagents(no_reactivate=[...]) 留痕；"
                                 "③ 自己能补就自己补。不许搁着不管。"
                                 % "、".join(_failn[:6]))
                except Exception:                           # noqa: BLE001
                    logger.debug("异常停下决策提示追加失败", exc_info=True)
            _coord("收尾：成功 %d / 失败 %d，用时 %.1fs%s"
                   % (n_ok, n_err, dur_ms / 1000.0,
                      (("；监督员：%s" % ("通过" if (review_log and review_log[-1].get("pass"))
                                              else "未通过")) if review_log else "")
                      + (("；质检员：%s" % ("通过" if all(x.get("pass") for x in _QC_LOG)
                                         else "不通过 %d 处"
                                              % sum(len(x.get("issues") or []) for x in _QC_LOG)))
                         if _QC_LOG else "")
                      + _dec_txt),
                   state="wait" if _failn else "done")
        except Exception:                                   # noqa: BLE001
            logger.debug("subagent 收尾协调事件发送失败", exc_info=True)
        try:
            # ★ 2026-12-24（用户要求）：重要产出不折叠 —— 主智能体收尾也把详细内容直接汇报出来
            _sl = ["🏆 重要产出 · 主智能体汇总：成功 %d / 失败 %d，用时 %.1fs%s"
                   % (n_ok, n_err, dur_ms / 1000.0,
                      ("；监督员：%s" % ("通过" if (review_log and review_log[-1].get("pass"))
                                            else "未通过")) if review_log else "")]
            for _r in results_list:
                _sl.append("\n■ %s（%s）\n%s"
                           % (_r.get("name") or "?",
                              "完成" if _r.get("state") == "done" else "失败",
                              clip_text(_r.get("answer") or _r.get("error") or "（无）", 400)))
            _room("主智能体", "协调", "\n".join(_sl), kind="summary",
                  meta={"important": True})
        except Exception:                                   # noqa: BLE001
            logger.debug("collab_room 收尾消息失败", exc_info=True)
    parts.append("\n（以上是各子智能体的结论 + 审核意见，请综合后回复用户；"
                 "需要文件/成品时以子智能体实际产出的为准；"
                 "若审核未通过或有人失败，你可以按意见再派一轮或自己补做。）")
    # ★ 2026-12-23（用户要求 · 分组调度）：返回文案追加一行「任务规模评估 → 建议」
    try:
        _ssz = assess_task_size(" ".join(str(s.get("task") or "") for s in specs))
        _sadv = {
            "small": "规模小 —— 这类活主智能体自己直接做就行，不必派子智能体",
            "medium": ("规模中等 —— 建议先派 1~2 位 tier=\"lead\" 的中层领导，"
                       "每位领导自己再派 2~4 名组员"),
            "large": ("规模较大 —— 建议先派 2~N 位 tier=\"lead\" 的中层领导分头带组并行，"
                       "领导只能调度本组、每组 ≤%d 人" % GROUP_MEMBER_MAX),
        }.get(_ssz, "")
        _grp_note = "；".join("%s→%s(%s)" % (sp["name"], sp.get("group") or "-",
                                               sp.get("tier") or "member") for sp in specs[:12])
        parts.append("\n任务规模评估：%s → 建议：%s｜分组：%s" % (_ssz, _sadv, _grp_note))
    except Exception:                                       # noqa: BLE001
        logger.debug("任务规模评估追加失败", exc_info=True)
    # ★ 2026-12-21（用户要求）：自动派生的监督员 / 质检员（含终检）**每轮结束都撤掉**，
    #   下一轮按需重新派 —— 否则一轮轮累积，占着在岗名单（实测累积到 7~9 位）。
    try:
        from . import collab_room as _cr_ret
        _ret = [g["name"] for g in (list(_RVG) if review_on else [])]
        _ret += [g["name"] for g in _QCG]
        _ret.append("质检员（终检）")
        _ret = [x for x in dict.fromkeys(_ret) if x]
        if _ret:
            _cr_ret.retire_auto_derived(_ret)
            for _rn in _ret:
                try:
                    _w = dict(_WATCH.get(_rn) or {})
                    _wtg = "、".join(_w.get("targets") or []) or "-"
                    _emit({"type": "subagent", "id": "auto-" + str(_rn), "name": _rn,
                           "role": ("监督员" if _rn.startswith("监督员") else "质检员"),
                           "state": "removed",
                           "text": "本轮已收工｜%s过：%s（下一轮按需重新派）"
                                   % (_w.get("verb") or "监管", _wtg)})
                except Exception:                           # noqa: BLE001
                    pass
    except Exception:                                       # noqa: BLE001
        logger.debug("撤下自动派生员工失败", exc_info=True)
    _inb2 = main_inbox_text()     # ★ 2026-12-24：主智能体收件箱（失败待处理 / 等决策的提醒）
    if _inb2:
        parts.append(_inb2)
    return "\n".join(parts)
