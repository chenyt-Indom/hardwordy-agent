"""新功能验收断言：只读验证闭环卡：检查了哪些/返回什么/是否正常/结论

只读验证请求不闭环，用户被迫重复发送同一句

由自主立项自动生成，回归会自动加载它。
出问题时直接删掉这个文件即可，不影响其他用例。
"""
import os as _os, sys as _sys
_B = _os.path.dirname(_os.path.dirname(_os.path.abspath(__file__)))
_sys.path.insert(0, _B)
_sys.path.insert(0, _os.path.dirname(_B))

def run():
    import sys, os, json
    sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), 'backend'))
    from verifycard import run_readonly_checks
    checks = [
        {'name': 'import_main', 'fn': lambda: 'ok'},
        {'name': 'always_fail', 'fn': lambda: (_ for _ in ()).throw(RuntimeError('boom'))},
    ]
    r = run_readonly_checks(checks)
    assert isinstance(r, dict) and 'items' in r and 'conclusion' in r
    items = r['items']
    assert len(items) == 2, len(items)
    for it in items:
        for k in ('name', 'result', 'ok'):
            assert k in it, (k, it)
        assert isinstance(it['ok'], bool)
    by = {it['name']: it for it in items}
    assert by['import_main']['ok'] is True
    assert by['always_fail']['ok'] is False
    assert isinstance(r['conclusion'], str) and r['conclusion'].strip()
    assert 'always_fail' in r['conclusion'] or '失败' in r['conclusion']
    json.dumps(r, ensure_ascii=False)
    print('verifycard ok')


# ---- 接线断言（自动生成，2026-11-15）----
# 实测踩过：功能模块建好、自身断言也过了，但调用方只 import 没调用，
# 功能等于没生效。这条断言专门堵这个盲区（失败会触发自修循环去补调用）。
def _wiring_check():
    import os as _wo, re as _wr
    _be = _wo.path.dirname(_wo.path.dirname(_wo.path.abspath(__file__)))
    _pairs = [
        ('verifycard', ['run_readonly_checks']),
    ]
    _bad = []
    for _mod, _fns in _pairs:
        if not _wo.path.isfile(_wo.path.join(_be, _mod + '.py')):
            continue
        _hit = False
        for _fn in _fns:
            for _f in _wo.listdir(_be):
                if not _f.endswith('.py') or _f == _mod + '.py':
                    continue
                try:
                    _s = open(_wo.path.join(_be, _f), encoding='utf-8', errors='ignore').read()
                except Exception:
                    continue
                if _wr.search(r'\b' + _wr.escape(_fn) + r'\s*\(', _s):
                    _hit = True
                    break
            if _hit:
                break
        if not _hit:
            _bad.append('%s 里的 %s 没有被任何其他模块调用（只 import 不算接线）'
                        % (_mod, '/'.join(_fns)))
    assert not _bad, '功能未接入主链路：' + '；'.join(_bad)

def _with_wiring(fn):
    def _wrapped():
        fn()
        _wiring_check()
    return _wrapped

# ⚠️ 用**装饰器包装**而不是再写一个 def run：
#   2026-11-15 实测，重定义 run 会被静态自检判成「同名函数定义两次」（mid），
#   而且模型自己若也写了 _orig_run 会互相覆盖。包装法只保留模型那一个 run。
if callable(globals().get('run')):
    run = _with_wiring(run)
else:
    def run():
        _wiring_check()
