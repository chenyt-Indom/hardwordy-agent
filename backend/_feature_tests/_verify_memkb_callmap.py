# -*- coding: utf-8 -*-
"""调用点扫描：memory/memvec/kb/ragchunk/ragstore/deepread/embed 的跨模块调用核对。
只读分析，不改动任何用户数据。输出同目录 _verify_memkb_callmap_out.txt
"""
import os, ast, io, json

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))  # backend/
MODS = ["memory", "memvec", "kb", "ragchunk", "ragstore", "deepread", "embed"]
SKIP = (".bak", "_bak", "__pycache__", "_debug_archive", "_pysite", "site-packages")


def defs_of(mod):
    p = os.path.join(ROOT, mod + ".py")
    src = open(p, encoding="utf-8", errors="replace").read()
    t = ast.parse(src)
    out = {}
    for n in t.body:
        if isinstance(n, (ast.FunctionDef, ast.AsyncFunctionDef)):
            a = n.args
            out[n.name] = dict(line=n.lineno, pos=len(a.args), names=[x.arg for x in a.args],
                               kwonly=[x.arg for x in a.kwonlyargs],
                               vararg=bool(a.vararg), kwarg=bool(a.kwarg),
                               ndefaults=len(a.defaults), deco=[ast.unparse(d) for d in n.decorator_list])
        elif isinstance(n, ast.ClassDef):
            for s in n.body:
                if isinstance(s, (ast.FunctionDef, ast.AsyncFunctionDef)):
                    a = s.args
                    out[n.name + "." + s.name] = dict(line=s.lineno, pos=len(a.args), names=[x.arg for x in a.args],
                                                      kwonly=[x.arg for x in a.kwonlyargs],
                                                      vararg=bool(a.vararg), kwarg=bool(a.kwarg),
                                                      ndefaults=len(a.defaults), deco=[ast.unparse(d) for d in s.decorator_list])
    return out


def all_alias(tree):
    al = {}
    for n in ast.walk(tree):
        if isinstance(n, ast.ImportFrom):
            if n.module is None:
                for a in n.names:
                    if a.name in MODS:
                        al.setdefault(a.asname or a.name, set()).add(a.name)
            else:
                m = n.module.split(".")[-1]
                if m in MODS:
                    for a in n.names:
                        al.setdefault(a.asname or a.name, set()).add(m)
                elif n.module in ("backend", "backend.main"):
                    for a in n.names:
                        if a.name in MODS:
                            al.setdefault(a.asname or a.name, set()).add(a.name)
        elif isinstance(n, ast.Import):
            for a in n.names:
                m = a.name.split(".")[-1]
                if m in MODS and "." in a.name:
                    al.setdefault(a.asname or m, set()).add(m)
    return al


def scan():
    files = []
    for dp, dn, fn in os.walk(ROOT):
        dn[:] = [d for d in dn if not any(s in d for s in SKIP)]
        for f in fn:
            if f.endswith(".py") and not any(s in f for s in SKIP):
                files.append(os.path.join(dp, f))
    files.sort()
    defs = {m: defs_of(m) for m in MODS}
    calls = []      # (mod, fn, file, line, npos, kws)
    unresolved = []  # alias name calls to unknown attr
    for fp in files:
        try:
            tree = ast.parse(open(fp, encoding="utf-8", errors="replace").read())
        except Exception as e:
            unresolved.append(("PARSEERR", os.path.relpath(fp, ROOT), str(e)))
            continue
        rel = os.path.relpath(fp, ROOT)
        al = all_alias(tree)
        for n in ast.walk(tree):
            if isinstance(n, ast.Call) and isinstance(n.func, ast.Attribute) and isinstance(n.func.value, ast.Name):
                a = n.func.value.id
                if a in al and len(al[a]) == 1:
                    m = list(al[a])[0]
                    calls.append((m, n.func.attr, rel, n.lineno, len(n.args), [k.arg for k in n.keywords if k.arg]))
    return files, defs, calls, unresolved


def main():
    files, defs, calls, unresolved = scan()
    out = io.StringIO()
    w = out.write
    w("# 调用点扫描输出  生成时间: %s\n" % __import__("time").strftime("%Y-%m-%d %H:%M:%S"))
    w("扫描 .py 文件数: %d\n" % len(files))
    w("别名调用点总数: %d\n\n" % len(calls))

    # 1) 每模块被调用的函数清单
    bymod = {}
    for m, fn, rel, ln, np, kws in calls:
        bymod.setdefault(m, {}).setdefault(fn, []).append((rel, ln, np, kws))

    problems = []
    for m in MODS:
        w("=" * 70 + "\n## %s.py  定义 %d 个函数\n" % (m, len(defs[m])))
        for fn, sites in sorted(bymod.get(m, {}).items()):
            d = defs[m].get(fn)
            if d is None:
                problems.append("MISSING_DEF %s.%s  调用于 %s" % (m, fn, sites[0][:2]))
                w("  [X] %-22s 定义不存在! 调用 %d 处: %s\n" % (fn, len(sites), [(s[0], s[1]) for s in sites]))
                continue
            bad = []
            for rel, ln, np, kws in sites:
                # max positional accepted
                if not d["vararg"]:
                    maxpos = d["pos"] + len(d["kwonly"])
                    if np > maxpos:
                        bad.append("pos过多 %s:%d pos=%d max=%d" % (rel, ln, np, maxpos))
                valid_kw = set(d["names"][1:] if d["names"] and d["names"][0] in ("self", "cls") else d["names"]) | set(d["kwonly"])
                if not d["kwarg"]:
                    for k in kws:
                        if k not in valid_kw:
                            bad.append("未知kw=%s %s:%d" % (k, rel, ln))
                # 必填参数缺失（估算：总传入 < pos-ndefaults 且无 vararg/kwarg）
                req = d["pos"] - d["ndefaults"]
                if not d["vararg"] and not d["kwarg"] and np + len(kws) < req and len(kws) == 0:
                    bad.append("参数不足 %s:%d 传入%d 必填%d" % (rel, ln, np, req))
            flag = "  [X] " if bad else "  [ok]"
            w("%s%-22s 定义 L%-5d 参数(%d)=%s  调用%d处\n" % (flag, fn, d["line"], d["pos"], ",".join(d["names"]), len(sites)))
            for rel, ln, np, kws in sites[:8]:
                w("        -> %s:%d pos=%d kw=%s\n" % (rel, ln, np, kws))
            if len(sites) > 8:
                w("        -> ... 共%d处\n" % len(sites))
            if bad:
                problems.append("%s.%s: %s" % (m, fn, "; ".join(bad)))
                for b in bad:
                    w("        !! %s\n" % b)
    w("\n" + "=" * 70 + "\n## 问题汇总 (%d)\n" % len(problems))
    for p in problems:
        w(" - " + p + "\n")
    w("\n## unresolved: %d\n" % len(unresolved))
    for u in unresolved[:20]:
        w(" - " + str(u) + "\n")

    # 2) 未被任何模块调用的关键符号（用清单核对）
    KEY = {
        "memvec": ["search", "sync", "touch", "rebuild", "status"],
        "kb": ["search", "build_rag_context", "reindex", "ensure_index", "tree_text", "index_status", "chunk_counts", "save_document"],
        "deepread": ["run_kb", "run_mem", "verify_kb", "verify_mem", "status", "info", "deep_read_kb", "deep_read_mem", "qa_kb", "qa_mem", "scan_kb", "diff_kb"],
        "ragstore": ["mem_replace", "kb_replace_all", "kb_put_doc", "kb_load", "mem_load", "pending_add", "pending_take", "pending_done"],
        "ragchunk": ["semantic_chunks", "classify_chunks", "group_similar", "topic_summary", "paragraph_spans", "embed_texts"],
        "memory": ["get_long", "set_long", "merge_long", "update_long", "drop_long", "get_short", "set_short", "merge_short", "update_short", "drop_short", "build_context", "search_all", "search_memories", "save_transcript", "read_transcript", "search_transcripts", "usage", "release"],
        "embed": ["embed_texts", "probe", "available", "info", "signature"],
    }
    w("\n" + "=" * 70 + "\n## 关键符号定义/调用对照\n")
    for m, names in KEY.items():
        for nm in names:
            d = defs[m].get(nm)
            sites = bymod.get(m, {}).get(nm, [])
            w("%-9s %-22s def=%-6s sites=%d  %s\n" % (
                m, nm, ("L%d" % d["line"]) if d else "NONE", len(sites),
                " ".join("%s:%d" % (s[0], s[1]) for s in sites[:4])))

    # 3) 输出 JSON 便于二次处理
    with open(os.path.join(os.path.dirname(os.path.abspath(__file__)), "_verify_memkb_callmap_out.txt"), "w", encoding="utf-8") as f:
        f.write(out.getvalue())
    print(out.getvalue()[:200])
    print("bytes written:", os.path.getsize(os.path.join(os.path.dirname(os.path.abspath(__file__)), "_verify_memkb_callmap_out.txt")))


if __name__ == "__main__":
    main()
