"""Many work item changes at once, from the assistant (a list the user sent: an Excel or CSV file, a pasted table).

The assistant reads the list and passes every row in one call (tracker.tools.update_project_work_batch). Code then
sorts each row, by exact values only:

- 'bo_qua'   not saved: no project (channel) given or one the user did not write (in their messages or files), a project the user cannot see or that names several channels,
             in a channel chat a project other than this channel, a value that is not valid, an owner who is not a
             member, nothing to change, no right to make the change (edits.can_edit);
- 'cap_nhat' the item is named exactly (its id, or its exact name in that project): changed as the row says
             (update, close, cancel, delete), nothing is asked about it;
- 'tao_moi'  a new item (new: true, or action add): added, shown as new;
- 'can_chon' the item was not found exactly, or a "new" item already exists under that name: the closest items of that
             project (same words, else close in meaning) are listed for the user to choose from, or to say it is new;
             or several channels the user can see have the name given: they are listed (kenh_ung_vien) to choose one.

The first call (confirm false) returns that plan and saves nothing; the user confirms it once. The second call
(confirm true, the same rows, with the rows the user settled now naming the chosen id or new: true) saves every
'cap_nhat' and 'tao_moi' row in one go: per channel, the changes are made and announced in one message. Rows still
'can_chon' or 'bo_qua' are not saved and are reported back.
"""

import hashlib
import json
import logging
from typing import Optional

from open_webui.tracker.schema import load_state, normalize_key

log = logging.getLogger(__name__)

MAX_ROWS = 200
CANDIDATES = 3
MIN_SIMILARITY = 0.55
ACTIONS = {'update': 'sua', 'add': 'them', 'close': 'dong', 'cancel': 'huy', 'delete': 'xoa'}
STATUS_IN = {'todo': 'chua_bat_dau', 'doing': 'dang_lam', 'blocked': 'bi_chan', 'paused': 'tam_dung', 'done': 'hoan_thanh'}
WORDS = {'sua': 'cập nhật', 'them': 'tạo mới', 'dong': 'đóng', 'huy': 'hủy', 'xoa': 'xóa'}


def _text(value) -> str:
    return ' '.join(str(value if value is not None else '').split())


def _row_label(row: dict, index: int) -> str:
    return _text(row.get('row')) or str(index + 1)


def _given(row: dict) -> dict:
    """The values a row gives, as the fields of a change by hand (before checking)."""
    status = _text(row.get('status')).lower()
    given = {'ten': row.get('title'), 'bat_dau': row.get('start'), 'han': row.get('due'), 'han_gio': row.get('due_time'),
             'trang_thai': STATUS_IN.get(status, status) if status else None, 'tien_do': row.get('progress'),
             'vuong_mac': row.get('blocker')}
    # A blank name or status means "not given"; a blank deadline or blocker clears it.
    return {k: v for k, v in given.items()
            if v is not None and not (k in ('ten', 'trang_thai') and isinstance(v, str) and not v.strip())}


def exact_items(ref: str, items: list) -> list:
    """Items a reference names exactly: its id, else its exact name (accents and case aside)."""
    ref = _text(ref).lstrip('#')
    if not ref:
        return []
    by_id = [i for i in items if i.id == ref]
    return by_id or [i for i in items if normalize_key(i.ten) == normalize_key(ref)]


async def similar_items(ref: str, items: list, limit: int = CANDIDATES) -> list:
    """The items closest to a reference that names none exactly: those with all its words first, then the closest in
    meaning (the embedding model), above a floor."""
    from open_webui.tracker import relevance
    from open_webui.utils.search_words import matches_all, query_words

    words = query_words(ref)
    found = [i for i in items if words and matches_all(words, i.ten or '')][:limit]
    if len(found) < limit and items:
        try:
            scores = await relevance.item_scores([i.ten or '' for i in items], [ref])
        except Exception:
            scores = None
        if scores:
            ranked = sorted(zip(scores, range(len(items))), reverse=True)
            for score, index in ranked:
                if len(found) >= limit or score < MIN_SIMILARITY:
                    break
                if items[index] not in found:
                    found.append(items[index])
    return found


async def describe_channels_for(candidates: list[dict], ref: str) -> list[dict]:
    """The same-name channels with whether each has this row's item (the description was made without it)."""
    from open_webui.tracker.models import Trackers

    if not ref:
        return candidates
    out = []
    for entry in candidates:
        row = await Trackers.get_state(entry['id'])
        items = load_state(row.state if row else None).hang_muc
        out.append({**entry, 'co_viec': bool(exact_items(ref, items))})
    return out


def _brief(item) -> dict:
    return {'id': item.id, 'ten': item.ten, **({'han': item.han} if item.han else {}),
            **({'phu_trach': item.phu_trach} if item.phu_trach else {})}


async def _owners(channel, names: list) -> tuple[dict, list[str]]:
    from open_webui.tracker import edits
    from open_webui.tracker.people import channel_people, match_person

    people = await channel_people(channel)
    ids, unknown = [], []
    for name in names:
        person = match_person(str(name), people)
        (ids.append(person) if person else unknown.append(str(name)))
    if unknown:
        return {}, unknown
    return await edits.owner_fields(channel.id, ids), []


async def plan(rows: list[dict], user, user_id: str, chat_id: Optional[str], evidence: Optional[str] = None,
               from_file: Optional[list] = None) -> list[dict]:
    """Each row with its outcome ('cap_nhat' | 'tao_moi' | 'can_chon' | 'bo_qua') and what is needed to save it.
    evidence: what the user wrote and the files they sent (tools.user_evidence); a channel not in it is not saved.
    from_file: the items the tracker already wrote from the file the rows were read from; a "new" row is then one of
    them unless the user said it is new (force_new), so it is chosen among them instead of being added again."""
    from open_webui.tracker import edits, projects
    from open_webui.tracker.models import Trackers
    from open_webui.tracker.tools import _accessible_channels, _resolve_project, named_by_user
    from open_webui.utils.chat_id import CHANNEL_CHAT_ID_PREFIX

    in_channel = str(chat_id or '').startswith(CHANNEL_CHAT_ID_PREFIX)
    here = (await _accessible_channels(user_id, chat_id))[0] if in_channel else None
    channels: dict[str, tuple] = {}
    out = []
    for index, row in enumerate(rows):
        row = row if isinstance(row, dict) else {}
        label = _row_label(row, index)
        entry = {'dong': label}

        def skip(reason: str, **more) -> None:
            out.append({**entry, 'ket_qua': 'bo_qua', 'ly_do': reason, **more})

        project = _text(row.get('project'))
        if here is not None:
            # In a channel chat the channel is this one; a row naming another channel is not saved here.
            if project and project != here.id and normalize_key(project) != normalize_key(here.name):
                skip(f'Thuộc kênh "{project}", không phải kênh này; cập nhật trong kênh đó.')
                continue
            channel = here
        else:
            if not project:
                skip('Không có kênh (dự án): bắt buộc phải có kênh mới được cập nhật.')
                continue
            if project not in channels:
                channel, error = await _resolve_project(project, user_id, chat_id)
                channels[project] = (channel, error)
            channel, error = channels[project]
            if channel is None and error and json.loads(error).get('code') == 'same_name_channels':
                # Several channels of that name: the user picks one (then the row names it by id).
                ref = _text(row.get('item')) or _text(row.get('title'))
                found = await describe_channels_for(json.loads(error)['candidates'], ref)
                out.append({**entry, 'ket_qua': 'can_chon', 'ten': ref,
                            'ly_do': f'Có nhiều kênh cùng tên "{project}": chọn kênh (project = id của kênh).',
                            'kenh_ung_vien': found})
                continue
            if channel is not None and not named_by_user(channel, evidence, (await projects.codes_of([channel.id])).get(channel.id)):
                skip(f'Kênh "{channel.name}" không có trong tin nhắn hay file của người dùng: người dùng phải tự nêu kênh.')
                continue
            if channel is None:
                data = json.loads(error) if error else {}
                skip(f'Không xác định được kênh "{project}"' + (': khớp nhiều kênh' if data.get('candidates') else ': không tìm thấy'),
                     **({'kenh_ung_vien': data['candidates']} if data.get('candidates') else {}))
                continue
        entry['kenh'] = channel.name
        state_row = await Trackers.get_state(channel.id)
        items = load_state(state_row.state if state_row else None).hang_muc

        action = _text(row.get('action')).lower() or ('add' if row.get('new') else 'update')
        kind = ACTIONS.get(action)
        if kind is None:
            skip(f'Thao tác "{action}" không hợp lệ (update, add, close, cancel, delete).')
            continue
        if row.get('new'):
            kind = 'them'
        try:
            fields = edits.clean_fields(_given(row))
        except edits.EditError as e:
            skip(str(e))
            continue
        if row.get('all_members'):
            from open_webui.tracker import assign

            everyone = assign.everyone(await assign.build_context(channel), {user_id})
            if not everyone:
                skip('Kênh không có danh sách thành viên để giao cho tất cả: cần tên người phụ trách.')
                continue
            fields.update(await edits.owner_fields(channel.id, list(everyone.values())))
        elif row.get('owners'):
            owner, unknown = await _owners(channel, list(row['owners']))
            if unknown:
                skip('Không có trong thành viên kênh (hoặc trùng tên): ' + ', '.join(unknown))
                continue
            fields.update(owner)

        if kind == 'them':
            if not fields.get('ten'):
                skip('Tạo mới cần tên việc (title).')
                continue
            same = exact_items(fields['ten'], items)
            if same and not row.get('force_new'):
                out.append({**entry, 'ket_qua': 'can_chon', 'ten': fields['ten'],
                            'ly_do': 'Đã có việc cùng tên trong kênh: cập nhật việc đó (item = id) hay vẫn tạo mới (force_new)?',
                            'ung_vien': [_brief(i) for i in same[:CANDIDATES]]})
                continue
            if not await edits.can_edit(channel, user, 'them', None, fields):
                skip('Không có quyền tạo việc trong kênh này.')
                continue
            if from_file and not row.get('force_new'):
                close = await similar_items(fields['ten'], from_file) or from_file
                out.append({**entry, 'ket_qua': 'can_chon', 'ten': fields['ten'],
                            'ly_do': 'Tệp này đã được hệ thống đọc và ghi thành việc: dòng này là việc nào trong số đó '
                                     '(item = id) thì cập nhật việc đó; chỉ khi chắc là việc mới mới force_new.',
                            'ung_vien': [_brief(i) for i in close[:CANDIDATES]]})
                continue
            near = [] if row.get('force_new') else await similar_items(fields['ten'], items)
            out.append({**entry, 'ket_qua': 'tao_moi', 'ten': fields['ten'], '_channel': channel, '_kind': kind,
                        '_fields': fields, '_new_confirmed': bool(row.get('force_new')),
                        **({'viec_gan_giong': [_brief(i) for i in near[:CANDIDATES]]} if near else {})})
            continue

        ref = _text(row.get('item')) or _text(row.get('title'))
        if not ref:
            skip('Không có tên hoặc id việc cần cập nhật.')
            continue
        found = exact_items(ref, items)
        if len(found) != 1:
            near = found or await similar_items(ref, items)
            out.append({**entry, 'ket_qua': 'can_chon', 'ten': ref,
                        'ly_do': ('Nhiều việc cùng tên' if found else 'Không tìm thấy chính xác việc này')
                                 + ': chọn việc đúng (item = id) hoặc tạo mới (new).',
                        'ung_vien': [_brief(i) for i in near[:CANDIDATES]]})
            continue
        target = found[0]
        if kind == 'sua':
            if 'ten' in fields and not row.get('item'):
                fields.pop('ten')  # the title only named the item
            if not fields:
                skip('Không có giá trị nào để cập nhật.', ten=target.ten)
                continue
        if not await edits.can_edit(channel, user, kind, target, fields if kind == 'sua' else None):
            skip(f'Không có quyền {WORDS[kind]} việc này.', ten=target.ten)
            continue
        out.append({**entry, 'ket_qua': 'cap_nhat', 'ten': target.ten, 'thao_tac': WORDS[kind], '_channel': channel,
                    '_kind': kind, '_item': target.id, '_fields': fields,
                    **({'thay_doi': _changes(target, fields)} if kind == 'sua' else {})})
    return out


def _changes(item, fields: dict) -> str:
    from open_webui.tracker.edits import LABELS, _shown

    return '; '.join(f'{LABELS[f]} {_shown(f, getattr(item, f, None))} → {_shown(f, v)}' for f, v in fields.items()
                     if f in LABELS and getattr(item, f, None) != v) or 'không đổi'


def key_of(rows: list[dict]) -> str:
    """The same list of changes gives the same key (the request and its confirmation, chat_edits)."""
    return 'lo:' + hashlib.sha1(json.dumps(rows, sort_keys=True, ensure_ascii=False, default=str).encode()).hexdigest()[:12]


async def apply(planned: list[dict], user, chat_id: Optional[str]) -> list[dict]:
    """Save the 'cap_nhat' and 'tao_moi' rows; per channel the changes are announced in one message. Returns each
    saved row with what was done, or why it failed."""
    from open_webui.tracker import edits

    by_channel: dict[str, list[dict]] = {}
    for entry in planned:
        if entry['ket_qua'] in ('cap_nhat', 'tao_moi'):
            by_channel.setdefault(entry['_channel'].id, []).append(entry)
    results = []
    for channel_id, entries in by_channel.items():
        logged: list[dict] = []
        closing: dict[str, list[dict]] = {}
        for entry in entries:
            kind = entry['_kind']
            try:
                if kind == 'them':
                    edit = await edits.add_item(channel_id, entry['_fields'], user=user, via='chat', chat_id=chat_id,
                                                notify=False, confirmed_new=entry.get('_new_confirmed', False))
                    logged.append(edit)
                    results.append({'dong': entry['dong'], 'kenh': entry['kenh'], 'da_lam': edits.describe(edit)})
                elif kind == 'sua':
                    edit = await edits.edit_item(channel_id, entry['_item'], entry['_fields'], user=user, via='chat',
                                                 chat_id=chat_id, notify=False)
                    if edit:
                        logged.append(edit)
                    results.append({'dong': entry['dong'], 'kenh': entry['kenh'],
                                    'da_lam': edits.describe(edit) if edit else f'«{entry["ten"]}» đã đúng các giá trị này'})
                else:
                    closing.setdefault(kind, []).append(entry)
            except (edits.EditError, LookupError) as e:
                results.append({'dong': entry['dong'], 'kenh': entry['kenh'], 'loi': str(e) or 'không tìm thấy việc'})
        for kind, group in closing.items():
            done = await edits.archive(channel_id, [e['_item'] for e in group], kind, user=user, via='chat',
                                       chat_id=chat_id, notify=False)
            logged += done
            ids = {e.get('item_id') for e in done}
            for entry in group:
                results.append({'dong': entry['dong'], 'kenh': entry['kenh'],
                                **({'da_lam': f'{edits.ACTION_WORDS[kind]} «{entry["ten"]}»'} if entry['_item'] in ids
                                   else {'loi': 'không làm được (việc vừa được thay đổi)'})})
        await edits.announce(channel_id, logged, user)  # one message per channel
    return results


def shown(planned: list[dict]) -> list[dict]:
    """The plan without the internal keys."""
    return [{k: v for k, v in entry.items() if not k.startswith('_')} for entry in planned]
