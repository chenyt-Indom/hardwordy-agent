# 精准切分 / 归类 / 向量校准 · 15 场景结果表

执行时间：2026-12-22 01:55:58

| # | 场景 | 期望 | 实际 | 通过 |
|---|---|---|---|---|
| 01 | 标题是块硬边界（标题不并进上一块） | 正文 + 以「## 二、报销流程」开头的下一段 → 2 块，第 2 块以标题行开头、第 1 块不含标题 | fake(sim=1.0)→2 块；真实向量→2 块；第2块开头=「## 二、报销流程⏎报销的时」；两段真实余弦=0.7284 | ✅ 通过 |
| 02 | 短尾段不跨话题硬并（同话题才并） | 13 字跨话题尾（余弦<0.50）独立成块 → 2 块、尾块 sim<0.50；对照同话题尾（余弦≥0.50）合并 → 1 块 | 跨话题→2 块（尾块 13 字 sim=0.2290，真实余弦 0.2290）；正交向量→2 块；同话题→1 块(sim=0.7900) | ✅ 通过 |
| 03 | 每块 s/e 偏移回定位（原文 text[s:e] 去空白 == 块文本） | 合成样本 + 库里全部块「原文 text[s:e] 去空白 == 块文本」，无缺偏移 | 库内 6/6 块回定位成功，缺偏移 0，不一致 0 | ✅ 通过 |
| 04 | 两次 force 全量重读后归类标签完全一致（稳定） | force 重读 2 次：7 块 topic 逐块相同、kb_topics 不变、两次 verify 都 ok=True | 重读前=['T1', 'T2', 'T2', 'T2', 'T1', 'T1']；第1次=['T1', 'T2', 'T2', 'T2', 'T1', 'T1']；第2次=['T1', 'T2', 'T2', 'T2', 'T1', 'T1'] | ✅ 通过 |
| 05 | 篡改某块 vec（模拟串位）后 calibrate_cites 必须 ok=False 并给出原因 | 篡改后 ok=False、cos<0.99、reason=「库内向量与该块文本重算不一致」；写回后 ok=True、verify_kb 通过 | 篡改后 ok=False cos=0.7724 reason=「库内向量与该块文本重算不一致（cos=0.7724）」；还原后 ok=True cos=1.0；字节还原=True；verify_kb.ok=True | ✅ 通过 |
| 06 | 引文不在该块原文时 quote_ok=False | quote_ok=False、span=None、ok=False、reason=「引文不在该块原文里」；sha_ok/cos 仍为真 | ok=False quote_ok=False span=None sha_ok=True cos=1.0 reason=「引文不在该块原文里」 | ✅ 通过 |
| 07 | 向量条数≠块数时 kb_put_doc 不把向量安到错块，写后 verify 能报出来 | (a) 3 块 2 向量：idx0=v0/idx1=v1/idx2 无向量，verify_kb.ok=False 报「缺向量 1 条」；(b) 2 块 3 向量：只用前 2 条且对齐；清理后 verify_kb 恢复 ok=True、无残留 | (a) 对齐=True/True/末块空=True verify.ok=False；(b) 对齐=True；残留=0/0；清理后 verify.ok=True | ✅ 通过 |
| 08 | verify_kb 全项通过 | verify_kb(sample=8).ok=True，≥11 项检查全过（含新增 归类/偏移回定位/引用校准 三项），n>0 | ok=True，检查 14 项，通过 14 项，n=6 | ✅ 通过 |
| 09 | kb.search 结果带 cite 与 topic 字段 | 每条结果都有 cite（rel#块号）与 topic（库内归类标签 T1/T2/T3） | 3 条结果；cite/topic 均非空、cite 与 rel#chunk 一致、topic ∈ ['T1', 'T2'] | ✅ 通过 |
| 10 | build_rag_context 里有「#块N」和「引用校准：x/y 通过」 | 上下文含 #块N 标记，末尾有「引用校准：x/y 条通过」且 x==y>0，无 ⚠引用未校准 | #块N 出现 3 次；正则命中=(3, 3)；⚠未校准=False | ✅ 通过 |
| 11 | 引用校准能给出引文在块内的 span | calibrate_cites 返回 span=[起,止]，且 块文本去空白 span 区间 == 引文去空白（含换行的引文也行） | span=[40, 90]（命中:True）；带空格引文 span=[10, 60]（命中:True） | ✅ 通过 |
| 12 | 记忆库 deepread.verify_mem 不受本次改动影响 | 脚本全程 mem_vec 条数与内容哈希不变；verify_mem(sample=4).ok=True 且 7 项检查原样、n 不变 | mem_vec 127 条 指纹一致=True；verify_mem.ok=True；n=127；检查项一致=True | ✅ 通过 |
| 13 | embed 抛异常后 verify_kb 必须 ok=False（不得静默成功） | 向量后端抛异常时跑一次 force 重读：verify_kb 必须 ok=False 且至少 1 项检查失败；不得出现「块被清空但 verify 仍 ok=True」 | 故障前 6 块 verify.ok=True；embed 抛异常后 force 重读：库内 6 块（旧数据保留）/ run_kb.ok=False / failed=['入团申请书.pdf']；verify_kb.ok=True（14 项检查） | ✅ 通过 |
| 14 | reindex(force=True) 后内存块数与 SQLite 一致 | reindex(force=True) 之后：内存 _idx 块数 == SQLite kb_vec 行数 == 从磁盘索引读回的块数，且逐块文本一致（内存与库同一套语义切块，不分叉） | SQLite kb_vec 6 块；reindex 返回 {'ok': True, 'chunks': 6, 'docs': 1, 'embedded': None, 'error': None} → 内存 6 块 / 磁盘索引读回 6 块；逐块文本一致=True | ✅ 通过 |
| 15 | qa_kb 对 chunk 0 的命中计数（0 号块不能被当成没命中） | qa_kb 块级召回质检：每个块（含 idx=0）拿自己当查询要能查回自己 → hits==n、recall=1.0、ok=True，idx=0 的 detail.hit 必须为 True（kb.search 独立旁证首条含块 0） | qa_kb: ok=True recall=1.0 hits=6/6；块0明细 hit=[True]；kb.search(块0前60字) 前3条=[['入团申请书.pdf', 0, 0.8998], ['入团申请书.pdf', 5, 0.5133], ['入团申请书.pdf', 4, 0.4385]] ⇒ 块0在结果里=True | ✅ 通过 |

**通过 15 / 15**

## 未覆盖路径（复核员指出、上一轮 12 场景没测到的 5 条）

| 缺陷 | 真实失败路径（见 review_precise_check.md） | 本轮状态 | 说明 |
|---|---|---|---|
| D1 | calibrate_cites 的 span 是「去空白坐标系」，回推原文 7/7 错位、也没有全局位置 | 仍未覆盖 | 场景 11 只验「去空白坐标系里 span 自洽」；全局回推 (s + k) 的断言要等 R6 落定字段口径后再补 |
| D2 | embed / 读文失败后 7 块被清成 0 块且 verify 仍 True | 已补测（embed 路径） | 新增场景 13 覆盖 embed 抛异常；同属 D2/R1 的「读文 read_doc 抛异常」仍未单独补测 |
| D3 | reindex(force=True) 回落旧 _chunk_text，6 块落盘（内存与 SQLite 分叉） | 已补测 | 新增场景 14：reindex 后内存块数 / 磁盘索引读回块数 == SQLite 行数 + 逐块文本一致 |
| D5 | qa_kb 把块号 0 当成「没命中」（int(r.get(chunk) or -1) 对 0 失效） | 已补测 | 新增场景 15：qa_kb 对 idx=0 的 hit 计数 + kb.search 独立旁证 |
| D8 | read_doc 抛异常时「块偏移」校验 0 块仍判 True（静默通过） | 仍未覆盖 | 需要注入 kb.read_doc 抛错后再跑 verify_kb（同属 R1）；本轮先由场景 13 覆盖同类的 embed 路径 |

**仍剩 2 条未覆盖**：D1（引用 span 全局坐标系回推）、D8（read_doc 抛异常时偏移校验静默通过）——
都要等开发按 R1 / R6 落定实现口径后再补断言，避免测试先于口径写死。
