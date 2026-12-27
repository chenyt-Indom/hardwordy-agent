"""新功能验收断言：素描小样预览闸门：先出 300 笔局部样张再全量

同一需求被重复发送 357 次 + 人工回滚（效果不达标）3 次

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

    # 1) 小样闸门：>500 笔默认只出 300 笔预览
    req = {'strokes': 800, 'preview_only': True}
    prev = ds.draw(req)
    assert prev.get('preview') is True, 'preview 标记缺失'
    assert prev.get('stroke_count') == 300, f"预览笔触数应为300，实际{prev.get('stroke_count')}"
    assert prev.get('doc_id'), '预览文档缺少 doc_id'

    # 2) 确认后跑全量
    full = ds.draw({'strokes': 800, 'preview_only': False, 'confirm_preview_id': prev['doc_id']})
    assert full.get('preview') is False, '全量结果不应标记 preview'
    assert full.get('stroke_count') == 800, f"全量笔触数应为800，实际{full.get('stroke_count')}"
    assert full.get('doc_id') != prev.get('doc_id'), '全量文档应新建，不应复用预览 id'

    # 3) 小笔触数不触发闸门
    small = ds.draw({'strokes': 200, 'preview_only': True})
    assert small.get('stroke_count') == 200, '<=500 笔不应被截断'
    print('OK: 小样预览闸门断言全部通过')
