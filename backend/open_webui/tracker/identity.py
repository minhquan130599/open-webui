"""Conservative candidate retrieval without a cross-encoder."""
import re
import math
from collections import Counter
from open_webui.tracker.evidence import fold


def codes(text):
    # Restrict hard conflicts to explicit, stable business identifiers.
    return set(re.findall(r'\bOPP[_-][A-Z0-9_-]{4,}\b', (text or '').upper()))


def incompatible(a, b):
    """Final mutation guard: different explicit IDs need manual reconciliation."""
    a,b=codes(a),codes(b)
    return bool(a and b and a.isdisjoint(b))


def candidate_conflict(a,b):
    a, b = codes(a), codes(b)
    if not a or not b or not a.isdisjoint(b):
        return False
    # Similar-looking codes may be typos: retain them as candidates for semantic review.
    from difflib import SequenceMatcher
    return all(SequenceMatcher(None,x,y,autojunk=False).ratio() < .90 for x in a for y in b)


def lexical_ranks(query, candidates):
    docs = [Counter(fold(t).split()) for t in candidates]
    terms = set(fold(query).split())
    if not docs or not terms:
        return []
    avg = max(1, sum(sum(d.values()) for d in docs) / len(docs))
    idf = {t: math.log(1 + (len(docs) - sum(t in d for d in docs) + .5) /
                       (sum(t in d for d in docs) + .5)) for t in terms}
    def score(d):
        norm = 1.2 * (.25 + .75 * sum(d.values()) / avg)
        return sum(idf[t] * d[t] * 2.2 / (d[t] + norm) for t in terms if d[t])
    scored = [(i, score(d)) for i, d in enumerate(docs) if not candidate_conflict(query, candidates[i])]
    return [i for i, s in sorted(scored, key=lambda p: (-p[1], p[0])) if s > 0]


def fuse(query, candidates, dense, k):
    from open_webui.tracker.fuzzy import ranks
    lexical = lexical_ranks(query, candidates)
    fuzzy = ranks(query, candidates, max(k * 3, 12))
    scores = {}
    for ranked in (dense, lexical, fuzzy):
        for rank, idx in enumerate(ranked[:max(k * 3, 12)], 1):
            idx = int(idx)
            if not candidate_conflict(query, candidates[idx]):
                scores[idx] = scores.get(idx, 0) + 1 / (60 + rank)
    return sorted(scores, key=lambda i: (-scores[i], i))[:k]
