"""When a reminder goes out: once, every day, chosen weekdays or one day of the month, at one or more times
(Vietnam time), optionally skipping public holidays (a list kept by the admin)."""

import datetime as dt
from typing import Optional

from open_webui.reports.schedule import TZ

FREQUENCIES = ('once', 'daily', 'weekly', 'monthly')
WEEKDAY_NAMES = ['Thứ 2', 'Thứ 3', 'Thứ 4', 'Thứ 5', 'Thứ 6', 'Thứ 7', 'Chủ nhật']
WEEKDAY_SHORT = ['T2', 'T3', 'T4', 'T5', 'T6', 'T7', 'CN']
MAX_TIMES = 3


def _time(value) -> str:
    """'HH:MM' (24 hours) or ValueError."""
    text = str(value or '').strip()
    hour, sep, minute = text.partition(':')
    if not sep or not hour.isdigit() or not minute.isdigit() or len(minute) != 2:
        raise ValueError(f'Giờ không đúng: {text or "(trống)"} (dạng 08:30)')
    h, m = int(hour), int(minute)
    if not (0 <= h <= 23 and 0 <= m <= 59):
        raise ValueError(f'Giờ không đúng: {text}')
    return f'{h:02d}:{m:02d}'


def _date(value) -> str:
    try:
        return dt.date.fromisoformat(str(value or '').strip()).isoformat()
    except ValueError:
        raise ValueError('Ngày nhắc không đúng (dạng 2026-12-31)')


def normalize_timing(raw: dict) -> dict:
    frequency = raw.get('frequency') or 'weekly'
    if frequency not in FREQUENCIES:
        raise ValueError('Tần suất không đúng')
    times = []
    for value in raw.get('times') or []:
        value = _time(value)
        if value not in times:
            times.append(value)
    if not times:
        raise ValueError('Chọn ít nhất một giờ nhắc')
    if len(times) > MAX_TIMES:
        raise ValueError(f'Tối đa {MAX_TIMES} giờ nhắc mỗi ngày')
    weekdays = sorted({int(d) for d in raw.get('weekdays') or [] if str(d).lstrip('-').isdigit() and 0 <= int(d) <= 6})
    if frequency == 'weekly' and not weekdays:
        raise ValueError('Chọn ít nhất một ngày trong tuần')
    month_day = int(raw.get('month_day') or 1)
    if frequency == 'monthly' and not (month_day == -1 or 1 <= month_day <= 28):
        raise ValueError('Ngày trong tháng: 1-28 hoặc ngày cuối tháng')
    date = _date(raw.get('date')) if frequency == 'once' else ''
    return {
        'frequency': frequency,
        'date': date,
        'weekdays': weekdays if frequency == 'weekly' else [],
        'month_day': month_day if frequency == 'monthly' else 1,
        'times': sorted(times),
        'skip_holidays': bool(raw.get('skip_holidays', True)),
    }


def is_holiday(day: dt.date, holidays: list[str]) -> bool:
    """Entries 'MM-DD' repeat every year; 'YYYY-MM-DD' is one day (lunar holidays are entered each year)."""
    return day.isoformat() in holidays or day.strftime('%m-%d') in holidays


def _last_day(year: int, month: int) -> int:
    return ((dt.date(year + (month == 12), month % 12 + 1, 1)) - dt.timedelta(days=1)).day


def _day_matches(timing: dict, day: dt.date, holidays: list[str]) -> bool:
    if timing.get('skip_holidays') and is_holiday(day, holidays):
        return False
    frequency = timing['frequency']
    if frequency == 'once':
        return day.isoformat() == timing['date']
    if frequency == 'daily':
        return True
    if frequency == 'weekly':
        return day.weekday() in timing['weekdays']
    target = timing['month_day']
    return day.day == (_last_day(day.year, day.month) if target == -1 else target)


def next_run(timing: dict, holidays: Optional[list[str]] = None, after: Optional[dt.datetime] = None) -> Optional[int]:
    """The next send time (ns) strictly after `after` (default now), Vietnam time; None when there is none (a
    one-time reminder already past)."""
    after = (after or dt.datetime.now(TZ)).astimezone(TZ)
    holidays = holidays or []
    for offset in range(0, 800):
        day = after.date() + dt.timedelta(days=offset)
        if not _day_matches(timing, day, holidays):
            continue
        for value in timing['times']:
            hour, minute = (int(x) for x in value.split(':'))
            moment = dt.datetime.combine(day, dt.time(hour, minute), tzinfo=TZ)
            if moment > after:
                return int(moment.timestamp() * 1_000_000_000)
        if timing['frequency'] == 'once':
            return None
    return None


def describe(timing: dict) -> str:
    """'Thứ 6 · 15:00', 'Hằng ngày · 08:00', 'Ngày cuối tháng · 10:00', 'Một lần 28/11 · 15:00'."""
    times = ', '.join(timing.get('times') or [])
    frequency = timing.get('frequency')
    if frequency == 'once':
        date = timing.get('date') or ''
        shown = f'{date[8:10]}/{date[5:7]}/{date[:4]}' if len(date) == 10 else date
        return f'Một lần {shown} · {times}'
    if frequency == 'daily':
        return f'Hằng ngày · {times}'
    if frequency == 'weekly':
        days = timing.get('weekdays') or []
        return f'{", ".join(WEEKDAY_NAMES[d] if len(days) == 1 else WEEKDAY_SHORT[d] for d in days)} · {times}'
    day = 'Ngày cuối tháng' if timing.get('month_day') == -1 else f'Ngày {timing.get("month_day")} hằng tháng'
    return f'{day} · {times}'
