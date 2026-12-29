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
    nguon = Column(JSON, nullable=True)  # read from a file (put_lines): {msg, file_id, tep, luc, code_id, ngay, phut, ghi_chu}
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
            'da_sua': bool(row.lich_su), 'tep': (row.nguon or {}).get('tep'), 'created_at': row.created_at, 'updated_at': row.updated_at}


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


SOURCE = ('msg', 'file_id', 'tep', 'luc')
SOURCES_KEPT = 10


def _sources_of(told: dict) -> list[dict]:
    """The messages and files a line was read from, the one shown last."""
    return [*(told.get('cung') or []), {k: told.get(k) for k in SOURCE}] if told and told.get('msg') else []


def _without(told: dict, gone) -> Optional[dict]:
    """The line's source without those gone(source) says are; None when none is left."""
    left = [s for s in _sources_of(told) if not gone(s)]
    return {**told, **left[-1], 'cung': left[:-1]} if left else None


async def put_lines(channel_id: str, user_id: str, lines: list[dict], roots: dict[str, str], *, by: str, source: dict,
                    lost: frozenset = frozenset(), again: frozenset = frozenset()) -> dict:
    """Record one person's lines of a file (tracker.timelog): [{code_id, ngay, phut, ghi_chu}]; source: {msg, file_id,
    tep, luc: when it was sent}. roots: {code: the code it leads to}. lost: codes whose work was not found again.
    again: other messages with the very same words, sent the same day.

    A line there already is not recorded again: the same person, day, work and minutes, recorded by hand or read from a
    file (as that file gave it, whatever was changed by hand since). The same note with other minutes is the line
    corrected: a newer file changes it, unless people changed it. A line deleted by hand stays deleted until a file sent
    after that has it. A line of this very file, or of a work not found again after a rebuild, that is now read on
    another work is moved there instead of being recorded again. Returns {'ghi', 'sua', 'co_roi', 'lech', 'phut': minutes added, 'loi': [why not]}."""
    from open_webui.tracker.schema import normalize_key

    now, sent = time.time_ns(), source.get('luc') or 0

    def same_source(told: Optional[dict]) -> bool:
        """Read from the same file, or typed in the same message."""
        told = told or {}
        if source.get('file_id') or told.get('file_id'):
            return told.get('file_id') == source.get('file_id')
        return bool({s.get('msg') for s in _sources_of(told)} & {source.get('msg'), *again})

    def there_too(row) -> None:
        """This source has the line as well: its latest one is shown, the others are kept, and the line goes only when
        all of them are gone."""
        if not row.nguon:
            return
        before = _sources_of(row.nguon)
        if any((s.get('msg'), s.get('file_id')) == (source.get('msg'), source.get('file_id')) for s in before):
            return
        if row.nguon.get('msg') in again:
            out['lap'] = out.get('lap', 0) + 1
        ordered = sorted([*before, {k: source.get(k) for k in SOURCE}], key=lambda s: s.get('luc') or 0)[-SOURCES_KEPT:]
        row.nguon = {**row.nguon, **ordered[-1], 'cung': ordered[:-1]}


    out = {'ghi': 0, 'sua': 0, 'co_roi': 0, 'lech': 0, 'phut': 0, 'loi': []}
    async with get_async_db_context() as db:
        rows = (await db.execute(select(TimesheetEntry).where(
            TimesheetEntry.channel_id == channel_id, TimesheetEntry.user_id == user_id
        ).order_by(TimesheetEntry.created_at))).scalars().all()
        there: dict[tuple, list] = {}
        for row in rows:
            told = row.nguon or {}
            if row.deleted_at and (not told or row.deleted_at < sent):
                continue
            # A line a later message corrected stays away from the message that says it, and is nothing to any other.
            if row.deleted_at and told.get('thay_boi') and source.get('msg') not in {s.get('msg') for s in _sources_of(told)}:
                continue
            as_read = {k: told.get(k, getattr(row, k)) for k in ('code_id', 'ngay', 'phut', 'ghi_chu')}
            as_read['tin'] = same_source(told)
            # Typed in another message: without a note nothing says it is the same time told twice.
            as_read['khac'] = bool(told) and not told.get('file_id') and not source.get('file_id') and not as_read['tin']
            key = (roots.get(as_read['code_id'], as_read['code_id']), as_read['ngay'])
            there.setdefault(key, []).append((row, as_read))

        def take(line: dict, same) -> Optional[TimesheetEntry]:
            found = there.get((line['code_id'], line['ngay'])) or []
            hit = next((pair for pair in found if same(pair[1])), None)
            if hit:
                found.remove(hit)
            return hit[0] if hit else None

        left = []
        for line in lines:
            line = {**line, 'ghi_chu': (line.get('ghi_chu') or '').strip()[:MAX_NOTE] or None}
            row = take(line, lambda r: r['phut'] == line['phut'] and normalize_key(r['ghi_chu'] or '') == normalize_key(line['ghi_chu'] or '')
                       and (line['ghi_chu'] or not r['khac']))
            if row is None:
                left.append(line)
            else:
                out['co_roi'] += 1
                there_too(row)
        unmoved = []
        for line in left:
            same = next(((key, pair) for key, found in there.items() if key[1] == line['ngay'] for pair in found
                         if pair[0].nguon and pair[1]['phut'] == line['phut']
                         and normalize_key(pair[1]['ghi_chu'] or '') == normalize_key(line['ghi_chu'] or '')
                         and (same_source(pair[0].nguon) or key[0] in lost)), None)
            if same is None:
                unmoved.append(line)
                continue
            key, pair = same
            there[key].remove(pair)
            out['co_roi'] += 1
            if not pair[0].lich_su:  # people did not say where it goes
                pair[0].code_id, pair[0].updated_at = line['code_id'], now
                pair[0].nguon = {**pair[0].nguon, 'code_id': line['code_id']}
        left, rest = unmoved, []
        for line in left:  # the note read a little differently (a picture, then its spreadsheet)
            # Two messages with other notes are two pieces of work of that day, also when each took an hour.
            row = take(line, lambda r: r['phut'] == line['phut'] and (
                source.get('file_id') or r['tin'] or not r['khac'] and not (r['ghi_chu'] and line['ghi_chu'])))
            if row is None:
                rest.append(line)
            else:
                out['co_roi'] += 1
                there_too(row)
        for line in rest:
            told = {**source, **{k: line[k] for k in ('code_id', 'ngay', 'phut', 'ghi_chu')}}
            # Two messages: which one corrects the other is what the reader said (timelog, 'thay'), not the note.
            row = take(line, lambda r: r['ghi_chu'] and not r['khac'] and normalize_key(r['ghi_chu']) == normalize_key(line['ghi_chu'] or ''))
            try:
                if row is not None and (row.nguon or {}).get('luc', 0) > sent:
                    out['co_roi'] += 1  # an older version of the file, read again
                elif row is not None and (row.lich_su or row.deleted_at or not row.nguon):
                    out['lech'] += 1
                elif row is not None:
                    await _check_total(db, user_id, line['ngay'], line['phut'], but=row.id)
                    out['phut'] += line['phut'] - row.phut
                    row.phut, row.nguon, row.updated_at = line['phut'], told, now
                    out['sua'] += 1
                else:
                    day = check_day(line['ngay'])
                    await _check_total(db, user_id, day, check_minutes(line['phut']))
                    db.add(TimesheetEntry(id=str(uuid.uuid4()), channel_id=channel_id, code_id=line['code_id'], user_id=user_id,
                                          ngay=day, phut=line['phut'], ghi_chu=line['ghi_chu'], nguoi_nhap=by, nguon=told,
                                          created_at=now, updated_at=now))
                    out['ghi'] += 1
                    out['phut'] += line['phut']
                await db.flush()
            except TimesheetError as error:
                out['loi'].append(str(error))
        await db.commit()
    return out


async def withdraw_edited(channel_id: str, message_id: str, keep: list[tuple], roots: dict[str, str]) -> dict[str, int]:
    """The lines typed in a message that, edited since, no longer says them: gone, but those people changed. keep: (person,
    code, day, minutes) it says now. Returns {person: how many}. Not kept as deleted lines: the message edited back
    records them again."""
    left, gone = list(keep), {}
    async with get_async_db_context() as db:
        rows = (await db.execute(select(TimesheetEntry).where(
            TimesheetEntry.channel_id == channel_id, TimesheetEntry.deleted_at.is_(None)
        ).order_by(TimesheetEntry.created_at))).scalars().all()
        for row in rows:
            told = row.nguon or {}
            if row.lich_su or not any(s['msg'] == message_id and not s['file_id'] for s in _sources_of(told)):
                continue
            line = (row.user_id, roots.get(row.code_id, row.code_id), row.ngay, row.phut)
            if line in left:
                left.remove(line)
                continue
            rest = _without(told, lambda s: s['msg'] == message_id and not s['file_id'])
            if rest:  # another message says it still
                row.nguon = rest
            else:
                gone[row.user_id] = gone.get(row.user_id, 0) + 1
                await db.delete(row)
        await db.commit()
    return gone


OUTSIDE = 'ngoai:'  # before the key of a person without an account, in user_id


def outside_id(name: str, email: str) -> str:
    """Who a line of someone without an account is under: their e-mail, else their name."""
    from open_webui.tracker.assign import display_name
    from open_webui.tracker.schema import normalize_key

    return OUTSIDE + ((email or '').strip().casefold() or normalize_key(display_name(name or '')))


async def outside_names(user_ids: list[str]) -> dict[str, str]:
    ids = {i for i in user_ids if i.startswith(OUTSIDE)}
    if not ids:
        return {}
    async with get_async_db_context() as db:
        rows = await db.execute(select(TimesheetEntry.user_id, TimesheetEntry.nguon).where(TimesheetEntry.user_id.in_(ids)))
        return {i: i[len(OUTSIDE):] for i in ids} | {i: told['nguoi'] for i, told in rows.all() if (told or {}).get('nguoi')}


async def adopt(channel_id: str, outside: str, user_id: str) -> None:
    """Someone recorded without an account is now a member: their lines in this project become the account's."""
    async with get_async_db_context() as db:
        rows = (await db.execute(select(TimesheetEntry).where(
            TimesheetEntry.channel_id == channel_id, TimesheetEntry.user_id == outside))).scalars().all()
        for row in rows:
            row.user_id, row.updated_at = user_id, time.time_ns()
        await db.commit()


async def replace(channel_id: str, line: dict, by_message: str) -> Optional[bool]:
    """A line a later message says was wrong ({msg, file_id, user_id, ngay, phut} as read) goes, whoever else sent it too.
    False when people changed it by hand (it stays), None when it is not there."""
    now = time.time_ns()
    async with get_async_db_context() as db:
        rows = (await db.execute(select(TimesheetEntry).where(
            TimesheetEntry.channel_id == channel_id, TimesheetEntry.user_id == line['user_id'], TimesheetEntry.deleted_at.is_(None)
        ))).scalars().all()
        for row in rows:
            told = row.nguon or {}
            if (told.get('ngay'), told.get('phut')) != (line['ngay'], line['phut']) or not any(
                    (s.get('msg'), s.get('file_id')) == (line['msg'], line.get('file_id')) for s in _sources_of(told)):
                continue
            if row.lich_su:
                return False
            row.nguon, row.deleted_at, row.updated_at = {**told, 'thay_boi': by_message}, now, now
            await db.commit()
            return True
    return None


async def put_back(channel_id: str, messages: set[str]) -> int:
    """The lines these messages corrected, when they no longer do (deleted, edited, not recorded)."""
    back = 0
    async with get_async_db_context() as db:
        rows = (await db.execute(select(TimesheetEntry).where(
            TimesheetEntry.channel_id == channel_id, TimesheetEntry.deleted_at.is_not(None)))).scalars().all()
        for row in rows:
            if (row.nguon or {}).get('thay_boi') in messages:
                row.nguon = {k: v for k, v in row.nguon.items() if k != 'thay_boi'}
                row.deleted_at, row.updated_at = None, time.time_ns()
                back += 1
        await db.commit()
    return back


async def withdraw_deleted(channel_id: str) -> int:
    """Lines read from the file of a message deleted since go too, but those people changed."""
    from open_webui.tracker.models import Trackers

    now, gone = time.time_ns(), 0
    async with get_async_db_context() as db:
        replaced = (await db.execute(select(TimesheetEntry.nguon).where(
            TimesheetEntry.channel_id == channel_id, TimesheetEntry.deleted_at.is_not(None)))).scalars().all()
    correcting = {told['thay_boi'] for told in replaced if (told or {}).get('thay_boi')}
    if correcting:
        await put_back(channel_id, await Trackers.missing_message_ids(channel_id, correcting))
    async with get_async_db_context() as db:
        rows = (await db.execute(select(TimesheetEntry).where(
            TimesheetEntry.channel_id == channel_id, TimesheetEntry.deleted_at.is_(None)))).scalars().all()
        rows = [r for r in rows if (r.nguon or {}).get('msg') and not r.lich_su]
        missing = await Trackers.missing_message_ids(channel_id, {s['msg'] for r in rows for s in _sources_of(r.nguon)}) if rows else set()
        for row in rows:
            if row.nguon['msg'] not in missing:
                continue
            rest = _without(row.nguon, lambda s: s['msg'] in missing)
            if rest:  # sent in another message too
                row.nguon = rest
            else:
                row.lich_su = [{'xoa': True, 'boi': 'tracker', 'luc': now}]
                row.deleted_at = row.updated_at = now
                gone += 1
        await db.commit()
    return gone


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


async def first_day(channel_id: str, code_ids: list[str]) -> Optional[str]:
    """The earliest day time was recorded on this work, by anyone: when people really started on it."""
    if not code_ids:
        return None
    async with get_async_db_context() as db:
        return await db.scalar(select(func.min(TimesheetEntry.ngay)).where(
            TimesheetEntry.channel_id == channel_id, TimesheetEntry.code_id.in_(code_ids), TimesheetEntry.deleted_at.is_(None)))


async def minutes_by_code(channel_id: str) -> dict[str, int]:
    async with get_async_db_context() as db:
        rows = await db.execute(select(TimesheetEntry.code_id, func.sum(TimesheetEntry.phut)).where(
            TimesheetEntry.channel_id == channel_id, TimesheetEntry.deleted_at.is_(None)).group_by(TimesheetEntry.code_id))
        return {code: int(total or 0) for code, total in rows.all()}
