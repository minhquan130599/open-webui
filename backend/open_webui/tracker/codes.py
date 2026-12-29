"""The register of work codes: one fixed code per piece of work, outside the state the tracker recomputes.

A work item's id and name change when a channel is read again from its first message (a rebuild) and when two items
are merged. What people record against the work (tracker.timesheet) therefore points to a row of this register, and
the row points to the item:

    ma        the code people see. goc 'nguoi_dung': written in a message, a file or by hand (WorkItem.ma);
              goc 'k9': given here, "<project code>-CV012" (tracker.projects), following the project's code when that
              is changed
    item_id   the item it is on. An id found neither in the progress, the waiting list nor the archive: the code waits
              for its work ("chưa gắn"), with everything recorded against it kept
    item_ref  the item's name and sources when last seen, to find it again after a rebuild
    ma_cu     codes the work had before (a K9 code replaced by the user's own, or by the project's new code): still found
    vao       the row this one was merged into, when the tracker found two items to be one work

`sync` runs in the transaction that stores the state, under its row lock, so nobody sees new items without their
codes. The code is also written on the item (WorkItem.ma_viec) for the panel, the prompts and the assistant.
Codes, sources and names are only compared here; what the words mean is asked of the model (match_lost), and a code
that stays in doubt waits for a manager (bind).
"""

import logging
import time
import uuid
from typing import Optional

from sqlalchemy import JSON, BigInteger, Column, Integer, Text, UniqueConstraint, select

from open_webui.internal.db import Base, get_async_db_context
from open_webui.tracker import projects
from open_webui.tracker.schema import clean_code, code_key

log = logging.getLogger(__name__)


class WorkCode(Base):
    __tablename__ = 'tracker_work_code'

    id = Column(Text, primary_key=True)
    channel_id = Column(Text, nullable=False)
    ma = Column(Text, nullable=False)
    ma_khoa = Column(Text, nullable=False)
    goc = Column(Text, nullable=False)
    so = Column(Integer, nullable=True)  # the number of a K9 code
    item_id = Column(Text, nullable=True)
    item_ref = Column(JSON, nullable=True)
    ma_cu = Column(JSON, nullable=True)
    vao = Column(Text, nullable=True)
    created_at = Column(BigInteger, nullable=False)
    updated_at = Column(BigInteger, nullable=False)

    __table_args__ = (UniqueConstraint('channel_id', 'ma_khoa', name='uq_tracker_work_code_channel_ma'),)


def root(row: WorkCode, by_id: dict[str, WorkCode]) -> WorkCode:
    """The row a merged code leads to."""
    seen = set()
    while row.vao and row.vao in by_id and row.id not in seen:
        seen.add(row.id)
        row = by_id[row.vao]
    return row


def _keys(rows: list[WorkCode]) -> dict[str, WorkCode]:
    """Every code of the channel, the ones in use before the ones replaced."""
    keys: dict[str, WorkCode] = {}
    for row in rows:
        keys[row.ma_khoa] = row
    for row in rows:
        for old in row.ma_cu or []:
            keys.setdefault(code_key(old), row)
    return keys


def _ref(item: dict) -> dict:
    return {'ten': item.get('ten') or '', 'nguon': list(item.get('nguon') or [])}


def _present_ids(state: dict, archive: Optional[list]) -> set[str]:
    entries = [*(state.get('hang_muc') or []), *(state.get('cho_xac_nhan') or []), *(archive or [])]
    return {e['id'] for e in entries if e.get('id')}


def find_again(rows: list[WorkCode], state: dict, archive: Optional[list], found: Optional[dict] = None) -> dict[str, str]:
    """After a rebuild: {code row id: item id} for the codes whose item is gone, found again by the code itself, else
    by the same name with a shared source (edits._locate_strict), else by the model's answer (found). An item already
    holding a code is not taken, and two codes wanting one item both wait: hours never land on a guess."""
    from open_webui.tracker.edits import _locate_strict
    from open_webui.tracker.schema import load_state

    by_id = {r.id: r for r in rows}
    present = _present_ids(state, archive)
    items = [i for i in state.get('hang_muc') or [] if i.get('id')]
    held = {r.item_id for r in rows if not r.vao and r.item_id in present}
    lost = [r for r in rows if not r.vao and r.item_id not in present]
    if not lost:
        return {}
    keys = _keys(rows)
    stated: dict[str, list[str]] = {}
    for item in items:
        row = keys.get(code_key(item.get('ma'))) if item.get('ma') else None
        if row is not None:
            stated.setdefault(root(row, by_id).id, []).append(item['id'])
    loaded = load_state(state)
    result: dict[str, str] = {}

    def by_code(row):
        ids = stated.get(row.id) or []
        return ids[0] if len(ids) == 1 else None

    def by_source(row):
        item = _locate_strict(loaded, None, row.item_ref or {})
        return item.id if item else None

    for look in (by_code, by_source, lambda row: (found or {}).get(row.id)):
        wanted: dict[str, list[str]] = {}
        for row in lost:
            item_id = None if row.id in result else look(row)
            if item_id and item_id in present and item_id not in held:
                wanted.setdefault(item_id, []).append(row.id)
        for item_id, row_ids in wanted.items():
            if len(row_ids) == 1:
                result[row_ids[0]] = item_id
                held.add(item_id)
    return result


def _merge_rows(one: WorkCode, other: WorkCode, item_id: str, now: int) -> WorkCode:
    """Two codes of one work: the user's own code is kept over a K9 one, else the older one. The other leads to it."""
    keep, drop = sorted((one, other), key=lambda r: (r.goc != 'nguoi_dung', r.created_at, r.so or 0))
    drop.vao, drop.item_id, drop.updated_at = keep.id, None, now
    keep.item_id, keep.updated_at = item_id, now
    return keep


async def _rows(db, channel_id: str) -> list[WorkCode]:
    query = select(WorkCode).where(WorkCode.channel_id == channel_id).order_by(WorkCode.created_at, WorkCode.so)
    return list((await db.execute(query)).scalars().all())


def _renamed(row: WorkCode, project: str, keys: dict[str, WorkCode]) -> Optional[str]:
    """The code a K9 row should have now, None when it has it, or when people gave that very code to other work. A code
    merged into another one stays as people knew it."""
    if row.goc != 'k9' or row.vao or row.so is None:
        return None
    new = projects.work_code(project, row.so)
    return new if row.ma != new and keys.get(code_key(new), row) is row else None


def _follow_project(rows: list[WorkCode], project: str, now: int) -> None:
    """The K9 codes start with the project's code of now; the ones they had still lead to their work."""
    keys = _keys(rows)
    for row in rows:
        new = _renamed(row, project, keys)
        if new is None:
            continue
        row.ma_cu = [c for c in dict.fromkeys([*(row.ma_cu or []), row.ma]) if c != new]
        row.ma, row.ma_khoa, row.updated_at = new, code_key(new), now
        keys[row.ma_khoa] = row


async def sync(
    db, channel_id: str, state: Optional[dict], archive: Optional[list], *,
    merges: Optional[dict[str, str]] = None, found: Optional[dict[str, str]] = None, rebuilt: bool = False,
) -> Optional[dict]:
    """Give every open item its code and return the state with the codes written on the items. Runs in the caller's
    transaction. merges: {item merged away: item kept} of this run. rebuilt: the state was just read again from the
    first message; only then are codes looked for by name (find_again): at any other time an item that is gone was
    closed or deleted, and a new one of the same name is other work ("làm lại việc đã hủy").

    Never fails its caller: on an error the state is stored as it was, and the next save tries again."""
    if not state:
        return state
    try:
        async with db.begin_nested():
            return await _sync(db, channel_id, state, archive, merges or {}, found or {}, rebuilt)
    except Exception:
        log.exception('Tracker: could not update the work codes of channel %s', channel_id)
        return state


async def _sync(db, channel_id: str, state: dict, archive, merges: dict, found: dict, rebuilt: bool) -> dict:
    now = time.time_ns()
    rows = await _rows(db, channel_id)
    project = await projects.ensure(db, channel_id)
    _follow_project(rows, project, now)
    by_id = {r.id: r for r in rows}
    items = [i for i in state.get('hang_muc') or [] if i.get('id')]
    present = _present_ids(state, archive)
    on_item = {r.item_id: r for r in rows if not r.vao and r.item_id}

    for drop_id in merges:
        keep_id, seen = merges[drop_id], {drop_id}
        while keep_id in merges and keep_id not in seen:
            seen.add(keep_id)
            keep_id = merges[keep_id]
        dropped, kept = on_item.get(drop_id), on_item.get(keep_id)
        if dropped is None or drop_id in present or keep_id not in present or dropped is kept:
            continue
        on_item.pop(drop_id)
        if kept is None:
            dropped.item_id, dropped.updated_at = keep_id, now
            on_item[keep_id] = dropped
        else:
            on_item[keep_id] = _merge_rows(kept, dropped, keep_id, now)

    if rebuilt:
        for row_id, item_id in find_again(rows, state, archive, found).items():
            by_id[row_id].item_id, by_id[row_id].updated_at = item_id, now
            on_item[item_id] = by_id[row_id]

    keys = _keys(rows)
    stated: dict[str, int] = {}
    for item in items:
        if item.get('ma'):
            stated[code_key(item['ma'])] = stated.get(code_key(item['ma']), 0) + 1
    number = max((r.so or 0 for r in rows), default=0)
    output = []
    for item in state.get('hang_muc') or []:
        item_id = item.get('id')
        if not item_id:
            output.append(item)
            continue
        # The code the work was given by people, when it is this work's alone: a code on several items (an
        # opportunity's code on each of its steps) names the group, and each step gets its own.
        own = clean_code(item.get('ma'))
        own = own if own and stated[code_key(own)] == 1 else None
        holder = root(keys[code_key(own)], by_id) if own and code_key(own) in keys else None
        row = on_item.get(item_id)
        if row is None and holder is not None and holder.item_id not in present:
            row = holder  # the same code on work read again: its register row, with what was recorded
            row.item_id = item_id
        if row is None:
            if own and holder is None:
                row = WorkCode(ma=own, ma_khoa=code_key(own), goc='nguoi_dung')
            else:
                number += 1
                while code_key(projects.work_code(project, number)) in keys:
                    number += 1
                code = projects.work_code(project, number)
                row = WorkCode(ma=code, ma_khoa=code_key(code), goc='k9', so=number)
            row.id, row.channel_id, row.item_id, row.created_at = str(uuid.uuid4()), channel_id, item_id, now
            db.add(row)
            by_id[row.id] = row
            keys[row.ma_khoa] = row
        elif own and holder is None:
            # The work had a K9 code (or another one) and people now give it its own: shown from now on, the old one
            # still leads to it.
            row.ma_cu = [*(row.ma_cu or []), row.ma]
            row.ma, row.ma_khoa, row.goc = own, code_key(own), 'nguoi_dung'
            keys[row.ma_khoa] = row
        elif own and holder is row and row.goc == 'nguoi_dung' and code_key(own) in {code_key(c) for c in row.ma_cu or []}:
            # People gave the work back a code it had before.
            row.ma_cu = [*(c for c in row.ma_cu if code_key(c) != code_key(own)), row.ma]
            row.ma, row.ma_khoa = own, code_key(own)
        on_item[item_id] = row
        if row.item_ref != _ref(item):
            row.item_ref = _ref(item)
            row.updated_at = now
        row.updated_at = row.updated_at or now
        output.append(item)
    await db.flush()
    shown = {i: (r.ma, old) for i, r, old in _with_old(list(by_id.values()), by_id)}
    return {**state, 'hang_muc': [_labelled(i, shown.get(i.get('id'))) for i in output]}


def _with_old(rows: list[WorkCode], by_id: dict[str, WorkCode]) -> list[tuple[str, WorkCode, list[str]]]:
    """(item id, its code row, the other codes that lead to it) for the codes on an item."""
    others: dict[str, list[str]] = {}
    for row in rows:
        top = root(row, by_id)
        others.setdefault(top.id, []).extend([*(row.ma_cu or []), *([row.ma] if row is not top else [])])
    return [(r.item_id, r, others.get(r.id) or []) for r in rows if not r.vao and r.item_id]


def _labelled(item: dict, shown: Optional[tuple]) -> dict:
    code, old = shown or (None, [])
    if item.get('ma_viec') == code and (item.get('ma_cu') or []) == old:
        return item
    return {**item, 'ma_viec': code, 'ma_cu': old}


async def label(db, channel_id: str, state: dict, archive: Optional[list]) -> dict:
    """The part of a rebuild read so far, with the codes of the work it surely found again written on it. The register
    itself is not changed: the channel still shows the old list until the rebuild is swapped in."""
    try:
        async with db.begin_nested():
            rows = await _rows(db, channel_id)
    except Exception:
        log.exception('Tracker: could not read the work codes of channel %s', channel_id)
        return state
    by_id = {r.id: r for r in rows}
    again = find_again(rows, state, archive)
    old = {r.id: (r.ma, codes) for _, r, codes in _with_old(rows, by_id)}
    shown = {item_id: old[row_id] for row_id, item_id in again.items() if row_id in old}
    return {**state, 'hang_muc': [_labelled(i, shown.get(i.get('id'))) for i in state.get('hang_muc') or []]}


async def ensure(channel_id: str) -> None:
    """Codes for a channel whose items have none yet (summed up before codes existed), or K9 codes that do not start with
    the project's code of now. Cheap when nothing is missing."""
    from open_webui.tracker.models import Trackers

    row = await Trackers.get_state(channel_id)
    items = (row.state or {}).get('hang_muc') or [] if row else []
    if not items:
        return
    if all(i.get('ma_viec') for i in items):
        async with get_async_db_context() as db:
            rows = await _rows(db, channel_id)
            project = (await projects.codes_of([channel_id], db=db)).get(channel_id)
        keys = _keys(rows)
        if project and not any(_renamed(r, project, keys) for r in rows):
            return
    await Trackers.sync_codes(channel_id)


async def holder_of(channel_id: str, code: str, item_id: Optional[str] = None) -> Optional[str]:
    """The name of other work this code belongs to, None when it is free (or already this item's)."""
    async with get_async_db_context() as db:
        rows = await _rows(db, channel_id)
    row = _keys(rows).get(code_key(code))
    if row is None:
        return None
    row = root(row, {r.id: r for r in rows})
    return None if item_id and row.item_id == item_id else (row.item_ref or {}).get('ten') or row.ma


async def match_lost(channel_name: str, channel_id: str, state: Optional[dict], archive: Optional[list]) -> dict[str, str]:
    """Before a rebuild is swapped in: the codes neither the code nor the sources find again, asked of the model as
    the edits made by hand are (edits.ask_matches). Returns {code row id: item id}."""
    from open_webui.tracker import edits, timesheet
    from open_webui.tracker.models import Trackers
    from open_webui.tracker.schema import load_state

    if not state:
        return {}
    async with get_async_db_context() as db:
        rows = await _rows(db, channel_id)
    current = await Trackers.get_state(channel_id)
    present, now_open = _present_ids(state, archive), _present_ids((current.state if current else None) or {}, None)
    again = find_again(rows, state, archive)
    # Items added by hand are not in the state read from the messages; they come back with their ids (edits.replay).
    by_hand = {e.get('item_id') for e in await edits.history(channel_id, limit=5000)
               if e.get('action') in ('them', 'duyet_cho')}
    used = await timesheet.minutes_by_code(channel_id)
    lost = [r for r in rows if not r.vao and r.item_id not in present and r.id not in again and r.item_id not in by_hand
            and (r.item_id in now_open or used.get(r.id)) and (r.item_ref or {}).get('ten')]
    loaded = load_state(state)
    taken = set(again.values()) | {r.item_id for r in rows if not r.vao and r.item_id in present}
    loaded.hang_muc = [i for i in loaded.hang_muc if i.id not in taken]
    if not lost or not loaded.hang_muc:
        return {}
    asked = [{'id': r.id, 'item_ref': r.item_ref, 'mo_ta': f'mã việc {r.ma}'} for r in lost]
    found = await edits.ask_matches(channel_name, channel_id, loaded, asked,
                                    before='mỗi việc dưới đây đã được cấp mã việc', which='việc đó')
    log.info('Tracker: %d codes of %s found again, %d of %d others by the model', len(again), channel_id, len(found), len(lost))
    return found


async def bind(channel_id: str, code_id: str, item_id: str) -> bool:
    """A manager says which open item a waiting code is. The item's own code, if any, and this one become one."""
    from open_webui.tracker.models import Trackers

    now = time.time_ns()
    async with get_async_db_context() as db:
        state_row = await Trackers._locked_row(db, channel_id)
        rows = await _rows(db, channel_id)
        code = next((r for r in rows if r.id == code_id), None)
        state = (state_row.state if state_row else None) or {}
        if code is None or not any(i.get('id') == item_id for i in state.get('hang_muc') or []):
            return False
        code.vao = None
        current = next((r for r in rows if not r.vao and r.item_id == item_id and r.id != code.id), None)
        if current is not None:
            _merge_rows(current, code, item_id, now)
        else:
            code.item_id, code.updated_at = item_id, now
        await db.flush()
        state_row.state = await _sync(db, channel_id, state, state_row.archive, {}, {}, False)
        state_row.version = (state_row.version or 0) + 1
        await db.commit()
    return True


async def set_project_code(channel_id: str, code: Optional[str]) -> str:
    """The project's new code (projects.ProjectCodeError when another channel has it). The K9 codes already given follow
    it ("7M4QX-K9-CV012" -> "DA3826037-CV012"); the old ones still lead to their work."""
    code = await projects.set_code(channel_id, code)
    await ensure(channel_id)
    return code


def describe(rows: list[WorkCode], state: Optional[dict], archive: Optional[list], minutes: dict[str, int]) -> list[dict]:
    """The register for people: one entry per piece of work (merged codes under the one they lead to), with the work's
    present name and state and the minutes recorded. tinh_trang: 'mo' | 'cho_duyet' | 'dong' | 'huy' | 'xoa' | 'chua_gan'."""
    by_id = {r.id: r for r in rows}
    where: dict[str, tuple[str, dict]] = {}
    for entry in archive or []:
        where[entry.get('id')] = (entry.get('archive_kind') or 'dong', entry)
    for entry in (state or {}).get('cho_xac_nhan') or []:
        where[entry.get('id')] = ('cho_duyet', entry)
    for entry in (state or {}).get('hang_muc') or []:
        where[entry.get('id')] = ('mo', entry)
    total: dict[str, int] = {}
    others: dict[str, list[str]] = {}
    for row in rows:
        top = root(row, by_id)
        total[top.id] = total.get(top.id, 0) + minutes.get(row.id, 0)
        others.setdefault(top.id, []).extend([*([row.ma] if row is not top else []), *(row.ma_cu or [])])
    out = []
    for row in rows:
        if row.vao:
            continue
        status, entry = where.get(row.item_id, ('chua_gan', {}))
        group = clean_code(entry.get('ma'))
        out.append({
            'id': row.id, 'channel_id': row.channel_id, 'ma': row.ma, 'goc': row.goc, 'ma_khac': others.get(row.id) or [],
            'ma_nhom': group if group and code_key(group) not in {row.ma_khoa, *map(code_key, others.get(row.id) or [])} else None,
            'item_id': row.item_id if status != 'chua_gan' else None, 'tinh_trang': status,
            'ten': entry.get('ten') or (row.item_ref or {}).get('ten') or '', 'han': entry.get('han'),
            'trang_thai': entry.get('trang_thai'), 'phut': total.get(row.id, 0),
        })
    return out


async def of_items(channel_id: str) -> dict[str, str]:
    """{item id: the code row it is under}."""
    async with get_async_db_context() as db:
        rows = await _rows(db, channel_id)
    by_id = {r.id: r for r in rows}
    return {r.item_id: root(r, by_id).id for r in rows if r.item_id}


async def register(channel_id: str) -> tuple[list[dict], dict[str, str]]:
    """(the codes as `describe` gives them, {code row id: the row it leads to}) of one channel."""
    from open_webui.tracker import timesheet
    from open_webui.tracker.models import Trackers

    state = await Trackers.get_state(channel_id)
    async with get_async_db_context() as db:
        rows = await _rows(db, channel_id)
    by_id = {r.id: r for r in rows}
    listed = describe(rows, state.state if state else None, state.archive if state else None,
                      await timesheet.minutes_by_code(channel_id))
    return listed, {r.id: root(r, by_id).id for r in rows}
