# 独立复核报告 v2（质检整改版）· 精准归类 / 精准分段 / 向量零错配 / 引用校准 / 智能体自验证

- 复核人：复核员（独立复核员 EMP-142）｜首版 2026-12-21 23:1x｜**本版 23:2x（按质量监督员意见整改）**
- 复核对象：`backend/ragchunk.py`（mtime 22:58）、`backend/ragstore.py`（23:00）、`backend/deepread.py`（23:00）、`backend/kb.py`（22:57）、`backend/main.py`（`/api/kb/reindex` 调用链）
  → **截至本版源码未再改动；D1–D12 全部仍未修**（`test_precise.py` 15 场景 12/15，13/14/15 报红亦同证）
- 方式：逐行读源码 + 自建隔离沙箱（`MM_DATA_DIR=<tmp>`，拷一份 `data/kb` + `data/rag_index.sqlite`）跑 `run_python` 做故障注入；**线上库 / 文档未动**
- 本版新增交付：**`coop_v3/review_precise_recheck.py`**（R1–R6 复验脚本，沙箱子进程，基线 7/7 FAIL、rc=1、12.4s）+ `coop_v3/review_precise_recheck_baseline.log`
- 旁证：同伴 `coop_v3/test_precise.py` 我在沙箱独立复跑 → rc=0、12/12、4.4s；其新增 13/14/15 已复现 D2/D3/D5。

## 0. 本版相对 v1 的整改（逐条回应质量监督员）

| 监督员意见 | 本版落点 |
|---|---|
| 未说明 R1–R6 是否已回传主智能体、由谁执行、怎么验收 | 新增 **§2「返工回传 / 分工 / 验收方式」**（含 tell_main 回传与主智能体答复原文、三条验收命令）|
| D4 / D6 / D7 与 AC 判定标准直接冲突，却未逐条对应 AC 编号 | 新增 **§5「缺陷 ↔ AC 对应表」**：D1–D12 每条列 AC 编号 + 判定标准原文 + 冲突性质；核对表新增「对应 AC」列；另抓出 D1 亦直接撞 AC-17 |
| 每条缺陷补「对应 AC 编号」与「返工后由谁用什么命令复验」| §4 每条缺陷加「对应 AC」+「复验：复核员 EMP-142 执行 `<命令>` → PASS 判据」；§6 每条 R 给命令行与当前基线值 |
| R1–R6 按优先级排序、给出可判定完成标准 | **§6 按 P0 → P1 → P2 排序**（顺序 R1 → R2 → R3 → R4 → R6 → R5，编号沿用 v1 不改号），每条给「完成标准（可判定）+ 复验命令 + PASS 信号 + 当前基线」并附总验收 |

## 1. 复核结论

主干实现成立（正常路径下 5 条需求基本达标），但**不够「精准无误」**：查出 **12 条缺陷（高 3：D2/D3/D8；中高 3：D4/D6/D7；中 4：D1/D5/D9/D12；低 2：D10/D11）**，其中 5 条会让「智能体验证」在**库被清空、索引分叉、归类错标、读文异常**时仍显示全绿；另有 3 条直接命中 AC 判定标准的「不通过」条款（D4→AC-03(c)、D6→AC-07/08、D7→AC-16）。

**结论：有条件不通过 —— 按 §6 P0→P1→P2 返工；复核员用 `review_precise_recheck.py` 全 PASS（退出码 0）+ `test_precise.py` 15/15 后复验，主智能体终验。**

## 2. 返工回传 / 分工 / 验收方式（回应质检「是否已回传、谁执行、怎么验收」）

| 项 | 内容 |
|---|---|
| 是否已回传主智能体 | ✅ **已回传**。2026-12-21 23:2x 用 `tell_main` 提交：D1–D12 + R1–R6（含优先级 P0/P1/P2、AC 编号、复验命令 `review_precise_recheck.py`） |
| 主智能体答复（原文）| 「认可，按此回传执行。R1–R3 优先级与 AC 编号已对齐，返工项由你执行、主智能体验收，复验命令写进缺陷表。D1–D11 未修属实，继续推进，完成后附真实输出摘录。」|
| 口径追问与答复（原文）| 复核员问「返工项由你执行」是否指复验由我执行；主智能体：「口径正确：复验由你执行，R1–R6 源码改动归开发，你不改被测代码。按此写，附真实输出摘录，继续。」|
| **源码改动执行人** | **开发（EMP-140）** —— 按 §6 的 P0→P1→P2 顺序改 `ragchunk.py / ragstore.py / deepread.py / kb.py`（复核员不碰被测代码，保持独立性）|
| **复验执行人** | **复核员（EMP-142）** —— `python coop_v3/review_precise_recheck.py`（沙箱 `MM_DATA_DIR=tmp`，不动线上库）+ 复跑 `python coop_v3/test_precise.py` |
| **终验** | **主智能体** —— 按 §6「总验收」两命令退出码均为 0 才放行 |
| 需**规格员**回填 spec 的事项 | ① AC-07 增「块尾须句末标点」判定条款（D6 现无 AC 可依）；② AC-01 增「块↔类中心 cos ≥ TOPIC_TH−0.02」；③ AC-04 增「代表词首词互不相同（D11 建议）」；④ 作废 spec §6 D7 修法①（空 quote）与 D9③（异常标 ⚠），按 AC-17 / AC-16 口径（见 §5 口径裁定）|

**验收命令（三条，均在仓库根 `D:\local-multimodal-src` 下执行）**

```
python coop_v3/review_precise_recheck.py            # ① 复核员主验收：R1–R6 逐条 PASS/FAIL；退出码 0 = 通过
python coop_v3/review_precise_recheck.py --only R1  # ② 单条复验（R1/R2/R3/R4/R5/R6/D10/D11 可选）
python coop_v3/test_precise.py                      # ③ 同伴 15 场景回归（13/14/15 本就按修复后行为写）；期望 15/15
# 当前未返工基线：① 7/7 FAIL rc=1 12.4s ｜③ 通过 12/15 rc=1
```

## 3. 逐条核对表（21 条）

| # | 需求 / 验收点 | 对应 AC | 实现位置 | 自测结果（真实输出） | 达标 |
|---|---|---|---|---|---|
| 1 | 标题=硬边界、短尾跨话题不并 | AC-05 / AC-07 | ragchunk.py:235-253 | 合成样例 2 块/1 块符合预期（测试 01/02 复跑通过） | ✅ |
| 2 | 重跑标签稳定（memo/类中心） | AC-02 | deepread.py:242-263, ragstore.py:349-391 | 两次 force 标签一致 T1,T2,T2,T3,T2,T1,T1 | ✅ |
| 3 | 块级标签落库、类中心可查 | AC-01 | ragstore.py:394-421 | SELECT idx,topic = T1,T2,T2,T3,T2,T1,T1；kb_topics 3 类 | ✅ |
| 4 | 归类**正确性**可验证 | **AC-03(c)** / AC-18 | deepread.py:402-406 | 块3 归 T1 后与 T1 中心 cos **0.4725<0.70**，verify ok=True | ❌ D4 |
| 5 | 块偏移回定位 text[s:e] | AC-06 | ragchunk.py:106-132, deepread.py:409-434 | 干净库 7/7；verify「校验 7 块/不一致 0/缺偏移 0」 | ✅ |
| 6 | **块边界切在句末（精准分段）** | **AC-07 / AC-08**（AC-07 判定缺句末条款）| ragchunk.py:48-64,100-102 | 库内 **4/6 边界切在句中**（idx 1/3/4/5） | ❌ D6 |
| 7 | 块长 ≤640 | AC-08 | ragchunk.py:270-281 | 628 字前块 + 14 字同话题尾 → 合并块 **643>640** | ❌ D10 |
| 8 | 向量条数≠块数不借位 | AC-09 | deepread.py:213-218, ragstore.py:244-265 | 3块2向量→idx2 空、verify 报缺向量 1 条；篡改 vec→cos 0.7719 ok=False | ✅ |
| 9 | **向量化/读文失败不丢数据、能重试** | AC-09 / AC-12 / AC-18 / AC-20 | ragstore.py:242-265, deepread.py:210-224 | 注入 embed=None：**7 块→0 块**、`status={phase:done,last_ok:true}`、verify True | ❌ D2 |
| 10 | 库内向量↔文本重算一致/维度一致 | AC-10 | deepread.py:446-449,388-394 | 抽 7 条最小 cos 1.0000；dim 512 == 模型 512 | ✅ |
| 11 | calibrate_cites 四项校验 | AC-13 / AC-14 | deepread.py:292-356 | 7 条 ok；引文不在块内→quote_ok=False；篡改向量→ok=False | ✅ |
| 12 | **校的是注入的 content 全文** | **AC-16** | kb.py:1078-1081, deepread.py:333-340 | 只传 content[:60]：`content_len=404 quote_len=60`，3/3「通过」（cover 0/3） | ❌ D7 |
| 13 | 引用可回原文（块内 span + 块 s → 全局） | **AC-17** | deepread.py:334-340 | 按 AC-17 去空白口径复算 `glob_lit` **5/7 False**（idx 0/1/3/4/6） | ❌ D1 |
| 14 | verify 11 项全绿、负例必红 | **AC-18 / AC-06** | deepread.py:359-450 | 干净库 11/11；**注入读文异常→「校验 0 块」verify ok=True** | ❌ D8 |
| 15 | qa_kb 块级 hit 判据 | AC-19 | deepread.py:453-488 | recall 0.857(6/7)；idx0 实为 top1 却 hit=False | ❌ D5 |
| 16 | run_kb 闭环（verify/qa/job/state） | AC-20 | deepread.py:527-661 | run_kb 0.5s，verify.ok=True n=7，phase=done，内存索引 6→7 块恢复 | ✅ |
| 17 | 记忆库回归 | （回归项，无专属 AC）| deepread.py:689-746 | 沙箱 verify_mem.ok=True，n=127，指纹不变 | ✅ |
| 18 | **重建索引后与向量库一致** | **AC-21(d) / AC-22** | kb.py:685-692,725; main.py:15866 | reindex→6 块、topic=[None×6]、has s=[False×6]；verify 仍绿(7) | ❌ D3 |
| 19 | 校准失败提示要说清 | AC-14 / AC-16 | deepread.py:346-352, kb.py:1092-1095 | embed 断→reason「重算不一致 cos=0.0000」 | ❌ D9 |
| 20 | 代表词能区分类别 | AC-04 | ragchunk.py:337-355 | T1/T2/T3 words 全是「自己、…」开头（首词 3/3 相同） | ⚠ D11 |
| 21 | **内存索引块带 s/e（reload / 重启后）** | **AC-22③** | ragstore.py:295-306, kb.py:790-801 | reload/restart 后 `mem_chunks=7 text_equal=true` 但 **`se_equal=false`** | ❌ D12 |

（✅ 9 / ❌ 11 / ⚠ 1）

## 4. 缺陷清单（带行号 + 对应 AC + 实测 + 复验）

| 缺陷 | 级别 | 位置（文件:行号） | 对应 AC | 实测（真实输出） | 返工 → 复验（复核员 EMP-142） |
|---|---|---|---|---|---|
| **D2** 向量化/读文失败整篇清空、永不重试、verify 仍绿 | 高 | `ragstore.py:242-265`（先 DELETE 再「有向量才写」）；`deepread.py:210-224`、`174-179`、`382-450` | AC-09、AC-12、AC-18、AC-20 | R1a：`rows_before=7 rows_after=0 n_chunks_after=0 status={phase:done,last_ok:true}`；R1b（read_doc→""）：`rows_after=0 verify_under_inject_ok=true`；v1：新文档 embed=None → `chunks:0, embedded:False`、`diff unchanged=2 todo=[]`、`verify ok:True` | R1 · `--only R1` → R1a/R1b PASS |
| **D8** 读文异常时「块偏移」校验 0 块仍 True | 高 | `deepread.py:409-434`（`chk(..., bad_span==0 and miss_span==0)` 无 `checked==n`）；`388-394` `except: pass` | AC-06、AC-18 | R1c：`raise → {verify_ok:true, offset_check_ok:true, offset_detail:'校验 0 块 / 不一致 0 / 缺偏移 0'}`；`empty → verify_ok:false` | R1 · `--only R1` → R1c PASS（detail 含「校验 0 块 / 期望 7」） |
| **D3** 「重建索引」走旧 `_chunk_text`，6 块落盘、topic/s/e 全丢 | 高 | `kb.py:685`（`_chunk_text`）、`690`、`725`、`605-606`；`main.py:15866-15869`；`deepread.py:372-375` | AC-21(d)、AC-22（规格已标 ❌ 未通过/待修）、AC-15、AC-16 | R2：`reindex → mem_chunks 6 / db_rows 7 / text_equal false / se_equal false / reindex_ret {ok:true, chunks:6}`；v1：disk 索引 `topic [None×6] has s [False×6]`、`verify ok:True n:7` | R2 · `--only R2` → reindex 段 PASS |
| **D12** `kb_load` 不返回 s/e → 内存块无偏移（本轮新增） | 中 | `ragstore.py:295-306`（SELECT 无 s,e）；`kb.py:790-801` | AC-22③、AC-17 | R2：`reload → mem_chunks 7 text_equal true se_equal false`；`restart → text_equal true se_equal false` | R2 · `--only R2` → reload / restart 段 `se_equal == true` |
| **D4** verify 不校标签↔类中心；旧中心恒 1 票会漂移 | 中高 | `deepread.py:402-406`；`ragchunk.py:377-381`、`397`；`deepread.py:246-248` | **AC-03(c)**、AC-02、AC-18、AC-01 | R4：污染 memo 块3→T1 后 `topic3_after=T1`、`verify ok:True fail_checks:[]`（cos 0.4725<0.70）；`classify_chunks(prev={"T1": (e0,100)})` → `ValueError`（不接受带权 prev） | R4 · `--only R4` → `r4a && r4b` |
| **D6** 精准分段失守：PDF 换行当句末，4/6 边界切在句中 | 中高 | `ragchunk.py:51`（`re.split(r"(?<=[。！？；!?;\n])")`）、`100-102`、`54-61` | **AC-07**（判定标准缺句末条款，需规格员补）、AC-05/06/08 | R3：`lens=[404,385,388,75,392,417,313]`；`cut_in_sentence` 4 条：idx1「…也是在」/ idx3「…我不觉得自己聪明，」/ idx4「…所以我」/ idx5「…在团组织的引导和」 | R3 · `--only R3` → `R3.ok == true`（`cut_in_sentence == []`） |
| **D7** build_rag_context 只校前 60 字，块尾分叉仍 3/3「通过」 | 中高 | `kb.py:1078-1081`（`content[:60]`）；`deepread.py:333-345` | **AC-16**（+AC-14/13） | R6b：`content_len 404/313/417，quote_len 均 60，tail40=false → cover 0/3`；v1 分叉时 idx3 463 vs 75 字仍 `3/3 条通过` | R6② · `--only R6` → `R6b.ok == true` |
| **D9** 后端不可用/校准异常时提示误导 | 中 | `deepread.py:341-352`；`kb.py:1082-1083` | AC-14、AC-16 | R6c：`reason='库内向量与该块文本重算不一致（cos=0.0000）'`；R6d_info：`raised:true`（embed 抛异常直接抛出） | R6③ · `--only R6` → `R6c.ok == true`（reason 含「不可用/后端」） |
| **D1** span 是去空白坐标系，回推原文错位、无全局位置 | 中 | `deepread.py:333-340`；docstring `299-301` | **AC-17**（+AC-14） | 按 AC-17 去空白口径复算 `glob_lit` 5/7 False（idx 0/1/3/4/6）；R6a：`good 0 / tot 7`（span 恒 [10,40]） | R6① · `--only R6` → `R6a.ok == true`（7/7） |
| **D5** qa_kb 把块号 0 当「没命中」 | 中 | `deepread.py:477`（`int(r.get("chunk") or -1)`） | AC-19 | R5：`recall=0.857 hits=6 n=7 detail0={idx:0,hit:false,top:'入团申请书.pdf'}` | R5 · `--only R5` → `R5.ok == true` |
| **D10** 短尾合并后不再复切，可超 MAX_LEN | 低 | `ragchunk.py:270-281` | AC-08 | R3 用例 D10：`lens=[643] max_len=640`（628 字前块 + 14 字同话题尾） | R7（建议）· `--only D10` → `max(lens) ≤ 640` |
| **D11** 代表词区分度差 | 低 | `ragchunk.py:337-355` | AC-04 | `first_words=["自己","自己","自己"]`（三类都以「自己」开头） | R7（建议）· `--only D11` → 首词互不相同 |

## 5. 缺陷 ↔ AC 对应表（AC 编号 + 判定标准原文 + 冲突性质）

| 缺陷 | 对应 AC 编号 | 命中的 AC 判定标准（原文摘录） | 冲突性质 / 口径裁定 |
|---|---|---|---|
| **D4** | **AC-03(c)**、AC-02、AC-18、AC-01 | AC-03「不通过 = 无关块同类、**低相似块被塞进旧类**」；AC-18「**负例仍绿（说明验证失灵）→ 不通过**」 | **直接冲突**（块3 cos 0.4725 标 T1 仍 ok=True）。AC-01 判定只查「有中心/有词」，不查「对得上中心」→ 请规格员补「块↔类中心 cos ≥ TOPIC_TH−0.02」 |
| **D6** | **AC-07**（+AC-05/06/08） | AC-07「通过 = 样例切出 2 块、库内无低相似硬并；不通过 = 不相干内容被并进同一块」（**未写句末**）；AC-08「不通过 = 有块 > 640（**非单句**）」 | **判定标准缺口**：按字面判不出 4/6 句中切断 → 规格员给 AC-07 补「块尾须为 `。！？；!?;」”】` 或段落末」判定条款 |
| **D7** | **AC-16**（+AC-14 / AC-13） | AC-16「**不通过 = 校准失败仍不标注、n_ok 与事实不符**」；验收点「某条校准失败 → 该行 ` ⚠引用未校准`，n_ok 严格小于总条数」 | **直接冲突**（只校前 60 字，块尾分叉仍 3/3 通过）。另：v1 的 D7①（空 quote 判 ok=True 是缺陷）与 **AC-17 空 quote 特例**冲突 → **本版撤回 D7①** |
| **D1** | **AC-17**（+AC-14） | AC-17 验收点 2「`re.sub(r"\s+","", _norm(原文)[s+k : s+k+len(q)]) == re.sub(r"\s+","", quote)`」；判定「不通过 = **span 偏移不等于块内位置**」 | **直接冲突**：按 AC-17 去空白口径复算 `glob_lit` 5/7 False（idx 0/1/3/4/6） |
| **D2** | **AC-12**、**AC-18**、**AC-20**、AC-09 | AC-12「无缺号」；AC-18「负例仍绿 → 不通过」；AC-20「失败路径 ok is False / phase=="failed" / last_ok is False」 | 直接冲突（7→0 块，`phase=done, last_ok=true`） |
| **D8** | **AC-06**、**AC-18** | AC-06「不通过 = 任一块回定位失败」；AC-18「负例必红」 | 直接冲突（「校验 0 块」属空集真） |
| **D3** | **AC-21(d)**、**AC-22**、AC-15、AC-16 | AC-22「不通过 = 重建后块数为 6（旧 `_chunk_text`）、text/s/e 对不上、`⚠` 非 0」（规格已标 ❌ 未通过/待修）| 直接冲突 |
| **D12** | **AC-22③**、AC-17 | AC-22 验收点 ③「内存块的偏移 `s / e` 与 `kb_vec.s / e` 相等」 | 直接冲突（`kb_load` 不返回 s/e → `se_equal=false`） |
| **D5** | **AC-19** | AC-19「通过 = 字段与等式全对…；不通过 = recall 算错」 | 直接冲突（recall 0.857，块 0 被吃） |
| **D9** | AC-14、**AC-16**、AC-18 | AC-14「reason 非空且**语义对得上**」 | 部分冲突；**D9③ 撤回**（AC-16 验收点写明异常降级「不标注」） |
| **D10** | **AC-08**（+AC-07） | AC-08「不通过 = **有块 > 640（非单句）**」 | 直接冲突（643 > 640） |
| **D11** | **AC-04** | AC-04「通过 = … words 非空且合规；不通过 = words 为空」 | 判定标准缺口（⚠ 建议项，不阻塞） |

**口径裁定汇总（需规格员回填 spec_v2.md）**
1. AC-07 增补「块尾须在句末标点 / 段落末」判定条款（D6 的验收依据）——规格员。
2. AC-17 空 quote 特例维持 `ok=True, span=None` → 作废 spec §6 D7 修法 ①；**复核员撤回 D7①**。
3. AC-16 异常降级「不标注」为准 → **复核员撤回 D9③**（只保留 D9①②）。
4. AC-01 增补「每块与所属类中心 cos ≥ TOPIC_TH − 0.02」；AC-04 增补「三类 words 首词互不相同」（D11）。

## 6. 返工要求 R1–R6（按优先级 P0 → P1 → P2 排序）

> 编号沿用 v1（R1…R6）**不改号**；本表按优先级排序：**P0 = R1、R2 → P1 = R3、R4、R6 → P2 = R5 → 建议 R7（D10、D11）**。
> 源码改动：**开发 EMP-140**；复验：**复核员 EMP-142**；终验：**主智能体**。命令在仓库根跑，沙箱 `MM_DATA_DIR=tmp`，**不动线上库**。

| 优先级 | 编号 | 缺陷 | 对应 AC | 改什么（开发 EMP-140） | 完成标准（可判定） | 复验命令 → PASS 信号 | 当前基线 |
|---|---|---|---|---|---|---|---|
| **P0** | **R1** | D2、D8 | AC-09/12/18/20/06 | `kb_put_doc` 失败不清旧块（先写后删 / 事务）；`process_kb_doc` 失败不写新 sha1；verify 增「每篇磁盘文档在 kb_vec 有块」；偏移 check 加 `checked == n`、异常记红、去 `except: pass` | ① R1a：embed=None → `rows_after == rows_before == 7`、`n_chunks_after == 7`、`sha1_same == true`、`status_under_inject.last_ok == false`；② R1b：read_doc→"" → `rows_after == 7`、`verify_under_inject_ok == false`、`verify_after_restore_ok == true`；③ R1c：read_doc 抛异常 → `verify_ok == false` 且 offset check `ok == false`（detail 含「校验 0 块 / 期望 7」） | `python coop_v3/review_precise_recheck.py --only R1` → R1a/R1b/R1c 三个 PASS | R1a FAIL（7→0）、R1b FAIL（7→0）、R1c FAIL（raise→verify_ok true） |
| **P0** | **R2** | D3、D12 | AC-21(d)/22/15 | `_build_index` 改走 `ragchunk.semantic_chunks`（带 s/e/topic）或 `/api/kb/reindex` 走 `reload_from_store`；`ragstore.kb_load` 的 SELECT 加 `s, e` 并放进 chunk dict | ① reindex 后 `mem_chunks == 7`、`text_equal == true`、`se_equal == true`；② `reload_from_store` 后同上；③ 新进程 `ensure_index` 后 `mem_chunks == 7` 且 `text_equal/se_equal == true`；④ `warn_count == 0` | `--only R2` → PASS | FAIL（reindex 6 块 text_equal=false；reload/restart se_equal=false） |
| **P1** | **R3** | D6 | AC-07（需补条款）/05/06/08 | `split_sentences` 不再把 `\n` 当句末：先拼回 PDF 折行 `re.sub(r"(?<=[^。！？；!?;])\n", "", t)`，再按 `。！？；!?;` 打包（宁小勿切句中） | `semantic_chunks(入团申请书.pdf)` → `chunks ≥ 2` 且 `cut_in_sentence == []`（前 n−1 块块尾都在 `。！？；!?;」”】` 内），无 <45 的半句块 | `--only R3` → `R3.ok == true` | FAIL（`cut_in_sentence` 4 条：idx 1/3/4/5；lens 含 75 字半句） |
| **P1** | **R4** | D4 | AC-03(c)/02/18/01 | verify 增「每块与所属类中心 cos ≥ TOPIC_TH − 0.02」；`classify_chunks` 的 `prev` 支持 `(向量, 旧类块数)` 并按 `kb_topics.n_chunks` 加权；memo 命中先复核中心，< TOPIC_TH 回退重判 | ① 污染 memo 块 3 → T1 后 `verify_ok == false`，`fail_checks` 含「类中心」且点名块 3；② `classify_chunks([a,b], prev={"T1": (e0, 100)})` → `labels == ["T1","T1"]`、`n_new == 0` | `--only R4` → `r4a == true 且 r4b == true` | FAIL（r4a=false：verify_ok=true fail=[]；r4b=false：不接受带权 prev） |
| **P1** | **R6** | D1、D7、D9 | AC-17/16/14/13 | ① `calibrate_cites` 的 `span` 改回**原文坐标系**并返回 `gpos = kb_vec.s + span[0]`；② `build_rag_context` 传**整段 content**（或头 60 + 尾 40 两次校验）；③ 无向量后端时 reason 写「向量后端不可用，无法重算」 | ① R6a：7/7 块 `block[span]==quote` 且 `full[s+span0:s+span1]==quote`（有 gpos 时 `gpos == s+span0`）；② R6b：quote `== content` 或 `endswith(content[-40:])`（3/3）；③ R6c：`ok==false` 且 reason 含「不可用/后端」且不含「重算不一致」 | `--only R6` → R6a/R6b/R6c 全 PASS（`R6d_info` 仅记录不计分） | FAIL（R6a 0/7；R6b 0/3；R6c reason=重算不一致 cos=0.0000） |
| **P2** | **R5** | D5 | AC-19 | `deepread.py:477` 判据改 `r.get("chunk") is not None and int(r["chunk"]) == idx` | `qa_kb()["recall"] == 1.0`、`hits == n`、`detail[0]["hit"] is True` | `--only R5` → `R5.ok == true` | FAIL（recall 0.857、hits 6/7、detail0.hit=false） |
| 建议 | **R7** | D10、D11 | AC-08 / AC-04 | 短尾合并后 > MAX_LEN 则复切并重定位；代表词按 IDF 选词 | `--only D10`：`max(lens) ≤ 640`；`--only D11`：三类 words 首词互不相同 | `--only D10,D11` | FAIL（D10 `lens=[643]`；D11 first_words 全是「自己」） |

**总验收（终验，主智能体）**

```
python coop_v3/review_precise_recheck.py   # 期望：7 行全 PASS，退出码 0，总耗时 ~12s
python coop_v3/test_precise.py             # 期望：通过 15/15，退出码 0
```

两条命令退出码都为 0 才算返工通过；任一 FAIL 则退回开发重改。

## 7. 复验脚本基线真实输出（`review_precise_recheck.py`，2026-12-21 23:27:40，rc=1，12.4s）

```
==============================================================================
复核员 R1–R6 返工复验（沙箱 MM_DATA_DIR=tmp；线上库未动）  2026-12-21 23:27:40
==============================================================================

[FAIL] R1a         R1 / D2   embed 不可用（embed_texts→None）时 run_kb 不得清空块库  (1.1s)
    rows_before=7 rows_after=0 n_chunks_after=0 sha1_same=True verify_after_restore_ok=True
    detail: {"ok": false, ..., "rows_before": 7, "rows_after": 0, "n_chunks_after": 0,
             "sha1_same": true, "status_under_inject": {"phase": "done", "last_ok": true},
             "verify_after_restore_ok": true}

[FAIL] R1b         R1 / D2   读文失败（kb.read_doc→""）时 run_kb 不得清空块库  (0.8s)
    rows_before=7 rows_after=0 n_chunks_after=0 sha1_same=True verify_under_inject_ok=True

[FAIL] R1c         R1 / D8   读文抛异常 / 返回空时 verify_kb 必须报红  (1.3s)
    detail: {"raise": {"verify_ok": true, "offset_check_ok": true,
             "offset_detail": "校验 0 块 / 不一致 0 / 缺偏移 0"},
             "empty": {"verify_ok": false, "offset_check_ok": false,
             "offset_detail": "校验 7 块 / 不一致 7 / 缺偏移 0"}, "ok": false}

[FAIL] R2          R2 / D3   reindex 后内存索引 == SQLite 逐块一致 + 重启不回退  (2.9s)
    detail: {"n_db": 7, "reindex": {"mem_chunks": 6, "db_rows": 7, "text_equal": false,
             "se_equal": false, "reindex_ret": {"ok": true, "chunks": 6}},
             "reload": {"mem_chunks": 7, "text_equal": true, "se_equal": false},
             "restart": {"mem_chunks": 7, "text_equal": true, "se_equal": false},
             "warn_count": 0}

[FAIL] R4          R4 / D4   verify_kb 校「块↔类中心」；旧类中心按 n_chunks 加权  (2.0s)
    verify_ok=True topic3_after=T1
    detail: {"r4a": false, "r4b": false, "r4b_note": "classify_chunks 不接受带权 prev（ValueError(...）",
             "topic3_before": "T3", "memo_rows_polluted": 1, "topic3_after": "T1",
             "verify_ok": true, "fail_checks": []}

[FAIL] R56         R5+R6   R5 qa_kb 块 0 命中；R6 span/校准覆盖块尾/后端不可用 reason  (2.4s)
    detail: {"R5": {"recall": 0.857, "hits": 6, "n": 7,
             "detail0": {"idx": 0, "hit": false, "top": "入团申请书.pdf"}},
             "R6a": {"good": 0, "tot": 7, "samples": [{"idx": 0, "span": [17, 46], "gpos": null, "ok_i": false}, ...]},
             "R6b": {"cover": 0, "n": 3, "pairs": [{"content_len": 404, "quote_len": 60, "tail40": false}, ...]},
             "R6c": {"ok": false, "reason": "库内向量与该块文本重算不一致（cos=0.0000）", "cos": 0.0},
             "R6d_info": {"raised": true, "err": "RuntimeError('recheck：模拟向量后端异常')"}}

[FAIL] PURE        R3 + D10/D11   R3 块边界落句末；D10 ≤ MAX_LEN；D11 代表词首词互不相同  (1.5s)
    detail: {"R3": {"chunks": 7, "lens": [404, 385, 388, 75, 392, 417, 313],
             "cut_in_sentence": [{"idx": 1, "tail": "…也是在", "len": 385},
               {"idx": 3, "tail": "…我不觉得自己聪明，", "len": 75},
               {"idx": 4, "tail": "…所以我", "len": 392},
               {"idx": 5, "tail": "…在团组织的引导和", "len": 417}],
             "last_tail": "陈宇桐\n2026年9月10日"},
             "D10": {"ok": false, "lens": [643], "max_len": 640},
             "D11": {"ok": false, "first_words": ["自己", "自己", "自己"]}}

==============================================================================
汇总：
  FAIL  R1a         R1 / D2  embed 不可用（embed_texts→None）时 run_kb 不得清空块库
  FAIL  R1b         R1 / D2  读文失败（kb.read_doc→""）时 run_kb 不得清空块库
  FAIL  R1c         R1 / D8  读文抛异常 / 返回空时 verify_kb 必须报红（不得「校验 0 块」仍 True）
  FAIL  R2          R2 / D3  reindex(force=True) 后内存索引 == SQLite 逐块一致（块数+text+s/e）+ 重启不回退
  FAIL  R4          R4 / D4  verify_kb 校「块↔类中心」；旧类中心按 n_chunks 加权
  FAIL  R56         R5+R6  R5 qa_kb 块 0 命中；R6 span 原文坐标 / 校准覆盖块尾 / 后端不可用 reason
  FAIL  PURE        R3 + D10/D11  R3 块边界落句末；D10 合并后 ≤ MAX_LEN；D11 代表词首词互不相同

总耗时 12.4s ；结论：有 FAIL —— 返工未完成 / 不通过（退出码 1）
```

（完整未删节版见 `coop_v3/review_precise_recheck_baseline.log`）

## 8. 真实 run_python 输出摘录（v1 沙箱 `MM_DATA_DIR=<tmp>`，未动线上数据）

```
# 0) 干净沙箱基线
verify ok: True
   True 向量库可读 | 7 条
   True 每条文本都有对应向量 | 缺向量 0 条
   True 块偏移可回定位（原文 text[s:e] 去空白 == 块文本） | 校验 7 块 / 不一致 0 / 缺偏移 0
   True 抽检：引用校准通过（引文↔块↔向量） | 7/7 通过；失败样例：无
   True 抽检：库内向量与文本重算一致 | 抽 7 条，最小余弦 1.0000

# 1) 独立复跑同伴测试（沙箱）
rc= 0 耗时 4.4s    **通过 12 / 12**

# 2) D2 embed 失败（新文档）
process result: {'rel': 'zz_新文档_复核实验.md', 'chunks': 0, 'chars': 168, 'embedded': False}
kb_vec rows for doc: (0,)   kb_files: (..., 0, 168, '8aeab8d5…')
verify ok after embed fail: True     diff: unchanged=2   todo(force=False): []

# 3) D2 读文失败（重读 入团申请书.pdf）
B2 rows after: {'chunks': 0, 'docs': 1, 'dim': 0}   B2 diff: unchanged=1  B2 todo: []
B2 verify ok: True | checks failing: []

# 4) D3 + D7 reindex 分叉
reindex stats: {'ok': True, 'chunks': 6, 'docs': 1, 'embedded': True}
disk meta version 3 n chunks 6 topic fields: [None×6] has s: [False×6]
ensure_index: {'ok': True, 'chunks': 6, 'docs': 1, 'embedded': True, 'ms': 0}
1 mem_len 456 db_len 385 | 去空白后相同: False | 前60字在db块里: False
3 mem_len 463 db_len 75  | 去空白后相同: False | 前60字在db块里: True
cal idx 0 ok=True / 1 ok=False / 2 ok=False / 3 ok=True / 4 ok=True / 5 ok=True
verify ok: True n: 7

# 5) D4 memo 污染
kb_vec labels: [(0,'T1'),(1,'T2'),(2,'T2'),(3,'T1'),(4,'T2'),(5,'T1'),(6,'T1')]
kb_topics: T1 n=4 / T2 n=3 / T3 n=0      verify ok: True fail: []
块3 与 T1 类中心余弦 = 0.4725 (TOPIC_TH=0.70)

# 6) D5 qa_kb
qa_kb() recall=0.857 hits=6 n=7 ok=False   idx0 {'hit': False, 'top': '入团申请书.pdf'}
kb.search → [(0, 0.900, 0.846, 1.0), (6, 0.509…), …]     int(r.get("chunk") or -1) == 0 → False

# 7) D1 span（AC-17 去空白口径复算 glob_lit：0 False/1 False/2 True/3 False/4 False/5 True/6 False → 5/7 不成立）
0 span [17, 46] block_eq True global_eq False … 6 span [19, 49] block_eq True global_eq False

# 8) D6 块边界
1 尾 '…没有出路。也是在' False | 3 '…不觉得自己聪明，' False | 4 '…的肩膀上。所以我' False | 5 '…在团组织的引导和' False
句中被切断的块边界：4 / 6

# 9) D8 读文抛错
verify ok with read_doc raising: True
   True 块偏移可回定位（原文 text[s:e] 去空白 == 块文本） | 校验 0 块 / 不一致 0 / 缺偏移 0

# 10) D9 / D10
embed=None -> {'ok': False, 'cos': 0.0, 'sha_ok': True, 'quote_ok': True, 'reason': '库内向量与该块文本重算不一致（cos=0.0000）'}
段长: 631 41 → 块长: [673]  MAX_LEN = 640  超限: [673]

# 11) run_kb 闭环（reindex 分叉后）
run_kb 0.5s  res verify.ok: True n: 7 | qa: recall 0.857, loose_recall 1.0, hits 6/7
mem chunks after run_kb: 7 topics: ['T1','T2','T2','T3','T2','T1','T1']  status: done True
```

（另有在本轮为 D1 补做的 AC-17 口径复算：`span` 恒 `[10, 40]`，`span_lit` 7/7 True，`glob_lit` 5/7 False。）
