"""What messages change follows the channel's level, as changes by hand do (edits.allows).

At the 'moi_nguoi' level (the default) everyone in the channel may change any work, so whatever a message says is
applied, as it always was. At a stricter level a message is still read, but what it changes is applied only when its
sender may make that change by hand; otherwise it waits for a manager on the waiting list:

- a new work item (also a waiting entry or a closed item a message brought back) leaves the progress as a waiting
  entry with all it was read with; "Duyệt" adds it, as for any waiting entry;
- changed values of an open item (name, owners, status and progress, deadline, blocker) go back to what they were,
  and a waiting entry "Đề nghị sửa «item»: …" keeps the new values (PendingItem.de_nghi_sua); "Duyệt" applies them as
  a change by hand of the manager (edits.resolve_pending).

The change is compared after the update has been applied (values as the tracker would store them: statuses, dates,
owners matched to accounts); who said it comes from the sources of the new values (WorkItem.bang_chung, nguon), the
messages of this call and the files attached to them. A change no message or file of the call is a source of (roles
declared in the channel, an item code merged) is not a person's change and is kept. Several senders: kept when one of
them may make it. Only who sent what is compared, never what the words mean.
"""

import copy
import logging
from dataclasses import dataclass, field
from types import SimpleNamespace
from typing import Optional

from open_webui.tracker.schema import PendingItem, WorkItem, new_item_id, to_review

log = logging.getLogger(__name__)

# Fields changed together, by the field a change by hand names (edits.FIELDS): restoring one restores them all.
GROUPS = {
    'ten': ('ten', 'nhan'),
    'phu_trach': ('phu_trach', 'phu_trach_ids', 'phu_trach_links', 'chua_giao', 'nhom', 'ben_ngoai', 'doi_nhom'),
    'trang_thai': ('trang_thai', 'tien_do', 'hoan_thanh_luc'),
    'bat_dau': ('bat_dau',),
    'han': ('han', 'han_gio'),
    'vuong_mac': ('vuong_mac',),
    'ma': ('ma',),
}
# The values people see of each group: a change of only the others (an account linked to a name, the team label)
# is not a change anyone asked for.
VISIBLE = {'ten': ('ten',), 'phu_trach': ('phu_trach',), 'trang_thai': ('trang_thai', 'tien_do'),
           'bat_dau': ('bat_dau',), 'han': ('han', 'han_gio'), 'vuong_mac': ('vuong_mac',), 'ma': ('ma',)}
# The keys of WorkItem.bang_chung / moc that say where each group's values came from.
EVIDENCE = {'ten': ('ten',), 'phu_trach': ('phu_trach',), 'trang_thai': ('trang_thai', 'tien_do'),
            'bat_dau': ('bat_dau',), 'han': ('han',), 'vuong_mac': ('vuong_mac',), 'ma': ('ma',)}
# The fields of a change by hand (edits.set_fields) each group is applied with.
EDIT_FIELDS = {
    'ten': ('ten',),
    'phu_trach': ('phu_trach', 'phu_trach_ids', 'phu_trach_links'),
    'trang_thai': ('trang_thai', 'tien_do'),
    'bat_dau': ('bat_dau',),
    'han': ('han', 'han_gio'),
    'vuong_mac': ('vuong_mac',),
    'ma': ('ma',),
}
WHAT = {'ten': 'đổi tên', 'phu_trach': 'đổi người phụ trách', 'trang_thai': 'đổi trạng thái / tiến độ',
        'bat_dau': 'đổi ngày bắt đầu', 'han': 'đổi hạn', 'vuong_mac': 'đổi vướng mắc', 'ma': 'gắn mã việc'}


@dataclass
class Senders:
    """Who sent the messages (and the files on them) of one call, and what each may do at the channel's level."""

    level: str
    by_source: dict[str, str] = field(default_factory=dict)  # 'msg:<id>' / 'file:<id>' -> user id
    rights: dict[str, tuple[bool, bool]] = field(default_factory=dict)  # user id -> (admin, manager)
    names: dict[str, str] = field(default_factory=dict)
    # The SLA is on from this day (tracker.sla): a deadline overdue on `day` (the day of the messages) is a manager's to move.
    due_from: Optional[str] = None
    day: str = ''

    def may(self, user_id: str, action: str, item: Optional[WorkItem] = None, fields: Optional[dict] = None) -> bool:
        from open_webui.tracker.edits import allows
        from open_webui.tracker.sla import due_locked

        admin, manager = self.rights.get(user_id, (False, False))
        if action == 'sua' and 'han' in (fields or {}) and not (admin or manager) and due_locked(item, self.day, self.due_from):
            return False
        return allows(self.level, admin=admin, manager=manager, user_id=user_id, action=action, item=item, fields=fields)

    def who(self, user_ids) -> str:
        return ', '.join(self.names.get(u) or 'người gửi' for u in dict.fromkeys(user_ids))


def checked(level: Optional[str], due_from: Optional[str] = None) -> bool:
    """Whether messages are checked at this level ('moi_nguoi': everyone may change everything, but the deadline of
    overdue work while the SLA is on: due_from, sla.lock_start)."""
    return bool(level) and (level != 'moi_nguoi' or bool(due_from))


async def senders(channel, level: str, messages: list) -> Senders:
    """The senders of these messages (Message rows) and of the files attached to them, with their rights."""
    from open_webui.models.users import Users
    from open_webui.tracker import sla, team
    from open_webui.tracker.service import _attached_file_ids

    result = Senders(level=level, due_from=await sla.lock_start(channel.id))
    for message in messages:
        user_id = getattr(message, 'user_id', None)
        if not user_id or (message.meta or {}).get('model_id'):
            continue
        result.by_source[f'msg:{message.id}'] = user_id
        for file_id in _attached_file_ids(message):
            result.by_source.setdefault(f'file:{file_id}', user_id)
    ids = sorted(set(result.by_source.values()))
    users = {u.id: u for u in await Users.get_users_by_user_ids(ids)} if ids else {}
    for user_id in ids:
        user = users.get(user_id)
        role = getattr(user, 'role', None) or 'user'
        result.names[user_id] = getattr(user, 'name', None) or ''
        manager = await team.can_manage(channel, SimpleNamespace(id=user_id, role=role))
        result.rights[user_id] = (role == 'admin', manager)
    return result


async def add_users(channel, people: Senders, user_ids) -> None:
    """Rights and names of these users too (people who added items outside the messages)."""
    from open_webui.models.users import Users
    from open_webui.tracker import team

    ids = sorted(set(u for u in user_ids if u and u not in people.rights))
    users = {u.id: u for u in await Users.get_users_by_user_ids(ids)} if ids else {}
    for user_id in ids:
        user = users.get(user_id)
        role = getattr(user, 'role', None) or 'user'
        people.names[user_id] = getattr(user, 'name', None) or ''
        people.rights[user_id] = (role == 'admin', await team.can_manage(channel, SimpleNamespace(id=user_id, role=role)))


def merge_guard(people: Senders, added_by: dict[str, str], day: str):
    """For the gate for new items (tracker.gate): a new item merged into an item already there brings its values
    (deadline, owners, status) to that item. Its senders (the messages and files it came from, or who added it
    outside them: added_by) must be allowed to make that change by hand; otherwise only its sources and details are
    merged and the values wait for a manager as a proposed change. Returns guard(kept, item) -> None (merge it all)
    or the waiting entry."""
    from open_webui.tracker.dedupe import merge

    people.day = day

    def guard(kept: WorkItem, item: WorkItem) -> Optional[dict]:
        users = [people.by_source[s] for s in item.nguon if s in people.by_source]
        if item.id in added_by:
            users.append(added_by[item.id])
        users = list(dict.fromkeys(users))
        if not users:
            return None
        after = kept.model_copy(deep=True)
        merge(after, item.model_copy(deep=True))
        groups = [g for g, attrs in VISIBLE.items() if any(getattr(after, a) != getattr(kept, a) for a in attrs)]
        refused = [g for g in groups
                   if not any(people.may(u, 'sua', kept, {EDIT_FIELDS[g][0]: getattr(after, EDIT_FIELDS[g][0])})
                              for u in users)]
        if not refused:
            return None
        return _proposal(kept, after, groups, users, people, day)

    return guard


def owners_of(item: WorkItem, people: Senders, sender: str) -> list[str]:
    """Who a new item is given to, as ids for the rule of adding work (edits.allows: at the 'thanh_vien' level a member
    adds work only for themselves): the accounts it is linked to; an owner not linked yet counts as the sender only
    when it is the sender's own name, a team as someone else. A member who gives work to others through a message
    waits for a manager, as through the panel or the assistant."""
    from open_webui.tracker.schema import normalize_key

    ids = list(dict.fromkeys([*(item.phu_trach_ids or []), *(item.phu_trach_links or {}).values()]))
    linked = set((item.phu_trach_links or {}).keys())
    own = normalize_key(people.names.get(sender) or '')
    for name in item.phu_trach or []:
        if name in linked:
            continue
        ids.append(sender if own and normalize_key(name) == own else f'ten:{name}')
    if item.nhom:
        ids.append(f'nhom:{item.nhom}')
    return list(dict.fromkeys(ids))


def _sent_by(item: WorkItem, keys: tuple, people: Senders, old: Optional[WorkItem] = None) -> list[str]:
    """The senders of this call that the item's values for these evidence keys come from; else (no evidence kept for
    them) those of the sources this call added to the item."""
    found = [people.by_source[s] for k in keys for s in item.bang_chung.get(k) or [] if s in people.by_source]
    if not found:
        added = [s for s in item.nguon if not old or s not in old.nguon]
        found = [people.by_source[s] for s in added if s in people.by_source]
    return list(dict.fromkeys(found))


def _proposal(old: WorkItem, new: WorkItem, groups: list[str], users: list[str], people: Senders, day: str) -> dict:
    from open_webui.tracker.edits import LABELS, LEVEL_WORDS, _shown

    fields: dict = {}
    for group in groups:
        for name in EDIT_FIELDS[group]:
            fields[name] = copy.deepcopy(getattr(new, name))
    shown = [f'{LABELS[f]} {_shown(f, getattr(old, f))} → {_shown(f, v)}' for f, v in fields.items()
             if f in LABELS and getattr(old, f) != v]
    sources = [s for s in new.nguon if s in people.by_source and people.by_source[s] in users and s.startswith('msg:')]
    data = old.model_dump()
    for group in groups:
        for name in GROUPS[group]:
            data[name] = copy.deepcopy(getattr(new, name))
    entry = PendingItem(**{
        **data,
        'id': new_item_id(),
        'ten': f'Đề nghị sửa «{old.ten}»: ' + '; '.join(shown),
        'nguon': [],
        'phu_trach': [],
        'phu_trach_ids': [],
        'phu_trach_links': {},
        'tin_lien_quan': sources[-5:],
        'phu_trach_doc_duoc': list(new.phu_trach),
        'cap_nhat_luc': day,
        'ly_do': (f'{people.who(users)} đề nghị đổi hạn khi việc đã quá hạn: quản lý kênh duyệt thì mới áp dụng, hạn cũ vẫn có hiệu lực.'
                  if groups == ['han'] and people.level in ('', 'moi_nguoi') else
                  f'Tin của {people.who(users)}: không có quyền ' + ', '.join(WHAT[g] for g in groups)
                  + f' ở mức "{LEVEL_WORDS.get(people.level, people.level)}". Duyệt để áp thay đổi.'),
        'de_nghi_sua': {'id': old.id, 'ten': old.ten, 'fields': fields},
    })
    return entry.model_dump()


def gate(state, before: dict[str, WorkItem], people: Senders, day: str) -> list[dict]:
    """Take out of the state what this call's messages changed without the right to; return the waiting entries.
    before: the open items by id as they were before the call was applied."""
    from open_webui.tracker.edits import LEVEL_WORDS

    people.day = day
    waiting: list[dict] = []
    kept = []
    for item in state.hang_muc:
        old = before.get(item.id)
        if old is None:
            users = [people.by_source[s] for s in item.nguon if s in people.by_source]
            if users and not any(people.may(u, 'them', fields={'phu_trach_ids': owners_of(item, people, u)})
                                 for u in users):
                reason = (f'Tin của {people.who(users)}: không có quyền thêm việc ở mức '
                          f'"{LEVEL_WORDS.get(people.level, people.level)}". Duyệt để đưa vào tiến độ.')
                waiting.append(to_review(item, reason))
                log.info('Tracker: new item "%s" waits, its senders may not add work', item.ten)
                continue
            kept.append(item)
            continue
        refused: list[str] = []
        refused_by: list[str] = []
        for group, attrs in VISIBLE.items():
            if all(getattr(item, a) == getattr(old, a) for a in attrs):
                continue
            users = _sent_by(item, EVIDENCE[group], people, old)
            fields = {EDIT_FIELDS[group][0]: getattr(item, EDIT_FIELDS[group][0])}
            if users and not any(people.may(u, 'sua', old, fields) for u in users):
                refused.append(group)
                refused_by += users
        if refused:
            changed = item.model_copy(deep=True)
            for group in refused:
                for attr in GROUPS[group]:
                    setattr(item, attr, copy.deepcopy(getattr(old, attr)))
                for key in EVIDENCE[group]:
                    for store in ('bang_chung', 'moc'):
                        values = getattr(item, store)
                        if key in getattr(old, store):
                            values[key] = copy.deepcopy(getattr(old, store)[key])
                        else:
                            values.pop(key, None)
            waiting.append(_proposal(old, changed, refused, list(dict.fromkeys(refused_by)), people, day))
            log.info('Tracker: changes of "%s" (%s) wait, their senders may not make them', item.ten, ', '.join(refused))
        kept.append(item)
    state.hang_muc = kept
    return waiting


def proposal_of(entry) -> Optional[dict]:
    """The change a waiting entry proposes for an open item ({'id', 'ten', 'fields'}), None for other entries."""
    value = entry.get('de_nghi_sua') if isinstance(entry, dict) else getattr(entry, 'de_nghi_sua', None)
    return value if isinstance(value, dict) and value.get('id') else None
