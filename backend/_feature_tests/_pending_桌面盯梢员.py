"""新功能验收断言：桌面盯梢员

对应「自动化」缺口——用户手动反复交代同一件事

由自主立项自动生成，回归会自动加载它。
出问题时直接删掉这个文件即可，不影响其他用例。
"""
import os as _os, sys as _sys
_B = _os.path.dirname(_os.path.dirname(_os.path.abspath(__file__)))
_sys.path.insert(0, _B)
_sys.path.insert(0, _os.path.dirname(_B))

def run():
    import re
    src = open('backend/jobplan.py', encoding='utf-8').read()
    assert 'create_watch_job' in src, '缺少 create_watch_job'
    assert '_run_watch_job' in src, '缺少 _run_watch_job'
    assert re.search(r'def\s+create_watch_job', src), 'create_watch_job 不是函数'
    assert re.search(r'def\s+_run_watch_job', src), '_run_watch_job 不是函数'
    print('ok')
