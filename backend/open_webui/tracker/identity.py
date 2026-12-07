"""Which items may be the same work, for the code that chooses what the model is shown (check.trung_voi neighbours,
dedupe pairs). Nothing here decides that two items are one: the model does.

- codes / incompatible: two names carrying different opportunity codes (OPP_…, the business id of a deal) are two
  deals; only the shape of the code is read, never what the words say.
- lexical_ranks / fuse: BM25 over the words of the names, fused with the embedding ranking (reciprocal rank), so a
  near-identical name the embedding ranks low is still shown."""
import math
import re
import unicodedata
from collections import Counter

_CODE = re.compile(r'\bOPP[_-][A-Z0-9_-]{4,}\b')


def fold(text: str) -> str:
    text = unicodedata.normalize('NFD', text or '').lower().replace('đ', 'd')
    text = ''.join(ch for ch in text if unicodedata.category(ch) != 'Mn')
    return ' '.join(re.sub(r'[^a-z0-9]+', ' ', text).split())


def codes(text: str) -> set[str]:
    return set(_CODE.findall((text or '').upper()))


def incompatible(a: str, b: str) -> bool:
    x, y = codes(a), codes(b)
    return bool(x and y and x.isdisjoint(y))


def lexical_ranks(query: str, candidates: list[str]) -> list[int]:
    docs = [Counter(fold(t).split()) for t in candidates]
    terms = set(fold(query).split())
    if not docs or not terms:
        return []
    avg = max(1.0, sum(sum(d.values()) for d in docs) / len(docs))
    have = {t: sum(t in d for d in docs) for t in terms}
    idf = {t: math.log(1 + (len(docs) - have[t] + 0.5) / (have[t] + 0.5)) for t in terms}

    def score(d: Counter) -> float:
        norm = 1.2 * (0.25 + 0.75 * sum(d.values()) / avg)
        return sum(idf[t] * d[t] * 2.2 / (d[t] + norm) for t in terms if d[t])

    scored = [(i, score(d)) for i, d in enumerate(docs)]
    return [i for i, s in sorted(scored, key=lambda p: (-p[1], p[0])) if s > 0]


RRF_K = 60


def fuse(query: str, candidates: list[str], dense: list[int], k: int) -> list[int]:
    """The k candidates best ranked by meaning (dense) and by words together; different OPP codes left out."""
    scores: dict[int, float] = {}
    for ranked in (dense, lexical_ranks(query, candidates)):
        for rank, idx in enumerate(ranked[:max(k * 3, 12)], 1):
            idx = int(idx)
            if not incompatible(query, candidates[idx]):
                scores[idx] = scores.get(idx, 0.0) + 1 / (RRF_K + rank)
    return sorted(scores, key=lambda i: (-scores[i], i))[:k]
