"""新功能验收断言：长文截断推断：被省略段先判断类型再回答

对应尺子弱项「长文 66.7%」+ ctx-03 失分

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
    from backend.main import infer_omitted_segment
    text = '步骤：1. 打开 2. 保存\n……中间被省略 1534 字……\n3. 关闭 4. 重启'
    kind = infer_omitted_segment(text)
    assert kind == '编号列表', kind
    assert infer_omitted_segment('普通短文本，没有省略') is None
    print('ok')
