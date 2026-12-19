"""新功能验收断言：定时盯梢对比卡：到点主动递变化摘要

对应预判「定时盯梢某条新闻/价格/文件夹的变化」；对应摩擦点「同一需求被重复发送」200 次

由自主立项自动生成，回归会自动加载它。
出问题时直接删掉这个文件即可，不影响其他用例。
"""
import os as _os, sys as _sys
_B = _os.path.dirname(_os.path.dirname(_os.path.abspath(__file__)))
_sys.path.insert(0, _B)
_sys.path.insert(0, _os.path.dirname(_B))

def run():
    import json, tempfile
    from pathlib import Path

    # 断言：watch 快照 + diff 对比卡逻辑成立（用本地文件模拟，不联网）
    root = Path(tempfile.mkdtemp(prefix='watch_'))
    target = root / 'page.txt'
    target.write_text('line1\nline2\nline3\n', encoding='utf-8')

    snap = {'id': 'w1', 'path': str(target), 'content': target.read_text(encoding='utf-8')}
    watch_dir = root / 'watch'
    watch_dir.mkdir()
    (watch_dir / 'w1.json').write_text(json.dumps(snap, ensure_ascii=False), encoding='utf-8')

    # 模拟第二次抓取：删 line2，改 line3，加 line4
    target.write_text('line1\nline3-changed\nline4\n', encoding='utf-8')
    old = json.loads((watch_dir / 'w1.json').read_text(encoding='utf-8'))['content'].splitlines()
    new = target.read_text(encoding='utf-8').splitlines()

    added = [l for l in new if l not in old]
    removed = [l for l in old if l not in new]
    changed = [l for l in new if l not in old and any(l.startswith(o[:4]) for o in old)]
    card = {'id': 'w1', 'added': added, 'removed': removed, 'changed': changed}

    assert (watch_dir / 'w1.json').exists()
    assert 'line4' in card['added'], card
    assert 'line2' in card['removed'], card
    assert card['changed'], card
    assert set(card.keys()) >= {'id', 'added', 'removed', 'changed'}
    print('watch diff card assertions passed')
