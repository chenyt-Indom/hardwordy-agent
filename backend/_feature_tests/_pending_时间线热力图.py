"""新功能验收断言：时间线热力图

对应「连续性与记忆」——用户需要回看和复用历史产出，现在只能翻列表。

由自主立项自动生成，回归会自动加载它。
出问题时直接删掉这个文件即可，不影响其他用例。
"""
import os as _os, sys as _sys
_B = _os.path.dirname(_os.path.dirname(_os.path.abspath(__file__)))
_sys.path.insert(0, _B)
_sys.path.insert(0, _os.path.dirname(_B))

def run():
    import re, pathlib
    main = pathlib.Path('backend/main.py').read_text(encoding='utf-8')
    app = pathlib.Path('frontend/app.js').read_text(encoding='utf-8')
    css = pathlib.Path('frontend/style.css').read_text(encoding='utf-8')
    assert re.search(r'def\s+timeline_events\s*\(', main), '缺少 timeline_events 函数'
    assert '/api/timeline' in main, '缺少 /api/timeline 路由'
    assert re.search(r'function\s+renderTimelineHeat\s*\(', app), '缺少 renderTimelineHeat 函数'
    assert '.timeline-heat' in css and '.timeline-cell' in css, '缺少热力图样式'
    assert '复用' in app or 'reuse' in app.lower(), '缺少复用入口'
    print('ok')
