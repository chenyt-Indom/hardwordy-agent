# -*- coding: utf-8 -*-
import os, json, sys
sys.path.insert(0, os.getcwd())
ROOT = os.getcwd()
out = []
for p in ("data/config.json", "config.json"):
    q = os.path.join(ROOT, p)
    if os.path.exists(q):
        s = open(q, encoding="utf-8", errors="ignore").read()
        out.append("== %s len=%d" % (p, len(s)))
        for ln in s.splitlines():
            if "collab" in ln or "eco" in ln or "supervis" in ln:
                out.append(ln.strip()[:200])
try:
    from backend import subagent as sa
    out.append("collab_eco_mode() -> %s" % sa.collab_eco_mode())
except Exception as e:
    out.append("import err: %r" % (e,))
open(os.path.join(ROOT, "_tmp_review_out3.txt"), "w", encoding="utf-8").write("\n".join(out))
print("ok")
