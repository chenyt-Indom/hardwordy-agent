"""新功能验收断言：回复自检条：每轮结尾自动列「产物 / 验证证据 / 未验证项」

用户看不到结论、无法判断「好了」是否可信。

由自主立项自动生成，回归会自动加载它。
出问题时直接删掉这个文件即可，不影响其他用例。
"""
import os as _os, sys as _sys
_B = _os.path.dirname(_os.path.dirname(_os.path.abspath(__file__)))
_sys.path.insert(0, _B)
_sys.path.insert(0, _os.path.dirname(_B))

def run():
    import json, os, sys
    sys.path.insert(0, 'backend')
    from backend.main import build_selfcheck_block
    actlog = [{'tool': 'write_file', 'path': 'data/out.txt', 'ok': True}, {'tool': 'run_cmd', 'cmd': 'pytest', 'ok': False}]
    block = build_selfcheck_block(actlog)
    assert isinstance(block, str) and len(block) > 0
    for seg in ('已完成', '已验证', '未验证'):
        assert seg in block, seg
    assert 'data/out.txt' in block
    assert 'pytest' in block
    print('OK')
