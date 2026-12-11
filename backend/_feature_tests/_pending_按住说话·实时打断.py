"""新功能验收断言：按住说话·实时打断

摩擦点「回复被截断」114次——用户想插话但只能等；用户画像提到数字人/语音合成已有基础

由自主立项自动生成，回归会自动加载它。
出问题时直接删掉这个文件即可，不影响其他用例。
"""
import os as _os, sys as _sys
_B = _os.path.dirname(_os.path.dirname(_os.path.abspath(__file__)))
_sys.path.insert(0, _B)
_sys.path.insert(0, _os.path.dirname(_B))

def run():
    import threading, time
    from backend import avatar2

    # speak_stream 支持 interrupt 事件：置位后应尽快停止
    stop = threading.Event()
    chunks = []

    def fake_tts(text):
        for i in range(100):
            if stop.is_set():
                return
            chunks.append(i)
            time.sleep(0.01)

    # 模拟：启动朗读，50ms 后打断
    t = threading.Thread(target=lambda: avatar2.speak_stream('hello world', interrupt=stop, tts=fake_tts))
    t.start()
    time.sleep(0.05)
    stop.set()
    t.join(timeout=2)

    assert not t.is_alive(), 'speak_stream 未在打断后退出'
    assert len(chunks) < 100, '打断后仍继续输出全部 chunk'
    assert len(chunks) > 0, '打断前应已输出部分 chunk'
    print('interrupt ok, chunks=', len(chunks))


# ---- 接线断言（自动生成，2026-11-15）----
# 实测踩过：功能模块建好、自身断言也过了，但调用方只 import 没调用，
# 功能等于没生效。这条断言专门堵这个盲区（失败会触发自修循环去补调用）。
def _wiring_check():
    import os as _wo, re as _wr
    _be = _wo.path.dirname(_wo.path.dirname(_wo.path.abspath(__file__)))
    _pairs = [
        ('backend', ['avatar2']),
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
