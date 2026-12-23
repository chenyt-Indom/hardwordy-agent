"""新功能验收断言：剪贴板即提问卡

对应「同一需求被重复发送」和操作繁琐：用户复制内容后还要手动描述要做什么。

由自主立项自动生成，回归会自动加载它。
出问题时直接删掉这个文件即可，不影响其他用例。
"""
import os as _os, sys as _sys
_B = _os.path.dirname(_os.path.dirname(_os.path.abspath(__file__)))
_sys.path.insert(0, _B)
_sys.path.insert(0, _os.path.dirname(_B))

def run():
    import re, pathlib
    p = pathlib.Path('frontend/app.js')
    src = p.read_text(encoding='utf-8')
    assert 'clipboardPromptCard' in src, 'app.js 缺少 clipboardPromptCard 渲染逻辑'
    assert re.search(r"addEventListener\(\s*['\"]paste['\"]", src), '未监听 paste 事件'
    assert re.search(r"setInterval|setTimeout", src), '未实现剪贴板轮询检测'
    assert '解释这张图' in src and '总结这段' in src, '缺少提问卡按钮文案'
    html = pathlib.Path('frontend/index.html').read_text(encoding='utf-8')
    assert 'clipboard' in html.lower() or '提问卡' in html, 'index.html 未预留提问卡容器'
    print('clipboard prompt card checks passed')
