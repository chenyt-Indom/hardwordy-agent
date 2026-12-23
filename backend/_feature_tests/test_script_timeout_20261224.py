# -*- coding: utf-8 -*-
"""验证：所有智能体跑脚本 / 做测试的时限放宽到 1200 秒（20 分钟）。

用户 2026-12-24：跑脚本可能要 5 分钟甚至 20 分钟，不能 60 秒 / 240 秒就强杀。
"""
import os
import sys
import tempfile
import time

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__)))))
os.environ.setdefault("PYTHONIOENCODING", "utf-8")

from backend import tools as T  # noqa: E402

ok = 0
fail = 0


def chk(name, cond, extra=""):
    global ok, fail
    if cond:
        ok += 1
        print("PASS", name, extra)
    else:
        fail += 1
        print("FAIL", name, extra)


# 1) 常量 / 函数
chk("SUB_RUN_TIMEOUT==1200", T.SUB_RUN_TIMEOUT == 1200, str(T.SUB_RUN_TIMEOUT))
chk("sub_run_timeout()==1200", T.sub_run_timeout() == 1200, str(T.sub_run_timeout()))
chk("run_limit_for(None)==1200", T.run_limit_for(None) == 1200, str(T.run_limit_for(None)))
chk("run_limit_for(subagent)==1200",
    T.run_limit_for({"subagent": {"name": "边界复核员"}}) == 1200,
    str(T.run_limit_for({"subagent": {"name": "x"}})))
chk("run_limit_for 主智能体也放宽", T.run_limit_for({}) >= 1200, str(T.run_limit_for({})))

# 2) 上限：config 覆盖不能超过 1800
import backend.config as _cfg  # noqa: E402
old = None
try:
    c = _cfg.load_config() or {}
    old = c.get("sub_run_timeout")
    c["sub_run_timeout"] = 9999
    _cfg.save_config(c)
    chk("sub_run_timeout 封顶 1800", T.sub_run_timeout() == 1800, str(T.sub_run_timeout()))
    c["sub_run_timeout"] = 60
    _cfg.save_config(c)
    chk("config 可调低（60）", T.sub_run_timeout() == 60, str(T.sub_run_timeout()))
finally:
    c = _cfg.load_config() or {}
    if old is None:
        c.pop("sub_run_timeout", None)
    else:
        c["sub_run_timeout"] = old
    _cfg.save_config(c)
chk("config 已恢复", T.sub_run_timeout() == 1200, str(T.sub_run_timeout()))

# 3) run_code 真的按 limit 走
r = T.run_code("print(1+1)", limit=5)
chk("run_code limit 生效（正常跑）", "2" in (r.get("out") or ""), repr(r.get("out")))

t0 = time.time()
r = T.run_code("import time\ntime.sleep(10)\nprint('done')", limit=2)
dt = time.time() - t0
chk("run_code 超时按 limit=2 截断", dt < 6, "耗时 %.1fs" % dt)
chk("超时提示写的是 2 秒", "2" in (r.get("err") or ""), repr((r.get("err") or "")[:120]))

# 4) run_file 也支持 limit
with tempfile.TemporaryDirectory() as d:
    p = os.path.join(d, "slow.py")
    with open(p, "w", encoding="utf-8") as f:
        f.write("import time\ntime.sleep(10)\nprint('done')\n")
    t0 = time.time()
    r = T.run_file(p, limit=2)
    dt = time.time() - t0
    chk("run_file 按 limit=2 截断", dt < 6, "耗时 %.1fs" % dt)

    p2 = os.path.join(d, "fast.py")
    with open(p2, "w", encoding="utf-8") as f:
        f.write("print('ok-file')\n")
    r = T.run_file(p2, limit=30)
    chk("run_file 正常跑", "ok-file" in (r.get("out") or ""), repr(r.get("out")))

# 5) 接线：run_limit_for(context) 真的被传进去了
src = open(T.__file__, "r", encoding="utf-8", errors="replace").read()
chk("调用点传 limit（run_python 2 处 + run_file 1 处 = 3）",
    src.count("limit=run_limit_for(context)") == 3,
    str(src.count("limit=run_limit_for(context)")))
chk("dispatch 传 context 给 workspace_run",
    "_do_workspace_run(arguments, ui_events, context)" in src)

# 6) workspace_run 带 context 调用不会炸（文件不存在 → 正常返回失败文案）
try:
    s = T._do_workspace_run({"rel": "definitely_not_here_xyz.py"}, None, {"subagent": {"name": "x"}})
    chk("_do_workspace_run(context) 可调用", "没有这个文件" in s or "失败" in s, s[:60])
except TypeError as e:
    chk("_do_workspace_run(context) 可调用", False, str(e))

# 7) 「要一直跑」的程序仍然只做几秒冒烟（不能被 1200s 拖住）
t0 = time.time()
r = T.run_code("import pygame\nwhile True:\n    pass\n", limit=1200)
dt = time.time() - t0
chk("persistent 仍走冒烟窗口", dt < 15 and bool(r.get("persistent")),
    "耗时 %.1fs persistent=%r" % (dt, r.get("persistent")))

print("\n=== 结果：通过 %d / 失败 %d ===" % (ok, fail))
sys.exit(0 if fail == 0 else 1)
