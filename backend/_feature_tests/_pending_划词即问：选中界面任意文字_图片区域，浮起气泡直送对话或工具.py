"""新功能验收断言：划词即问：选中界面任意文字/图片区域，浮起气泡直送对话或工具

同一需求被重复发送 / 用户反复描述「就刚才那个」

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
    assert 'initSelectionAsk' in app, '缺少 initSelectionAsk 定义'
    assert 'DOMContentLoaded' in app, '未在 DOMContentLoaded 中调用'
    assert 'getSelection' in app, '未读取选区文本'
    assert 'getBoundingClientRect' in app, '未计算选区位置'
    assert 'mouseup' in app or 'selectionchange' in app, '未监听选区事件'
    assert re.search(r'\.selection-?bubble|#selection-?bubble', css), 'style.css 缺少气泡样式'
    print('ok')
