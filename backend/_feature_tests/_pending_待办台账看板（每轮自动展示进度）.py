"""新功能验收断言：待办台账看板（每轮自动展示进度）

只诊断不修复、任务连续性差

由自主立项自动生成，回归会自动加载它。
出问题时直接删掉这个文件即可，不影响其他用例。
"""
import os as _os, sys as _sys
_B = _os.path.dirname(_os.path.dirname(_os.path.abspath(__file__)))
_sys.path.insert(0, _B)
_sys.path.insert(0, _os.path.dirname(_B))

def run():
    import os, json, tempfile, importlib.util

    path = os.path.join('backend', 'task_ledger.py')
    assert os.path.exists(path), 'backend/task_ledger.py 不存在'

    spec = importlib.util.spec_from_file_location('task_ledger', path)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)

    for fn in ['read', 'write', 'update', 'list_open']:
        assert hasattr(mod, fn), f'task_ledger 缺少接口: {fn}'

    # 用临时目录隔离落盘，避免污染 data/
    tmp = tempfile.mkdtemp()
    ledger_file = os.path.join(tmp, 'task_ledger.json')
    if hasattr(mod, 'LEDGER_PATH'):
        mod.LEDGER_PATH = ledger_file

    # 写入一条 pending 任务
    try:
        mod.write([{'id': 't1', 'title': '修复登录', 'status': 'pending'}])
    except TypeError:
        mod.write({'id': 't1', 'title': '修复登录', 'status': 'pending'})

    open_tasks = mod.list_open()
    assert any('t1' in str(t) for t in open_tasks), 'list_open 未返回 pending 任务'

    # 更新为 done 后不再出现在未完成列表
    mod.update('t1', status='done')
    open_tasks = mod.list_open()
    assert not any('t1' in str(t) for t in open_tasks), 'done 任务仍出现在 list_open'

    # 无验证不允许标 verified
    mod.update('t1', status='verified')
    all_tasks = mod.read()
    assert not any(str(t).find('verified') >= 0 and 't1' in str(t) for t in all_tasks), '未验证任务被标为 verified'

    # 落盘文件存在且可解析
    assert os.path.exists(ledger_file), '台账文件未落盘'
    json.load(open(ledger_file, encoding='utf-8'))
    print('OK: 待办台账断言通过')
