"""Typo-tolerant candidate generation, not an identity decision."""
from difflib import SequenceMatcher
from open_webui.tracker.evidence import fold

try:
    from rapidfuzz.fuzz import ratio as _ratio
except ImportError:
    def _ratio(a,b):
        return 100 * SequenceMatcher(None,a,b,autojunk=False).ratio()


def similarity(a,b):
    a,b=fold(a),fold(b)
    if not a or not b:
        return 0.0
    return max(_ratio(a,b), _ratio(' '.join(sorted(a.split())), ' '.join(sorted(b.split()))))/100


def ranks(query, candidates, limit=12):
    scored=[(i,similarity(query,t)) for i,t in enumerate(candidates)]
    return [i for i,s in sorted(scored,key=lambda x:(-x[1],x[0]))[:limit] if s >= .40]


def source_name_match(name, text):
    """A unique multi-token near-match is a candidate; callers must check ambiguity."""
    key=fold(name).split()
    if len(key)<2 or len(''.join(key))<8:
        return False
    words=fold(text).split()
    return any(similarity(name,' '.join(words[i:i+len(key)]))>=.92
               for i in range(max(0,len(words)-len(key)+1)))
