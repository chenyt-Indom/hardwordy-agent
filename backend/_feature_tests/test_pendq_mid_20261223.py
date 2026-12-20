# -*- coding: utf-8 -*-
"""2026-12-23 回归：老板发出去的指令还能改（kind=edit 覆盖正文）+ 中途调整不重洗在岗名单。

对应前端 frontend/pendq.js 的两条后端约定：
  ① /api/sandbox/room/update  → collab_room.edit_message(id, text)
  ② /api/sandbox/room/send {mid:true} → on_user_task(text, mid=True) 不清在岗名单
"""
import os
import sys
import tempfile

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__)))))

from backend import collab_room as cr  # noqa: E402

_PASS, _FAIL = [], []


def _ok(name, cond):
    (_PASS if cond else _FAIL).append(name)
    print(("PASS " if cond else "FAIL ") + name)


def make_tmp_room():
    base = tempfile.mkdtemp()
    tmp = os.path.join(base, "room.jsonl")
    cr.room_path = lambda: tmp
    cr._data_dir = lambda: base        # 在岗名单/名册/取消记录也写临时目录（不污染真实 data）
    cr._SEQ["loaded"] = False
    cr._SEQ["id"] = 0
    return tmp


def test_edit_overrides_text():
    make_tmp_room()
    rec = cr.post("老板", "老板", "原始指令", kind="user")
    cr.edit_message(rec["id"], "改过的指令")
    items = cr.recent(limit=50)
    one = [i for i in items if i.get("id") == rec["id"]]
    _ok("edit_message 覆盖原消息正文", bool(one) and one[0]["text"] == "改过的指令")
    _ok("meta.edited 打标", bool(one) and bool((one[0].get("meta") or {}).get("edited")))
    _ok("修订行本身不单独冒出来", all(i.get("kind") != "edit" for i in items))


def test_mid_keeps_active_members():
    make_tmp_room()
    cr._save_active(["主智能体", "查资料"])
    before = cr.active_members()
    cr.on_user_task("把报告改成三页，别的照旧，再加一个表格对比", mid=True)
    after = cr.active_members()
    _ok("中途调整不清在岗名单", before == after and "查资料" in after)
    kinds = [i.get("kind") for i in cr.recent(limit=8)]
    _ok("中途调整写了 whisper 广播", "whisper" in kinds)


def test_new_task_still_resets():
    make_tmp_room()
    cr._save_active(["主智能体", "查资料"])
    cr.on_user_task("重新做一个完整的市场调研报告", mid=False)
    _ok("新任务照旧清零（只留主智能体）", cr.active_members() == ["主智能体"])


if __name__ == "__main__":
    test_edit_overrides_text()
    test_mid_keeps_active_members()
    test_new_task_still_resets()
    print("通过 %d / 失败 %d" % (len(_PASS), len(_FAIL)))
    sys.exit(1 if _FAIL else 0)
