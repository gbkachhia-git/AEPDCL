"""Small dependency-free BM25 (Okapi) index with a title/section boost. In-memory; rebuilt from DB chunks."""
from __future__ import annotations

import math
from collections import Counter
from dataclasses import dataclass, field

from .text import tokenize


@dataclass
class IndexedChunk:
    chunk_id: int
    doc_id: int
    text: str
    section: str | None
    page: int | None
    tokens: list[str] = field(default_factory=list)
    tf: Counter = field(default_factory=Counter)


class BM25Index:
    def __init__(self, k1: float = 1.4, b: float = 0.75, field_boost: float = 2.0):
        self.k1, self.b, self.boost = k1, b, field_boost
        self.chunks: list[IndexedChunk] = []
        self.df: Counter = Counter()
        self.avgdl = 0.0

    def build(self, rows: list[tuple[int, int, str, str | None, int | None, str]]) -> "BM25Index":
        """rows: (chunk_id, doc_id, text, section, page, doc_title)"""
        self.chunks = []
        self.df = Counter()
        total = 0
        for cid, did, text, section, page, title in rows:
            toks = tokenize(text)
            head = tokenize(f"{title or ''} {section or ''}")
            tf = Counter(toks)
            for t in head:  # heading terms count `boost` times
                tf[t] += self.boost
            ic = IndexedChunk(cid, did, text, section, page, toks, tf)
            self.chunks.append(ic)
            total += len(toks) + len(head)
            for t in tf:
                self.df[t] += 1
        self.avgdl = (total / len(self.chunks)) if self.chunks else 0.0
        return self

    def search(self, query: str, k: int = 5, doc_ids: set[int] | None = None) -> list[tuple[IndexedChunk, float]]:
        q = tokenize(query, expand=True)
        if not q or not self.chunks:
            return []
        n = len(self.chunks)
        scores: list[tuple[IndexedChunk, float]] = []
        qc = Counter(q)
        for ch in self.chunks:
            if doc_ids is not None and ch.doc_id not in doc_ids:
                continue
            dl = sum(ch.tf.values()) or 1
            s = 0.0
            for t, qf in qc.items():
                f = ch.tf.get(t)
                if not f:
                    continue
                idf = math.log(1 + (n - self.df[t] + 0.5) / (self.df[t] + 0.5))
                s += idf * (f * (self.k1 + 1)) / (f + self.k1 * (1 - self.b + self.b * dl / (self.avgdl or 1))) * (1 + 0.1 * (qf - 1))
            if s > 0:
                scores.append((ch, s))
        scores.sort(key=lambda x: -x[1])
        return scores[:k]
