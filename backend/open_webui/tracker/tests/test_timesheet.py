"""Work codes and time entries: every item has one code, people's own codes are used as they are, and nothing recorded
is lost when items merge or the channel is read again from its first message. Uses the test database (never W's)."""
import datetime as dt
import uuid

import pytest
import pytest_asyncio
from fastapi import HTTPException

from open_webui.tracker import check, codes, edits, llm, mywork, projects, router, timesheet, tools
from open_webui.tracker.schema import NewItem, StateDelta, WorkItem, apply_delta, ProjectState, state_for_prompt
from open_webui.tracker.tests.test_edits import _channel, _items, _post, _run

pytestmark = pytest.mark.asyncio(loop_scope='module')


@pytest.fixture(autouse=True)
def short_codes(request, monkeypatch):
    """The tests about something else read "CV-001"; how the codes really look has tests of its own (real_codes)."""
    if 'real_codes' not in request.fixturenames:
        monkeypatch.setattr(projects, 'work_code', lambda project, number: f'CV-{number:03d}')


@pytest.fixture
def real_codes():
    pass


async def _user(name: str, role: str = 'user'):
    from open_webui.models.users import Users

    return await Users.insert_new_user(str(uuid.uuid4()), name, f'{uuid.uuid4().hex}@test.local', role=role)


@pytest_asyncio.fixture(loop_scope='module')
async def owner():
    return await _user('Lan', 'admin')


def new(*tasks) -> dict:
    return {'hang_muc_moi': [{'nguon': ['m1'], **t} for t in tasks]}


async def _made(owner, monkeypatch, *tasks):
    channel = await _channel(owner)
    # A code is kept only when the message writes it.
    await _post(channel.id, owner.id, '; '.join(f'{t.get("ma", "")} {t["ten"]}' for t in tasks))
    await _run(channel.id, new(*tasks), monkeypatch)
    return channel


async def _rebuild(channel, answer, monkeypatch):
    from open_webui.tracker import files_admin

    await files_admin.rebuild_channel(channel.id)
    for _ in range(3):
        await _run(channel.id, answer, monkeypatch)


async def _codes(channel) -> dict:
    return {c['ma']: c for c in (await codes.register(channel.id))[0]}


async def _log(channel, item, user, minutes=60, **kw):
    return await router.add_time_entry(
        channel.id, router.TimeEntryForm(item_id=item['id'], ngay=kw.pop('ngay', mywork.today()), phut=minutes, **kw), user=user)


@pytest.fixture
def no_model(monkeypatch):
    """The model finds nothing again; the calls are counted."""
    asked = []

    async def answer(messages, **kwargs):
        asked.append(messages[-1]['content'])
        return '{}'

    monkeypatch.setattr(llm, 'generate_text', answer)
    return asked


async def test_every_item_gets_a_code_and_a_code_people_gave_is_used_as_it_is(owner, monkeypatch):
    channel = await _made(owner, monkeypatch, {'ten': 'Khảo sát'}, {'ten': 'Ký hợp đồng', 'ma': 'HD-17'}, {'ten': 'Bàn giao'})
    items = await _items(channel.id)
    assert {n: i['ma_viec'] for n, i in items.items()} == {'Khảo sát': 'CV-001', 'Ký hợp đồng': 'HD-17', 'Bàn giao': 'CV-002'}
    # A later run keeps them.
    await _post(channel.id, owner.id, 'thêm việc')
    await _run(channel.id, new({'ten': 'Nghiệm thu'}), monkeypatch)
    assert {i['ma_viec'] for i in (await _items(channel.id)).values()} == {'CV-001', 'CV-002', 'HD-17', 'CV-003'}


async def test_a_code_written_on_several_items_is_their_groups(owner, monkeypatch):
    channel = await _made(owner, monkeypatch, {'ten': 'Khảo sát', 'ma': 'OPP_1'}, {'ten': 'Báo giá', 'ma': 'opp_1'})
    items = await _items(channel.id)
    assert sorted(i['ma_viec'] for i in items.values()) == ['CV-001', 'CV-002']
    assert {c['ma_nhom'].upper() for c in (await _codes(channel)).values()} == {'OPP_1'}


async def test_a_code_given_later_replaces_the_one_from_k9_and_the_time_stays(owner, monkeypatch):
    channel = await _made(owner, monkeypatch, {'ten': 'Khảo sát'}, {'ten': 'Báo giá'})
    items = await _items(channel.id)
    await _log(channel, items['Khảo sát'], owner, 90)
    await edits.edit_item(channel.id, items['Khảo sát']['id'], {'ma': 'KS-9'}, user=owner)
    item = (await _items(channel.id))['Khảo sát']
    assert (item['ma_viec'], item['ma_cu']) == ('KS-9', ['CV-001'])
    known = await _codes(channel)
    assert known['KS-9']['phut'] == 90 and known['KS-9']['ma_khac'] == ['CV-001']
    # Another item cannot take it, nor the code it had before; the work itself may be given it again.
    for taken in ('ks-9', 'CV-001'):
        with pytest.raises(edits.EditError):
            await edits.edit_item(channel.id, items['Báo giá']['id'], {'ma': taken}, user=owner)
    with pytest.raises(edits.EditError):
        edits.clean_fields({'ma': ' '})


async def test_merged_items_add_up_and_both_codes_lead_to_the_work(owner, monkeypatch):
    channel = await _made(owner, monkeypatch, {'ten': 'Khảo sát'}, {'ten': 'Đi khảo sát', 'ma': 'KS-9'})
    items = await _items(channel.id)
    await _log(channel, items['Khảo sát'], owner, 30)
    await _log(channel, items['Đi khảo sát'], owner, 45)
    await _post(channel.id, owner.id, 'hai việc là một')
    await _run(channel.id, {'gop': [{'vao': items['Khảo sát']['id'], 'tu': [items['Đi khảo sát']['id']]}]}, monkeypatch)
    item, = (await _items(channel.id)).values()
    assert (item['id'], item['ma_viec'], item['ma_cu']) == (items['Khảo sát']['id'], 'KS-9', ['CV-001'])
    known, = (await _codes(channel)).values()
    assert known['phut'] == 75
    sheet = await router.get_timesheet(channel.id, user=owner)
    assert {e['code_id'] for e in sheet['entries']} == {known['id']}


async def test_work_cancelled_and_made_again_under_its_name_is_other_work(owner, monkeypatch):
    channel = await _made(owner, monkeypatch, {'ten': 'Khảo sát'})
    old = (await _items(channel.id))['Khảo sát']
    await _log(channel, old, owner, 30)
    await edits.archive(channel.id, [old['id']], 'huy', user=owner)
    await _post(channel.id, owner.id, 'làm lại khảo sát')
    await _run(channel.id, new({'ten': 'Khảo sát'}), monkeypatch)
    again = (await _items(channel.id))['Khảo sát']
    assert again['ma_viec'] == 'CV-002'
    known = await _codes(channel)
    assert (known['CV-001']['tinh_trang'], known['CV-001']['phut'], known['CV-002']['phut']) == ('huy', 30, 0)
    with pytest.raises(HTTPException) as error:
        await router.add_time_entry(channel.id, router.TimeEntryForm(code_id=known['CV-001']['id'], ngay=mywork.today(), phut=5),
                                    user=owner)
    assert error.value.status_code == 400


async def test_a_rebuild_keeps_codes_and_time(owner, monkeypatch, no_model):
    tasks = ({'ten': 'Khảo sát'}, {'ten': 'Ký hợp đồng', 'ma': 'HD-17'})
    channel = await _made(owner, monkeypatch, *tasks)
    before = await _items(channel.id)
    await _log(channel, before['Khảo sát'], owner, 30)
    await _log(channel, before['Ký hợp đồng'], owner, 45)
    hand = await edits.add_item(channel.id, {'ten': 'Việc tay'}, user=owner)
    # New ids; the second item is written under another name, and found by its own code.
    await _rebuild(channel, new({'ten': 'Khảo sát'}, {'ten': 'Hoàn tất hợp đồng', 'ma': 'HD-17'}), monkeypatch)
    after = await _items(channel.id)
    assert after['Khảo sát']['id'] != before['Khảo sát']['id']
    assert {n: i['ma_viec'] for n, i in after.items()} == {'Khảo sát': 'CV-001', 'Hoàn tất hợp đồng': 'HD-17', 'Việc tay': 'CV-002'}
    assert after['Việc tay']['id'] == hand['item_id']
    known = await _codes(channel)
    assert (known['CV-001']['phut'], known['HD-17']['phut']) == (30, 45)
    assert not [q for q in no_model if 'đã được cấp mã việc' in q]  # nothing was in doubt


async def test_after_a_rebuild_the_model_finds_work_renamed(owner, monkeypatch):
    channel = await _made(owner, monkeypatch, {'ten': 'Khảo sát hiện trạng'}, {'ten': 'Báo giá'})
    await _log(channel, (await _items(channel.id))['Khảo sát hiện trạng'], owner, 30)

    async def answer(messages, **kwargs):
        text = messages[-1]['content']
        line = next(l for l in text.splitlines() if 'Đi xem địa điểm' in l)
        assert 'Khảo sát hiện trạng' in text and 'Báo giá' not in text  # only what was not found again
        return '{"E1": "%s"}' % line.split('#')[1].split()[0]

    monkeypatch.setattr(llm, 'generate_text', answer)
    await _rebuild(channel, new({'ten': 'Đi xem địa điểm'}, {'ten': 'Báo giá'}), monkeypatch)
    assert {n: i['ma_viec'] for n, i in (await _items(channel.id)).items()} == {'Đi xem địa điểm': 'CV-001', 'Báo giá': 'CV-002'}
    assert (await _codes(channel))['CV-001']['phut'] == 30


async def test_a_code_in_doubt_keeps_its_time_until_a_manager_says_which_work_it_is(owner, monkeypatch, no_model):
    channel = await _made(owner, monkeypatch, {'ten': 'Khảo sát hiện trạng'})
    await _log(channel, (await _items(channel.id))['Khảo sát hiện trạng'], owner, 30)
    await _rebuild(channel, new({'ten': 'Đi xem địa điểm'}), monkeypatch)
    assert [q for q in no_model if 'đã được cấp mã việc' in q]
    item = (await _items(channel.id))['Đi xem địa điểm']
    known = await _codes(channel)
    assert item['ma_viec'] == 'CV-002'
    assert (known['CV-001']['tinh_trang'], known['CV-001']['phut']) == ('chua_gan', 30)
    await _log(channel, item, owner, 15)

    member = await _user('Minh')
    with pytest.raises(HTTPException):
        await router.bind_work_code(channel.id, known['CV-001']['id'], router.BindForm(item_id=item['id']), user=member)
    await router.bind_work_code(channel.id, known['CV-001']['id'], router.BindForm(item_id=item['id']), user=owner)
    one, = (await _codes(channel)).values()
    assert (one['ma'], one['ma_khac'], one['phut'], one['tinh_trang']) == ('CV-001', ['CV-002'], 45, 'mo')
    assert (await _items(channel.id))['Đi xem địa điểm']['ma_viec'] == 'CV-001'


async def test_the_project_code_starts_the_codes_and_renames_the_ones_given(owner, monkeypatch, real_codes):
    channel = await _made(owner, monkeypatch, {'ten': 'Khảo sát'}, {'ten': 'Ký hợp đồng', 'ma': 'HD-17'})
    first = await projects.of(channel.id)  # nobody gave one: random, ending in K9
    assert first.endswith('-K9') and len(first) == 8
    mine, other = f'DA{uuid.uuid4().hex[:6]}', f'DB{uuid.uuid4().hex[:6]}'
    item = (await _items(channel.id))['Khảo sát']
    assert item['ma_viec'] == f'{first}-CV001'
    await _log(channel, item, owner, 30)
    await router.set_channel_project_code(channel.id, router.ProjectCodeForm(ma=mine), user=owner)
    items = await _items(channel.id)
    assert (items['Khảo sát']['ma_viec'], items['Khảo sát']['ma_cu']) == (f'{mine}-CV001', [f'{first}-CV001'])
    assert items['Ký hợp đồng']['ma_viec'] == 'HD-17'
    await edits.add_item(channel.id, {'ten': 'Bàn giao'}, user=owner)
    assert (await _items(channel.id))['Bàn giao']['ma_viec'] == f'{mine}-CV002'
    assert (await _codes(channel))[f'{mine}-CV001']['phut'] == 30

    # No other channel may have it, whatever its case and spaces; nor an empty code, nor one that reads as a work's.
    second = await _channel(owner)
    for refused in (f' {mine.lower()} ', '  ', f'{mine}-CV001'):
        with pytest.raises(HTTPException) as error:
            await router.set_channel_project_code(second.id, router.ProjectCodeForm(ma=refused), user=owner)
        assert error.value.status_code == 400
    # Given up by the first one, it is free again.
    await router.set_channel_project_code(channel.id, router.ProjectCodeForm(ma=other), user=owner)
    await router.set_channel_project_code(second.id, router.ProjectCodeForm(ma=mine), user=owner)
    assert await projects.codes_of([channel.id, second.id]) == {channel.id: other, second.id: mine}


async def test_codes_given_before_projects_had_one_follow_it_when_the_channel_is_opened(owner, monkeypatch, real_codes):
    with monkeypatch.context() as patch:
        patch.setattr(projects, 'work_code', lambda project, number: f'CV-{number:03d}')
        channel = await _made(owner, monkeypatch, {'ten': 'Khảo sát'})
        await _log(channel, (await _items(channel.id))['Khảo sát'], owner, 30)
    state = await router.get_channel_state(channel.id, user=owner)
    item, = state.state['hang_muc']
    assert (item['ma_viec'], item['ma_cu']) == (f'{await projects.of(channel.id)}-CV001', ['CV-001'])
    assert state.codes[item['id']]['phut'] == 30
    version = state.version
    assert (await router.get_channel_state(channel.id, user=owner)).version == version  # once


async def test_a_new_channel_needs_a_code_no_other_has(owner):
    from open_webui.models.channels import Channels, CreateChannelForm
    from open_webui.tracker import hooks

    code = f'NEW{uuid.uuid4().hex[:6]}'
    assert await hooks.check_project_code(f' {code} ') == code
    channel = await Channels.insert_new_channel(CreateChannelForm(name='a', project_code=code), owner.id)
    await hooks.on_channel_created(channel.id, code)
    assert await hooks.get_project_codes([channel.id]) == {channel.id: code}
    for refused in (None, '', code.lower()):
        with pytest.raises(HTTPException):
            await hooks.check_project_code(refused)
    # A deleted channel leaves its code.
    await Channels.delete_channel_by_id(channel.id)
    assert await hooks.check_project_code(code) == code


async def test_a_project_is_looked_up_by_its_code(owner):
    channel, other = await _channel(owner), await _channel(owner)
    code = f'DA{uuid.uuid4().hex[:6].upper()}'
    await projects.set_code(channel.id, code)
    found, error = await tools._resolve_project(code.lower(), owner.id, channels=[other, channel])
    assert error is None and found.id == channel.id
    assert tools.named_by_user(channel, f' tiến độ {code.lower()} ', code)
    assert not tools.named_by_user(other, f' tiến độ {code.lower()} ', await projects.of(other.id))
    listed = await tools.list_my_projects(query=code, __user__={'id': owner.id})
    assert channel.id in listed and code in listed and other.id not in listed


async def test_work_done_in_one_day_drops_the_span_it_was_planned_in(owner, monkeypatch):
    channel = await _channel(owner)
    span = {'tasks': [{'title': 'Khảo sát Sở A', 'start': '2026-11-17', 'due': '2026-11-21', 'source': ['m1']}]}
    await _post(channel.id, owner.id, 'Khảo sát Sở A từ 17-21/11/2026')
    await _run(channel.id, span, monkeypatch)
    item = (await _items(channel.id))['Khảo sát Sở A']

    async def then(text, **values):
        await _post(channel.id, owner.id, text)
        await _run(channel.id, {'tasks': [{'id': item['id'], 'source': ['m1'], **values}]}, monkeypatch)
        now = (await _items(channel.id))['Khảo sát Sở A']
        return now['bat_dau'], now['han']

    assert await then('Hạn khảo sát dời sang 25/11/2026', due='2026-11-25') == ('2026-11-17', '2026-11-25')
    assert await then('Sáng 20/11/2026 khảo sát Sở A', start='2026-11-20', due='2026-11-20') == ('2026-11-20', '2026-11-20')


async def test_a_failure_of_the_codes_never_loses_the_run(owner, monkeypatch):
    channel = await _channel(owner)
    await _post(channel.id, owner.id, 'việc')

    async def broken(*args, **kwargs):
        raise RuntimeError('codes')

    with monkeypatch.context() as patch:
        patch.setattr(codes, '_sync', broken)
        await _run(channel.id, new({'ten': 'Khảo sát'}), monkeypatch)
        assert not (await _items(channel.id))['Khảo sát'].get('ma_viec')
    state = await router.get_channel_state(channel.id, user=owner)  # opened later: the codes are given then
    item, = state.state['hang_muc']
    assert item['ma_viec'] == 'CV-001' and state.codes[item['id']]['phut'] == 0


async def test_who_may_record_time_and_what_is_accepted(owner, monkeypatch):
    from open_webui.models.channels import Channels, CreateChannelForm

    lead, minh, hoa, other = [await _user(n) for n in ('Trưởng', 'Minh', 'Hoa', 'Ngoài')]
    channel = await Channels.insert_new_channel(
        CreateChannelForm(name=f'ts-{uuid.uuid4().hex[:6]}', type='group', user_ids=[minh.id, hoa.id]), lead.id)
    await _post(channel.id, lead.id, 'việc')
    await _run(channel.id, new({'ten': 'Khảo sát'}, {'ten': 'Báo giá'}), monkeypatch)
    items = await _items(channel.id)
    before = items['Khảo sát']

    async def refused(call, code):
        with pytest.raises(HTTPException) as error:
            await call
        assert error.value.status_code == code

    entry = await _log(channel, before, minh, 90, ghi_chu='đo đạc')
    await refused(_log(channel, before, minh, 60, user_id=hoa.id), 403)
    await refused(_log(channel, before, other, 60), 404)
    await refused(_log(channel, before, lead, 60, user_id=other.id), 404)
    on_behalf = await _log(channel, before, lead, 60, user_id=hoa.id)
    assert (on_behalf['user_id'], on_behalf['nguoi_nhap']) == (hoa.id, lead.id)

    seen = {u.id: {e['user_id'] for e in (await router.get_timesheet(channel.id, user=u))['entries']} for u in (minh, lead)}
    assert seen == {minh.id: {minh.id}, lead.id: {minh.id, hoa.id}}  # a member sees their own time

    today = dt.date.fromisoformat(mywork.today())
    await refused(_log(channel, before, minh, 60, ngay=(today + dt.timedelta(days=1)).isoformat()), 400)
    await refused(_log(channel, before, minh, 0), 400)
    await refused(_log(channel, before, minh, 1440 - 89), 400)  # over 24 hours in the day
    await refused(_log(channel, before, minh, 60, ngay='31/12'), 400)

    edit = router.TimeEntryEditForm
    await refused(router.edit_time_entry(channel.id, entry['id'], edit(phut=5), user=hoa), 403)
    changed = await router.edit_time_entry(channel.id, entry['id'], edit(phut=120), user=minh)
    assert (changed['phut'], changed['ghi_chu'], changed['da_sua']) == (120, 'đo đạc', True)
    quote_code = (await _codes(channel))['CV-002']['id']
    assert (await router.edit_time_entry(channel.id, entry['id'], edit(code_id=quote_code), user=lead))['code_id'] == quote_code

    # Recording time changes nothing in the progress.
    after = (await _items(channel.id))['Khảo sát']
    assert after == before
    mine = await router.get_my_timesheet(user=minh)
    assert [e['id'] for e in mine['entries']] == [entry['id']] and [c['ma'] for c in mine['codes']] == ['CV-002']

    await refused(router.delete_time_entry(channel.id, entry['id'], user=hoa), 403)
    await router.delete_time_entry(channel.id, entry['id'], user=minh)
    assert not (await router.get_my_timesheet(user=minh))['entries']
    from open_webui.internal.db import get_async_db_context

    async with get_async_db_context() as db:  # still in the table, with what it said
        row = await db.get(timesheet.TimesheetEntry, entry['id'])
    assert row.deleted_at and [h.get('phut') for h in row.lich_su] == [90, 120, None]


async def test_a_member_cannot_change_codes_at_a_checked_level():
    mine = WorkItem(id='a', ten='Khảo sát', phu_trach=['Minh'], phu_trach_ids=['u'])
    may = lambda fields: edits.allows('thanh_vien', admin=False, manager=False, user_id='u', item=mine, fields=fields)  # noqa: E731
    assert may({'tien_do': 50}) and not may({'ma': 'KS-1'})


async def test_a_code_is_kept_only_as_the_message_writes_it():
    from types import SimpleNamespace

    message = SimpleNamespace(content='Việc HD2026-17: ký hợp đồng', attachments=[])
    entries = [NewItem(ten='Ký', ma=code, nguon=['m1']) for code in ('hd2026-17', 'HD2026-71')]
    for entry in entries:
        check._code_written(entry, {'m1': message}, {})
    assert [e.ma for e in entries] == ['hd2026-17', None]


async def test_work_made_earlier_in_the_same_run_shows_the_code_people_wrote():
    # The register gives codes when the run is stored: "KTTS01_003 tạm dừng", read in a later call than the plan, was lost.
    items = [WorkItem(id='a', ten='Cài đặt máy chủ', ma='KTTS01_003'), WorkItem(id='b', ten='Bước 1', ma='OPP1'),
             WorkItem(id='c', ten='Bước 2', ma='OPP1')]
    for detail in (None, 1):  # one list, and two tiers
        text = state_for_prompt(ProjectState(hang_muc=items), 'KTTS01_003 tạm dừng', detail=detail)
        assert 'mã KTTS01_003' in text and 'mã OPP1' not in text


async def test_the_model_sees_codes_and_naming_one_gives_no_new_code():
    state = ProjectState(hang_muc=[WorkItem(id='a', ten='Ký hợp đồng', ma='OPP1', ma_viec='HD-17', ma_cu=['CV-004'])])
    assert 'mã HD-17 (trước là CV-004)' in state_for_prompt(state)
    delta = StateDelta.model_validate({'tasks': [{'id': 'a', 'status': 'done', 'code': 'cv-004', 'source': ['m1']}]})
    after, _ = apply_delta(state, delta, {'m1': 'msg:1'}, '2026-12-23')
    assert (after.hang_muc[0].ma, after.hang_muc[0].trang_thai) == ('OPP1', 'hoan_thanh')
    delta = StateDelta.model_validate({'tasks': [{'title': 'Bàn giao', 'code': 'BG-1', 'source': ['m1']}]})
    after, _ = apply_delta(state, delta, {'m1': 'msg:1'}, '2026-12-23')
    assert after.hang_muc[1].ma == 'BG-1' and after.hang_muc[1].ma_viec is None


async def test_the_migration_makes_the_tables_of_the_models():
    from sqlalchemy import inspect
    from open_webui.internal.db import get_async_db_context

    async with get_async_db_context() as db:
        made = await db.run_sync(lambda s: {
            t: {c['name'] for c in inspect(s.connection()).get_columns(t)} for t in ('tracker_work_code', 'tracker_timesheet')})
    for model in (codes.WorkCode, timesheet.TimesheetEntry):
        assert made[model.__tablename__] == {c.name for c in model.__table__.columns}


async def test_the_assistant_reads_the_time_a_person_may_see(owner, monkeypatch):
    import json

    from open_webui.tracker import tools

    monkeypatch.setattr(mywork, 'today', lambda: '2026-12-23')
    monkeypatch.setattr(edits, 'today', lambda: '2026-12-23')
    channel = await _made(owner, monkeypatch, {'ten': 'Khảo sát', 'ma': 'KS-9'}, {'ten': 'Báo giá'})
    items, hoa = await _items(channel.id), await _user('Hoa')
    await _log(channel, items['Khảo sát'], owner, 90, ngay='2026-12-21')
    await _log(channel, items['Báo giá'], owner, 45, ngay='2026-12-14')
    code = (await _codes(channel))['KS-9']['id']
    await timesheet.add(channel.id, code, hoa.id, '2026-12-22', 30, 'gọi khách', by=hoa.id)

    async def only_this(user_id, chat_id=None):
        return [channel]

    monkeypatch.setattr(tools, '_accessible_channels', only_this)

    async def ask(user, chat=None, project=channel.id, **kw):
        return json.loads(await tools.get_project_timesheet(project, __user__={'id': user.id}, __chat_id__=chat, **kw))

    whole = await ask(owner)
    assert (whole['from'], whole['to'], whole['total']) == ('2026-12-21', '2026-12-27', '2h')
    assert {p['person'].split(' (')[0]: p['time'] for p in whole['by_person']} == {'Lan': '1h30', 'Hoa': '30p'}
    assert [(w['work'], w['minutes']) for w in whole['by_work']] == [('KS-9 Khảo sát', 120)]
    assert (await ask(owner, date_from='12/2026', date_to='12/2026'))['total_minutes'] == 165
    # A member sees their own; so does a manager asking where all members read the answer.
    assert [(e['person'], e['note']) for e in (await ask(hoa))['lines']] == [('Hoa', 'gọi khách')]
    mine = await ask(hoa, project=None, person='Hoa')  # by their own name: all they ever recorded, everywhere
    assert (mine['total'], mine['from'], mine['whose']) == ('30p', '2026-12-22', 'only Hoa')
    assert (await ask(hoa, project=None, person='Lan'))['total_minutes'] == 0
    assert [e['person'] for e in (await ask(owner, chat=f'channel:{channel.id}'))['lines']] == ['Lan']
    assert [p['project'] for p in (await ask(hoa, project=None))['by_project']] == [channel.name]
    assert 'error' in await ask(owner, date_from='hôm qua')


async def test_time_of_all_projects_is_for_admins_and_the_groups_allowed(owner, monkeypatch):
    import json

    from open_webui.models.groups import GroupForm, Groups
    from open_webui.tracker import tools

    monkeypatch.setattr(mywork, 'today', lambda: '2027-01-31')
    monkeypatch.setattr(edits, 'today', lambda: '2027-01-31')
    first = await _made(owner, monkeypatch, {'ten': 'Khảo sát'})
    second = await _made(owner, monkeypatch, {'ten': 'Khảo sát'})
    boss, pm, a, b = await _user('Sếp', 'admin'), await _user('PM'), await _user('An'), await _user('An')
    for channel, who, minutes, day in ((first, a, 480, '2027-01-04'), (second, a, 60, '2027-01-04'), (second, b, 90, '2027-01-05')):
        code = (await _codes(channel))['CV-001']['id']
        await timesheet.add(channel.id, code, who.id, day, minutes, None, by=who.id)

    async def ask(user, **kw):
        return json.loads(await tools.get_project_timesheet(
            date_from='01/2027', date_to='01/2027', __user__={'id': user.id}, **kw))

    # An admin outside both channels: one project, or everybody's month. Two people of one name stay two.
    assert (await ask(boss, project=first.id))['total'] == '8h'
    month = await ask(boss, everyone=True)
    assert sorted((p['minutes'], p['days_recorded'], p['days']) for p in month['by_person']) == [
        (90, 1, {'2027-01-05': '1h30'}), (540, 1, {'2027-01-04': '9h'})]
    assert len({p['person'] for p in month['by_person']}) == 2
    assert [w['minutes'] for w in month['by_work']] == [480, 150]  # the same code in two projects is two works

    # Nobody else, until their group has the permission; then they read, and still may not change others' time.
    assert (await ask(pm, everyone=True))['error'] == 'Not allowed'
    assert (await ask(pm, project=first.id))['error'] == 'Project not found'
    assert (await ask(a))['whose'] == 'only An'
    group = await Groups.insert_new_group(owner.id, GroupForm(name=f'pm-{uuid.uuid4().hex[:6]}', description='',
                                                               permissions={'features': {'timesheet_all': True}}))
    await Groups.add_users_to_group(group.id, [pm.id])
    assert (await ask(pm, everyone=True))['total_minutes'] == 630
    assert (await ask(pm, project=second.id))['whose'] == 'everyone'
    entry = (await timesheet.listed('2027-01-04', '2027-01-04', channel_id=first.id))[0]
    with pytest.raises(HTTPException):
        await router.delete_time_entry(first.id, entry['id'], user=pm)


async def test_a_works_window_shows_how_it_changed_and_its_time(owner, monkeypatch):
    channel = await _channel(owner)
    await _post(channel.id, owner.id, 'Hoàn thiện báo cáo đang làm, 20%; Việc khác')
    await _run(channel.id, new({'ten': 'Hoàn thiện báo cáo', 'trang_thai': 'dang_lam', 'tien_do': 20}, {'ten': 'Việc khác'}),
               monkeypatch)
    items, hoa = await _items(channel.id), await _user('Hoa')
    item = items['Hoàn thiện báo cáo']
    await _post(channel.id, owner.id, 'báo cáo được 50%')
    await _run(channel.id, {'cap_nhat': [{'id': item['id'], 'tien_do': 50, 'nguon': ['m1']}]}, monkeypatch)
    await edits.edit_item(channel.id, item['id'], {'trang_thai': 'bi_chan', 'vuong_mac': 'thiếu sơ đồ DMZ'}, user=owner)
    await _log(channel, item, owner, 120)
    code = next(c for c in (await codes.register(channel.id))[0] if c['item_id'] == item['id'])
    await timesheet.add(channel.id, code['id'], hoa.id, '2026-01-05', 60, 'log SOC', by=hoa.id)

    def steps(window):
        out = []
        for step in window['buoc']:
            now = {c['truong']: c['sau'] for c in step['thay_doi']}
            out.append((step['loai'], step['tao'], now.get('tien_do'), now.get('trang_thai')))
        return out

    window = await router.get_work_item_history(channel.id, item['id'], user=owner)
    assert steps(window) == [('tin', True, 20, 'dang_lam'), ('tin', False, 50, None), ('sua', False, None, 'bi_chan')]
    assert window['buoc'][1]['noi_dung'] == 'báo cáo được 50%' and window['buoc'][2]['nguoi'] == 'Lan'
    assert window['buoc'][1]['thay_doi'] == [{'truong': 'tien_do', 'truoc': 20, 'sau': 50}]
    # Each value of now leads to the step it comes from.
    assert {f: v['buoc'] for f, v in window['gia_tri'].items()} == {
        'trang_thai': window['buoc'][2]['id'], 'vuong_mac': window['buoc'][2]['id'], 'tien_do': window['buoc'][1]['id']}
    assert [(e['ngay'], e['phut']) for e in window['entries']][0] == ('2026-01-05', 60)
    assert (len(window['entries']), window['code']['phut']) == (2, 180)

    # Read again from the first message: the runs' changes are written again, the edit is found on the new item.
    await _rebuild(channel, new({'ten': 'Hoàn thiện báo cáo', 'tien_do': 20}), monkeypatch)
    again = (await _items(channel.id))['Hoàn thiện báo cáo']
    window = await router.get_work_item_history(channel.id, again['id'], user=owner)
    assert [step['tao'] for step in window['buoc']].count(True) == 1
    assert ('sua', False, None, 'bi_chan') in steps(window) and window['code']['phut'] == 180
    # Closed work still has its window; an unknown one does not.
    await edits.archive(channel.id, [again['id']], 'dong', user=owner)
    window = await router.get_work_item_history(channel.id, again['id'], user=owner)
    assert window['buoc'][-1]['noi_dung'], window['buoc']
    assert window['can_log']
    with pytest.raises(HTTPException):
        await router.get_work_item_history(channel.id, 'khong-co', user=owner)


async def test_work_summed_up_before_changes_were_kept_shows_its_values(owner, monkeypatch):
    from open_webui.tracker import worklog

    item = WorkItem(id='a1', ten='Khảo sát', tien_do=70, han='2026-12-20', tao_luc='2026-12-01',
                    moc={'tien_do': '2026-12-04', 'han': '2026-12-01', 'trang_thai': '2026-12-01'})
    lines = await worklog.timeline(str(uuid.uuid4()), item, ProjectState(hang_muc=[item]))
    assert [(line['ngay'], line['loai'], line['sau']) for line in lines] == [
        ('2026-12-01', 'tao', {'trang_thai': 'dang_lam', 'han': '2026-12-20'}), ('2026-12-04', 'ghi_nhan', {'tien_do': 70})]


async def test_a_manager_records_for_people_the_channel_is_shared_with(owner, monkeypatch):
    """People let in by a group or by name have no line in the member list, yet their time is recorded like a member's."""
    from open_webui.models.access_grants import AccessGrants
    from open_webui.models.channels import Channels
    from open_webui.models.groups import GroupForm, Groups
    from open_webui.tracker.tools import _expected_people

    channel = await _made(owner, monkeypatch, {'ten': 'Khảo sát'})
    item = (await _items(channel.id))['Khảo sát']
    in_group, by_name, other_minh = await _user('Hoa'), await _user('Minh'), await _user('Minh')
    left, stranger = await _user('Nam', 'pending'), await _user('Tuấn')
    group = await Groups.insert_new_group(owner.id, GroupForm(name=uuid.uuid4().hex, description=''))
    await Groups.add_users_to_group(group.id, [in_group.id])
    await AccessGrants.set_access_grants('channel', channel.id, [
        {'principal_type': 'group', 'principal_id': group.id, 'permission': 'read'},
        *({'principal_type': 'user', 'principal_id': u.id, 'permission': 'read'} for u in (by_name, other_minh, left))])

    sheet = await router.get_timesheet(channel.id, user=owner)
    names = {m['id']: m['name'] for m in sheet['members']}
    assert set(names) == {owner.id, in_group.id, by_name.id, other_minh.id} and names[by_name.id] != names[other_minh.id]
    assert set(await _expected_people([await Channels.get_channel_by_id(channel.id)])) == set(names)

    entry = await _log(channel, item, owner, 30, user_id=in_group.id)
    assert (entry['user_id'], entry['nguoi_nhap']) == (in_group.id, owner.id)
    assert (await _log(channel, item, owner, 30))['user_id'] == owner.id  # nobody named: the viewer's own
    for worker, user, code in ((stranger, owner, 404), (left, owner, 404), (by_name, in_group, 403)):
        with pytest.raises(HTTPException) as error:
            await _log(channel, item, user, 30, user_id=worker.id)
        assert error.value.status_code == code
    # An admin outside the channel is offered too, for their own time.
    boss = await _user('Sếp', 'admin')
    assert boss.id in {m['id'] for m in (await router.get_timesheet(channel.id, user=boss))['members']}


async def test_every_message_that_spoke_of_the_work_is_told(owner, monkeypatch):
    """Read in one run, or more of them than the item keeps: each message is a step, in order, and the value of now
    sits on the message it came from."""
    channel = await _channel(owner)
    for text in ('Báo cáo bắt đầu, 20%', 'Báo cáo xong 50%', 'Báo cáo 70%, thiếu sơ đồ mạng'):
        await _post(channel.id, owner.id, text)
    await _run(channel.id, {'hang_muc_moi': [{'ten': 'Báo cáo', 'trang_thai': 'bi_chan', 'tien_do': 70,
                                              'vuong_mac': 'thiếu sơ đồ mạng', 'nguon': ['m1', 'm2', 'm3']}]}, monkeypatch)
    item = (await _items(channel.id))['Báo cáo']
    window = await router.get_work_item_history(channel.id, item['id'], user=owner)
    assert [(s['loai'], s['tao'], s['noi_dung'][:14]) for s in window['buoc']] == [
        ('tin', True, 'Báo cáo bắt đầ'), ('tin', False, 'Báo cáo xong 5'), ('tin', False, 'Báo cáo 70%, t')]
    assert not window['buoc'][0]['thay_doi'] and window['gia_tri']['tien_do']['buoc'] == window['buoc'][2]['id']

    for n in range(6):
        await _post(channel.id, owner.id, f'Báo cáo được {71 + n}%')
        await _run(channel.id, {'cap_nhat': [{'id': item['id'], 'tien_do': 71 + n, 'nguon': ['m1']}]}, monkeypatch)
    now = (await _items(channel.id))['Báo cáo']
    assert len(now['nguon']) == 5  # the item itself forgot the first ones
    window = await router.get_work_item_history(channel.id, item['id'], user=owner)
    assert len(window['buoc']) == 9 and window['buoc'][0]['tao']


async def test_merged_work_keeps_the_messages_of_both(owner, monkeypatch):
    channel = await _made(owner, monkeypatch, {'ten': 'Khảo sát'}, {'ten': 'Đi khảo sát thực địa'})
    items = await _items(channel.id)
    kept, gone = items['Khảo sát'], items['Đi khảo sát thực địa']
    await _post(channel.id, owner.id, 'đi thực địa hôm nay')
    await _run(channel.id, {'cap_nhat': [{'id': gone['id'], 'tien_do': 10, 'nguon': ['m1']}]}, monkeypatch)
    await _post(channel.id, owner.id, 'hai việc khảo sát là một')
    await _run(channel.id, {'gop': [{'vao': kept['id'], 'tu': [gone['id']], 'nguon': ['m1']}]}, monkeypatch)
    window = await router.get_work_item_history(channel.id, kept['id'], user=owner)
    assert 'đi thực địa hôm nay' in [s['noi_dung'] for s in window['buoc']]


async def test_a_file_and_its_row_are_told_with_their_message(owner):
    from open_webui.models.files import FileForm, Files
    from open_webui.models.messages import MessageForm, Messages
    from open_webui.tracker import worklog

    channel, file_id = await _channel(owner), str(uuid.uuid4())
    await Files.insert_new_file(owner.id, FileForm(id=file_id, filename='KeHoach.xlsx', path='', data={}, meta={}))
    message = await Messages.insert_new_message(MessageForm(
        content='kế hoạch tuần', data={'files': [{'id': file_id, 'type': 'file', 'name': 'KeHoach.xlsx'}]}), channel.id, owner.id)
    day = mywork.today()
    sources = [f'msg:{message.id}', f'file:{file_id}', 'table:Tuần 1:12#1']
    item = WorkItem(id='a1', ten='Lập báo cáo', han='2026-12-15', nguon=sources, tao_luc=day, moc={'han': day},
                    bang_chung={'han': sources})
    told = await worklog.story(channel.id, item, ProjectState(hang_muc=[item]))
    step = next(s for s in told['buoc'] if s['loai'] == 'tin')
    assert step['tao'] and step['tep'] == [{'id': file_id, 'ten': 'KeHoach.xlsx', 'dong': [{'bang': 'Tuần 1', 'muc': '12'}]}]
    assert told['gia_tri']['han'] == {'buoc': f'msg:{message.id}', 'ngay': day}


async def test_work_written_down_twice_and_merged_is_made_once(owner, monkeypatch, no_model):
    """The same work from a message and from a request to the assistant, merged by the system: made once, now and after
    every rebuild, whichever of the two was kept."""
    for keep_first in (True, False):
        channel = await _channel(owner)
        await _post(channel.id, owner.id, 'thêm việc họp trao đổi comage, hạn 19/12')
        first = new({'ten': 'Họp trao đổi comage', 'trang_thai': 'chua_bat_dau', 'han': '2026-12-19'})
        await _run(channel.id, first, monkeypatch)
        await edits.add_item(channel.id, {'ten': 'Họp trao đổi Comage', 'han': '2026-12-19'}, user=owner, via='chat',
                             notify=False, confirmed_new=True)
        items = await _items(channel.id)
        pair = [items['Họp trao đổi comage'], items['Họp trao đổi Comage']]
        kept, gone = pair if keep_first else pair[::-1]
        await _post(channel.id, owner.id, 'hai việc này là một')
        await _run(channel.id, {'gop': [{'vao': kept['id'], 'tu': [gone['id']], 'nguon': ['m1']}]}, monkeypatch)
        await edits.log_merges(channel.id, {gone['id']: kept['id']}, {i['id']: WorkItem(**i) for i in pair})
        for _ in range(3):
            left = list((await _items(channel.id)).values())
            assert len(left) == 1, [i['ten'] for i in left]
            steps = (await router.get_work_item_history(channel.id, left[0]['id'], user=owner))['buoc']
            assert [s['tao'] for s in steps].count(True) == 1 and steps[0]['tao'] and steps[0]['loai'] == 'tin'
            again = [s for s in steps if s.get('trung')]
            assert [s['qua'] for s in again] == ['chat'] and not any(c['truong'] == 'han' for c in again[0]['thay_doi'])
            assert not [s for s in steps if s.get('qua') == 'tracker'], steps
            await _rebuild(channel, first, monkeypatch)


async def test_the_code_in_an_image_or_a_document_is_the_works_code(owner, monkeypatch):
    """A picture of a time sheet: the code written with the work's name is its code; one the text does not have is
    not, and the same code read in two lines is asked about."""
    import json

    from open_webui.tracker import extract, service

    text = ('Mã dự án | Issue: Key and Summary | User | Working date | Effort\n'
            'BHXH24015 | BHXH24015-359: Bổ sung và tinh chỉnh rules | Nhật | Nov 27, 2026 | 8\n'
            'BHXH24015 | BHXH24015-359: Bổ sung và tinh chỉnh rules | Nhật | Nov 30, 2026 | 8')
    asked = []

    async def answer(messages, **kwargs):
        prompt = messages[-1]['content']
        asked.append(prompt)
        if '"cung_viec"' in prompt:
            return json.dumps({'cung_viec': [1]})
        if '"hang_muc"' in prompt:
            row = {'trang_thai': 'dang_lam', 'trich_dan': 'BHXH24015-359: Bổ sung và tinh chỉnh rules'}
            return json.dumps({'tong_so_viec': 3, 'hang_muc': [
                {**row, 'ten': 'Bổ sung và tinh chỉnh rules BHXH', 'ma_viec': 'BHXH24015-359'},
                {**row, 'ten': 'Làm lab', 'ma_viec': 'bhxh24015-359'},
                {**row, 'ten': 'Họp khách hàng', 'ma_viec': 'BHXH24015-999'}]})
        return json.dumps({'loai': 'theo_doi'})

    monkeypatch.setattr(llm, 'generate_text', answer)
    items = (await extract.extract_document('anh.png', text, {}, '2026-12-01'))['items']
    assert [(i['ten'], i['ma_viec']) for i in items] == [
        ('Bổ sung và tinh chỉnh rules BHXH', 'BHXH24015-359'), ('Họp khách hàng', None)]
    row = service._candidate(items[0], {'file_id': 'f1', 'name': 'anh.png'})
    assert row['ma'] == 'BHXH24015-359'
    # An item read before codes were read from pictures gets its code when the same picture comes again.
    item = WorkItem(id='a1', ten=row['ten'], dong_tep=[row['print']], ma_viec='CV-001', cap_nhat_luc='2026-12-01')
    rest, kept, _ = service._unchanged_rows([row], ProjectState(hang_muc=[item]), [], 'm1')
    assert (rest, kept, item.ma) == ([], {'a1'}, 'BHXH24015-359')


async def test_the_day_work_starts_is_kept_with_its_source_and_told_apart_from_the_first_time_recorded(owner, monkeypatch):
    channel = await _channel(owner)
    message = await _post(channel.id, owner.id, 'Triển khai FW từ 01/12 đến 19/12; Viết hồ sơ hạn 20/12')
    answer = {'tasks': [{'title': 'Triển khai FW', 'start': '2026-12-01', 'due': '2026-12-19', 'source': ['m1']},
                        {'title': 'Viết hồ sơ', 'due': '2026-12-20', 'source': ['m1']}]}
    await _run(channel.id, answer, monkeypatch)
    items = await _items(channel.id)
    item = items['Triển khai FW']
    assert (item['bat_dau'], item['han'], items['Viết hồ sơ']['bat_dau']) == ('2026-12-01', '2026-12-19', None)

    window = await router.get_work_item_history(channel.id, item['id'], user=owner)
    assert window['item']['bat_dau'] == '2026-12-01' and window['gia_tri']['bat_dau']['buoc'] == f'msg:{message.id}'
    assert window['lam_tu'] is None

    # Time recorded says when people really started, to members too; the planned day stays.
    hoa = await _user('Hoa')
    code = next(c for c in (await codes.register(channel.id))[0] if c['item_id'] == item['id'])
    await timesheet.add(channel.id, code['id'], hoa.id, '2026-12-03', 60, None, by=hoa.id)
    await timesheet.add(channel.id, code['id'], owner.id, '2026-12-05', 60, None, by=owner.id)
    window = await router.get_work_item_history(channel.id, item['id'], user=owner)
    assert (window['lam_tu'], window['item']['bat_dau']) == ('2026-12-03', '2026-12-01')

    # Changed by hand, and kept when the channel is read again; a bad date is refused.
    await router.edit_work_item(channel.id, item['id'], router.ItemEditForm(bat_dau='2026-12-02'), user=owner)
    with pytest.raises(HTTPException):
        await router.edit_work_item(channel.id, item['id'], router.ItemEditForm(bat_dau='02/12'), user=owner)
    await _rebuild(channel, answer, monkeypatch)
    again = (await _items(channel.id))['Triển khai FW']
    assert (again['bat_dau'], again['han']) == ('2026-12-02', '2026-12-19')
    # A message sent later that moves the start wins.
    await _post(channel.id, owner.id, 'Triển khai FW lùi sang bắt đầu 07/12')
    await _run(channel.id, {'tasks': [{'id': again['id'], 'start': '2026-12-07', 'source': ['m1']}]}, monkeypatch)
    after = (await _items(channel.id))['Triển khai FW']
    assert (after['bat_dau'], after['han']) == ('2026-12-07', '2026-12-19')


async def test_a_start_day_is_kept_only_as_the_file_writes_it():
    from open_webui.tracker import extract, service

    text = 'Lắp thiết bị 01/12/2026 - 19/12/2026\nĐào tạo hạn 20/12/2026'
    span = '01/12/2026 - 19/12/2026'
    item = extract._clean_item({'ten': 'Lắp thiết bị', 'bat_dau': '2026-12-01', 'bat_dau_goc': span, 'han': '2026-12-19',
                                'han_goc': span})
    other = extract._clean_item({'ten': 'Đào tạo', 'bat_dau': '2026-12-02', 'bat_dau_goc': '02/12', 'han': '2026-12-20',
                                 'han_goc': '20/12/2026'})
    for one in (item, other):
        extract.check_against_text(one, text)
    assert (item['bat_dau'], item['han']) == ('2026-12-01', '2026-12-19')
    assert (other['bat_dau'], other['han']) == (None, '2026-12-20')

    # A file read before start days were: the same row again gives the item its day, unless it was taken off by hand.
    row = service._candidate(item, {'file_id': 'f1', 'name': 'kh.docx'})
    old = WorkItem(id='a1', ten='Lắp thiết bị', dong_tep=[row['print']], cap_nhat_luc='2026-12-01')
    off = WorkItem(id='a1', ten='Lắp thiết bị', dong_tep=[row['print']], moc={'bat_dau': '2026-12-02'})
    for one, start in ((old, '2026-12-01'), (off, None)):
        assert service._unchanged_rows([row], ProjectState(hang_muc=[one]), [], 'm1')[0] == []
        assert one.bat_dau == start
