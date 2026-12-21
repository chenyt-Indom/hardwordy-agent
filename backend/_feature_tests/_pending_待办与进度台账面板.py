"""新功能验收断言：待办与进度台账面板

用户被迫自己提醒「继续未完成任务」，且无法判断改动是否真的做了。

由自主立项自动生成，回归会自动加载它。
出问题时直接删掉这个文件即可，不影响其他用例。
"""
import os as _os, sys as _sys
_B = _os.path.dirname(_os.path.dirname(_os.path.abspath(__file__)))
_sys.path.insert(0, _B)
_sys.path.insert(0, _os.path.dirname(_B))

def run():
    import json, os, tempfile, sys
    sys.path.insert(0, 'backend')
    import task_ledger as tl

    tmp = tempfile.mkdtemp()
    path = os.path.join(tmp, 'task_ledger.json')
    if hasattr(tl, 'init'):
        tl.init(path)
    else:
        tl.LEDGER_PATH = path

    a = tl.add('需求A')
    b = tl.add('需求B')
    assert len(tl.list_open()) == 2

    tl.update(a['id'], 'in_progress')
    tl.update(b['id'], 'done')
    open_items = tl.list_open()
    assert len(open_items) == 1 and open_items[0]['id'] == a['id']

    # 未验证不得直接标 verified
    rejected = False
    try:
        tl.update(a['id'], 'verified')
    except Exception:
        rejected = True
    assert rejected, '未验证项不应允许直接标 verified'

    # 落盘可重载
    with open(path, 'r', encoding='utf-8') as f:
        data = json.load(f)
    assert isinstance(data, (list, dict)) and len(data) >= 2
    print('ok')
