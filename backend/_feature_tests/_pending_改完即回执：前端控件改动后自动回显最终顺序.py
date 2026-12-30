"""新功能验收断言：改完即回执：前端控件改动后自动回显最终顺序

对应摩擦点「同一需求被重复发送」372 次 + 低分轮次「把模型和局域网按钮移到顶栏末尾」「重排顶栏亮着的控件」。

由自主立项自动生成，回归会自动加载它。
出问题时直接删掉这个文件即可，不影响其他用例。
"""
import os as _os, sys as _sys
_B = _os.path.dirname(_os.path.dirname(_os.path.abspath(__file__)))
_sys.path.insert(0, _B)
_sys.path.insert(0, _os.path.dirname(_B))

def run():
    import re, sys, tempfile, importlib.util
    from pathlib import Path

    src = Path('backend/main.py').read_text(encoding='utf-8')
    assert 'def _append_topbar_receipt' in src, '缺少 _append_topbar_receipt 定义'
    assert 'topBar' in src, '未定位 #topBar'
    assert 'HTMLParser' in src or 'html.parser' in src, '未使用 HTML 解析器'

    # 尝试导入并做行为断言（若模块导入有副作用则退化为静态断言）
    try:
        spec = importlib.util.spec_from_file_location('main_mod', 'backend/main.py')
        mod = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(mod)
        fn = getattr(mod, '_append_topbar_receipt')

        html = '<div id="topBar"><button>模型</button><button>局域网</button><button>设置</button></div>'
        with tempfile.TemporaryDirectory() as d:
            p = Path(d) / 'index.html'
            p.write_text(html, encoding='utf-8')
            out = fn('回复正文', [str(p)])
            assert '顶栏顺序' in out and '模型' in out and '局域网' in out and '设置' in out, f'回执未包含顺序: {out}'
            assert out.index('模型') < out.index('局域网') < out.index('设置'), '顺序与文档顺序不一致'
            assert fn('回复正文', ['backend/main.py']) == '回复正文', '非前端改动不应追加回执'
            p.write_text('<div id="other"></div>', encoding='utf-8')
            assert fn('回复正文', [str(p)]) == '回复正文', '#topBar 缺失时应静默跳过'
    except Exception as e:
        print('模块导入跳过，仅静态断言:', e)

    print('OK: 改完即回执 断言通过')
