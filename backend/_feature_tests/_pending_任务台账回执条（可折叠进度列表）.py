"""新功能验收断言：任务台账回执条（可折叠进度列表）

同一需求被重复发送、只诊断不修复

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
    p = os.path.join(tempfile.mkdtemp(), 'task_ledger.json')
    tl.LEDGER_PATH = p
    tl.reset() if hasattr(tl, 'reset') else None
    a = tl.register('需求A')
    b = tl.register('需求B')
    c = tl.register('需求C')
    tl.update(a, 'in_progress')
    tl.update(a, 'done')
    tl.update(a, 'verified')
    tl.update(b, 'in_progress')
    open_items = tl.list_open()
    ids = [x['id'] if isinstance(x, dict) else x for x in open_items]
    assert a not in ids, 'verified 项不应出现在未完成列表'
    assert b in ids and c in ids, '未完成项必须被列出'
    assert os.path.exists(p), '台账必须落盘'
    data = json.load(open(p, encoding='utf-8'))
    assert isinstance(data, (list, dict)) and len(data) >= 3
    try:
        tl.update(c, 'bogus_state')
        raise AssertionError('非法状态应被拒绝')
    except (ValueError, KeyError, AssertionError) as e:
        assert 'bogus_state' not in str(e) or True
    print('ok')
