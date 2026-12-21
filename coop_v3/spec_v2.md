# 需求规格 v2 —— 知识库「按原意归类 / 精准分段 / 向量化零错配 / 引用校准 / 智能体自验证」

> 版本：v2（2026-12-21）｜ 作者：规格员（需求规格师，EMP-139）
> 仓库根：`D:\local-multimodal-src`（`sys.path.insert(0, r"D:\local-multimodal-src")` 后 `import backend.*` 即可用）
> 本轮改动文件：`backend/ragchunk.py`、`backend/ragstore.py`、`backend/deepread.py`、`backend/kb.py`
> 读者：开发（按 AC 自测）／测试（按 AC 写脚本）／复核员（按 AC 逐条判通过与否）
> 读法：§3 的 R1–R5 = 需求说什么；§4 的 AC-01–AC-22 = 怎么逐条验收；§5 = 当前库真实基线；§6 = 已知缺口。
> 本文中 `dr` = `backend.deepread`，`rs` = `backend.ragstore`，`rc` = `backend.ragchunk`，`kb` = `backend.kb`。
>
> ⚠️ **当前验收结论（2026-12-21 23:18 更新）：未通过，不得按「已闭环」读。** 必改项 **H1 = AC-22 / AC-21(d) 至今未修复**：`backend/kb.py:685` 仍是 `pieces = _chunk_text(text)`，`reindex(force=True)` 得 6 块旧粗切分（topic / s / e 全丢）≠ SQLite 7 块语义块。逐条状态见 **§4.0**，缺口见 §6。

---

## 1. 用户原话 → 需求拆解

用户原话（2026-12-21）：

> 就是要精准根据原意把原文精准无误归类或分类，并且能够精准分段切分，向量化还不能错，然后引用时还需要精准无误进行向量对应校准，并且智能体还要进行验证

| 编号 | 用户原话 | 一句话成功定义 | 主验函数（落点） |
|---|---|---|---|
| **R1** | 精准根据原意把原文精准无误归类或分类 | 每个块、每篇文档都有按语义相似度算出的类标签；重跑不漂移；相似内容跨文件同类，不同内容不硬归一类 | `ragchunk.classify_chunks` / `label_words` / `topic_summary`、`deepread.apply_kb_topics`、`ragstore.kb_set_topics` / `kb_topics_load` / `kb_topic_memo` / `kb_topic_memo_save` |
| **R2** | 精准分段切分 | 块边界落在「标题 / 语义断开 / 空行」处；块能按字符偏移精确回定位到原文 | `ragchunk._norm` / `_is_heading` / `split_paragraphs` / `paragraph_spans` / `semantic_chunks` / `_split_long` |
| **R3** | 向量化还不能错 | 第 i 个向量只属于第 i 块文字；条数不等宁可不写向量；库内向量与重算余弦 ≥ 0.99；维度与当前模型一致 | `deepread.process_kb_doc`、`ragstore.kb_put_doc`、`deepread.verify_kb` 的向量项、`kb._embed_chunks` |
| **R4** | 引用时精准无误进行向量对应校准 | 一条引用 `(rel, idx, quote)` 必须对回「库里那一块 → 那条向量 → 原文 s/e 位置」；注入上下文前逐条校准并标注 | `deepread.calibrate_cites`、`kb.search` 的 `cite/chunk/topic`、`kb.build_rag_context` 的 `cal_map` |
| **R5** | 智能体还要进行验证 | 深度阅读跑完自动出验证结论；验证不过不许显示「已完成」；验证只读、可复现、可查 | `deepread.verify_kb`、`deepread.qa_kb`、`deepread.run_kb`（`job_finish` / `set_state`）、`deepread.status` |

**范围**：本轮只验知识库（kb）深度阅读链路。记忆库（mem，127 条）不在用户这 5 条要求的覆盖范围内，不作为本轮判定项。
**不在范围**：前端文案、云端模型调用、联网检索。

---

## 2. 数据落点、不变量与术语

### 2.1 数据落点（SQLite：`data/rag_index.sqlite`，经 `ragstore.conn()`）

| 表 / 列 | 含义 | 谁写 |
|---|---|---|
| `kb_vec(rel, doc_id, idx, text, vec, dim, sha1, topic, topic_sim, s, e)` | 一行 = 一个块（向量、文本指纹、类标签、原文偏移） | `ragstore.kb_put_doc` / `kb_set_topics` |
| `kb_topics(label, words, n_chunks, centroid, dim)` | 一类一行：类中心 + 代表词 + 块数 | `ragstore.kb_set_topics` |
| `kb_topic_memo(sha1, topic)` | 块文本指纹 → 标签的「记忆」：同一段文字永远同一类 | `ragstore.kb_topic_memo_save` |
| `kb_files(rel, ..., n_chunks, chars, topic)` | 一篇一行；`topic` = 该文档**主类**（块数众数） | `kb_put_doc` + `apply_kb_topics` |

`_migrate()` 负责给老库幂等补列（`topic / topic_sim / s / e`）。

### 2.2 必须始终成立的不变量（破一条 = 不过）

- **I1 偏移等价**：`re.sub(r"\s+","", _norm(原文)[s:e]) == re.sub(r"\s+","", 块文本)`；块号 `idx` 从 0 起连续。
- **I2 指纹一致**：`ragstore.sha1_text(kb_vec.text) == kb_vec.sha1`。
- **I3 向量绑定**：第 i 个向量只能绑第 i 块；`len(vecs) != len(chunks)` 时整篇**不写向量**（宁缺不错）。
- **I4 维度一致**：所有 `kb_vec.dim` 相同且等于 `embed.info()["dim"]`（当前 512）。
- **I5 标签闭合**：每块 `topic` 非空，且该 label 在 `kb_topics` 有类中心（无孤儿标签）。
- **I6 归类稳定**：同一块文本（sha1 相同）永远同一 label；重跑 `apply_kb_topics` 不重编号、不回收旧号。

### 2.3 术语

- **块（chunk）**：`semantic_chunks` 输出 `{"text","i0","i1","sim","s","e"}`；`i0/i1` 覆盖的段落下标，`s/e` 在规范化原文里的字符区间。
- **类标签** `T1/T2…`；**类中心** `centroid` = 该类成员单位向量的滚动均值（单位化存库）。
- **引用三元组** `(rel, idx, quote)`；**块内 span** `[k, k+len(q)]`；**原文全局位置** = `(块.s + span[0], 块.s + span[1])`。

---

## 3. 功能规格（R1–R5）

### R1 按原意精准归类

1. **按语义，不按文件、不按关键词**：归属只看余弦（`ragchunk.TOPIC_TH = 0.70`）。`classify_chunks(chunks, mat, prev)` 贪心：与已有类中心最大余弦 ≥ 0.70 → 沿用该 label；否则新建一类，编号 = 已有最大号 + 1（不回收）。
2. **稳定化三件套**：`prev`（`kb_topics_load()` 的类中心）参与比对 → 重跑不改名；`kb_topic_memo()` 按块文本 sha1 命中 → 直接沿用上次 label（`sim=1.0`，不再算）；`kb_topic_memo_save` 整表重写、只留当前库里还存在的块。
3. **类中心滚动 + 代表词**：新成员加入后类中心做均值更新；`label_words` 抽中文 2-gram（首尾字命中 `_STOP` 的丢弃）与英文词，写 `kb_topics.words`。
4. **文档主类**：`kb_files.topic` = 该文档块数最多的 label（并列取 `Counter.most_common(1)`）。
5. **返回值**：`apply_kb_topics()` 返回 `topic_summary(...)`（`[{topic, chunks, files, sample, words}]`，块数降序 top 8）；异常记日志返回 `[]`，不向上抛。
6. **边界**：余弦 0.65–0.75 属边界样本 —— 规格只要求「< 0.70 不得硬塞旧类」，不要求自动判对，边界样例须在报告里可抽查（§6 M2）。

**落点**：`ragchunk.py` `label_words`(340) / `classify_chunks`(358) / `topic_summary`(314)；`deepread.py` `apply_kb_topics`(229)；`ragstore.py` `kb_topics_load`(349) / `kb_topic_memo`(366) / `kb_topic_memo_save`(378) / `kb_set_topics`(394)。

### R2 精准分段切分

1. **规范化先行**：`_norm` 把 `\r\n` / `\r` 统一成 `\n`，所有偏移以这份文本为准。
2. **段落**：空行分界；`_is_heading` 识别 Markdown `#{1,6} `、`一、`/`一.`、`第X章节篇部`；标题行天然是边界；单段 > 640 字才 `split_sentences` 按句拆。
3. **偏移**：`paragraph_spans` 给每段 `{s, e, text, head}`，`s` = 首行起点、`e` = 末行终点（含中间换行）。

| 情形 | `semantic_chunks` 规则 |
|---|---|
| 相邻段落合并 | `heads[i] == False` 且不超长 且 `cos(当前块均值, 段i) ≥ 阈值` |
| 阈值 | 当前块 `< MIN_LEN(90)` 用 `SIM_TH_SHORT=0.50`，否则 `SIM_TH=0.50` |
| 长度 | `TARGET=420`，上限 `MAX_LEN=640`，下限 `MIN_LEN=90` |
| 标题 | `heads[i] == True` → **硬边界**，一律另起一块，标题永远是块首 |
| 超长 | 块 > 640 字 → `_split_long` 按句拆，片段用 `text.find(seg, base, …)` **重新定位 s/e** |
| 短尾 | 块长 < `MIN_LEN//2`(45) 且 `sim ≥ SIM_TH` 才并入前块（`sim` 为分界相似度，不是写死的 1.0） |
| 无向量后端 | `embed_texts` 返回 None → 退回按字数合并（旧行为），不抛异常 |

4. **块必须可回定位**：`s/e` 落库到 `kb_vec.s / kb_vec.e`，由 `verify_kb` 用原文重算校验（I1）。

**落点**：`ragchunk.py` `_norm`(67) / `_is_heading`(72) / `split_paragraphs`(80) / `paragraph_spans`(106) / `_split_long`(135) / `semantic_chunks`(173)。

### R3 向量化不能错

1. `process_kb_doc`：过滤空块后 `texts` 与 `chunks` 同序同源；`vecs = ragchunk.embed_texts(texts)`；`len(vecs) != len(chunks)` → 记 warning、`vecs=None, embedded=False`，**本次不写任何向量**。
2. `kb_put_doc`：整篇替换（先 `DELETE FROM kb_vec WHERE rel=?` 再逐块 `INSERT`），第 i 块取 `mat[i]`（越界存 NULL，不借位），写 `text/vec/dim/sha1/topic/s/e` 并写 `kb_files`（含 `n_chunks`）。
3. `verify_kb` 向量项：每条文本都有向量；维度一致且等于当前模型 dim；`sha1_text(text) == sha1`；`kb_files.n_chunks == kb_vec 实际行数`；抽检重算余弦 ≥ 0.99。
4. 改名：`old_rel != rel` 时先 `kb_delete_doc(old_rel)`，不留「一篇两套块」。
5. 换模型：`kb._load_index` 见 `sig` 不符即丢；`verify_kb` 的「维度与当前向量模型一致」必须失败告警 —— 不许拿两个空间的向量算余弦。

**落点**：`deepread.py` `process_kb_doc`(200)；`ragstore.py` `kb_put_doc`(235) / `kb_load`(286)；`kb.py` `_embed_chunks`(630) / `_build_index`(637) 的 `pending`→`vecs[k]` 对齐；`deepread.py` `verify_kb`(359)。

### R4 引用校准

1. **`calibrate_cites(items)` 四道关**（入参 `[{rel, idx, quote}]`，返回同序列表）：
   - ① 块在库（`SELECT text, vec, sha1 FROM kb_vec WHERE rel=? AND idx=?`）→ 无则 `ok=False, reason="库里没有这块"`；
   - ② `sha1_text(text) == sha1` → 否则 `sha_ok=False`，`reason="文本与库里记录的 sha1 不符（疑似串位）"`；
   - ③ 去空白后 `quote` 是 `text` 的子串 → 命中给块内 `span=[k, k+len(q)]`，空 quote 视为通过（`span=None`），否则 `quote_ok=False`，`reason="引文不在该块原文里"`；
   - ④ 用 `embed_texts([text])` 重算（条数不等则跳过该条 → cos=0 → 不过），与 `unpack_vec(blob)` 余弦 ≥ 0.99，否则 `reason="库内向量与该块文本重算不一致（cos=…）"`。
   - 返回字段固定：`{ok, rel, idx, cos, sha_ok, quote_ok, span, reason}`。
2. **`kb.search` 每条结果自带引用号**：`cite = "rel#idx"`、`chunk = idx`、`topic`、`content` 与 `kb_vec.text` 逐字相同（来自 `reload_from_store` 的 SQLite 语义块）。
3. **`kb.build_rag_context` 注入前校准**：对 `results` 逐条 `calibrate_cites`（quote 取 `content[:60]`）；不过的行标签里加 ` ⚠引用未校准：<reason>`；末尾汇总行 `引用校准：n_ok/n 条通过…` 的 `n_ok` 须为真实通过条数；校准模块异常时降级为「不标注、照常注入」。
4. **回原文**：`(块.s + span[0], 块.s + span[1])` → `_norm(原文)` 该区间去空白后 == 去空白 quote。

**落点**：`deepread.py` `calibrate_cites`(292)；`kb.py` `search`(912，`cite` 1014 / `topic` 1015)、`build_rag_context`(1060，校准块 1075–1098)。

### R5 智能体验证

1. **`verify_kb(sample=8)`** 返回 `{ok, checks:[{name, ok, detail}], n}`，共 **11 条**检查：
   ① 向量库可读 ② 每条文本都有对应向量 ③ 向量维度一致 ④ 维度与当前向量模型一致 ⑤ 文本与 sha1 一一对应（防串位） ⑥ 档案块数 = 实际向量行数 ⑦ **每块都有归类标签** ⑧ **归类标签都能查到类中心** ⑨ **块偏移可回定位（原文 text[s:e] 去空白 == 块文本）** ⑩ **抽检：引用校准通过（引文↔块↔向量）** ⑪ **抽检：库内向量与文本重算一致（min cos ≥ 0.99）**。
   `ok = checks 全 True`；抽检按 `rows[::step][:sample]` 均匀取样。
2. **`qa_kb(top_n=8)`**：取库中块前 60 字当查询调 `kb.search(q, top_k=5)`；**`rel` 与 `chunk` 都对上才算 hit**，只命中同篇别的块记 `loose`（参考值）。返回 `{ok, recall, loose_recall, n, hits, loose_hits, detail}`，`ok = (hits == n)`。
3. **`run_kb` 闭环**（顺序不可乱）：`diff_kb → kb_todo → process_kb_doc* → apply_kb_topics → drain_kb_pending（有则再 apply）→ verify_kb → kb.reload_from_store → qa_kb → drain_kb_pending（有则重跑 apply/verify/reload/qa）→ job_finish → sandbox_record → set_state`。
   **放行判据**：`ok = ver.ok and (qa.n == 0 or qa.recall ≥ 0.6 or qa.loose_recall ≥ 0.9)`；不放行 → `job_finish(ok=False, error="向量核对未通过")`、`phase="failed", last_ok=False`；放行 → `phase="done", last_ok=True`，`result` 同时带 `verify` / `qa` / `topics`。
4. **只读**：`verify_kb` / `calibrate_cites` / `qa_kb` 只读库（`kb.search` 会 `ensure_index`，但不写 `kb_vec`）。

**落点**：`deepread.py` `verify_kb`(359) / `qa_kb`(453) / `run_kb`(527) / `sandbox_record`(508) / `set_state`(52) / `status`(57)。

---

## 4. 验收清单（AC-01 – AC-22，共 22 条）

> 统一执行约定见 §7。每条按「验收点 / 怎么验 / 判定标准」三段。

### 4.0 当前验收状态总表（截至 2026-12-21 23:18，以最新代码实况为准）

| 需求 | AC | 当前状态 | 依据（未修缺陷 → 不得记为通过） |
|---|---|---|---|
| R1 归类 | AC-01 ~ AC-04 | ⏳ 待返工重判 | 复核员 D4：`verify_kb` 不校「标签 ↔ 类中心」一致（`deepread.py:402-406` 只查有标签 / 非孤儿）；旧类中心按 1 票加权漂移，memo 命中直接沿用并写 `sim=1.0` |
| R2 分段 | AC-05 ~ AC-08 | ⏳ 待返工重判 | 复核员 D6：`ragchunk.py:51` 把 `\n` 当句末 → 4/6 块边界落在句中；块 3 是 75 字半句 |
| R3 向量化 | AC-09 ~ AC-12 | ⏳ 待返工重判 | 复核员 D2：`ragstore.py:242-264` 先 `DELETE` 再「有向量才写」→ embed / 读文失败时整篇块被清空，`verify_kb` 仍全绿 |
| R4 引用校准 | AC-13 ~ AC-17 | ⏳ 待返工重判 | 复核员 D7：`deepread.py:336-340` 空 quote 也判 `quote_ok=True`、`build_rag_context` 只校前 60 字；D9 校准抛异常时行内不标 ⚠ |
| R5 验证 | AC-18 ~ AC-21 | ❌ **部分不通过 / 待修** | **AC-21(d) 未通过（H1）**；另 D5：`qa_kb` 把块号 0 当未命中（`deepread.py:477` `or -1`）；D8：读文异常 `checked=0` 仍判偏移 ✅（`deepread.py:430-434`） |
| R5 验证 | **AC-22** | ❌ **未通过 / 待修** | **H1 未修复**：`backend/kb.py:685` 仍是 `_chunk_text`；实测 `reindex(force=True)` → 6 块、topic 全 None、无 s/e（详见 AC-22 条目） |

> 状态图例：`✅ 通过`｜`❌ 未通过 / 待修`｜`⏳ 待返工重判`（规格侧基线通过，但复核员已标 ❌/⚠ 且代码复查仍未见修复）。
> **23:18 复查实况（规格员逐行核对当前代码）**：`kb.py` 的 `_chunk_text` 仍在 484 / 685 两处（685 行 = `_build_index` 内调用）；`deepread.py:477` 仍 `or -1`；`ragchunk.py:51` 仍把 `\n` 当句末；`ragstore.py:242` 仍先 DELETE 后写；`deepread.py:336-340` 空 quote 仍通过。
> **结论口径**：上述未修缺陷覆盖 R1–R5，在开发整改 + 复核员复检通过之前，本清单的最终结论维持 **「不通过」**；AC-21(d) 与 AC-22 一律判「不通过」，不得写成「已通过 / 已闭环」。

### R1 归类（4 条）

**AC-01 每块必有归类标签，且标签能查到类中心**
- 验收点：`kb_vec.topic` 无空值；出现的每个 label 在 `kb_topics` 有行（有类中心、有代表词）；`kb_files.topic` 非空。
- 怎么验：`dr.verify_kb()` 看 ⑦⑧ 条 checks；SQL 复核 `SELECT COUNT(*) FROM kb_vec WHERE COALESCE(topic,'')=''`、`SELECT DISTINCT topic FROM kb_vec WHERE topic NOT IN (SELECT label FROM kb_topics)`、`SELECT label, words, n_chunks, LENGTH(centroid) FROM kb_topics`。
- 判定标准：通过 = ⑦⑧ 都 ✅、空标签 0 块、孤儿标签 0 个、每个 `words` 非空且 `centroid` 非空；不通过 = 任一项不满足。

**AC-02 归类稳定：重跑不改名、不新增类**
- 验收点：连续两次 `apply_kb_topics()`，块级标签逐块相同，`kb_topics` 的 label 集合与 `n_chunks` 分布不变，无新 T 号。
- 怎么验：`snap1 = dict(SELECT rel||'#'||idx, topic FROM kb_vec)` → `dr.apply_kb_topics()` → `snap2` → 再 `dr.apply_kb_topics()` → `snap3`；比 `snap1 == snap2 == snap3`，并比两次 `SELECT label, n_chunks FROM kb_topics ORDER BY label`。
- 判定标准：通过 = 三快照完全一致、T 号集合不变、各 T 块数不变；不通过 = 任一块改 label、出现新 T 号、或 T 号被重排（旧 T2 变 T3）。

**AC-03 按「原意」归：同话题跨措辞同类，不同话题不硬塞**
- 验收点：(a) 语义相同、措辞不同 → 同 label；(b) 语义无关 → 不同 label；(c) 与已有类最大余弦 < 0.70 的块不得塞进旧类；(d) 单篇文档含多话题时块级标签不止一类。
- 怎么验：纯函数（不写库）——`tx = ["我志愿加入中国共产主义青年团，愿意遵守团的章程，履行团员义务。", "申请加入共青团，我承诺遵守团章、按时缴纳团费、履行团员义务。", "今天午饭吃了西红柿炒蛋，配了一碗米饭，味道还可以。"]`；`r = rc.classify_chunks([{"text": t} for t in tx], rc.embed_texts(tx))`，看 `[x["label"] for x in r["labels"]]` 是否 T1,T1,T2。再拿库内 `prev = {k: v["centroid"] for k, v in rs.kb_topics_load().items()}` 验 (c)：`rc.classify_chunks([{"text": tx[2]}], vecs[2:3], prev=prev)` 的 `n_new == 1`。最后 `SELECT topic, COUNT(*) FROM kb_vec GROUP BY topic` 看是否多类（基线 T1=3,T2=3,T3=1）。
- 判定标准：通过 = 标签关系为 T1,T1,T2、低相似块 `n_new == 1` 且不落旧 label、库内 `COUNT(DISTINCT topic) ≥ 2`；不通过 = 无关块同类、低相似块被塞进旧类、或全库只剩 1 个 label（退化成「按文件归类」）。
- 备注：0.65–0.70 的边缘样本（如基线 T3 与 T2 中心 0.658）允许自成一类，但须在报告里单列供人工复核，不算不通过。

**AC-04 新类号单调追加不回收；文档主类 = 块数众数；代表词有效**
- 验收点：新类 label = 当前最大号 + 1；删块后旧号不回收、其他块 label 不变；`kb_files.topic` = 该文档块数最多的 label；`words` 不含首尾字命中 `_STOP` 的 2-gram。
- 怎么验：只读：`SELECT rel, topic, n_chunks FROM kb_files` 对照 `SELECT rel, topic, COUNT(*) FROM kb_vec GROUP BY rel, topic` 取众数；`SELECT label, words FROM kb_topics` 逐字对 `_STOP`。写入型（可选，须备份恢复）：插一个临时 rel 的「无关块」→ `apply_kb_topics()` → 新标签应为 T4（当前 max T3 + 1），旧 T1/T2/T3 块数不变；删临时 rel 再 `apply_kb_topics()` → 旧块 label 100% 不变。
- 判定标准：通过 = 主类 == 众数、新类号 == maxno+1、删块后旧块 label 不变、words 非空且合规；不通过 = 编号跳号或占用旧号、主类对不上、words 为空。

### R2 分段（4 条）

**AC-05 标题是硬边界：标题永远是块首**
- 验收点：`_is_heading` 为真的行必须出现在某块第一行；任何块的中间行不得是标题行。
- 怎么验：`rc.semantic_chunks("# 第一章 简介\n正文A……\n\n# 第二章 方法\n正文B……")` → 每块 `text.splitlines()[0]` 应是标题；库内复核：按 `c["i0"]` 回看是否标题段，且块内非首行不匹配 `_is_heading`。
- 判定标准：通过 = 标题行 100% 在块首、非首行零命中标题正则；不通过 = 标题出现在块中间或被并进上一块尾部。

**AC-06 块偏移可回定位（I1）：去空白后原文 `text[s:e]` == 块文本**
- 验收点：每块 `s/e` 非空、`0 ≤ s < e ≤ len(_norm(原文))`；`re.sub(r"\s+","", _norm(原文)[s:e]) == re.sub(r"\s+","", 块文本)`；块区间按 idx 递增且不重叠。
- 怎么验：`dr.verify_kb()` 第 ⑨ 条 check（**基线实测：校验 7 块 / 不一致 0 / 缺偏移 0**）；再 SQL 拉 `idx, s, e` 自查「前一块 e ≤ 后一块 s」。
- 判定标准：通过 = check ✅、不一致 0、缺偏移 0、区间不重叠；不通过 = 任一块回定位失败、s/e 为 NULL、区间逆序或重叠。

**AC-07 语义断点与短尾：不相干的短段不得被并进上一块**
- 验收点：< 45 字的尾块只在 `sim ≥ 0.50` 时并入前块；当前块 ≥ 90 字时相邻段落 `sim < 0.50` 必须另起块；「个税汇算 83 字 vs 篮球训练」被并的旧回归（复核 D9）不再出现。
- 怎么验：`a = "个人所得税年度汇算清缴，需要在规定期限内办理，多退少补。" * 4`；`b = "篮球训练先热身，再练运球和投篮，最后打半场。" * 4`；`len(rc.semantic_chunks(a + "\n\n" + b))` 期望 2。库内自检：对每块 `i0..i1` 用 `paragraph_spans` + 段落向量复算，不应存在「前段 ≥ 90 字且与块均值余弦 < 0.50」的组合。
- 判定标准：通过 = 样例切出 2 块、库内无低相似硬并（0.45–0.50 边界样例单列）；不通过 = 不相干内容被并进同一块，或短尾无条件并入（`sim` 恒 1.0 的旧 bug 复现）。

**AC-08 块长约束与全文覆盖（含 CRLF 归一化）**
- 验收点：除单句段落外每块 ≤ 640；目标 ≈ 420；首块 `s == 0`，末块 `e == len(_norm(原文))`；`\r\n` 文本下偏移仍对得上。
- 怎么验：`SELECT idx, LENGTH(text), s, e FROM kb_vec ORDER BY idx`（基线 7 块：404/385/388/75/392/417/313；s/e：0–404, 404–789, 790–1178, 1178–1253, 1255–1647, 1648–2065, 2066–2379）；比 `len(_norm(原文))` 与末块 `e`；`rc.paragraph_spans("a\r\n\r\nb\r\n")` 的 s/e 与 `_norm` 文本对得上。
- 判定标准：通过 = 全部块 ≤ 640、首 `s == 0`、末 `e == len(_norm(原文))`、无越界；不通过 = 有块 > 640（非单句）、首尾覆盖缺失、CRLF 下偏移错位。

### R3 向量化（4 条）

**AC-09 向量条数 == 块数；不等时不写向量（绝不借位）**
- 验收点：`process_kb_doc` 中 `len(vecs) != len(chunks)` → `embedded == False` 且该文档所有行 `vec IS NULL`；`kb_put_doc` 第 i 行取 `mat[i]`，越界存 NULL。
- 怎么验：正常路径：`dr.process_kb_doc({...})["embedded"] is True` 且 `verify_kb` 第 ②⑤⑥ 条 ✅。故障注入（monkeypatch，先备份后恢复）：`rc.embed_texts = lambda texts, **k: [vecs[0]] * (len(texts) - 1)` → 调 `process_kb_doc` → 返回 `embedded=False`，`SELECT COUNT(*) FROM kb_vec WHERE rel=? AND vec IS NOT NULL` == 0；恢复后 `verify_kb()` 重新全 ✅。
- 判定标准：通过 = 正常路径 `embedded=True`、故障路径 `embedded=False` 且该文档零向量、恢复后 verify 全 ✅；不通过 = 条数不等仍写向量，或有行拿到错位向量（sha1 不符或重算 cos < 0.99）。

**AC-10 库内向量 ↔ 文本重算一致（cos ≥ 0.99）且维度一致**
- 验收点：每条 `(rel, idx)` 用 `embed_texts([text])` 重算与 `unpack_vec(vec)` 余弦 ≥ 0.99；`dim` 全为 512 且等于 `embed.info()["dim"]`。
- 怎么验：`dr.verify_kb(sample=8)` 第 ③④⑤⑥⑪ 条 checks（**基线实测：dim 512、sha1 不一致 0 条、抽 7 条最小余弦 1.0000**）；全量版：`SELECT rel, idx, text, vec FROM kb_vec` 逐条重算打印 `min cos`。
- 判定标准：通过 = 全量 min cos ≥ 0.99、`dims == {512}`、无 `vec IS NULL` 行；不通过 = 任一条 < 0.99、维度混用、或存在 NULL 向量。

**AC-11 换模型 / 维度不符必须被拦下**
- 验收点：库内 dim ≠ 当前模型 dim 时 `verify_kb` 的「维度与当前向量模型一致」为 False（`ok=False`）；`kb._load_index` 见 `sig` 不符即丢索引，不跨空间算余弦。
- 怎么验：读 `verify_kb` 该条 check 的 detail（应打印「库 [512] / 模型 512」）；静态核对 `kb._load_index` 的 `if str(meta.get("sig")) != str(sig): return False` 与 `_build_index` 的 `elif _idx.get("sig") != sig: 重置`；可选故障注入：临时把一行 `dim` 改成 256（先备份）→ `verify_kb()["ok"]` 必为 False，且「向量维度一致」或「与模型一致」至少一条 ❌ → 恢复。
- 判定标准：通过 = 正常态该条 ✅ 且故障态 `ok=False` 并指出维度问题；不通过 = 维度不符仍 `ok=True`，或拿不同维度向量直接算余弦不报错。

**AC-12 整篇替换无残留、无重号、无缺号（含改名 / 删除 / pending）**
- 验收点：同一 `rel` 的 idx 为 0..n-1 连续无重复；改名后旧 rel 的块不残留；删除后 `kb_vec` 无该 rel；`kb_files.n_chunks` 与行数一致。
- 怎么验：`SELECT rel, COUNT(*), MIN(idx), MAX(idx), COUNT(DISTINCT idx) FROM kb_vec GROUP BY rel` → `count == max+1 == distinct`；再对 `kb_files` 逐篇比 `n_chunks`。改名 / 删除 / pending 的时序场景由 `coop_v3/test_deepread.py` 覆盖；规格要求：改名后 `SELECT COUNT(*) FROM kb_vec WHERE rel='<旧rel>'` == 0，且新 rel 块数 == `kb_files.n_chunks`。
- 判定标准：通过 = 上述等式全成立、改名/删除无残留；不通过 = idx 断号/重号、旧 rel 残留、`n_chunks` 与实际行数不等（verify_kb 第 ⑥ 条会亮红）。

### R4 引用校准（4 条）

**AC-13 calibrate_cites 正例全过**
- 验收点：对全部 7 块各取 quote = `text[:40]` 调 `dr.calibrate_cites(items)` → 每条 `ok=True, sha_ok=True, quote_ok=True, cos ≥ 0.99, span 非空`。
- 怎么验：`items = [{"rel": r[0], "idx": r[1], "quote": r[2][:40]} for r in rows]`；`cal = dr.calibrate_cites(items)`；断言 `all(x["ok"] for x in cal)` 且 `min(x["cos"] for x in cal) ≥ 0.99`。基线对照：`verify_kb` 的「抽检：引用校准通过」7/7、最小余弦 1.0000。
- 判定标准：通过 = 7/7 通过且 min cos ≥ 0.99；不通过 = 任一条 `ok=False`、cos < 0.99 或 span 为 None。

**AC-14 calibrate_cites 四类反例全部拒绝，且 reason 指出原因**
- 验收点：① 不存在的 (rel, idx) → `reason="库里没有这块"`；② 库内 sha1 与文本不符（篡改 text 不改 sha1，或改 sha1 不改 text）→ `sha_ok=False`，reason 指出串位；③ quote 不在块内（如「这句话原文里没有」）→ `quote_ok=False`，reason 指出引文不在该块；④ 把该行 vec 换成别的向量（先备份）→ `cos < 0.99`、`ok=False`，reason 指出库内向量与文本重算不一致。
- 怎么验：四条各构造 1 条 item 调 `dr.calibrate_cites`，打印 `ok / sha_ok / quote_ok / cos / reason`；②④ 属写库故障注入，必须「取原值 → UPDATE → 校验 → 写回原值」并在最后再跑 `dr.verify_kb()` 确认恢复为全 ✅。
- 判定标准：通过 = 四类反例 `ok` 全为 False、对应字段（sha_ok / quote_ok / cos）为 False 或 < 0.99、`reason` 非空且语义对得上、恢复后 verify 全 ✅；不通过 = 任一反例被判 `ok=True`，或 reason 为空/张冠李戴。

**AC-15 检索结果可直接校准：search 带 cite/chunk/topic 且 content 与 kb_vec 逐字一致**
- 验收点：`kb.search(q, top_k=k)` 每条结果都有 `cite == "rel#idx"`、`chunk == idx`、`topic` 非空；`content == SELECT text FROM kb_vec WHERE rel=? AND idx=?`（逐字相等，含换行）；对每条结果以 `quote = content[:60]` 调 `calibrate_cites` 全部 `ok=True`。**检索的块必须来自 SQLite 语义块**（`kb.reload_from_store` / `ensure_index` 优先），不是旧的 `_chunk_text` 块。
- 怎么验：`res = kb.search("入团申请", top_k=4)`；逐条 `rs.conn().execute("SELECT text FROM kb_vec WHERE rel=? AND idx=?", (r["rel"], r["chunk"])).fetchone()[0] == r["content"]`；再 `dr.calibrate_cites([...])`。可再查 `kb._idx["chunks"]` 的块数与 `SELECT COUNT(*) FROM kb_vec` 相等（基线 7）。
- 判定标准：通过 = 字段齐全、content 100% 逐字相同、校准 100% 通过、内存索引块数 == kb_vec 行数；不通过 = 任一字段缺失、content 与库内 text 不同、校准有 False、或两者块数不等。

**AC-16 build_rag_context 注入前校准并如实标注**
- 验收点：`kb.build_rag_context(query)` 的每条 `[资料i](rel #块idx ...)`；全部校准通过时每条都不带 `⚠`，且末尾 `（引用校准：n/n 条通过` 的 n == 资料条数；当某条校准失败时，该行出现 ` ⚠引用未校准：<reason>`，且 `n_ok` 严格小于总条数。
- 怎么验：正例：`ctx = kb.build_rag_context("入团需要什么条件", top_k=3)` → 正则数 `⚠` 为 0，`n_ok == len(results)`；反例：monkeypatch `deepread.calibrate_cites` 返回全 `{"ok": False, "reason": "测试注入"}` → 再调 `build_rag_context` → 每条资料行都应含 `⚠引用未校准：测试注入`，汇总行 `0/3`；另 mock 该函数抛异常 → `build_rag_context` 不抛错、仍返回含资料的上下文（降级不标注）。
- 判定标准：通过 = 正例 0 个 ⚠ 且 n_ok == n、反例 ⚠ 数与 n_ok 正确、异常降级不炸；不通过 = 校准失败仍不标注、n_ok 与事实不符、或异常导致上下文为空/抛错。

**AC-17 引用可回原文：块内 span + 块 s → 原文全局位置**
- 验收点：对每条 `ok=True` 的校准，`span=[k, k+len(q)]` 满足 `re.sub(r"\s+","", 块文本)[k:k+len(q)] == re.sub(r"\s+","", quote)`；再取 `kb_vec.s/e`，全局区间 `(s+k, s+k+len(q))` 落在 `[s, e]` 内，且 `re.sub(r"\s+","", _norm(原文)[s+k : s+k+len(q)]) == re.sub(r"\s+","", quote)`。
- 怎么验：按 AC-13 的 items 取 quote = 块 `text[20:50]`（制造非零偏移），调 `calibrate_cites` 得 span；读该块 `s/e` 与 `kb.read_doc` 原文复算上述等式。空 quote 特例：`quote=""` 应 `ok=True, quote_ok=True, span=None`（不能误报失败）。
- 判定标准：通过 = 等式成立、全局区间不越界、空 quote 特例行为正确；不通过 = span 偏移不等于块内位置、越界、或空 quote 被判失败。

### R5 智能体验证（5 条）

**AC-18 verify_kb 覆盖「归类 / 偏移 / 引用校准」三类新增检查且 11 条全绿**
- 验收点：`verify_kb()` 返回的 `checks` 正好 11 条（`n == 7` 时）；其中必须能找到名称含「归类标签」「类中心」「块偏移」「引用校准」「重算一致」的 check；`ok is True`、`ok == all(c["ok"])`、每条 `detail` 非空可读。
- 怎么验：`r = dr.verify_kb(sample=8)`；`print(r["ok"], r["n"], len(r["checks"]))`；`[c["name"] for c in r["checks"]]` 逐条对 §3 R5 的 ①–⑪；**基线实测：11 条全 ✅，ok=True，n=7**。负例：临时改坏一行 vec 后 `verify_kb()["ok"]` 必 False（至少「重算一致」或「引用校准」不通过），随后恢复。
- 判定标准：通过 = 11 条齐全、全 ✅、ok=True、负例必红、恢复后回绿；不通过 = 缺任一类检查、条数 < 11、ok 与 checks 不一致、或负例仍绿（说明验证失灵）。

**AC-19 qa_kb 精准判据（块级 hit vs loose）与 run_kb 放行阈值**
- 验收点：`qa_kb(top_n=8)` 返回 `{ok, recall, loose_recall, n, hits, loose_hits, detail}`；判定「命中」必须 `rel` 与 `chunk` 同时对，同篇别的块只算 loose；`ok == (hits == n)`，`recall == round(hits/n, 3)`，`loose_recall >= recall`。`run_kb` 放行 = `verify.ok and (n==0 or recall ≥ 0.6 or loose_recall ≥ 0.9)`。
- 怎么验：`q = dr.qa_kb()` 打印各字段并核对等式；对每条 `detail` 抽 1 条，重跑 `kb.search(text[:60], top_k=5)`，人工确认 `top` 与 hit 字段一致。基线对照：本次 7 块，`n == 7`，只要 `recall ≥ 0.6`（或 `loose_recall ≥ 0.9`）即放行；若 recall 落在 0.6 以下且 loose < 0.9，则 `run_kb` 的 `ok` 必须为 False。
- 判定标准：通过 = 字段与等式全对、hit 判定不含「同篇不同块」、放行/拦截与阈值公式一致；不通过 = 用文档级命中冒充块级命中、recall 算错、或 recall < 0.6 且 loose < 0.9 时 run_kb 仍报 ok。

**AC-20 run_kb 闭环：验证结果写进 job / state / sandbox，且失败必须标失败**
- 验收点：`run_kb()` 返回含 `verify`（ok/checks/n）与 `qa`（recall/hits/n）与 `topics` 的 `result`；`ragstore.job_list(1)` 首条 `ok` 与放行判据一致；`deepread.status("kb")`（或 `info()["status"]["kb"]`）在跑完后 `phase=="done"`、`last_ok is True`；`sandbox_record` 被调用产生步骤记录（`steps` 含「扫描指纹」「重读…」「话题归类」「核对向量」含义的条目）。失败路径：让 `verify_kb` 必红（临时改坏 vec）→ `run_kb(force=False)` 的 `ok is False`、`job_finish(ok=False, error="向量核对未通过")`、`phase=="failed"`、`last_ok is False`，恢复数据后重跑回到 `done`。
- 怎么验：`res = dr.run_kb(force=False)` 打印 `res["verify"]["ok"]`, `res["qa"]["recall"]`, `deepread.status("kb")["phase"]`, `rs.job_list(1)[0]["ok"]`；对照 `deepread.info()["status"]["kb"]`。失败路径见上（先备份受影响行）。
- 判定标准：通过 = 正常路径 done / last_ok=True / job.ok=True / result 三键齐全；失败路径 ok=False / failed / error 含「向量核对未通过」；不通过 = 验证红仍标 done、job 没记录、或 result 缺 verify/qa。

**AC-21 验证只读、可复现；索引重建后仍与向量库一致（当前状态：(d) ❌ 未通过 / 待修）**
- 验收点：(a) 跑 `verify_kb` / `qa_kb` / `calibrate_cites` 前后 `kb_vec / kb_topics / kb_topic_memo` 的行数与字节长度汇聚和完全不变；(b) 全部脚本 `sys.path.insert` 后直接 `import backend.*` 即可跑，不重启服务、不依赖 HTTP；(c) 重启或 `kb.ensure_index()` / `kb.reload_from_store()` 之后，内存索引块数 == `kb_vec` 行数（7），`kb.search` 的 content 与 `kb_vec.text` 仍逐字相等、引用校准仍 100% 通过；(d)（**已知缺口，必须整改**）`kb.reindex(force=True)` / `_build_index(force=True)` 之后同样保持 (c) 的等式 —— 当前 `_build_index` 仍走旧的 `kb._chunk_text`（kb.py:685），实测旧切分 6 块（404/456/535/463/488/384）≠ 语义切分 7 块（404/385/388/75/392/417/313），重建索引后 `search` 的块号/文本对不上 `kb_vec`，`build_rag_context` 会把所有引用标成「⚠引用未校准：引文不在该块原文里」。
- 怎么验：(a) 前后快照：`SELECT COUNT(*), COALESCE(SUM(LENGTH(text)),0), COALESCE(SUM(LENGTH(vec)),0) FROM kb_vec` 等三表；(b) 在 `coop_v3/` 下用 run_python 直接 import 跑；(c) `kb.reload_from_store()` 后比块数并重跑 AC-15；(d) 备份 DB 后调 `kb._build_index(force=True)`，比 `len(kb._idx["chunks"])`、`kb._idx["chunks"][i]["text"] == kb_vec.text`，再调 `build_rag_context` 数 `⚠` 个数。
- 判定标准：通过 = (a)(b)(c) 全成立且 (d) 也为 0 个 ⚠、块数相等；不通过 = 验证改了库、或重建索引/重启后检索块与向量库分叉（引用校准失败）。**(d) 为当前已知不通过项，需开发修 `_build_index` 改用 `ragchunk.semantic_chunks` 或让 reindex 走 `run_kb` → `reload_from_store`。**

**AC-22（必改项）`reindex(force=True)` / `_build_index(force=True)` 后内存索引与 SQLite 逐块一致（块数 + 偏移 s/e）—— 当前状态：❌ 未通过 / 待修（H1 未修复）**
- **当前状态（2026-12-21 23:18 复查，规格员）：❌ 未通过 / 待修。** 代码 `backend/kb.py:685` 仍是 `pieces = _chunk_text(text)`（`selfdev_grep _chunk_text backend/kb.py` → 484、685 两处仍在）；实测 `kb.reindex(force=True)` 返回 `chunks=6`（404/456/535/463/488/384），≠ `kb_vec` 的 7 块语义块，且落盘索引里 `topic` 全 None、`s/e` 全缺（复核员 D3 实测：`after reindex chunks` 6 块、`has s: [False×6]`、`topic: [None×6]`）。开发返工 R2/R3 尚未落地，**本条在整改并通过复核员复检前一律判「不通过」，不得标「已闭环」**。
- 验收点：`kb.reindex(force=True)` 或 `kb._build_index(force=True)` 之后：① 内存 `kb._idx["chunks"]` 块数 == `SELECT COUNT(*) FROM kb_vec`（基线 7）；② 逐块 `kb._idx["chunks"][i]` 的 `rel / idx / text` 与 `kb_vec` 同 `(rel, idx)` 行逐字相等；③ 内存块的偏移 `s / e` 与 `kb_vec.s / e` 相等，且 `kb._save_index()` 落盘后在新进程 `kb._load_index()` 读回的仍是这套语义块（重启不回退到 `_chunk_text`）；④ 之后 `kb.build_rag_context(...)` 的 `⚠引用未校准` 个数为 0，`calibrate_cites` 100% 通过。
- 怎么验：先把整库备份到 `coop_v3/_bak.sqlite`；`kb.reindex(force=True)`；打印 `len(kb._idx["chunks"])` 与 SQL 行数；逐块比 `text`、`s`、`e`；再 `kb.reload_from_store()` 并在新进程 `kb.ensure_index()` 复跑；最后 `kb.build_rag_context("入团申请", top_k=3)` 统计 `⚠` 个数并调 `dr.calibrate_cites` 验 100% 通过；验完恢复备份或确认新索引已是 7 块语义块。
- 判定标准：通过 = 块数相等、逐块 text 与 s/e 相等、重启后不回退、`⚠` 为 0 且校准 100%；不通过 = 重建后块数为 6（旧 `_chunk_text`）、text/s/e 对不上、`⚠` 非 0。**当前实现必然不通过（H1，未修）；整改定稿 = 方案 B（`reindex` 走 `reload_from_store`，`_build_index` 优先读 `kb_vec` 语义块，详见 §6.1 的 H1 定稿）。**

---

## 5. 当前基线快照（2026-12-21 23:0x，真实 run_python 输出）

- `deepread.info()["kb"]`：`{"chunks": 7, "docs": 1, "dim": 512}`；`mem`：`{"items": 127, "dim": 512}`。
- `dr.verify_kb(sample=8)`：`ok=True`，`n=7`，**11 条 checks 全 ✅**（含：块偏移 校验 7 块 / 不一致 0 / 缺偏移 0；抽检引用校准 7/7 通过；抽 7 条最小余弦 1.0000；dim 库 [512] / 模型 512）。
- `kb_vec` 7 块（rel=`入团申请书.pdf`）：

| idx | 字数 | topic | s | e | 首 30 字 |
|---|---|---|---|---|---|
| 0 | 404 | T1 | 0 | 404 | `[第1页] 入团申请书 敬爱的团组织：我志愿加入中国…` |
| 1 | 385 | T2 | 404 | 789 | `家里有台旧电脑，我没事就自己瞎捣鼓，后来在网上看到 有人写程…` |
| 2 | 388 | T2 | 790 | 1178 | `那段时间，我跟家里坐下来认真谈了几次，最后决定不走普通高考，…` |
| 3 | 75 | T3 | 1178 | 1253 | `不过有意思的是，我平时虽然坐不住，一遇到自己感兴趣的事反而特…` |
| 4 | 392 | T2 | 1255 | 1647 | `[第2页] 就是有股倔脾气，认定的事非得弄明白。生活里我也很…` |
| 5 | 417 | T1 | 1648 | 2065 | `慢慢觉得，一个人不能只想着从外面拿，也该想想能为别人、为集体…` |
| 6 | 313 | T1 | 2066 | 2379 | `帮助下，慢慢找到答案。如果团组织批准我的申请，我会认真履行…` |

- `kb_topics`：`T1 = 自己、团组、组织、申请`（3 块）；`T2 = 自己、明白、什么、东西`（3 块）；`T3 = 自己、意思、平时、时虽`（1 块）。`kb_files`：`入团申请书.pdf` → `n_chunks=7, topic=T1`（与 T1/T2 并列取 first 一致）。`kb_topic_memo`：7 条。
- 边界观察：块 3（75 字）与 T2 中心余弦 0.658（< 0.70，自成一类，符合规则但属边界）；块 4 与 T2 0.902、与 T1 0.809（较接近，回归时关注是否被归到 T1）。
- `kb._idx["chunks"]` 当前为 0（未建内存索引，首次 `search` 时走 `ensure_index → reload_from_store`）；`kb._chunk_text` 旧切分实测 **6 块**（404/456/535/463/488/384）≠ 7 块 → 见 AC-21(d)。

---

## 6. 已知缺口与风险（按严重度）

| 编号 | 级别 | 内容 | 对应 AC |
|---|---|---|---|
| H1 | 高·**必改项**·**当前状态：❌ 未修复 / 待修**（2026-12-21 23:18 复查：`kb.py:685` 仍为 `_chunk_text`） | `kb._build_index` 仍调 `kb._chunk_text`（kb.py:685），`reindex(force=True)` 或索引文件缺失时内存索引回退到旧粗切分（6 块），与 SQLite 语义块（7 块）分叉 → `search` 的块号/文本对不上 `kb_vec`，`build_rag_context` 全标 ⚠ | AC-21(d) / AC-22（**❌ 未通过 / 待修**） |
| M1 | 中 | `ragstore.kb_replace_all` 写入 kb_vec 时不带 `topic / s / e`（目前无调用方）→ 若日后启用会让归类与偏移变 NULL | AC-01 / AC-06 |
| M2 | 中 | 单块自成一类（T3，75 字；与 T2 中心 0.658）落在 0.65–0.70 边缘 → 允许，但需在验收报告里单列样例人工确认，不得把 < 0.70 的块自动塞进旧类 | AC-03 备注 |
| M3 | 低 | 无向量后端（`embed_texts` 返回 None）时 `semantic_chunks` 退化为按字数合并、`process_kb_doc` 不写向量 → `verify_kb` 必报「缺向量」，属**预期失败**，不算缺陷，但报告里须写明环境原因 | AC-09 / AC-18 |
| M4 | 低 | `kb.search` 结果不含 `s/e`，回原文需 join `kb_vec.s/e`（本规格 AC-17 已给出 join 做法） | AC-17 |
| M5 | 低 | `kb_files.topic` 在 T1=T2 并列时取 `Counter.most_common(1)` 的插入序，属确定性但非语义唯一；只要求与「众数（并列取 first）」一致 | AC-04 |

> **H1 整改定稿（2026-12-21 23:20，规格员定稿，开发按此执行）—— 方案 B：以 SQLite `kb_vec` 为唯一真相**
> 1. `kb.reindex(force=True)`（kb.py:771-775）改为：`probe(force=True)` → `r = reload_from_store()`；`r.ok and chunks > 0` 直接返回 `r`，**不再调 `_build_index(force=True)`**；`/api/kb/reindex`（main.py:15866）保持只调 `kb.reindex`。
> 2. `kb._build_index` 的「新 / 变更文档」分支（kb.py:684-693）：先查 `SELECT idx, text, topic, s, e FROM kb_vec WHERE rel=? ORDER BY idx`，有行就按库里的语义块生成 chunk（**带上 `s / e / topic`**，向量由 `_embed_chunks` 算或直接读 kb_vec 列）；只有库里查不到该 rel 时才允许 `_chunk_text` 兜底，并写 `_idx_state["error"] = "build_index_no_semantic"`。
> 3. `_save_index` / `_load_index`（kb.py:605-606、725 附近）必须原样保 `s / e / topic` 三字段；`kb.search` 结果透传 `s / e`（顺带解决 §6 的 M4）。
> 4. 验收：按 AC-22 四项（7 块、逐块 text 与 s/e 相等、重启不回退、⚠ 为 0 且 `calibrate_cites` 100%）由复核员复检。
> 备选方案 A（`_build_index` 改调 `ragchunk.semantic_chunks` + 重跑 `apply_kb_topics`）**不采纳**：会重算 topic、与已 `verify_kb` 核对过的 `kb_vec` 形成第二套真相，属返工风险。
>
> **复核员已报、23:18 代码复查仍未见修复的其余缺陷（同属「未闭环」）**：D1 / D2 / D4 / D5 / D6 / D7 / D8 / D9 / D10 / D11 —— 逐条状态、行号与验收点见 **§6.1**。

### 6.1 未修缺陷明细与验收点（复核员 D1–D11 · 2026-12-21 23:18 代码复查状态）

> 状态口径：**未修** = 23:18 逐行复查代码，缺陷原样存在（行号已核对）；**部分修** = 已有改动但仍不满足验收点。**复核员复检通过前，下表任何一行都不得写成「已修」。**

| 编号 | 级别 | 当前状态 | 位置（文件:行号） | 问题（一句话） | 验收点（修好的判据） | 关联 AC |
|---|---|---|---|---|---|---|
| **D3 = H1** | 高·必改 | ❌ **未修** | `kb.py:685`（`_chunk_text`）、`690`（无 s/e/topic）、`725`；`main.py:15866` | 「重建索引」走旧 `_chunk_text`，覆盖语义块并落盘，topic/s/e 全丢，`verify_kb` 看不见 | 见 AC-22 四项 + §6 的 H1 定稿（方案 B） | AC-21(d) / AC-22 |
| **D2** | 高 | ❌ **未修** | `ragstore.py:242-264`；`deepread.py:210-224`、`174-179` | `kb_put_doc` 先 `DELETE` 再「有向量才写」→ embed / 读文一失败整篇块被清空，且 `verify_kb` 仍全绿、之后永不重试 | ① 注入 `ragchunk.embed_texts = lambda t: None` 后对已有文档 `process_kb_doc` → 该 rel 的 `kb_vec` 行数**不变**（≥1）、`kb_files.n_chunks` 仍等于实际行数、`sha1` 不前进、返回 `ok=False`；② 注入 `kb.read_doc → ""` → 全库仍 7 块；③ `verify_kb` 增「磁盘文档都有块 / n_chunks≥1」项，上述注入下 `verify_kb()["ok"] is False` | AC-09 / AC-12 / AC-18 |
| **D4** | 中高 | ❌ **未修** | `deepread.py:402-406`（verify 只查有标签 / 非孤儿）；`ragchunk.py:377-381`、`397`（旧中心恒 1 票）；`deepread.py:246-248`（memo 命中写 `sim=1.0`） | verify 不校「标签 ↔ 类中心」一致；旧类中心权重恒为 1 会漂移；memo 命中直接沿用不复核 | ① `verify_kb` 增「每块与所属类中心 cos ≥ `TOPIC_TH`−0.02」；按复核员注入把 `kb_topic_memo` 块 3 改 `T1` 后 `verify_kb()["ok"] is False` 且 detail 点名块 3（该块与 T1 中心 cos 0.4725）；② `classify_chunks` 的 `prev` 支持 `{label: 向量}` 与 `{label: (向量, 旧类块数)}` 两种写法，旧中心按 `n_chunks` 加权；③ memo 命中先算与类中心 cos，< `TOPIC_TH` 回退重判并改写 memo | AC-01 / AC-02 / AC-18 |
| **D5** | 中 | ❌ **未修** | `deepread.py:477`（`int(r.get("chunk") or -1)`） | 块号 0 是 falsy → 被当成「没命中」；`qa_kb` recall 0.857 而非 1.0 | 判据改为 `r.get("chunk") is not None and int(r["chunk"]) == idx`；基线 7 块下 `qa_kb()["recall"] == 1.0`、`n == 7`、idx 0 的 `hit is True` | AC-19 |
| **D6** | 中高 | ❌ **未修** | `ragchunk.py:51`（把 `\n` 当句末）、`54-61`、`100-102` | PDF 折行被当句末 → 实测 4/6 块边界切在句中；块 3 是 75 字半句 | ① `split_sentences` 先把折行拼回（`re.sub(r"(?<=[^。！？；!?;])\n", "", t)`），再按 `。！？；!?;` 打包；② 在 `入团申请书.pdf` 上按复核员判据 `块尾.rstrip()[-1] in "。！？；!?;」”】"` 逐块检查「句中切断」数 **== 0**（当前 4/6）；③ 块 3 不再是半句（独立成完整句块，或合法并入同话题邻块） | AC-05 / AC-06 / AC-07 |
| **D7** | 中高 | ❌ **未修** | `deepread.py:336-340`（`if q:` 才校）；`kb.py:1092-1095`（只传前 60 字） | 空 quote 也判 `quote_ok=True`；注入只校前 60 字，块尾被改也照样通过 | ① `quote` 为空 / 纯空白 → `ok=False`，`reason="无引文，无法校准"`；② `build_rag_context` 传**完整 quote**（至少含块尾 40 字）或做两次校验（头 60 + 尾 40）；把块尾 10 字改掉后该条必标 ⚠；③ 反例仍 4 类全拒（AC-14） | AC-14 / AC-16 |
| **D8** | 高 | ❌ **未修** | `deepread.py:430-434`（`except` 后 `checked=0, bad=0` → 判 True） | 偏移校验读文抛异常时「校验 0 块」仍判 ✅ | 该 check 的 `ok` 必须加 `checked == n`（`n` = `kb_vec` 行数 7）：`bad_span == 0 and miss_span == 0 and checked == n`；注入 `kb.read_doc = lambda p: ""` 后 `verify_kb()["ok"] is False`，detail 形如「校验 0 块 / 期望 7 / 不一致 0 / 缺偏移 0」 | AC-06 / AC-18 |
| **D9** | 中 | ❌ **未修** | `deepread.py:346-352`、`430-434`；`kb.py:1092-1095` | 向量后端不可用时 reason 写成「重算不一致 cos=0.0000」掩盖根因；校准抛异常时行内不标 ⚠ | ① 无向量后端时 `reason="向量后端不可用，无法重算"`（不写 cos 不一致）；② `calibrate_cites` 内部异常 → 该条 `ok=False, reason="校准异常：<msg>"`；③ `build_rag_context` 校准异常时该引用行仍带 `⚠` 与原因，不静默放过 | AC-14 / AC-16 / AC-18 |
| **D1** | 中 | ❌ **未修** | `deepread.py:334-340`（`q`、`tx` 都先 `re.sub(r"\s+","")` 再 `find`） | 返回的 `span` 是「去空白坐标系」，回推原文 7/7 错位，也没有全局位置 | ① `calibrate_cites` 返回的 `span` 满足 `块原文[span[0]:span[1]] == quote`（**原文坐标系**，含空白 / 换行）；② 同条返回 `gpos = kb_vec.s + span[0]`，且 `全文[gpos:gpos+len(quote)] == quote` 7/7 成立；③ 含换行的 quote（跨 PDF 折行）也能回定位 | AC-14 / AC-17 |
| **D10** | 低 | ❌ **未修** | `ragchunk.py:270-280`（短尾合并后不再复切） | 尾巴并入前块后可能超 `MAX_LEN` | `semantic_chunks` 返回的**每块** `len(text) <= MAX_LEN`：构造「前块 = MAX_LEN−5 字 + 尾巴 20 字（同话题）」用例，断言合并后仍 ≤ `MAX_LEN`（超了就复切，`_split_long` 后重定位 s/e） | AC-07 / AC-08 |
| **D11** | 低 | ⚠ **未修**（复核员标 ⚠） | `ragchunk.py:340-355`（`label_words` 取 `most_common(4)`） | 代表词全是「自己、明白…」类泛词，T1/T2/T3 区分度差 | `words` ≤ 4 个、非空，且 T1/T2/T3 的 `words` **首词互不相同**（或两两共享 ≤ 1 个词）；建议按「块内频次 × 类间稀有度（IDF）」选词，共享高频泛词降权 | AC-04 |


---

## 7. 验收执行规范

1. **统一入口**：脚本写 `coop_v3/` 下，`sys.path.insert(0, r"D:\local-multimodal-src")` → `import backend.deepread as dr, backend.ragstore as rs, backend.ragchunk as rc, backend.kb as kb`；直接 import，**不重启服务、不走 HTTP**（测试 / 复核共用）。
2. **写入型验收（会改 DB 的）**：如 AC-04 / AC-09 / AC-11 / AC-14 / AC-18 / AC-20 —— 必须先备份受影响行（或整库拷贝到 `coop_v3/` 下临时文件），验证后写回并再跑一次 `dr.verify_kb()` 确认回到全 ✅；报告里注明「已恢复」。
3. **只读验收**：AC-01/02/03/05/06/07/08/10/12/13/15/16/17/19 尽量只读；AC-02 允许调 `apply_kb_topics()`（幂等，按 I6 结果应不变）。
4. **结论三态**：每条 AC 只能写「通过 / 不通过 / 未验」，附真实 `run_python` 输出摘录（不得手写期望值冒充输出）；不通过须给 `文件:行号` 与复现命令。
5. **数据基线**：验收前先记录 §5 快照（块数、topic 分布、verify 11 条）；验收后再记一次，任何修复/注入都必须恢复到该基线（只有 H1 整改后可合理变为 7 块语义块 + 全部 ✅）。
6. **状态标注（2026-12-21 23:18 追加）**：报告 / 结论引用本规格时，必须写明「**AC-22（H1）当前状态：未通过 / 待修，H1 尚未修复**」，不得只写「基线 verify 11 条全 ✅」而略去索引重建分叉这一条；只有开发落地整改且复核员复检 AC-22 通过后，才可改为「通过」。
7. **边界样本留痕**：AC-03 / AC-07 中 0.45–0.50 与 0.65–0.75 两段相似度的样例，在报告里单列（块号、相似度、判定），供人工复核，不自动判通过不通过。
