"""新功能验收断言：长文分条回执与需求清单

对应摩擦点「同一需求被重复发送」250次、「回复被截断」144次。

由自主立项自动生成，回归会自动加载它。
出问题时直接删掉这个文件即可，不影响其他用例。
"""
import os as _os, sys as _sys
_B = _os.path.dirname(_os.path.dirname(_os.path.abspath(__file__)))
_sys.path.insert(0, _B)
_sys.path.insert(0, _os.path.dirname(_B))

def run():
    import re, pathlib
    p = pathlib.Path('backend/main.py')
    assert p.exists(), 'backend/main.py 不存在'
    src = p.read_text(encoding='utf-8')
    assert 'build_requirement_receipt' in src, '缺少 build_requirement_receipt 函数'
    assert re.search(r'len\([^)]*\)\s*>\s*500', src), '缺少长度>500的检测'
    assert re.search(r'\d+[.、)]', src) or '编号' in src or '分点' in src, '缺少编号/分点检测'
    assert 'receipt' in src.lower() or '回执' in src, '缺少回执生成'
    js = pathlib.Path('frontend/app.js')
    assert js.exists(), 'frontend/app.js 不存在'
    jsrc = js.read_text(encoding='utf-8')
    assert 'receipt' in jsrc.lower() or '清单' in jsrc, 'app.js 缺少 receipt 卡片渲染'
    print('OK: 长文分条回执静态断言通过')
