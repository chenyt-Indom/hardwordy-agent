# -*- coding: utf-8 -*-
"""知识库验证 · 第 2 部分：backend/ragchunk.py 切分/归类验证（纯内存数据，不写盘）。"""
import sys, os, json, time, traceback
import numpy as np

ROOT = r'D:\local-multimodal-src'
sys.path.insert(0, ROOT)
OUT = os.path.join(os.path.dirname(os.path.abspath(__file__)), '_verify_memkb_ragchunk_out.json')

SAMPLE = """# 第一章 入团申请

我叫陈宇桐，今年十七岁，是市第二中学高二年级的学生。我志愿加入中国共产主义青年团。中国共产主义青年团是中国共产党领导的先进青年的群团组织，是广大青年在实践中学习中国特色社会主义和共产主义的学校。从小学到中学，我身边有很多团员，他们认真、肯干、乐于帮助别人，给我留下了很深的印象。

我想加入共青团，是因为我希望自己也能成为那种“帮得上忙”的人。我平时喜欢自己琢磨电脑和程序。家里有一台旧电脑，我没事就自己瞎捣鼓。后来在网上看到有人写程序，觉得挺神奇，就跟着自学。

# 第二章 春季高考与家庭沟通

初二那年，我和家里认真谈了几次，最后决定不走普通高考，而是走春季高考，去读一个自己真正想学的方向。当时也有人觉得这是“放弃”，但我知道，我不是不想要未来，只是想换一条路走。

家里一开始并不支持我学计算机，他们担心我走偏，担心我以后没有出路。后来我把自己的计划一条条讲给他们听，他们才慢慢放心。

# 第三章 团员义务与未来打算

如果团组织批准我的申请，我会认真履行团员的义务，遵守团的纪律，积极参加团组织的各项活动，按时交纳团费。我还会在学习上更加努力，在同学中起到带头作用。

我知道自己还有很多缺点，比如做事有时候不够细心，遇到难题容易着急。这些问题，我愿意带着它们往前走，也愿意在团组织的引导和帮助下，慢慢找到答案。
"""

# 超长单段（无空行、无标题）——触发 split_sentences / _split_long
LONG_PARA = "".join(
    "第%d句：这是用于验证超长段落按句拆分行为的中文样本句子，内容涉及程序设计与数学建模。" % i
    for i in range(1, 26))

SENT_END = "。！？；!?;…”\"）)】」』"


def strip_all(s):
    return "".join((s or "").split())


def main():
    from backend import ragchunk as rc
    out = {'checks': {}, 'errors': []}

    def put(k, v):
        out['checks'][k] = v

    # R1 split_paragraphs 不丢字 + 段落数 + 标题边界
    try:
        paras = rc.split_paragraphs(SAMPLE)
        put('R1_n_paras', len(paras))
        put('R1_no_loss', strip_all(''.join(paras)) == strip_all(SAMPLE))
        put('R1_heads', [p.split('\n')[0][:24] for p in paras])
        put('R1_heading_starts', [p.lstrip().startswith('#') for p in paras])
        # \r\n 归一化
        put('R1_crlf_equal', rc.split_paragraphs(SAMPLE.replace('\n', '\r\n')) == paras)
        # 空串 / 空白
        put('R1_empty', [len(rc.split_paragraphs('')), len(rc.split_paragraphs('  \n\n \t'))])
    except Exception:
        put('R1_err', traceback.format_exc())

    # R2 split_sentences 不丢字 + 句末边界
    try:
        ss = rc.split_sentences(SAMPLE.replace('\n', ''))
        put('R2_n', len(ss))
        put('R2_no_loss', strip_all(''.join(ss)) == strip_all(SAMPLE))
        put('R2_ends_punct', all((x.rstrip()[-1] in SENT_END) for x in ss))
        put('R2_lens', [len(x) for x in ss][:20])
        ls = rc.split_sentences(LONG_PARA)
        put('R2_long_n', len(ls))
        put('R2_long_no_loss', strip_all(''.join(ls)) == strip_all(LONG_PARA))
        put('R2_long_lens', [len(x) for x in ls])
        put('R2_long_ends', [x.rstrip()[-1] for x in ls])
    except Exception:
        put('R2_err', traceback.format_exc())

    # R3 semantic_chunks（真实向量）
    t0 = time.time()
    try:
        chunks = rc.semantic_chunks(SAMPLE)
        put('R3_ms', int((time.time() - t0) * 1000))
        put('R3_n', len(chunks))
        put('R3_join_no_loss', strip_all(''.join(c['text'] for c in chunks)) == strip_all(SAMPLE))
        put('R3_max_len', max(len(c['text']) for c in chunks) if chunks else 0)
        put('R3_meta', [{'i0': c['i0'], 'i1': c['i1'], 'sim': c['sim'], 'len': len(c['text']),
                         's': c.get('s'), 'e': c.get('e'),
                         'head': c['text'][:30].replace('\n', ' '),
                         'tail': c['text'][-16:].replace('\n', ' ')} for c in chunks])
        # 非末块块尾落在句末标点
        bad_tail = [i for i, c in enumerate(chunks[:-1])
                    if c['text'].rstrip() and c['text'].rstrip()[-1] not in SENT_END]
        put('R3_bad_tail_idx', bad_tail)
        # 偏移校准：text[s:e] 去空白 == 块文本去空白
        offs_bad = []
        for c in chunks:
            s, e = c.get('s'), c.get('e')
            if s is None or e is None or strip_all(SAMPLE[s:e]) != strip_all(c['text']):
                offs_bad.append({'i0': c['i0'], 's': s, 'e': e})
        put('R3_offsets_bad', offs_bad)
        # 同一块不应跨主题：检查关键词是否同块出现
        cross = []
        for i, c in enumerate(chunks):
            t = c['text']
            if ('旧电脑' in t and '春季高考' in t) or ('春季高考' in t and '团员义务' in t):
                cross.append(i)
        put('R3_cross_topic_blocks', cross)
        put('R3_chunk_topics', [c['text'][:18].replace('\n', ' ') for c in chunks])
    except Exception:
        chunks = []
        put('R3_err', traceback.format_exc())

    # R4 semantic_chunks 空文本
    try:
        put('R4_empty', [len(rc.semantic_chunks('')), len(rc.semantic_chunks('   \n  '))])
    except Exception:
        put('R4_err', traceback.format_exc())

    # R5 semantic_chunks 超长单段
    try:
        cl = rc.semantic_chunks(LONG_PARA)
        put('R5_n', len(cl))
        put('R5_join_no_loss', strip_all(''.join(c['text'] for c in cl)) == strip_all(LONG_PARA))
        put('R5_lens', [len(c['text']) for c in cl])
        put('R5_tails', [c['text'].rstrip()[-1] for c in cl])
        put('R5_le_max', all(len(c['text']) <= rc.MAX_LEN for c in cl))
    except Exception:
        put('R5_err', traceback.format_exc())

    # R6 label_words
    try:
        w1 = rc.label_words(['篮球训练要练运球和投篮。篮球比赛讲究配合。', '今天篮球训练很累，投篮命中率提高了。'])
        w2 = rc.label_words(['中国共产党领导的先进青年团组织，入团申请要写清楚。', '入团申请书里写了共青团的历史与团员义务。'])
        put('R6_words1', w1)
        put('R6_words2', w2)
        put('R6_empty', repr(rc.label_words([])))
    except Exception:
        put('R6_err', traceback.format_exc())

    # R7 cluster_topics on chunk vectors
    try:
        if len(chunks) >= 2:
            vecs = rc.embed_texts([c['text'] for c in chunks])
            put('R7_vec_shape', list(vecs.shape) if vecs is not None else None)
            labels = rc.cluster_topics(vecs)
            put('R7_labels', [int(x) for x in labels])
            put('R7_n_clusters', len(set(int(x) for x in labels)))
        else:
            put('R7_skip', 'chunks<2')
    except Exception:
        put('R7_err', traceback.format_exc())

    # R8 classify_chunks（首次 + 用已有中心重跑保持稳定）
    try:
        if len(chunks) >= 2:
            vecs = rc.embed_texts([c['text'] for c in chunks])
            mat = np.asarray(vecs, dtype=np.float32)
            ck = [{'rel': 'sample.md', 'idx': i, 'text': c['text']} for i, c in enumerate(chunks)]
            r1 = rc.classify_chunks(ck, mat)
            put('R8_r1_labels', r1['labels'])
            put('R8_r1_n_new', r1['n_new'])
            put('R8_r1_words', r1['words'])
            put('R8_r1_centers', list(r1['centers'].keys()))
            prev = {k: (np.asarray(v), sum(1 for x in r1['labels'] if x == k)) for k, v in r1['centers'].items()}
            r2 = rc.classify_chunks(ck, mat, prev=prev)
            put('R8_r2_labels', r2['labels'])
            put('R8_r2_n_new', r2['n_new'])
            put('R8_stable', r1['labels'] == r2['labels'])
            put('R8_empty', rc.classify_chunks([], np.zeros((0, 512), dtype=np.float32)))
    except Exception:
        put('R8_err', traceback.format_exc())

    # R9 topic_summary
    try:
        if chunks:
            summ = rc.topic_summary([{'rel': 'sample.md', 'text': c['text']} for c in chunks],
                                    [1 if i < 3 else 2 for i in range(len(chunks))])
            put('R9_summary', summ)
    except Exception:
        put('R9_err', traceback.format_exc())

    # R10 paragraph_spans 偏移一致性
    try:
        sp = rc.paragraph_spans(SAMPLE)
        put('R10_n', len(sp))
        put('R10_bad', [i for i, x in enumerate(sp) if strip_all(SAMPLE[x['s']:x['e']]) != strip_all(x['text'])])
        put('R10_head_flags', [x.get('head') for x in sp])
    except Exception:
        put('R10_err', traceback.format_exc())

    json.dump(out, open(OUT, 'w', encoding='utf-8'), ensure_ascii=False, indent=1, default=str)
    print(json.dumps(out, ensure_ascii=False, default=str)[:4000])


if __name__ == '__main__':
    main()
