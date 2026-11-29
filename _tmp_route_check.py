# -*- coding: utf-8 -*-
"""只读检查：新路由是否真的注册了（不启动服务、不写数据）。"""
import io
import sys

sys.stdout = io.TextIOWrapper(sys.stdout.buffer, encoding="utf-8", errors="replace")

from backend.main import app

want = "/api/mcp/recommend_personal"
found = []
for r in app.routes:
    p = getattr(r, "path", "")
    if p == want:
        found.append((p, sorted(getattr(r, "methods", []) or [])))

print("路由已注册：", bool(found), found)
print("前端调用的路径：", "/api/mcp/recommend_personal")
print("一致：", bool(found))
