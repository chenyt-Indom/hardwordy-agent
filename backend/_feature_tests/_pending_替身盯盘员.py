"""新功能验收断言：替身盯盘员

同一需求被重复发送 364 次

由自主立项自动生成，回归会自动加载它。
出问题时直接删掉这个文件即可，不影响其他用例。
"""
import os as _os, sys as _sys
_B = _os.path.dirname(_os.path.dirname(_os.path.abspath(__file__)))
_sys.path.insert(0, _B)
_sys.path.insert(0, _os.path.dirname(_B))

def run():
    import sys, time
    sys.path.insert(0, 'backend')
    from backend import tools

    assert hasattr(tools, 'watch_start') and hasattr(tools, 'watch_status') and hasattr(tools, 'watch_stop'), '缺少 watch_* 工具'

    t0 = time.time()
    r1 = tools.watch_start('https://example.com/price', interval=60)
    elapsed = time.time() - t0
    assert elapsed < 2.0, 'watch_start 应立即返回，不应阻塞等待抓取'
    assert isinstance(r1, dict) and r1.get('task_id'), 'watch_start 应返回 task_id'

    r2 = tools.watch_start('https://example.com/price', interval=60)
    assert r2.get('task_id') == r1.get('task_id'), '同一 URL 重复 watch_start 应幂等返回同一 task_id'

    st = tools.watch_status(r1['task_id'])
    assert isinstance(st, dict) and st.get('state') in ('running', 'pending', 'active'), 'watch_status 应返回运行态'

    tools.watch_stop(r1['task_id'])
    st2 = tools.watch_status(r1['task_id'])
    assert st2.get('state') == 'stopped', 'watch_stop 后状态应为 stopped'
    print('PASS')


# ---- 接线断言（自动生成，2026-11-15）----
# 实测踩过：功能模块建好、自身断言也过了，但调用方只 import 没调用，
# 功能等于没生效。这条断言专门堵这个盲区（失败会触发自修循环去补调用）。
def _wiring_check():
    import os as _wo, re as _wr
    _be = _wo.path.dirname(_wo.path.dirname(_wo.path.abspath(__file__)))
    _pairs = [
        ('backend', ['tools']),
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
