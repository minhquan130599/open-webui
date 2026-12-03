"""Word search for Vietnamese text.

A text matches a query when every query word is a word of the text, in any order. A query word typed with accents
must match with the same accents ("thơ" does not match "thời" or "thọ"); a query word typed without accents matches
any accents ("can tho" matches "Cần Thơ"). A query word may also match the start of a code whose rest is digits
("cahn" matches "cahn26124").
"""

import unicodedata


def fold_text(text: str) -> str:
    """Lower case without accents, one output character per input character."""
    out = []
    for ch in text or '':
        base = unicodedata.normalize('NFD', ch)[:1].lower() or ch
        out.append('d' if base == 'đ' else base)
    return ''.join(out)


def _spans(text: str) -> list[tuple[int, str]]:
    """(start, lower case word) for each word of the text (letters and digits)."""
    spans, start = [], None
    for i, ch in enumerate((text or '') + ' '):
        if ch.isalnum():
            if start is None:
                start = i
        elif start is not None:
            spans.append((start, unicodedata.normalize('NFC', text[start:i]).lower()))
            start = None
    return spans


def query_words(query: str) -> list[str]:
    """Words to look for. Single letters are dropped when longer words exist, since they match almost anything."""
    words = list(dict.fromkeys(word for _, word in _spans(unicodedata.normalize('NFC', query or ''))))
    longer = [w for w in words if len(w) > 1]
    return longer or words


def word_matches(query_word: str, word: str) -> bool:
    """One query word against one lower case word of the text."""
    target = fold_text(word) if query_word == fold_text(query_word) else word
    return target == query_word or (target.startswith(query_word) and target[len(query_word) :].isdigit())


def matches_all(words: list[str], text: str) -> bool:
    """Every query word is a word of the text."""
    if not words:
        return False
    have = [word for _, word in _spans(text)]
    return all(any(word_matches(w, h) for h in have) for w in words)


def first_position(words: list[str], text: str) -> int:
    """Position in the text of the first word matching a query word, or -1."""
    for start, word in _spans(text):
        if any(word_matches(w, word) for w in words):
            return start
    return -1


def nothing_found(what: str, query: str) -> str:
    """What an empty search result tells the model: nothing matched, so nothing else may be presented as the match."""
    return (
        f'Không có {what} nào chứa đủ các từ "{query}" trong các kênh người dùng này được xem. Nếu đây là kết quả cuối '
        'cùng thì trả lời là không tìm thấy (người dùng có thể chưa được thêm vào kênh); không coi một kết quả khác '
        'là thứ người dùng hỏi.'
    )
