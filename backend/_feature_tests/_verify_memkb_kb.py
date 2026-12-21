# -*- coding: utf-8 -*-
"""知识库验证 · 第 1 部分：backend/kb.py 只读真实知识库验证。

约束：不改动 data/kb 与 data/rag_index.sqlite（前后指纹比对）。
运行：python _verify_memkb_kb.py
输出：_verify_memkb_kb_out.json（同目录）
"""
import sys, os, json, hashlib, time, traceback

ROOT = r'D:\local-multimodal-src'
sys.path.insert(0, ROOT)
KB_DIR = os.path.join(ROOT, 'data', 'kb')
DB = os.path.join(ROOT, 'data', 'rag_index.sqlite')
OUT = os.path.join(os.path.dirname(os.path.abspath(__file__)), '_verify_memkb_kb_out.json')


def snap():
    out = {}
    for r, d, f in os.walk(KB_DIR):
        for x in f:
            p = os.path.join(r, x)
            st = os.stat(p)
            with open(p, 'rb') as fh:
                out[os.path.relpath(p, ROOT).replace('\\', '/')] = [
                    st.st_size, round(st.st_mtime, 3),
                    hashlib.sha1(fh.read()).hexdigest()]
    for suf in ('', '-wal', '-shm'):
        p = DB + suf
        if os.path.exists(p):
            st = os.stat(p)
            with open(p, 'rb') as fh:
                out[os.path.relpath(p, ROOT).replace('\\', '/')] = [
                    st.st_size, round(st.st_mtime, 3),
                    hashlib.sha1(fh.read()).hexdigest()]
    return out


def main():
    before = snap()
    out = {'before': before, 'checks': {}, 'errors': []}
    try:
        from backend import kb, ragstore, embed
    except Exception:
        out['errors'].append(traceback.format_exc())
        json.dump(out, open(OUT, 'w', encoding='utf-8'), ensure_ascii=False, indent=1)
        print(json.dumps(out, ensure_ascii=False)[:2000])
        return

    def put(k, v):
        out['checks'][k] = v

    try:
        put('embed_info', embed.info())
    except Exception as e:
        put('embed_info_err', repr(e))

    # K1 list_documents
    try:
        docs = kb.list_documents()
        put('K1_docs', [
            {kk: d.get(kk) for kk in ('rel', 'folder', 'filename', 'ext', 'size', 'chars', 'indexed', 'note')}
            for d in docs])
    except Exception:
        put('K1_err', traceback.format_exc())

    # K2 tree_text
    try:
        tt = kb.tree_text()
        put('K2_tree_text', tt[:800])
        put('K2_lines', len(tt.splitlines()))
    except Exception:
        put('K2_err', traceback.format_exc())

    # K3 index_status
    try:
        st = kb.index_status()
        put('K3_index_status', {k: st.get(k) for k in ('chunks', 'docs', 'embedded', 'dim', 'sig', 'backend',
                                                       'model', 'ready', 'building', 'error', 'last_ms')})
    except Exception:
        put('K3_err', traceback.format_exc())

    # K4 chunk_counts
    try:
        put('K4_chunk_counts', kb.chunk_counts())
    except Exception:
        put('K4_err', traceback.format_exc())

    # K5 raw chunk text & doc text
    try:
        idx = kb._idx
        ch = idx.get('chunks') or []
        put('K5_n_chunks', len(ch))
        put('K5_chunks_meta', [
            {'idx': c.get('idx'), 'rel': c.get('rel'), 'topic': c.get('topic'),
             's': c.get('s'), 'e': c.get('e'), 'len': len(c.get('text') or ''),
             'head': (c.get('text') or '')[:36].replace('\n', ' '),
             'tail': (c.get('text') or '')[-24:].replace('\n', ' ')}
            for c in ch])
        put('K5_vec_shape', list(idx.get('vectors').shape) if idx.get('vectors') is not None else None)
        doc_text, note = kb.read_doc(os.path.join(KB_DIR, '入团申请书.pdf'))
        put('K5_doc_chars', len(doc_text))
        put('K5_doc_note', note)
        # 拼回校验：所有块文本去空白 == 文档去空白？
        joined = ''.join((c.get('text') or '') for c in ch)
        strip = lambda s: ''.join(s.split())
        put('K5_join_equal_strip', strip(joined) == strip(doc_text))
        put('K5_join_len', len(strip(joined)))
        put('K5_doc_len', len(strip(doc_text)))
    except Exception:
        put('K5_err', traceback.format_exc())

    # K6 search queries
    queries = ['入团申请书', '共青团 申请 入团', '自学 编程 电脑', '春季高考', '团员义务 团组织纪律',
               '量子力学 薛定谔方程']
    qres = {}
    for q in queries:
        try:
            t0 = time.time()
            rs = kb.search(q, top_k=5)
            qres[q] = {
                'ms': int((time.time() - t0) * 1000),
                'n': len(rs),
                'items': [{'rank': i + 1, 'score': r.get('score'), 'vec': r.get('vec_score'),
                           'kw': r.get('kw_score'), 'kw_bm25': r.get('kw_bm25'),
                           'chunk': r.get('chunk'), 'cite': r.get('cite'),
                           'topic': r.get('topic'), 'rel': r.get('rel'),
                           'head': (r.get('content') or '')[:44].replace('\n', ' ')}
                          for i, r in enumerate(rs)]}
        except Exception:
            qres[q] = {'err': traceback.format_exc()}
    put('K6_search', qres)

    # K7 top_k caps + ordering
    try:
        r2 = kb.search('入团申请书', top_k=2)
        put('K7_topk2', {'n': len(r2), 'scores': [r.get('score') for r in r2]})
        rs = kb.search('入团申请书', top_k=6)
        sc = [r.get('score') for r in rs]
        put('K7_sorted_desc', sc == sorted(sc, reverse=True))
        put('K7_scores', sc)
    except Exception:
        put('K7_err', traceback.format_exc())

    # K8 citation format + content identity against chunks
    try:
        rs = kb.search('入团申请书', top_k=6)
        chmap = {(c.get('rel'), int(c.get('idx'))): c.get('text') for c in (kb._idx.get('chunks') or [])}
        bad_cite, bad_content = [], []
        for r in rs:
            exp = '%s#%d' % (r.get('rel'), int(r.get('chunk') or 0))
            if r.get('cite') != exp:
                bad_cite.append((r.get('cite'), exp))
            if chmap.get((r.get('rel'), int(r.get('chunk') or 0))) != r.get('content'):
                bad_content.append(r.get('cite'))
        put('K8_cite_bad', bad_cite)
        put('K8_content_bad', bad_content)
        put('K8_cites', [r.get('cite') for r in rs])
    except Exception:
        put('K8_err', traceback.format_exc())

    # K9 build_rag_context
    try:
        ctx = kb.build_rag_context('入团申请书', top_k=4)
        put('K9_ctx_len', len(ctx))
        put('K9_ctx_head', ctx[:260])
        put('K9_ctx_tail', ctx[-200:])
    except Exception:
        put('K9_err', traceback.format_exc())

    # K10 negative query rag context
    try:
        ctx2 = kb.build_rag_context('量子力学 薛定谔方程', top_k=4)
        put('K10_ctx_neg_len', len(ctx2))
        put('K10_ctx_neg', ctx2[:200])
    except Exception:
        put('K10_err', traceback.format_exc())

    # K11 index <-> sqlite consistency
    try:
        stats = ragstore.kb_stats()
        put('K11_kb_stats', stats)
        st = kb.index_status()
        put('K11_index_status', {'chunks': st.get('chunks'), 'docs': st.get('docs'), 'dim': st.get('dim')})
        put('K11_equal', {'chunks': stats.get('chunks') == st.get('chunks'),
                          'docs': stats.get('docs') == st.get('docs'),
                          'dim': stats.get('dim') == st.get('dim')})
    except Exception:
        put('K11_err', traceback.format_exc())

    # K12 node-free title / weird queries
    try:
        r_blank = kb.search('', top_k=3)
        put('K12_blank_n', len(r_blank))
        r_short = kb.search('的', top_k=3)
        put('K12_stop_n', len(r_short))
    except Exception:
        put('K12_err', traceback.format_exc())

    out['after'] = snap()
    out['unchanged'] = out['after'] == before
    out['changed_keys'] = [k for k in set(before) | set(out['after']) if before.get(k) != out['after'].get(k)]
    json.dump(out, open(OUT, 'w', encoding='utf-8'), ensure_ascii=False, indent=1)
    print(json.dumps(out, ensure_ascii=False)[:4000])


if __name__ == '__main__':
    main()
