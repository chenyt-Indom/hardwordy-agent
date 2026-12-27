"""新功能验收断言：任务台账 + 待办板：把「它记得你要做什么」摆到首页

用户重复发送同一需求；助手每轮重新描述进度。

由自主立项自动生成，回归会自动加载它。
出问题时直接删掉这个文件即可，不影响其他用例。
"""
import os as _os, sys as _sys
_B = _os.path.dirname(_os.path.dirname(_os.path.abspath(__file__)))
_sys.path.insert(0, _B)
_sys.path.insert(0, _os.path.dirname(_B))

def run():
    import json, os, sys, tempfile
    sys.path.insert(0, 'backend')
    import task_ledger as tl
    tmp = tempfile.mkdtemp()
    os.environ['TASK_LEDGER_PATH'] = os.path.join(tmp, 'task_ledger.json')
    tl.add('任务A', status='pending')
    tl.add('任务B', status='in_progress')
    tl.add('任务C', status='done')
    open_items = tl.list_open()
    assert len(open_items) == 2
    assert all(i['status'] in ('pending', 'in_progress') for i in open_items)
    assert '任务C' not in [i['title'] for i in open_items]
    with open(os.environ['TASK_LEDGER_PATH'], encoding='utf-8') as f:
        data = json.load(f)
    assert len(data) == 3
    print('OK')
