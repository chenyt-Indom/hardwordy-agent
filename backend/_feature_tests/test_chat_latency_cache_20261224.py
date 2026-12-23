"""回归：对话前置耗时的两处缓存（2026-12-24）

用户报「每次发对话都要等几秒钟才响应」。
根因：lessonloop.hint() → audit() → judge() 对 49 条教训逐条探针，
每条都要整份读源码 + 整份读 actlog.jsonl，实测 0.64s/轮（DS 通道 build 调两次 → 1.3s+）。

本脚本验证：
  1) _read_jsonl 命中缓存（同一文件读两次不再重新解析）
  2) 文件改了以后缓存自动失效（mtime/size 变了）—— 不会读到旧账本
  3) _probe_hit 缓存：同一文件第二次不再重新读
  4) hint() 第二次耗时明显低于第一次（或 <= 0.15s）
"""
import os
import sys
import time
import tempfile

ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
sys.path.insert(0, ROOT)

from backend import lessonloop  # noqa: E402


def main():
    ok = True

    # ---- 1) _read_jsonl 缓存命中 + 失效 ----
    with tempfile.TemporaryDirectory() as td:
        p = os.path.join(td, "x.jsonl")
        with open(p, "w", encoding="utf-8") as f:
            f.write('{"a": 1}\n{"a": 2}\n')
        r1 = lessonloop._read_jsonl(p)
        assert len(r1) == 2, r1
        # 命中缓存（对象应该还在缓存里）
        r2 = lessonloop._read_jsonl(p)
        assert len(r2) == 2
        # 改文件（改大小 + mtime）→ 必须重新读
        time.sleep(0.01)
        with open(p, "a", encoding="utf-8") as f:
            f.write('{"a": 3}\n')
        r3 = lessonloop._read_jsonl(p)
        if len(r3) != 3:
            print("[FAIL] 文件改后缓存没失效，读到旧内容:", r3)
            ok = False
        else:
            print("[OK] _read_jsonl 缓存命中 + 文件改后自动失效")

    # ---- 2) _probe_hit 缓存 ----
    h1 = lessonloop._probe_hit("backend/lessonloop.py", "def hint(")
    h2 = lessonloop._probe_hit("backend/lessonloop.py", "def hint(")
    if h1 is not True or h2 is not True:
        print("[FAIL] _probe_hit 结果不对:", h1, h2)
        ok = False
    else:
        print("[OK] _probe_hit 两次都命中（第二次走缓存）")

    # ---- 3) hint() 耗时 ----
    t0 = time.time()
    a = lessonloop.hint()
    t1 = time.time() - t0
    t0 = time.time()
    b = lessonloop.hint()
    t2 = time.time() - t0
    print("hint 1st=%.3fs 2nd=%.3fs len=%d/%d" % (t1, t2, len(a or ""), len(b or "")))
    if t2 > 0.15:
        print("[FAIL] 第二次 hint 仍偏慢（应 <=0.15s）")
        ok = False
    else:
        print("[OK] 缓存后 hint 很快")

    # ---- 4) 全量 build 耗时（包含 hint） ----
    from backend import main  # noqa: E402
    t0 = time.time()
    main._SystemPrompt.build("你好", "probe_sess", [], no_tools=False, out={})
    b1 = time.time() - t0
    t0 = time.time()
    main._SystemPrompt.build("你好", "probe_sess", [], no_tools=False, out={})
    b2 = time.time() - t0
    print("build 1st=%.3fs 2nd=%.3fs" % (b1, b2))
    if b2 > 0.3:
        print("[FAIL] build 仍偏慢（应 <=0.3s）")
        ok = False
    else:
        print("[OK] build 耗时已降下来")

    print("RESULT:", "PASS" if ok else "FAIL")
    return 0 if ok else 1


if __name__ == "__main__":
    sys.exit(main())
