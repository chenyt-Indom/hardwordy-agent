# 俄罗斯方块「后台一直有音乐在响」残留路径排查结论

- 排查时间：2026-12-23 21:1x
- 项目：`D:\local-multimodal-src\data\workspace\candy-tetris`
- 探针脚本：`backend\_feature_tests\_music_residue_probe_20261223.py`（无头实跑，**未改任何生产源码、未动真实存档**）
- 探针输出：`backend\_feature_tests\_music_residue_probe_20261223_out.txt`（25 项断言 ALL PASS）

---

## 0. 结论先行

1. **退出路径没有残留**：正常退出（点 X / 主菜单 Esc）会走 `main.py:204-212` 的收尾 → `audio.close()` → `pygame.quit()`，
   实测 `pygame.mixer.get_init() is None`（mixer 已 deinit），`tasklist` 也没有残留的 `CandyTetris.exe` 进程。
2. **`toggle`（M 键 / 设置页开关）之后是真的停**：实测 `bgm.get_num_channels()` 从 1 变 0，并立刻写盘；重启（新建 App）后声道数仍为 0。
3. **「还在响」的主因 = 默认开着**：`music_on` 默认 `True`（`storage.py:25`），
   而且 **exe 读的是它自己的 `dist\savedata\save.json`，那份存档里根本没有 `music_on` 键（19:42 的老格式）→ 按默认 `True` 处理 → 20:31 的新 exe 首次启动照样响**。
   项目根那份 `savedata\save.json` 的 `music_on` 是 `true`（也不是 exe 读的那份）。
4. **20:31 的 exe 确实带了 M 键开关**：内嵌 main 代码对象与当前 `main.py` 的编译签名完全一致（`84f9654fd23e7663…`），并且包含 `music_on / toggle_music / apply_music_state / toggle_setting` 与「音乐开/关（BGM）」「音乐：已关闭（BGM 已停）」文案。
5. **仍有 4 条「还会听到音乐」的路径**（均非"退出不停 mixer"，属遗留/设计边界）：失焦/最小化照常播（最像「后台在响」）、对局中按 M 无效、旧 exe `CandyTetris_old.exe` 无开关且会抹掉 `music_on`、崩溃异常时不走退出清理。详见 §2。

---

## 1. 逐项核查

### 1.1 退出路径：真的把 mixer 停掉了吗？—— 停了

| 位置 | 原文 | 说明 |
|---|---|---|
| `main.py:196-203` | `def run(self):  while self.running: ...` | 主循环 |
| `main.py:204-212` | `try: storage.save(self.save) ... self.audio.close() ... pygame.quit()` | 循环结束后的收尾：存盘 → audio.close → pygame.quit |
| `main.py:218-219` | `if ev.type == pygame.QUIT: self.running = False` | 关窗口 → 结束循环 → 走上面收尾 |
| `main.py:273-274` | `if k == pygame.K_ESCAPE: self.running = False` | 主菜单 Esc 退出，同一条收尾 |
| `audio.py:247-252` | `def close(self): try: if self.ok and self.bgm is not None: self.bgm.stop() except Exception: pass` | **只 `bgm.stop()`，没有 `mixer.quit()`** |
| `main.py:212` | `pygame.quit()` | 紧随其后调用 → 整个 pygame（含 mixer）deinit |

**无头实测（探针 F / G / H / N）**

```
--- F. 退出路径：post QUIT → app.run() 走完 ---
准备：music_on=True  声道数=1
run() 返回后: running=False  mixer.get_init()=None  声道数=<error: mixer not initialized>
[PASS] 退出后 mixer 已 deinit（pygame.mixer.get_init() is None）

--- G. 只调 audio.close()（不 pygame.quit）---
audio.close() 后: 声道数=0  mixer.get_init()=(44100, -16, 2)  _bgm_playing=True
[PASS] audio.close() → BGM 声道数 0（bgm.stop 生效）
[PASS] audio.close() 只 stop 了 bgm，没有 mixer.quit（mixer 仍 init）
再 pygame.quit() 后: mixer.get_init()=None
[PASS] 再 pygame.quit() → mixer deinit

--- H. 直接 pygame.quit()（不 audio.close）---
pygame.quit() 后: mixer.get_init()=None
[PASS] 不调 audio.close、只 pygame.quit() 也能把 mixer 关掉

--- N. 当前有没有残留的 CandyTetris.exe 进程 ---
tasklist 含 candy/tetris 的行数 = 0
[PASS] 当前没有残留的 CandyTetris.exe 进程
```

**结论**：正常退出不会残留声音，也不会残留进程。
补充两点（无实际影响，但可加固）：
- `audio.close()` 自己没调 `pygame.mixer.quit()`，是靠 `main.py:212` 的 `pygame.quit()` 兜底；`audio.close()` 也没把 `_bgm_playing` 置 False（G 段实测 `_bgm_playing=True`）。
- `run()` 的 `while` 循环**没有 try/finally**：若 `handle_events/update/draw` 抛异常，`main.py:204-212` 会被跳过（不 `audio.close()`、不 `pygame.quit()`）；PyInstaller 窗口模式异常弹框期间进程仍存活 → mixer 没退 → BGM 会继续响到对话框被点掉。（推测路径，未实跑崩溃）

### 1.2 save.json 现状

**项目 `savedata\save.json`（21:1x 读取，mtime 2026-12-23 20:26:37 / 7913 B）**
```json
{"keys": {"left": "K_LEFT", "right": "K_RIGHT", "down": "K_DOWN", "hard": "K_SPACE", "cw": "K_UP", "ccw": "K_z", "hold": "K_c", "pause": "K_ESCAPE", "rewind": "K_r"}, "music": 0.35, "sfx": 0.7, "music_on": true, "shake": true, "vpad": false, "name": "玩家", "skin": "candy", "rewind": true, "ghost": false, "powerups": true, "beat": true, "events": true, "coach": true}
```
→ **`music_on: true`（开着）**

**exe 自己读的 `dist\savedata\save.json`（mtime 2026-12-23 19:42:09 / 5181 B）**
```json
{"keys": {"left": "K_LEFT", "right": "K_RIGHT", "down": "K_DOWN", "hard": "K_SPACE", "cw": "K_UP", "ccw": "K_z", "hold": "K_c", "pause": "K_ESCAPE", "rewind": "K_r"}, "music": 0.35, "sfx": 0.7, "shake": true, "vpad": false, "name": "玩家", "skin": "candy", "rewind": true, "ghost": true, "powerups": true, "beat": true, "events": true, "coach": true}
```
→ **没有 `music_on` 键**（13 个设置项 vs 项目那份 14 个）→ `main.py:592` `settings.get("music_on", True)` → **默认 True → 开机就响**。

> 原因：`storage.save_dir()` 在 frozen 时用 `Path(sys.executable).parent / "savedata"`（exe 同级的 `dist\savedata`），**不是**项目根的 `savedata\`。
> 所以：项目根 `savedata\save.json` 里的 `music_on: true` 管不到 exe；exe 用的是 `dist\savedata\save.json`。

### 1.3 20:31 的 exe 是否带 M 键开关 —— 带了

从 `CandyTetris.exe` 的 PyInstaller CArchive 中取出内嵌 `main` 代码对象（zlib+marshal）比对：

```
CandyTetris.exe: 内嵌 main 代码对象含 music_on=True  toggle_music=True  apply_music_state=True  toggle_setting=True
[PASS] 20:31 exe 内嵌 main 含 music_on / toggle_music / apply_music_state
[PASS] 20:31 exe 内嵌 main 含设置页开关文案「音乐开/关（BGM）」与停播 toast 文案
exe main 代码签名 84f9654fd23e7663…  当前 main.py 编译签名 84f9654fd23e7663…  一致=True
[PASS] 20:31 exe 内嵌 main 与当前 main.py 源码编译结果完全一致（含 20:20 的 M 键改动）
exe 内嵌 audio.close co_names = ('ok', 'bgm', 'stop', 'Exception')
[PASS] exe 内嵌 audio 模块与当前 audio.py 一致（close 里只有 bgm.stop、无 mixer.quit）
```

另：`main.py` mtime 20:20:33 < exe mtime 20:31:59；exe 29,033,500 B。
对照旧包：`dist\CandyTetris_old.exe`（13:16:10，29,016,060 B）内嵌 main **没有** `music_on / toggle_music`。

### 1.4 失焦 / 最小化时 BGM 是否照常播 —— 照常播

`main.py` 全文没有 `WINDOWFOCUSLOST / WINDOWMINIMIZED / ACTIVEEVENT` 任何处理（grep 0 命中），`stop_bgm()` 只在 `apply_music_state()`（`main.py:594-599`）里被调，而它只在 `__init__`（178 行）与两个开关动作（604 / 1720 行）里被调。

**无头实测（探针 I）**
```
--- I. 失焦 / 最小化 ---
投递 WINDOWFOCUSLOST / WINDOWMINIMIZED 后: 声道数=1  _bgm_playing=True  running=True
[PASS] 失焦 / 最小化后 BGM 照常播（声道数仍 1，无人处理焦点事件）
```

### 1.5 其余开关路径实测（探针 B/C/D/E/J）

```
--- B. 启动（存档 music_on=True）---
audio.ok=True  settings.music_on=True  bgm 声道数=1  _bgm_playing=True
--- C. 主菜单按 M 键 ---
按 M 后: music_on=False  声道数=0  toast='音乐：已关闭（BGM 已停）'
[PASS] 按 M 关掉后立即落盘：save.json 里 music_on=false
再按 M 后: music_on=True  声道数=1
--- D. 设置页「音乐开/关（BGM）」开关 ---
[PASS] 设置页画出了音乐开关那一行（Rect(670,298,480,56) 在 buttons 里）
点一下: music_on=False  声道数=0
--- E. 关掉后「重启」（新建 App）---
新 App: music_on=False  声道数=0  _bgm_playing=False
--- J. 对局中按 M ---
对局中按 M: 前 (True, 1) → 后 (True, 1)
[PASS] 对局中按 M 不生效（M 只在主菜单 state=='menu' 才处理）
```

---

## 2. 仍然存在的「还会响」路径

| # | 路径 | 触发条件 | 依据 | 是 bug？ | 最小修复建议 |
|---|---|---|---|---|---|
| 1 | **默认开着 + exe 存档无 `music_on` 键** | 20:31 新 exe 首次启动（`dist\savedata\save.json` 没有该键 → 默认 True） | `storage.py:25` `"music_on": True`；`main.py:592` `.get("music_on", True)`；`dist\savedata\save.json` 无此键 | 不是（设计上默认开） | 用户按一次 M 或点设置页开关即落盘，之后永久生效 |
| 2 | **最小化 / 失焦不停** | 把窗口最小化或切到别的窗口 → BGM 照常播（实测声道数 1） | `main.py:215-231` `handle_events` 没有焦点事件分支；`stop_bgm()` 只在 594-599 调用 | 是（「后台在响」的典型来源） | 在 `handle_events` 加 `WINDOWFOCUSLOST → audio.stop_bgm()`、`WINDOWFOCUSGAINED → apply_music_state()`（约 4 行，见 §3） |
| 3 | **对局中 / 暂停中按 M 无效** | 进游戏后按 M 无反应（M 只在 `state=="menu"` 处理） | `main.py:272` `if self.state == "menu":` → `283-284 elif k == pygame.K_m: self.toggle_music()` | 是（体验缺口） | 在 `main.py:271` `k = ev.key` 之后加 3 行：`if k == pygame.K_m and self.state in ("menu","playing","paused"): self.toggle_music(); return`（`draw_toast` 在 936 行所有状态都画，提示可见） |
| 4 | **旧 exe `dist\CandyTetris_old.exe`（13:16）无开关、且会抹掉 `music_on`** | 有人双击旧 exe → 它没有 `music_on`（`start_bgm` 无条件）；它的 `storage.load()` 不认 `music_on`（实测读 `{music_on: False}` 出来没有这个键）→ 旧版一存盘，`music_on` 就丢了 → 新 exe 再读又回默认 True | 探针 L / M：`旧 storage.load() 读 {music_on: False} → 结果里有 music_on 吗: False \| settings keys = ['keys','music','sfx',...]` | 是（真残留） | 把 `dist\CandyTetris_old.exe` 移出 dist（或改名带 `.bak`）；不能靠改代码解决 |
| 5 | **崩溃异常时跳过退出清理** | `run()` 循环内抛异常（未捕获）→ 跳过 204-212 → 不 `audio.close()` / 不 `pygame.quit()`；PyInstaller 弹错误框期间进程还活着 → BGM 继续响 | `main.py:196-212` 的 `while` 没有 try/finally | 边缘（推测，未实跑崩溃） | 给 `run()` 的循环包 `try: while ... finally: <204-212 的收尾>`（或把 `main()` 改成 `try: app.run() finally: app.audio.close(); pygame.quit()`，约 6 行） |
| 6 | `audio.close()` 不 `mixer.quit()`、不重置 `_bgm_playing` | 只调 close 不调 `pygame.quit()` 时 mixer 仍 init（实测 G） | `audio.py:247-252` | 否（正常退出紧跟 `pygame.quit()`） | 可选：`close()` 里补 `pygame.mixer.quit()` 与 `self._bgm_playing = False` |

> 说明：§2 的修复建议**没有动生产源码**（任务要求"先报告"；而且改源码不重打包 exe 也不会生效）。批复后可按上面行号改。

---

## 3. 给用户的「关音乐」步骤（3 种，任选其一）

1. **主菜单按 M**（`main.py:283-284`，仅主菜单有效）
   - 按一下：toast 显示「音乐：已关闭（BGM 已停）」，立刻写进 `save.json`，下次启动不响；再按一下恢复。
   - ⚠️ 对局中 / 暂停中按 M **无效**（M 只在主菜单生效）。回到主菜单再按。
2. **设置页开关**：主菜单 → 设置 → 找到「**音乐开/关（BGM）**」那一行 → 点一下变「关」→ 立刻生效并写盘（`main.py:1699 / 1715-1725`）。
3. **改 save.json**（先退出游戏，否则退出时会被写回）：
   - 用 exe 玩：改 `D:\local-multimodal-src\data\workspace\candy-tetris\dist\savedata\save.json`，
     在 `"settings"` 里加 `"music_on": false`（该文件现在**没有**这个键，需要新增，注意前后逗号）。
   - 用源码 `python main.py` 玩：改 `...\candy-tetris\savedata\save.json`，把 `"music_on": true` 改成 `false`（现在就是 true）。
   - **两份不是同一份**：exe 用的是 exe 同级的 `dist\savedata\save.json`。
4. **别双击 `dist\CandyTetris_old.exe`**（13:16 的旧包，没有音乐开关）。
