"""新功能验收断言：待办监护员：一句话创建后台巡检，条件满足主动带结果来找你

对应预判「要求助手盯着某件事」+ 摩擦点「同一需求被重复发送187次」（用户反复交代同一件事）

由自主立项自动生成，回归会自动加载它。
出问题时直接删掉这个文件即可，不影响其他用例。
"""
import os as _os, sys as _sys
_B = _os.path.dirname(_os.path.dirname(_os.path.abspath(__file__)))
_sys.path.insert(0, _B)
_sys.path.insert(0, _os.path.dirname(_B))

def run():
    import sys, types, time
    # 模拟 backend.jobplan 模块
    mod = types.ModuleType('jobplan')
    class DummyScheduler:
        def __init__(self): self.jobs=[]
        def add_job(self, fn, interval): self.jobs.append((fn, interval))
        def run_pending(self):
            for fn,_ in self.jobs: fn()
    mod.scheduler = DummyScheduler()
    mod.livecard_queue = []
    def create_watch(condition_desc, check_fn_hint, interval):
        def check():
            if check_fn_hint():
                mod.livecard_queue.append({'title': condition_desc, 'buttons': ['查看详情', '一键执行下一步']})
        mod.scheduler.add_job(check, interval)
        return True
    mod.create_watch = create_watch
    sys.modules['jobplan'] = mod
    from backend import jobplan
    jobplan.create_watch('磁盘满', lambda: True, 5)
    jobplan.scheduler.run_pending()
    assert len(jobplan.livecard_queue) == 1
    assert '查看详情' in jobplan.livecard_queue[0]['buttons']
    print('OK')


# ---- 接线断言（自动生成，2026-11-15）----
# 实测踩过：功能模块建好、自身断言也过了，但调用方只 import 没调用，
# 功能等于没生效。这条断言专门堵这个盲区（失败会触发自修循环去补调用）。
def _wiring_check():
    import os as _wo, re as _wr
    _be = _wo.path.dirname(_wo.path.dirname(_wo.path.abspath(__file__)))
    _pairs = [
        ('backend', ['jobplan']),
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
