# -*- coding: utf-8 -*-
"""记忆库全面验证 —— _verify_memkb_core.py

覆盖：
  1) backend/memory.py   长期（set_long/merge_long/update_long/drop_long/get_long/get_long_doc）
                         短期（get_short_doc/set_short/merge_short/update_short/drop_short/delete_short）
  2) backend/memvec.py   sync(force=True) / touch() / search(query) / status() / rebuild()
                         以及「写入后是否同步」「search 能否召回刚写入条目」
  3) backend/ragstore.py mem_replace / mem_load / mem_stats 与 memvec 落盘一致
  4) 真实 data/ 只读：全部写入都在独立 MM_DATA_DIR 临时目录；测完比对真实文件快照（大小/mtime/sha256）

运行：把本文件的源码 exec 进 run_python（MM_DATA_DIR 必须在 import backend 之前设置）
输出：backend/_feature_tests/_verify_memkb_core_out.json
"""
import os
import sys
import json
import time
import tempfile
import hashlib
import threading
import traceback

ROOT = r'D:\local-multimodal-src'
REAL_DATA = os.path.join(ROOT, 'data')
REAL_MEM = os.path.join(REAL_DATA, 'memory')
OUT_JSON = os.path.join(ROOT, 'backend', '_feature_tests', '_verify_memkb_core_out.json')
SELF = 'backend/_feature_tests/_verify_memkb_core.py'

REAL_FILES = [os.path.join(REAL_MEM, x) for x in
              ('long_term.json', 'short_term.json', '_vec.npy', '_vec_meta.json')] + \
             [os.path.join(REAL_DATA, 'rag_index.sqlite')]


def _snap():
    d = {}
    for p in REAL_FILES:
        try:
            st = os.stat(p)
            with open(p, 'rb') as f:
                h = hashlib.sha256(f.read()).hexdigest()[:12]
            d[os.path.basename(p)] = {'size': st.st_size,
                                      'mtime_ns': st.st_mtime_ns, 'sha': h}
        except FileNotFoundError:
            d[os.path.basename(p)] = None
    return d


BEFORE = _snap()

TMP = tempfile.mkdtemp(prefix='memkb_core_')
os.environ['MM_DATA_DIR'] = TMP
if ROOT not in sys.path:
    sys.path.insert(0, ROOT)

from backend import memory, memvec, ragstore, embed, ragchunk, deepread  # noqa: E402

RESULTS = []


def rec(idx, name, call, actual, ok, evidence):
    RESULTS.append({'id': idx, 'name': name, 'call': call, 'actual': actual,
                    'ok': bool(ok), 'evidence': evidence})
    print("%02d %s %s | %s | %s" % (idx, 'PASS' if ok else 'FAIL', name, actual, evidence))


def long_items():
    return [memory._norm_point(x) for x in memory._split_items(memory.get_long()) if x.strip()]


try:
    # ---------------- memory.py 长期 ----------------
    g0 = memory.get_long()
    d0 = memory.get_long_doc()
    rec(1, '空库 get_long/get_long_doc', 'get_long(); get_long_doc()',
        'long_len=%d doc_keys=%s' % (len(g0), ','.join(sorted(d0))),
        g0 == '' and sorted(d0) == ['content', 'updated_at'], SELF + '#t01 memory.py:388-398')

    doc = memory.set_long('姓名：张三；城市：广州')
    g = memory.get_long()
    rec(2, 'set_long→get_long 往返', 'set_long("姓名：张三；城市：广州")',
        'len=%d items=%d equal=%s' % (len(g), len(long_items()), g == '姓名：张三；城市：广州'),
        g == '姓名：张三；城市：广州' and len(long_items()) == 2, SELF + '#t02 memory.py:402-417')

    r3 = memory.merge_long('喜欢喝咖啡')
    n3 = len(long_items())
    rec(3, 'merge_long 追加', 'merge_long("喜欢喝咖啡")',
        'ret=%s items=%d has=%s' % (r3, n3, '喜欢喝咖啡' in memory.get_long()),
        r3 is True and n3 == 3 and '喜欢喝咖啡' in memory.get_long(), SELF + '#t03 memory.py:456-476')

    before4 = memory.get_long()
    r4 = memory.merge_long('喜欢喝咖啡')
    rec(4, 'merge_long 重复去重', 'merge_long("喜欢喝咖啡") 再写一次',
        'ret=%s unchanged=%s' % (r4, memory.get_long() == before4),
        r4 is False and memory.get_long() == before4, SELF + '#t04 memory.py:462-463')

    r5 = memory.merge_long('不喜欢喝咖啡')
    items5 = long_items()
    coffee5 = [x for x in items5 if '喝咖啡' in x]
    rec(5, 'merge_long 否定替换（原地）', 'merge_long("不喜欢喝咖啡")',
        'ret=%s items=%d coffee_item=%s' % (r5, len(items5), coffee5),
        r5 is True and len(items5) == 3 and coffee5 == ['不喜欢喝咖啡'],
        SELF + '#t05 memory.py:464-469 memcore.find_flip')

    r6a = memory.merge_long('计划考网络工程师')
    n6a = len(long_items())
    r6b = memory.merge_long('计划考网络工程师，报名费800元')
    items6 = long_items()
    rec(6, 'merge_long supersede（补充说明原地替换）', 'merge_long("计划考网络工程师")→merge_long("…，报名费800元")',
        'ret=%s/%s items=%d→%d hit=%d' % (r6a, r6b, n6a, len(items6),
                                         sum('报名费800元' in x for x in items6)),
        r6b is True and len(items6) == n6a and sum('报名费800元' in x for x in items6) == 1
        and '计划考网络工程师' not in items6,
        SELF + '#t06 memory.py:470-473 memcore.find_superset')

    r7 = memory.update_long('城市', '城市：深圳')
    g7 = memory.get_long()
    rec(7, 'update_long old_hint 定位+替换', 'update_long("城市","城市：深圳")',
        'ret=%s has深圳=%s has广州=%s items=%d' % (r7, '深圳' in g7, '广州' in g7, len(long_items())),
        r7 == 'replaced' and '城市：深圳' in long_items() and '城市：广州' not in long_items(),
        SELF + '#t07 memory.py:859-882')

    n7 = len(long_items())
    r8 = memory.update_long('火星基地的坐标信息', '火星基地：北纬30度', append_missing=False)
    rec(8, 'update_long 未命中 + append_missing=False', 'update_long("火星基地的坐标信息",…,append_missing=False)',
        'ret=%s items=%d(不变=%s)' % (r8, len(long_items()), len(long_items()) == n7),
        r8 == 'missing' and len(long_items()) == n7, SELF + '#t08 memory.py:873-877')

    r9 = memory.update_long('火星基地的坐标信息', '火星基地：北纬30度')
    rec(9, 'update_long 未命中 + append_missing=True', 'update_long("火星基地的坐标信息", "火星基地：北纬30度")',
        'ret=%s items=%d has=%s' % (r9, len(long_items()), '火星基地：北纬30度' in long_items()),
        r9 == 'added' and '火星基地：北纬30度' in long_items(), SELF + '#t09 memory.py:874-877')

    r10 = memory.update_long('火星基地', '火星基地：北纬30度')
    rec(10, 'update_long 同内容 skipped', 'update_long("火星基地","火星基地：北纬30度")',
        'ret=%s' % r10, r10 == 'skipped', SELF + '#t10 memory.py:878-879')

    r11 = memory.drop_long('火星基地的坐标')
    rec(11, 'drop_long 删除最相似条目', 'drop_long("火星基地的坐标")',
        'ret=%s remain=%d has火星=%s' % (r11, len(long_items()), any('火星' in x for x in long_items())),
        r11 is True and not any('火星' in x for x in long_items()), SELF + '#t11 memory.py:910-920')

    # ---------------- memory.py 短期 ----------------
    sidA, sidB = 'sess_core_A', 'sess_core_B'
    dA0 = memory.get_short_doc(sidA)
    rec(12, '短期 get_short_doc 结构', 'get_short_doc("sess_core_A")',
        'keys=%s content_len=%d' % (','.join(sorted(dA0)), len(str(dA0.get('content') or ''))),
        'content' in dA0, SELF + '#t12 memory.py:700-707')

    memory.set_short(sidA, '正在验证记忆库；明天要交周报')
    sa = memory.get_short(sidA)
    rec(13, 'set_short→get_short 往返', 'set_short(sidA,"正在验证记忆库；明天要交周报")',
        'len=%d equal=%s' % (len(sa), sa == '正在验证记忆库；明天要交周报'),
        sa == '正在验证记忆库；明天要交周报', SELF + '#t13 memory.py:714-737')

    ra1 = memory.merge_short(sidA, '喜欢打羽毛球')
    ra2 = memory.merge_short(sidA, '喜欢打羽毛球')
    sa2 = memory.get_short(sidA)
    rec(14, 'merge_short 追加+去重', 'merge_short(sidA,"喜欢打羽毛球")×2',
        'ret=%s/%s short_items=%d' % (ra1, ra2, len(memory._split_items(sa2))),
        ra1 is True and ra2 is False and '喜欢打羽毛球' in sa2 and len(memory._split_items(sa2)) == 3,
        SELF + '#t14 memory.py:739-758')

    memory.merge_short(sidB, 'B对话的私有要点：周三体检')
    sb = memory.get_short(sidB)
    rec(15, '短期按 sid 隔离（A/B 互不串）', 'merge_short(sidB,…) 后比 get_short(A)/get_short(B)',
        'A含B要点=%s B含A要点=%s' % ('周三体检' in memory.get_short(sidA), '打羽毛球' in sb),
        '周三体检' not in memory.get_short(sidA) and '打羽毛球' not in sb,
        SELF + '#t15 memory.py:695-770')

    ru = memory.update_short(sidA, '喜欢打羽毛球', '喜欢打乒乓球')
    rec(16, 'update_short 定位+替换', 'update_short(sidA,"喜欢打羽毛球","喜欢打乒乓球")',
        'ret=%s has乒乓=%s has羽毛=%s' % (ru, '喜欢打乒乓球' in memory.get_short(sidA),
                                        '喜欢打羽毛球' in memory.get_short(sidA)),
        ru == 'replaced' and '喜欢打乒乓球' in memory.get_short(sidA)
        and '喜欢打羽毛球' not in memory.get_short(sidA), SELF + '#t16 memory.py:886-906')

    rd = memory.drop_short(sidA, '明天要交周报')
    rec(17, 'drop_short 删除', 'drop_short(sidA,"明天要交周报")',
        'ret=%s has周报=%s' % (rd, '周报' in memory.get_short(sidA)),
        rd is True and '周报' not in memory.get_short(sidA), SELF + '#t17 memory.py:924-940')

    rdel = memory.delete_short(sidB)
    rec(18, 'delete_short 整条会话删除', 'delete_short(sidB)',
        'ret=%s after_len=%d' % (rdel, len(memory.get_short(sidB))),
        rdel is True and memory.get_short(sidB) == '', SELF + '#t18 memory.py:762-770')

    # ---------------- memvec ----------------
    st1 = memvec.sync(force=True)
    n_long = len(long_items())
    n_short = len(memory._split_items(memory.get_short(sidA)))
    rec(19, 'memvec.sync(force=True) 条目数=记忆条目', 'memvec.sync(force=True); status()',
        'items=%d expect=%d indexed=%s dim=%s' % (len(st1['items']), n_long + n_short,
                                                  st1['mat'] is not None,
                                                  getattr(st1['mat'], 'shape', None)),
        len(st1['items']) == n_long + n_short and st1['mat'] is not None
        and st1['mat'].shape[1] == 512, SELF + '#t19 memvec.py:248-287')

    hits = memvec.search('用户住在哪个城市', top_k=3, with_transcripts=False)
    rec(20, 'search 召回刚写入的长期条目', 'memvec.search("用户住在哪个城市", top_k=3)',
        'n=%d top=%s' % (len(hits), (hits[0]['content'][:26] + '|score=' + str(hits[0]['score']))
                         if hits else 'NONE'),
        bool(hits) and '城市：深圳' in hits[0]['content'], SELF + '#t20 memvec.py:516-623')

    hits_s = memvec.search('打乒乓球', sid=sidA, top_k=3, with_transcripts=False)
    hits_b = memvec.search('打乒乓球', sid='sess_core_B', top_k=3, with_transcripts=False)
    rec(21, 'search 短期按 sid 过滤', 'memvec.search("打乒乓球", sid=sidA / sid=sidB)',
        'A命中=%d B命中=%d A_top=%s' % (len(hits_s), len(hits_b),
                                       hits_s[0]['content'][:20] if hits_s else 'NONE'),
        bool(hits_s) and '打乒乓球' in hits_s[0]['content']
        and all('打乒乓球' not in h['content'] for h in hits_b),
        SELF + '#t21 memvec.py:551-575')

    # touch(): 写入后不调用 sync，等后台自动同步
    before_items = len(memvec._idx['items'])
    t0 = time.time()
    memory.merge_long('周三晚上去健身房锻炼')
    dirty_after = memvec._dirty
    synced = False
    while time.time() - t0 < 8:
        if any('健身房' in it['text'] for it in memvec._idx['items']):
            synced = True
            break
        time.sleep(0.2)
    rec(22, 'touch(): 写入后后台自动同步', 'merge_long(新要点) → 轮询 memvec._idx（不手动 sync）',
        'dirty_after_write=%s items=%d→%d synced=%s wait=%.1fs' % (
            dirty_after, before_items, len(memvec._idx['items']), synced, time.time() - t0),
        dirty_after is True and synced, SELF + '#t22 memvec.py:302-318 + memory.py:263-269')

    stt = memvec.status()
    rec(23, 'status() 字段齐全', 'memvec.status()',
        'items=%d indexed=%s backend=%s dim=%d ready=%s levels=%s' % (
            stt['items'], stt['indexed'], stt['backend'], stt['dim'], stt['ready'], stt['levels']),
        stt['items'] == len(memvec._idx['items']) and stt['indexed'] and stt['dim'] == 512
        and stt['ready'] is True, SELF + '#t23 memvec.py:626-648')

    vec_file = os.path.join(memory.MEM_DIR, '_vec.npy')
    meta_file = os.path.join(memory.MEM_DIR, '_vec_meta.json')
    meta0 = json.load(open(meta_file, encoding='utf-8')) if os.path.isfile(meta_file) else {}
    rec(24, '向量索引落盘（_vec.npy/_vec_meta.json）', '检查 memory.MEM_DIR 下文件 + meta',
        'npy=%s meta_keys=%d/%d sig=%s' % (
            os.path.isfile(vec_file), len(meta0.get('keys') or []),
            len(memvec._idx['items']), str(meta0.get('sig'))[:26]),
        os.path.isfile(vec_file) and os.path.isfile(meta_file)
        and len(meta0.get('keys') or []) == len(memvec._idx['items']),
        SELF + '#t24 memvec.py:215-245')

    rb = memvec.rebuild()
    rec(25, 'rebuild() 全量重建', 'memvec.rebuild()',
        'items=%d indexed=%s ms=%d backend=%s' % (rb['items'], rb['indexed'], rb['ms'], rb['backend']),
        rb['items'] == len(memvec._idx['items']) and rb['indexed'] is True and rb['ms'] >= 0,
        SELF + '#t25 memvec.py:651-667')

    # ---------------- ragstore.mem_replace / mem_load / mem_stats ----------------
    ms = ragstore.mem_stats()
    ml_items, ml_mat = ragstore.mem_load()
    rec(26, 'ragstore.mem_stats/mem_load 与 memvec 一致', 'ragstore.mem_stats(); ragstore.mem_load()',
        'stats_items=%d memvec_items=%d load=%d mat=%s' % (
            ms['items'], len(memvec._idx['items']), len(ml_items),
            getattr(ml_mat, 'shape', None)),
        ms['items'] == len(memvec._idx['items']) and len(ml_items) == ms['items']
        and ml_mat.shape == (ms['items'], 512) and ms['dim'] == 512,
        SELF + '#t26 ragstore.py:445-497')

    vm = deepread.verify_mem(sample=8)
    vm_checks = ','.join('%s:%s' % (c['name'][:10], 'OK' if c['ok'] else 'NG')
                         for c in vm.get('checks', []))[:110]
    rec(27, 'deepread.verify_mem() 全项', 'deepread.verify_mem(sample=8)',
        'ok=%s n=%d checks=%s' % (vm.get('ok'), vm.get('n', 0), vm_checks),
        bool(vm.get('ok')) is True and all(c['ok'] for c in vm.get('checks', [])),
        SELF + '#t27 deepread.py:848-900')

    # 后端不可用时：不许把 mem_vec 清空（P1-1）
    n_before_none = ragstore.mem_stats()['items']
    _orig = ragchunk.embed_texts
    ragchunk.embed_texts = lambda texts: None
    try:
        memory.merge_long('后端不可用期间写入的要点')
    finally:
        ragchunk.embed_texts = _orig
    n_after_none = ragstore.mem_stats()['items']
    rec(28, '向量后端不可用→mem_vec 不清空', '临时把 ragchunk.embed_texts 置 None 后 merge_long',
        'mem_vec %d→%d' % (n_before_none, n_after_none),
        n_after_none == n_before_none and n_after_none > 0,
        SELF + '#t28 memory.py:278-286')

    # 并发写：4 线程 × 4 条
    base_n = len(long_items())
    errs = []

    def _w(ti):
        for k in range(4):
            try:
                memory.merge_long('并发验证要点-%d-%d' % (ti, k))
            except Exception as e:  # noqa
                errs.append(repr(e))

    ths = [threading.Thread(target=_w, args=(i,)) for i in range(4)]
    t1 = time.time()
    [t.start() for t in ths]
    [t.join() for t in ths]
    items_now = long_items()
    got = sum(1 for x in items_now if x.startswith('并发验证要点-'))
    rec(29, '并发写 4 线程×4 条无丢失', 'ThreadPool(4) merge_long ×4',
        'errs=%d 写入=%d/16 items=%d→%d 耗时=%.1fs' % (
            len(errs), got, base_n, len(items_now), time.time() - t1),
        not errs and got == 16, SELF + '#t29 memory.py:49-58 _MEM_LOCK')

    # 最终再 sync 一次，核对三处数量一致
    st2 = memvec.sync(force=True)
    ms2 = ragstore.mem_stats()
    rec(30, '最终三方计数一致（memory/memvec/mem_vec）', 'memvec.sync(force=True); ragstore.mem_stats()',
        'memory=%d memvec=%d sqlite=%d' % (
            len(long_items()) + len(memory._split_items(memory.get_short(sidA))),
            len(st2['items']), ms2['items']),
        len(st2['items']) == ms2['items'] ==
        len(long_items()) + len(memory._split_items(memory.get_short(sidA))),
        SELF + '#t30')

except Exception:
    print('EXCEPTION:', traceback.format_exc()[-1200:])

# ---------------- 真实 data/ 未改动核对 ----------------
AFTER = _snap()
diff = [k for k in BEFORE if BEFORE[k] != AFTER[k]]
rec(31, '真实 data/ 只读未被改动', 'sha256+size+mtime_ns 快照比对（测前 vs 测后）',
    'files=%d changed=%s' % (len(BEFORE), diff or 'NONE'),
    not diff, SELF + '#t31 snapshot()/REAL_FILES')

rec(32, '临时隔离目录生效（写入未落真实 data/）', 'memory.MEM_DIR / ragstore.db_path()',
    'MEM_DIR_in_tmp=%s DB_in_tmp=%s' % (memory.MEM_DIR.startswith(TMP),
                                        ragstore.db_path().startswith(TMP)),
    memory.MEM_DIR.startswith(TMP) and ragstore.db_path().startswith(TMP), SELF + '#t32')

n_fail = sum(1 for r in RESULTS if not r['ok'])
summary = {'total': len(RESULTS), 'pass': len(RESULTS) - n_fail, 'fail': n_fail,
           'tmp': TMP, 'fail_ids': [r['id'] for r in RESULTS if not r['ok']]}
print('SUMMARY total=%(total)d pass=%(pass)d fail=%(fail)d fail_ids=%(fail_ids)s' % summary)
try:
    with open(OUT_JSON, 'w', encoding='utf-8') as f:
        json.dump({'summary': summary, 'before': BEFORE, 'after': AFTER,
                   'results': RESULTS}, f, ensure_ascii=False, indent=1)
    print('OUT:', OUT_JSON)
except Exception as e:
    print('write out fail:', e)
