# -*- coding: utf-8 -*-
"""回归测试（2026-12-25 用户要求）：老板 @ 主智能体 → **立刻**中断当前这一轮输出。

验证 chat_stream_with_tools(steer_pending=...) 的行为：
  · 流式分片里查到「有老板中途指令」→ 当轮立刻 break（不等这一轮生成完），
    吐一条 note，然后进入下一轮把 steer() 返回的指令注入 → 模型马上按新指令行动；
  · 没指令时（steer_pending 一直 False）→ 行为与原来完全一样，不误中断。
"""
import os
import sys
import time

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.dirname(
    os.path.abspath(__file__)))))

from backend import deepseek_client as dc   # noqa: E402

ONE_ROUND = 0.4          # 一轮假流：40 片 × 10ms


class FakeResp:
    def __init__(self, total=40):
        self.status_code = 200
        self.text = ""
        self.closed = False
        self.sent = 0
        self.total = total

    def iter_lines(self, decode_unicode=True):
        for _ in range(self.total):
            time.sleep(0.01)
            if self.closed:
                return
            self.sent += 1
            yield 'data: {"choices":[{"delta":{"content":"好。"}}]}'

    def close(self):
        self.closed = True


class FakeSession:
    """每次 post 都给一条全新的假流（上一轮被打断后 resp 会被 close）。"""

    def __init__(self):
        self.calls = 0

    def post(self, *a, **k):
        self.calls += 1
        return FakeResp()


def run(with_steer: bool):
    sess = FakeSession()
    dc._session = lambda: sess
    st = {"n": 0}
    t0 = time.time()
    t_note = None
    notes = []

    def steer():
        # 第 1 轮开头还没有指令（""）；被打断后第 2 轮开头才有 → 返回要注入的那段
        st["n"] += 1
        if with_steer and st["n"] == 2:
            return "（系统提示）老板刚说：把方案改成 A"
        return ""

    def pending():
        # 第 1 轮跑到一半时老板才 @ 我（此时还没被注入过）
        return with_steer and st["n"] == 1

    for kind, val in dc.chat_stream_with_tools(
            [{"role": "user", "content": "hi"}], "deepseek-flash", "fake-key",
            [], None, max_rounds=4,
            steer=steer, steer_pending=pending):
        if kind == "note":
            notes.append(val)
            if t_note is None and "老板新指令到了" in str(val):
                t_note = time.time() - t0
    return time.time() - t0, notes, t_note, st["n"], sess.calls


def main():
    ok = True

    # 场景 1：有老板中途指令 → 第一轮在很早就被打断（远小于一整轮），随后注入、进下一轮
    dt, notes, t_note, steer_calls, calls = run(True)
    print("[场景1] 有指令 → 总 %.2fs，打断发生在 %.2fs（一整轮 %.2fs）" % (dt, t_note or -1, ONE_ROUND))
    print("        steer 调了 %d 次，请求 %d 次" % (steer_calls, calls))
    if t_note is None:
        print("  [失败] 没看到「老板新指令到了」的 note")
        ok = False
    elif t_note > 0.2:
        print("  [失败] 没在流式里立刻打断：%.2fs 才出 note" % t_note)
        ok = False
    if calls < 2:
        print("  [失败] 被打断后没进下一轮（请求 %d 次）" % calls)
        ok = False

    # 场景 2：没有指令 → 不误中断，行为跟原来一样
    dt2, notes2, t2, sc2, calls2 = run(False)
    print("[场景2] 无指令 → 总 %.2fs，请求 %d 次，steer %d 次" % (dt2, calls2, sc2))
    if any("老板新指令到了" in n for n in notes2):
        print("  [失败] 没有指令却中断了（误伤）")
        ok = False
    if calls2 != 1:
        print("  [失败] 无指令应该只请求 1 次，实际 %d" % calls2)
        ok = False

    print("\n结论：", "通过" if ok else "未通过")
    sys.exit(0 if ok else 1)


if __name__ == "__main__":
    main()
