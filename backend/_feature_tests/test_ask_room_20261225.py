# -*- coding: utf-8 -*-
"""回归测试：询问卡片在主界面 / 沙箱（协作室）都看得到（2026-12-25 用户要求）

验证四件事：
  1) ask_user 被调用时 → 协作室里出现一条 kind="ask" 的 ❓ 卡片（问题列表完整）；
  2) 用户答完 → 协作室里再出现一条 kind="ask_ok" 的 ✅ 消息（问题 → 答案）；
  3) 子智能体也能调 ask_user：工具清单里有它，且它的 ask 走主通道（会真的弹询问卡片）；
  4) 子智能体提问时，协作室那条 ❓ 卡片的发送人是子智能体自己的名字。

⚠️ 用 HARWORDY_SANDBOX_DATA 指到临时目录，**不污染真实协作室数据**（用户踩过这个坑）。
"""
import os
import shutil
import sys
import tempfile

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(os.path.dirname(HERE))
if ROOT not in sys.path:
    sys.path.insert(0, ROOT)

# 必须在 import collab_room 之前设好（_data_dir 每次调用都会读这个环境变量）
_TMP = tempfile.mkdtemp(prefix="askroom_")
os.environ["HARWORDY_SANDBOX_DATA"] = _TMP

from backend import tools, collab_room, subagent  # noqa: E402


def _p(*a):
    """GBK 控制台打不出 emoji —— 统一走这个，别让 print 把测试搞崩。"""
    txt = " ".join(str(x) for x in a)
    try:
        print(txt)
    except UnicodeEncodeError:
        print(txt.encode("gbk", "replace").decode("gbk", "replace"))


def main():
    ok = 0
    bad = 0

    def check(name, cond):
        nonlocal ok, bad
        if cond:
            ok += 1
            _p("  PASS", name)
        else:
            bad += 1
            _p("  FAIL", name)

    def last_id():
        items = collab_room.recent(limit=1000)
        return int(items[-1]["id"]) if items else 0

    # ---- 1) 主智能体提问 → 协作室出现 ❓ 卡片 ----
    sid = "test-ask-room-20261225"

    def fake_ask(payload):
        return [{"question": q["question"], "answer": "选A"} for q in payload.get("questions") or []]

    ctx = {"session": sid, "ask_mode": "quick", "ask": fake_ask}
    base = last_id()
    out = tools._do_ask_user({"questions": [
        {"question": "第一个测试问题：要什么风格？", "options": ["A", "B"]},
        {"question": "第二个测试问题：给谁看？"},
    ]}, ctx)
    items = collab_room.recent(limit=1000, since=base)
    asks = [x for x in items if x.get("kind") == "ask"]
    oks = [x for x in items if x.get("kind") == "ask_ok"]
    check("协作室里有 ❓ ask 卡片", len(asks) == 1)
    check("❓ 卡片里问题列表完整（2 个问题都在）",
          bool(asks) and "第一个测试问题" in asks[0]["text"] and "第二个测试问题" in asks[0]["text"])
    check("❓ 卡片 meta 带 questions",
          bool(asks) and isinstance(asks[0].get("meta"), dict)
          and len(asks[0]["meta"].get("questions") or []) == 2)
    check("答完后有 ✅ ask_ok 消息", len(oks) == 1 and "选A" in oks[0]["text"])
    check("工具返回值里带用户答案", "选A" in str(out))

    # ---- 2) 子智能体的提问：走主通道（真的弹询问卡片），协作室记在它名下 ----
    relayed = {"n": 0}

    def parent_ask(payload):
        relayed["n"] += 1
        return [{"question": "子任务缺的信息", "answer": "蓝色"}]

    sub_ctx = {"session": sid, "ask_mode": "quick", "ask": parent_ask,
               "subagent": {"id": "sa1-test", "name": "小测试"}}
    base2 = last_id()
    out2 = tools._do_ask_user({"questions": [{"question": "子智能体想问：配色？"}]}, sub_ctx)
    items2 = collab_room.recent(limit=1000, since=base2)
    asks2 = [x for x in items2 if x.get("kind") == "ask"]
    check("子智能体的提问也进了协作室", len(asks2) == 1)
    check("卡片发送人是子智能体名字", bool(asks2) and asks2[0].get("sender") == "小测试")
    check("子智能体的提问真的走了主通道（弹询问卡片）", relayed["n"] == 1)
    check("子智能体拿到了老板的答案", "蓝色" in str(out2))

    # ---- 3) 子智能体工具清单里有 ask_user ----
    names = [((s.get("function") or {}).get("name"))
             for s in (subagent.sub_tool_schemas([{"task": "x"}]) or [])]
    check("ask_user 在子智能体可用工具里", "ask_user" in names)
    check("spawn_subagents 仍然禁用（不许嵌套）", "spawn_subagents" not in names)

    # ---- 4) 临时目录隔离生效（没写到真实协作室）----
    check("测试数据写在临时目录（不污染真实协作室）",
          os.path.abspath(collab_room.room_path()).startswith(os.path.abspath(_TMP)))

    _p("\n通过 %d / 失败 %d" % (ok, bad))
    return 0 if bad == 0 else 1


if __name__ == "__main__":
    try:
        sys.exit(main())
    finally:
        shutil.rmtree(_TMP, ignore_errors=True)
