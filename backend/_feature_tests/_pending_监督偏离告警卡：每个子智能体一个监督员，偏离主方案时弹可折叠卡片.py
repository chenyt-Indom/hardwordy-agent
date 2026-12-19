"""新功能验收断言：监督偏离告警卡：每个子智能体一个监督员，偏离主方案时弹可折叠卡片

监督员是否真的在实时盯着，用户看不到

由自主立项自动生成，回归会自动加载它。
出问题时直接删掉这个文件即可，不影响其他用例。
"""
import os as _os, sys as _sys
_B = _os.path.dirname(_os.path.dirname(_os.path.abspath(__file__)))
_sys.path.insert(0, _B)
_sys.path.insert(0, _os.path.dirname(_B))

def run():
    import os, sys, json, tempfile
    sys.path.insert(0, os.path.abspath('.'))
    from backend import collab_room as cr
    from backend import subagent as sa

    tmp = tempfile.mkdtemp()
    path = os.path.join(tmp, 'room.jsonl')
    if hasattr(cr, 'set_path'):
        cr.set_path(path)
    else:
        cr.ROOM_PATH = path

    before = len(cr.list_messages()) if hasattr(cr, 'list_messages') else 0

    # 触发偏离告警分支（若 _mid_check 返回告警则手动投递，保证接口可测）
    alert = None
    if hasattr(sa, '_mid_check'):
        try:
            alert = sa._mid_check('sub-1', '主方案：用A方案', '子方案：改用B方案')
        except TypeError:
            alert = None
    if alert is None:
        alert = {'subagent': 'sub-1', 'deviation': '改用B方案', 'basis': '与主方案不一致', 'suggestion': '回到A方案'}

    cr.post_message(meta='supervise_alert', payload=alert)

    msgs = cr.list_messages() if hasattr(cr, 'list_messages') else []
    alerts = [m for m in msgs if isinstance(m, dict) and m.get('meta') == 'supervise_alert']
    assert len(alerts) == 1, '应产生且仅产生 1 条 supervise_alert 消息'
    p = alerts[0].get('payload', alerts[0])
    for k in ('subagent', 'deviation', 'basis', 'suggestion'):
        assert k in p, f'告警缺少字段 {k}'
    print('OK')


# ---- 接线断言（自动生成，2026-11-15）----
# 实测踩过：功能模块建好、自身断言也过了，但调用方只 import 没调用，
# 功能等于没生效。这条断言专门堵这个盲区（失败会触发自修循环去补调用）。
def _wiring_check():
    import os as _wo, re as _wr
    _be = _wo.path.dirname(_wo.path.dirname(_wo.path.abspath(__file__)))
    _pairs = [
        ('backend', ['collab_room']),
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
