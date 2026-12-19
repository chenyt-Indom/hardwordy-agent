"""新功能验收断言：协作室实时流式思考/指令/进度（同一条消息增量追加）

摩擦点「同一需求被重复发送」207 次中，这条需求被重复提出 2 次；「只诊断不修复」99 次。

由自主立项自动生成，回归会自动加载它。
出问题时直接删掉这个文件即可，不影响其他用例。
"""
import os as _os, sys as _sys
_B = _os.path.dirname(_os.path.dirname(_os.path.abspath(__file__)))
_sys.path.insert(0, _B)
_sys.path.insert(0, _os.path.dirname(_B))

def run():
    import json, os, tempfile, sys
    sys.path.insert(0, 'backend')
    import collab_room as cr
    # 用临时目录隔离，避免污染真实 room.jsonl
    orig = getattr(cr, 'ROOM_PATH', None)
    tmp = tempfile.mkdtemp()
    cr.ROOM_PATH = os.path.join(tmp, 'room.jsonl')
    mid = cr.stream_begin('agentA', 'think', '思考中')
    cr.stream_append(mid, '第一段')
    cr.stream_append(mid, '第二段')
    cr.stream_append(mid, '第三段')
    cr.stream_end(mid, 'done')
    lines = [json.loads(l) for l in open(cr.ROOM_PATH, encoding='utf-8') if l.strip()]
    merged = [m for m in lines if m.get('stream_id') == mid]
    assert len(merged) == 1, f'同 stream_id 应合并为一条，实际 {len(merged)} 条'
    m = merged[0]
    assert '第一段第二段第三段' in m.get('text', ''), '增量文本未按顺序拼接'
    assert m.get('done') is True, 'stream_end 后 done 应为 True'
    assert m.get('kind') == 'think', 'kind 未保留'
    if orig is not None:
        cr.ROOM_PATH = orig
    print('ok')
