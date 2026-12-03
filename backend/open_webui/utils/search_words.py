"""Word search that ignores case and Vietnamese accents ("can tho" finds "Cần Thơ").

A query matches a text when every word of the query starts a word of the text, in any order. Folding keeps one
character per character, so a position found in the folded text is the same position in the original text.
"""

import unicodedata


def fold_text(text: str) -> str:
    """Lower case without accents, one output character per input character."""
    out = []
    for ch in text or '':
        base = unicodedata.normalize('NFD', ch)[:1].lower() or ch
        out.append('d' if base == 'đ' else base)
    return ''.join(out)


def text_words(text: str) -> list[str]:
    """Folded words of a text (letters and digits)."""
    return ''.join(ch if ch.isalnum() else ' ' for ch in fold_text(text)).split()


def query_words(query: str) -> list[str]:
    """Words to look for. Single letters are dropped when longer words exist, since they match almost anything."""
    words = list(dict.fromkeys(text_words(query)))
    longer = [w for w in words if len(w) > 1]
    return longer or words


def matches_all(words: list[str], text: str) -> bool:
    """Every query word starts some word of the text."""
    if not words:
        return False
    have = text_words(text)
    return all(any(h.startswith(w) for h in have) for w in words)


def first_position(words: list[str], text: str) -> int:
    """Position in the original text of the first word that starts with a query word, or -1."""
    folded = fold_text(text)
    start = None
    for i, ch in enumerate(folded + ' '):
        if ch.isalnum():
            if start is None:
                start = i
        elif start is not None:
            if any(folded[start:i].startswith(w) for w in words):
                return start
            start = None
    return -1
