"""新功能验收断言：划词即问浮层

长文类提问需要反复复制粘贴；同一需求被重复发送 244 次说明用户描述成本高。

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
    css = pathlib.Path('frontend/style.css').read_text(encoding='utf-8')
    assert 'bindSelectionChips' in app, 'app.js 缺少 bindSelectionChips'
    assert 'getSelection' in app, 'app.js 未读取 window.getSelection()'
    assert 'mouseup' in app, 'app.js 未绑定 mouseup 事件'
    assert '.sel-chip-bar' in css, 'style.css 缺少 .sel-chip-bar 浮层样式'
    assert re.search(r'\.sel-chip-bar[^{]*\{[^}]*position\s*:\s*absolute', css, re.S), '.sel-chip-bar 应为绝对定位'
    print('OK: 划词浮层静态检查通过')
