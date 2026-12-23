# -*- coding: utf-8 -*-
"""俄罗斯方块「后台一直有音乐在响」残留路径排查探针（2026-12-23）

全程无头（SDL_VIDEODRIVER=dummy + SDL_AUDIODRIVER=dummy），并把 storage.save_dir
指向临时目录（拷贝一份真实 save.json），**不会改动 savedata/save.json**。

覆盖：
  A. 存档现状：项目 savedata/save.json 与 exe 自己的 dist/savedata/save.json 里 music_on 的值
  B. 启动：music_on=True → BGM 声道数 1
  C. 主菜单按 M → 停（声道数 0）/ 再按 → 起（声道数 1）
  D. 设置页「音乐开/关（BGM）」开关 → 停 / 起
  E. 关掉后「重启」（新建 App）→ 不响
  F. 退出路径：post QUIT → app.run() 走完 → pygame.mixer.get_init() is None（mixer 已退出）
  G. 只 audio.close()：声道数 0，但 mixer 仍 init（close 里没有 mixer.quit）
  H. 直接 pygame.quit()（不 audio.close）→ mixer 也 deinit
  I. 失焦 / 最小化事件 → BGM 照常响（声道数 1）
  J. 对局中按 M → 不生效（M 只在主菜单）
  K. 20:31 的 exe：内嵌 main 代码对象含 music_on / toggle_music / 设置页开关文案，
     且与当前 main.py 编译签名一致；内嵌 audio.close 只有 stop、无 mixer.quit
  L. 旧 exe（CandyTetris_old.exe，13:16）没有 music_on 开关
  M. 旧 exe 的 storage.load() 不认 music_on → 它会把这个键丢掉（新 exe 再开又变默认「开」）
  N. 当前没有残留的 CandyTetris.exe 进程

用法：python _music_residue_probe_20261223.py
"""
import hashlib
import json
import marshal
import os
import pathlib
import shutil
import struct
import subprocess
import sys
import tempfile
import types
import zlib

os.environ["SDL_VIDEODRIVER"] = "dummy"
os.environ["SDL_AUDIODRIVER"] = "dummy"

HERE = os.path.dirname(os.path.abspath(__file__))
BASE = r"D:\local-multimodal-src\data\workspace\candy-tetris"
sys.path.insert(0, BASE)

import pygame  # noqa: E402

import main as m  # noqa: E402
import storage  # noqa: E402

FAIL = []
LINES = []


def say(msg=""):
    print(msg)
    LINES.append(msg)


def check(cond, name, extra=""):
    tag = "PASS" if cond else "FAIL"
    if not cond:
        FAIL.append(name)
    say(f"[{tag}] {name}" + (f"   << {extra}" if extra else ""))


def ch(app):
    try:
        return app.audio.bgm.get_num_channels() if app.audio.bgm is not None else -1
    except Exception as e:  # mixer 已 quit 时 get_num_channels 会抛 pygame.error
        return f"<{type(e).__name__}: {e}>"


def kdown(k):
    return pygame.event.Event(pygame.KEYDOWN, key=k, unicode="", mod=0)


# ---------------------------------------------------------------- exe 解析
def read_carchive(exe_path):
    data = open(exe_path, "rb").read()
    magic = b"MEI\x0c\x0b\x0a\x0b\x0e"
    idx = data.rfind(magic)
    assert idx >= 0, "找不到 PyInstaller cookie"
    pkg_len, toc_off, toc_len, pyvers = struct.unpack("!IIII", data[idx + 8: idx + 24])
    start = idx + 88 - pkg_len
    toc = data[start + toc_off: start + toc_off + toc_len]
    pos = 0
    ent = {}
    while pos < len(toc):
        esize, doff, dlen, ulen, cflag, tcode = struct.unpack("!iIIIBc", toc[pos: pos + 18])
        name = toc[pos + 18: pos + esize].rstrip(b"\x00").decode("utf-8", "replace")
        ent[name] = (tcode.decode(), doff, dlen, ulen)
        pos += esize
    return data, start, ent


def pyz_module_code(data, start, ent, modname):
    """从 PYZ 里取出某个模块的代码对象。"""
    zname = [k for k, v in ent.items() if v[0] == "z"][0]
    _, poff, plen, _ = ent[zname]
    pyz = data[start + poff: start + poff + plen]
    tocpos = struct.unpack("!I", pyz[8:12])[0]
    toc_d = {x[0]: x for x in marshal.loads(pyz[tocpos:])}
    _, moff, mlen = toc_d[modname][1]
    return marshal.loads(zlib.decompress(pyz[moff: moff + mlen]))


def code_sig(c):
    h = hashlib.sha256()
    h.update(c.co_code)
    h.update(repr(c.co_names).encode())
    h.update(repr([x for x in c.co_consts if not isinstance(x, types.CodeType)]).encode())
    for s in [x for x in c.co_consts if isinstance(x, types.CodeType)]:
        h.update(code_sig(s).encode())
    return h.hexdigest()


def all_names_and_strs(c, out):
    out.update(c.co_names)
    out.update([x for x in c.co_consts if isinstance(x, str)])
    for x in c.co_consts:
        if isinstance(x, types.CodeType):
            all_names_and_strs(x, out)
    return out


def find_code(c, name, acc):
    for x in c.co_consts:
        if isinstance(x, types.CodeType):
            if x.co_name == name:
                acc.append(x)
            find_code(x, name, acc)
    return acc


def inspect_exe(exe_path):
    """返回 (main 代码对象, 其全部名字+字符串集合, (data, start, ent))。"""
    data, start, ent = read_carchive(exe_path)
    _, doff, dlen, _ = ent["main"]
    co = marshal.loads(zlib.decompress(data[start + doff: start + doff + dlen]))
    return co, all_names_and_strs(co, set()), (data, start, ent)


# ---------------------------------------------------------------- 主流程
def main():
    say("=" * 78)
    say("俄罗斯方块 · 「后台一直有音乐在响」残留路径排查探针  (2026-12-23)")
    say("=" * 78)

    # ---------- A. 存档现状
    say("\n--- A. 存档现状 ---")
    real_save = os.path.join(BASE, "savedata", "save.json")
    d_real = json.loads(open(real_save, encoding="utf-8").read())
    st_real = d_real.get("settings", {})
    say(f"项目 savedata/save.json : settings.music_on = {st_real.get('music_on', '<缺失>')!r}")
    check(st_real.get("music_on") is True, "项目 savedata/save.json → music_on 存在且为 true（默认开着）")

    exe_save = os.path.join(BASE, "dist", "savedata", "save.json")
    d_exe = json.loads(open(exe_save, encoding="utf-8").read())
    st_exe = d_exe.get("settings", {})
    has_key = "music_on" in st_exe
    say(f"exe 自己的 dist/savedata/save.json : 有 music_on 键? {has_key} → "
        f"{st_exe.get('music_on', '<缺失>')!r}（缺失时按默认 True）")
    check(not has_key, "exe 自己的存档里没有 music_on 键（老格式）→ exe 启动时默认按「开」处理")

    # ---------- 临时存档目录（拷一份真实 save.json，避免动到真存档）
    tmp = tempfile.mkdtemp(prefix="music_residue_")
    shutil.copy(real_save, os.path.join(tmp, "save.json"))
    orig_save_dir = storage.save_dir
    storage.save_dir = lambda: pathlib.Path(tmp)

    # ---------- B. 启动
    say("\n--- B. 启动（存档 music_on=True）---")
    app = m.App()
    say(f"audio.ok={app.audio.ok}  settings.music_on={app.settings.get('music_on')}  "
        f"bgm 声道数={ch(app)}  _bgm_playing={app.audio._bgm_playing}")
    check(app.audio.ok and ch(app) == 1, "启动后 BGM 真的在播（声道数 1）")

    # ---------- C. 主菜单按 M
    say("\n--- C. 主菜单按 M 键 ---")
    app.state = "menu"
    app.on_keydown(kdown(pygame.K_m))
    say(f"按 M 后: music_on={app.settings.get('music_on')}  声道数={ch(app)}  toast={app.toast[0]!r}")
    check(app.settings["music_on"] is False and ch(app) == 0, "主菜单按 M → music_on=False，BGM 声道数 0")
    disk = json.loads(open(os.path.join(tmp, "save.json"), encoding="utf-8").read())["settings"]
    check(disk.get("music_on") is False, "按 M 关掉后立即落盘：save.json 里 music_on=false")
    app.on_keydown(kdown(pygame.K_m))
    say(f"再按 M 后: music_on={app.settings.get('music_on')}  声道数={ch(app)}")
    check(app.settings["music_on"] is True and ch(app) == 1, "再按 M → 开，BGM 声道数 1")

    # ---------- D. 设置页开关
    say("\n--- D. 设置页「音乐开/关（BGM）」开关 ---")
    app.goto("settings")
    app.draw()
    row = None
    for rect, cb in app.buttons:
        if rect == pygame.Rect(670, 298, 480, 56):
            row = cb
    check(row is not None, "设置页画出了音乐开关那一行（Rect(670,298,480,56) 在 buttons 里）")
    if row is not None:
        row()
        say(f"点一下: music_on={app.settings.get('music_on')}  声道数={ch(app)}")
        check(app.settings["music_on"] is False and ch(app) == 0, "设置页点开关 → music_on=False，BGM 声道数 0")
        disk = json.loads(open(os.path.join(tmp, "save.json"), encoding="utf-8").read())["settings"]
        check(disk.get("music_on") is False, "设置页关掉也立即落盘 music_on=false")
        # 保持关闭状态，进入 E（重启）
    else:
        app.toggle_setting("music_on")
    app.state = "menu"

    # ---------- E. 关掉后重启（新建 App）
    say("\n--- E. 关掉后「重启」（新建 App）---")
    app2 = m.App()
    say(f"新 App: music_on={app2.settings.get('music_on')}  声道数={ch(app2)}  _bgm_playing={app2.audio._bgm_playing}")
    check(app2.settings.get("music_on") is False and ch(app2) == 0, "重启后不响（声道数 0）")

    # ---------- F. 退出路径
    say("\n--- F. 退出路径：post QUIT → app.run() 走完 ---")
    app3 = m.App()   # 此时存档 music_on=False → 先按 M 打开音乐
    app3.state = "menu"
    app3.on_keydown(kdown(pygame.K_m))
    say(f"准备：music_on={app3.settings.get('music_on')}  声道数={ch(app3)}")
    pygame.event.post(pygame.event.Event(pygame.QUIT))
    app3.run()
    say(f"run() 返回后: running={app3.running}  mixer.get_init()={pygame.mixer.get_init()!r}  声道数={ch(app3)}")
    check(pygame.mixer.get_init() is None, "退出后 mixer 已 deinit（pygame.mixer.get_init() is None）")
    check(app3.running is False, "running=False（主循环已退出）")

    # ---------- G. 只 audio.close()
    say("\n--- G. 只调 audio.close()（不 pygame.quit）---")
    app4 = m.App()
    say(f"App 启动后: 声道数={ch(app4)}  mixer.get_init()={pygame.mixer.get_init()!r}")
    app4.audio.close()
    say(f"audio.close() 后: 声道数={ch(app4)}  mixer.get_init()={pygame.mixer.get_init()!r}  "
        f"_bgm_playing={app4.audio._bgm_playing}")
    check(ch(app4) == 0, "audio.close() → BGM 声道数 0（bgm.stop 生效）")
    check(pygame.mixer.get_init() is not None, "audio.close() 只 stop 了 bgm，没有 mixer.quit（mixer 仍 init）")
    pygame.quit()
    say(f"再 pygame.quit() 后: mixer.get_init()={pygame.mixer.get_init()!r}")
    check(pygame.mixer.get_init() is None, "再 pygame.quit() → mixer deinit")

    # ---------- H. 直接 pygame.quit()（不 audio.close）
    say("\n--- H. 直接 pygame.quit()（不 audio.close）---")
    app5 = m.App()
    say(f"App 启动后: 声道数={ch(app5)}")
    pygame.quit()
    say(f"pygame.quit() 后: mixer.get_init()={pygame.mixer.get_init()!r}")
    check(pygame.mixer.get_init() is None, "不调 audio.close、只 pygame.quit() 也能把 mixer 关掉")

    # ---------- I. 失焦 / 最小化
    say("\n--- I. 失焦 / 最小化 ---")
    app6 = m.App()
    evs = [getattr(pygame, "WINDOWFOCUSLOST", None), getattr(pygame, "WINDOWMINIMIZED", None)]
    for et in evs:
        if et is not None:
            pygame.event.post(pygame.event.Event(et))
    app6.handle_events()
    say(f"投递 WINDOWFOCUSLOST / WINDOWMINIMIZED 后: 声道数={ch(app6)}  "
        f"_bgm_playing={app6.audio._bgm_playing}  running={app6.running}")
    check(ch(app6) == 1, "失焦 / 最小化后 BGM 照常播（声道数仍 1，无人处理焦点事件）")

    # ---------- J. 对局中按 M
    say("\n--- J. 对局中按 M ---")
    app6.state = "menu"
    if app6.settings.get("music_on") is not True:
        app6.on_keydown(kdown(pygame.K_m))
    app6.start_game("marathon")
    before = (app6.settings.get("music_on"), ch(app6))
    app6.on_keydown(kdown(pygame.K_m))
    after = (app6.settings.get("music_on"), ch(app6))
    say(f"对局中按 M: 前 {before} → 后 {after}")
    check(before == after, "对局中按 M 不生效（M 只在主菜单 state=='menu' 才处理）")
    app6.state = "menu"
    app6.audio.close()
    pygame.quit()

    storage.save_dir = orig_save_dir
    shutil.rmtree(tmp, ignore_errors=True)

    # ---------- K. exe 校验
    say("\n--- K. 20:31 的 exe 是否带 M 键开关 ---")
    exe_new = os.path.join(BASE, "dist", "CandyTetris.exe")
    exe_old = os.path.join(BASE, "dist", "CandyTetris_old.exe")
    co_new, strs_new, (data_new, start_new, ent_new) = inspect_exe(exe_new)
    say(f"CandyTetris.exe: 内嵌 main 代码对象含 music_on={'music_on' in strs_new}  "
        f"toggle_music={'toggle_music' in strs_new}  apply_music_state={'apply_music_state' in strs_new}  "
        f"toggle_setting={'toggle_setting' in strs_new}")
    check("music_on" in strs_new and "toggle_music" in strs_new and "apply_music_state" in strs_new,
          "20:31 exe 内嵌 main 含 music_on / toggle_music / apply_music_state")
    check("音乐开/关（BGM）" in strs_new and "音乐：已关闭（BGM 已停）" in strs_new,
          "20:31 exe 内嵌 main 含设置页开关文案「音乐开/关（BGM）」与停播 toast 文案")

    cur_main = compile(open(os.path.join(BASE, "main.py"), encoding="utf-8").read(), "main.py", "exec")
    same = code_sig(co_new) == code_sig(cur_main)
    say(f"exe main 代码签名 {code_sig(co_new)[:16]}…  当前 main.py 编译签名 {code_sig(cur_main)[:16]}…  一致={same}")
    check(same, "20:31 exe 内嵌 main 与当前 main.py 源码编译结果完全一致（含 20:20 的 M 键改动）")

    aco = pyz_module_code(data_new, start_new, ent_new, "audio")
    close_codes = find_code(aco, "close", [])
    say(f"exe 内嵌 audio.close co_names = {close_codes[0].co_names if close_codes else None}")
    cur_audio = compile(open(os.path.join(BASE, "audio.py"), encoding="utf-8").read(), "audio.py", "exec")
    check(code_sig(aco) == code_sig(cur_audio), "exe 内嵌 audio 模块与当前 audio.py 一致（close 里只有 bgm.stop、无 mixer.quit）")

    # ---------- L. 旧 exe
    say("\n--- L. 旧 exe（CandyTetris_old.exe, 13:16）---")
    if os.path.exists(exe_old):
        co_old, strs_old, (data_old, start_old, ent_old) = inspect_exe(exe_old)
        say(f"old exe: music_on={'music_on' in strs_old}  toggle_music={'toggle_music' in strs_old}")
        check("music_on" not in strs_old and "toggle_music" not in strs_old,
              "旧 exe（13:16）没有 music_on 开关（有人在 dist 里双击它会一直响）")

        # ---------- M. 旧 exe 的 storage.load 丢 music_on
        say("\n--- M. 旧 exe 的 storage.load() 会丢掉 music_on 键 ---")
        sco = pyz_module_code(data_old, start_old, ent_old, "storage")
        old_mod = types.ModuleType("old_storage")
        old_mod.__file__ = os.path.join(tempfile.gettempdir(), "old_storage.py")
        exec(sco, old_mod.__dict__)
        otmp = pathlib.Path(tempfile.mkdtemp(prefix="oldstorage_"))
        (otmp / "save.json").write_text(
            json.dumps({"settings": {"music": 0.35, "music_on": False, "name": "a"}}, ensure_ascii=False),
            encoding="utf-8")
        old_mod.save_dir = lambda: otmp
        old_out = old_mod.load()
        say(f"旧 storage.load() 读 {{music_on: False}} → 结果里有 music_on 吗: "
            f"{'music_on' in old_out['settings']} | settings keys = {list(old_out['settings'].keys())}")
        check("music_on" not in old_out["settings"],
              "旧 exe 的 storage.load() 不认 music_on（读出来就没了；旧版一旦存盘 → 新 exe 再读就回默认 True）")
        shutil.rmtree(otmp, ignore_errors=True)

    # ---------- N. 当前有没有残留进程
    say("\n--- N. 当前有没有残留的 CandyTetris.exe 进程 ---")
    try:
        r = subprocess.run(["tasklist", "/FO", "CSV", "/NH"], capture_output=True)
        txt = r.stdout.decode("gbk", errors="replace")
        hits = [ln for ln in txt.splitlines() if "candy" in ln.lower() or "tetris" in ln.lower()]
        say(f"tasklist 含 candy/tetris 的行数 = {len(hits)}")
        check(len(hits) == 0, "当前没有残留的 CandyTetris.exe 进程")
    except Exception as e:
        say(f"tasklist 检查异常: {e}")

    # ---------- 汇总
    say("\n" + "=" * 78)
    if FAIL:
        say(f"失败 {len(FAIL)} 项：")
        for f in FAIL:
            say("  - " + f)
    else:
        say("ALL PASS")
    say("=" * 78)
    return 1 if FAIL else 0


if __name__ == "__main__":
    rc = main()
    outp = os.path.join(HERE, "_music_residue_probe_20261223_out.txt")
    try:
        open(outp, "w", encoding="utf-8").write("\n".join(LINES) + "\n")
    except Exception as e:
        print("写输出文件失败:", e)
    sys.exit(rc)
