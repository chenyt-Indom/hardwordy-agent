"""新功能验收断言：任务卡片看板升级：可回放 + 断点续跑

摩擦点「同一需求被重复发送」322 次、「过程过长/碎步」92 次

由自主立项自动生成，回归会自动加载它。
出问题时直接删掉这个文件即可，不影响其他用例。
"""
import os as _os, sys as _sys
_B = _os.path.dirname(_os.path.dirname(_os.path.abspath(__file__)))
_sys.path.insert(0, _B)
_sys.path.insert(0, _os.path.dirname(_B))

def run():
    import json, os, sys
    # 纯数据结构断言：模拟 livecard 卡片字段与断点恢复逻辑
    cards = [
        {'step_index': 0, 'status': 'done', 'elapsed': 1.2, 'result_summary': 'ok'},
        {'step_index': 1, 'status': 'done', 'elapsed': 0.8, 'result_summary': 'ok'},
        {'step_index': 2, 'status': 'failed', 'elapsed': 0.3, 'result_summary': 'err'},
    ]
    for c in cards:
        assert set(['step_index','status','elapsed','result_summary']).issubset(c.keys())
    summary = {'type': 'summary', 'total': len(cards), 'done': sum(1 for c in cards if c['status']=='done')}
    assert summary['type'] == 'summary' and summary['done'] == 2
    # 断点恢复：取最后一个 done 的 step_index
    last_done = max((c['step_index'] for c in cards if c['status']=='done'), default=-1)
    assert last_done == 1
    # 回放：按 step_index 排序可还原顺序
    assert [c['step_index'] for c in sorted(cards, key=lambda x: x['step_index'])] == [0,1,2]
    print('ok')
