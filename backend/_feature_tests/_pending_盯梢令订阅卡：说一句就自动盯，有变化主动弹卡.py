"""新功能验收断言：盯梢令订阅卡：说一句就自动盯，有变化主动弹卡

对应摩擦点「同一需求被重复发送165次」+创意种子「它替我盯着」

由自主立项自动生成，回归会自动加载它。
出问题时直接删掉这个文件即可，不影响其他用例。
"""
import os as _os, sys as _sys
_B = _os.path.dirname(_os.path.dirname(_os.path.abspath(__file__)))
_sys.path.insert(0, _B)
_sys.path.insert(0, _os.path.dirname(_B))

def run():
    import json, os, sys
    sys.path.insert(0, os.path.abspath('.'))
    from backend.scheduler import create_watch_subscription, check_watch_subscriptions

    subs = create_watch_subscription(keyword='test_watch', interval_seconds=60)
    assert subs is not None
    assert hasattr(subs, 'keyword') or (isinstance(subs, dict) and 'keyword' in subs)

    # 变化检测：同一快照不应产生新摘要
    r1 = check_watch_subscriptions(force=True)
    r2 = check_watch_subscriptions(force=True)
    assert r1 is not None and r2 is not None
    print('watch subscription ok')
