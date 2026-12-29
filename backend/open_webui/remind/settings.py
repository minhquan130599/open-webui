"""Admin settings of scheduled reminders (config table): on/off, who may create them, the ways they go out,
limits, and the public holidays reminders can skip."""

from typing import Any

from open_webui.models.config import Config

WHO = ('managers', 'members', 'admins')

# Public holidays of Vietnam: the fixed dates, every year, then the days of one year (lunar holidays, days given in
# place of a weekend, the second day of 2/9). 2027: the Ministry of Home Affairs' notice 11483/TB-BNV for Tết and 2/9.
# The next years' dates are added here or on the settings page ('YYYY-MM-DD').
DEFAULT_HOLIDAYS = [
    '01-01', '04-30', '05-01', '07-27', '09-02', '11-24',
    '2027-02-04', '2027-02-05', '2027-02-08', '2027-02-09', '2027-02-10',  # Tết (mùng 1 is Saturday 6/2)
    '2027-04-16',  # Giỗ Tổ
    '2027-05-03',  # for Saturday 1/5
    '2027-09-03',
]

SETTINGS: list[tuple[str, str, Any]] = [
    ('remind.enable', 'bool', True),
    # managers: channel owners and managers remind the members of their channels; members: any member of a channel
    # reminds that channel; admins: only admins. Admins can always remind anybody.
    ('remind.who', 'choice', 'managers'),
    ('remind.email', 'bool', True),
    ('remind.telegram', 'bool', True),
    ('remind.max_schedules', 'int:1-100', 10),
    ('remind.max_recipients', 'int:1-1000', 50),
    ('remind.max_sends_per_day', 'int:1-24', 3),
    ('remind.holidays', 'list', DEFAULT_HOLIDAYS),
]
BY_KEY = {key: (kind, default) for key, kind, default in SETTINGS}


def _holiday(value: str) -> str:
    import datetime as dt

    text = str(value).strip()
    try:
        if len(text) == 5:
            dt.date.fromisoformat(f'2024-{text}')  # a leap year: 02-29 is a valid entry
            return text
        return dt.date.fromisoformat(text).isoformat()
    except ValueError:
        raise ValueError(f'Ngày nghỉ không đúng: {text} (dạng 04-30 hằng năm, hoặc 2027-02-06)')


def _coerce(key: str, value):
    kind, default = BY_KEY[key]
    if value is None:
        return default
    if kind == 'bool':
        return value if isinstance(value, bool) else str(value).lower() in ('1', 'true', 'on', 'yes')
    if kind == 'choice':
        if value not in WHO:
            raise ValueError(f'{key}: phải là một trong {", ".join(WHO)}')
        return value
    if kind.startswith('int:'):
        low, high = (int(x) for x in kind[4:].split('-'))
        try:
            number = int(value)
        except (TypeError, ValueError):
            raise ValueError(f'{key}: phải là số nguyên')
        if not low <= number <= high:
            raise ValueError(f'{key}: phải trong khoảng {low}–{high}')
        return number
    if isinstance(value, str):
        value = value.replace('\n', ',').split(',')
    out = []
    for item in value or []:
        if str(item).strip():
            entry = _holiday(item)
            if entry not in out:
                out.append(entry)
    return sorted(out)


async def get_settings() -> dict:
    stored = await Config.get_many(*BY_KEY)
    values = {}
    for key, (kind, default) in BY_KEY.items():
        try:
            values[key] = _coerce(key, stored.get(key)) if stored.get(key) is not None else default
        except ValueError:
            values[key] = default
    return values


async def save_settings(changes: dict) -> dict:
    unknown = [k for k in changes if k not in BY_KEY]
    if unknown:
        raise ValueError('Không có cài đặt: ' + ', '.join(unknown))
    updates = {key: _coerce(key, value) for key, value in changes.items()}
    if updates:
        await Config.upsert(updates)
    return await get_settings()
