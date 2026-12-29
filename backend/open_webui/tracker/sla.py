"""SLA of overdue work: emails on working days 1, 3 and 5 after the deadline, then "Không đạt SLA".

Separate from the due-date reminders (tracker.reminders): its own switch, hour, email and log. Only the sending mailbox
(tracker.mailer settings) is shared. These emails are what a missed SLA rests on, so a person who turned reminder
emails off still gets them.

The rule: work not done when 5 working days (no Saturday, Sunday or holiday of `remind.holidays`) after its deadline are
over misses the SLA; it is recorded for each person in charge on the next working day. The record stays when the work is
done later or its deadline moves; a channel manager may exempt it, with a reason. Fewer than 3 emails sent (a failed
send, a person given the work late) does not stop the record: it is flagged for the manager.

A row belongs to the work's code (tracker.codes), one person and one deadline: a rebuild keeps it, and a deadline moved
before the SLA is missed starts again. Only deadlines from the start day on count, so old overdue work is left alone.
From that day a member's change of an overdue deadline waits for a manager (edits.edit_item, tracker.permits).
"""

import asyncio
import datetime as dt
import html
import logging
import random
import re
import time
import uuid
from typing import Optional

from sqlalchemy import JSON, BigInteger, Column, Index, Text, UniqueConstraint, or_, select

from open_webui.internal.db import Base, get_async_db_context

log = logging.getLogger(__name__)

ENABLE_KEY = 'tracker.sla.enable'
START_KEY = 'tracker.sla.start'
TIME_KEY = 'tracker.sla.time'
CHANNELS_KEY = 'tracker.sla.channels'  # the channels the SLA is for; empty: every project
LAST_RUN_KEY = 'tracker.sla.last_run'
RETRY_KEY = 'tracker.sla.retry_at'
DEFAULT_TIME = '08:30'
MAIL_DAYS = (1, 3, 5)  # working days after the deadline an email goes out
GRACE_DAYS = 5
CHECK_SECONDS = 60
RETRY_SECONDS = 15 * 60
LOCK = 'tracker_sla'
LEASE_SECONDS = 600
MAX_REASON = 500


class SlaError(ValueError):
    """Shown to the person."""


class SlaRow(Base):
    __tablename__ = 'tracker_sla'

    id = Column(Text, primary_key=True)
    channel_id = Column(Text, nullable=False)
    code_id = Column(Text, nullable=False)
    user_id = Column(Text, nullable=False)
    han = Column(Text, nullable=False)  # the deadline, YYYY-MM-DD
    han_cuoi = Column(Text, nullable=False)  # the last working day to finish it
    ten = Column(Text, nullable=False)  # the work's name when last seen
    email = Column(JSON, nullable=True)  # sent: [{'moc': 1 | 3 | 5, 'ngay', 'luc'}]
    loi = Column(JSON, nullable=True)  # the last email not sent: {'moc', 'ngay', 'ly_do'}
    vi_pham_ngay = Column(Text, nullable=True)  # the day "Không đạt SLA" was recorded
    mien_tru = Column(JSON, nullable=True)  # {'boi', 'ten', 'luc', 'ly_do'}
    lich_su = Column(JSON, nullable=True)  # exemptions given and taken back
    created_at = Column(BigInteger, nullable=False)
    updated_at = Column(BigInteger, nullable=False)

    __table_args__ = (
        UniqueConstraint('code_id', 'user_id', 'han', name='uq_tracker_sla_code_user_han'),
        Index('ix_tracker_sla_day', 'vi_pham_ngay'),
        Index('ix_tracker_sla_channel', 'channel_id'),
    )


# ---- Working days ----


def is_working_day(day: dt.date, holidays: list[str]) -> bool:
    from open_webui.remind.schedule import is_holiday

    return day.weekday() < 5 and not is_holiday(day, holidays)


def working_days_after(due: dt.date, day: dt.date, holidays: list[str]) -> int:
    """How many working days there are after the deadline, up to and including this day."""
    return sum(is_working_day(due + dt.timedelta(days=n), holidays) for n in range(1, (day - due).days + 1))


def last_day(due: dt.date, holidays: list[str]) -> dt.date:
    """The last working day the work may still be finished on."""
    day, left = due, GRACE_DAYS
    while left:
        day += dt.timedelta(days=1)
        left -= is_working_day(day, holidays)
    return day


# ---- Settings ----


def _date(value) -> Optional[dt.date]:
    try:
        return dt.date.fromisoformat(str(value or '').strip())
    except ValueError:
        return None


async def get_settings() -> dict:
    """{'enable', 'start', 'time', 'channels'}. Switched on without a start day (or with one that is not a date), it starts today, kept from then on."""
    from open_webui.models.config import Config
    from open_webui.tracker import mywork, reminders

    values = await Config.get_many(ENABLE_KEY, START_KEY, TIME_KEY, CHANNELS_KEY)
    enable = values.get(ENABLE_KEY) is True
    start = _date(values.get(START_KEY))
    if enable and start is None:
        start = dt.date.fromisoformat(mywork.today())
        await Config.upsert({START_KEY: start.isoformat()})
    at = str(values.get(TIME_KEY) or '').strip()
    hour, _, minute = (at if reminders.valid_time(at) else DEFAULT_TIME).partition(':')
    only = values.get(CHANNELS_KEY)
    return {'enable': enable, 'start': start.isoformat() if start else None, 'time': f'{int(hour):02d}:{minute}',
            'channels': [c for c in only if isinstance(c, str)] if isinstance(only, list) else []}


async def save_settings(enable: bool, start: Optional[str], at: str, channels: list[str]) -> dict:
    """From the admin settings page."""
    from open_webui.models.channels import Channels
    from open_webui.models.config import Config
    from open_webui.tracker import mywork, reminders

    if (start or '').strip() and _date(start) is None:
        raise SlaError('Ngày bắt đầu không hợp lệ (YYYY-MM-DD)')
    if not reminders.valid_time(at):
        raise SlaError('Giờ gửi phải có dạng HH:MM')
    known = {c.id for c in mywork.project_channels(await Channels.get_channels())}
    kept = [c for c in dict.fromkeys(channels) if c in known]
    if channels and not kept:
        raise SlaError('Các kênh đã chọn không còn')  # an empty list would mean every project
    await Config.upsert({ENABLE_KEY: enable, START_KEY: (start or '').strip(), TIME_KEY: at, CHANNELS_KEY: kept})
    return await get_settings()


def covered(settings: dict, channels: list) -> list:
    """The channels among these the SLA is for."""
    return [c for c in channels if not settings['channels'] or c.id in settings['channels']]


async def _holidays() -> list[str]:
    from open_webui.remind.settings import get_settings as remind_settings

    return (await remind_settings())['remind.holidays']


async def lock_start(channel_id: str) -> Optional[str]:
    """The day from which an overdue deadline of this channel is a manager's to move, None where there is no SLA."""
    settings = await get_settings()
    applies = settings['enable'] and (not settings['channels'] or channel_id in settings['channels'])
    return settings['start'] if applies else None


def due_locked(item, day: str, start: Optional[str]) -> bool:
    """Whether this item's deadline has passed and counts for the SLA."""
    return bool(start and item is not None and item.han and start <= item.han < day and item.trang_thai != 'hoan_thanh')


# ---- The daily run ----


async def _overdue(start: str, day: str, channels: list) -> list:
    from open_webui.tracker import mywork

    return [e for e in await mywork.collect(channels)
            if e.trang_thai != 'hoan_thanh' and _date(e.han) and start <= e.han < day]


async def _channel_rows(db, channel_id: str) -> list[SlaRow]:
    return list((await db.execute(select(SlaRow).where(SlaRow.channel_id == channel_id))).scalars().all())


async def run(day: dt.date, keep_lease=None) -> dict:
    """What this working day asks for: the emails of days 1, 3 and 5, and the SLA missed by work past day 5. Running it
    again the same day sends and records nothing twice. Returns {'sent', 'failed', 'skipped', 'missed'}."""
    from open_webui.models.channels import Channels
    from open_webui.models.users import Users
    from open_webui.tracker import codes, mywork

    result = {'sent': 0, 'failed': 0, 'skipped': 0, 'missed': 0}
    settings, holidays = await get_settings(), await _holidays()
    if not settings['enable'] or not is_working_day(day, holidays):
        return result
    today = day.isoformat()
    by_channel: dict[str, list] = {}
    channels = covered(settings, mywork.project_channels(await Channels.get_channels()))
    for entry in await _overdue(settings['start'], today, channels):
        if entry.owner_ids:
            by_channel.setdefault(entry.channel_id, []).append(entry)

    mails: dict[str, list[dict]] = {}
    for channel_id, entries in by_channel.items():
        try:
            await codes.ensure(channel_id)
            listed, roots = await codes.register(channel_id)
            code_of = {c['item_id']: c for c in listed if c['item_id']}
            now = time.time_ns()
            async with get_async_db_context() as db:
                rows = {(roots.get(r.code_id, r.code_id), r.user_id, r.han): r for r in await _channel_rows(db, channel_id)}
                missed, waiting = 0, []
                for entry in entries:
                    code = code_of.get(entry.id)
                    if code is None:
                        continue
                    due = dt.date.fromisoformat(entry.han)
                    passed = working_days_after(due, day, holidays)
                    if passed not in MAIL_DAYS and passed <= GRACE_DAYS:
                        continue
                    for user_id in dict.fromkeys(entry.owner_ids):
                        row = rows.get((code['id'], user_id, entry.han))
                        if row is None:
                            row = SlaRow(id=str(uuid.uuid4()), channel_id=channel_id, code_id=code['id'], user_id=user_id,
                                         han=entry.han, han_cuoi=last_day(due, holidays).isoformat(), ten=entry.ten,
                                         email=[], created_at=now, updated_at=now)
                            db.add(row)
                            rows[(code['id'], user_id, entry.han)] = row
                        if passed > GRACE_DAYS:
                            if not row.vi_pham_ngay:
                                row.vi_pham_ngay, row.ten, row.updated_at = today, entry.ten, now
                                missed += 1
                        elif not any(m.get('moc') == passed for m in row.email or []):
                            waiting.append((user_id, {'row_id': row.id, 'moc': passed, 'ma': code['ma'], 'ten': entry.ten,
                                                      'kenh': entry.channel_name, 'channel_id': channel_id, 'han': entry.han,
                                                      'han_cuoi': row.han_cuoi}))
                await db.commit()
            result['missed'] += missed
            for user_id, mail in waiting:
                mails.setdefault(user_id, []).append(mail)
        except Exception:
            log.exception('SLA: channel %s could not be looked over', channel_id)
            result['failed'] += 1

    users = {u.id: u for u in await Users.get_users_by_user_ids(list(mails))} if mails else {}
    for user_id, items in mails.items():
        if keep_lease and not await keep_lease():
            result['failed'] += 1  # another worker took over: it goes on from what is recorded
            break
        await _send(users.get(user_id), items, today, result)
    return result


async def _send(user, items: list[dict], today: str, result: dict) -> None:
    """One email with all the work of this person whose day it is; what was sent (or why not) is kept on each row."""
    from open_webui.models.config import Config
    from open_webui.monitoring import recorder as perf
    from open_webui.tracker import mailer

    error = None
    if user is None or '@' not in (user.email or ''):
        error, outcome = 'Tài khoản không có địa chỉ email', 'skipped'
    else:
        base = ((await Config.get('webui.url')) or '').rstrip('/')
        started = time.perf_counter()
        try:
            refused = await mailer.send(user.email, subject(items), email_html(user.name or user.email, items, base))
            if refused:
                raise mailer.MailError('Máy chủ thư từ chối địa chỉ nhận')
            outcome = 'sent'
        except Exception as e:
            error, outcome = str(e)[:300] or type(e).__name__, 'failed'
            log.warning('SLA email to user %s failed: %s', user.id, error)
        perf.record('tracker', name='email_sla', user_id=user.id, duration_ms=(time.perf_counter() - started) * 1000,
                    **({'status': 'error', 'error': error} if error else {}))
    result[outcome] += 1
    now = time.time_ns()
    async with get_async_db_context() as db:
        for item in items:
            row = await db.get(SlaRow, item['row_id'])
            if row is None:
                continue
            if error:
                row.loi = {'moc': item['moc'], 'ngay': today, 'ly_do': error}
            else:
                row.email = [*(row.email or []), {'moc': item['moc'], 'ngay': today, 'luc': now}]
                row.loi = None
            row.updated_at = now
        await db.commit()


async def run_locked(day: dt.date) -> Optional[dict]:
    """run(), by one worker at a time; None when another one is at it."""
    from open_webui.reports.models import Locks

    held = await Locks.acquire(LOCK, LEASE_SECONDS)
    if not held:
        return None

    async def keep():
        return bool(await Locks.acquire(LOCK, LEASE_SECONDS, held['lease_id']))

    try:
        return await run(day, keep)
    finally:
        await Locks.release(LOCK, held['lease_id'])


async def run_if_due(now: dt.datetime) -> Optional[dict]:
    """Once each working day after the set hour. Emails that failed are tried again every 15 minutes, that day only: a
    day 1, 3 or 5 that passed is not made up for on another day."""
    from open_webui.models.config import Config

    settings = await get_settings()
    if not settings['enable'] or now.strftime('%H:%M') < settings['time']:
        return None
    today = now.date().isoformat()
    values = await Config.get_many(LAST_RUN_KEY, RETRY_KEY)
    if values.get(LAST_RUN_KEY) == today or now.timestamp() < float(values.get(RETRY_KEY) or 0):
        return None
    if not is_working_day(now.date(), await _holidays()):
        return None
    result = await run_locked(now.date())
    if result is None:
        return None
    if result['failed']:
        await Config.upsert({RETRY_KEY: now.timestamp() + RETRY_SECONDS})
    else:
        await Config.upsert({LAST_RUN_KEY: today, RETRY_KEY: 0})
    log.info('SLA for %s: %s', today, result)
    return result


async def sla_loop() -> None:
    from open_webui.tracker.service import TZ

    while True:
        try:
            await asyncio.sleep(CHECK_SECONDS + random.uniform(0, 5))
            await run_if_due(dt.datetime.now(TZ))
        except asyncio.CancelledError:
            raise
        except Exception:
            log.exception('SLA run failed')
        try:
            from open_webui.tracker import sla_send

            await sla_send.send_due(dt.datetime.now(TZ))
        except asyncio.CancelledError:
            raise
        except Exception:
            log.exception('SLA reports could not be sent')
        try:
            from open_webui.tracker import timesheet_week

            await timesheet_week.run_if_due(dt.datetime.now(TZ))
        except asyncio.CancelledError:
            raise
        except Exception:
            log.exception('Weekly timesheet emails could not be sent')


# ---- The email ----


def subject(items: list[dict]) -> str:
    from open_webui.tracker.mailer import _date_vn

    first = min(i['han_cuoi'] for i in items)
    return f'[NCS AI] SLA: {len(items)} việc quá hạn, hạn chót {_date_vn(first)}'


def email_html(name: str, items: list[dict], base: str) -> str:
    from open_webui.tracker.mailer import _date_vn

    esc = html.escape
    cards = []
    for item in sorted(items, key=lambda i: (i['han_cuoi'], i['kenh'], i['ten'])):
        channel = '#' + esc(item['kenh'])
        if base:
            channel = f'<a href="{esc(base)}/channels/{esc(item["channel_id"])}" style="color:#344054">{channel}</a>'
        cards.append(
            '<tr><td style="padding:0 0 10px 0"><table role="presentation" width="100%" cellpadding="0" cellspacing="0" '
            'style="border:1px solid #eaecf0;border-left:4px solid #b42318"><tr><td style="padding:12px 14px">'
            f'<div style="font-size:12px;color:#475467">{esc(item["ma"])} &nbsp;·&nbsp; {channel}</div>'
            f'<div style="font-size:14.5px;font-weight:600;margin-top:2px">{esc(item["ten"])}</div>'
            f'<div style="font-size:12.5px;color:#475467;margin-top:4px">Hạn {_date_vn(item["han"])} &nbsp;·&nbsp; '
            f'quá hạn {item["moc"]} ngày làm việc &nbsp;·&nbsp; nhắc lần {MAIL_DAYS.index(item["moc"]) + 1}/{len(MAIL_DAYS)}</div>'
            '<div style="font-size:13px;color:#b42318;font-weight:600;margin-top:6px">Hoàn thành trước hết ngày '
            f'{_date_vn(item["han_cuoi"])}</div></td></tr></table></td></tr>')
    button = (f'<p style="margin:14px 0 4px 0"><a href="{esc(base)}/my-work" style="display:inline-block;background:#101828;'
              'color:#ffffff;padding:10px 18px;font-size:14px;font-weight:600;text-decoration:none">Mở Công việc của tôi</a></p>'
              if base else '')
    return f'''<!doctype html><html lang="vi"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1"><title>SLA</title></head>
<body style="margin:0;padding:0;background:#f2f4f7">
<table role="presentation" width="100%" cellpadding="0" cellspacing="0" style="background:#f2f4f7"><tr><td align="center" style="padding:24px 12px">
<table role="presentation" width="100%" cellpadding="0" cellspacing="0" style="max-width:640px;font-family:'Segoe UI',Arial,Helvetica,sans-serif;color:#101828">
<tr><td style="background:#ffffff;border:1px solid #eaecf0;padding:22px">
<div style="font-size:18px;font-weight:700;margin-bottom:6px">Chào {esc(name)},</div>
<div style="font-size:14px;color:#344054;line-height:1.5;margin-bottom:14px">Bạn có <b>{len(items)}</b> việc đã quá hạn. Việc chưa hoàn thành khi hết ngày ghi dưới mỗi việc sẽ được ghi nhận <b>“Không đạt SLA”</b>.</div>
<table role="presentation" width="100%" cellpadding="0" cellspacing="0">{''.join(cards)}</table>
{button}
</td></tr>
<tr><td style="padding:14px 6px 0 6px;font-size:12px;color:#667085;line-height:1.5">Đã làm xong: báo hoàn thành trong kênh dự án. Cần dời hạn, hoặc việc ghi sai người, sai hạn: báo quản lý kênh.
Email SLA gửi vào ngày làm việc thứ 1, 3 và 5 sau hạn, kể cả khi bạn đã tắt email nhắc việc.</td></tr>
</table></td></tr></table></body></html>'''


# ---- Reading and exempting ----


def _month(value: Optional[str]) -> str:
    from open_webui.tracker import mywork

    month = value or mywork.today()[:7]
    if not re.fullmatch(r'\d{4}-(0[1-9]|1[0-2])', month):
        raise SlaError('Tháng không hợp lệ (YYYY-MM)')
    return month


async def view(user, month: Optional[str] = None) -> dict:
    """The SLA missed in a month (by the day it was recorded) and, for the present month, the work being reminded of.
    Admins and the people who read all timesheets: every project; a channel manager: their channels; everyone: their own."""
    from open_webui.models.channels import Channels
    from open_webui.models.users import Users
    from open_webui.tracker import codes, mywork, timesheet
    from open_webui.tracker.models import Trackers

    month, today = _month(month), mywork.today()
    settings = await get_settings()
    sees_all = await timesheet.sees_everyone(user)
    channels = {c.id: c for c in mywork.project_channels(await Channels.get_channels())}
    managed = await mywork.managed_ids(user, list(channels.values()))
    current = month == today[:7]
    query = select(SlaRow).where(or_(SlaRow.vi_pham_ngay.like(f'{month}-%'), SlaRow.vi_pham_ngay.is_(None))
                                 if current else SlaRow.vi_pham_ngay.like(f'{month}-%'))
    if not sees_all:
        query = query.where(or_(SlaRow.user_id == user.id, SlaRow.channel_id.in_(managed)))
    async with get_async_db_context() as db:
        rows = list((await db.execute(query.order_by(SlaRow.han, SlaRow.created_at))).scalars().all())

    ids = sorted({r.channel_id for r in rows})
    work: dict[tuple, dict] = {}
    for state in await Trackers.get_states(ids) if ids else []:
        items = {i.get('id'): i for i in [*(state.archive or []), *((state.state or {}).get('hang_muc') or [])]}
        listed, roots = await codes.register(state.channel_id)
        known = {c['id']: c for c in listed}
        for code_id, root in roots.items():
            if root in known:
                work[(state.channel_id, code_id)] = {'code': known[root], 'item': items.get(known[root]['item_id']) or {}}
    users = {u.id: u for u in await Users.get_users_by_user_ids(list({r.user_id for r in rows}))} if rows else {}

    missed, watched = [], []
    for row in rows:
        found = work.get((row.channel_id, row.code_id)) or {}
        code, item = found.get('code') or {}, found.get('item') or {}
        kind = item.get('archive_kind')
        done = item.get('trang_thai') == 'hoan_thanh' or kind == 'dong'
        state = 'hoan_thanh' if done else 'da_huy' if kind in ('huy', 'xoa') else 'chua_hoan_thanh'
        sent = row.email or []
        done_on = item.get('hoan_thanh_luc') if done else None
        line = {
            'id': row.id, 'channel_id': row.channel_id,
            'kenh': channels[row.channel_id].name if row.channel_id in channels else '(kênh đã xóa)',
            'ma': code.get('ma'), 'ten': item.get('ten') or row.ten, 'user_id': row.user_id,
            'nguoi': users[row.user_id].name if row.user_id in users else '(tài khoản đã xóa)',
            'han': row.han, 'han_cuoi': row.han_cuoi, 'email': [{'moc': m['moc'], 'ngay': m['ngay']} for m in sent],
            'loi': row.loi, 'vi_pham_ngay': row.vi_pham_ngay, 'tinh_trang': state, 'hoan_thanh_luc': done_on,
            'mien_tru': row.mien_tru, 'can_exempt': row.channel_id in managed,
            # What the manager should look at before the month is closed.
            'thieu_email': len(sent) < len(MAIL_DAYS), 'xong_truoc': bool(done_on and done_on <= row.han_cuoi),
        }
        if row.vi_pham_ngay:
            missed.append(line)
        elif state == 'chua_hoan_thanh' and item.get('han') == row.han:
            owners = {*(item.get('phu_trach_ids') or []), *(item.get('phu_trach_links') or {}).values()}
            if not owners or row.user_id in owners:  # not given to somebody else since
                watched.append(line)

    people: dict[str, dict] = {}
    for line in missed:
        person = people.setdefault(line['user_id'], {'user_id': line['user_id'], 'nguoi': line['nguoi'], 'khong_dat': 0,
                                                     'mien_tru': 0, 'chua_hoan_thanh': 0})
        person['mien_tru' if line['mien_tru'] else 'khong_dat'] += 1
        if not line['mien_tru'] and line['tinh_trang'] == 'chua_hoan_thanh':
            person['chua_hoan_thanh'] += 1

    uncounted = []
    if current and settings['enable']:
        looked_at = covered(settings, [c for c in channels.values() if sees_all or c.id in managed])
        for entry in await _overdue(settings['start'], today, looked_at):
            if not entry.owner_ids:
                uncounted.append({'channel_id': entry.channel_id, 'kenh': entry.channel_name, 'ten': entry.ten, 'han': entry.han,
                                  'phu_trach': entry.phu_trach})
    return {'thang': month, 'today': today, 'enable': settings['enable'], 'start': settings['start'],
            'can_run': user.role == 'admin', 'khong_dat': missed, 'dang_nhac': watched, 'khong_tinh': uncounted,
            'theo_nguoi': sorted(people.values(), key=lambda p: (-p['khong_dat'], (p['nguoi'] or '').lower()))}


async def exempt(row_id: str, reason: Optional[str], user) -> dict:
    """A channel manager exempts one person's missed SLA with a reason, or takes the exemption back (no reason)."""
    from open_webui.models.channels import Channels
    from open_webui.tracker import team

    now, reason = time.time_ns(), (reason or '').strip()[:MAX_REASON]
    async with get_async_db_context() as db:
        row = await db.get(SlaRow, row_id, with_for_update=True)
        if row is None or not row.vi_pham_ngay:
            raise LookupError('sla')
        channel = await Channels.get_channel_by_id(row.channel_id)
        if not (user.role == 'admin' or channel and await team.can_manage(channel, user)):
            raise PermissionError('sla')
        given = {'boi': user.id, 'ten': user.name or '', 'luc': now, 'ly_do': reason}
        row.lich_su = [*(row.lich_su or []), {**given, 'mien_tru': bool(reason)}]
        row.mien_tru, row.updated_at = given if reason else None, now
        await db.commit()
        return {'id': row.id, 'mien_tru': row.mien_tru}
