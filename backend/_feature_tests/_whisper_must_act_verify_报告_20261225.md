# 验证报告：老板中途指令「只回话、不动手 → 退回一轮」兜底

- 验证人：验证员（测试验证员）
- 日期：2026-12-25
- 项目根：`D:\local-multimodal-src`（Python 3.14.4）
- 被测改动：`backend/main.py`（本地 `/api/chat` 通道，约 9965 / 10029 / 10625-10643 行）与 `backend/deepseek_client.py`（云端 `chat_stream_with_tools`，约 1064-1075 行）
- 验证员本轮**未改任何源文件**（只新建 1 个测试脚本 + 本报告）

## 一、结论一览

| # | 场景 | 实测结果 |
|---|---|---|
| 1 | 已有回归 `test_whisper_must_act_20261225.py`（3 条） | **PASS** — EXIT 0，`ALL PASS` |
| 2a | 场景 A：steer 注入后模型只回正文、不调工具 → 再发 1 次请求，且第 2 次请求 messages 带「没调用任何工具」提示 | **PASS** |
| 2b | 场景 B：steer 注入后模型调了工具 → 不退回兜底轮 | **PASS** |
| 2附 | A2 只兜一次（nudged 上限）／C 无 steer 不误触发／D 本地通道兜底块静态在位 | **PASS** |
| 3 | `py_compile` `backend/main.py`、`backend/deepseek_client.py`、新脚本 | **OK** |

## 二、测试脚本路径

1. 已有回归（未改）：
   `D:\local-multimodal-src\backend\_feature_tests\test_whisper_must_act_20261225.py`
2. 本次新建的独立验证脚本：
   `D:\local-multimodal-src\backend\_feature_tests\test_whisper_must_act_verify_20261225.py`
   （与已有回归互相独立，不 import 它、不复用它的假流；用假 SSE `resp.iter_lines` 逐条吐 `data: {...}`，monkeypatch `deepseek_client._session`，走真实的 `chat_stream_with_tools()` 解析和轮次代码）

### 场景与断言

- **A**：steer 第 1 次返回指令，模型回复纯正文 → 断言 `len(payloads) == 2`（原轮 + 兜底 1 轮）；断言第 2 次请求 messages 含「没调用任何工具」「只回了一句话」；断言第 1 次请求不含该提示；断言第 2 次请求里该提示只 1 次；断言第 1 轮 assistant 正文被补进历史；断言出现「动手办」note。
- **A2**：steer 始终有内容（`max_rounds=3`）→ 断言 3 次请求，各请求历史里兜底消息条数 == `[0, 1, 1]`（只兜一次，不会每次重复）。
- **B**：steer 收到后 SSE 吐 tool_calls（`web_search`，arguments 分 2 片拼）→ 断言 executor 被调 1 次且参数正确；断言 `len(payloads) == 2`（工具轮 + 正常续轮）；断言第 2 次请求里是 `role=tool` 回填 + `assistant.tool_calls`，**全历史不含「没调用任何工具」**，也无「动手办」note。
- **C**：无 steer 的纯文本回复 → 断言只 1 次请求、无兜底提示。
- **D**：静态检查 `main.py` 的本地通道兜底块（`_whisper_armed` / `_whisper_nudge_done` / `round_msg["content"].strip()` / `len(used_tools) == _tools_before_round` / `content_reset` / 「只回了一句话」+「没调用任何工具」）齐全，`_whisper_armed ... continue` 块内四样都在。

## 三、真实命令输出摘录

### 1) 已有回归测试（cwd=`D:\local-multimodal-src`）

命令：`python backend\_feature_tests\test_whisper_must_act_20261225.py`

```
EXIT: 0
PASS 云端通道：中途指令只回话 → 退回一轮逼它调工具
PASS 云端通道：没中途指令不误触发
PASS 本地通道：兜底代码在位
ALL PASS
```
stderr 摘录：
```
[ds] 本轮 finish=stop 正文=9 字 工具=0 个 尾='收到！这条我接下。'
[ds] 本轮 finish=stop 正文=9 字 工具=0 个 尾='收到！这条我接下。'
[ds] 本轮 finish=stop 正文=9 字 工具=0 个 尾='收到！这条我接下。'
```

### 2) 本次新建的独立验证脚本

命令：`python backend\_feature_tests\test_whisper_must_act_verify_20261225.py`

```
EXIT: 0
PASS A：只回话不动手 → 退回 1 轮，第 2 次请求带「没调用任何工具」提示（共 2 次请求）
PASS A2：steer 持续有内容时，兜底提示也只推 1 次（各请求历史条数=[0, 1, 1]，_steer_nudged 上限生效）
PASS B：收到 steer 后调了工具 → 不退回兜底轮（2 次请求 = 工具轮 + 正常续轮）
PASS C：无 steer 的纯文本回复 → 只 1 次请求，不误触发
PASS D：本地通道 /api/chat 兜底块结构在位（条件齐全 + 只兜一次 + 撤回正文）
ALL PASS (verify 20261225)
```
stderr 摘录：
```
[ds] 本轮 finish=stop 正文=10 字 工具=0 个 尾='收到！这条我接下了。'
[ds] 本轮 finish=stop 正文=10 字 工具=0 个 尾='收到！这条我接下了。'
[ds] 本轮 finish=stop 正文=10 字 工具=0 个 尾='收到！这条我接下了。'
[ds] 本轮 finish=stop 正文=10 字 工具=0 个 尾='收到！这条我接下了。'
[ds] 本轮 finish=stop 正文=10 字 工具=0 个 尾='收到！这条我接下了。'
[ds] 本轮 finish=tool_calls 正文=0 字 工具=1 个 尾=''
[ds] 本轮 finish=stop 正文=14 字 工具=0 个 尾='查好了：广州今天晴，22℃。'
[ds] 本轮 finish=stop 正文=7 字 工具=0 个 尾='这是普通回答。'
```

### 3) py_compile

```
EXIT: 0
COMPILE OK: backend\main.py
COMPILE OK: backend\deepseek_client.py
COMPILE OK: backend\_feature_tests\test_whisper_must_act_verify_20261225.py
```

## 四、过程中出现过的失败（测试脚本自身问题，已修，不是产品缺陷）

- 首跑失败位置：`test_whisper_must_act_verify_20261225.py` 第 151 行（当时版本，A2 场景）
  `AssertionError: A2 失败：兜底提示在全部请求里出现 2 次（应只 1 次）`
- 原因：A2 的断言写法有误——把「请求历史累积」也计入，第 3 次请求的 messages 原样带着第 2 次就已有的那一条兜底消息，字符串累加得 2；逐条统计各请求历史里的兜底消息条数实为 `[0, 1, 1]`，正是「只兜一次」。
- 修法：断言改成数「每条 payload 的 messages 里 role=user 且含「没调用任何工具」的条数」== `[0, 1, 1]`，第 3 次请求（最后一轮）里 == 1 条。改后重跑 **EXIT 0，ALL PASS**。

## 五、遗留观察（本轮不改，主智能体确认）

1. 云端通道 `backend/deepseek_client.py` 第 1064-1075 行的兜底块没发 `content_reset`；本地通道 `backend/main.py` 10632-10635 行有（`{"message": {"content_reset": True}}`）。`main.py` 13476-13478 行的 DeepSeek 消费端只 `_ACC.append(val)` 不清空 → 走 DeepSeek 通道时，第一轮「只回话」那句正文会留在流/全量正文里，再叠加第二轮兜底后的回答。（复核员同查；主智能体：本轮不改，记入遗留。）
2. 本地/云端两处兜底的触发都要求 `content_buf` 非空（必须真回了一句正文才兜）：若模型「无正文 + 无工具」则该兜底不触发（设计边界，未改代码）。

## 六、改动边界

- 收尾时 `git status --porcelain`：
  ```
   M backend/_feature_tests/_eid_card_out_utf8.txt
   M backend/deepseek_client.py
   M backend/main.py
   M canvas_artifacts.json
  ?? backend/_feature_tests/test_whisper_must_act_20261225.py
  ?? backend/_feature_tests/test_whisper_must_act_verify_20261225.py
  ```
- 验证员只新增 `test_whisper_must_act_verify_20261225.py` 与本报告；未改 `backend/main.py` / `backend/deepseek_client.py`。
  mtime 佐证：`main.py` 05:42:33、`deepseek_client.py` 05:44:17，均早于本脚本（05:52:52）。
