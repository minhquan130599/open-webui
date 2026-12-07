"""Conservative date resolution anchored to the message day, not worker time."""
import datetime as dt
import re
from dataclasses import dataclass
from open_webui.tracker.evidence import fold


@dataclass(frozen=True)
class Temporal:
    date: str | None = None
    kind: str = 'unknown'
    raw: str = ''


def resolve_date(text, day):
    from open_webui.tracker.schema import due_date
    try:
        base = dt.date.fromisoformat(day)
    except (ValueError, TypeError):
        return Temporal(raw=text)
    key = fold(text)
    if re.search(r'\b(?:sau khi|ke tu khi|cho den khi)\b', key):
        return Temporal(kind='event_relative', raw=text)
    dates = set()
    for value in re.findall(r'(?<!\d)(?:\d{4}-\d{1,2}-\d{1,2}|\d{1,2}[/.-]\d{1,2}(?:[/.-]\d{4})?)(?!\d)', text):
        value = due_date(value, day)
        if value:
            dates.add(value)
    for d,m,y in re.findall(r'\b(?:ngay )?(\d{1,2}) thang (\d{1,2})(?: nam (\d{4}))?\b',key):
        val = due_date(f'{d}/{m}' + (f'/{y}' if y else ''), day)
        if val:
            dates.add(val)
    if len(dates) == 1:
        return Temporal(dates.pop(), 'absolute', text)
    if dates:
        return Temporal(kind='conflict', raw=text)
    # "mai" is also a person's name; only resolve clear time constructions.
    if re.search(r'\b(?:ngay kia|ngay mot)\b',key):
        return Temporal((base+dt.timedelta(days=2)).isoformat(), 'relative', text)
    if re.search(r'\b(?:ngay mai|sang mai|chieu mai|toi mai|mai gui|mai nop|mai xong)\b',key):
        return Temporal((base+dt.timedelta(days=1)).isoformat(), 'relative', text)
    week = re.search(r'\bthu ([2-7]) tuan (nay|sau|toi)\b',key)
    if week:
        start = base-dt.timedelta(days=base.weekday())
        return Temporal((start+dt.timedelta(days=int(week[1])-2+(0 if week[2]=='nay' else 7))).isoformat(),'relative',text)
    return Temporal(kind='range' if re.search(r'\b(?:tuan sau|cuoi thang|dau tuan|giua thang)\b',key) else 'unknown',raw=text)
