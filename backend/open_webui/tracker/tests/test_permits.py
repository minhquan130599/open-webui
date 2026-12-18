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
    assert saved_by_ai(msg('w', now, {'tracker_ai': [{'trang_thai': 'cho_xac_nhan'}]}))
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


def test_items_added_by_the_assistant_get_the_list_looked_over_again(monkeypatch):
    """The assistant's add is checked only by exact name: an item it added after the last look over the whole list
    (ra_trung_den) gets the list looked over on the next run, even with no new message (báo-cáo-1-2: "Đi ngủ…" twice,
    the day's look over had already run)."""
    import asyncio
    from types import SimpleNamespace

    from open_webui.tracker import dedupe, service
    from open_webui.tracker import edits as edits_log

    log = [{'action': 'sua', 'via': 'chat', 'created_at': 50}, {'action': 'them', 'via': 'ui', 'created_at': 60},
           {'action': 'them', 'via': 'chat', 'created_at': 70}]

    async def history(channel_id, item_id=None, since=0, limit=500):
        return [e for e in log if e['created_at'] > since]

    monkeypatch.setattr(edits_log, 'history', history)
    assert asyncio.run(service._ai_added_since('c', 0))
    assert not asyncio.run(service._ai_added_since('c', 70)), 'looked over after it: nothing to do'

    asked = []

    async def review_all(channel, state, counts, answers, today=None):
        asked.append([i.ten for i in state.hang_muc])
        state.hang_muc = state.hang_muc[:1]
        return {'i2'}

    monkeypatch.setattr(dedupe, 'review_all', review_all)
    monkeypatch.setattr(dedupe, 'review', review_all)
    items = [_item(id='i1', ten='Đi ngủ vào lúc 22h hàng ngày'), _item(id='i2', ten='Đi ngủ vào lúc 22h hàng ngày')]
    row = SimpleNamespace(state=ProjectState(hang_muc=items).model_dump())
    stored, merged, record = asyncio.run(service._dedupe_only(SimpleNamespace(name='báo-cáo-1-2'), row, 123))
    assert asked and merged == {'i2'} and [i['id'] for i in stored['hang_muc']] == ['i1']
    assert stored['ra_trung_den'] == 123 and 'gộp 1 việc' in record['summary']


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
