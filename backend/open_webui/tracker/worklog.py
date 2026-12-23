"""What happened to one piece of work, for its own window: how its status, progress, deadline and people changed, next to
the time recorded on it.

The progress keeps only the value each field has now. The changes come from two places: the edits made by hand or by the
assistant (tracker.edits, with the values before), and what each run of the tracker changed (`changes`, stored with the
run: tracker_item.data['thay_doi_viec']; a rebuild deletes the runs and writes them again). Work summed up before runs
kept their changes shows the values it has now, on the day they were said (`WorkItem.moc`)."""

from typing import Optional

from sqlalchemy import select

from open_webui.internal.db import get_async_db_context
from open_webui.tracker.models import TrackerItem, Trackers
from open_webui.tracker.schema import ProjectState, WorkItem

FIELDS = ('ten', 'trang_thai', 'tien_do', 'han', 'vuong_mac', 'phu_trach')
RUN_KEY = 'thay_doi_viec'


def _value(item, field: str):
    value = getattr(item, field, None)
    return None if value in ('', []) else value


def changes(before: ProjectState, after: ProjectState) -> list[dict]:
    """The items a run added or changed: [{id, moi, sau: {field: value}, truoc: {field: value}, ngay: {field: day}}]."""
    known = {i.id: i for i in before.hang_muc if i.id}
    out = []
    for item in after.hang_muc:
        old = known.get(item.id)
        moved = [f for f in FIELDS if _value(item, f) != (_value(old, f) if old else None)]
        if not item.id or not moved:
            continue
        entry = {'id': item.id, 'sau': {f: _value(item, f) for f in moved},
                 'ngay': {f: item.moc[f] for f in moved if item.moc.get(f)}}
        entry.update({'truoc': {f: _value(old, f) for f in moved}} if old else {'moi': True})
        out.append(entry)
    return out


async def _runs(channel_id: str, item_id: str) -> list[tuple[int, int, dict]]:
    """(when it ran, the last message it read, the item's change) of the runs that changed this item."""
    async with get_async_db_context() as db:
        rows = (await db.execute(
            select(TrackerItem.created_at, TrackerItem.period_end, TrackerItem.data[RUN_KEY]).where(
                TrackerItem.channel_id == channel_id, TrackerItem.source_type == 'message_batch'
            ).order_by(TrackerItem.created_at)
        )).all()
    return [(ran, read, c) for ran, read, found in rows for c in found or [] if c.get('id') == item_id]


def _as_item(entry: dict) -> Optional[WorkItem]:
    """An item closed or waiting, as a work item."""
    try:
        return WorkItem.model_validate({k: v for k, v in entry.items() if k in WorkItem.model_fields})
    except ValueError:
        return None


async def all_work(channel_id: str) -> ProjectState:
    """Every item of the channel, open, waiting or closed, as one list: an edit is about one of them."""
    row = await Trackers.get_state(channel_id)
    if row is None:
        return ProjectState()
    state = row.state or {}
    entries = [*(state.get('hang_muc') or []), *(state.get('cho_xac_nhan') or []), *(row.archive or [])]
    seen, items = set(), []
    for item in (_as_item(e) for e in entries):
        if item is not None and item.id not in seen:
            seen.add(item.id)
            items.append(item)
    return ProjectState(hang_muc=items)


async def timeline(channel_id: str, item: WorkItem, work: ProjectState) -> list[dict]:
    """The item's changes, oldest first: [{ngay, loai: 'tao' | 'doi' | 'sua' | 'ghi_nhan', truoc, sau, nguoi, qua,
    noi_dung}]. 'ghi_nhan': a value it has now whose change was not kept."""
    from open_webui.tracker import edits
    from open_webui.tracker.config import TRACKER_TIMEZONE
    from open_webui.tracker.prompts import format_time, get_tz

    zone = get_tz(TRACKER_TIMEZONE)
    lines: list[dict] = []
    created = False
    for ran, read, change in await _runs(channel_id, item.id):
        by_day: dict[str, list[str]] = {}
        read_on = format_time(read, zone)[:10]
        for field in change.get('sau') or {}:
            # An item is made whole on the day it was first said; later each value has the day of its message.
            day = (min((change.get('ngay') or {}).values(), default=read_on) if change.get('moi')
                   else (change.get('ngay') or {}).get(field) or read_on)
            by_day.setdefault(day, []).append(field)
        for day, fields in by_day.items():
            lines.append({'ngay': day, 'luc': ran, 'loai': 'tao' if change.get('moi') else 'doi',
                          'truoc': {f: (change.get('truoc') or {}).get(f) for f in fields},
                          'sau': {f: change['sau'][f] for f in fields}})
        created = created or bool(change.get('moi'))

    # An edit keeps the id the item had then; after a rebuild it is found by its sources and name, as when it is
    # applied again.
    for edit in await edits.history(channel_id, limit=5000):
        fields = edit.get('fields') or {}
        merged_here = edit.get('action') == 'gop' and fields.get('vao') == item.id
        about = None if merged_here else edits.locate(work, edit)
        if not merged_here and (about is None or about.id != item.id):
            continue
        action = edit.get('action')
        lines.append({
            'ngay': edit.get('day'), 'luc': edit['created_at'], 'loai': 'tao' if action == 'them' else 'sua',
            'truoc': {f: v for f, v in (edit.get('before') or {}).items() if f in FIELDS and f in fields},
            'sau': {f: v for f, v in fields.items() if f in FIELDS} if action in ('sua', 'sua_cho', 'them') else {},
            'nguoi': edit.get('user_name') or None, 'qua': edit.get('via'),
            'noi_dung': None if action in ('sua', 'sua_cho', 'them') else edit.get('text'),
        })
        created = created or action == 'them'

    told = {f for line in lines for f in line['sau']}
    left: dict[str, dict] = {}
    for field in FIELDS:
        if field != 'ten' and field not in told and _value(item, field) is not None:
            left.setdefault(item.moc.get(field) or item.tao_luc or item.cap_nhat_luc or '', {})[field] = _value(item, field)
    if not created and item.tao_luc:
        lines.append({'ngay': item.tao_luc, 'luc': 0, 'loai': 'tao', 'truoc': {}, 'sau': left.pop(item.tao_luc, {})})
    lines += [{'ngay': day, 'luc': 1, 'loai': 'ghi_nhan', 'truoc': {}, 'sau': values} for day, values in left.items()]
    return sorted(lines, key=lambda line: (line['ngay'] or '', line['loai'] != 'tao', line['luc']))
