"""新功能验收断言：盯梢令：一句话订阅，卡片滚动回报

定时任务配置门槛高；用户画像要求「它自己盯着做」

由自主立项自动生成，回归会自动加载它。
出问题时直接删掉这个文件即可，不影响其他用例。
"""
import os as _os, sys as _sys
_B = _os.path.dirname(_os.path.dirname(_os.path.abspath(__file__)))
_sys.path.insert(0, _B)
_sys.path.insert(0, _os.path.dirname(_B))

def run():
    import sys, re
    sys.path.insert(0, 'backend')
    from backend import main

    # 解析自然语言盯梢指令
    res = main.watch_parse('盯着 https://example.com 每天看有没有更新')
    assert isinstance(res, dict), 'watch_parse 应返回 dict'
    assert res.get('url') == 'https://example.com', 'URL 抽取错误'
    assert res.get('frequency') in ('daily', '每天', '1d'), '频率抽取错误'
    assert res.get('change_criteria'), '缺少变化判据'

    # 列表接口应包含刚解析的任务
    lst = main.watch_list()
    assert any(t.get('url') == 'https://example.com' for t in lst), '任务未进入列表'

    # 卡片渲染函数存在且返回含最近结论的字符串
    html = main.__dict__.get('renderWatchCard')
    if html is None:
        import taskcard
        html = taskcard.renderWatchCard
    out = html({'url': 'https://example.com', 'history': [{'summary': '无变化'}, {'summary': '标题变了'}]})
    assert isinstance(out, str) and 'https://example.com' in out, '卡片渲染异常'
    print('OK')


# ---- 接线断言（自动生成，2026-11-15）----
# 实测踩过：功能模块建好、自身断言也过了，但调用方只 import 没调用，
# 功能等于没生效。这条断言专门堵这个盲区（失败会触发自修循环去补调用）。
def _wiring_check():
    import os as _wo, re as _wr
    _be = _wo.path.dirname(_wo.path.dirname(_wo.path.abspath(__file__)))
    _pairs = [
        ('backend', ['main']),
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
