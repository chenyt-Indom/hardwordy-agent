"""新功能验收断言：写入结果回执卡

写入失败仍报成功（尺子 fail-04）

由自主立项自动生成，回归会自动加载它。
出问题时直接删掉这个文件即可，不影响其他用例。
"""
import os as _os, sys as _sys
_B = _os.path.dirname(_os.path.dirname(_os.path.abspath(__file__)))
_sys.path.insert(0, _B)
_sys.path.insert(0, _os.path.dirname(_B))

def run():
    import os, tempfile, sys
    sys.path.insert(0, 'backend')
    from backend import file_tools
    from pathlib import Path

    tmp = tempfile.mkdtemp()
    ro = Path(tmp) / 'ro'
    ro.mkdir()
    os.chmod(ro, 0o500)
    try:
        target = ro / 'x.txt'
        res = file_tools.write_text_file(str(target), 'hello')
        assert isinstance(res, dict), 'write_text_file 应返回 dict 回执'
        assert 'ok' in res and 'path' in res and 'err' in res and 'hint' in res, '回执缺少统一字段'
        assert res['ok'] is False, '只读目录写入应返回 ok=False'
        assert res['err'], '失败时 err 不应为空'
        assert res['hint'], '失败时 hint 应给出替代路径'
    finally:
        os.chmod(ro, 0o700)

    ok_target = Path(tmp) / 'ok.txt'
    res2 = file_tools.write_text_file(str(ok_target), 'hello')
    assert res2['ok'] is True, '正常写入应返回 ok=True'
    assert ok_target.read_text() == 'hello', '文件内容应写入成功'
    print('PASS')


# ---- 接线断言（自动生成，2026-11-15）----
# 实测踩过：功能模块建好、自身断言也过了，但调用方只 import 没调用，
# 功能等于没生效。这条断言专门堵这个盲区（失败会触发自修循环去补调用）。
def _wiring_check():
    import os as _wo, re as _wr
    _be = _wo.path.dirname(_wo.path.dirname(_wo.path.abspath(__file__)))
    _pairs = [
        ('backend', ['file_tools']),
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
