"""SLA reports sent by email on the days somebody asked for: once, every week or every month.

Nothing is sent unless a person asked (Knight's schedule_sla_report tool). The figures are counted when the email goes
out, with the rights the person who asked has then: someone who stopped managing a channel no longer sends its report.
Recipients have an account here or an address of the company (the domain of the sending mailbox).

The loop of tracker.sla calls send_due every minute; one worker at a time sends. An address whose email failed is tried
again every 15 minutes, MAX_TRIES times; the others are not sent the report twice.
"""

import datetime as dt
import html
import logging
import time
import uuid
from typing import Optional

from sqlalchemy import JSON, BigInteger, Boolean, Column, Index, Integer, Text, select

from open_webui.internal.db import Base, get_async_db_context
from open_webui.tracker import sla, sla_report

log = logging.getLogger(__name__)

LOCK = 'tracker_sla_send'
LEASE_SECONDS = 600
RETRY_SECONDS = 15 * 60
MAX_TRIES = 4
MAX_ACTIVE = 20  # per person
MAX_TO = 20
REPEATS = ('once', 'weekly', 'monthly')
WHICH = ('previous', 'current')  # the month reported, counted from the day of sending; or a fixed YYYY-MM


class SlaSend(Base):
    __tablename__ = 'tracker_sla_send'

    id = Column(Text, primary_key=True)
    user_id = Column(Text, nullable=False)  # who asked
    config = Column(JSON, nullable=False)  # {'repeat', 'date', 'weekday', 'month_day', 'time', 'month', 'to', 'channel_ids'}
    enabled = Column(Boolean, nullable=False, default=True)  # False: done, stopped or given up
    next_at = Column(BigInteger, nullable=True)  # ns
    left = Column(JSON, nullable=True)  # the present round, begun and not over: {'to': addresses left, 'day': the day planned}
    tries = Column(Integer, nullable=False, default=0)
    last_at = Column(BigInteger, nullable=True)
    last_error = Column(Text, nullable=True)
    created_at = Column(BigInteger, nullable=False)

    __table_args__ = (Index('ix_tracker_sla_send_next', 'enabled', 'next_at'), Index('ix_tracker_sla_send_user', 'user_id'))


def next_time(config: dict, after: dt.datetime) -> Optional[dt.datetime]:
    """The next time to send, strictly after this one; None when there is none."""
    from open_webui.reports.schedule import next_run
    from open_webui.tracker.service import TZ

    if config['repeat'] == 'once':
        at = dt.datetime.fromisoformat(f'{config["date"]}T{config["time"]}').replace(tzinfo=TZ)
        return at if at > after else None
    found = next_run({'frequency': config['repeat'], 'times': [config['time']], 'weekdays': [config.get('weekday')],
                      'month_day': config.get('month_day')}, after)
    return dt.datetime.fromtimestamp(found / 1e9, TZ) if found else None


def describe(config: dict) -> str:
    from open_webui.reports.schedule import describe as described
    from open_webui.tracker.mailer import _date_vn

    if config['repeat'] == 'once':
        return f'{config["time"]} ngày {_date_vn(config["date"])}'
    return described({'frequency': config['repeat'], 'times': [config['time']], 'weekdays': [config.get('weekday')],
                      'month_day': config.get('month_day')})


def month_of(config: dict, day: dt.date) -> str:
    if config['month'] == 'current':
        return day.isoformat()[:7]
    if config['month'] == 'previous':
        return (day.replace(day=1) - dt.timedelta(days=1)).isoformat()[:7]
    return config['month']


async def refused(addresses: list[str]) -> list[str]:
    """The addresses a report may not go to: no active account here, and not of the company."""
    from open_webui.models.users import Users
    from open_webui.tracker import mailer

    sender = (await mailer.settings())['sender'].lower()
    domain = sender.rsplit('@', 1)[-1] if '@' in sender else None
    out = []
    for address in addresses:
        if domain and address.rsplit('@', 1)[-1] == domain:
            continue
        account = await Users.get_user_by_email(address)
        if account is None or account.role == 'pending':
            out.append(address)
    return out


async def checked(user, *, repeat: str, at: str, date: Optional[str] = None, weekday: Optional[int] = None,
                  month_day: Optional[int] = None, month: str = 'previous', to: Optional[list[str]] = None,
                  channel_ids: Optional[list[str]] = None, now: Optional[dt.datetime] = None) -> dict:
    """The request as it is kept; SlaError, with what is wrong, when it cannot be."""
    from open_webui.reports.schedule import _EMAIL
    from open_webui.tracker import reminders
    from open_webui.tracker.service import TZ

    if repeat not in REPEATS:
        raise sla.SlaError('Cách lặp phải là once, weekly hoặc monthly')
    if not reminders.valid_time(at):
        raise sla.SlaError('Giờ gửi phải có dạng HH:MM')
    hour, _, minute = at.partition(':')
    config = {'repeat': repeat, 'time': f'{int(hour):02d}:{minute}', 'month': month if month in WHICH else sla._month(month),
              'channel_ids': channel_ids}
    if repeat == 'once':
        day = sla._date(date)
        if day is None:
            raise sla.SlaError('Cần ngày gửi (YYYY-MM-DD)')
        config['date'] = day.isoformat()
    elif repeat == 'weekly':
        if weekday not in range(7):
            raise sla.SlaError('Cần thứ trong tuần: 0 (thứ 2) đến 6 (Chủ nhật)')
        config['weekday'] = weekday
    else:
        if month_day != -1 and month_day not in range(1, 29):
            raise sla.SlaError('Ngày trong tháng phải từ 1 đến 28, hoặc -1 cho ngày cuối tháng')
        config['month_day'] = month_day
    if repeat != 'once' and month not in WHICH:
        raise sla.SlaError('Gửi lặp lại thì tháng báo cáo phải là previous (tháng trước) hoặc current (tháng đang chạy)')
    if next_time(config, now or dt.datetime.now(TZ)) is None:
        raise sla.SlaError('Thời điểm gửi đã qua')
    addresses = list(dict.fromkeys(a.strip().lower() for a in to or [] if a and a.strip())) or [(user.email or '').lower()]
    wrong = [a for a in addresses if not _EMAIL.match(a)]
    if wrong:
        raise sla.SlaError('Địa chỉ email không hợp lệ: ' + ', '.join(wrong))
    if len(addresses) > MAX_TO:
        raise sla.SlaError(f'Tối đa {MAX_TO} người nhận')
    outside = await refused(addresses)
    if outside:
        raise sla.SlaError('Chỉ gửi được tới người có tài khoản NCS AI hoặc email công ty. Không gửi được tới: ' + ', '.join(outside))
    return {**config, 'to': addresses}


def _shown(row: SlaSend) -> dict:
    return {'id': row.id, 'lich': describe(row.config), 'thang': row.config['month'], 'den': row.config['to'],
            'channel_ids': row.config.get('channel_ids'), 'dang_bat': bool(row.enabled), 'lan_toi': row.next_at,
            'gui_luc': row.last_at, 'loi': row.last_error}


async def add(user, config: dict, now: Optional[dt.datetime] = None) -> dict:
    from open_webui.tracker.service import TZ

    at = next_time(config, now or dt.datetime.now(TZ))
    async with get_async_db_context() as db:
        rows = (await db.execute(select(SlaSend).where(SlaSend.user_id == user.id, SlaSend.enabled.is_(True)))).scalars().all()
        same = next((r for r in rows if r.config == config), None)
        if same is not None:  # asked twice
            return _shown(same)
        if len(rows) >= MAX_ACTIVE:
            raise sla.SlaError(f'Mỗi người có tối đa {MAX_ACTIVE} lịch gửi; hủy bớt lịch cũ trước')
        row = SlaSend(id=str(uuid.uuid4()), user_id=user.id, config=config, enabled=True,
                      next_at=int(at.timestamp() * 1e9), tries=0, created_at=time.time_ns())
        db.add(row)
        await db.commit()
        return _shown(row)


async def listed(user) -> list[dict]:
    """The person's requests: those to come, and those that ended with an error in the last 30 days."""
    recent = time.time_ns() - 30 * 86_400 * 10**9
    async with get_async_db_context() as db:
        rows = (await db.execute(select(SlaSend).where(SlaSend.user_id == user.id).order_by(SlaSend.next_at))).scalars().all()
    return [_shown(r) for r in rows if r.enabled or r.last_error and (r.last_at or 0) > recent]


async def cancel(user, send_id: str) -> bool:
    async with get_async_db_context() as db:
        row = await db.get(SlaSend, send_id)
        if row is None or row.user_id != user.id:
            return False
        await db.delete(row)
        await db.commit()
        return True


async def send_due(now: dt.datetime) -> int:
    """Send what is due; how many requests were handled."""
    from open_webui.reports.models import Locks

    at = int(now.timestamp() * 1e9)
    due = select(SlaSend.id).where(SlaSend.enabled.is_(True), SlaSend.next_at <= at).order_by(SlaSend.next_at)
    async with get_async_db_context() as db:
        if not (await db.execute(due.limit(1))).scalars().first():
            return 0
    held = await Locks.acquire(LOCK, LEASE_SECONDS)
    if not held:
        return 0

    async def keep() -> bool:
        return bool(await Locks.acquire(LOCK, LEASE_SECONDS, held['lease_id']))

    done = 0
    try:
        async with get_async_db_context() as db:
            ids = list((await db.execute(due)).scalars().all())  # read again: another worker may just have sent them
        for send_id in ids:
            if not await keep():
                break
            await _send(send_id, now, keep)
            done += 1
    finally:
        await Locks.release(LOCK, held['lease_id'])
    return done


async def _change(send_id: str, **fields) -> None:
    async with get_async_db_context() as db:
        row = await db.get(SlaSend, send_id)
        if row is not None:  # not cancelled meanwhile
            for key, value in fields.items():
                setattr(row, key, value)
            await db.commit()


async def _send(send_id: str, now: dt.datetime, keep) -> None:
    from open_webui.models.users import Users
    from open_webui.tracker import mailer

    async with get_async_db_context() as db:
        row = await db.get(SlaSend, send_id)
        if row is None:
            return
        config, tries = dict(row.config), row.tries
        # Tried again after midnight, it is still the report of the day it was planned for.
        begun = row.left or {'to': config['to'], 'day': dt.datetime.fromtimestamp(row.next_at / 1e9, now.tzinfo).date().isoformat()}
    left, day = list(begun['to']), begun['day']
    errors = []
    try:
        user = await Users.get_user_by_id(row.user_id)
        if user is None or user.role == 'pending':
            await _change(send_id, enabled=False, last_at=time.time_ns(), last_error='Người đặt lịch không còn tài khoản')
            return
        data = await sla_report.figures(user, month_of(config, dt.date.fromisoformat(day)), channel_ids=config.get('channel_ids'))
        attached = [(sla_report.file_name(data), await sla_report.workbook(data), sla_report.XLSX)]
        body = email_html(data, user.name or user.email)
        outside = await refused(left)
        for address in list(left):
            if address in outside:
                errors.append(f'{address}: không còn được phép nhận')
                continue
            if not await keep():
                return  # another worker goes on with the addresses left
            try:
                if await mailer.send(address, subject(data), body, attachments=attached):
                    raise mailer.MailError('máy chủ thư từ chối địa chỉ nhận')
            except Exception as error:
                errors.append(f'{address}: {str(error)[:200] or type(error).__name__}')
                continue
            left.remove(address)
            await _change(send_id, left={'to': list(left), 'day': day})
    except Exception as error:
        log.exception('SLA report %s could not be made', send_id)
        errors.append(f'Không lập được báo cáo: {str(error)[:200] or type(error).__name__}')
    told = '; '.join(errors)[:1000] or None
    if errors and tries + 1 < MAX_TRIES:
        await _change(send_id, tries=tries + 1, last_error=told, left={'to': left, 'day': day}, next_at=int((now.timestamp() + RETRY_SECONDS) * 1e9))
        return
    following = next_time(config, now) if config['repeat'] != 'once' else None
    await _change(send_id, tries=0, left=None, last_at=time.time_ns(), last_error=told, enabled=following is not None,
                  next_at=int(following.timestamp() * 1e9) if following else None)
    log.info('SLA report %s: %s', send_id, told or 'sent')


def subject(data: dict) -> str:
    return f'[NCS AI] Báo cáo SLA tháng {sla_report.month_label(data["thang"])}'


def email_html(data: dict, asked_by: str) -> str:
    esc, total = html.escape, data['tong']
    rate = '–' if total['ty_le_dat'] is None else f'{total["ty_le_dat"] * 100:.1f}%'.replace('.', ',')
    cells = ''.join(
        f'<td style="padding:10px;border:1px solid #eaecf0;text-align:center"><div style="font-size:20px;font-weight:700">{value}</div>'
        f'<div style="font-size:12px;color:#475467">{label}</div></td>'
        for label, value in (('Việc tính SLA', total['tinh_sla']), ('Đạt', total['dat']), ('Không đạt', total['khong_dat']),
                             ('Miễn trừ', total['mien_tru']), ('Tỷ lệ đạt', rate)))
    missed = [p for p in data['nguoi'] if p['khong_dat']][:10]
    people = ('<p style="font-size:14px;margin:16px 0 4px 0"><b>Nhiều việc không đạt nhất</b></p><ul style="font-size:14px;margin:0;padding-left:20px">'
              + ''.join(f'<li>{esc(p["nguoi"])}: {p["khong_dat"]} việc</li>' for p in missed) + '</ul>') if missed else ''
    part = '' if data['du_thang'] else f' Số liệu tính đến {sla_report._vn(data["den_ngay"])}, tháng chưa kết thúc.'
    return f'''<!doctype html><html lang="vi"><head><meta charset="utf-8"></head><body style="font-family:'Segoe UI',Arial,sans-serif;color:#101828">
<h2 style="font-size:18px">Báo cáo SLA tháng {sla_report.month_label(data["thang"])}</h2>
<p style="font-size:14px">Phạm vi: {esc(sla_report.scope_text(data))}.{part} Chi tiết trong tệp Excel đính kèm.</p>
<table role="presentation" cellspacing="0" style="border-collapse:collapse"><tr>{cells}</tr></table>{people}
<p style="font-size:12px;color:#667085">Gửi theo yêu cầu của {esc(asked_by)}. Số liệu do hệ thống tự cộng, không do AI ước tính.</p>
</body></html>'''
