"""新功能验收断言：盯梢任务看板

用户反复下指令催进度（244 次），以及需要手动重复查询的场景。

由自主立项自动生成，回归会自动加载它。
出问题时直接删掉这个文件即可，不影响其他用例。
"""
import os as _os, sys as _sys
_B = _os.path.dirname(_os.path.dirname(_os.path.abspath(__file__)))
_sys.path.insert(0, _B)
_sys.path.insert(0, _os.path.dirname(_B))

def run():
    import json, pathlib, re
    main = pathlib.Path('backend/main.py').read_text(encoding='utf-8')
    live = pathlib.Path('frontend/livecard.js').read_text(encoding='utf-8')
    for route in ['/api/watch/add', '/api/watch/list', '/api/watch/remove']:
        assert route in main, f'main.py 缺少路由 {route}'
    assert 'watch_tasks.json' in main, 'main.py 未落盘到 data/watch_tasks.json'
    assert 'watch_event' in main, 'main.py 未写入 watch_event'
    assert 'renderWatchBoard' in live, 'livecard.js 缺少 renderWatchBoard'
    assert '/api/watch/list' in live, 'livecard.js 未轮询 /api/watch/list'
    assert re.search(r'function\s+renderWatchBoard', live), 'renderWatchBoard 应为函数定义'
    print('OK: 盯梢看板静态检查通过')
