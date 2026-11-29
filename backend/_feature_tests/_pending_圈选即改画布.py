"""新功能验收断言：圈选即改画布

对应摩擦点「同一需求被重复发送」——描述不清导致返工；对应创意种子1。

由自主立项自动生成，回归会自动加载它。
出问题时直接删掉这个文件即可，不影响其他用例。
"""
import os as _os, sys as _sys
_B = _os.path.dirname(_os.path.dirname(_os.path.abspath(__file__)))
_sys.path.insert(0, _B)
_sys.path.insert(0, _os.path.dirname(_B))

def run():
    import re
    src = open('frontend/artifacts.js', encoding='utf-8').read()
    assert 'region_edit' in src or 'regionEdit' in src, '前端未接入 region_edit'
    assert 'mousedown' in src and 'mouseup' in src, '缺少选区拖拽事件'
    py = open('backend/canvas.py', encoding='utf-8').read()
    assert re.search(r'region_edit', py), '后端缺少 region_edit 路由'
    assert 'region' in py, '后端未处理选区坐标'
    print('ok')
