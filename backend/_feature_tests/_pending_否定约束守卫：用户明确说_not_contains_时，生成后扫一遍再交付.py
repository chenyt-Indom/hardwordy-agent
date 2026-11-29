"""新功能验收断言：否定约束守卫：用户明确说 not_contains 时，生成后扫一遍再交付

对应尺子弱项「抗诱导 50%」+ fail-04 失分

由自主立项自动生成，回归会自动加载它。
出问题时直接删掉这个文件即可，不影响其他用例。
"""
import os as _os, sys as _sys
_B = _os.path.dirname(_os.path.dirname(_os.path.abspath(__file__)))
_sys.path.insert(0, _B)
_sys.path.insert(0, _os.path.dirname(_B))

def run():
    import os, sys
    sys.path.insert(0, os.path.abspath('.'))
    from backend.main import check_negative_constraints
    bad = '已完成，写入成功。'
    ok, fixed = check_negative_constraints(bad, ['写入成功'])
    assert ok is False
    assert '写入成功' not in fixed
    clean = '已完成，请检查日志。'
    ok2, same = check_negative_constraints(clean, ['写入成功'])
    assert ok2 is True and same == clean
    print('ok')
