# -*- coding: utf-8 -*-
"""回归测试（2026-12-31 用户报）：

  中断之后重新发送，沙箱画布（浮层）还停在「中断之后」的旧画面，一直不刷新。

  原因：begin() 换了新的 S.tl，但浮层一直盯着 S.ovTl（上一轮那条已中断的时间线），
        没跟着换 → 画布永远画旧的那一轮。
  修法：begin() 里，浮层开着时把 S.ovTl 切到新一轮 tl，并把回放状态重置成实时跟随。
"""
import json
import os
import subprocess
import sys

ROOT = os.path.abspath(os.path.join(os.path.dirname(__file__), "..", ".."))

NODE_CHECK = r"""
const fs = require('fs');
const src = fs.readFileSync(process.argv[process.argv.length - 1], 'utf8');
const i0 = src.indexOf('  function begin(prompt, opts) {');
if (i0 < 0) { console.log('NO_BEGIN'); process.exit(2); }
let i = src.indexOf('{', i0), depth = 0, j = i;
for (; j < src.length; j++) {
  if (src[j] === '{') depth++;
  else if (src[j] === '}') { depth--; if (depth === 0) { j++; break; } }
}
const fnSrc = src.slice(i0, j);
const noop = function () {};
let calls = { dock: 0, subs: 0, sync: 0 };
const S = {
  tl: null, pickKey: '', selSub: null, _subWait: 0,
  ov: { mask: { hidden: false }, _dockBody: { removeAttribute: noop } },
  ovState: { replay: true, clock: 999, playing: false },
  dock: { open: true, tab: 'art', sel: 'old-sub' }
};
const old = { id: 'old', live: false, endedAt: 1, steps: [{ kind: 'status', text: '用户主动中断了本轮' }],
              subs: [{ id: 's1', state: 'done' }] };
S.tl = old;
const f = new Function('S', 'mountMini', 'updateMiniState', 'updateMiniCaption', 'recOn',
  'startRecorder', 'kick', 'renderDock', 'renderSubs', 'syncOv', '_prevKey',
  'return (' + fnSrc + ')')(
  S, noop, noop, noop, function () { return false; }, noop, noop,
  function () { calls.dock++; }, function () { calls.subs++; }, function () { calls.sync++; }, '');

// ① 浮层开着（用户正在看中断的那一轮）→ 重发新一轮
f('重新发送');
const out1 = {
  rebound: S.ovTl === S.tl && S.ovTl !== old,
  fresh: S.tl.steps.length === 0 && S.tl.live === true,
  replay: S.ovState.replay, clock: S.ovState.clock,
  open: S.ov.mask.hidden === false,
  dockTab: S.dock.tab, dockSel: S.dock.sel,
  calls: calls,
  oldIntact: old.steps.length === 1 && old.live === false
};

// ② 浮层关着 → begin 不该去碰 ovTl
const keep = S.ovTl;
S.ov.mask.hidden = true;
f('浮层关着时的下一轮');
const out2 = { untouched: S.ovTl === keep };

console.log(JSON.stringify({ o1: out1, o2: out2 }));
"""


def test_begin_rebinds_overlay():
    r = subprocess.run(["node", "-e", NODE_CHECK, os.path.join(ROOT, "frontend", "sandbox.js")],
                       capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=60)
    assert r.returncode == 0, (r.stdout + r.stderr)[-800:]
    d = json.loads(r.stdout.strip().splitlines()[-1])
    o1 = d["o1"]
    assert o1["rebound"], "浮层开着时 begin() 必须把 S.ovTl 切到新一轮（否则画布一直停在旧画面）"
    assert o1["fresh"], "新一轮必须是干净的 steps、live=true"
    assert o1["replay"] is False and o1["clock"] == 0, "新一轮要实时跟随，不能停在旧的回放状态"
    assert o1["open"], "浮层应保持打开"
    assert o1["dockTab"] == "subs" and o1["dockSel"] is None, "右侧半屏该切回智能体页、清掉旧选中"
    assert o1["calls"]["dock"] >= 1 and o1["calls"]["subs"] >= 1 and o1["calls"]["sync"] >= 1, \
        "要重绘右侧半屏 + 子智能体列表 + 顶栏状态：%r" % o1["calls"]
    assert o1["oldIntact"], "旧一轮的记录不能被破坏"
    assert d["o2"]["untouched"], "浮层关着时不该去动 ovTl"


def test_js_syntax():
    for f in ("sandbox.js", "app.js"):
        r = subprocess.run(["node", "--check", os.path.join(ROOT, "frontend", f)],
                           capture_output=True, text=True, timeout=60)
        assert r.returncode == 0, f + " 语法错误：" + (r.stderr or "")[-800:]


if __name__ == "__main__":
    test_begin_rebinds_overlay()
    test_js_syntax()
    print("ALL OK")
