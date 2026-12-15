# -*- coding: utf-8 -*-
"""memory-core 检索模块：jieba 分词 + BM25 关键词检索（向量检索留待 v3，届时混合排序）"""
import math
from collections import Counter
import jieba


def tokenize(text: str):
    return [w for w in jieba.lcut(text) if w and w.strip()]


class BM25:
    def __init__(self, docs):
        # docs: list[(doc_id, text)]
        self.k1 = 1.5
        self.b = 0.75
        self.docs = docs
        self.corpus = [tokenize(t) for _, t in docs]
        self.dl = [len(t) for t in self.corpus]
        self.avgdl = sum(self.dl) / max(1, len(self.dl))
        self.N = len(docs)
        df = Counter()
        for toks in self.corpus:
            for w in set(toks):
                df[w] += 1
        self.idf = {w: math.log(1 + (self.N - d + 0.5) / (d + 0.5)) for w, d in df.items()}

    def score(self, query, top_k=10):
        q = tokenize(query)
        out = []
        for i, toks in enumerate(self.corpus):
            tf = Counter(toks)
            s = 0.0
            for w in q:
                if w not in tf:
                    continue
                t = tf[w]
                denom = t + self.k1 * (1 - self.b + self.b * self.dl[i] / self.avgdl)
                s += self.idf[w] * t * (self.k1 + 1) / denom
            if s > 0:
                out.append((s, self.docs[i][0], self.docs[i][1]))
        out.sort(key=lambda x: -x[0])
        return out[:top_k]
