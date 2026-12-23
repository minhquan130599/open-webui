"""Below the 'moi_nguoi' level, what a message changes follows its sender's right (tracker.permits); the assistant's
edits in a channel are told to the tracker (tracker.chat_edits). Pure: no database, no model."""

from open_webui.tracker import chat_edits, edits, permits
from open_webui.tracker.chat_policy import project_work_chat_policy
from open_webui.tracker.prompts import PromptMessage, format_message_line, get_tz
from open_webui.tracker.schema import ProjectState, WorkItem

DAY = '2026-12-14'


def _people(level: str, **rights) -> permits.Senders:
    """Senders: msg:m_<user> sent by <user>; rights user -> 'admin' | 'manager' | 'member'."""
    people = permits.Senders(level=level)
    for user, right in rights.items():
        people.by_source[f'msg:m_{user}'] = user
        people.rights[user] = (right == 'admin', right == 'manager')
        people.names[user] = user.upper()
    return people


def _item(**fields) -> WorkItem:
    base = {'id': 'i1', 'ten': 'Lắp đặt 42 điểm', 'han': '2026-12-02', 'trang_thai': 'chua_bat_dau', 'nguon': ['msg:old'],
            'phu_trach': ['Lan'], 'phu_trach_ids': ['lan'], 'phu_trach_links': {'Lan': 'lan'}}
    return WorkItem(**{**base, **fields})


def test_allows_levels():
    item = _item()
    for level, member_may_rename in (('admin', False), ('quan_ly', False), ('thanh_vien', False), ('moi_nguoi', True)):
        assert edits.allows(level, admin=True, manager=False, user_id='a', action='sua', item=item, fields={'ten': 'x'})
        assert edits.allows(level, admin=False, manager=True, user_id='m', action='huy', item=item) == (level != 'admin')
        assert edits.allows(level, admin=False, manager=False, user_id='u', action='sua', item=item,
                            fields={'ten': 'x'}) == member_may_rename
    # thanh_vien: the owner reports on their own work, nobody else's
    assert edits.allows('thanh_vien', admin=False, manager=False, user_id='lan', action='sua', item=item, fields={'han': DAY})
    assert not edits.allows('thanh_vien', admin=False, manager=False, user_id='u', action='sua', item=item, fields={'han': DAY})
    assert edits.allows('moi_nguoi', admin=False, manager=False, user_id='u', action='bo_cho')


def test_checked_only_below_everyone():
    assert not permits.checked('moi_nguoi') and not permits.checked(None)
    assert permits.checked('quan_ly') and permits.checked('thanh_vien') and permits.checked('admin')


def test_member_change_becomes_a_proposal_and_is_reverted():
    old = _item()
    new = _item(han='2026-12-15', trang_thai='dang_lam', nguon=['msg:old', 'msg:m_u'],
                bang_chung={'han': ['msg:m_u'], 'trang_thai': ['msg:m_u']}, moc={'han': DAY, 'trang_thai': DAY})
    state = ProjectState(hang_muc=[new])
    waiting = permits.gate(state, {'i1': old}, _people('quan_ly', u='member'), DAY)
    item = state.hang_muc[0]
    assert (item.han, item.trang_thai) == ('2026-12-02', 'chua_bat_dau')  # back to what it was
    assert 'han' not in item.bang_chung and 'han' not in item.moc
    assert 'msg:m_u' in item.nguon  # the message stays a source
    assert len(waiting) == 1
    proposal = permits.proposal_of(waiting[0])
    assert proposal['id'] == 'i1'
    assert proposal['fields']['han'] == '2026-12-15' and proposal['fields']['trang_thai'] == 'dang_lam'
    assert waiting[0]['ten'].startswith('Đề nghị sửa «Lắp đặt 42 điểm»:') and 'hạn 02/12/2026 → 15/12/2026' in waiting[0]['ten']
    assert waiting[0]['tin_lien_quan'] == ['msg:m_u'] and 'U' in waiting[0]['ly_do']


def test_manager_or_everyone_level_keeps_the_change():
    for level, right in (('quan_ly', 'manager'), ('moi_nguoi', 'member'), ('admin', 'admin')):
        new = _item(han='2026-12-15', nguon=['msg:old', 'msg:m_u'], bang_chung={'han': ['msg:m_u']})
        state = ProjectState(hang_muc=[new])
        assert permits.gate(state, {'i1': _item()}, _people(level, u=right), DAY) == []
        assert state.hang_muc[0].han == '2026-12-15'


def test_thanh_vien_owner_reports_but_may_not_rename():
    new = _item(ten='Lắp 40 điểm', han='2026-12-15', nguon=['msg:old', 'msg:m_lan'],
                bang_chung={'han': ['msg:m_lan'], 'ten': ['msg:m_lan']})
    state = ProjectState(hang_muc=[new])
    waiting = permits.gate(state, {'i1': _item()}, _people('thanh_vien', lan='member'), DAY)
    item = state.hang_muc[0]
    assert item.han == '2026-12-15'  # her own deadline: kept
    assert item.ten == 'Lắp đặt 42 điểm'  # renaming: waits
    assert list(permits.proposal_of(waiting[0])['fields']) == ['ten']


def test_new_item_from_a_member_waits_whole():
    state = ProjectState(hang_muc=[_item(), WorkItem(id='n1', ten='Nhận hàng đợt 2', han='2026-12-12', nguon=['msg:m_u'])])
    waiting = permits.gate(state, {'i1': _item()}, _people('quan_ly', u='member'), DAY)
    assert [i.id for i in state.hang_muc] == ['i1']
    assert waiting[0]['ten'] == 'Nhận hàng đợt 2' and waiting[0]['han'] == '2026-12-12' and not permits.proposal_of(waiting[0])
    # thanh_vien lets members add work
    state = ProjectState(hang_muc=[WorkItem(id='n1', ten='Nhận hàng đợt 2', nguon=['msg:m_u'])])
    assert permits.gate(state, {}, _people('thanh_vien', u='member'), DAY) == [] and len(state.hang_muc) == 1



def test_a_member_gives_work_through_a_message_only_to_themselves():
    """At the 'thanh_vien' level a member adds work only for themselves, through the panel, the assistant and now a
    message too: work they give to someone else, or to a team, waits for a manager."""
    own = WorkItem(id='n1', ten='Gửi báo giá', nguon=['msg:m_u'], phu_trach=['U'])  # own name, not linked yet
    linked = WorkItem(id='n2', ten='Khảo sát', nguon=['msg:m_u'], phu_trach=['U'], phu_trach_links={'U': 'u'})
    nobody = WorkItem(id='n3', ten='Chốt lịch', nguon=['msg:m_u'])
    other = WorkItem(id='n4', ten='Lắp đặt', nguon=['msg:m_u'], phu_trach=['Lan'], phu_trach_links={'Lan': 'lan'})
    unlinked = WorkItem(id='n5', ten='Nghiệm thu', nguon=['msg:m_u'], phu_trach=['Nam'])
    team = WorkItem(id='n6', ten='Báo giá', nguon=['msg:m_u'], nhom='AM')
    state = ProjectState(hang_muc=[own, linked, nobody, other, unlinked, team])
    waiting = permits.gate(state, {}, _people('thanh_vien', u='member'), DAY)
    assert [i.id for i in state.hang_muc] == ['n1', 'n2', 'n3']
    assert sorted(w['ten'] for w in waiting) == ['Báo giá', 'Lắp đặt', 'Nghiệm thu']
    # a manager gives work to anyone
    state = ProjectState(hang_muc=[other.model_copy(update={'nguon': ['msg:m_m']})])
    assert permits.gate(state, {}, _people('thanh_vien', m='manager'), DAY) == [] and len(state.hang_muc) == 1


def test_a_merge_does_not_change_work_its_sender_may_not_change():
    """The gate for new items merges a new item into the one already there: at a level that checks who may change
    what, the new item's values (deadline, owners) reach that item only when its sender may make that change; else
    only its sources are merged and the values wait as a proposed change."""
    kept = _item()  # Lan's work, deadline 02/12
    new = WorkItem(id='n1', ten='Lắp 42 điểm', han='2026-12-20', nguon=['msg:m_u'], moc={'han': '2026-12-18'},
                   tao_luc='2026-12-18')
    guard = permits.merge_guard(_people('thanh_vien', u='member'), {}, DAY)
    proposal = guard(kept, new)
    assert proposal is not None and permits.proposal_of(proposal)['fields']['han'] == '2026-12-20'
    # Lan herself, or a manager, may: merged with its values
    assert permits.merge_guard(_people('thanh_vien', lan='member'), {}, DAY)(kept, new.model_copy(update={'nguon': ['msg:m_lan']})) is None
    assert permits.merge_guard(_people('quan_ly', m='manager'), {}, DAY)(kept, new.model_copy(update={'nguon': ['msg:m_m']})) is None
    # added outside the messages: the person who added it counts
    people = _people('quan_ly', u='member')
    assert permits.merge_guard(people, {'k1': 'u'}, DAY)(kept, new.model_copy(update={'id': 'k1', 'nguon': ['edit:x']})) is not None
    # values only: the sources join, the deadline stays
    from open_webui.tracker import dedupe

    target = kept.model_copy(deep=True)
    dedupe.merge(target, new, values=False)
    assert target.han == '2026-12-02' and 'msg:m_u' in target.nguon

def test_change_nobody_of_this_call_said_is_kept():
    # a role declared in the channel replaced the owners: no message of this call is its source
    new = _item(phu_trach=['Lan', 'Minh'], nguon=['msg:old'])
    state = ProjectState(hang_muc=[new])
    assert permits.gate(state, {'i1': _item()}, _people('quan_ly', u='member'), DAY) == []
    assert state.hang_muc[0].phu_trach == ['Lan', 'Minh']


def test_one_allowed_sender_is_enough():
    new = _item(han='2026-12-15', nguon=['msg:old', 'msg:m_u', 'msg:m_boss'], bang_chung={'han': ['msg:m_u', 'msg:m_boss']})
    state = ProjectState(hang_muc=[new])
    assert permits.gate(state, {'i1': _item()}, _people('quan_ly', u='member', boss='manager'), DAY) == []


def test_ai_edit_tags_reach_the_prompt():
    meta = {'tracker_ai': [{'khoa': 'huy:i1', 'trang_thai': 'da_luu', 'noi_dung': 'hủy việc «Lắp đặt 42 điểm»'},
                           {'khoa': 'them:x', 'trang_thai': 'cho_xac_nhan', 'noi_dung': 'thêm việc «X»'},
                           {'khoa': 'bad', 'trang_thai': 'khac', 'noi_dung': 'y'}]}
    found = chat_edits.tags(meta)
    assert found == ['đã lưu vào tiến độ: hủy việc «Lắp đặt 42 điểm»', 'chờ người gửi xác nhận, chưa lưu: thêm việc «X»']
    assert chat_edits.tags(None) == [] and chat_edits.tags({}) == []
    line = format_message_line('M1', PromptMessage(id='m', created_at=1, user_name='Hà', content='Knight hủy việc lắp đặt',
                                                   asks_ai=True, ai_edits=found), get_tz('Asia/Ho_Chi_Minh'), None, 500)
    assert 'trợ lý AI đã lưu vào tiến độ: hủy việc «Lắp đặt 42 điểm»' in line and 'hỏi trợ lý AI' in line


def test_ai_edit_entry_replaces_same_key():
    entries = chat_edits._with([{'khoa': 'huy:i1', 'trang_thai': 'cho_xac_nhan', 'noi_dung': 'a'}],
                               {'khoa': 'huy:i1', 'trang_thai': 'da_luu', 'noi_dung': 'b'})
    assert entries == [{'khoa': 'huy:i1', 'trang_thai': 'da_luu', 'noi_dung': 'b'}]


def test_channel_policy_offers_the_edit_tool_when_on():
    on = project_work_chat_policy('channel:p', tracker_enabled=True, chat_edits_enabled=False, channel_edits_enabled=True)
    off = project_work_chat_policy('channel:p', tracker_enabled=True, chat_edits_enabled=False)
    assert 'update_project_work' in on and 'update_project_work' not in off


def test_archive_many_one_preview_one_change(monkeypatch):
    import asyncio
    import json
    from types import SimpleNamespace

    from open_webui.tracker import tools

    state = ProjectState(hang_muc=[WorkItem(id=f'i{n}', ten=f'Việc quá hạn {n}', han='2026-11-30') for n in range(1, 4)]
                         + [WorkItem(id='i9', ten='Việc khác')])
    tagged, archived = [], []

    async def can_edit(channel, user, action, item=None, fields=None):
        return True

    async def archive(channel_id, ids, kind, **kw):
        archived.append((kind, list(ids)))
        return [{'item_id': i, 'action': kind, 'item_ref': {'ten': f'x{i}'}} for i in ids]

    async def tag(key, status, text):
        tagged.append((key, status))

    monkeypatch.setattr(edits, 'can_edit', can_edit)
    monkeypatch.setattr(edits, 'archive', archive)
    match = SimpleNamespace(id='ch', name='Dự án A')
    refs = ['Việc quá hạn 1', 'i2', 'Việc quá hạn 3']
    preview = json.loads(asyncio.run(tools._archive_many(match, state, None, 'huy', refs, False, tag, 'channel:ch')))
    assert preview['needs_confirmation'] and '3 việc' in preview['preview'] and not archived
    done = json.loads(asyncio.run(tools._archive_many(match, state, None, 'huy', refs, True, tag, 'channel:ch')))
    assert done['ok'] and archived == [('huy', ['i1', 'i2', 'i3'])]  # one change for all
    assert tagged == [('huy:i1,i2,i3', 'cho_xac_nhan'), ('huy:i1,i2,i3', 'da_luu')]  # same key: the request is marked saved
    # one name matching several items, or none: nothing saved
    archived.clear()
    bad = json.loads(asyncio.run(tools._archive_many(match, state, None, 'huy', ['Việc quá hạn', 'không có'], True, tag, 'c')))
    assert 'error' in bad and bad['not_found'] == ['không có'] and bad['ambiguous'] and not archived


def test_notice_says_the_assistant_did_it_for_whom_and_from_where():
    origin = {'kenh': False, 'tep': ['KH tuần.xlsx'], 'chat_id': 'c1'}
    sua = {'action': 'sua', 'via': 'chat', 'yeu_cau': origin, 'item_ref': {'ten': 'Việc A'},
           'before': {'han': '2026-12-10'}, 'fields': {'han': '2026-12-20'}}
    them = {'action': 'them', 'via': 'chat', 'yeu_cau': origin, 'item_ref': {'ten': 'Việc B'}}
    assert edits.notice_text([sua], 'Lan') == ('✏️ Trợ lý AI đã sửa «Việc A»: hạn 10/12/2026 → 20/12/2026 — theo yêu '
                                               'cầu của Lan (chat riêng với trợ lý, file «KH tuần.xlsx»)')
    assert edits.notice_text([sua, them], 'Lan').startswith(
        '✏️ Trợ lý AI đã sửa 1 việc, thêm 1 việc theo yêu cầu của Lan (chat riêng với trợ lý, file «KH tuần.xlsx»):\n')
    in_channel = {**sua, 'yeu_cau': {'kenh': True, 'tep': []}}
    assert edits.notice_text([in_channel], 'Lan').endswith('— theo yêu cầu của Lan (trong kênh)')
    by_hand = {**sua, 'via': 'ui'}
    by_hand.pop('yeu_cau')
    assert edits.notice_text([by_hand], 'Lan') == '✏️ Lan đã sửa «Việc A»: hạn 10/12/2026 → 20/12/2026'


def test_origin_is_kept_with_the_edit_only_through_the_assistant():
    from open_webui.tracker import tools

    origin = tools._origin(False, 'c1', [{'name': 'KH tuần.xlsx'}, {'file': {'filename': 'Biên bản.pdf'}}, {'id': 'x'}])
    assert origin == {'kenh': False, 'tep': ['KH tuần.xlsx', 'Biên bản.pdf'], 'chat_id': 'c1'}
    token = edits.ORIGIN.set(origin)
    try:
        assert edits.ORIGIN.get()['tep'] == ['KH tuần.xlsx', 'Biên bản.pdf']
    finally:
        edits.ORIGIN.reset(token)
    assert edits.ORIGIN.get() is None


def test_the_tracker_and_the_assistant_never_write_the_same_message():
    """A message the assistant's tool acted on (tagged: saved, or waiting for the sender's yes) is not read; a message
    it is still answering is read only once the answer is done, so the tag is there (báo-cáo-1-2, 17/12/2026: the
    tracker read it first and the item was written twice). Everything else is read, those the assistant answered
    without saving too, so nothing is lost."""
    from types import SimpleNamespace as M

    from open_webui.tracker.service import (
        AI_REPLY_MAX_NS, AI_REPLY_STALE_NS, AI_REPLY_START_NS, awaiting_ai, saved_by_ai,
    )

    def msg(i, t, meta=None):
        return M(id=i, created_at=t, content='', meta=meta)

    now = 100 * AI_REPLY_MAX_NS
    assert saved_by_ai(msg('s', now, {'tracker_ai': [{'trang_thai': 'da_luu'}]}))
    # A tag that only waited for the sender does not keep the message: claims decide how long (claims.skips).
    assert not saved_by_ai(msg('w', now, {'tracker_ai': [{'trang_thai': 'cho_xac_nhan'}]}))
    assert not saved_by_ai(msg('p', now, {'asked_by': None})) and not saved_by_ai(msg('q', now))

    plain, asking, answering, answered = msg('a', now - 5), msg('b', now - 4), msg('c', now - 3), msg('d', now - 2)
    replies = {'c': [(False, now - 1)], 'd': [(True, now - 1)]}
    # 'b' calls the assistant and has no reply yet, 'c' has a reply still being written: the run stops at the first.
    assert awaiting_ai([plain, asking, answering, answered], replies, {'b'}, now) is asking
    assert awaiting_ai([plain, answering, answered], replies, set(), now) is answering
    assert awaiting_ai([plain, answered], replies, set(), now) is None  # answered: read (its tag decides)
    # A long answer (a big file) is waited for while its reply keeps changing, past the old 5 minutes.
    long = msg('l', now - 12 * 60 * 1_000_000_000)
    assert awaiting_ai([long], {'l': [(False, now - 30 * 1_000_000_000)]}, {'l'}, now) is long
    # Read anyway: a reply that stopped changing (the model failed), no reply a minute on, or too long.
    assert awaiting_ai([long], {'l': [(False, now - AI_REPLY_STALE_NS)]}, {'l'}, now) is None
    assert awaiting_ai([msg('n', now - AI_REPLY_START_NS)], {}, {'n'}, now) is None
    old = msg('o', now - AI_REPLY_MAX_NS)
    assert awaiting_ai([old], {'o': [(False, now)]}, {'o'}, now) is None


def _team(*people, owner=None, managers=(), admins=()):
    from open_webui.tracker import assign
    from open_webui.tracker.people import Person

    persons = [Person(id=p, name=p.capitalize(), email='', role='admin' if p in admins else 'user') for p in people]
    return assign.Context(people=persons, member_ids=list(people), owner_id=owner, manager_ids=set(managers),
                          admin_ids=set(admins), config={})


def test_everyone_leaves_out_sender_owner_and_admins_but_never_nobody():
    """"Tất cả thành viên": the members but the sender, the owner, managers and admins; in a channel of only the sender
    and its owner that was nobody and the item stayed unassigned (báo-cáo-1-2, 17/12/2026): then every member."""
    from open_webui.tracker import assign

    big = _team('chien', 'e', 'lan', 'nam', owner='e', admins=('chien',))
    assert set(assign.everyone(big, {'chien'}).values()) == {'lan', 'nam'}
    assert set(assign.everyone(big, {'chien'}, every_member=True).values()) == {'e', 'lan', 'nam'}, '@all'
    small = _team('chien', 'e', owner='e', admins=('chien',))
    assert set(assign.everyone(small, {'chien'}).values()) == {'chien', 'e'}
    # The tracker's reading of such a message gives the same people.
    resolved = assign.resolve({'kieu': 'ca_nhom'}, [], [assign.Source(text='x', sender_id='chien')], small)
    assert set(resolved.links.values()) == {'chien', 'e'} and not resolved.unassigned


def test_the_assistant_is_told_the_members():
    from open_webui.tracker import assign

    text = assign.members_text(_team('chien', 'e', 'lan', owner='e', managers=('lan',), admins=('chien',)))
    assert 'E (chủ kênh)' in text and 'Lan (quản lý)' in text and 'Chien (quản trị hệ thống)' in text
    assert 'all_members=true' in text
    assert assign.members_text(_team()) == ''


def test_members_text_tells_all_members_only_where_the_tool_is():
    from open_webui.tracker import assign

    team = _team('chien', 'e', owner='e')
    assert 'all_members' in assign.members_text(team) and 'all_members' not in assign.members_text(team, False)


def _fake_judge(monkeypatch, close: set, first: dict, second: dict):
    """relevance gives `close` pairs (new id, other id) a high score; the model answers `first` then `second`
    ({(kept, new): True/False}) for the pairs asked."""
    from open_webui.tracker import dedupe, relevance, schema

    asked = []

    class Scores:
        def __init__(self, rows, cols):
            self.rows, self.cols = rows, cols

        def __getitem__(self, key):
            a, b = key
            return 0.95 if (self.rows[a], self.cols[b]) in close else 0.1

    async def matrix(item_texts, pool_texts):
        return Scores([t.split('|')[0] for t in item_texts], [t.split('|')[0] for t in pool_texts])

    async def ask(channel, pairs, per_call=4):
        asked.append([(x.id, y.id) for x, y in pairs])
        book = first if len(asked) == 1 else second
        return [{'cung_viec': book.get((x.id, y.id), False)} for x, y in pairs]

    monkeypatch.setattr(relevance, '_matrix', matrix)
    monkeypatch.setattr(dedupe, '_ask', ask)
    monkeypatch.setattr(schema, 'item_text', lambda i: f'{i.id}|{i.ten}')
    return asked


def test_the_gate_merges_new_work_the_list_has_and_sends_unsure_work_to_a_manager(monkeypatch):
    """Every new item is set against the list before it stays: merged when the model says twice it is the same work,
    sent to the waiting list (with the item it may repeat) when its two answers disagree, kept when it is other work.
    An item a person or the assistant added stays when unsure; one the user said is new is not checked."""
    import asyncio

    from open_webui.tracker import gate

    items = [_item(id='a1', ten='Đi ngủ vào lúc 22h hàng ngày'), _item(id='a2', ten='Gửi báo giá CAT Lạng Sơn'),
             _item(id='n1', ten='Ngủ trước 22h'), _item(id='n2', ten='Báo giá Lạng Sơn'),
             _item(id='k1', ten='Báo giá Lạng Sơn cho Lan'), _item(id='c1', ten='Ngủ trước 22h (mới)')]
    close = {('n1', 'a1'), ('n2', 'a2'), ('k1', 'a2'), ('c1', 'a1')}
    asked = _fake_judge(monkeypatch, close, first={('a1', 'n1'): True, ('a2', 'n2'): True, ('a2', 'k1'): True},
                        second={('n1', 'a1'): True, ('n2', 'a2'): False, ('k1', 'a2'): False})
    state = ProjectState(hang_muc=items)
    merged, waiting = asyncio.run(gate.check_new('c', state, {'n1', 'n2', 'k1', 'c1'}, {}, [], None,
                                                 written_by_hand={'k1', 'c1'}, confirmed_new={'c1'}))
    assert merged == {'n1': 'a1'}
    assert [w['id'] for w in waiting] == ['n2'] and 'Có thể trùng với việc «Gửi báo giá CAT Lạng Sơn»' in waiting[0]['ly_do']
    assert [i.id for i in state.hang_muc] == ['a1', 'a2', 'k1', 'c1']  # k1 added by hand stays; c1 not asked
    assert all('c1' not in pair for call in asked for pair in call)


def test_items_added_outside_the_messages_go_through_the_gate(monkeypatch):
    """What the assistant or a person adds (and what a manager approves) after the last gate goes through it on the
    next run, even with no new message (báo-cáo-1-2: "Đi ngủ…" twice); items the user said are new are not merged."""
    import asyncio
    from types import SimpleNamespace

    from open_webui.tracker import edits as edits_log
    from open_webui.tracker import gate, service

    log = [{'action': 'sua', 'item_id': 'i1', 'created_at': 50},
           {'action': 'them', 'via': 'ui', 'item_id': 'u1', 'user_id': 'lan', 'created_at': 60},
           {'action': 'them', 'via': 'chat', 'item_id': 'i2', 'created_at': 70},
           {'action': 'them', 'via': 'chat', 'item_id': 'f1', 'moi_xac_nhan': True, 'created_at': 80},
           {'action': 'duyet_cho', 'item_id': 'd1', 'created_at': 90}]

    async def history(channel_id, item_id=None, since=0, limit=500):
        return [e for e in log if e['created_at'] > since]

    monkeypatch.setattr(edits_log, 'history', history)
    assert asyncio.run(service._added_outside('c', 0)) == ({'u1', 'i2', 'f1', 'd1'}, {'f1', 'd1'}, {'u1': 'lan'})
    assert asyncio.run(service._added_outside('c', 90)) == (set(), set(), {})

    async def level(channel_id):
        return 'moi_nguoi'

    monkeypatch.setattr(edits_log, 'edit_level', level)

    async def check_new(channel, state, new_ids, counts, answers, today=None, written_by_hand=None, confirmed_new=None,
                        guard=None):
        assert new_ids == {'i2'} and written_by_hand == {'i2'}
        state.hang_muc = state.hang_muc[:1]
        return {'i2': 'i1'}, []

    logged = []

    async def log_merges(channel_id, merged, items):
        logged.append((merged, sorted(items)))

    monkeypatch.setattr(gate, 'check_new', check_new)
    monkeypatch.setattr(edits_log, 'log_merges', log_merges)
    items = [_item(id='i1', ten='Đi ngủ vào lúc 22h hàng ngày'), _item(id='i2', ten='Đi ngủ lúc 22h')]
    row = SimpleNamespace(state=ProjectState(hang_muc=items).model_dump())
    stored, merged, record, waiting = asyncio.run(
        service._gate_only(SimpleNamespace(id='c', name='báo-cáo-1-2'), row, 123, ({'i2'}, set(), {})))
    assert merged == {'i2': 'i1'} and [i['id'] for i in stored['hang_muc']] == ['i1'] and not waiting
    assert stored['ra_trung_den'] == 123 and 'gộp 1 việc' in record['summary']
    assert logged == [({'i2': 'i1'}, ['i1', 'i2'])]


def test_a_merge_is_logged_and_made_again_by_a_rebuild(monkeypatch):
    """A merge is kept in the log: a rebuild, which reads both items again, merges them again, and a later edit of the
    item merged away lands on the item kept."""
    import asyncio

    from open_webui.tracker import edits

    log = [
        {'id': 'e1', 'action': 'them', 'via': 'chat', 'item_id': 'k1', 'created_at': 10,
         'fields': {'ten': 'Ngủ trước 22h'}},
        {'id': 'e2', 'action': 'gop', 'via': 'tracker', 'item_id': 'k1', 'created_at': 20,
         'item_ref': {'ten': 'Ngủ trước 22h', 'nguon': ['edit:e1']},
         'fields': {'vao': 't1', 'vao_ten': 'Đi ngủ lúc 22h', 'vao_ref': {'ten': 'Đi ngủ lúc 22h', 'nguon': ['msg:m1']}}},
        {'id': 'e3', 'action': 'sua', 'via': 'chat', 'item_id': 'k1', 'created_at': 30, 'fields': {'han': '2026-12-21'},
         'item_ref': {'ten': 'Ngủ trước 22h'}},
    ]

    async def history(channel_id, item_id=None, since=0, limit=500):
        return [e for e in log if e['created_at'] > since]

    monkeypatch.setattr(edits, 'history', history)
    rebuilt = ProjectState(hang_muc=[_item(id='t1', ten='Đi ngủ lúc 22h', nguon=['msg:m1'])]).model_dump()
    state = asyncio.run(edits.replay('c', rebuilt, None))
    assert [(i['id'], i['han']) for i in state['hang_muc']] == [('t1', '2026-12-21')]
    assert 'gộp «Ngủ trước 22h» vào «Đi ngủ lúc 22h»' in edits.describe(log[1])


def test_a_claim_decides_who_reads_a_message():
    """A message the assistant saved is never read by the tracker; one it asked its sender about waits until the wait
    ends, then is read; one it gave back is read. With no claim (before claims were kept) only a saved tag keeps it."""
    from types import SimpleNamespace as M

    from open_webui.tracker import claims
    from open_webui.tracker.service import left_to_ai

    now = 1000
    msg = M(id='m', meta=None)
    assert left_to_ai(msg, M(status=claims.SAVED, expires_at=None), now)
    assert left_to_ai(msg, M(status=claims.WAITING, expires_at=now + 1), now)
    assert not left_to_ai(msg, M(status=claims.WAITING, expires_at=now), now)  # nobody answered: the tracker reads it
    assert not left_to_ai(msg, M(status=claims.RETURNED, expires_at=None), now)
    assert not left_to_ai(msg, M(status=claims.WORKING, expires_at=now + 1), now)  # awaiting_ai waits for it instead
    saved = M(id='s', meta={'tracker_ai': [{'trang_thai': 'da_luu'}]})
    waiting = M(id='w', meta={'tracker_ai': [{'trang_thai': 'cho_xac_nhan'}]})
    assert left_to_ai(saved, None, now) and not left_to_ai(waiting, None, now)


def test_a_rebuild_that_reads_nothing_keeps_what_the_assistant_added(monkeypatch):
    """All the work of a channel came through the assistant (its messages are tagged, a rebuild skips them): the
    rebuild reads nothing, and the items the assistant added are made again from its edits instead of being lost."""
    import asyncio

    from open_webui.tracker import edits

    log = [{'id': 'e1', 'action': 'them', 'via': 'chat', 'item_id': 'k1', 'created_at': 10,
            'fields': {'ten': 'Ngủ trước 22h', 'han': '2026-12-21'}}]

    async def history(channel_id, item_id=None, since=0, limit=500):
        return [e for e in log if e['created_at'] > since]

    monkeypatch.setattr(edits, 'history', history)
    for nothing in (None, {}):
        state = asyncio.run(edits.replay('c', nothing, None))
        assert [(i['id'], i['ten'], i['han']) for i in state['hang_muc']] == [('k1', 'Ngủ trước 22h', '2026-12-21')]
    log.clear()
    assert asyncio.run(edits.replay('c', None, None)) is None  # no edits: nothing made up
