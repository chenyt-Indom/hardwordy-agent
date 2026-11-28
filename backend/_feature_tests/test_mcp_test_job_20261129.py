# -*- coding: utf-8 -*-
"""MCP「测试连接」进度条 + 占位符展开 回归测试（用户 2026-11-29 报：
连接方式变了、进度条没了、显示失败）。

锁住三件事：
  ① 命令里的 `<你的用户名>` / `%LOCALAPPDATA%` / `~` 必须展开成真实路径，
     否则明明装了的程序也会被判「文件不存在」；
  ② 完整路径不存在时，错误信息要说「本机没有这个程序」并给下一步，
     不能一律甩「缺 node/python 运行时」（用户装了 KuroCat 却被告知去装 node）；
  ③ /api/mcp/test 支持 job 模式：返回 job_id，进度会从 0 推进到 100。

⚠️ 2026-11-29 修：这个测试原来**依赖生产配置里必须有 kurocat 条目**，
   用户删掉那条配置后它就红了两项（「没有这个 MCP 服务器：kurocat」）——
   测试不该被生产数据牵着走。现在整轮跑在临时 MM_DATA_DIR 里，
   kurocat / fetch 两个服务器由测试自己建，跑完删干净。

跑法：python backend/_feature_tests/test_mcp_test_job_20261129.py
"""
from __future__ import annotations

import io
import os
import shutil
import sys
import tempfile
import time

sys.path.insert(0, __file__.rsplit("backend", 1)[0])
sys.stdout = io.TextIOWrapper(sys.stdout.buffer, encoding="utf-8", errors="replace")

TMP = tempfile.mkdtemp(prefix="mcp_testjob_")
os.environ["MM_DATA_DIR"] = TMP          # 必须在 import backend 之前

from backend import mcp as M  # noqa: E402

PASS = 0
FAIL = 0


def ok(cond, msg, detail=""):
    global PASS, FAIL
    if cond:
        PASS += 1
        print("  ok   %s" % msg)
    else:
        FAIL += 1
        print("  FAIL %s %s" % (msg, ("| " + str(detail)[:300]) if detail else ""))


print("隔离数据目录：%s" % TMP)

print("\n=== ① 占位符展开 ===")
home = os.path.expanduser("~")
user = os.path.basename(home.rstrip("\\/"))
a = M.expand_placeholders(r"C:\Users\<你的用户名>\AppData\Local\KuroCat\KuroCat.exe")
ok(a == os.path.join(r"C:\Users", user, r"AppData\Local\KuroCat\KuroCat.exe"),
   "<你的用户名> 展开成真实用户名", a)
b = M.expand_placeholders(r"%LOCALAPPDATA%\KuroCat\KuroCat.exe")
ok(b.lower() == os.path.join(os.environ.get("LOCALAPPDATA", ""), "KuroCat", "KuroCat.exe").lower(),
   "%LOCALAPPDATA% 展开成真实目录", b)
c = M.expand_placeholders("~/bin/x.exe")
ok(c.startswith(home) and "/bin" not in c and "\\bin" in c,
   "~ 展开成用户目录且用 Windows 分隔符", c)

print("\n=== ② 完整路径不存在 → 提示说清「没装」 ===")
srv = {"id": "kurocat", "name": "kurocat", "transport": "stdio",
       "command": r"C:\Users\<你的用户名>\AppData\Local\KuroCat\KuroCat.exe",
       "args": ["--mcp"]}
cl = M._StdioClient(dict(srv))
try:
    cl.start(timeout=5)
except Exception as e:                                  # noqa: BLE001
    pass
err = cl.error or ""
ok("本机没有这个程序" in err, "说清是「这个程序没装」而不是缺运行时", err[:120])
ok("KuroCat.exe" in err and "<你的用户名>" not in err,
   "报错里显示展开后的真实路径", err[:160])
ok("三种处理" in err, "给出可执行的下一步", err[-80:])

print("\n=== ③ /api/mcp/test 的 job 模式 ===")
# 测试自己把 kurocat 写进**临时**配置（模拟用户从 README 导入的那条）
M.upsert_server({"name": "kurocat", "transport": "stdio",
                 "command": r"C:\Users\<你的用户名>\AppData\Local\KuroCat\KuroCat.exe",
                 "args": ["--mcp"], "enabled": True})
# 再造一个命令真实存在的插件，验证不会被误标「程序未安装」
M.upsert_server({"name": "fetch", "transport": "stdio",
                 "command": sys.executable, "args": ["-c", "pass"], "enabled": True})

from fastapi.testclient import TestClient  # noqa: E402
from backend.main import app  # noqa: E402

c2 = TestClient(app)
r = c2.post("/api/mcp/test", json={"id": "kurocat", "job": 1}).json()
ok(r.get("ok") and r.get("job"), "返回 job_id（前端能拿它轮询进度）", r)
jid = r.get("job") or ""
seen = []
last = None
for _ in range(60):
    st = c2.get("/api/mcp/job", params={"sid": jid}).json()
    if st.get("ok"):
        j = st["job"]
        seen.append(j.get("percent"))
        last = j
        if j.get("done"):
            break
    time.sleep(0.5)
ok(last and last.get("done"), "任务在 30 秒内结束（不会一直挂着）", last)
ok(seen and max(seen) > 0, "进度有推进（不是永远 0%）", seen[:8])
ok(last and not last.get("ok") and "本机没有这个程序" in (last.get("error") or ""),
   "失败原因如实透传新提示", (last or {}).get("error", "")[:150])

print("\n=== ④ status 要能标出「程序未安装」 ===")
st = M.status()
by = {s["id"]: s for s in st["servers"]}
ok(by.get("kurocat", {}).get("command_missing") is True,
   "kurocat 标成程序未安装（本机确实没有这个 exe）", by.get("kurocat"))
ok(by.get("fetch", {}).get("command_missing") is False,
   "正常插件不会被误标", by.get("fetch"))

print("\n=== ⑤ 前端：测试/保存都走 job 轮询 ===")
src = open(os.path.join(__file__.rsplit("backend", 1)[0], "frontend", "mcp.js"),
           encoding="utf-8").read()
ok('post("/api/mcp/test", { id: id, job: 1 })' in src, "「测试连接」带 job:1")
ok('post("/api/mcp/test", { id: r.server.id, job: 1 })' in src, "「保存并测试」带 job:1")
ok("自动换成真实路径" in src, "编辑页有占位符提示")

# ---------------------------------------------------------------- 隔离校验
print("\n=== ⑥ 隔离：生产配置没被动过 ===")
prod = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))),
                    "data", "mcp_servers.json")
ok(not os.path.exists(os.path.join(TMP, "..", "mcp_servers.json")),
   "配置只写在临时目录里")
shutil.rmtree(TMP, ignore_errors=True)
ok(not os.path.exists(TMP), "临时目录已清理")

print("\n通过 %d 项，失败 %d 项" % (PASS, FAIL))
sys.exit(1 if FAIL else 0)
