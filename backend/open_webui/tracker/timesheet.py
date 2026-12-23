"""Minutes people spent, one line per person, day and piece of work. A line points to the work's code
(tracker.codes), never to the item, so reading a channel again from its first message leaves every line as it is.

Recording time changes nothing in the progress, and the progress never makes up time: the two only share the code.
A member records and corrects their own lines; a channel manager (owner, managers, admins) anyone's. A change keeps
the values before it (lich_su) and a deleted line stays in the table (deleted_at), since the lines are what a monthly
report counts."""

import datetime as dt
import time
import uuid
from typing import Optional

from sqlalchemy import JSON, BigInteger, Column, Index, Integer, Text, func, select

from open_webui.internal.db import Base, get_async_db_context

DAY_MINUTES = 24 * 60
MAX_NOTE = 500


class TimesheetError(ValueError):
    """A line that cannot be kept; the message is shown to the person."""


class TimesheetEntry(Base):
    __tablename__ = 'tracker_timesheet'

    id = Column(Text, primary_key=True)
    channel_id = Column(Text, nullable=False)
    code_id = Column(Text, nullable=False)
    user_id = Column(Text, nullable=False)
    ngay = Column(Text, nullable=False)  # YYYY-MM-DD
    phut = Column(Integer, nullable=False)
    ghi_chu = Column(Text, nullable=True)
    nguoi_nhap = Column(Text, nullable=False)
    lich_su = Column(JSON, nullable=True)
    deleted_at = Column(BigInteger, nullable=True)
    created_at = Column(BigInteger, nullable=False)
    updated_at = Column(BigInteger, nullable=False)

    __table_args__ = (
        Index('ix_tracker_timesheet_channel_day', 'channel_id', 'ngay'),
        Index('ix_tracker_timesheet_user_day', 'user_id', 'ngay'),
        Index('ix_tracker_timesheet_code', 'code_id'),
    )


def _dump(row: TimesheetEntry) -> dict:
    return {'id': row.id, 'channel_id': row.channel_id, 'code_id': row.code_id, 'user_id': row.user_id, 'ngay': row.ngay,
            'phut': row.phut, 'ghi_chu': row.ghi_chu or '', 'nguoi_nhap': row.nguoi_nhap,
            'da_sua': bool(row.lich_su), 'created_at': row.created_at, 'updated_at': row.updated_at}


def check_day(value) -> str:
    from open_webui.tracker.edits import today

    try:
        day = dt.date.fromisoformat(str(value or '')).isoformat()
    except ValueError:
        raise TimesheetError('Ngày không hợp lệ (YYYY-MM-DD)')
    if day > today():
        raise TimesheetError('Không ghi giờ cho ngày chưa tới')
    return day


def check_minutes(value) -> int:
    if isinstance(value, bool) or not isinstance(value, int) or not 1 <= value <= DAY_MINUTES:
        raise TimesheetError('Thời gian phải là số phút từ 1 đến 1440')
    return value


async def _check_total(db, user_id: str, day: str, minutes: int, but: Optional[str] = None) -> None:
    query = select(func.coalesce(func.sum(TimesheetEntry.phut), 0)).where(
        TimesheetEntry.user_id == user_id, TimesheetEntry.ngay == day, TimesheetEntry.deleted_at.is_(None))
    if but:
        query = query.where(TimesheetEntry.id != but)
    used = (await db.execute(query)).scalar() or 0
    if used + minutes > DAY_MINUTES:
        raise TimesheetError(f'Ngày {day[8:]}/{day[5:7]} đã ghi {used} phút ở các dự án, thêm {minutes} phút sẽ quá 24 giờ')


async def add(channel_id: str, code_id: str, user_id: str, day: str, minutes: int, note: Optional[str], *, by: str) -> dict:
    day, minutes, now = check_day(day), check_minutes(minutes), time.time_ns()
    async with get_async_db_context() as db:
        await _check_total(db, user_id, day, minutes)
        row = TimesheetEntry(id=str(uuid.uuid4()), channel_id=channel_id, code_id=code_id, user_id=user_id, ngay=day,
                             phut=minutes, ghi_chu=(note or '').strip()[:MAX_NOTE] or None, nguoi_nhap=by,
                             created_at=now, updated_at=now)
        db.add(row)
        await db.commit()
        return _dump(row)


async def get(entry_id: str) -> Optional[dict]:
    async with get_async_db_context() as db:
        row = await db.get(TimesheetEntry, entry_id)
        return _dump(row) if row and not row.deleted_at else None


async def change(entry_id: str, fields: dict, *, by: str) -> Optional[dict]:
    """fields: any of code_id, ngay, phut, ghi_chu, already allowed for this person."""
    now = time.time_ns()
    async with get_async_db_context() as db:
        row = await db.get(TimesheetEntry, entry_id, with_for_update=True)
        if row is None or row.deleted_at:
            return None
        before = {k: getattr(row, k) for k in ('code_id', 'ngay', 'phut', 'ghi_chu')}
        after = dict(before)
        if 'ngay' in fields:
            after['ngay'] = check_day(fields['ngay'])
        if 'phut' in fields:
            after['phut'] = check_minutes(fields['phut'])
        if 'ghi_chu' in fields:
            after['ghi_chu'] = (fields['ghi_chu'] or '').strip()[:MAX_NOTE] or None
        if fields.get('code_id'):
            after['code_id'] = fields['code_id']
        if after != before:
            await _check_total(db, row.user_id, after['ngay'], after['phut'], but=row.id)
            for key, value in after.items():
                setattr(row, key, value)
            row.lich_su = [*(row.lich_su or []), {**before, 'boi': by, 'luc': now}]
            row.updated_at = now
            await db.commit()
        return _dump(row)


async def remove(entry_id: str, *, by: str) -> bool:
    now = time.time_ns()
    async with get_async_db_context() as db:
        row = await db.get(TimesheetEntry, entry_id, with_for_update=True)
        if row is None or row.deleted_at:
            return False
        row.lich_su = [*(row.lich_su or []), {'xoa': True, 'boi': by, 'luc': now}]
        row.deleted_at = row.updated_at = now
        await db.commit()
        return True


async def listed(start: str, end: str, *, channel_id: Optional[str] = None, user_id: Optional[str] = None) -> list[dict]:
    query = select(TimesheetEntry).where(TimesheetEntry.deleted_at.is_(None), TimesheetEntry.ngay >= start,
                                         TimesheetEntry.ngay <= end)
    if channel_id:
        query = query.where(TimesheetEntry.channel_id == channel_id)
    if user_id:
        query = query.where(TimesheetEntry.user_id == user_id)
    async with get_async_db_context() as db:
        rows = (await db.execute(query.order_by(TimesheetEntry.ngay, TimesheetEntry.created_at))).scalars().all()
        return [_dump(r) for r in rows]


async def sees_everyone(user) -> bool:
    """Whether this person reads everyone's time in every project, in its channel or not: system admins, and the
    groups given the "timesheets of all projects" permission (whoever does the monthly timekeeping). Reading only:
    changing somebody's lines stays with the project's managers."""
    if user.role == 'admin':
        return True
    from open_webui.models.config import Config
    from open_webui.utils.access_control import has_permission

    return await has_permission(user.id, 'features.timesheet_all', await Config.get('user.permissions'))


async def minutes_by_code(channel_id: str) -> dict[str, int]:
    async with get_async_db_context() as db:
        rows = await db.execute(select(TimesheetEntry.code_id, func.sum(TimesheetEntry.phut)).where(
            TimesheetEntry.channel_id == channel_id, TimesheetEntry.deleted_at.is_(None)).group_by(TimesheetEntry.code_id))
        return {code: int(total or 0) for code, total in rows.all()}
