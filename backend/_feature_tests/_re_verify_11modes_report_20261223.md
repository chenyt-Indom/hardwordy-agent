# G2 任务 A —— 俄罗斯方块 11 模式 R/E 实测报告（2026-12-23）

结论：**11 模式 R（倒流）/ E（道具·冰冻）全部可用；order / cascade 专项通过；79/79 PASS（连跑 3 次均 79/79、exit=0）。** 未改任何产品源码。

- 实测脚本：`backend\_feature_tests\_re_verify_11modes_20261223.py`
- 完整输出：`backend\_feature_tests\_re_verify_11modes_20261223_out.txt`（112 行，79 PASS / 0 FAIL）

## 1. 11 模式 R/E 实测结果表（真实数据，来自本次运行）

| 模式 | 按R前 rewinds_left | 按R后 rewinds_left | 棋盘回滚 | 按E前 items | 按E后 items | freeze_timer |
|---|---|---|---|---|---|---|
| marathon | 3 | 3→2→1→0 | 是（S2/S1/S0 逐次一致） | 3 | 3→2→1→0 | 5.0 |
| sprint | 3 | 3→2→1→0 | 是 | 3 | 3→2→1→0 | 5.0 |
| battle | 3 | 3→2→1→0 | 是 | 3 | 3→2→1→0 | 5.0 |
| zen | 3 | 3→2→1→0 | 是 | 3 | 3→2→1→0 | 5.0 |
| daily | 3 | 3→2→1→0 | 是 | 3 | 3→2→1→0 | 5.0 |
| surge | 3 | 3→2→1→0 | 是 | 3 | 3→2→1→0 | 5.0 |
| combo | 3 | 3→2→1→0 | 是 | 3 | 3→2→1→0 | 5.0 |
| blitz | 3 | 3→2→1→0 | 是 | 3 | 3→2→1→0 | 5.0 |
| dungeon | 3 | 3→2→1→0 | 是 | 3 | 3→2→1→0 | 5.0 |
| **order** | 3 | 3→2→1→0 | 是 | 3 | 3→2→1→0 | 5.0 |
| **cascade** | 3 | 3→2→1→0 | 是 | 3 | 3→2→1→0 | 5.0 |

每模式（A0~A5，共 6 项 × 11 = 66 项）实测内容：
- A0 开局无快照按 R → toast「还没有可以倒流的落子」，rewinds_left 仍 3，不扣次数。
- A1 硬降 3 块（history=3）→ R ×3：`3->2->1->0`；每次棋盘签名等于 S2/S1/S0（回滚正确）；
  方块回到出生点（`piece.y==0`，kind 与快照一致）。依据：`core.py:984-1057`（`rewind()`，`rewinds_left -= 1` 在 1055，不在快照里，不会被回滚）。
- A2 R 到 0（history 已空）再按 R → toast「时间倒流次数用完了（每局 3 次）」，rewinds_left=0，棋盘不变，不异常。
- A3 rewinds=0 时再落一块（`lock()` 不再拍快照，`core.py:549`）→ 按 R 返回 False（直接调 `g.rewind()` 也是 False），棋盘不回滚，toast 同上。
- A4 R 到 0 后连按 100 次：耗时 0.0000s，rewinds=0，state=playing —— 不卡死 / 不死循环。
- A5 按 E：items `3->2->1->0->0`；第一次（freeze）后 `freeze_timer=5.0`；
  `tick(0.5)` → 4.5 且方块 y 不变（`core.py:447-450` 冰冻提前 return）；
  E@0 → toast「没有道具：消行会掉落道具」（`main.py:576-577`），`use_item()` 返回 None，不崩。

## 2. order / cascade 专项结论

### order（甜蜜订单，第 7 项 B1~B6 全 PASS）
- B1 构造底 4 行只缺第 2 列（竖 I 落第 2 列）→ 消 4 行：`lines=4 order_done=1 order_score=500 order_streak=1 game_over=False`。
- B2 R：`rewinds_left 3→2`，棋盘签名 == 落子前；`order_done=0 → order_score=0 → order_streak=0 → order_best_streak=0 → order_cards 与落子前逐字一致`（`core.py:1045-1050` 还原）。
  附注：R 后 `score=36`（=硬降距离分 18×2，快照在 `hard_drop()` 加分之后拍：`core.py:409→411`，属设计，不是回滚失败）。
- B3 倒流后重放同一块 → 订单再次完成：`done=1 score=500 lines=4`。
- B4 R 到 0：`2→1`（成功）→ `1` 且 history 空再按 R → toast「还没有可以倒流的落子」、次数不扣 → 落子 → R `1→0` → 落子 → R → toast「时间倒流次数用完了（每局 3 次）」、棋盘不回滚 → **不异常**。
- B5 E@0 → toast「没有道具：消行会掉落道具」，不崩。
- B6 R@0 连按 100 次：0.0000s，不卡死。

### cascade（连锁崩塌，第 8 项 C1~C5 全 PASS）
- C1 构造：底行 21 缺 4/5 列，第 19 行 0-3、6-9 列有块，O 块（x=4）落下 → 首层消 1 行 + 下砸再消 1 行：`chain=2 rows=1 lines=2 best=2 score=2140`。
- C2 R：`rewinds_left 3→2`，棋盘签名 == 落子前；`cascade_chain=0 cascade_rows=0 cascade_best=0 lines=0`（`core.py:1051-1053` 还原）；piece 为 O、y=0。
  附注：R 后 `score=40`（=20×2 硬降分，同 B2）。
- C3 倒流后重放同一块 → 连锁再次触发且与首次一致：`chain=2 rows=1 lines=2`。
- C4 R 到 0：同 B4 路径，`2→1 → (R@1 无快照 toast「还没有可以倒流的落子」) → 1→0 → R@0 toast「时间倒流次数用完了」`，不异常、不回滚。
- C5 E@0 → toast「没有道具：消行会掉落道具」，不崩。

## 3. 既有脚本对 order / cascade 的覆盖情况（已核实）

| 脚本 | 覆盖模式 | 是否含 order/cascade | 备注 |
|---|---|---|---|
| `docs\verify_RE_9modes_a1.py` | 9 个（marathon…dungeon） | **否**（源码中 0 行出现 order/cascade；stdout 9 行） | 本次重跑 exit=0，9 行输出与判据一致 |
| `_g2_skill_probe.py` | 28 PASS / 0 FAIL | **仅 2 项**：`[PASS] P5 order …`、`[PASS] P5 cascade …`（落子×2→R×2→E×2，仅 `3->2->1`） | 未覆盖：按到 0、R@0 返回 False/toast、E@0 toast、棋盘回滚、order/cascade 状态回滚、重放 |
| **本次 `_re_verify_11modes_20261223.py`** | 11 个 | **是**（每模式 A0~A5 + B/C 专项） | 79 PASS / 0 FAIL，连跑 3 次均 79/79 |

即：`verify_RE_9modes_a1.py` 没覆盖新两模式；`_g2_skill_probe.py` 只做了基线（各 1 项）。缺口已由本次脚本补测。

## 4. exe 时间戳证据（本次 `os.stat` 实测）

| 文件 | 大小 | mtime |
|---|---|---|
| main.py | 94,848 B | 2026-12-23 **20:20:33** |
| core.py | 55,235 B | 2026-12-23 **20:24:15** |
| dist\CandyTetris.exe | 29,033,500 B（27.69 MB） | 2026-12-23 **20:31:59** |
| dist\CandyTetris_old.exe | 29,016,060 B（27.67 MB） | 2026-12-23 13:16:10 |

- exe(20:31:59) − main.py(20:20:33) = **+686 秒**；exe − core.py(20:24:15) = **+464 秒** → exe 晚于两份源码最后修改 ✅
- 大小写的是 29.0 MB（十进制 29,033,500 B / 27.69 MiB）；旧版 exe 仍在（13:16）。

## 5. 实测命令与关键输出

```
C:\Users\19853\AppData\Local\Programs\Python\Python314\python.exe ^
  D:\local-multimodal-src\backend\_feature_tests\_re_verify_11modes_20261223.py
→ exit= 0
→ [PASS] A1 order     R 次数 3->2->1->0 | 棋盘回滚 [True, True, True] | 方块回出生点 [True, True, True] history=3
→ [PASS] A1 cascade   R 次数 3->2->1->0 | 棋盘回滚 [True, True, True] | 方块回出生点 [True, True, True] history=3
→ [PASS] A4 cascade   R@0 连按 100 次：0.0000s，不卡死/不死循环，rewinds=0，state=playing
→ [PASS] A5 order     E: items 3->2->1->0->0 | freeze 0.0->5.0(tick)->4.5 | E@0 toast='没有道具：消行会掉落道具'
→ [PASS] B1 order 落竖 I 消 4 行：lines=4 order_done=1 order_score=500 order_streak=1 game_over=False
→ [PASS] B2 order 按 R 后：rewinds=2 棋盘回滚=True 订单状态回滚=True（done=0 score=0 streak=0 cards同=True）
→ [PASS] B3 order 倒流后重放同一块：仍能完成订单 done=1 score=500
→ [PASS] C1 cascade 落 O 触发连锁：chain=2 rows=1 lines=2 best=2 score=2140
→ [PASS] C2 cascade 按 R：rewinds=2 棋盘回滚=True chain=0 rows=0 best=0 lines=0
→ [PASS] C3 cascade 倒流后重放同一块：chain=2 rows=1 lines=2（与首次一致）
→ === 汇总：共 79 项，PASS 79，FAIL 0 ===
→ RE 11-MODE VERIFY: ALL PASS
```

重跑两次（含随机种子变化）：同样 `PASS 79 FAIL 0 / exit 0`。

```
C:\Users\19853\AppData\Local\Programs\Python\Python314\python.exe docs\verify_RE_9modes_a1.py
→ exit=0，9 行（marathon…dungeon）
C:\Users\19853\AppData\Local\Programs\Python\Python314\python.exe _g2_skill_probe.py
→ exit=0，PASS 28 FAIL 0（其中 order/cascade 仅 P5 两项）
```

## 6. 观察 / 备注（非缺陷）

1. **toast 分支顺序**：`rewinds_left<=0` 判在「history 空」之前（`main.py:564-567`）——次数用完后再按 R，一律提示「时间倒流次数用完了（每局 3 次）」（即使 history 空）。「还没有可以倒流的落子」只在 `rewinds_left>0 且 history 空` 时出现（开局 / 倒流完一次后未落子）。属预期文案，已按实际表现断言。
2. **R 后 score 非 0**：`hard_drop()` 先加硬降距离分再 `lock()` 拍快照（`core.py:409→411`），所以倒流后 score 回到「含硬降分」的快照值（order 例 36、cascade 例 40）；消行/订单/连锁得的分都正确回滚。
3. **pending_pick（dungeon 三选一）期间 R/E 被 `game_key` 吞掉**（`main.py:308-316`）——既有设计（`_g2_skill_probe.py` P3 已记录），本次未改。
4. daily 模式 `start_game("daily")` 实际建的是 `TetrisGame("marathon", seed=当天)`（`main.py:512-513`），R/E 行为与 marathon 一致，实测数据也一致。
