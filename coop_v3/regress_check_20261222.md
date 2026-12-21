# 回归验证结论 · 12-22 00:41~00:46（上一轮 00:25~00:39 改动）

**总结论：7 项 PASS / 0 项 FAIL（就本轮改动本身）；另 1 项存量数据漂移导致 test_precise 场景 12 挂掉（非本轮改动引入）。**

## 逐项检查

| # | 检查项 | 结果 | 证据 |
|---|--------|------|------|
| 1 | 3 个工具 schema 定义 + 挂到协同开关闸 | PASS | `backend/tools.py:3740` `_MEET_SUB_SCHEMA` / `:3770` `_REVISE_SUB_SCHEMA` / `:3797` `_ADD_WORK_SCHEMA`；`:1801-1803` 在 `if collab_enabled:` 内 append。实测 `make_schemas(True,True)` 含 3 个；`collab_enabled=False` 时 3 个均不在 |
| 2 | dispatch 分支落到 subagent | PASS | `backend/tools.py:3938` → `subagent.main_meet`；`:3942` → `revise`；`:3946` → `add_work`（均 `(arguments, context, ui_events)`，与 `subagent.py:681/785/854` 签名一致）。用 spy 替身实测 3 个名字都命中对应函数、arguments/context/ui_events 透传 |
| 3 | `_BLOCKED` 含 3 个工具（子智能体不得调用） | PASS | `backend/subagent.py:47` `_BLOCKED = {"spawn_subagents","meet_subagents","revise_subagent","add_work"}`；`:517` 子智能体工具清单过滤（实测 73 个工具里不含这 3 个）；`:2317-2318` 运行时拒绝 |
| 4 | 协同关提示覆盖 3 个工具 | PASS | `backend/main.py:8322`（在 `8315-8322` 的 `collab_enabled=False` 分支里）写明「meet_subagents / revise_subagent / add_work 本轮同样禁止调用」；运行时 `subagent.py:689/793/862` `_collab_off()` → `_collab_blocked`，实测 dispatch 三个工具都返回「已拦截」 |
| 5 | import 不报错 | PASS | 子进程：`import backend.tools, backend.subagent` → 0；另 `import backend.main` → rc 0（1.0s） |
| 6 | `coop_v3/review_precise_recheck.py` | PASS | 7/7 PASS（R1a R1b R1c R2 R4 R56 PURE），退出码 0，12.2s |
| 7 | `coop_v3/test_precise.py` | 14/15（rc=1） | 唯一 FAIL = 场景 12（`verify_mem` 第 5 项审计：残留 1 条 `63ec0d1c3d8da872`） |

## 缺口

- **存量数据漂移（非本轮 00:25~00:39 改动引入）**：`data/memory/long_term.json` 于 00:23:14 被自迭代（auto_rsi）改写，长期记忆旧条 key `63ec0d1c3d8da872` 被新条 `c38b1d709715be33` 取代，但 `mem_vec` 未同步（127 条记忆 vs 127 行 mem_vec：1 条旧残留 + 1 条 `c38b1d709715be33` 无向量）。
  - 报红位置：`backend/deepread.py:877-879`（「索引条目与当前记忆一致（无残留旧条目）」）。
  - 原因链：`backend/memory.py:840-863` `update_long` / `set_long` 只写文本、不碰向量库；`backend/main.py:15131-15137` 只在「深度阅读正在更新中」才 `pending_add("mem")`（实测 `pending_write` 表为空）；向量库只在 `backend/deepread.py:962/986/1013`（`mem_replace`，即手动 `/api/memory/reindex` 或深度阅读）时重建。
  - 复现：直接 `deepread.verify_mem(sample=4)` → `ok=False`，「残留 1 条：['63ec0d1c3d8da872']」。基线日志 `coop_v3/test_precise_run.log`（23:23 跑）当时 场景 12 是 PASS，说明 00:23:14 之后才漂移。
  - 建议：记忆文本变更后自动挂 `pending_add("mem")` 并在下一轮深度阅读/重算里 `mem_replace`，或 `/api/memory/reindex` 定时兜底。
- 工具接线：无缺口（3 个工具 schema / dispatch / 闸门 / 拦截全通）。
- 副作用核对：`verify_kb(sample=8).ok=True`（6 块，无失败项）、`data/kb` 无 `_zz_test_mismatch_precise.md` 残留；本次未改任何 `backend/` 文件（mtime 仍为 00:25:57 / 00:31:29 / 00:33:15）；test_precise 输出表写到系统临时目录，未覆盖 `coop_v3/test_precise_result.md`。
