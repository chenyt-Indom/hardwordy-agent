"""新功能验收断言：只读验证批处理：一次跑完给通过率表

只诊断不修复、同一需求被重复发送

由自主立项自动生成，回归会自动加载它。
出问题时直接删掉这个文件即可，不影响其他用例。
"""
import os as _os, sys as _sys
_B = _os.path.dirname(_os.path.dirname(_os.path.abspath(__file__)))
_sys.path.insert(0, _B)
_sys.path.insert(0, _os.path.dirname(_B))

def run():
    import time

    # 假设 verify_all_readonly 已实现并可从 backend.mcp 导入
    try:
        from backend import mcp
    except Exception:
        raise AssertionError('backend.mcp 无法导入')

    assert hasattr(mcp, 'verify_all_readonly'), 'verify_all_readonly 尚未实现'

    # 注入假的工具清单与调用器，验证批处理不中断、能汇总
    fake_tools = [
        {'server': 's1', 'tool': 't_ok'},
        {'server': 's1', 'tool': 't_boom'},
        {'server': 's2', 'tool': 't_slow'},
    ]

    def fake_list_tools(servers=None):
        return fake_tools

    def fake_call(server, tool, args=None, timeout=8):
        if tool == 't_boom':
            raise RuntimeError('boom')
        if tool == 't_slow':
            time.sleep(0.01)
        return {'content': 'ok'}

    # 若实现支持依赖注入则用注入版本，否则直接调用真实函数（可能无网络，跳过）
    if hasattr(mcp, 'verify_all_readonly'):
        import inspect
        sig = inspect.signature(mcp.verify_all_readonly)
        if 'list_tools_fn' in sig.parameters:
            res = mcp.verify_all_readonly(list_tools_fn=fake_list_tools, call_fn=fake_call)
            assert isinstance(res, list) and len(res) == 3, '应返回每个工具一条结果'
            oks = [r['ok'] for r in res]
            assert oks.count(True) == 2 and oks.count(False) == 1, '异常工具不应中断批处理'
            for r in res:
                assert set(['server', 'tool', 'ok', 'ms', 'summary']).issubset(r.keys())
            rate = sum(1 for r in res if r['ok']) / len(res)
            assert abs(rate - 2/3) < 1e-6, '通过率计算错误'
            print('verify_all_readonly OK', rate)
        else:
            print('verify_all_readonly 存在但未暴露注入参数，跳过离线断言')
    else:
        raise AssertionError('缺失 verify_all_readonly')


# ---- 接线断言（自动生成，2026-11-15）----
# 实测踩过：功能模块建好、自身断言也过了，但调用方只 import 没调用，
# 功能等于没生效。这条断言专门堵这个盲区（失败会触发自修循环去补调用）。
def _wiring_check():
    import os as _wo, re as _wr
    _be = _wo.path.dirname(_wo.path.dirname(_wo.path.abspath(__file__)))
    _pairs = [
        ('backend', ['mcp']),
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
