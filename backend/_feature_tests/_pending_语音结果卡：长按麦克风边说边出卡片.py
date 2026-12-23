"""新功能验收断言：语音结果卡：长按麦克风边说边出卡片

用户反复催促「继续干」，说明等待整段文字回复的体验差；且用户明确偏好图表/知识卡呈现。

由自主立项自动生成，回归会自动加载它。
出问题时直接删掉这个文件即可，不影响其他用例。
"""
import os as _os, sys as _sys
_B = _os.path.dirname(_os.path.dirname(_os.path.abspath(__file__)))
_sys.path.insert(0, _B)
_sys.path.insert(0, _os.path.dirname(_B))

def run():
    import re, pathlib

    app = pathlib.Path('frontend/app.js').read_text(encoding='utf-8')
    card = pathlib.Path('frontend/livecard.js').read_text(encoding='utf-8')
    html = pathlib.Path('frontend/index.html').read_text(encoding='utf-8')

    # 1) 长按麦克风监听存在
    assert re.search(r'(pointerdown|touchstart|mousedown)', app), 'app.js 缺少长按开始监听'
    assert re.search(r'(pointerup|touchend|mouseup)', app), 'app.js 缺少长按结束监听'

    # 2) 流式卡片追加方法存在
    assert 'appendStreamingCard' in card, 'livecard.js 缺少 appendStreamingCard'
    assert re.search(r'appendStreamingCard\s*\(', card), 'appendStreamingCard 未定义'

    # 3) 卡片容器挂载点存在
    assert re.search(r'(livecard|card-stream|卡片)', html, re.I), 'index.html 缺少卡片容器'
    print('OK')
