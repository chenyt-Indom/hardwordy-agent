"""新功能验收断言：交付前需求清单自检卡

验收打回仍报完成

由自主立项自动生成，回归会自动加载它。
出问题时直接删掉这个文件即可，不影响其他用例。
"""
import os as _os, sys as _sys
_B = _os.path.dirname(_os.path.dirname(_os.path.abspath(__file__)))
_sys.path.insert(0, _B)
_sys.path.insert(0, _os.path.dirname(_B))

def run():
    import sys
    sys.path.insert(0, 'backend')
    import main as m
    fn = getattr(m, '_delivery_checklist', None)
    assert fn is not None, '缺少 _delivery_checklist'
    reqs = ['需要实景图', '排版紧凑', '字体不单调']
    art_ok = {'has_real_photo': True, 'layout_compact': True, 'font_variety': 3}
    art_bad = {'has_real_photo': False, 'layout_compact': True, 'font_variety': 1}
    res_ok = fn(reqs, art_ok)
    res_bad = fn(reqs, art_bad)
    assert isinstance(res_ok, list) and len(res_ok) == len(reqs), res_ok
    for r in res_ok:
        assert set(['item', 'pass', 'note']).issubset(r.keys()), r
    assert all(r['pass'] for r in res_ok), res_ok
    assert any(not r['pass'] for r in res_bad), res_bad
    msg = getattr(m, '_delivery_message', None)
    if msg:
        text = msg(res_bad)
        assert '未过验收' in text and '是否先看' in text, text
    print('ok')
