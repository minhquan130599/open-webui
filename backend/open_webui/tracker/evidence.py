"""Conservative source checks used by the tracker; no network or model dependencies."""
import datetime
import re
import unicodedata


def fold(text: str) -> str:
    text = unicodedata.normalize('NFD', text or '').lower().replace('đ', 'd')
    text = ''.join(ch for ch in text if unicodedata.category(ch) != 'Mn')
    return re.sub(r'[^a-z0-9]+', ' ', text).strip()


def contains_phrase(text: str, phrase: str) -> bool:
    key = fold(phrase)
    return bool(key) and f' {key} ' in f' {fold(text)} '


def exact_candidates(text: str, titles: list[str]) -> list[int]:
    """Never guess a temporary ID from its number or choose between duplicate titles."""
    return [i for i, title in enumerate(titles)
            if len(fold(title).split()) >= 2 and contains_phrase(text, title)]


def explicit_date(quote: str, value: str) -> bool:
    """Only accept an explicit calendar date, not a date inferred from a range or a relative phrase."""
    try:
        wanted = datetime.date.fromisoformat(value)
    except (ValueError, TypeError):
        return False
    dates = set()
    for y, m, d in re.findall(r'(?<!\d)(\d{4})-(\d{1,2})-(\d{1,2})(?!\d)', quote or ''):
        try:
            dates.add(datetime.date(int(y), int(m), int(d)))
        except ValueError:
            pass
    for d, m, y in re.findall(r'(?<!\d)(\d{1,2})[/. -](\d{1,2})[/. -](\d{4})(?!\d)', quote or ''):
        try:
            dates.add(datetime.date(int(y), int(m), int(d)))
        except ValueError:
            pass
    return dates == {wanted}


def explicit_time(quote: str, value: str) -> bool:
    if not re.fullmatch(r'(?:[01]\d|2[0-3]):[0-5]\d', value or ''):
        return False
    hour, minute = map(int, value.split(':'))
    times = set()
    for h, m in re.findall(r'(?<!\d)(\d{1,2})\s*(?::|h|g)\s*(\d{2})(?!\d)', quote or '', re.I):
        if int(h) < 24 and int(m) < 60:
            times.add((int(h), int(m)))
    for h in re.findall(r'(?<!\d)(\d{1,2})\s*(?:h|g|giờ)\b(?!\s*\d{2}\b)', quote or '', re.I):
        if int(h) < 24:
            times.add((int(h), 0))
    return times == {(hour, minute)}


def needs_second_look(text: str) -> bool:
    """A high-recall review trigger, not a task classifier."""
    normalized = fold(text)
    return bool(
        re.search(r'\b(?:deadline|thoi han|han hoan thanh|han ban giao|tien do|trang thai|vuong mac|phu trach|'
                  r'nguoi chiu trach nhiem|noi dung cong viec|to do list|todo list|doi han|doi nguoi|mo lai|'
                  r'da hoan thanh|da khac phuc|chua bat dau|bi chan|de nghi|giao viec)\b', normalized)
        or re.search(r'\d{1,3}\s*%', text or '')
        or len(re.findall(r'(?m)^\s*(?:[-*•]|\d+[.)])\s+\S', text or '')) >= 2
        or len(re.findall(r'(?m)^\s*\|.+\|\s*$', text or '')) >= 2
    )


def conflicting_progress(text: str, progress) -> bool:
    """Detect explicit contradictions on the same line; do not infer status from percentage alone."""
    if progress not in (0, 100) and not isinstance(progress, int):
        return False
    for line in (text or '').splitlines():
        if not re.search(r'(?<!\d)' + str(progress) + r'\s*%', line):
            continue
        normalized = fold(line)
        if progress == 100 and 'chua bat dau' in normalized:
            return True
        if progress < 100 and re.search(r'\b(?:trang thai(?: va tien do)? hoan thanh|da hoan thanh)\b', normalized):
            return True
    return False


def partial_self_report(text: str) -> bool:
    normalized = fold(text)
    return bool(re.search(r'\b(?:cua minh|phan viec cua em|phan viec cua toi|phan cua em|phan cua toi)\b', normalized)
                and re.search(r'\b(?:hoan thanh|da xong|xong roi)\b', normalized))
