"""新功能验收断言：任务台账：每轮改动自动出「已完成/未完成/待验证」清单

同一需求被重复发送 208 次；改完不验证 34 次

由自主立项自动生成，回归会自动加载它。
出问题时直接删掉这个文件即可，不影响其他用例。
"""
import os as _os, sys as _sys
_B = _os.path.dirname(_os.path.dirname(_os.path.abspath(__file__)))
_sys.path.insert(0, _B)
_sys.path.insert(0, _os.path.dirname(_B))

def run():
    import os, sys, json, tempfile
    sys.path.insert(0, os.path.abspath('.'))
    from backend import task_ledger as tl

    tmp = tempfile.mkdtemp()
    path = os.path.join(tmp, 'task_ledger.jsonl')
    if hasattr(tl, 'set_path'):
        tl.set_path(path)
    else:
        tl.LEDGER_PATH = path

    a = tl.register('需求A')
    b = tl.register('需求B')
    assert len(tl.list_open()) == 2, 'register 后应有 2 条未完成'

    tl.update(a, 'done')
    assert len(tl.list_open()) == 1, 'done 后应剩 1 条未完成'

    raised = False
    try:
        tl.update(b, 'verified')
    except Exception:
        raised = True
    assert raised, '无验证输出不得直接标 verified'

    raised2 = False
    try:
        tl.update(b, 'bogus_status')
    except Exception:
        raised2 = True
    assert raised2, '非法状态必须被拒绝'

    with open(path, 'r', encoding='utf-8') as f:
        lines = [json.loads(l) for l in f if l.strip()]
    assert len(lines) >= 2, '台账应落盘为 jsonl'
    print('OK')


# ---- 接线断言（自动生成，2026-11-15）----
# 实测踩过：功能模块建好、自身断言也过了，但调用方只 import 没调用，
# 功能等于没生效。这条断言专门堵这个盲区（失败会触发自修循环去补调用）。
def _wiring_check():
    import os as _wo, re as _wr
    _be = _wo.path.dirname(_wo.path.dirname(_wo.path.abspath(__file__)))
    _pairs = [
        ('backend', ['task_ledger']),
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
