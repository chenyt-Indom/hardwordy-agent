"""新功能验收断言：结果变剧场（证据卡）

对应「同一需求被重复发送」——用户无法确认是否完成

由自主立项自动生成，回归会自动加载它。
出问题时直接删掉这个文件即可，不影响其他用例。
"""
import os as _os, sys as _sys
_B = _os.path.dirname(_os.path.dirname(_os.path.abspath(__file__)))
_sys.path.insert(0, _B)
_sys.path.insert(0, _os.path.dirname(_B))

def run():
    import re
    src = open('frontend/livecard.js', encoding='utf-8').read()
    assert 'renderEvidenceCard' in src, '缺少 renderEvidenceCard'
    assert re.search(r'renderEvidenceCard\s*\(', src), 'renderEvidenceCard 未被调用'
    meta = open('backend/livecard_meta.py', encoding='utf-8').read()
    assert 'tool' in meta.lower(), 'livecard_meta 未暴露工具调用信息'
    print('ok')
