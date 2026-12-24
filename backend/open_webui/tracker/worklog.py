"""What happened to one piece of work, for its own window: how its status, progress, deadline and people changed, next to
the time recorded on it.

The progress keeps only the value each field has now. The changes come from two places: the edits made by hand or by the
assistant (tracker.edits, with the values before), and what each run of the tracker changed (`changes`, stored with the
run: tracker_item.data['thay_doi_viec']; a rebuild deletes the runs and writes them again). Work summed up before runs
kept their changes shows the values it has now, on the day they were said (`WorkItem.moc`).

Where it all comes from is told with it (`story`): an item keeps only its last few sources, so a run also stores every
message, file and table row that touched each item, and which of them each new value was taken from."""

from typing import Optional

from sqlalchemy import select

from open_webui.internal.db import get_async_db_context
from open_webui.models.messages import Message
from open_webui.tracker.models import TrackerItem, Trackers
from open_webui.tracker.schema import MAX_SOURCES, ProjectState, WorkItem, normalize_key

FIELDS = ('ten', 'trang_thai', 'tien_do', 'bat_dau', 'han', 'vuong_mac', 'phu_trach')
RUN_KEY = 'thay_doi_viec'
SOURCES = ('msg:', 'file:', 'table:')
MESSAGE_CHARS = 1_000  # of a message shown with the work


def _value(item, field: str):
    value = getattr(item, field, None)
    return None if value in ('', []) else value


def _kept(sources) -> list[str]:
    return [s for s in dict.fromkeys(sources) if str(s).startswith(SOURCES)]


def note(seen: dict[str, list[str]], state: ProjectState) -> None:
    """Add the sources each item has now to those seen during the run: the item itself keeps only the last few."""
    for item in state.hang_muc:
        if item.id:
            seen[item.id] = _kept([*seen.get(item.id, []), *item.nguon])


def value_sources(item: WorkItem, field: str) -> list[str]:
    """What the value was taken from. Work said to be done is at 100% by that alone."""
    return item.bang_chung.get(field) or (item.bang_chung.get('trang_thai') if field == 'tien_do' else None) or []


def changes(before: ProjectState, after: ProjectState, seen: Optional[dict[str, list[str]]] = None,
            merged: Optional[dict[str, str]] = None) -> list[dict]:
    """The items a run added or changed: [{id, moi, sau: {field: value}, truoc: {field: value}, ngay: {field: day},
    tu: {field: sources of the value}, nguon: sources the run added, bo: sources that no longer speak of the item,
    gop: ids merged into it}]. seen: every source during the run (note); merged: item merged away -> item kept."""
    known = {i.id: i for i in before.hang_muc if i.id}
    into: dict[str, list[str]] = {}
    for gone, kept in (merged or {}).items():
        passed = {gone}
        while kept in merged and kept not in passed:  # merged into an item that was itself merged
            passed.add(kept)
            kept = merged[kept]
        into.setdefault(kept, []).append(gone)
    out = []
    for item in after.hang_muc:
        old = known.get(item.id)
        moved = [f for f in FIELDS if _value(item, f) != (_value(old, f) if old else None)]
        joined = into.get(item.id, [])
        had = old.nguon if old else []
        during = [s for i in (item.id, *joined) for s in (seen or {}).get(i, [])]
        added = [s for s in _kept([*during, *item.nguon]) if s not in had]
        # Gone while there was room for it: the message was deleted, or edited and no longer about this work.
        dropped = [s for s in _kept([*had, *during]) if s not in item.nguon] if len(item.nguon) < MAX_SOURCES else []
        if not item.id or not (moved or added or dropped or joined):
            continue
        entry = {'id': item.id, 'sau': {f: _value(item, f) for f in moved},
                 'ngay': {f: item.moc[f] for f in moved if item.moc.get(f)}}
        entry.update({'tu': {f: _kept(value_sources(item, f)) for f in moved if _kept(value_sources(item, f))},
                      **({'nguon': added} if added else {}), **({'bo': dropped} if dropped else {}),
                      **({'gop': joined} if joined else {})})
        entry.update({'truoc': {f: _value(old, f) for f in moved}} if old else {'moi': True})
        out.append(entry)
    return out


async def _runs(channel_id: str) -> list[tuple[int, int, dict]]:
    """(when it ran, the last message it read, an item's change) for every change of every run, oldest run first."""
    async with get_async_db_context() as db:
        rows = (await db.execute(
            select(TrackerItem.created_at, TrackerItem.period_end, TrackerItem.data[RUN_KEY]).where(
                TrackerItem.channel_id == channel_id, TrackerItem.source_type == 'message_batch'
            ).order_by(TrackerItem.created_at)
        )).all()
    return [(ran, read, c) for ran, read, found in rows for c in found or [] if c.get('id')]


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


def _attached(orders: list[list[str]]) -> tuple[dict[str, list[str]], dict[str, list[str]]]:
    """({message: its files}, {file: its rows}) as the sources were written: message, file, row, in that order."""
    files: dict[str, list[str]] = {}
    rows: dict[str, list[str]] = {}
    for order in orders:
        message = file = None
        for source in order:
            if source.startswith('msg:'):
                message, file = source, None
            elif source.startswith('file:'):
                file = source
                if message and file not in files.setdefault(message, []):
                    files[message].append(file)
            elif file and source not in rows.setdefault(file, []):
                rows[file].append(source)
    return files, rows


def _place(row: str) -> dict:
    """'table:<sheet>:<row or code>#n' as {bang, muc}."""
    sheet, _, place = row[len('table:'):].split('#')[0].rpartition(':')
    return {'bang': sheet, 'muc': place}


async def _messages(channel_id: str, sources: list[str]) -> dict[str, Message]:
    async with get_async_db_context() as db:
        rows = (await db.execute(select(Message).where(
            Message.channel_id == channel_id, Message.id.in_([s[4:] for s in sources])))).scalars().all()
        return {f'msg:{m.id}': m for m in rows}


def _made_again(runs: list[tuple[int, int, dict]], ref: dict) -> set[str]:
    """The ids a merged item has now: a rebuild makes it again under a new one. Found as when the merge is made again
    (edits._locate_strict): the same name and a shared source."""
    name, sources = normalize_key(ref.get('ten') or ''), set(_kept(ref.get('nguon') or []))
    return {c['id'] for _, _, c in runs if c.get('moi') and name and sources & set(c.get('nguon') or [])
            and normalize_key((c.get('sau') or {}).get('ten') or '') == name}


def _told_once(steps: list[dict], log: list[dict]) -> list[dict]:
    """Work is made once. Written down again (a message of the channel and a request to the assistant for the same work)
    and merged, by the system, the later step says so ('trung') with only the values it said otherwise, and the
    system's merge has no step of its own. Both are in the log for good, so every rebuild would tell them again."""
    made, now, again = False, {}, set()
    for step in steps:
        if step['tao'] and made:
            step['tao'], step['trung'] = False, True
            step['thay_doi'] = [c for c in step['thay_doi'] if now.get(c['truong']) != c['sau']]
            again.add(step['id'])
        made = made or step['tao']
        now.update({c['truong']: c['sau'] for c in step['thay_doi']})
    told = set()
    for edit in log:
        if edit.get('action') == 'gop' and edit.get('via') == 'tracker':
            both = [edit.get('item_ref') or {}, (edit.get('fields') or {}).get('vao_ref') or {}]
            if again & {s for ref in both for s in ref.get('nguon') or []}:
                told.add(edit['id'])
    return [s for s in steps if s['id'] not in told]


async def story(channel_id: str, item: WorkItem, work: ProjectState) -> dict:
    """The item from its first message to now: {'buoc': the steps, oldest first, 'gia_tri': {field: {'buoc': the step
    its value of now comes from, 'ngay'}}}. A step is a message of the channel ('tin', with its text, its files and the
    table rows read), a change by hand ('sua'), or a change whose source is not known ('khac'), with what it changed
    ('thay_doi': [{truong, truoc, sau}]; 'tao': the work was made there; 'trung': written down again there, _told_once)."""
    from open_webui.models.files import Files
    from open_webui.tracker import edits, media, team
    from open_webui.tracker.config import TRACKER_TIMEZONE
    from open_webui.tracker.prompts import format_time, get_tz
    from open_webui.tracker.service import _readable

    zone = get_tz(TRACKER_TIMEZONE)
    runs, log = await _runs(channel_id), await edits.history(channel_id, limit=5000)
    # The item, and what was merged into it, by a run or by an edit, however many times over.
    joined: dict[str, set[str]] = {}
    for _, _, change in runs:
        joined.setdefault(change['id'], set()).update(change.get('gop') or [])
    for edit in log:
        if edit.get('action') == 'gop' and edit.get('item_id'):
            fields = edit.get('fields') or {}
            gone = {edit['item_id'], *_made_again(runs, edit.get('item_ref') or {})}
            for kept in {fields.get('vao'), *_made_again(runs, fields.get('vao_ref') or {})}:
                joined.setdefault(kept, set()).update(gone)
    ids, todo = {item.id}, [item.id]
    while todo:
        new = joined.get(todo.pop(), set()) - ids
        ids |= new
        todo += new
    lines = await timeline(channel_id, item, work, runs=runs, log=log, ids=ids)

    known: list[str] = []
    orders = [_kept(item.nguon), *(_kept(v) for v in item.bang_chung.values())]
    for _, _, change in runs:
        if change['id'] in ids:
            dropped = set(change.get('bo') or [])
            known = [s for s in known if s not in dropped] + (change.get('nguon') or [])
            orders += [change.get('nguon') or [], *(change.get('tu') or {}).values()]
    # In order: what an item had before the runs kept sources comes first.
    known = _kept([*known, *orders[0], *(s for order in orders[1:1 + len(item.bang_chung)] for s in order)])
    files_of, rows_of = _attached(orders)
    messages = await _messages(channel_id, [s for s in known if s.startswith('msg:')])
    names = await team._names([m.user_id for m in messages.values() if m.user_id], channel_id)
    wanted = {f[5:] for m, files in files_of.items() if m in messages for f in files}
    stored = {f.id: f for f in await Files.get_files_by_ids(list(wanted))} if wanted else {}

    steps: dict[str, dict] = {}
    for source in known:
        message = messages.get(source)
        if message is None:
            continue  # a file or a row (told with its message), or a message deleted since
        sent = format_time(message.created_at, zone)
        carried = {media._file_id(f): f for f in (message.data or {}).get('files') or [] if isinstance(f, dict)}
        text = _readable(message.content or '').strip()
        steps[source] = {
            'id': source, 'loai': 'tin', 'ngay': sent[:10], 'gio': sent[11:16], 'luc': message.created_at,
            'nguoi': names.get(message.user_id), 'tao': False, 'thay_doi': [],
            'tin': message.id, 'tra_loi': message.parent_id, 'noi_dung': text[:MESSAGE_CHARS],
            'con_nua': len(text) > MESSAGE_CHARS,
            'tep': [{'id': f[5:], 'ten': (carried.get(f[5:]) or {}).get('name') or stored[f[5:]].filename,
                     'dong': list({(p['bang'], p['muc']): p for p in map(_place, rows_of.get(f, []))}.values())}
                    for f in files_of.get(source, []) if f[5:] in stored],
        }

    def step(line: dict) -> dict:
        """The step of a change by hand, or of one whose source is not known."""
        key = line.get('id') or f'{line["loai"]}:{line["ngay"]}:{line["luc"]}'
        hand = bool(line.get('id'))
        return steps.setdefault(key, {
            'id': key, 'loai': 'sua' if hand else 'khac', 'ngay': line['ngay'], 'luc': line['luc'],
            'gio': format_time(line['luc'], zone)[11:16] if hand else '', 'nguoi': line.get('nguoi'),
            'qua': line.get('qua'), 'tao': False, 'thay_doi': [], 'tep': [], 'noi_dung': line.get('noi_dung') or ''})

    def latest(sources: list[str]) -> Optional[dict]:
        said = [steps[s] for s in sources if s in steps and steps[s]['loai'] == 'tin']
        return max(said, key=lambda s: s['luc'], default=None)

    for line in lines:
        hand = bool(line.get('id'))
        if hand:
            step(line)
        # A value nobody stated (the status work starts with) goes with the message that made the work; a changed one with
        # the only message the run read about it, else its source is not known.
        read = [steps[s] for s in line.get('nguon') or [] if s in steps]
        backing = min(read, key=lambda s: s['luc']) if read and (line['loai'] == 'tao' or len(read) == 1) else None
        for field, value in line['sau'].items():
            before = line['truoc'].get(field)
            if before == value or (value is None and before is None):
                continue
            at = step(line) if hand else latest((line.get('tu') or {}).get(field) or []) or backing or step(line)
            if field != 'ten' or line['loai'] != 'tao':
                at['thay_doi'].append({'truong': field, 'truoc': before, 'sau': value})
        if line['loai'] == 'tao':
            first = read
            if not hand and not first:  # made before the runs kept sources: the first message of that day, if known
                first = [s for s in steps.values() if s['loai'] == 'tin' and s['ngay'] == line['ngay']]
            (min(first, key=lambda s: s['luc']) if first else step(line))['tao'] = True

    # What was merged into it and is gone from the list was made from its own messages.
    for _, _, change in runs:
        read = [steps[s] for s in change.get('nguon') or [] if s in steps]
        if change['id'] == item.id or change['id'] not in ids or not change.get('moi') or not read:
            continue
        at = min(read, key=lambda s: s['luc'])
        at['tao'] = True
        told = {c['truong'] for c in at['thay_doi']}
        at['thay_doi'] += [{'truong': f, 'truoc': None, 'sau': v} for f, v in (change.get('sau') or {}).items()
                           if f != 'ten' and f not in told and v is not None]

    ordered = sorted(steps.values(), key=lambda s: (s['ngay'] or '', s['loai'] == 'khac' and not s['tao'], s['luc']))
    ordered = _told_once(ordered, log)
    values = {}
    for field in FIELDS:
        if field == 'ten' or _value(item, field) is None:
            continue
        sources = value_sources(item, field)
        at = next((s for s in reversed(sources) if s in steps and steps[s]['loai'] == 'sua'), None)
        message = latest(sources)
        values[field] = {'buoc': at or (message['id'] if message else None), 'ngay': item.moc.get(field)}
    for one in ordered:
        one.pop('luc')
    return {'buoc': ordered, 'gia_tri': values}


async def timeline(channel_id: str, item: WorkItem, work: ProjectState, runs: Optional[list] = None,
                   log: Optional[list[dict]] = None, ids: Optional[set[str]] = None) -> list[dict]:
    """The item's changes (ids: its own and those of the items merged into it), oldest first:
    [{ngay, loai: 'tao' | 'doi' | 'sua' | 'ghi_nhan', truoc, sau, nguoi, qua, noi_dung}]. 'ghi_nhan': a value it has now whose change was not kept."""
    from open_webui.tracker import edits
    from open_webui.tracker.config import TRACKER_TIMEZONE
    from open_webui.tracker.prompts import format_time, get_tz

    zone = get_tz(TRACKER_TIMEZONE)
    lines: list[dict] = []
    created = False
    for ran, read, change in runs if runs is not None else await _runs(channel_id):
        if change.get('id') != item.id:
            continue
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
                          'sau': {f: change['sau'][f] for f in fields},
                          'tu': {f: s for f, s in (change.get('tu') or {}).items() if f in fields},
                          'nguon': change.get('nguon') or []})
        created = created or bool(change.get('moi'))

    # An edit keeps the id the item had then; after a rebuild it is found by its sources and name, as when it is
    # applied again.
    for edit in log if log is not None else await edits.history(channel_id, limit=5000):
        fields = edit.get('fields') or {}
        merged_here = edit.get('action') == 'gop' and fields.get('vao') in (ids or {item.id})
        ours = merged_here or edit.get('item_id') in (ids or ())
        about = None if ours else edits.locate(work, edit)
        if not ours and (about is None or about.id != item.id):
            continue
        action = edit.get('action')
        lines.append({
            'ngay': edit.get('day'), 'luc': edit['created_at'], 'loai': 'tao' if action == 'them' else 'sua',
            'truoc': {f: v for f, v in (edit.get('before') or {}).items() if f in FIELDS and f in fields},
            'sau': {f: v for f, v in fields.items() if f in FIELDS} if action in ('sua', 'sua_cho', 'them') else {},
            'id': edit['id'], 'nguoi': edit.get('user_name') or None, 'qua': edit.get('via'),
            # In words, when no field shown here says what was done (its code, its details, a merge, closing it).
            'noi_dung': None if action == 'them' or (action in ('sua', 'sua_cho') and set(fields) & set(FIELDS))
            else edit.get('text'),
        })
        created = created or action == 'them'

    told = {f for line in lines for f in line['sau']}
    left: dict[str, dict] = {}
    for field in FIELDS:
        if field != 'ten' and field not in told and _value(item, field) is not None:
            left.setdefault(item.moc.get(field) or item.tao_luc or item.cap_nhat_luc or '', {})[field] = _value(item, field)
    if not created and item.tao_luc:
        lines.append({'ngay': item.tao_luc, 'luc': 0, 'loai': 'tao', 'truoc': {}, 'sau': left.pop(item.tao_luc, {})})
        lines[-1]['tu'] = {f: value_sources(item, f) for f in lines[-1]['sau']}
    lines += [{'ngay': day, 'luc': 1, 'loai': 'ghi_nhan', 'truoc': {}, 'sau': values,
               'tu': {f: value_sources(item, f) for f in values}} for day, values in left.items()]
    return sorted(lines, key=lambda line: (line['ngay'] or '', line['loai'] != 'tao', line['luc']))
