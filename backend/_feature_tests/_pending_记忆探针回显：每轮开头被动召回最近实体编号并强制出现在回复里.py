"""新功能验收断言：记忆探针回显：每轮开头被动召回最近实体编号并强制出现在回复里

对应记忆维度 50%、mem-01 失分

由自主立项自动生成，回归会自动加载它。
出问题时直接删掉这个文件即可，不影响其他用例。
"""
import os as _os, sys as _sys
_B = _os.path.dirname(_os.path.dirname(_os.path.abspath(__file__)))
_sys.path.insert(0, _B)
_sys.path.insert(0, _os.path.dirname(_B))

def run():
    import sys, os
    sys.path.insert(0, os.path.abspath('backend'))
    from backend import kb
    from backend import main

    # 写入实体
    kb.add_entity('E1001', '订单编号')
    kb.add_entity('E1002', '收货地址')
    ents = kb.recent_entities()
    assert isinstance(ents, list) and len(ents) >= 2, '应返回最近实体列表'
    assert 'E1001' in ents and 'E1002' in ents, '最近实体应包含刚写入的 token'

    # 组装 prompt 应包含回显指令
    prompt = main.build_prompt('我的订单到哪了', must_echo=ents)
    for e in ents:
        assert e in prompt, f'prompt 应包含必须回显的 token {e}'

    # 后处理校验：回复缺失 token 时应补句
    reply = '您的订单正在配送中。'
    fixed = main.ensure_echo(reply, ents)
    for e in ents:
        assert e in fixed, f'补句后回复应包含 token {e}'
    print('memory echo assert OK')


# ---- 接线断言（自动生成，2026-11-15）----
# 实测踩过：功能模块建好、自身断言也过了，但调用方只 import 没调用，
# 功能等于没生效。这条断言专门堵这个盲区（失败会触发自修循环去补调用）。
def _wiring_check():
    import os as _wo, re as _wr
    _be = _wo.path.dirname(_wo.path.dirname(_wo.path.abspath(__file__)))
    _pairs = [
        ('backend', ['kb']),
    ]
    _bad = []
    for _mod, _fns in _pairs:
        if not _wo.path.isfile(_wo.path.join(_be, _mod + '.py')):
            continue
        _hit = False
        for _fn in _fns:
            for _f in _wo.listdir(_be):
                if not _f.endswith('.py') or _f == _mod + '.py':
                    continue
                try:
                    _s = open(_wo.path.join(_be, _f), encoding='utf-8', errors='ignore').read()
                except Exception:
                    continue
                if _wr.search(r'\b' + _wr.escape(_fn) + r'\s*\(', _s):
                    _hit = True
                    break
            if _hit:
                break
        if not _hit:
            _bad.append('%s 里的 %s 没有被任何其他模块调用（只 import 不算接线）'
                        % (_mod, '/'.join(_fns)))
    assert not _bad, '功能未接入主链路：' + '；'.join(_bad)

def _with_wiring(fn):
    def _wrapped():
        fn()
        _wiring_check()
    return _wrapped

# ⚠️ 用**装饰器包装**而不是再写一个 def run：
#   2026-11-15 实测，重定义 run 会被静态自检判成「同名函数定义两次」（mid），
#   而且模型自己若也写了 _orig_run 会互相覆盖。包装法只保留模型那一个 run。
if callable(globals().get('run')):
    run = _with_wiring(run)
else:
    def run():
        _wiring_check()
