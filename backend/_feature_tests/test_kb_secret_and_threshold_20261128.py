# -*- coding: utf-8 -*-
"""知识库：私钥过滤 + 召回阈值（2026-11-28）

背景（用户报「RAG 触发率不行」，实测挖出两个真缺陷）：
  1. 知识库目录下的 `hardwordy.pem` 是**完整 RSA 私钥**，被切成 5 块进了
     检索库；任何问句都可能把它召回、经 RAG 注入上下文 —— 走云端通道
     就等于把私钥上传给第三方。
  2. `MIN_VEC` 只有 0.40，而 bge 对中文短句的余弦基线就在 0.40 上下，
     于是「你好」能注入 1220 字、「继续」714 字，12 条无关问句里 6 条误召回。

本文件把这些行为钉住，防止以后被改回去。
直接跑：py -3 backend/_feature_tests/test_kb_secret_and_threshold_20261128.py
"""
import os
import sys

ROOT = os.path.abspath(os.path.join(os.path.dirname(__file__), "..", ".."))
sys.path.insert(0, ROOT)
os.chdir(ROOT)

from backend import kb                                    # noqa: E402

OK = 0
BAD = 0


def check(name, cond, extra=""):
    global OK, BAD
    if cond:
        OK += 1
        print("  [OK]   %s%s" % (name, ("  " + extra) if extra else ""))
    else:
        BAD += 1
        print("  [FAIL] %s%s" % (name, ("  " + extra) if extra else ""))


print("=" * 66)
print("1. 内容级私钥检测（扩展名可改，内容改不了）")
PEM = ("-----BEGIN RSA PRIVATE KEY-----\n"
       "MIIEpAIBAAKCAQEAv4LugzibGurc2C7JhPFHybTG2022UsIJ1RHDbPt7mvu4ZELc\n"
       "-----END RSA PRIVATE KEY-----")
check("私钥文本不建索引", kb._chunk_text(PEM) == [], "返回 %r" % (kb._chunk_text(PEM),))
check("OPENSSH 私钥也不建索引",
      kb._chunk_text("-----BEGIN OPENSSH PRIVATE KEY-----\nabc\n") == [])
check("普通文本照常建索引", len(kb._chunk_text("这是一份普通的说明文档。" * 20)) > 0)
check("空文本不建索引", kb._chunk_text("   \n\n  ") == [])

print("=" * 66)
print("2. 扩展名过滤")
for ext in (".pem", ".key", ".env", ".exe", ".db"):
    check("%s 在黑名单里" % ext, ext in kb._DENY_EXT)
check(".pdf 不在黑名单（正常文档）", ".pdf" not in kb._DENY_EXT)
check(".md 不在黑名单", ".md" not in kb._DENY_EXT)

print("=" * 66)
print("3. 真实索引里不能有私钥块")
kb.ensure_index()
rels = [str(c.get("rel") or "").lower() for c in (kb._idx.get("chunks") or [])]
check("索引里没有 .pem 块", not any(r.endswith(".pem") for r in rels),
      "文档=%s" % sorted(set(rels)))
check("索引版本 >= 3（旧索引会被强制重建）", kb._INDEX_VERSION >= 3,
      "当前 %s" % kb._INDEX_VERSION)
_leak = [c for c in (kb._idx.get("chunks") or [])
         if any(m in (c.get("text") or "").upper() for m in kb._SECRET_MARKS)]
check("没有任何块含私钥特征串", not _leak, "命中 %d 块" % len(_leak))

print("=" * 66)
print("4. 召回阈值（真实知识库）")
check("MIN_VEC >= 0.45", kb.MIN_VEC >= 0.45, "当前 %.2f" % kb.MIN_VEC)

NEG = ["报销流程", "部署步骤", "今天天气怎么样", "帮我写一段排序代码", "股票行情",
       "滤网怎么洗", "晚交货赔多少钱", "你好", "继续", "嗯", "谢谢", "帮我写个周报"]
bad = []
for q in NEG:
    if (kb.build_rag_context(q, top_k=2) or ""):
        bad.append(q)
check("无关问句一条都不召回", not bad, "误召回=%s" % bad)

# 正样本：库里是《入团申请书》，这些问句应当能召回。
# 注意「介绍人」是**已知漏召回**：原文里没有这个词，属于库里确实没这条信息，
# 所以只要求整体召回率，不逐条硬卡。
POS = ["入团申请书怎么写", "入团动机", "团组织对我的考验", "我为什么要加入共青团",
       "介绍人", "团员义务", "申请书里写了什么"]
hit = [q for q in POS if (kb.build_rag_context(q, top_k=2) or "")]
check("相关问句召回 >= 5/7", len(hit) >= 5, "实得 %d/7" % len(hit))

print("=" * 66)
print("5. 注入内容必须带来源（模型才能说清出自哪篇）")
ctx = kb.build_rag_context("入团动机", top_k=1) or ""
check("注入文本含【知识库资料】标记", "【知识库资料】" in ctx)
check("注入文本含来源文件名", ".pdf" in ctx or "资料1" in ctx)
check("注入文本不含私钥", "PRIVATE KEY" not in ctx.upper())

print("=" * 66)
print("通过 %d / 失败 %d" % (OK, BAD))
if BAD:
    sys.exit(1)
print("全部通过")
