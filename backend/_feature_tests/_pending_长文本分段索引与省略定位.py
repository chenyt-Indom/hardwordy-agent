"""新功能验收断言：长文本分段索引与省略定位

长文本被省略时直接放弃，不定位不追问（尺子 ctx-03 失分）。

由自主立项自动生成，回归会自动加载它。
出问题时直接删掉这个文件即可，不影响其他用例。
"""
import os as _os, sys as _sys
_B = _os.path.dirname(_os.path.dirname(_os.path.abspath(__file__)))
_sys.path.insert(0, _B)
_sys.path.insert(0, _os.path.dirname(_B))

def run():
    import sys, re
    sys.path.insert(0, 'backend')
    from backend.main import longtext_index
    t = '第一段内容。\n第二段内容。\n（省略）\n第四段内容。'
    r = longtext_index(t)
    assert isinstance(r, dict)
    assert len(r['segments']) >= 3
    assert len(r['omitted_spans']) >= 1
    for s in r['omitted_spans']:
        assert s['start'] < s['end']
    assert r['total_chars'] == len(t)
    r2 = longtext_index('没有省略标记的普通文本。')
    assert r2['omitted_spans'] == []
    print('ok')
