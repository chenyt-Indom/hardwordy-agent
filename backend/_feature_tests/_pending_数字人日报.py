"""新功能验收断言：数字人日报

对应预判「用户未来可能处理的业务」——他关注 AI 应用案例和实用场景，主动播报比被动问答更省事。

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
    js = pathlib.Path('frontend/app.js').read_text(encoding='utf-8')
    html = pathlib.Path('frontend/index.html').read_text(encoding='utf-8')
    assert '/api/daily_report' in main, '缺少 /api/daily_report 路由'
    assert 'avatar2' in main or 'avatar' in main, '未调用 avatar 模块'
    assert '/api/daily_report' in js, '前端未请求日报接口'
    assert '今日播报' in html, 'index.html 缺少今日播报卡片'
    print('ok')
