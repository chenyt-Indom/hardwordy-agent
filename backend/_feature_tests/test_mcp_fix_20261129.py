# -*- coding: utf-8 -*-
"""MCP「握手失败：进程读流已关闭」三处修复的回归测试。

不启动任何外部进程，只验证代码逻辑与解释器选择：
  A. py_exe() 不能命中 WindowsApps 占位 python
  B. start() 会清掉上一轮残留的 __closed__（否则重试永远失败）
  C. 握手失败的错误信息里必须带 stderr / 退出码
  D. pypi 插件安装流程里必须真的执行 pip install
"""
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__)))))

from backend import mcp, mcp_hub  # noqa: E402

PASS, FAIL = [], []


def ck(name, cond, detail=""):
    (PASS if cond else FAIL).append(name)
    print(("PASS " if cond else "FAIL ") + name + (("  -> " + detail) if detail else ""))


# ---------- A ----------
py = mcp.py_exe()
ck("A1 py_exe 非空", bool(py), py)
ck("A2 py_exe 不是 WindowsApps 占位符", "windowsapps" not in py.lower(), py)
ck("A3 py_exe 文件真实存在", os.path.exists(py), py)

# ---------- B ----------
c = mcp._StdioClient({"id": "t", "command": "__nonexistent_cmd__", "args": []})
c._resp["__closed__"] = True
c._resp[99] = {"old": 1}
ok = c.start(timeout=1)
ck("B1 启动失败时返回 False（而不是抛异常）", ok is False, c.error)
ck("B2 残留的 __closed__ 已被清掉", "__closed__" not in c._resp,
   str(list(c._resp.keys())))
ck("B3 残留的旧响应也已被清掉", 99 not in c._resp, str(list(c._resp.keys())))

# ---------- C ----------
ck("C0 没起进程时 hint 为空（不乱说话）", c._stderr_hint() == "", c._stderr_hint())


class _FakeProc:
    def poll(self):
        return 1


c2 = mcp._StdioClient({"id": "t2", "command": "x"})
c2.proc = _FakeProc()
c2._stderr_tail = ["ModuleNotFoundError: No module named 'mcp_server_fetch'"]
hint = c2._stderr_hint()
ck("C1 错误信息带退出码", "退出码 1" in hint, hint)
ck("C1b 错误信息带 stderr 原文", "No module named" in hint, hint)
src = open(mcp.__file__, encoding="utf-8").read()
ck("C2 握手失败分支调用了 _stderr_hint", '"握手失败：%s%s" % (e, self._stderr_hint())' in src)
ck("C3 找不到命令时错误里有可执行名",
   "找不到命令" in (c.error or ""), c.error)

# ---------- D ----------
hsrc = open(mcp_hub.__file__, encoding="utf-8").read()
ck("D1 pypi 安装分支执行 pip install",
   '"pip", "install"' in hsrc and "依赖安装失败" in hsrc)
ck("D2 不再硬编码 which(\"python\") 当解释器",
   'if not shutil.which("python"):' not in hsrc)
ck("D3 更新分支用 py_exe",
   "_py_exe(), \"-m\", \"pip\"" in hsrc)

print("\n通过 %d / 失败 %d" % (len(PASS), len(FAIL)))
if FAIL:
    print("失败项：" + ", ".join(FAIL))
    sys.exit(1)
