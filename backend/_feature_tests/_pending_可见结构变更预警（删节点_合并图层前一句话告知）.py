"""新功能验收断言：可见结构变更预警（删节点/合并图层前一句话告知）

删线未预警引发不满

由自主立项自动生成，回归会自动加载它。
出问题时直接删掉这个文件即可，不影响其他用例。
"""
import os as _os, sys as _sys
_B = _os.path.dirname(_os.path.dirname(_os.path.abspath(__file__)))
_sys.path.insert(0, _B)
_sys.path.insert(0, _os.path.dirname(_B))

def run():
    import sys
    sys.path.insert(0, 'backend')
    import design_studio as ds
    fn = getattr(ds, 'save_document', None) or getattr(ds, 'save_doc', None)
    assert fn is not None, 'design_studio 需提供文档保存函数'
    before = {'nodes': [{'id': i} for i in range(100)], 'edges': []}
    after = {'nodes': [{'id': 0}, {'id': 1}], 'edges': []}
    res = fn(before=before, after=after)
    assert isinstance(res, dict), '保存函数需返回 dict'
    assert 'warning' in res and res['warning'], '节点数骤降必须带 warning'
    assert '100' in str(res['warning']) or '2' in str(res['warning']), 'warning 需说明节点数变化'
    # 阈值内无预警
    before2 = {'nodes': [{'id': i} for i in range(10)], 'edges': []}
    after2 = {'nodes': [{'id': i} for i in range(9)], 'edges': []}
    res2 = fn(before=before2, after=after2)
    assert not res2.get('warning'), '小幅变化不应预警'
    print('OK')
