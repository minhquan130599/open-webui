"""Who may add and remove a channel's members (no database: the models are faked)."""

import asyncio
from types import SimpleNamespace

from open_webui.routers import channels as routes


def _channel(kind='group'):
    return SimpleNamespace(id='c1', user_id='owner', type=kind, access_grants=[])


def test_owner_admin_and_managers_may_manage_members(monkeypatch):
    async def manager(channel_id, user_id, db=None):
        return user_id == 'mgr'

    monkeypatch.setattr(routes.Channels, 'is_user_channel_manager', manager)
    allowed = lambda uid, role='user': asyncio.run(routes.can_manage_members(_channel(), SimpleNamespace(id=uid, role=role)))
    assert allowed('owner') and allowed('mgr') and allowed('someone', 'admin')
    assert not allowed('member')


def test_members_removed_from_a_standard_channel_lose_their_own_grants_only(monkeypatch):
    saved = {}

    async def set_grants(kind, rid, grants, db=None):
        saved['grants'] = grants

    async def nothing(*args, **kwargs):
        return None

    monkeypatch.setattr(routes.AccessGrants, 'set_access_grants', set_grants)
    monkeypatch.setattr(routes, 'leave_room_for_users', nothing)
    monkeypatch.setattr(routes.tracker_hooks, 'on_channel_members_changed', nothing)
    channel = _channel('standard')
    channel.access_grants = [{'principal_type': 'user', 'principal_id': 'u1', 'permission': 'read'},
                             {'principal_type': 'user', 'principal_id': 'u2', 'permission': 'write'},
                             {'principal_type': 'group', 'principal_id': 'g1', 'permission': 'read'}]
    asyncio.run(routes.remove_member_grants(channel, ['u1']))
    assert [g['principal_id'] for g in saved['grants']] == ['u2', 'g1']
