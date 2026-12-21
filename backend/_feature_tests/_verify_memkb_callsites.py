# -*- coding: utf-8 -*-
"""调用点扫描：memory/memvec/kb/ragchunk/ragstore/deepread/embed
静态检查：别名解析 -> 符号是否存在 -> 参数个数/关键字是否与定义一致。
用法: python _verify_memkb_callsites.py [输出json路径]
"""
import ast, io, json, os, sys

BASE = r"D:\local-multimodal-src\backend"
DEFS = ["memory", "memvec", "kb", "ragchunk", "ragstore", "deepread", "embed"]
CALLERS = ["main.py", "tools.py", "self_iterate.py", "subagent.py"]


def src_of(path):
    return io.open(path, encoding="utf-8", errors="replace").read()


def build_defs():
    out = {}
    for m in DEFS:
        p = os.path.join(BASE, m + ".py")
        tree = ast.parse(src_of(p))
        sym = {}
        for n in tree.body:
            if isinstance(n, (ast.FunctionDef, ast.AsyncFunctionDef)):
                a = n.args
                pos = [x.arg for x in a.posonlyargs + a.args]
                kw = [x.arg for x in a.kwonlyargs]
                ndef = len(a.defaults)
                kwdef = sum(1 for d in a.kw_defaults if d is not None)
                sym[n.name] = dict(kind="func", line=n.lineno, pos=pos, kw=kw,
                                   n_required=len(pos) - ndef, n_pos=len(pos),
                                   kw_required=len(kw) - kwdef,
                                   vararg=a.vararg is not None, kwarg=a.kwarg is not None,
                                   async_=isinstance(n, ast.AsyncFunctionDef))
            elif isinstance(n, ast.ClassDef):
                sym[n.name] = dict(kind="class", line=n.lineno)
            elif isinstance(n, ast.Assign):
                for t in n.targets:
                    if isinstance(t, ast.Name):
                        sym[t.id] = dict(kind="var", line=n.lineno)
            elif isinstance(n, ast.AnnAssign) and isinstance(n.target, ast.Name):
                sym[n.target.id] = dict(kind="var", line=n.lineno)
        # also names assigned at module level via try/except or if (e.g. import fallbacks)
        for n in ast.walk(tree):
            if isinstance(n, ast.Assign):
                for t in n.targets:
                    if isinstance(t, ast.Name) and t.id not in sym:
                        sym[t.id] = dict(kind="var?", line=n.lineno)
        out[m] = sym
    return out


def file_alias_imports(tree):
    """return: list of (alias, module, lineno) for `from . import X as Y` / `import backend.X as Y`"""
    imps = []
    for n in ast.walk(tree):
        if isinstance(n, ast.ImportFrom):
            mod = n.module or ""
            if n.level >= 1:
                for a in n.names:
                    if a.name in DEFS:
                        imps.append((a.asname or a.name, a.name, n.lineno))
            elif mod.startswith("backend."):
                for a in n.names:
                    if a.name in DEFS:
                        imps.append((a.asname or a.name, a.name, n.lineno))
        elif isinstance(n, ast.Import):
            for a in n.names:
                leaf = a.name.split(".")[-1]
                if leaf in DEFS and ("backend." in a.name or a.name in DEFS):
                    imps.append((a.asname or leaf, leaf, n.lineno))
    return imps


def analyze_file(fname, defs):
    path = os.path.join(BASE, fname)
    tree = ast.parse(src_of(path))
    imps = file_alias_imports(tree)
    alias2mod = {a: m for a, m, _ in imps}
    results = []

    # scope-aware: for each call node, check alias visible
    class V(ast.NodeVisitor):
        def __init__(self):
            self.stack = [set(alias2mod.keys())]  # module-level aliases visible

        def visit_FunctionDef(self, node):
            local = set()
            for sub in ast.walk(node):
                if isinstance(sub, ast.ImportFrom) and (sub.module or "") in ("", None):
                    for a in sub.names:
                        if a.name in DEFS:
                            local.add(a.asname or a.name)
            self.stack.append(self.stack[-1] | local)
            self.generic_visit(node)
            self.stack.pop()

        visit_AsyncFunctionDef = visit_FunctionDef

        def visit_Call(self, node):
            f = node.func
            if isinstance(f, ast.Attribute) and isinstance(f.value, ast.Name) and f.value.id in alias2mod:
                mod = alias2mod[f.value.id]
                sym = f.attr
                visible = f.value.id in self.stack[-1]
                rec = dict(file=fname, line=node.lineno, mod=mod, sym=sym,
                           visible=visible, has_star=any(isinstance(a, ast.Starred) for a in node.args),
                           has_dstar=any(k.arg is None for k in node.keywords),
                           npos=len([a for a in node.args if not isinstance(a, ast.Starred)]),
                           kws=[k.arg for k in node.keywords if k.arg])
                results.append(rec)
            self.generic_visit(node)

    V().visit(tree)
    # also collect attribute accesses (non-call) e.g. kb.SOME_CONST
    return results, tree


def check_call(rec, defs):
    d = defs[rec["mod"]].get(rec["sym"])
    if d is None:
        return "MISSING: 符号不存在"
    if not rec["visible"]:
        return "UNVISIBLE_ALIAS"
    if d["kind"] != "func":
        return "OK_NONFUNC" if rec["npos"] == 0 and not rec["kws"] else "CHECK_NONFUNC_CALL"
    if rec["has_star"] or rec["has_dstar"]:
        return "UNKNOWN_STAR"
    npos = rec["npos"]
    kws = [k for k in rec["kws"]]
    if npos > d["n_pos"] and not d["vararg"]:
        return f"TOO_MANY_POS: 传{npos} 定义最多{d['n_pos']}"
    if npos < d["n_required"] and not d["vararg"]:
        # maybe supplied via kw
        missing = [p for p in d["pos"][npos:d["n_required"]] if p not in kws]
        if missing and not d["kwarg"]:
            return f"TOO_FEW_POS: 缺 {missing}"
    allowed = set(d["pos"]) | set(d["kw"])
    if not d["kwarg"]:
        bad = [k for k in kws if k not in allowed]
        if bad:
            return f"BAD_KW: {bad}"
    for k in kws:
        if k in d["pos"] and d["pos"].index(k) < npos:
            return f"DUP_POS_KW: {k}"
    return "OK"


def main():
    defs = build_defs()
    allcalls = []
    for f in CALLERS:
        recs, tree = analyze_file(f, defs)
        for r in recs:
            r["status"] = check_call(r, defs)
        allcalls.extend(recs)

    # summary stats
    from collections import Counter, defaultdict
    by_mod = Counter(r["mod"] for r in allcalls)
    by_status = Counter(r["status"] for r in allcalls)
    print("total calls:", len(allcalls))
    print("by module:", dict(by_mod))
    print("by status:", dict(by_status))
    bad = [r for r in allcalls if r["status"] not in ("OK", "OK_NONFUNC")]
    print("\n-- 非 OK (%d)" % len(bad))
    for r in bad:
        print(f"  {r['file']}:{r['line']} {r['mod']}.{r['sym']} -> {r['status']}")

    # unique symbol coverage
    uniq = defaultdict(list)
    for r in allcalls:
        uniq[(r["mod"], r["sym"])].append(r)

    print("\n-- unique symbols:", len(uniq))
    out = []
    for (m, s), rs in sorted(uniq.items()):
        d = defs[m].get(s)
        dline = d["line"] if d else None
        okn = sum(1 for r in rs if r["status"] == "OK")
        out.append(dict(mod=m, sym=s, def_line=dline, n_calls=len(rs),
                        status=Counter(r["status"] for r in rs).most_common(),
                        spots=[(r["file"], r["line"]) for r in rs][:8]))
    json.dump(dict(defs=defs, calls=allcalls, uniq=out),
              open(sys.argv[1] if len(sys.argv) > 1 else "_verify_memkb_callsites.json", "w", encoding="utf-8"),
              ensure_ascii=False, indent=1)


if __name__ == "__main__":
    main()
