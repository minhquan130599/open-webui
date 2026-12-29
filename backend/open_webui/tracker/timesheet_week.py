"""The hours each person owes the timesheet every week, and the weekly email to those who are short.

A week asks for `hours` (40), a fifth of it on each of Monday to Friday. A holiday (`remind.holidays`) and the days
before the person's account existed ask for nothing.
The week's total decides: 10 hours on one day make up for 6 on another. The email of somebody short lists the days with
less time than asked for.

Its own switch and hour, apart from the due-date reminders; the sending mailbox is shared (tracker.mailer) and people who
turned reminder emails off are left alone. System admins are not asked for time.
"""

import datetime as dt
import html
import logging
import time
from typing import Optional

log = logging.getLogger(__name__)

ENABLE_KEY = 'tracker.timesheet_week.enable'
HOURS_KEY = 'tracker.timesheet_week.hours'
WHEN_KEY = 'tracker.timesheet_week.when'  # 'fri': Friday, for that week; 'mon': Monday, for the week before
TIME_KEY = 'tracker.timesheet_week.time'
CHANNELS_KEY = 'tracker.timesheet_week.channels'  # people of these projects; empty: every project
DONE_KEY = 'tracker.timesheet_week.done'  # {monday: [people dealt with] or True when the week is over with}
RETRY_KEY = 'tracker.timesheet_week.retry_at'
WHEN = {'fri': 4, 'mon': 7}  # days after the week's Monday
DEFAULT_HOURS, DEFAULT_TIME = 40, '16:00'
RETRY_SECONDS = 15 * 60
LOCK, LEASE_SECONDS = 'tracker_timesheet_week', 600
WEEKS_BACK = 4  # a send day that is a holiday moves on, at most over a long holiday
DAY_NAMES = ('Thứ Hai', 'Thứ Ba', 'Thứ Tư', 'Thứ Năm', 'Thứ Sáu', 'Thứ Bảy', 'Chủ nhật')


class WeekError(ValueError):
    """Shown to the person."""


# ---- Settings ----


async def get_settings() -> dict:
    from open_webui.models.config import Config
    from open_webui.tracker import reminders

    values = await Config.get_many(ENABLE_KEY, HOURS_KEY, WHEN_KEY, TIME_KEY, CHANNELS_KEY)
    hours, at, only = values.get(HOURS_KEY), str(values.get(TIME_KEY) or ''), values.get(CHANNELS_KEY)
    hour, _, minute = (at if reminders.valid_time(at) else DEFAULT_TIME).partition(':')
    return {
        'enable': values.get(ENABLE_KEY) is True,
        'hours': hours if isinstance(hours, (int, float)) and 0 < hours <= 100 else DEFAULT_HOURS,
        'when': values.get(WHEN_KEY) if values.get(WHEN_KEY) in WHEN else 'fri',
        'time': f'{int(hour):02d}:{minute}',
        'channels': [c for c in only if isinstance(c, str)] if isinstance(only, list) else [],
    }


async def save_settings(enable: bool, hours: float, when: str, at: str, channels: list[str]) -> dict:
    from open_webui.models.channels import Channels
    from open_webui.models.config import Config
    from open_webui.tracker import mywork, reminders

    if not 0 < hours <= 100:
        raise WeekError('Số giờ mỗi tuần phải từ 1 đến 100')
    if when not in WHEN:
        raise WeekError('Ngày gửi không hợp lệ')
    if not reminders.valid_time(at):
        raise WeekError('Giờ gửi phải có dạng HH:MM')
    known = {c.id for c in mywork.project_channels(await Channels.get_channels())}
    kept = [c for c in dict.fromkeys(channels) if c in known]
    if channels and not kept:
        raise WeekError('Các kênh đã chọn không còn')  # an empty list would mean every project
    await Config.upsert({ENABLE_KEY: enable, HOURS_KEY: hours, WHEN_KEY: when, TIME_KEY: at, CHANNELS_KEY: kept})
    return await get_settings()


# ---- A week ----


def monday_of(day: dt.date) -> dt.date:
    return day - dt.timedelta(days=day.weekday())


def summary(monday: dt.date, today: dt.date, hours: float, minutes: dict[str, int], holidays: list[str],
            since: Optional[dt.date] = None) -> dict:
    """One person's week, in minutes: {'tuan', 'can': asked for in all, 'da': recorded, 'thieu': short up to today,
    'ngay': [{'ngay', 'can', 'da', 'le': a holiday, 'thieu'}]}. minutes: {day: recorded}."""
    from open_webui.tracker import sla

    days, asked = [], 0
    for n in range(7):
        day = monday + dt.timedelta(days=n)
        key = day.isoformat()
        works = sla.is_working_day(day, holidays)
        need = round(hours * 60 / 5) if works and not (since and day < since) else 0
        done = minutes.get(key, 0)
        if day <= today:
            asked += need
        days.append({'ngay': key, 'can': need, 'da': done, 'le': n < 5 and not works, 'thieu': max(0, need - done) if day <= today else 0})
    total = sum(d['da'] for d in days)
    short = max(0, asked - total)
    if not short:
        for d in days:
            d['thieu'] = 0
    return {'tuan': monday.isoformat(), 'can': sum(d['can'] for d in days), 'da': total, 'thieu': short, 'ngay': days}


def _since(user) -> Optional[dt.date]:
    from open_webui.tracker.service import TZ

    return dt.datetime.fromtimestamp(user.created_at, TZ).date() if user.created_at else None


async def _weeks(users: list, monday: dt.date, today: dt.date, hours: float) -> dict[str, dict]:
    """{person: summary}"""
    from open_webui.tracker import sla, timesheet

    start, end = monday.isoformat(), (monday + dt.timedelta(days=6)).isoformat()
    only = users[0].id if len(users) == 1 else None
    minutes: dict[str, dict[str, int]] = {}
    for line in await timesheet.listed(start, end, user_id=only):
        mine = minutes.setdefault(line['user_id'], {})
        mine[line['ngay']] = mine.get(line['ngay'], 0) + line['phut']
    holidays = await sla._holidays()
    return {u.id: summary(monday, today, hours, minutes.get(u.id, {}), holidays, _since(u)) for u in users}


async def week_of(user, monday: str, channel_ids: list[str]) -> Optional[dict]:
    """The viewer's own week for the timesheet page; None when no time is asked of them. channel_ids: their projects."""
    from open_webui.tracker import mywork

    settings = await get_settings()
    chosen = set(settings['channels'])
    if not settings['enable'] or user.role == 'admin' or not (chosen & set(channel_ids) if chosen else channel_ids):
        return None
    first = monday_of(dt.date.fromisoformat(monday))
    return (await _weeks([user], first, dt.date.fromisoformat(mywork.today()), settings['hours']))[user.id]


async def people(settings: dict) -> list:
    """The accounts time is asked of: everyone in the chosen projects but the system admins."""
    from open_webui.models.channels import Channels
    from open_webui.models.users import Users
    from open_webui.tracker import mywork, team

    ids: set[str] = set()
    for channel in mywork.project_channels(await Channels.get_channels()):
        if not channel.archived_at and (not settings['channels'] or channel.id in settings['channels']):
            ids |= set(await team.workers(channel))
    users = await Users.get_users_by_user_ids(list(ids)) if ids else []
    return sorted((u for u in users if u.role not in ('admin', *team.LEFT_ROLES)), key=lambda u: (u.name or '').lower())


async def preview() -> dict:
    """Who would be emailed about the week the next email is about, as things stand now. Sends nothing."""
    from open_webui.tracker import mywork

    settings, today = await get_settings(), dt.date.fromisoformat(mywork.today())
    monday = monday_of(today)
    if settings['when'] == 'mon' and today.weekday() == 0:
        monday -= dt.timedelta(days=7)
    users = await people(settings)
    weeks = await _weeks(users, monday, today, settings['hours']) if users else {}
    return {'tuan': monday.isoformat(), 'so_nguoi': len(users),
            'thieu': [{'user_id': u.id, 'ten': u.name, 'email': u.email, 'tat_email': _opted_out(u), **weeks[u.id]}
                      for u in users if weeks[u.id]['thieu']]}


# ---- The weekly run ----


def _opted_out(user) -> bool:
    from open_webui.tracker.mailer import USER_OPT_OUT

    settings = user.settings.model_dump() if hasattr(user.settings, 'model_dump') else user.settings
    return ((settings or {}).get('ui') or {}).get(USER_OPT_OUT) is False


def send_day(monday: dt.date, when: str, holidays: list[str]) -> dt.date:
    """The day the email about this week goes out: the next working day when the set one is a holiday."""
    from open_webui.tracker import sla

    day = monday + dt.timedelta(days=WHEN[when])
    while not sla.is_working_day(day, holidays):
        day += dt.timedelta(days=1)
    return day


async def _base() -> str:
    import os

    from open_webui.models.config import Config

    return ((await Config.get('webui.url')) or os.getenv('OPEN_WEBUI_PUBLIC_URL', '') or '').rstrip('/')


async def _run(monday: dt.date, today: dt.date, settings: dict, keep) -> dict:
    from open_webui.models.config import Config
    from open_webui.monitoring import recorder as perf
    from open_webui.tracker import mailer

    result = {'sent': 0, 'failed': 0, 'skipped': 0, 'full': 0}
    done = dict((await Config.get_many(DONE_KEY)).get(DONE_KEY) or {})
    week = monday.isoformat()
    if done.get(week) is True:
        return result
    dealt = list(done.get(week) or [])
    users = [u for u in await people(settings) if u.id not in dealt]
    weeks, base = await _weeks(users, monday, today, settings['hours']) if users else {}, await _base()

    async def save(value):
        kept = {k: v for k, v in done.items() if k >= (monday - dt.timedelta(days=7 * WEEKS_BACK)).isoformat()}
        await Config.upsert({DONE_KEY: {**kept, week: value}})

    for user in users:
        mine = weeks[user.id]
        if not mine['thieu']:
            result['full'] += 1
            continue
        if _opted_out(user) or '@' not in (user.email or ''):
            result['skipped'] += 1
            continue
        if not await keep():
            result['failed'] += 1  # another worker took over
            return result
        started, error = time.perf_counter(), None
        try:
            if await mailer.send(user.email, subject(mine), email_html(user.name or user.email, mine, base)):
                raise mailer.MailError('Máy chủ thư từ chối địa chỉ nhận')
        except Exception as e:
            error = str(e)[:300] or type(e).__name__
            log.warning('Timesheet email to user %s failed: %s', user.id, error)
        perf.record('tracker', name='email_timesheet', user_id=user.id, duration_ms=(time.perf_counter() - started) * 1000,
                    **({'status': 'error', 'error': error} if error else {}))
        result['failed' if error else 'sent'] += 1
        if not error:
            dealt.append(user.id)
            await save(dealt)  # a restart does not send it again
    if not result['failed']:
        await save(True)
    return result


async def run_if_due(now: dt.datetime) -> Optional[dict]:
    """On the week's send day after the set hour. Emails that failed are tried again every 15 minutes, that day only."""
    from open_webui.models.config import Config
    from open_webui.reports.models import Locks
    from open_webui.tracker import sla

    settings = await get_settings()
    if not settings['enable'] or now.strftime('%H:%M') < settings['time']:
        return None
    today, holidays = now.date(), await sla._holidays()
    values = await Config.get_many(DONE_KEY, RETRY_KEY)
    if now.timestamp() < float(values.get(RETRY_KEY) or 0):
        return None
    done = values.get(DONE_KEY) or {}
    weeks = [monday_of(today) - dt.timedelta(days=7 * n) for n in range(WEEKS_BACK)]
    due = [m for m in weeks if done.get(m.isoformat()) is not True and send_day(m, settings['when'], holidays) == today]
    if not due:
        return None
    held = await Locks.acquire(LOCK, LEASE_SECONDS)
    if not held:
        return None

    async def keep():
        return bool(await Locks.acquire(LOCK, LEASE_SECONDS, held['lease_id']))

    total: dict[str, int] = {}
    try:
        for monday in due:
            for key, count in (await _run(monday, today, settings, keep)).items():
                total[key] = total.get(key, 0) + count
    finally:
        await Locks.release(LOCK, held['lease_id'])
    if total.get('failed'):
        await Config.upsert({RETRY_KEY: now.timestamp() + RETRY_SECONDS})
    log.info('Weekly timesheet emails: %s', total)
    return total


async def send_sample(user) -> None:
    """The viewer's own current week, to see what the email looks like."""
    from open_webui.tracker import mailer, mywork

    today = dt.date.fromisoformat(mywork.today())
    week = (await _weeks([user], monday_of(today), today, (await get_settings())['hours']))[user.id]
    if await mailer.send(user.email, '[Thử] ' + subject(week), email_html(user.name or user.email, week, await _base())):
        raise mailer.MailError('Máy chủ thư từ chối địa chỉ nhận')


# ---- The email ----


def duration(minutes: int) -> str:
    hours, rest = divmod(minutes, 60)
    return ' '.join([f'{hours} giờ'] * bool(hours) + [f'{rest} phút'] * bool(rest)) or '0 giờ'


def _dates(week: dict) -> str:
    first, last = week['ngay'][0]['ngay'], week['ngay'][-1]['ngay']
    return f'{first[8:]}/{first[5:7]} – {last[8:]}/{last[5:7]}/{last[:4]}'


def subject(week: dict) -> str:
    return f'[NCS AI] Timesheet tuần {_dates(week)}: còn thiếu {duration(week["thieu"])}'


def email_html(name: str, week: dict, base: str) -> str:
    esc, cell = html.escape, 'padding:9px 10px;border-top:1px solid #eaecf0;font-size:13.5px'
    rows = []
    for n, d in enumerate(week['ngay']):
        if n > 4 and not d['da']:
            continue
        note = f'Thiếu {duration(d["thieu"])}' if d['thieu'] else 'Nghỉ lễ' if d['le'] else ''
        need = f' / {duration(d["can"])}' if d['can'] else ''
        shade = ' style="background:#fef3f2"' if d['thieu'] else ''
        color = '#b42318' if d['thieu'] else '#667085'
        rows.append(
            f'<tr{shade}><td style="{cell}">{DAY_NAMES[n]}, {d["ngay"][8:]}/{d["ngay"][5:7]}</td>'
            f'<td align="right" style="{cell}">{duration(d["da"])}{need}</td>'
            f'<td align="right" style="{cell};font-weight:600;color:{color}">{note}</td></tr>')
    button = (f'<p style="margin:18px 0 4px 0"><a href="{esc(base)}/my-work?mode=timesheet&amp;week={week["tuan"]}" style="display:inline-block;'
              'background:#101828;color:#ffffff;padding:10px 18px;font-size:14px;font-weight:600;text-decoration:none">Cập nhật timesheet</a></p>'
              if base else '')
    state = (f'mới ghi <b>{duration(week["da"])}</b> trên <b>{duration(week["can"])}</b> cần có, '
             f'còn thiếu <b style="color:#b42318">{duration(week["thieu"])}</b>.' if week['thieu'] else
             f'đã ghi <b>{duration(week["da"])}</b> trên <b>{duration(week["can"])}</b> cần có, chưa thiếu ngày nào.')
    return f'''<!doctype html><html lang="vi"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1"><title>Timesheet</title></head>
<body style="margin:0;padding:0;background:#f2f4f7">
<table role="presentation" width="100%" cellpadding="0" cellspacing="0" style="background:#f2f4f7"><tr><td align="center" style="padding:24px 12px">
<table role="presentation" width="100%" cellpadding="0" cellspacing="0" style="max-width:640px;font-family:'Segoe UI',Arial,Helvetica,sans-serif;color:#101828">
<tr><td style="background:#ffffff;border:1px solid #eaecf0;padding:22px">
<div style="font-size:18px;font-weight:700;margin-bottom:6px">Chào {esc(name)},</div>
<div style="font-size:14px;color:#344054;line-height:1.5;margin-bottom:14px">Tuần {_dates(week)} bạn {state}</div>
<table role="presentation" width="100%" cellpadding="0" cellspacing="0" style="border-collapse:collapse">{''.join(rows)}</table>
{button}
</td></tr>
<tr><td style="padding:14px 6px 0 6px;font-size:12px;color:#667085;line-height:1.5">Giờ được cộng từ mọi dự án. Ngày lễ đã được trừ.</td></tr>
</table></td></tr></table></body></html>'''
