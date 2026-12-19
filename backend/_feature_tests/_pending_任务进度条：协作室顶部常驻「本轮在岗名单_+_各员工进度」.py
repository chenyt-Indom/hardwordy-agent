"""新功能验收断言：任务进度条：协作室顶部常驻「本轮在岗名单 + 各员工进度」

用户无法一眼确认在岗名单与进度，只能翻消息或重复催促。

由自主立项自动生成，回归会自动加载它。
出问题时直接删掉这个文件即可，不影响其他用例。
"""
import os as _os, sys as _sys
_B = _os.path.dirname(_os.path.dirname(_os.path.abspath(__file__)))
_sys.path.insert(0, _B)
_sys.path.insert(0, _os.path.dirname(_B))

def run():
    import os, tempfile
    from backend import collab_room as cr

    orig = getattr(cr, 'ROOM_FILE', None)
    tmp = tempfile.mkdtemp()
    cr.ROOM_FILE = os.path.join(tmp, 'room.jsonl')
    try:
        cr.post_stream('main', 'instruction', '开始', progress=0)
        cr.post_stream('sub1', 'progress', '进行中', progress=40)
        st = cr.room_status()
        assert isinstance(st, dict)
        assert 'active' in st and 'progress' in st and 'gen' in st
        assert 'sub1' in st['progress'] and st['progress']['sub1'] == 40
        assert 'sub1' in st['active']
        cr.post_stream('sub1', 'progress', '完成', progress=100)
        st2 = cr.room_status()
        assert st2['progress']['sub1'] == 100
    finally:
        if orig is not None:
            cr.ROOM_FILE = orig
    print('ok')


# ---- 接线断言（自动生成，2026-11-15）----
# 实测踩过：功能模块建好、自身断言也过了，但调用方只 import 没调用，
# 功能等于没生效。这条断言专门堵这个盲区（失败会触发自修循环去补调用）。
def _wiring_check():
    import os as _wo, re as _wr
    _be = _wo.path.dirname(_wo.path.dirname(_wo.path.abspath(__file__)))
    _pairs = [
        ('backend', ['collab_room']),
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
