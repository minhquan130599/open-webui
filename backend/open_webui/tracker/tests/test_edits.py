"""Changes made by hand are logged and survive what the tracker recomputes: a run computing while the edit was made,
a rebuild reading the channel again from the first message. A message sent after an edit still wins; one sent before
never undoes it. Uses the test database (never W's)."""
import time
import uuid

import pytest
import pytest_asyncio

from open_webui.tracker import edits, llm, service
from open_webui.tracker.schema import StateDelta


@pytest_asyncio.fixture(loop_scope='module')
async def owner():
    from open_webui.models.users import Users

    return await Users.insert_new_user(str(uuid.uuid4()), 'Lan', f'{uuid.uuid4().hex}@test.local', role='admin')


async def _channel(user):
    from open_webui.models.channels import Channels, CreateChannelForm

    return await Channels.insert_new_channel(CreateChannelForm(name=f'ed-{uuid.uuid4().hex[:6]}'), user.id)


async def _post(channel_id: str, user_id: str, content: str):
    from open_webui.models.messages import MessageForm, Messages
    from open_webui.tracker.models import Trackers

    message = await Messages.insert_new_message(MessageForm(content=content), channel_id, user_id)
    await Trackers.mark_dirty(channel_id)
    time.sleep(0.002)
    return message


async def _run(channel_id: str, answer, monkeypatch):
    from open_webui.tracker.models import Trackers

    async def update(messages, **kwargs):
        value = answer() if callable(answer) else answer
        if hasattr(value, '__await__'):
            value = await value
        return StateDelta.model_validate(value)

    async def check(*args, **kwargs):  # the check's questions: everything confirmed
        return []

    monkeypatch.setattr(llm, 'generate_state_update', update)
    monkeypatch.setattr(service.check, 'check_delta', check)
    claimed = await Trackers.claim_due(now=time.time_ns(), batch_size=1000, idle_ns=0, lease_ns=60 * 10**9, max_active=10)
    for c in claimed:
        if c[0] == channel_id:
            await service.process_channel(*c)


async def _items(channel_id: str) -> dict:
    from open_webui.tracker.models import Trackers

    row = await Trackers.get_state(channel_id)
    return {i['ten']: i for i in row.state['hang_muc']}


@pytest.mark.asyncio(loop_scope='module')
async def test_an_edit_made_while_a_run_computes_is_kept(owner, monkeypatch):
    channel = await _channel(owner)
    await _post(channel.id, owner.id, 'Việc A hạn 10/12')
    await _run(channel.id, {'hang_muc_moi': [{'ten': 'Việc A', 'han': '2026-12-10', 'nguon': ['m1']}]}, monkeypatch)
    item = (await _items(channel.id))['Việc A']

    await _post(channel.id, owner.id, 'Việc A đã làm 50%')

    async def second():
        # The owner moves the deadline while the run is reading.
        await edits.edit_item(channel.id, item['id'], {'han': '2026-12-20'}, user=owner)
        return {'cap_nhat': [{'id': item['id'], 'tien_do': 50, 'nguon': ['m1']}]}

    await _run(channel.id, second, monkeypatch)
    after = (await _items(channel.id))['Việc A']
    assert (after['han'], after['tien_do']) == ('2026-12-20', 50)
    log = await edits.history(channel.id)
    assert [(e['action'], e['fields'], e['before']) for e in log] == [('sua', {'han': '2026-12-20'}, {'han': '2026-12-10'})]
    assert after['bang_chung']['han'] == [log[0]['id']]


@pytest.mark.asyncio(loop_scope='module')
async def test_a_rebuild_keeps_edits_and_added_work_but_a_later_message_wins(owner, monkeypatch):
    from open_webui.tracker import files_admin

    channel = await _channel(owner)
    await _post(channel.id, owner.id, 'Việc A hạn 10/12, việc B hạn 11/12')
    first = {'hang_muc_moi': [{'ten': 'Việc A', 'han': '2026-12-10', 'nguon': ['m1']},
                              {'ten': 'Việc B', 'han': '2026-12-11', 'nguon': ['m1']}]}
    await _run(channel.id, first, monkeypatch)
    items = await _items(channel.id)
    await edits.edit_item(channel.id, items['Việc A']['id'], {'han': '2026-12-20'}, user=owner)
    await edits.edit_item(channel.id, items['Việc B']['id'], {'han': '2026-12-21'}, user=owner)
    added = await edits.add_item(channel.id, {'ten': 'Việc tay', 'han': '2026-12-30'}, user=owner)
    time.sleep(0.002)
    await _post(channel.id, owner.id, 'Việc B dời hạn sang 15/12')  # after the edit: wins
    second = {'cap_nhat': [{'id': items['Việc B']['id'], 'han': '2026-12-15', 'nguon': ['m1']}]}
    await _run(channel.id, second, monkeypatch)
    assert (await _items(channel.id))['Việc B']['han'] == '2026-12-15'

    # Read again from the first message: new ids, the first message's deadlines again.
    await files_admin.rebuild_channel(channel.id)

    def again():
        return {'hang_muc_moi': [{'ten': 'Việc A', 'han': '2026-12-10', 'nguon': ['m1']},
                                 {'ten': 'Việc B', 'han': '2026-12-15', 'nguon': ['m2']}]}

    for _ in range(3):
        await _run(channel.id, again, monkeypatch)
    after = await _items(channel.id)
    assert after['Việc A']['han'] == '2026-12-20'  # the edit, made after the message saying 10/12
    assert after['Việc B']['han'] == '2026-12-15'  # the later message, not the edit
    assert after['Việc tay']['han'] == '2026-12-30' and after['Việc tay']['id'] == added['item_id']


@pytest.mark.asyncio(loop_scope='module')
async def test_an_edit_whose_work_is_gone_after_a_rebuild_waits_for_a_manager(owner, monkeypatch):
    from open_webui.tracker import files_admin
    from open_webui.tracker.models import Trackers

    channel = await _channel(owner)
    await _post(channel.id, owner.id, 'Việc X')
    await _run(channel.id, {'hang_muc_moi': [{'ten': 'Việc X', 'nguon': ['m1']}]}, monkeypatch)
    await edits.edit_item(channel.id, (await _items(channel.id))['Việc X']['id'], {'tien_do': 30}, user=owner)
    await files_admin.rebuild_channel(channel.id)
    for _ in range(3):
        await _run(channel.id, {'khong_viec': {'m1': 'không có việc'}}, monkeypatch)
    row = await Trackers.get_state(channel.id)
    assert not row.state['hang_muc']
    assert [p['ten'] for p in row.state['cho_xac_nhan']] == ['Sửa tay chưa áp lại được: Việc X']


@pytest.mark.asyncio(loop_scope='module')
async def test_closing_deleting_and_waiting_entries_are_logged(owner, monkeypatch):
    from open_webui.tracker.models import Trackers

    channel = await _channel(owner)
    await _post(channel.id, owner.id, 'Việc A, việc B')
    await _run(channel.id, {'hang_muc_moi': [{'ten': 'Việc A', 'nguon': ['m1']}, {'ten': 'Việc B', 'nguon': ['m1']}]},
               monkeypatch)
    items = await _items(channel.id)
    assert len(await edits.archive(channel.id, [items['Việc A']['id']], 'xoa', user=owner)) == 1
    assert await edits.reopen(channel.id, items['Việc A']['id'], user=owner)
    log = await edits.history(channel.id)
    assert [e['action'] for e in log] == ['xoa', 'mo_lai']
    assert log[0]['text'] == 'xóa việc «Việc A»'
    with pytest.raises(edits.EditError):
        edits.clean_fields({'tien_do': 120})
    with pytest.raises(LookupError):
        await edits.edit_item(channel.id, 'khong-co', {'tien_do': 10}, user=owner)
    assert (await Trackers.get_state(channel.id)).archive is None


@pytest.mark.asyncio(loop_scope='module')
async def test_each_change_is_announced_in_the_channel_and_never_read_as_work(owner, monkeypatch):
    from open_webui.models.messages import Messages
    from open_webui.tracker import channel_config

    channel = await _channel(owner)
    await _post(channel.id, owner.id, 'Việc A hạn 10/12')
    await _run(channel.id, {'hang_muc_moi': [{'ten': 'Việc A', 'han': '2026-12-10', 'nguon': ['m1']}]}, monkeypatch)
    item = (await _items(channel.id))['Việc A']
    edit = await edits.edit_item(channel.id, item['id'], {'han': '2026-12-20', 'tien_do': 40}, user=owner, via='chat')
    messages = await Messages.get_messages_by_channel_id(channel.id, 0, 10)
    notice = next(m for m in messages if (m.meta or {}).get('tracker_edit'))
    assert notice.content == '✏️ Trợ lý AI đã sửa «Việc A»: hạn 10/12/2026 → 20/12/2026; tiến độ (trống) → 40% — theo yêu cầu của Lan'
    assert notice.meta['tracker_edit'] == [edit['id']]
    assert not service.is_tracked_message(notice)
    assert (await edits.history(channel.id))[0]['notice_id'] == notice.id

    def quiet(config):
        config['thong_bao_sua'] = False

    await channel_config.update(channel.id, quiet)
    await edits.edit_item(channel.id, item['id'], {'tien_do': 50}, user=owner)
    after = await Messages.get_messages_by_channel_id(channel.id, 0, 10)
    assert sum(1 for m in after if (m.meta or {}).get('tracker_edit')) == 1


@pytest.mark.asyncio(loop_scope='module')
async def test_who_may_change_the_progress_by_hand(monkeypatch):
    from types import SimpleNamespace

    from open_webui.tracker import team
    from open_webui.tracker.schema import WorkItem

    channel = SimpleNamespace(id='c1', user_id='owner')
    admin, owner_, manager = (SimpleNamespace(id=i, role=r) for i, r in (('a', 'admin'), ('owner', 'user'), ('m', 'user')))
    member = SimpleNamespace(id='u', role='user')
    mine = WorkItem(id='i1', ten='Việc của u', phu_trach=['U'], phu_trach_ids=['u'])
    theirs = WorkItem(id='i2', ten='Việc của người khác', phu_trach=['V'], phu_trach_ids=['v'])

    async def manages(ch, user):
        return user.id in ('owner', 'm')

    monkeypatch.setattr(team, 'can_manage', manages)
    for level, allowed in (('admin', {'a'}), ('quan_ly', {'a', 'owner', 'm'}), ('thanh_vien', {'a', 'owner', 'm'})):
        async def at(channel_id, level=level):
            return level

        monkeypatch.setattr(edits, 'edit_level', at)
        for person in (admin, owner_, manager, member):
            assert await edits.can_edit(channel, person, 'xoa', theirs) == (person.id in allowed), (level, person.id)
        member_may = level == 'thanh_vien'
        assert await edits.can_edit(channel, member, 'sua', mine, {'tien_do': 50}) == member_may
        assert not await edits.can_edit(channel, member, 'sua', theirs, {'tien_do': 50})
        assert not await edits.can_edit(channel, member, 'sua', mine, {'phu_trach_ids': ['v']})
        assert await edits.can_edit(channel, member, 'them', None, {'ten': 'Mới'}) == member_may
    assert await edits.can_set_level(channel, owner_, 'quan_ly')  # the owner chooses, short of 'admin'
    assert not await edits.can_set_level(channel, owner_, 'admin')
    assert not await edits.can_set_level(channel, manager, 'quan_ly')

    async def current(channel_id):
        return 'admin'

    monkeypatch.setattr(edits, 'edit_level', current)
    assert not await edits.can_set_level(channel, owner_, 'thanh_vien')  # only an admin lifts 'admin'
    assert await edits.can_set_level(channel, admin, 'thanh_vien')


@pytest.mark.asyncio(loop_scope='module')
async def test_the_ai_changes_work_from_the_main_chat(owner, monkeypatch):
    import json

    from open_webui.tracker import config
    from open_webui.tracker.models import Trackers
    from open_webui.tracker.tools import update_project_work

    monkeypatch.setattr(config, 'TRACKER_ENABLE_CHAT_EDITS', True)

    channel = await _channel(owner)
    await _post(channel.id, owner.id, 'Việc A hạn 10/12, Báo cáo tuần')
    await _run(channel.id, {'hang_muc_moi': [{'ten': 'Việc A', 'han': '2026-12-10', 'nguon': ['m1']},
                                             {'ten': 'Báo cáo tuần', 'nguon': ['m1']}]}, monkeypatch)
    me = {'id': owner.id}

    async def call(**kwargs):
        return json.loads(await update_project_work(project=channel.id, __user__=me, __chat_id__='chat-1', **kwargs))

    done = await call(action='update', item='Việc A', due='2026-12-25', status='doing', progress=30)
    assert done['ok'] and 'hạn 10/12/2026 → 25/12/2026' in done['done']
    after = (await _items(channel.id))['Việc A']
    assert (after['han'], after['trang_thai'], after['tien_do']) == ('2026-12-25', 'dang_lam', 30)
    log = await edits.history(channel.id)
    assert (log[-1]['via'], log[-1]['chat_id']) == ('chat', 'chat-1')

    # Not named exactly: nothing saved, the closest items are offered to choose from.
    unknown = await call(action='update', item='Việc không có', progress=10)
    assert unknown['needs_choice'] and 'Chưa lưu gì' in unknown['error']
    monkeypatch.setattr(config, 'TRACKER_ENABLE_CHANNEL_EDITS', False)
    in_channel = json.loads(await update_project_work(project=channel.id, action='add', title='X',
                                                      __user__=me, __chat_id__=f'channel:{channel.id}'))
    assert 'Trong kênh' in in_channel['error'] and 'X' not in await _items(channel.id)
    assert 'error' in await call(action='update', item='Việc A', owners=['Người Lạ'])
    # One item named exactly: done at once, no confirmation step.
    assert (await call(action='delete', item='Báo cáo tuần'))['ok']
    row = await Trackers.get_state(channel.id)
    assert [(e['ten'], e['archive_kind']) for e in row.archive] == [('Báo cáo tuần', 'xoa')]
    missing = await call(action='add', title='Gửi hợp đồng', owners=['Người Lạ'])
    assert 'Chưa lưu gì' in missing['error'] and 'Lan' in missing['members']
    assert 'Gửi hợp đồng' not in await _items(channel.id)  # nothing saved without the owner asked for
    added = await call(action='add', title='Gửi hợp đồng', due='2026-12-30', status='doing')
    assert added['ok'] and added['done'].startswith('tạo mới') and (await _items(channel.id))['Gửi hợp đồng']['han'] == '2026-12-30'
    again = await call(action='add', title='gửi hợp đồng')  # the same name: asked, never added twice
    assert again['needs_choice'] and again['candidates'][0]['ten'] == 'Gửi hợp đồng'
    assert (await call(action='add', title='gửi hợp đồng', force_new=True))['ok']


@pytest.mark.asyncio(loop_scope='module')
@pytest.mark.parametrize('action', ['add', 'update', 'delete', 'close', 'cancel', 'reopen'])
@pytest.mark.parametrize('chat_id', ['private-chat', 'telegram-private-chat', None])
async def test_disabled_chat_edits_block_even_confirmed_direct_calls(monkeypatch, action, chat_id):
    import json
    from unittest.mock import AsyncMock

    from open_webui.tracker import config, tools

    monkeypatch.setattr(config, 'TRACKER_ENABLE_CHAT_EDITS', False)
    resolve = AsyncMock(side_effect=AssertionError('A disabled call must not access the project or write data'))
    monkeypatch.setattr(tools, '_resolve_project', resolve)
    result = json.loads(await tools.update_project_work(
        project='some-channel', action=action, item='some-item', title='New work', confirm=True,
        __user__={'id': 'admin', 'role': 'admin'}, __chat_id__=chat_id,
    ))
    assert result['code'] == 'project_chat_edits_disabled' and not result.get('ok')
    resolve.assert_not_awaited()


@pytest.mark.parametrize('setting,enabled', [(None, True), ('false', False), ('true', True)])
def test_chat_edits_switch_defaults_to_enabled(monkeypatch, setting, enabled):
    import runpy

    from open_webui.tracker import config

    if setting is None:
        monkeypatch.delenv('TRACKER_ENABLE_CHAT_EDITS', raising=False)
    else:
        monkeypatch.setenv('TRACKER_ENABLE_CHAT_EDITS', setting)
    assert runpy.run_path(config.__file__)['TRACKER_ENABLE_CHAT_EDITS'] is enabled


@pytest.mark.asyncio(loop_scope='module')
async def test_the_system_level_comes_from_the_settings_and_a_channel_may_choose_its_own(owner):
    from open_webui.models.config import Config
    from open_webui.tracker import channel_config
    from open_webui.tracker.config import TRACKER_EDIT_LEVEL, reset_runtime_cache

    channel = await _channel(owner)
    await Config.upsert({'tracker.edit_level': 'admin'})
    reset_runtime_cache()
    assert await edits.edit_level(channel.id) == 'admin'

    def own(config):
        config['quyen_sua'] = 'thanh_vien'

    await channel_config.update(channel.id, own)
    assert await edits.edit_level(channel.id) == 'thanh_vien'
    await Config.upsert({'tracker.edit_level': 'nonsense'})
    reset_runtime_cache()
    assert await edits.edit_level((await _channel(owner)).id) == TRACKER_EDIT_LEVEL  # not a level: the server's default
    await Config.upsert({'tracker.edit_level': None})
    reset_runtime_cache()


def test_a_notice_of_many_changes_shows_a_few_and_folds_the_rest():
    from open_webui.tracker import edits as E

    many = [{'action': 'dong', 'item_ref': {'ten': f'Việc {i}'}} for i in range(50)] + [{'action': 'huy', 'item_ref': {'ten': 'X'}}]
    text = E.notice_text(many, 'Bình')
    head, folded = text.split('<details>')
    assert head.startswith('✏️ Bình đã đóng 50 việc, hủy 1 việc:')
    assert head.count('\n- ') == E.SHOWN_CHANGES and 'Xem thêm 48 việc' in folded and '«X»' in folded
    few = E.notice_text(many[:2], 'Bình')
    assert '<details>' not in few and few.count('\n- ') == 2
    assert E.notice_text(many[:1], 'Bình') == '✏️ Bình đã đóng việc «Việc 0»'
