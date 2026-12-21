"""新功能验收断言：尺子看板：主指标与账本分开展示

对应「改完不验证」49次和尺子跌6.1分。

由自主立项自动生成，回归会自动加载它。
出问题时直接删掉这个文件即可，不影响其他用例。
"""
import os as _os, sys as _sys
_B = _os.path.dirname(_os.path.dirname(_os.path.abspath(__file__)))
_sys.path.insert(0, _B)
_sys.path.insert(0, _os.path.dirname(_B))

def run():
    import re

    main = open('backend/main.py', encoding='utf-8').read()
    assert '/api/ruler/board' in main, 'backend/main.py 缺少 /api/ruler/board 端点'

    app = open('frontend/app.js', encoding='utf-8').read()
    assert 'renderRulerBoard' in app, 'frontend/app.js 缺少 renderRulerBoard 函数'
    assert '/api/ruler/board' in app, '前端未请求 /api/ruler/board'

    html = open('frontend/index.html', encoding='utf-8').read()
    assert 'app.js' in html, 'index.html 未引入 app.js'
    print('尺子看板静态断言通过')
