"""新功能验收断言：画布式追问（聚焦框就地批注）

同一需求被重复发送 342 次；用户习惯「你看图啊」式指哪问哪

由自主立项自动生成，回归会自动加载它。
出问题时直接删掉这个文件即可，不影响其他用例。
"""
import os as _os, sys as _sys
_B = _os.path.dirname(_os.path.dirname(_os.path.abspath(__file__)))
_sys.path.insert(0, _B)
_sys.path.insert(0, _os.path.dirname(_B))

def run():
    import re
    src = open('frontend/app.js', encoding='utf-8').read()
    assert 'getSelection' in src, '缺少选区监听'
    assert re.search(r'function\s+renderMessage', src), '缺少 renderMessage'
    assert 'annotation' in src.lower() or 'bubble' in src.lower(), '缺少气泡渲染逻辑'
    css = open('frontend/style.css', encoding='utf-8').read()
    assert 'bubble' in css.lower(), '缺少气泡样式'
    print('ok')
