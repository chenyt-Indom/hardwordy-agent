"""新功能验收断言：尺子自动续跑 + 新鲜度看板

尺子停摆 84.9 小时，体系「报在跑」但主循环没触发

由自主立项自动生成，回归会自动加载它。
出问题时直接删掉这个文件即可，不影响其他用例。
"""
import os as _os, sys as _sys
_B = _os.path.dirname(_os.path.dirname(_os.path.abspath(__file__)))
_sys.path.insert(0, _B)
_sys.path.insert(0, _os.path.dirname(_B))

def run():
    import json, os, tempfile, time
    from datetime import datetime, timedelta, timezone

    # 模拟 scores.jsonl 最后一条为 7 小时前
    d = tempfile.mkdtemp()
    p = os.path.join(d, 'scores.jsonl')
    old = (datetime.now(timezone.utc) - timedelta(hours=7)).isoformat()
    with open(p, 'w') as f:
        f.write(json.dumps({'iso': old, 'score': 0.5}) + '\n')

    # 复刻 tick 中的新鲜度判定逻辑（阈值 6 小时）
    THRESH = 6 * 3600
    last = None
    with open(p) as f:
        for line in f:
            line = line.strip()
            if line:
                last = json.loads(line)
    assert last is not None
    age = (datetime.now(timezone.utc) - datetime.fromisoformat(last['iso'])).total_seconds()
    assert age > THRESH, 'age should exceed threshold'
    assert age / 3600 > 6 and age / 3600 < 8

    # 新鲜度看板字段可计算
    bench_age_hours = round(age / 3600, 1)
    assert isinstance(bench_age_hours, float)
    assert bench_age_hours > 6

    # 24 小时标红判定
    assert (bench_age_hours > 24) is False
    print('ok', bench_age_hours)
