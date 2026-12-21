# 本轮改动记录 · v3 多智能体协作机制（2026-12-22）

- 作者：文档员（技术文档员）｜ 初稿 01:05 ~ 01:15｜**修订 01:25**（按质检员打回意见：回填 L1 的复核员 P1 明细，结论同步为「验收不通过」）｜**二次修订 01:42**（主智能体 01:38 修完 P1-1 / P1-2 / P1-3 + P2 → 新增 §8 修复记录，首页状态改「已修复、待复验」）｜**三次修订 01:58**（按质检员打回意见：写清「待复验」＝**待主智能体最终确认**，补上复验时间与结论出处 —— 复验员 01:45:23 / 01:51:16，协作室消息 id 116752 / 117455；如实记入 01:47 后场景 12 复红 → §8.4）
- 项目根：`D:\local-multimodal-src`
- 范围：本文件只做记录，**不改 `backend/` 任何代码**（本报告所有代码落点均只读核对）
- 口径：用户本轮 8 条要求 → **R1–R8**（`coop_v3/spec_mech_v3.md` §1）；可验收条目 **AC-01–AC-22**（同文件 §3）
- 证据原则：§4 的数字都是**本机实跑**结果；其中 `test_mech_v3.py`、`test_precise.py`、`review_precise_recheck.py`、`verify_mem`、`verify_kb` 和 11 个 feature tests 由本文档员亲手复跑确认（文中标「文档员亲跑」）；§8.2 的 `test_mech_v3.py` 7/7 为文档员 01:40 修复后亲跑确认（01:53 复跑仍 7/7）；复验员（独立复验工程师）的复验结论、探针原话与出处见 §8.4（协作室消息 id 116752 / 117455）
- **当前验收状态：已修复、待复验**（「待复验」＝**待主智能体最终确认**，不是没人复验过）
  - **复验已做、结论已出**：复验员（独立复验工程师，只读、探针跑在临时目录 / `MM_DATA_DIR` 沙箱）于 **2026-12-22 01:45:23**（首出）与 **01:51:16**（修订版）两次给出复验结论，出处＝协作室消息 **id 116752**、**id 117455**（sender=复验员，role=独立复验工程师）：**P1-1 PASS｜P1-2 PASS｜P1-3 PASS｜P2 PASS**（逐条探针原话见 §8.4）。
  - **回归**：`test_mech_v3` 7/7（复验员 01:45 / 文档员 01:40、01:53 亲跑）、`test_precise` **15/15**（复验员 01:45 时点）、`review_precise_recheck` 7/7、11 个 feature tests 全过。
  - **⚠ 复验后的观察项（结论以 14/15 为准，主智能体 01:56 已确认）**：01:47 之后复验员重跑 `test_precise` 得 **14 / 15**，唯一红项 = 场景 12（`verify_mem` 残留 1 条 `c38b1d709715be33`）—— 根因是 01:44:56 自迭代维护改写了 `data/memory/long_term.json` 的长期记忆、key 变了而 `mem_vec` 未重建（数据层漂移，**与 P1-1 / P1-2 / P1-3 / P2 的修复无关**）；`coop_v3/test_precise_result.md`（01:51:02，复验员重写）现为 14 / 15，详见 **§8.4**。
  - **历史记录**：复核员（独立复核工程师）01:21 终评 **「验收：不通过｜P1 共 3 条」**（明细见 §5 **L1** / §4.4）；**主智能体 01:38 已修完 3 条 P1 + 1 条 P2**，逐条修复见 §8.1。转「通过」只差主智能体对 §8.4 观察项的最终确认

---

## 1. 上一轮停点与本轮补完的遗漏

### 1.1 上一轮停点（12-21 夜 ~ 12-22 00:39 完成）

| # | 上一轮完成项 | 落点 / 交付物 | 收尾时状态 |
|---|---|---|---|
| 1 | **RAG 精准链路**（用户 5 条：按原意归类 / 精准切分 / 向量零错配 / 引用校准 / 智能体自验证） | `backend/ragchunk.py`（标题=硬边界、短尾同话题才并、块带 `s/e` 字符偏移）、`backend/ragstore.py`（`kb_vec` 带 `topic/topic_sim/s/e`、类中心按块数加权、`kb_topic_memo` 防漂移）、`backend/deepread.py`（`apply_kb_topics`；`verify_kb` 新增「归类 / 偏移回定位 / 引用校准」三项；`run_kb` 失败保留旧数据）、`backend/kb.py`（`reindex(force=True)` 后内存索引 == SQLite） | 复核员 D1–D12 返工后：`review_precise_recheck.py` **7/7 PASS**；`test_precise.py` **14/15**（唯一 FAIL = 场景 12 `verify_mem` 报「残留 1 条」） |
| 2 | **3 个主智能体协作工具** | `meet_subagents`（开会）/ `revise_subagent`（任务中微调）/ `add_work`（给 1~N 个子智能体派新活）：`backend/tools.py` 定义 schema（L3740/3770/3797）+ `collab_enabled` 闸内挂载（L1801-1803）+ dispatch 分支（L3938/3942/3946）；`backend/subagent.py` 实现 `main_meet` / `revise` / `add_work`；子智能体 `_BLOCKED` 屏蔽（subagent.py:47）；协同关提示覆盖（main.py:8322；运行时 `_collab_blocked`） | 回归验证员 00:41–00:46 只读检查：**7 项 PASS / 0 项 FAIL** |
| 3 | 回归验证员遗留的**唯一缺口** | `coop_v3/regress_check_20261222.md`：存量数据漂移 → `data/memory/long_term.json` 于 00:23:14 被自迭代改写，旧 key `63ec0d1c3d8da872` 被 `c38b1d709715be33` 取代，但 `mem_vec` 未同步（127 条记忆 vs 127 行 mem_vec：1 条旧残留 + 1 条缺向量）→ `test_precise` 场景 12 报红 | **本轮补完**（见 1.2） |

### 1.2 本轮找到并补完的遗漏

| 遗漏 | 现象 | 处置 | 复验结果 |
|---|---|---|---|
| **mem_vec 残留 1 条** | `deepread.verify_mem()` 报「索引条目与当前记忆一致（无残留旧条目）」失败：残留 `63ec0d1c3d8da872` 1 条 | ① 用 `deepread.run_mem(force=True)` 重建记忆向量索引；② **根因补漏**：`backend/memory.py` 的 `_index_touch()`（L270-282）新增「记忆写入后同步 mem_vec」：`deepread.mem_items()` → `ragchunk.embed_texts()` → `ragstore.mem_replace()`，任何失败只记 debug、不影响记忆本身 —— 以后写记忆不经过深度阅读也不会再漂移（⚠ 这条补漏本身带出 L1-P1-1：embed 失败时会清空 mem_vec，见 §5） | `verify_mem(sample=4)` = **ok=True**：127 条、缺向量 0 条、dims=[512]、文本与 sha1 一一对应（文档员 01:05 亲跑） |
| **test_precise.py 14/15 → 15/15** | 上轮唯一 FAIL = 场景 12（即上面的 mem_vec 漂移） | mem_vec 重建后重跑 | **通过 15 / 15**，rc=0，19.6s（文档员 01:06 亲跑；结果表已写回 `coop_v3/test_precise_result.md`） |
| 旁证：kb 未受波及 | — | — | `verify_kb(sample=8)` = **ok=True**，n=6，14/14 项检查通过（文档员亲跑） |
| 旧岗位名清零 | 上一轮存在「质量监督员 / 审核员」两种叫法 | 本轮统一为「监督员」 | `git grep` 实测：`backend/subagent.py`、`collab_room.py`、`tools.py`、`main.py`、`frontend/sandbox.js` 中「质量监督员 / 计划监督员 / 审核员」= **0 处** |

> 注：本节「test_precise 15/15」「verify_mem ok=True」是 **01:06 时点**的实测；01:44:56 自迭代改写长期记忆后，01:47+ 复跑为 **14/15**、`verify_mem` ok=False（残留 1 条 `c38b1d709715be33`）→ 见 **§8.4.3**。

---

## 2. 本轮 8 条新机制的落地位置

> 需求编号对应用户本轮 8 条原话（spec_mech_v3.md §1 的 R1–R8）；AC 编号对应同文件 §3 的 AC-01–AC-22。

| # | 机制（用户要求） | 需求 / AC | 代码落点（文件:行） | 行为（实际怎么工作） |
|---|---|---|---|---|
| 1 | **监督员统一岗位**（不再分「质量类 / 计划类」监督员） | R3 / AC-08、AC-10 | `backend/subagent.py`：`_REVIEW_SYS` L283、`_PS_REVIEW_SYS` L302、`_mid_check` L2243、`_group_review` L3015、`_review_once` L3116 均改名/改 role 为「监督员」；`collab_room.py` `is_auto_reviewer` L1120 认「监督员」前缀；`tools.py` `_SPAWN_SCHEMA` 描述 L3633-3669；`main.py` 系统提示 L8295/L8313；`frontend/sandbox.js` L2319/L3350 判 `role === "监督员"`；`sandbox_ledger.py` L220 注释 | 名册 / 在岗名单 / 员工卡 / 协作室 / 汇总统一叫「监督员」，`role="监督员"`；同一个岗位既查计划（开工前）、又查过程（巡检）、又查质量（审全部交付物） |
| 2 | **把关编制自主，不 1:1**（数量由主智能体计算规划决定） | R1 / AC-01、AC-02、AC-04 | `backend/subagent.py`：原 `_rv_groups` / `_qc_groups` 两套公式合为 `_staff_groups(kind, want)` L2023-2063；编制红线 `_cap = max(1, (n+1)//2)`（n≥2 时最多 ⌈n/2⌉ 名，绝不 1:1）；`review.supervisors` / `review.qc` 可覆盖（L2059-2063、L2087-2094）；方案文案写「**主智能体定编 N 名**」（L2122 / L2128 / L2172）；`tools.py` `_SPAWN_SCHEMA.review` 增 `supervisors` / `qc` 字段（L3726-3727） | 默认按工作量算 1~3 组（n≤2 时 1 组，n≥2 上限 ⌈n/2⌉）；主智能体在 spawn 时传 `review.supervisors / review.qc` 直接定编（整数或 "auto"）；定编同时写入模块级 `_STAFF_CFG`（下一次 spawn 的默认编制） |
| 3 | **计划环节监督**（开工前先审计划，防乱来） | R3 / AC-09 | `backend/subagent.py`：`_plan_check()` L1865-1923；调用点 L1999（在 `_auto_meeting()` L2003 之前）；收件箱 `inboxes` 提前初始化 L1861-1863 | 主智能体排好分工后，监督员先审「任务 / 交付物 / 共同约束 / 依赖 / 谁交谁」（漏项、分工矛盾、重复劳动、交付物不可验收、越权跑偏）→ 有意见则写协作室 **「📋 计划提醒（开工前）」** 并把提醒压进对应员工的收件箱（员工开工第一步就能看到）；没毛病记「📋 计划审过」；不阻塞开工（主智能体可据提醒 `revise_subagent`） |
| 4 | **负载告警通道**（忙不过来要主动反映，告警不丢） | R4 / AC-11、AC-12、AC-13 | `backend/subagent.py`：模块级 `_LOADS` / `_ALERTS` / `_STAFF_LOCK`（L69-77）；`_alert()` L2203；`_load_touch()` L2219；`_mid_check` 每步记账 L2244；`_qc_check` 记账 L2308；监督员 / 质检员 JSON 新增 `raise` / `load_high` 上报（L2260-2264、L2344-2348）；`patrol_subagents` 可读（L691）；`adjust_staff` 处理（L761） | 监督员 / 质检员每被调用一次 `_LOADS[name].calls += 1`；**调用 ≥ 10 次且未告警过** → 自动往协作室发「⚠ ⚖ 负载告警：…忙不过来了」并触发 `_coord` 提示主智能体；监督员 / 质检员自己输出 JSON 带 `load_high: true` / `raise: "…"` 也走同一通道；告警进 `_ALERTS`（未处理前一直保留，最多 50 条），`patrol_subagents` 可见、`resolve=true` 或 `adjust_staff` 置为已处理 |
| 5 | **主智能体巡视 `patrol_subagents`** | R5 / AC-14、AC-15、AC-16 | `backend/subagent.py`：`patrol_subagents()` L691-757；`_STAFF` / `_BOARD` 登记 L2087-2094；`backend/tools.py`：`_PATROL_SCHEMA` L3864、挂载 L1805、dispatch L4013-4015；子智能体禁用名单 `_BLOCKED` L47-48；`main.py` 系统提示 L8313、协同关提示 L8323 | 一次返回：在岗全员（含监督员 / 质检员）+ 进度板状态汇总 + 把关负载（调用次数 / 盯几份）+ 本轮编制 + 未处理告警 + 进行中的会（id / 议题 / 第几轮 / 参会人）+ 下一步建议（`adjust_staff` / `meeting_id` 加入）；`resolve=true` 把未处理告警标为已处理 |
| 6 | **增派 / 重定编 `adjust_staff`** | R1、R4 / AC-03、AC-13 | `backend/subagent.py`：`adjust_staff()` L761-832；`_STAFF_CFG` L77；`backend/tools.py`：`_ADJUST_STAFF_SCHEMA` L3885、挂载 L1806、dispatch L4016-4018；`_BLOCKED` L47-48 | 参数 `supervisors` / `qc`（重定编）、`add_supervisors` / `add_qc`（增派几名）；定编写入 `_STAFF_CFG`（下一批 spawn 的默认编制）；增派的人以「监督员·增派N / 质检员·增派N」登记进名册 + 在岗名单 + 员工卡（`idle` 待机）；写协作室 `kind=plan`「调度：…」并把未处理告警置为已处理 |
| 7 | **会议：多轮 + 多会并行 + 会间互通 + 主智能体加入进行中的会** | R6、R7、R8 / AC-19、AC-20、AC-21、AC-22 | `backend/collab_room.py`：会议注册表 `_MEETINGS` + `_MEET_SEQ` + 锁（L1834-1836）；`meeting_start(..., max_rounds=1~6)` L1839（id = `mt<ms>-<序号>`）；`meeting_say(..., round=)` L1863（写 `meta.round`）；`meeting_end` 置 `closed` L1881；`meeting_list(open_only)` L1893；`meeting_join(mid, who)` L1904；`meeting_history(mid)` L1914；`meeting_forward(from_mid, to_mid, text)` L1933。`backend/subagent.py`：`main_meet` L835-991 — `rounds` 循环（每轮带上一轮历史 `hist_all`，最高 4 轮，L945-969）、`meeting_id` 加入进行中的会（L880-892、L903-917）、`forward_to` 会后转给另一场会（L971-978）、`conclusion` 当场收尾（L980-985）。`backend/tools.py`：`_MEET_SUB_SCHEMA` 增 `rounds / meeting_id / forward_to / conclusion`（L3772-3777） | 每场会有唯一 `meeting_id`、`state`（open/closed）、`round / max_rounds`；多场会靠 `meeting_id` 隔离、互不串台；`meeting_forward` 往目标会写入「【来自会议 <id>】…」（`meta.from_meeting`），`meeting_history` 可读；主智能体先 `patrol_subagents` 看进行中的会 → 传 `meeting_id` 加入（`meeting_join`，发言带 `round`）→ 可给 `conclusion` 收尾（⚠ 加入分支有 P1-2，见 §5 L1） |
| 8 | **主智能体 + 质检员 联合终检** | R2 / AC-05、AC-06、AC-07 | `backend/subagent.py`：`_qc_final` 内 L2519-2548（质检员给出终检结论后调用 `_ask_main_json` L1667）；`_ask_main_json` 定义 L1667 | 质检员终检结论出来后，主智能体独立再看一眼（`{"agree": bool, "note": "...", "action": "pass/redo"}`）：一致 → 协作室 **「🤝 联合终检：我同意质检员的结论」**；不同意 → **「🤝 联合终检：我不同意 —— … → 交质检员复核 / 返工」**，并把 `out["pass"]=False` + 追加一条 issue（维度「主智能体复核」）触发返工；主智能体调用失败时按同意兜底（不阻断） |

---

## 3. 改动文件清单（文件 / 改动 / 对应需求）

| 文件 | 改动（本轮） | 对应需求 |
|---|---|---|
| `backend/subagent.py` | ① 新增 `patrol_subagents`（L691）、`adjust_staff`（L761）、模块级 `_STAFF / _LOADS / _ALERTS / _BOARD / _STAFF_CFG / _STAFF_LOCK`（L69-77）；② `main_meet` 支持 `rounds / meeting_id / forward_to / conclusion`（L835-991）；③ `_plan_check()` 计划环节监督（L1865-1923，调用 L1999）；④ `_staff_groups()` 合并两套分组公式 + 不 1:1 红线 + `review.supervisors/qc`（L2023-2063），`_STAFF` 登记（L2087-2094），派活/方案文案「主智能体定编 N 名」（L2122/2128/2172）；⑤ `_alert()` / `_load_touch()` 负载表与告警（L2203/2219），阈值 ≥10 次自动告警、JSON `raise/load_high` 上报（L2260-2264、L2344-2348）；⑥ 联合终检（L2519-2548）；⑦ 全文件岗位名统一「监督员」（role `审核员`→`监督员`）；⑧ `_BLOCKED` 增 `patrol_subagents`、`adjust_staff`（L47-48） | R1–R8（AC-01~AC-22 中除 §5 遗留外的各项） |
| `backend/collab_room.py` | 会议底座：`_MEETINGS` 注册表 + 序号锁（L1834-1836）；`meeting_start` 增 `max_rounds` + 唯一 id（L1839）；`meeting_say` 增 `round`（L1863）；`meeting_end` 置 closed（L1881）；新增 `meeting_list`（L1893）、`meeting_join`（L1904）、`meeting_history`（L1914）、`meeting_forward`（L1933）；`is_auto_reviewer` 认「监督员」（L1120） | R3 / AC-08；R6–R8 / AC-19~AC-22 |
| `backend/tools.py` | `make_schemas` 协同闸内挂 `_PATROL_SCHEMA` / `_ADJUST_STAFF_SCHEMA`（L1805-1806）；新增两个 schema（L3864 / L3885）；dispatch 两条分支（L4013-4018）；`_SPAWN_SCHEMA.review` 增 `supervisors` / `qc`（L3726-3727）；`_MEET_SUB_SCHEMA` 增 `rounds / meeting_id / forward_to / conclusion`（L3772-3777）；工具描述改「监督员」「主智能体定编」「不 1:1」 | R1 / AC-02、AC-03；R5 / AC-14；R6–R8 / AC-19、AC-22 |
| `backend/main.py` | 系统提示新增「★ 巡视 + 调度（用户 2026-12-22 要求）」整段（L8313：统一岗位 / 不 1:1 / 自主定编 / 告警响应 / 多轮·多会·互通·加入会议）；协同关提示补 `patrol_subagents / adjust_staff` 同样禁止（L8323）；「质量监督员」→「监督员」（L8295） | R1、R3、R4、R5、R6、R7、R8（提示词层） |
| `backend/memory.py` | `_index_touch()` 内新增：记忆写入后同步 `deepread.mem_vec`（`mem_items` → `embed_texts` → `ragstore.mem_replace`；失败只记 debug）（L270-282） | 补漏：上一轮 `test_precise` 场景 12（mem_vec 残留）的根因；⚠ 此函数带出 P1-1（见 §5 L1） |
| `backend/sandbox_ledger.py` | 注释「质量监督员」→「监督员」（L220） | R3 / AC-08（命名一致） |
| `frontend/sandbox.js` | `isRv` 改判 `role === "监督员"`（L2319）、`_subStt` 同（L3350）；注释岗位名统一（L2732、L3355） | R3 / AC-08 |
| `backend/_feature_tests/`（**12 个文件**） | 断言同步：`质量监督员`→`监督员`、role `审核员`→`监督员`、方案文案「按工作量派 N 名」→「主智能体定编 N 名」、`监督员·N组` 前缀：`live_coop_20261220.py`、`test_auto_derived_active_20261220.py`、`test_branch_upload_dispatch_20261225.py`、`test_collab_room_20261221.py`、`test_collab_room_v2_20261221.py`、`test_complex_roster_20261221.py`、`test_room_stream_20261222.py`、`test_subagent_20261220.py`、`test_subagent_coop_20261220.py`、`test_supervise_meet_20261224.py`、`test_team_ssot_20261220.py`、`test_team_unified_live_20261221.py` | R1 / AC-01、AC-04、AC-08；回归同步 |
| `coop_v3/test_precise_result.md` | 更新为 15/15 结果表（mem_vec 重建后重跑写回） | 补漏复验记录 |
| `coop_v3/spec_mech_v3.md`（新增） | 需求规格 v3：R1–R8、现状基线、AC-01–AC-22、差距总表、改造清单（机制规格员产出） | 需求依据 |
| `coop_v3/test_mech_v3.py`（新增） | 8 条机制的 mock 验证（t1–t7，覆盖 T1–T8） | 验证依据 |
| `coop_v3/regress_check_20261222.md`（新增） | 上一轮回归验证员只读检查报告（7 PASS / 0 FAIL + 1 项存量漂移缺口） | 上一轮停点依据 |
| `coop_v3/mech_v3_report.md`（新增，本文件） | 本轮改动记录 | 交付物 |

---

## 4. 验证结果表

### 4.1 核心验证（文档员亲跑，命令均在 `D:\local-multimodal-src` 下）

| 验证项 | 命令 | 实测结果 | 耗时 | 备注 |
|---|---|---|---|---|
| 机制验收 | `python coop_v3\test_mech_v3.py` | **rc=0；通过 7 / 7**（t1–t7 全 PASS） | 9.1s（01:05 首跑）｜**6.2s（01:25 修订前重跑仍 7/7）** | 覆盖：t1 不 1:1（3 个重任务 → 监督员 ≤2 组、无「监督员·3组」）｜t2 主智能体定编（`supervisors=2,qc=2` → 文案「主智能体定编 2 名」）｜t3 计划环节监督（「📋 计划提醒」）｜t4 联合终检（「🤝 联合终检」）｜t5 `main_meet` 多轮（`rounds=2` → 发言 `round` ∈ {1,2}）｜t6 加入进行中的会（`meeting_id`）+ `forward_to` 转达（B 会 history 含「来自会议」）｜t7 `patrol_subagents`（看告警 / resolve）+ `adjust_staff`（增派） |
| 知识库精准验收 | `python coop_v3\test_precise.py` | **rc=0；通过 15 / 15** | 19.6s | 场景 12 已由 FAIL→PASS；结果表写回 `coop_v3/test_precise_result.md` |
| 独立复验（复核员脚本） | `python coop_v3\review_precise_recheck.py` | **rc=0；7 / 7 PASS**（R1a R1b R1c R2 R4 R56 PURE） | 15.8s | 沙箱 `MM_DATA_DIR=tmp`，未动线上库 |
| 记忆一致性 | `deepread.verify_mem(sample=4)` | **ok=True**；n=127；向量库 127 条；缺向量 0；dims=[512]；文本↔sha1 一一对应 | — | 上一轮遗漏已闭环 |
| 知识库一致性 | `deepread.verify_kb(sample=8)` | **ok=True**；n=6；14/14 项检查 | — | 未被本轮改动影响 |

> 复核员 01:21 终评时也复跑了这几条，结果一致：`test_mech_v3` 7/7 PASS、`test_precise` 15/15（18.4s）、`review_precise_recheck` 7/7（18.1s）、11 个 feature tests 全 RC=0、grep 残留 0、py_compile 6 个 .py 全 OK。
>
> ⚠ **时点说明**：上表是 **01:05–01:25** 时点的实测。**01:44:56** 自迭代维护改写了 `data/memory/long_term.json`（长期记忆 key 变、`mem_vec` 未重建）之后，**01:47+ 复跑 `test_precise` = 14/15**（场景 12 复红）、`verify_mem(sample=4)` = **ok=False**（残留 1 条 `c38b1d709715be33`）→ 详见 **§8.4.3**（结论以 14/15 为准）。

### 4.2 既有 feature tests 回归（11 个自动用例，文档员 01:06–01:08 亲跑，全部 rc=0）

| 文件 | 结果 | 耗时 |
|---|---|---|
| `test_auto_derived_active_20261220.py` | 通过 10 / 失败 0 | 3.0s |
| `test_branch_upload_dispatch_20261225.py` | 通过 5 / 失败 0 | 2.4s |
| `test_collab_room_20261221.py` | 通过 4 / 失败 0 | 2.9s |
| `test_collab_room_v2_20261221.py` | 通过 6 / 失败 0 | 2.6s |
| `test_complex_roster_20261221.py` | 通过 21 / 失败 0 | 2.9s |
| `test_room_stream_20261222.py` | 通过 3 / 失败 0 | 4.9s |
| `test_subagent_20261220.py` | 7 / 7 passed | 4.2s |
| `test_subagent_coop_20261220.py` | 7 / 7 passed | 5.7s |
| `test_supervise_meet_20261224.py` | 通过 4 / 失败 0 | 6.7s |
| `test_team_ssot_20261220.py` | 通过 15 / 失败 0 | 0.2s |
| `test_team_unified_live_20261221.py` | 通过 19 / 失败 0 | 0.3s |

> `live_coop_20261220.py` 是**手工真联网演练**（约 6 分钟，文件头写明 `regress: skip`，被 `is_feature_assert_file()` 按 `live_` 前缀排除），**不在自动回归项内**；文档员试跑 100s 超时属预期，不计 FAIL。本轮对它只做了 1 行断言同步。

### 4.3 静态检查

| 检查 | 结果 |
|---|---|
| `git grep -F "质量监督员"`（5 个核心文件） | 0 处 |
| `git grep -F "计划监督员"`（5 个核心文件） | 0 处 |
| `git grep -F "审核员"`（5 个核心文件） | 0 处 |
| 全仓 `backend/ frontend/` 搜「质量监督员」 | 仅历史产物 `backend/_feature_tests/live_coop_out.txt` 2 行旧字样（非代码，见 §5 L9） |
| `git diff --stat`（本轮核心 7 个文件） | `subagent.py` 591 行改动、`collab_room.py` 116、`tools.py` 91、`main.py` 7、`memory.py` 13、`sandbox_ledger.py` 2、`frontend/sandbox.js` 8；另 12 个 `_feature_tests` 同步 |

### 4.4 复核员终评（独立复核，01:21，只读、未改任何代码）**—— 历史记录：01:38 已修，见 §8**

**结论：验收不通过｜P1 共 3 条**（复核员 01:21:45 终评，room.jsonl 消息 115685；开会发言 115659）

复核员独立探针（真跑，12 行摘要）里 **❌ 的 5 项**：

| 探针 | 结果 | 对应缺陷 |
|---|---|---|
| 探针 `_speak` rounds=2 | ✅ 第 2 轮 prompt 含「上一轮大家说的」（上轮 P1 已修） | — |
| 探针 `main_meet` 传 `meeting_id` | ❌ prompt 没有历史；新发言 `round=1`（原会 round=2，轮次倒退） | **P1-2** |
| 探针 embed→None 时 `mem_replace`（SQLite 副本） | ❌ mem_vec 127 → 0 | **P1-1** |
| 探针 新进程 `post()`（room.jsonl 副本） | ❌ `posted id: 0`、消息未写入 | **P1-3** |
| 探针 `recent(300)` 读真实 room.jsonl | ❌ 末条 id=114321，文件 max=115614（少约 1293 条） | **P1-3** |
| 探针 `live_add(["监督员"])` | ❌ team_names 多出「监督员」幽灵成员 | P2 |

> 复核员另列 P2 若干（例：`_MEETINGS` 纯内存无上限、`meeting_history` 走 `recent(limit=1000)` 全量扫描 36MB room.jsonl、`_qc_final` 返回 None 被当通过 fail-open、`_plan_check` 同步调 LLM 阻塞开工等），详见 room.jsonl 消息 115685 及之前的复核员记录。

---

## 5. 遗留清单（还没做的）

### L1（顶项）｜复核员终评：**验收不通过 —— P1 共 3 条**（01:21 历史记录 → **01:38 已修，逐条修复与回归见 §8**）

> 来源：复核员终评（2026-12-22 01:21，只读复核）。**本文档员 01:25 按文件原样核对：3 条 P1 的代码位置仍在、均为未修**（01:25 时点；**01:38 已修 → §8**）（`memory.py:273-282`、`subagent.py:886-891 / 945-952 / 907`、`collab_room.py:94-119 / 308-326`）。质检员引用的行号 `subagent.py:911-922`、`subagent.py:880-891`、`memory.py:273-282` 即下述 P1-2 / P1-1 的同一段代码。

| 编号 | 位置（文件:行） | 缺陷（是什么、怎么坏的） | 复核员实测 | 改法 |
|---|---|---|---|---|
| **P1-1** | `backend/memory.py:273-282`（`_index_touch`）；关联 `backend/ragstore.py` 的 `mem_replace` | embed 不可用时 `ragchunk.embed_texts` 返回 `None` → `ragstore.mem_replace(items, None)` **先 `DELETE FROM mem_vec`**，再因 `mat is None` 一条也不插 → 记忆向量被全清（根因：`mem_replace` 见 `mat is None` 照样先清表） | 副本 DB：**mem_vec 127 → 0** | ① `_vecs is None` 时直接 `return`（不调 `mem_replace`）；② 同时让 `ragstore.mem_replace` 在 `mat is None` 时**不清表**（早返回 / 保留旧向量） |
| **P1-2** | `backend/subagent.py:886-891 + 945-952 + 907`（`main_meet` 加入进行中的会；含质检员指的 880-891、911-922 同一段） | `mid_in` 分支不读 `_cr.meeting_history(mid_in)`，`hist_all = []` 始终为空 → 加入后 prompt 没历史；轮次仍 `for _rd in range(1, rounds + 1)` 从 1 起、主持人消息硬编码 `round=1`（L907）→ 原会 round=2 时新发言写成 round=1，**轮次倒退** | 探针：prompt 无历史；新发言 `round=1`（原会 `meta.round=2`） | 加入时把 `meeting_history(mid_in)` 填入 `hist_all`；起始轮取 `_m["round"]`（主持人首条发言也用该轮号），后续轮次从当前轮续，不退回 1 |
| **P1-3** | `backend/collab_room.py:94-119`（`_next_id_locked`，`open(p, "r", encoding="utf-8")` 在 L104）与 `308-326`（`recent`，L315 同） | 真实 `room.jsonl`（36MB）在 byte 36315365 处有一行 **0xb1 / GBK 残片半行**（约 01:07:46 并发写留下，前一行 id=114318）→ 新进程 `_next_id_locked` 逐行读时抛 `UnicodeDecodeError`，被 `post()` 吞掉 → `posted id: 0`、消息没写进群（重启后协作室写不进：本轮 meeting / patrol 告警 / meeting_end 全发不出去）；`recent(300)` 也在坏行处中断 → 末条 id=114321，文件 max id=115614，**最新约 1293 条读不到**（前端看不到最新消息） | 探针：新进程 `post()` → `posted id: 0 / exists: False`；`recent(300)` → 末条 id=114321 vs 文件 max 115614 | 两处 `open(p, "r", encoding="utf-8")` 改 `errors="ignore"`（或 `"rb"` + `decode("utf-8", "ignore")`）并逐行 `try` 包住；另做一次性清洗：把那一行残片从 room.jsonl 去掉（重写该文件） |
| **P1 汇总** | 3 条 P1 → 复核员终评 **验收：不通过** | 前 6 项自动验证（`test_mech_v3` / `test_precise` / `review_precise_recheck` / 11 个 feature tests / grep / py_compile）**全过**，不通过的只是上述 3 条 P1 探针 | — | 修完上述 3 条 → 由复核员复跑 3 个探针 + 全量回归，转「通过」 |

> 复核员另列 P2（非阻塞、建议排期）：`live_add(["监督员"])` 会让 team_names 多出幽灵成员；`_qc_final` 返回 None 被当通过（fail-open，对应下方 L7）；`_plan_check` 同步调 LLM 阻塞开工（L1999）；`_MEETINGS` 纯内存无上限（L8）；`meeting_history` 走 `recent(limit=1000)` 全量扫描 36MB room.jsonl（L1914-1930）；`adjust_staff` 允许 `supervisors=0` 与 `_staff_groups` 的 `max(1,…)` 回执不一致；增派不进本轮分组（L5）；联合终检 `_jt.get("agree", True)` 失败被记「主智能体同意」；巡检 JSON 解析失败写成「巡检通过：没发现问题」等。详见 room.jsonl 消息 115685 及之前的复核员记录。

### 其余遗留（L2–L9，非 P1）

| 编号 | 遗留 | 影响 | 现状 / 证据 | 建议 |
|---|---|---|---|---|
| L2 | 子智能体内部 `_meet`（同伴会）与 `_auto_meeting`（开工会议）仍是**单轮** | R8 / AC-22 部分 | 只有主智能体侧 `main_meet` 支持 `rounds`（subagent.py L947）；`_meet`（L1571）与 `_auto_meeting`（L1925）没有轮循环、不写 `meta.round` | 把 `_meet` / `_auto_meeting` 接上 `meeting_start(max_rounds=…)` + 轮循环（可复用 `main_meet` 的写法） |
| L3 | **前端会议卡未渲染 round**；负载告警无专属样式 | AC-22、AC-12 展示 | `frontend/sandbox.js` L3140-3153 只拼 `topic / participants / sender / text`，不读 `meta.round / max_rounds`；`kico` 图标表（L3112）没有 `alert` | 会议卡按 `round` 分轮显示（或每行前加「第N轮」）；`kico` 补 `alert: "⚠ "` 等 |
| L4 | 巡视是「主智能体主动调 `patrol_subagents`」，**不是自动定时**；`spawn_subagents` 仍同步执行到全部结束才返回 | R5 / AC-15 部分 | `patrol_subagents`（L691）为普通工具；`subagent.run` 同步路径未改 | 可加「每 N 轮 / 收到告警时自动把巡视摘要附到主智能体下一轮」或异步 spawn + `collect` |
| L5 | `adjust_staff` 增派的人**本轮不接管**已在跑的分组 | R1 / AC-03 部分 | `adjust_staff`（L761-832）只登记名册/在岗/员工卡（idle）+ 写 `_STAFF_CFG`；已在跑的 `_RVG / _QCG` 与映射 `_RV_NAME / _QC_NAME` 不回绑 | 若要「即时重分组」，需让 `_rv_of / _qc_of` 支持运行期把新组员纳入轮转 |
| L6 | 负载过高是「协作室 ⚠ 告警 + 协调提示」，**不会自动开会**；`_tell_main` 仍是一次性文本回复（不能调工具执行） | R4 / AC-12、R6 / AC-18 | `_alert`（L2203）只 post `kind=alert` + `_coord`；`_tell_main`（L1523）沿用旧实现 | AC-12 可在 `_alert` 里对超载者自动 `meeting_start`；AC-18 需把回复升级为 JSON 决策或投待办队列 |
| L7 | 终检没跑成仍放行（fail-open，复核员亦标 P2） | R2 / AC-07 | `subagent.py:3273`：`if _qcf is None or _qcf.get("pass"): break` 未改；L2481 `data.get("pass", True)` 缺省 True | 改成 `_qcf is None` 时标「终检未完成」交主智能体决定，不得当通过；缺省改 False |
| L8 | 会议注册表 `_MEETINGS` **只在内存**，不落盘（复核员亦标 P2） | R7 / AC-20 持久化部分 | `collab_room.py` L1834 为内存 dict；重启后 `meeting_list / meeting_join` 看不到旧会（历史发言仍在 `room.jsonl`，`meeting_history` 可读） | 把 `_MEETINGS` 写进 `data/sandbox/meetings.json`（启动加载）+ 淘汰上限 |
| L9 | 历史产物 `backend/_feature_tests/live_coop_out.txt` 仍含「质量监督员」旧字样 | 搜索 checkout 时误报 | 2 行（L34、L45），是旧一轮手工演练输出文本，不是代码 | 下次跑 `live_coop` 前删掉该文件即可 |

---

## 6. 复跑命令（质检员 / 主智能体复验用）

```bat
cd /d D:\local-multimodal-src
python coop_v3\test_mech_v3.py               :: 期望：通过 7 / 7
python coop_v3\test_precise.py               :: 期望：通过 15 / 15
python coop_v3\review_precise_recheck.py     :: 期望：7 / 7 PASS，退出码 0
:: 单跑 feature tests（本轮同步过的 11 个自动用例，示例）
python backend\_feature_tests\test_supervise_meet_20261224.py   :: 通过 4 / 失败 0
python backend\_feature_tests\test_subagent_coop_20261220.py    :: RESULT 7/7 passed
```

> 不建议把 `backend\_feature_tests\live_coop_20261220.py` 当回归跑：它真联网、约 6 分钟，且文件头已标 `regress: skip`。
>
> 复核员 P1 探针（复验 P1 是否修好，改后可复跑）：
> ① `embed→None` 时调 `ragstore.mem_replace(items, None)`（SQLite 副本）→ mem_vec 应仍为 127（不得 0）；
> ② `main_meet(meeting_id=<进行中的会>)` → prompt 应带原会历史，新发言 `round` 应 ≥ 原会 `round`（不得为 1）；
> ③ 新进程 `post()` 写 `room.jsonl` 副本 → 应返回非 0 id 且确实落盘；`recent(300)` 读真实 room.jsonl → 末条 id 应接近文件 max id。

---

## 7. 一句话结论

**当前状态：已修复、待复验**（「待复验」＝**待主智能体最终确认**）—— 复验员（独立复验工程师）**2026-12-22 01:45:23 / 01:51:16** 已出复验结论（出处：协作室消息 **id 116752 / 117455**）：**P1-1 PASS｜P1-2 PASS｜P1-3 PASS｜P2 PASS**；回归 `test_mech_v3` 7/7、`test_precise` 15/15（01:45 时点）、`review_precise_recheck` 7/7、11 个 feature tests 全过。**01:47 后复验员重跑 `test_precise` = 14/15**（场景 12 `verify_mem` 复红，长期记忆 key 变更后 `mem_vec` 未重建 → §8.4，结论以 14/15 为准）。复核员 01:21 终评「验收不通过｜P1 共 3 条」是历史记录；主智能体 01:38 已修完 3 条 P1 + 1 条 P2，逐条修复与回归见 §8。

- **已做到**：上一轮唯一遗漏（mem_vec 残留 1 条 / test_precise 14→15）已补完并复验通过；本轮 8 条新机制（监督员统一岗位、把关编制自主不 1:1、计划环节监督、负载告警通道、巡视 patrol_subagents、增派 adjust_staff、会议多轮+多会并行+会间互通+加入、主智能体+质检员联合终检）均已落到代码；`test_mech_v3` **7/7**（文档员 01:40 修复后重跑、01:53 复跑仍 7/7）、`test_precise` 15/15（01:45 复验时点；01:47 后复跑 **14/15**，场景 12 数据漂移 → §8.4）、`review_precise_recheck` 7/7、11 个 feature tests 全过（以上 4 项复验员 01:45 也各跑了一遍，同样全过）；`verify_kb` ok=True；`verify_mem` 01:52 只读复核 **ok=False**（残留 1 条 `c38b1d709715be33` → §8.4）。
- **01:21 没通过的 3 条 P1（01:38 已全部修掉 → §8）**：
  - **P1-1** `backend/memory.py` `_index_touch()`（L273-288）：`_vecs is None` 时**直接 return**（L281-283），不再把 `None` 递给 `mem_replace` → mem_vec 不再被清空（修前实测 127→0）。
  - **P1-2** `backend/subagent.py` `main_meet`（L886-907 / L921 / L959 / L961）：传 `meeting_id` 加入进行中的会时先读 `meeting_history` 填 `hist_all`，起始轮取原会 `round`（`round>1` 时 +1），主持人发言也用该轮 → prompt 带原会历史、轮次不再倒退。
  - **P1-3** `backend/collab_room.py`：所有读 room.jsonl 的 `open(...)` 加 `errors="ignore"`（7 处，含 `_next_id_locked` L104 与 `recent` L315），并已一次性清洗 `data/sandbox/room.jsonl` 的 1 行坏行（保留 115342 行，备份 `room.jsonl.bak-20261222-012625`；截至本文坏行 0）→ 新进程 `post()` 不再 `posted id: 0`，`recent()` 不再截断。
- **P2 顺带修掉**：`_plan_check`（L1879-1939）去掉 `live_add(["监督员"])`，改 `collab_room.post` 直接写（L1916 / L1935）→ 不再多出「监督员」幽灵成员（复验员 01:51 核对：函数体内 `live_add` **代码 0 处**，仅 L1883 一行注释）。
- **下一步**：复验员复跑已于 01:45 / 01:51 完成（4 条全 PASS，§8.4）→ 只差**主智能体最终确认** + 处置场景 12 的数据漂移（§8.4）；其余 L2–L9 与复核员其余 P2 为非阻塞遗留，可单独排期。

---

## 8. P1/P2 修复记录（2026-12-22）

> **谁改的**：主智能体（01:38 修复，共动 `backend/` 3 个文件 4 处）。**本文档员只读核对、未改任何 `backend/` 代码**；下表「修复后现址」的行号是文档员 01:40 按文件原样读出来的。
> **修的是**：复核员 01:21 终评的 **3 条 P1（P1-1 / P1-2 / P1-3）+ 1 条 P2**（复核员原话见 §4.4 / §5 L1，那两处保留为 01:21 的历史记录）。

### 8.1 逐条修复（P1-1 / P1-2 / P1-3 / P2）

| 编号 | 文件:行（修复后现址） | 修前缺陷 | 修法（实际改了什么） | 文档员只读核对（01:40） |
|---|---|---|---|---|
| **P1-1** | `backend/memory.py` `_index_touch()` **L273-288**（关键判断 **L278-283**）；关联 `backend/ragstore.py` `mem_replace` L445-466 | embed 后端不可用时 `ragchunk.embed_texts()` 返回 `None` → 仍调 `ragstore.mem_replace(items, None)`；而 `mem_replace`（ragstore.py:450）**先 `DELETE FROM mem_vec`**、再由 `if mat is not None`（L453）判定一条也不插 → 127 条记忆向量被全清（复核员副本 DB 实测 **127 → 0**） | `_vecs is None` 时**直接 `return`**（L281-283，只记一条 debug：`memory 同步 mem_vec 跳过：向量后端不可用`），不再把 `None` 递给 `mem_replace` → mem_vec 保留旧数据；`ragstore.mem_replace` 本身未改（L453 仍只在 `mat is not None and len(items)` 时插入） | ✅ 已修：L277 `_vecs = ragchunk.embed_texts(...)` → L281 `if _vecs is None: … return` → L284 才 `ragstore.mem_replace(...)`；L279 注释写明「mem_replace(items, None) 会先 DELETE 再一条不插 → 把 mem_vec 全清空」 |
| **P1-2** | `backend/subagent.py` `main_meet`：**L886-907**（加入分支）、**L921**（主持人发言）、**L959 / L961**（`hist_all` 与轮循环） | 传 `meeting_id` 加入进行中的会时：① 不读 `meeting_history` → `hist_all` 恒为空，员工 prompt 没原会历史；② 轮次 `for _rd in range(1, rounds+1)` 从第 1 轮起；③ 主持人首条发言硬编码 `round=1` → 原会已在第 2 轮时**轮次倒退** | ① `meeting_join` 成功后读 `meeting_history(mid_in, limit=20)` 填入 `_hist0`（L894-896），`hist_all = list(_hist0)`（L959）→ prompt 带原会历史；② 起始轮 `_rd0`：遍历 `meeting_list()` 找原会，取 `_rnow = max(1, round)`，**`_rnow > 1` 时 `_rd0 = _rnow + 1`、否则 1**（L897-903），轮循环 `range(_rd0, _rd0 + rounds)`（L961）；③ 主持人发言 `meeting_say(mid, "主智能体", "主持人", msg, round=_rd0)`（L921） | ✅ 已修：L886 `_rd0 = 1` / L887 `_hist0 = []` → L895-902 填历史与起始轮 → L921 / L959 / L961 全部按上述落地（L899 注释即本次修复说明） |
| **P1-3** | `backend/collab_room.py`：`_next_id_locked` **L104**、`recent` **L315**（另 L606 / L953 / L975 / L1082 / L1361 同改，**共 7 处**） | 真实 `room.jsonl`（36MB）里有一行 **GBK 残片（0xb1 半行）** → 新进程 `_next_id_locked` 逐行读抛 `UnicodeDecodeError` 被 `post()` 吞掉 → **`posted id: 0`**、消息写不进（重启后协作室全哑）；`recent()` 也在坏行中断 → 末条 id 114321 vs 文件 max 115614，**最新约 1293 条读不到** | 所有读 room.jsonl 的 `open(p, "r", encoding="utf-8")` 改 **`errors="ignore"`**（L104 / L315 及同类 5 处）；并**一次性清洗** `data/sandbox/room.jsonl` 的 1 行坏行 —— **保留 115342 行**，清洗前备份 `data/sandbox/room.jsonl.bak-20261222-012625`（36.8MB） | ✅ 已修：`errors="ignore"` 实测 7 处（L104、L315、L606、L953、L975、L1082、L1361）；`room.jsonl` 现 **115576 行、UTF-8 坏行 0**（清洗后又正常追加了 234 条）；备份文件在位 |
| **P2** | `backend/subagent.py` `_plan_check()` **L1879-1939** | 计划环节监督用 `live_add(["监督员"])` 把「监督员」记进「正在跑」→ 多监督员分组时 `"监督员"` 不是名册里的真名，被当**幽灵成员**塞进 team / team_names | 去掉 `live_add(["监督员"])`，改为 `collab_room.post(...)` 直接写协作室：没毛病 → L1916「📋 计划审过…」；有意见 → L1935「📋 计划提醒（开工前）…」+ L1936 `_coord(...)` 提示主智能体 | ✅ 已修：`_plan_check`（L1879-1939）内 `live_add` **代码 0 处**（唯一命中是 L1883 的一行注释；复验员 01:51 的 `findstr` 核对：命中 1＝注释 1、代码行 0）；全文件 `live_add` 只剩定义 L135、调用日志 L145 与 3 处真实调用（L1404 / L2165 / L2425，参数都是真子智能体名）。复验员 01:51 补的精确落点：L1882 `_rvn = "监督员"`（仅署名、不进名册）、L1916「📋 计划审过…」、L1935「📋 计划提醒（开工前）…」、L1936 `_coord(...)` |

### 8.2 修复后的回归结果

| 回归项 | 命令 | 实测结果 | 谁跑的 |
|---|---|---|---|
| 机制验收（8 条机制） | `python coop_v3\test_mech_v3.py` | **rc=0；通过 7 / 7**（t1_no_one_to_one ✅ t2_spec_staff ✅ t3_plan_check ✅ t4_joint_final ✅ t5_meet_multiround ✅ t6_join_and_forward ✅ t7_patrol_and_staff ✅） | **文档员亲跑（01:40 修复后；01:53 复跑仍 rc=0、7 / 7、6.2s）**；复验员 01:45 同样 7 / 7 |
| 知识库精准验收 | `python coop_v3\test_precise.py` | **通过 15 / 15**（01:45 复验时点，17.9s）→ **通过 14 / 15**（01:47 之后复跑；唯一红项＝场景 12 `verify_mem` 残留 1 条，数据漂移、非 P1/P2 回归 → §8.4） | 主智能体（01:38）；复验员（01:45 的 15/15、01:47+ 的 14/15；结果表 `coop_v3/test_precise_result.md` 01:51:02 已重写为 14/15） |
| 独立复验（复核员脚本） | `python coop_v3\review_precise_recheck.py` | **7 / 7 全 PASS**（R1a R1b R1c R2 R4 R56 PURE） | 主智能体（01:38）；复验员 01:45 同样 7 / 7 |
| 既有 feature tests（11 个自动用例） | `backend\_feature_tests\` 11 个 | **11 / 11 全过** | 主智能体（01:38）；复验员 01:45 同样全过 |
| **复验员独立复验（P1-1 / P1-2 / P1-3 / P2 四条探针）** | 复验员只读探针（临时目录 / `MM_DATA_DIR` 沙箱，未改任何 `backend/` 代码） | **P1-1 PASS｜P1-2 PASS｜P1-3 PASS｜P2 PASS** | **复验员（01:45:23 首出；01:51:16 修订版；出处：协作室消息 id 116752 / 117455，原话见 §8.4）** |

> 说明：修复后的 3 条 P1 探针（§6 末尾 ①②③：`embed→None` 时 mem_vec 不得清空 / `main_meet(meeting_id=…)` 要带历史且 `round` ≥ 原会轮次 / 新进程 `post()` 要落盘且 `recent()` 末条 id 接近文件 max）+ P2 已由**复验员**（独立复验工程师，只读）01:45 / 01:51 实际复跑，**4 条全 PASS**（原话与出处见 §8.4）。
> **⚠ 不要只看 15/15**：01:47 之后 `test_precise` 实跑为 **14 / 15**（场景 12），文档以这次实测为准，原因与处置见 §8.4。

### 8.3 状态变更时间线

| 时点 | 验收状态 | 依据 |
|---|---|---|
| 01:21 | 验收不通过（P1 共 3 条） | 复核员终评（§4.4 / §5 L1，已保留为历史记录） |
| 01:25 | 验收不通过（文档员按质检员打回意见回填 L1 明细） | 上一版报告（§1–§7） |
| **01:38** | **已修复、待复验** | 主智能体修完 P1-1 / P1-2 / P1-3 + P2（§8.1）；回归 4 项全过（§8.2）；本文档员 01:40 重跑 `test_mech_v3.py` 7/7 |
| **01:44:56** | （数据变更，非代码） | 自迭代维护改写 `data/memory/long_term.json`（`updated_at` 变）→ 长期记忆 key 变，`mem_vec` 未重建 → 埋下场景 12 漂移 |
| **01:45:23** | **复验员复验：P1-1 / P1-2 / P1-3 / P2 全 PASS** | 复验员「复验结论」（协作室 **id 116752**）；同一次回归 `test_mech_v3` 7/7、`test_precise` 15/15、`review_precise_recheck` 7/7、feature tests 11/11 |
| **01:47→** | **观察项：场景 12 复红** | 复验员复跑 `test_precise` = 14/15（结果表 `coop_v3/test_precise_result.md` 01:51:02 重写为 14/15）；本文档员 01:52 只读 `verify_mem(sample=4)` 同样 ok=False、残留 `c38b1d709715be33` → §8.4 |
| **01:51:16** | **复验通过（修订版结论）** | 复验员修订「复验结论」（协作室 **id 117455**）：更正 P2 位置为 `_plan_check` L1879-1939（`live_add` 代码 0 处、L1883 注释 1 处），4 条仍全 PASS |
| **01:56** | 主智能体确认：结论以 **14/15** 为准；首页状态保持「已修复、待复验」＝待主智能体最终确认 | 主智能体回复（本文档员 01:55 上报后）：报告须如实写明场景 12 复红及根因（长期记忆 key 变更未重建 mem_vec） |
| 待定 | **通过**（只差主智能体最终确认 + 处置场景 12 漂移） | 4 条 P1/P2 已全 PASS；场景 12 可 `deepread.run_mem(force=True)` 重建恢复（§8.4） |

### 8.4 复验结论（复验员）与「场景 12 复红」说明 —— 附：复验时间 / 结论出处

**复验人**：复验员（独立复验工程师）｜**复验时间**：**2026-12-22 01:45:23**（首出结论）、**01:51:16**（修订版）｜**结论出处**：协作室消息 **id 116752**（01:45:23）、**id 117455**（01:51:16），`sender=复验员` / `role=独立复验工程师`（两处均为「🏆 重要产出 · 完成」卡片；协作室对单条正文有 1513 字截断，117455 之后半段只到「### 二、P1/P2 逐条判定」前两行）｜复验员**只读**、未改任何 `backend/` 代码，探针跑在临时目录 / `MM_DATA_DIR` 沙箱。

#### 8.4.1 逐条判定（复验员原话摘要）

| 项 | 判定 | 修复位置（复验员核对） | 探针实测（复验员原话） |
|---|---|---|---|
| **P1-1** embed 不可用不得调 mem_replace | **PASS** | `backend/memory.py:281-283`（`_vecs is None` → `return`） | `{"mem_vec_before":127,"mem_vec_after":127,"embed_calls":1,"mem_replace_calls":0}` |
| **P1-2** 加入已 2 轮的会：轮次不倒退、prompt 带历史 | **PASS** | `backend/subagent.py:886-903 / 921 / 959-961 / 981` | 探针 message **不含**「第2轮」：user 文本含「【上一轮大家说的】…[第2轮] 甲：第二轮发言内容A2…」；`new_say_rounds=[3,3], all_say_rounds=[1,1,2,2,3,3,3]` |
| **P1-3** 含坏字节的 room.jsonl 仍可写、可读 | **PASS** | `backend/collab_room.py:315`（`recent` errors=「ignore」）、`:104`（`_next_id_locked`）、`:79`（`_file_max_id`） | 先写有效行 1，再写 `b'\xff\xfe bad bytes line'` → `post_id=2, recent_n=2, recent_ids=[1,2]`（坏行被跳过） |
| **P2** `_plan_check` 不再 `live_add(["监督员"])` | **PASS** | `backend/subagent.py:1879-1939`：L1882 `_rvn = "监督员"`（仅署名，不进名册）／L1916「📋 计划审过…」／L1935「📋 计划提醒（开工前）…」／L1936 `_coord(...)`；`live_add` 命中 1＝**注释 1（L1883）、代码行 0** | 7 个 test 的 `ghost_names=[]`；t1 的 `live_add=[甲,乙,丙]、[监督员·1组,监督员·2组,质检员·1组,质检员·2组]`，`team_after=[主智能体,甲,乙,丙]`，无幽灵成员 |

#### 8.4.2 复验员同轮回归（01:45 结论里的「回归结果表」，退出码 0）

| 脚本 | 复验员结果 |
|---|---|
| `coop_v3/test_mech_v3.py` | **7 / 7 PASS**（t1 至 t7） |
| `coop_v3/test_precise.py` | **15 / 15 PASS**（17.9s）—— ⚠ 该 15/15 是 **01:45 时点**的结果，01:47 之后复跑为 **14 / 15**，见 8.4.3 |
| `coop_v3/review_precise_recheck.py` | **7 / 7 PASS**（R1a、R1b、R1c、R2、R4、R56、PURE），结论「全部 PASS」 |
| `backend/_feature_tests/` 11 个 | 全部通过（复验员原话：auto_derived 10/0、branch_upload 5/0、collab_room 4…，共 11 个全过） |

> **为什么首页还写「待复验」**：复验员 4 条探针已全部 PASS，**「待复验」指的是「待主智能体最终确认」**（主智能体 01:56 回复确认：首页状态保持「已修复、待复验」，并如实写明 8.4.3 的 14/15）。确认后即转「通过」。

#### 8.4.3 ⚠ 复验后发现的不一致：场景 12 复红（数据层漂移，**不是** P1/P2 代码回归）

- **复验员 01:45 结论里写 `test_precise` 15/15，但它 01:51:02 重写的结果表是 14/15** —— 两者不一致，**结论以 14 / 15 为准**（主智能体 01:56 裁定）。
- `coop_v3/test_precise_result.md`（执行时间 **2026-12-22 01:51:02**，复验员重写）：「**通过 14 / 15**」；唯一红项＝**场景 12**「记忆库 `deepread.verify_mem` 不受本次改动影响」，实际栏原文：`mem_vec 127 条 指纹一致=True；verify_mem.ok=False；n=127；检查项一致=True`。
- **本文档员 01:52 只读复核** `deepread.verify_mem(sample=4)`：`ok=False, n=127`，7 项检查 6 过 1 失败 —— 失败项「索引条目与当前记忆一致（无残留旧条目）」detail = **残留 1 条：['c38b1d709715be33']**；其余全过（向量库可读 127 条 / 缺向量 0 条 / dims=[512] / 文本与 sha1 一一对应 不一致 0 / 长期·短期归属准确 / 抽检最小余弦 1.0000）。
- **残留行是什么**：`mem_vec` 第 543 行（key=`c38b1d709715be33`，scope=长期记忆），文本＝「自迭代最近一轮（自我反思·自我维护）（2026-12-22 00:23，auto_rsi）：修掉3处silent-exc…」。
- **根因**：**01:44:56** 自迭代维护改写了 `data/memory/long_term.json`（`updated_at` = 01:44:56，epoch 1797875096）→ 长期记忆文本变了 → 该条的 key（文本 sha1）跟着变、新 key 已入库，但 `mem_vec` 里**旧 key 那一行没清掉**（`mem_vec` 127 行 vs 当前记忆 127 条，其中 1 条对不上）。**同一个坑的第 2 次**：00:23:14 自迭代改写 long_term.json 时旧 key `63ec0d1c3d8da872` 被 `c38b1d709715be33` 取代（§1.1 第 3 行），现在 `c38b1d709715be33` 又被新 key 取代 → 说明只要自迭代改写长期记忆、mem_vec 不重建，这条漂移就会反复出现。
- **为什么与 P1-1 / P1-2 / P1-3 / P2 无关**：P1-1 改的是「embed 返回 None 时不得调 `mem_replace`」（现在 mem_vec 127 条完整、没有清空）；P1-2 在 `main_meet`；P1-3 在 `collab_room` 读文件；P2 在 `_plan_check`。且 01:45 时点 4 条探针全 PASS、`test_precise` 15/15；漂移发生在 01:44:56 那次自迭代写长期记忆之后。
- **可复现 / 处置**：`deepread.run_mem(force=True)` 重建记忆向量索引即可消掉残留（00:5x 那次同法已消）；根治可让长期记忆改写也走 `memory._index_touch` 的 mem_vec 同步。**待主智能体定**（本文档员未跑任何写操作，只做只读复核）。
- 复验员 01:50:41 的现场记录（协作室 id 117412）：「verify_mem still failing… I ran it once at ~01:47 and got 14/15」；它随后（01:51:02）把 `coop_v3/test_precise_result.md` 恢复为线上（live）实跑的 14/15 并在结论里说明了该文件已被重写。

---

## 9. 主智能体最终确认（2026-12-22 02:05）

- **复验员 4 条探针全 PASS**：P1-1（embed 不可用不再清空 mem_vec：127→127、mem_replace 0 次）、P1-2（加入已有 2 轮的会：prompt 带历史、新发言 round=3）、P1-3（坏字节 room.jsonl 仍可 post/recent）、P2（`_plan_check` 内 `live_add(` 代码 0 处、无幽灵成员）。
- **场景 12 的 14/15 已收口**：根因是 01:44:56 自迭代在**重启前**用旧代码改写 long_term.json（`_index_touch` 的新同步逻辑尚未加载）→ mem_vec 残留 1 条 `c38b1d709715be33`。
  主智能体已手动调 `memory._index_touch()` 同步（`verify_mem` ok=True，n=127），并重跑 `coop_v3/test_precise.py` → **15/15 通过**（rc=0，15.5s）。
  点「立即重启」后新代码生效，之后任何记忆写入都会自动同步 mem_vec。
- **最终验收状态：通过**（4 条 P1/P2 复验 PASS + 回归 test_mech_v3 7/7、test_precise 15/15、review_precise_recheck 全 PASS、11 个 feature tests 全过）。
