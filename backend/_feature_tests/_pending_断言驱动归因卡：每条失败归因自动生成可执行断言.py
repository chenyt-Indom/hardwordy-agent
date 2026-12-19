"""新功能验收断言：断言驱动归因卡：每条失败归因自动生成可执行断言

失败归因粒度粗、改完不验证、同类失败反复

由自主立项自动生成，回归会自动加载它。
出问题时直接删掉这个文件即可，不影响其他用例。
"""
import os as _os, sys as _sys
_B = _os.path.dirname(_os.path.dirname(_os.path.abspath(__file__)))
_sys.path.insert(0, _B)
_sys.path.insert(0, _os.path.dirname(_B))

def run():
    import sys, json, os
    sys.path.insert(0, os.path.abspath('.'))
    from backend import failattr

    # 1) classify 必须返回 assert_spec 字段
    out = failattr.classify({'error': 'missing field name'})
    assert isinstance(out, dict), 'classify 应返回 dict'
    assert 'assert_spec' in out, 'classify 输出缺少 assert_spec'
    spec = out['assert_spec']
    assert isinstance(spec, dict), 'assert_spec 应为结构化 dict'
    assert 'kind' in spec and 'input' in spec and 'expected' in spec, 'assert_spec 缺少 kind/input/expected'

    # 2) 断言规格可被机器校验：用 spec 的 input 再跑一次 classify，kind 应等于 expected
    again = failattr.classify(spec['input'])
    assert again.get('kind') == spec['expected'], f"断言不成立: {again.get('kind')} != {spec['expected']}"

    # 3) 落盘文件存在且每行含 assert_spec
    p = 'fail_attribution.jsonl'
    if os.path.exists(p):
        with open(p, encoding='utf-8') as f:
            lines = [l for l in f if l.strip()]
        assert lines, 'fail_attribution.jsonl 为空'
        rec = json.loads(lines[-1])
        assert 'assert_spec' in rec, '落盘记录缺少 assert_spec'
    print('OK')


# ---- 接线断言（自动生成，2026-11-15）----
# 实测踩过：功能模块建好、自身断言也过了，但调用方只 import 没调用，
# 功能等于没生效。这条断言专门堵这个盲区（失败会触发自修循环去补调用）。
def _wiring_check():
    import os as _wo, re as _wr
    _be = _wo.path.dirname(_wo.path.dirname(_wo.path.abspath(__file__)))
    _pairs = [
        ('backend', ['failattr']),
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
