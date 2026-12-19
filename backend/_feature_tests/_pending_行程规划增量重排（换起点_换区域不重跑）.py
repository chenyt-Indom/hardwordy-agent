"""新功能验收断言：行程规划增量重排（换起点/换区域不重跑）

行程类需求反复重做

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
    from backend.tools import plan_itinerary

    base = plan_itinerary({'start_point': '天河', 'area': '越秀', 'duration_hours': 8, 'pace': 'normal'})
    assert isinstance(base, list) and len(base) >= 3
    for item in base:
        assert 'slot' in item and 'place' in item and 'transport' in item

    same_area = plan_itinerary({'start_point': '海珠', 'area': '越秀', 'duration_hours': 8, 'pace': 'normal'})
    assert isinstance(same_area, list) and len(same_area) == len(base)
    assert [x['place'] for x in same_area[1:]] == [x['place'] for x in base[1:]]

    other_area = plan_itinerary({'start_point': '天河', 'area': '荔湾', 'duration_hours': 8, 'pace': 'normal'})
    assert isinstance(other_area, list) and len(other_area) >= 3
    assert [x['place'] for x in other_area] != [x['place'] for x in base]
    print('ok')
