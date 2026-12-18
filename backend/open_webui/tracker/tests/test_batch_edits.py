"""Many changes at once from a list the user sent (tracker.batch_edits): sorted by exact values, saved in one go.
Pure: the database, the model and the embeddings are replaced."""

import asyncio
import json
from types import SimpleNamespace

import pytest

from open_webui.tracker import batch_edits, edits, relevance, tools
from open_webui.tracker.models import Trackers
from open_webui.tracker.schema import ProjectState, WorkItem

A = SimpleNamespace(id='ch-a', name='Dự án Hà Tĩnh')
B = SimpleNamespace(id='ch-b', name='Dự án Nghệ An')
STATES = {
    'ch-a': ProjectState(hang_muc=[
        WorkItem(id='a1', ten='Lắp đặt 42 điểm', han='2026-12-02'),
        WorkItem(id='a2', ten='Nhận hàng đợt 2', han='2026-12-12'),
        WorkItem(id='a3', ten='Chốt biên bản nghiệm thu'),
    ]),
    'ch-b': ProjectState(hang_muc=[WorkItem(id='b1', ten='Khảo sát hiện trạng')]),
}


@pytest.fixture
def fake(monkeypatch):
    calls = []

    async def resolve(project, user_id, chat_id=None, item=''):
        found = [c for c in (A, B) if project in (c.id, c.name)]
        if found:
            return found[0], None
        return None, json.dumps({'error': 'Project not found'})

    async def accessible(user_id, chat_id=None):
        return [A] if str(chat_id or '').startswith('channel:') else [A, B]

    async def get_state(channel_id):
        return SimpleNamespace(state=STATES[channel_id].model_dump())

    async def can_edit(channel, user, action='sua', item=None, fields=None):
        return not (channel.id == 'ch-b' and action == 'xoa')

    async def scores(items, texts):
        asked = ' '.join(texts).lower()
        return [0.9 if 'lắp' in t.lower() and 'lắp' in asked else 0.1 for t in items]

    async def edit_item(channel_id, item_id, fields, **kw):
        calls.append(('sua', channel_id, item_id, fields))
        return {'action': 'sua', 'item_id': item_id, 'fields': fields, 'before': {}, 'item_ref': {'ten': item_id}}

    async def add_item(channel_id, fields, **kw):
        calls.append(('them', channel_id, fields['ten']))
        return {'action': 'them', 'item_id': 'new', 'fields': fields, 'item_ref': {'ten': fields['ten']}}

    async def archive(channel_id, ids, kind, **kw):
        calls.append((kind, channel_id, list(ids)))
        return [{'action': kind, 'item_id': i, 'item_ref': {'ten': i}} for i in ids]

    async def announce(channel_id, changes, user):
        calls.append(('thong_bao', channel_id, len(changes)))

    monkeypatch.setattr(tools, '_resolve_project', resolve)
    monkeypatch.setattr(tools, '_accessible_channels', accessible)
    monkeypatch.setattr(Trackers, 'get_state', get_state)
    monkeypatch.setattr(edits, 'can_edit', can_edit)
    monkeypatch.setattr(relevance, 'item_scores', scores)
    monkeypatch.setattr(edits, 'edit_item', edit_item)
    monkeypatch.setattr(edits, 'add_item', add_item)
    monkeypatch.setattr(edits, 'archive', archive)
    monkeypatch.setattr(edits, 'announce', announce)
    return calls


ROWS = [
    {'row': 2, 'project': 'Dự án Hà Tĩnh', 'item': 'Lắp đặt 42 điểm', 'due': '2026-12-15', 'progress': 20},
    {'row': 3, 'project': 'Dự án Hà Tĩnh', 'item': 'nhận hàng đợt 2', 'status': 'done'},  # exact name, other case
    {'row': 4, 'project': 'Dự án Hà Tĩnh', 'item': 'Lắp đặt điểm đợt 1', 'due': '2026-12-20'},  # not exact
    {'row': 5, 'project': 'Dự án Hà Tĩnh', 'new': True, 'title': 'Bàn giao HCC', 'due': '2026-12-20'},
    {'row': 6, 'item': 'Khảo sát hiện trạng', 'status': 'done'},  # no channel
    {'row': 7, 'project': 'Dự án Quảng Bình', 'item': 'X'},  # unknown channel
    {'row': 8, 'project': 'Dự án Nghệ An', 'item': 'Khảo sát hiện trạng', 'action': 'delete'},  # no right
    {'row': 9, 'project': 'Dự án Nghệ An', 'item': 'Khảo sát hiện trạng', 'due': 'mai'},  # bad value
    {'row': 10, 'project': 'Dự án Hà Tĩnh', 'new': True, 'title': 'Chốt biên bản nghiệm thu'},  # "new" but exists
    {'row': 11, 'project': 'Dự án Hà Tĩnh', 'item': 'a3', 'action': 'cancel'},
]


def test_plan_sorts_rows_by_exact_values(fake):
    planned = asyncio.run(batch_edits.plan(ROWS, None, 'u', None))
    outcome = {e['dong']: e['ket_qua'] for e in planned}
    assert outcome == {'2': 'cap_nhat', '3': 'cap_nhat', '4': 'can_chon', '5': 'tao_moi', '6': 'bo_qua', '7': 'bo_qua',
                       '8': 'bo_qua', '9': 'bo_qua', '10': 'can_chon', '11': 'cap_nhat'}
    by_row = {e['dong']: e for e in planned}
    assert 'bắt buộc phải có kênh' in by_row['6']['ly_do']
    assert by_row['4']['ung_vien'][0]['id'] == 'a1'  # the closest item of that project is offered
    assert by_row['10']['ung_vien'][0]['id'] == 'a3'
    assert by_row['2']['thay_doi'] == 'hạn 02/12/2026 → 15/12/2026; tiến độ (trống) → 20%'
    assert by_row['3']['_fields'] == {'trang_thai': 'hoan_thanh'}
    assert all(not k.startswith('_') for e in batch_edits.shown(planned) for k in e)
    assert asyncio.run(fake_nothing_saved(fake))


async def fake_nothing_saved(calls):
    return not calls  # planning saves nothing


def test_apply_saves_in_one_go_per_channel(fake):
    planned = asyncio.run(batch_edits.plan(ROWS, None, 'u', None))
    results = asyncio.run(batch_edits.apply(planned, None, None))
    assert ('sua', 'ch-a', 'a1', {'han': '2026-12-15', 'tien_do': 20}) in fake
    assert ('them', 'ch-a', 'Bàn giao HCC') in fake and ('huy', 'ch-a', ['a3']) in fake
    assert [c for c in fake if c[0] == 'thong_bao'] == [('thong_bao', 'ch-a', 4)]  # one notice for the channel
    assert sorted(r['dong'] for r in results) == ['11', '2', '3', '5']


def test_settled_rows_are_saved_on_confirm(fake):
    rows = [dict(r) for r in ROWS]
    rows[2]['item'] = 'a1'  # the user chose the suggested item
    rows[8]['force_new'] = True  # and said this one is new anyway
    planned = asyncio.run(batch_edits.plan(rows, None, 'u', None))
    assert {e['dong']: e['ket_qua'] for e in planned}['4'] == 'cap_nhat'
    assert {e['dong']: e['ket_qua'] for e in planned}['10'] == 'tao_moi'


def test_in_a_channel_rows_of_other_channels_are_not_saved(fake):
    rows = [{'item': 'Lắp đặt 42 điểm', 'due': '2026-12-15'}, {'project': 'Dự án Nghệ An', 'item': 'Khảo sát hiện trạng'}]
    planned = asyncio.run(batch_edits.plan(rows, None, 'u', 'channel:ch-a'))
    assert [e['ket_qua'] for e in planned] == ['cap_nhat', 'bo_qua']


def test_same_rows_same_key():
    assert batch_edits.key_of(ROWS) == batch_edits.key_of([dict(r) for r in ROWS])
    assert batch_edits.key_of(ROWS) != batch_edits.key_of(ROWS[:3])


def test_channel_must_be_named_by_the_user(fake):
    # The model filled "Dự án Nghệ An" itself: the user's messages and files only name Hà Tĩnh.
    evidence = asyncio.run(tools.user_evidence(
        [{'role': 'user', 'content': 'Cập nhật theo file cho dự án hà tĩnh'},
         {'role': 'assistant', 'content': 'Dự án Nghệ An cũng có việc này'}]))
    rows = [{'project': 'Dự án Hà Tĩnh', 'item': 'Lắp đặt 42 điểm', 'due': '2026-12-15'},
            {'project': 'Dự án Nghệ An', 'item': 'Khảo sát hiện trạng', 'status': 'done'}]
    planned = asyncio.run(batch_edits.plan(rows, None, 'u', None, evidence))
    assert [e['ket_qua'] for e in planned] == ['cap_nhat', 'bo_qua']
    assert 'phải tự nêu kênh' in planned[1]['ly_do']


def test_named_by_user():
    channel = SimpleNamespace(id='abc-123', name='dự-án-1')
    said = lambda *texts: asyncio.run(tools.user_evidence([{'role': 'user', 'content': t} for t in texts]))  # noqa: E731
    assert tools.named_by_user(channel, said('kênh Dự án 1: việc A xong'))
    assert tools.named_by_user(channel, said('việc A xong', 'à, ở dự-án-1 nhé'))
    assert tools.named_by_user(channel, said('kênh abc-123'))
    assert not tools.named_by_user(channel, said('cập nhật đầu việc Thống nhất tài liệu đã hoàn thành'))
    assert not tools.named_by_user(channel, said('dự án 12 xong'))  # another channel's name is not this one
    # parts of a message (text + image)
    assert tools.named_by_user(channel, asyncio.run(tools.user_evidence(
        [{'role': 'user', 'content': [{'type': 'text', 'text': 'Dự án 1'}, {'type': 'image_url'}]}])))
    assert tools.named_by_user(channel, None)  # conversation unknown: not checked


def test_question_box_answer_names_the_channel():
    channel = SimpleNamespace(id='abc-123', name='dự-án-1')
    asked = [{'role': 'user', 'content': 'cập nhật đầu việc Thống nhất tài liệu đang làm, vướng mắc chưa chốt tài liệu'}]
    assert not tools.named_by_user(channel, asyncio.run(tools.user_evidence(asked, chat_id='c1')))
    # chosen in the box during this reply (kept by ask_user)
    tools.note_user_answers('c1', {'kenh': {'type': 'option', 'option_index': 0, 'label': 'dự-án-1',
                                            'description': 'Kênh test02 không có việc này'}})
    assert tools.named_by_user(channel, asyncio.run(tools.user_evidence(asked, chat_id='c1')))
    assert not tools.named_by_user(channel, asyncio.run(tools.user_evidence(asked, chat_id='other-chat')))
    # the description the model wrote is not the user's answer
    tools.note_user_answers('c2', {'kenh': {'type': 'option', 'label': 'Kênh khác', 'description': 'dự-án-1'}})
    assert not tools.named_by_user(channel, asyncio.run(tools.user_evidence(asked, chat_id='c2')))
    # an answer kept in the conversation (the ask_user output of an earlier reply)
    history = [*asked,
               {'role': 'assistant', 'content': '', 'tool_calls': [{'id': 't1', 'function': {'name': 'ask_user'}}]},
               {'role': 'tool', 'tool_call_id': 't1',
                'content': '{"status": "answered", "answers": {"kenh": {"type": "other", "text": "Dự án 1"}}}'}]
    assert tools.named_by_user(channel, asyncio.run(tools.user_evidence(history, chat_id='c3')))
    # another tool's output is not the user's answer
    history[-2]['tool_calls'][0]['function']['name'] = 'list_my_projects'
    assert not tools.named_by_user(channel, asyncio.run(tools.user_evidence(history, chat_id='c3')))


@pytest.fixture
def single(fake, monkeypatch):
    from open_webui.models.users import Users
    from open_webui.tracker import config

    monkeypatch.setattr(config, 'TRACKER_ENABLE_CHAT_EDITS', True)

    async def get_user(user_id):
        return SimpleNamespace(id=user_id, name='U', role='user')

    async def owner_fields(channel_id, ids):
        return {}

    monkeypatch.setattr(Users, 'get_user_by_id', get_user)
    monkeypatch.setattr(edits, 'owner_fields', owner_fields)
    return fake


def _call(**kw):
    said = kw.pop('said', 'kênh Dự án Hà Tĩnh: ' + str(kw.get('item') or kw.get('title')))
    return json.loads(asyncio.run(tools.update_project_work(
        __user__={'id': 'u'}, __chat_id__='chat-1', __messages__=[{'role': 'user', 'content': said}], **kw)))


def test_one_item_named_exactly_is_done_at_once(single):
    for action, kind in (('cancel', 'huy'), ('close', 'dong'), ('delete', 'xoa')):
        single.clear()
        done = _call(project='Dự án Hà Tĩnh', action=action, item='nhận hàng đợt 2')
        assert done['ok'] and (kind, 'ch-a', ['a2']) in single  # no preview, no confirm
    single.clear()
    assert _call(project='Dự án Hà Tĩnh', action='update', item='a1', due='2026-12-20')['ok']
    assert single[0][:3] == ('sua', 'ch-a', 'a1')


def test_one_item_not_named_exactly_is_chosen_first(single):
    near = _call(project='Dự án Hà Tĩnh', action='cancel', item='Lắp đặt điểm đợt 1')
    assert near['needs_choice'] and near['candidates'][0]['id'] == 'a1' and not single


def test_add_is_new_unless_the_name_exists(single):
    added = _call(project='Dự án Hà Tĩnh', action='add', title='Bàn giao HCC', due='2026-12-20')
    assert added['ok'] and added['done'].startswith('tạo mới') and ('them', 'ch-a', 'Bàn giao HCC') in single
    single.clear()
    same = _call(project='Dự án Hà Tĩnh', action='add', title='chốt biên bản nghiệm thu')
    assert same['needs_choice'] and same['candidates'][0]['id'] == 'a3' and not single
    assert _call(project='Dự án Hà Tĩnh', action='add', title='chốt biên bản nghiệm thu', force_new=True)['ok']


def test_add_close_to_an_item_is_not_saved_until_judged(single):
    """The tracker may already have written the work from a message under other words: the assistant is shown the
    close items and updates the one that is the same work, or adds with force_new when it is other work."""
    near = _call(project='Dự án Hà Tĩnh', action='add', title='Lắp đặt điểm đợt 1')
    assert near['needs_choice'] and near['candidates'][0]['id'] == 'a1' and not single
    assert _call(project='Dự án Hà Tĩnh', action='add', title='Lắp đặt điểm đợt 1', force_new=True)['ok']
    assert ('them', 'ch-a', 'Lắp đặt điểm đợt 1') in single


def test_a_new_row_close_to_an_item_shows_it(fake):
    planned = asyncio.run(batch_edits.plan([{'project': 'Dự án Hà Tĩnh', 'title': 'Lắp đặt điểm đợt 1', 'new': True},
                                            {'project': 'Dự án Hà Tĩnh', 'title': 'Bàn giao HCC', 'new': True}],
                                           None, 'u', None))
    assert [e['ket_qua'] for e in planned] == ['tao_moi', 'tao_moi']
    assert planned[0]['viec_gan_giong'][0]['id'] == 'a1' and 'viec_gan_giong' not in planned[1]


def test_channel_not_named_saves_nothing(single):
    out = _call(project='Dự án Hà Tĩnh', action='cancel', item='Nhận hàng đợt 2', said='hủy việc Nhận hàng đợt 2')
    assert out['code'] == 'project_not_named' and not single


def test_text_in_an_image_names_the_channel(monkeypatch):
    from open_webui.tracker import llm

    async def copy_text(messages, **kw):
        return 'KẾ HOẠCH TUẦN | Kênh: Dự án 1 | Việc A xong'

    monkeypatch.setattr(llm, 'generate_text', copy_text)
    tools._image_texts.clear()
    channel = SimpleNamespace(id='abc-123', name='dự-án-1')
    photo = [{'role': 'user', 'content': [{'type': 'text', 'text': 'cập nhật theo ảnh này'},
                                          {'type': 'image_url', 'image_url': {'url': 'data:image/png;base64,AAAA'}}]}]
    monkeypatch.setattr(tools, '_uri_image', lambda uri: (lambda: _done('data:image/jpeg;base64,x')))
    assert tools.named_by_user(channel, asyncio.run(tools.user_evidence(photo)))
    assert not tools.named_by_user(SimpleNamespace(id='z', name='test02'), asyncio.run(tools.user_evidence(photo)))


async def _done(value):
    return value


def test_same_name_channels_are_asked_not_guessed(monkeypatch):
    from open_webui.models.users import Users

    one = SimpleNamespace(id='t-1', name='test02', user_id='o1', description='Kênh của CX')
    two = SimpleNamespace(id='t-2', name='test02', user_id='o2', description='')
    states = {'t-1': ProjectState(hang_muc=[WorkItem(id='k1', ten='Viết tài liệu hướng dẫn sử dụng K9')]),
              't-2': ProjectState(hang_muc=[WorkItem(id='k2', ten='Việc khác')])}

    async def accessible(user_id, chat_id=None):
        return [one, two]

    async def get_state(channel_id):
        return SimpleNamespace(state=states[channel_id].model_dump())

    async def users(ids):
        return [SimpleNamespace(id='o1', name='Hà Diệu Hương'), SimpleNamespace(id='o2', name='trien')]

    monkeypatch.setattr(tools, '_accessible_channels', accessible)
    monkeypatch.setattr(Trackers, 'get_state', get_state)
    monkeypatch.setattr(Users, 'get_users_by_user_ids', users)

    match, error = asyncio.run(tools._resolve_project('test02', 'u', None, 'viết tài liệu hướng dẫn sử dụng k9'))
    data = json.loads(error)
    assert match is None and data['code'] == 'same_name_channels'
    assert [(c['id'], c['chu_kenh'], c['co_viec']) for c in data['candidates']] == [('t-1', 'Hà Diệu Hương', True),
                                                                                   ('t-2', 'trien', False)]
    assert data['candidates'][0]['mo_ta'] == 'Kênh của CX' and 'mo_ta' not in data['candidates'][1]
    # chosen by id: that channel, no question
    assert asyncio.run(tools._resolve_project('t-2', 'u', None))[0] is two
    # a list row naming the shared name is chosen first
    rows = [{'project': 'test02', 'item': 'Viết tài liệu hướng dẫn sử dụng K9', 'status': 'done'}]
    planned = asyncio.run(batch_edits.plan(rows, None, 'u', None))
    assert planned[0]['ket_qua'] == 'can_chon' and [c['co_viec'] for c in planned[0]['kenh_ung_vien']] == [True, False]


def test_everyone_in_the_channel_is_worked_out_like_the_tracker(single, monkeypatch):
    """"Người thực hiện: tất cả thành viên" (all_members): the same people the tracker would give the work to, not a
    list of names the assistant guessed from the messages (báo-cáo-1-2, 17/12/2026)."""
    from open_webui.tracker import assign
    from open_webui.tracker.people import Person

    people = [Person(id=i, name=i, role='admin' if i == 'u' else 'user') for i in ('u', 'chu', 'lan')]

    async def context(channel):
        return assign.Context(people=people, member_ids=['u', 'chu', 'lan'], owner_id='chu', manager_ids=set(),
                              admin_ids={'u'}, config={})

    given = []

    async def owner_fields(channel_id, ids):
        given.append(list(ids))
        return {'phu_trach': list(ids), 'phu_trach_ids': list(ids)}

    monkeypatch.setattr(assign, 'build_context', context)
    monkeypatch.setattr(edits, 'owner_fields', owner_fields)
    assert _call(project='Dự án Hà Tĩnh', action='add', title='Đi ngủ lúc 22h', all_members=True)['ok']
    assert given == [['lan']]  # the sender (u), the channel owner left out
    people[:] = people[:2]

    async def small(channel):
        return assign.Context(people=people, member_ids=['u', 'chu'], owner_id='chu', manager_ids=set(),
                              admin_ids={'u'}, config={})

    monkeypatch.setattr(assign, 'build_context', small)
    assert _call(project='Dự án Hà Tĩnh', action='add', title='Thức dậy lúc 7h', all_members=True)['ok']
    assert given[-1] == ['u', 'chu'], 'nobody left: every member'
    plan = asyncio.run(batch_edits.plan([{'project': 'Dự án Hà Tĩnh', 'item': 'a1', 'all_members': True}], None, 'u', None))
    assert plan[0]['ket_qua'] == 'cap_nhat' and given[-1] == ['u', 'chu']


def test_everyone_with_no_member_list_saves_nothing(single, monkeypatch):
    from open_webui.tracker import assign

    async def empty(channel):
        return assign.Context(people=[], member_ids=[], owner_id=None, manager_ids=set(), admin_ids=set(), config={})

    monkeypatch.setattr(assign, 'build_context', empty)
    out = _call(project='Dự án Hà Tĩnh', action='update', item='a1', all_members=True)
    assert out.get('error') and not single
    plan = asyncio.run(batch_edits.plan([{'project': 'Dự án Hà Tĩnh', 'item': 'a1', 'all_members': True}], None, 'u', None))
    assert plan[0]['ket_qua'] == 'bo_qua'


def test_in_a_channel_asking_back_tags_the_message_as_waiting(single, monkeypatch):
    """Nothing saved because the user is asked first: the message is tagged waiting so the tracker does not write it
    meanwhile (it changed the item the user was still choosing about: "123", 18/12/2026)."""
    from open_webui.tracker import chat_edits, config

    monkeypatch.setattr(config, 'TRACKER_ENABLE_CHANNEL_EDITS', True)
    notes = []

    async def note(channel_id, reply_id, user_id, key, status, text):
        notes.append((channel_id, key, status))

    monkeypatch.setattr(chat_edits, 'note', note)

    def call(**kw):
        return json.loads(asyncio.run(tools.update_project_work(
            project='Dự án Hà Tĩnh', __user__={'id': 'u'}, __chat_id__='channel:ch-a', __message_id__='r1', **kw)))

    assert call(action='add', title='chốt biên bản nghiệm thu')['needs_choice']
    assert call(action='update', item='Lắp đặt điểm đợt 1', due='2026-12-20')['needs_choice']
    assert [n[2] for n in notes] == ['cho_xac_nhan', 'cho_xac_nhan'] and not single
    notes.clear()
    assert call(action='add', title='Bàn giao HCC')['ok']
    assert [n[2] for n in notes] == ['da_luu']


def test_rows_from_a_file_the_tracker_read_are_matched_not_added(fake):
    """The tracker already wrote the file's work: a "new" row is chosen among those items, not added a second time;
    a row the user said is new is still added."""
    file_items = [STATES['ch-a'].hang_muc[0]]
    rows = [{'project': 'Dự án Hà Tĩnh', 'title': 'Lắp đặt điểm đợt 1', 'new': True},
            {'project': 'Dự án Hà Tĩnh', 'title': 'Bàn giao HCC', 'new': True, 'force_new': True}]
    planned = asyncio.run(batch_edits.plan(rows, None, 'u', None, None, file_items))
    assert [e['ket_qua'] for e in planned] == ['can_chon', 'tao_moi']
    assert planned[0]['ung_vien'][0]['id'] == 'a1'


def test_the_file_is_known_by_id_or_name():
    from open_webui.tracker.chat_edits import _same_file

    entry = {'id': 'f-1', 'name': 'Kế hoạch tháng 12.xlsx'}
    assert _same_file(entry, 'f-1') and _same_file(entry, 'kế hoạch tháng 12.xlsx') and _same_file(entry, 'Kế hoạch tháng 12')
    assert not _same_file(entry, 'Kế hoạch tháng 11') and not _same_file(entry, '')


@pytest.fixture
def in_channel(single, monkeypatch):
    """The batch tool in channel ch-a, with the file "KH.xlsx" posted in message fm (sources msg:fm, file:f-1)."""
    from open_webui.tracker import chat_edits, config

    monkeypatch.setattr(config, 'TRACKER_ENABLE_CHANNEL_EDITS', True)
    world = {'notes': [], 'watermark': 0, 'lease_until': None, 'file_items': []}
    file_msg = SimpleNamespace(id='fm', created_at=100, meta=None, data={'files': [{'id': 'f-1', 'name': 'KH.xlsx'}]})

    async def file_messages(channel_id, ref):
        return [file_msg] if chat_edits._same_file(file_msg.data['files'][0], ref) else []

    async def note(channel_id, reply_id, user_id, key, status, text):
        world['notes'].append(('ask', status))

    async def note_messages(ids, key, status, text):
        world['notes'].append((tuple(ids), status))

    async def get_state(channel_id):
        items = STATES[channel_id].hang_muc + world['file_items']
        return SimpleNamespace(state=ProjectState(hang_muc=items).model_dump(), watermark=world['watermark'],
                               lease_until=world['lease_until'], archive=[])

    from open_webui.tracker import claims

    async def no_claims(channel_id, ids):
        return {}

    monkeypatch.setattr(claims, 'of', no_claims)
    monkeypatch.setattr(chat_edits, 'file_messages', file_messages)
    monkeypatch.setattr(chat_edits, 'note', note)
    monkeypatch.setattr(chat_edits, 'note_messages', note_messages)
    monkeypatch.setattr(Trackers, 'get_state', get_state)
    return world


def _batch(**kw):
    return json.loads(asyncio.run(tools.update_project_work_batch(
        __user__={'id': 'u'}, __chat_id__='channel:ch-a', __message_id__='r1', **kw)))


def test_rows_from_an_unread_file_leave_the_file_to_the_assistant(in_channel, single):
    rows = [{'title': 'Khảo sát điểm mới', 'new': True}]
    plan = _batch(changes=rows, file='KH.xlsx')
    assert plan['counts'] == {'tao_moi': 1} and (('fm',), 'cho_xac_nhan') in in_channel['notes']
    saved = _batch(changes=rows, file='KH.xlsx', confirm=True)
    assert saved['ok'] and (('fm',), 'da_luu') in in_channel['notes'] and ('them', 'ch-a', 'Khảo sát điểm mới') in single


def test_rows_from_a_file_already_read_are_not_added_again(in_channel, single):
    in_channel['watermark'] = 200
    in_channel['file_items'] = [WorkItem(id='f1', ten='Khảo sát điểm mới A', nguon=['msg:fm', 'file:f-1'])]
    plan = _batch(changes=[{'title': 'Khảo sát điểm mới', 'new': True}], file='KH')
    assert plan['counts'] == {'can_chon': 1} and plan['viec_tu_tep'][0]['id'] == 'f1'
    assert not any(n[0] == ('fm',) for n in in_channel['notes'])  # the tracker's reading stays
    assert not _batch(changes=[{'title': 'Khảo sát điểm mới', 'new': True}], file='KH', confirm=True)['saved']
    assert not [c for c in single if c[0] == 'them']


def test_nothing_is_saved_while_the_tracker_is_reading_the_file(in_channel, single):
    import time

    in_channel['lease_until'] = time.time_ns() + 60 * 1_000_000_000
    out = _batch(changes=[{'title': 'Khảo sát điểm mới', 'new': True}], file='KH.xlsx', confirm=True)
    assert 'đang đọc' in out['error'] and not single
    assert 'không thấy tệp' in _batch(changes=[{'title': 'X', 'new': True}], file='khác.xlsx')['error']
