# -*- coding: utf-8 -*-
"""回归测试（2026-12-30 用户报）：

  ① 老板 @ 员工发指令 → 按「中途调整」处理：**不 prune_active、不 bump 世代号**
     （否则还在跑的员工线程被停手 → 步骤显示「已中断」、在岗名单被撤下）；
  ② 沙箱画布：中途调整的下一轮 Sandbox.begin(keepSubs) 把上一轮**还在跑**的子智能体
     带进新一轮（「智能体」列表不再变空）；已 done/error 的不带；
  ③ app.js：中途调整不再写「用户主动中断了本轮」，改写「老板中途调整要求 → …继续」。
"""
import os
import re
import subprocess
import sys
import tempfile

ROOT = os.path.abspath(os.path.join(os.path.dirname(__file__), "..", ".."))
sys.path.insert(0, ROOT)

from backend import collab_room  # noqa: E402

_TMP = tempfile.mkdtemp()
collab_room._data_dir = lambda: _TMP


def _reset():
    import shutil
    shutil.rmtree(_TMP, ignore_errors=True)
    os.makedirs(_TMP, exist_ok=True)
    collab_room._LAST_MENTION.update({"text": "", "names": [], "t": 0.0})
    collab_room._LAST_HANDLED.update({"text": "", "t": 0.0, "tr": None})


def _hire(name, task):
    g = collab_room.room_gen()
    collab_room.upsert_member(name, role="研究员", task=task, deliverable="一份结果", gen=g)
    collab_room.add_active(name, gen=g)


def test_mention_keeps_gen_and_active():
    _reset()
    collab_room.on_user_task("帮我规划潮州两天行程，从广州出发")
    _hire("交通组", "查潮州交通和公交路线")
    _hire("景点美食组", "查潮州景点和美食")
    g0 = collab_room.room_gen()
    act0 = collab_room.active_members()
    assert "交通组" in act0 and "景点美食组" in act0, act0
    _maxid0 = max([m.get("id") or 0 for m in collab_room.recent(limit=60)] or [0])

    collab_room.on_user_task("@交通组 注意要确定公交路线")

    assert collab_room.room_gen() == g0, "老板 @ 员工不该 bump 世代号（会把还在跑的员工线程停手 → 步骤变已中断）"
    assert collab_room.active_members() == act0, "老板 @ 员工不该撤下在岗员工"
    _new = [m for m in collab_room.recent(limit=60) if (m.get("id") or 0) > _maxid0]
    sess = [m for m in _new if m.get("kind") == "session"]
    assert not sess, "不该写「与上一轮无关 → 撤下…」的 session 消息：%r" % (sess[:1],)
    th = [m for m in _new
          if m.get("kind") == "think" and "老板这条 @ 了" in str(m.get("text") or "")]
    assert th, "主智能体该写一条「老板这条 @ 了 …」的思考"
    assert "交通组" in th[-1]["text"] and "spawn_subagents" in th[-1]["text"], th[-1]["text"]


def test_mention_while_running_is_mid():
    """上一轮员工**还在跑**时 @ 他 → 按中途调整：不 prune、不 bump 世代号。"""
    _reset()
    from backend import subagent as sa
    collab_room.on_user_task("帮我规划潮州两天行程，从广州出发")
    _hire("交通组", "查潮州交通和公交路线")
    _hire("景点美食组", "查潮州景点和美食")
    g0 = collab_room.room_gen()
    act0 = collab_room.active_members()
    _old = sa._RUNS.get("active")
    sa._RUNS["active"] = 1          # 模拟「员工还在跑」
    try:
        collab_room.on_user_task("@交通组 写一份新能源汽车市场分析报告")
    finally:
        sa._RUNS["active"] = _old
    assert collab_room.room_gen() == g0, "员工还在跑 → 不该 bump 世代号（会把线程停手）"
    assert collab_room.active_members() == act0, "员工还在跑 → 不该撤下在岗员工"


def test_mention_new_task_not_running_gets_pruned():
    """上一轮已跑完（没人还在跑）→ @ 了人的新任务仍走正常判定：无关员工照常撤下。"""
    _reset()
    from backend import subagent as sa
    collab_room.on_user_task("帮我规划潮州两天行程，从广州出发")
    _hire("交通组", "查潮州交通和公交路线")
    _hire("景点美食组", "查潮州景点和美食")
    _old = sa._RUNS.get("active")
    sa._RUNS["active"] = 0
    try:
        collab_room.on_user_task("@交通组 写一份新能源汽车市场分析报告")
    finally:
        sa._RUNS["active"] = _old
    act = collab_room.active_members()
    assert "交通组" in act, "被 @ 的人必须留在岗（名字命中 +10）：%r" % act
    assert "景点美食组" not in act, "跟新任务无关的员工该被撤下：%r" % act


def test_at_all_only_active():
    """@全员 只命中本轮在岗的人，不把名册里早已下线的旧员工也拉出来。"""
    _reset()
    collab_room.on_user_task("帮我规划潮州两天行程，从广州出发")
    _hire("交通组", "查潮州交通和公交路线")
    _hire("老员工甲", "早就下线的活")
    # 撤下老员工甲（只剩交通组在岗）
    collab_room._save_active(["主智能体", "交通组"])
    assert collab_room.mention_names("@全员 新任务") == ["交通组"], collab_room.mention_names("@全员 新任务")


def test_mention_mid_adjust_message():
    _reset()
    from backend import subagent as sa
    collab_room.on_user_task("帮我规划潮州两天行程，从广州出发")
    _hire("交通组", "查潮州交通和公交路线")
    _old = sa._RUNS.get("active")
    sa._RUNS["active"] = 1
    try:
        collab_room.on_user_task("@交通组 注意要确定公交路线")
    finally:
        sa._RUNS["active"] = _old
    msgs = [m for m in collab_room.recent(limit=30) if m.get("kind") == "whisper"]
    assert any("中途调整" in str(m.get("text") or "") for m in msgs), "该写「收到老板的中途调整」"


def test_begin_keepsubs_frontend():
    js = open(os.path.join(ROOT, "frontend", "sandbox.js"), "r", encoding="utf-8").read()
    assert "function begin(prompt, opts)" in js
    assert "opts && opts.keepSubs" in js and "tl.subs = _ks" in js
    app = open(os.path.join(ROOT, "frontend", "app.js"), "r", encoding="utf-8").read()
    assert "window.__sbxKeepSubs = true" in app
    assert "keepSubs: !!window.__sbxKeepSubs" in app
    i_mid = app.find("if (aborted && _interjectText)")
    i_old = app.find("if (aborted || pausedNow || _hardStall)")
    assert i_mid > 0 and i_old > 0 and i_mid < i_old, "中途调整分支要排在中断分支前面"
    assert "老板中途调整要求" in app[i_mid:i_mid + 400], "中途调整该写「老板中途调整要求 → …继续」而不是「已中断」"
    for f in ("sandbox.js", "app.js"):
        r = subprocess.run(["node", "--check", os.path.join(ROOT, "frontend", f)],
                           capture_output=True, text=True, timeout=60)
        assert r.returncode == 0, f + " 语法错误：" + (r.stderr or "")[-800:]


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
const S = { tl: null, pickKey: '' };
const noop = function () {};
const f = new Function('S', 'mountMini', 'updateMiniState', 'updateMiniCaption', 'recOn',
  'startRecorder', 'kick', 'return (' + fnSrc + ')')
  (S, noop, noop, noop, function () { return false; }, noop, noop);
const a = { id: 'a', state: 'run' }, b = { id: 'b', state: 'done' }, c = { id: 'c', state: 'error' },
      d = { id: 'd', state: 'run' };
S.tl = { live: true, steps: [], subs: [a, b, c, d] };
f('老板 @交通组 补一句', { keepSubs: true });
const kept = (S.tl.subs || []).map(function (x) { return x.id; });
const sameRef = (S.tl.subs || [])[0] === a;
f('普通新一轮');
const after = S.tl.subs || [];
console.log(JSON.stringify({ kept: kept, sameRef: sameRef, normal: after.length }));
"""


def test_begin_keepsubs_runtime():
    r = subprocess.run(["node", "-e", NODE_CHECK, os.path.join(ROOT, "frontend", "sandbox.js")],
                       capture_output=True, text=True, timeout=60)
    assert r.returncode == 0, (r.stdout + r.stderr)[-800:]
    import json
    out = json.loads(r.stdout.strip().splitlines()[-1])
    assert out["kept"] == ["a", "d"], "只该带还在跑（run）的，done/error 的不带：%r" % out
    assert out["sameRef"], "带过去的应是同一批对象（后续 subagent 事件继续更新它们）"
    assert out["normal"] == 0, "普通新一轮不该带上一轮的员工"


if __name__ == "__main__":
    test_mention_keeps_gen_and_active()
    test_mention_while_running_is_mid()
    test_mention_new_task_not_running_gets_pruned()
    test_at_all_only_active()
    test_mention_mid_adjust_message()
    test_begin_keepsubs_frontend()
    test_begin_keepsubs_runtime()
    print("ALL OK")
