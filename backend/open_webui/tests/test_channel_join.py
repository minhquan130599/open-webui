"""Join links: a link opens its channel until a new one replaces it or it is turned off; a request to join never
lets anyone in by itself; the owner, managers and admins decide (the test database, channels faked)."""

import asyncio
import uuid
from types import SimpleNamespace

import pytest

from open_webui.models.channel_joins import ChannelJoins, split_token
from open_webui.routers import channels as routes


def test_a_link_opens_its_channel_until_replaced_or_turned_off():
    async def run():
        channel_id = str(uuid.uuid4())
        first = await ChannelJoins.new_link(channel_id, 'owner')
        assert await ChannelJoins.channel_of(first) == channel_id
        assert await ChannelJoins.channel_of(f'{channel_id}.wrong') is None
        second = await ChannelJoins.new_link(channel_id, 'owner')
        assert await ChannelJoins.channel_of(first) is None and await ChannelJoins.channel_of(second) == channel_id
        assert split_token(second)[0] == channel_id
        assert await ChannelJoins.turn_off_link(channel_id)
        assert await ChannelJoins.channel_of(second) is None and await ChannelJoins.active_link(channel_id) is None

    asyncio.run(run())


def test_asking_twice_keeps_one_request_and_a_decision_closes_it():
    async def run():
        channel_id = str(uuid.uuid4())
        await ChannelJoins.request(channel_id, 'u1', 'cho em vào kênh')
        await ChannelJoins.request(channel_id, 'u1', None)
        pending = await ChannelJoins.pending(channel_id)
        assert [(r.user_id, r.note) for r in pending] == [('u1', 'cho em vào kênh')]
        assert await ChannelJoins.decide(channel_id, 'u1', True, 'owner')
        assert not await ChannelJoins.pending(channel_id)
        assert not await ChannelJoins.decide(channel_id, 'u1', False, 'owner')

    asyncio.run(run())


def test_only_the_owner_managers_and_admins_approve_and_approving_adds_the_member(monkeypatch):
    channel = SimpleNamespace(id=str(uuid.uuid4()), user_id='owner', type='group', access_grants=[], name='Kênh A',
                              description='')
    added, told = [], []

    async def nothing(*args, **kwargs):
        return None

    async def get_channel(cid, db=None):
        return channel if cid == channel.id else None

    async def is_member(cid, uid, db=None):
        return any(uid in ids for ids in added)

    async def manager(cid, uid, db=None):
        return uid == 'mgr'

    async def add(request, ch, actor, user_ids, group_ids, db=None):
        added.append(user_ids)

    async def emit(event, data, user_ids):
        told.append((data['data']['type'], sorted(user_ids)))

    async def members(cid, db=None):
        return [SimpleNamespace(user_id='mgr', role='manager')]

    monkeypatch.setattr(routes, 'check_channels_access', nothing)
    monkeypatch.setattr(routes.Channels, 'get_channel_by_id', get_channel)
    monkeypatch.setattr(routes.Channels, 'is_user_channel_member', is_member)
    monkeypatch.setattr(routes.Channels, 'is_user_channel_manager', manager)
    monkeypatch.setattr(routes.Channels, 'get_members_by_channel_id', members)
    monkeypatch.setattr(routes, 'add_channel_members', add)
    monkeypatch.setattr(routes, 'emit_to_users', emit)

    async def config_get(key, *args, **kwargs):
        return 'https://ai.example.vn/' if key == 'webui.url' else None

    monkeypatch.setattr(routes.Config, 'get', config_get)

    asker = SimpleNamespace(id='u1', role='user', name='Bình')
    stranger = SimpleNamespace(id='u2', role='user', name='Lạ')
    owner = SimpleNamespace(id='owner', role='user', name='Chủ')

    async def run():
        made = await routes.new_join_link(None, channel.id, owner, None)
        token = made['token']
        assert made['url'] == f'https://ai.example.vn/channels/join/{token}'  # the WebUI URL, not the address used
        with pytest.raises(routes.HTTPException):
            await routes.new_join_link(None, channel.id, stranger, None)  # not a manager
        assert (await routes.get_join_page(None, token, asker, None))['status'] == 'can_request'
        assert (await routes.request_to_join(None, token, routes.JoinRequestForm(note='xin vào'), asker, None))['status'] == 'pending'
        assert told[-1] == ('channel:join_request', ['mgr', 'owner'])
        assert (await routes.get_join_page(None, token, asker, None))['status'] == 'pending'
        assert not added  # asking never lets anyone in
        with pytest.raises(routes.HTTPException):
            await routes.decide_join_request(None, channel.id, 'u1', routes.JoinDecisionForm(approve=True), stranger, None)
        mgr = SimpleNamespace(id='mgr', role='user', name='Quản lý')
        assert (await routes.decide_join_request(None, channel.id, 'u1', routes.JoinDecisionForm(approve=True), mgr, None))['status'] == 'approved'
        assert added == [['u1']] and told[-1] == ('channel:join_decided', ['u1'])
        assert (await routes.get_join_page(None, token, asker, None))['status'] == 'member'
        await routes.turn_off_join_link(None, channel.id, owner, None)
        with pytest.raises(routes.HTTPException):
            await routes.get_join_page(None, token, stranger, None)

    asyncio.run(run())
