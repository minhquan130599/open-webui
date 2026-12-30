"""SLA, weekly timesheet reminder and user groups from the monitor page: the monitor's own routes, through the internal
API, down to the database. The history lines are caught instead of stored (the monitor needs PostgreSQL)."""
import contextlib
import sys
import types
import uuid

import httpx
import pytest
import pytest_asyncio
from fastapi import FastAPI

from open_webui.models.config import Config
from open_webui.models.groups import GroupForm, Groups
from open_webui.monitoring import router as internal
from open_webui.monitoring.server import access, admin
from open_webui.tracker import mailer, sla, timesheet, timesheet_week
from open_webui.tracker.tests.test_sla import _user

pytestmark = pytest.mark.asyncio(loop_scope='module')
HOME = '/api/admin/access'


class _Engine:
    @contextlib.asynccontextmanager
    async def begin(self):
        yield None


@pytest_asyncio.fixture(loop_scope='module')
async def monitor(monkeypatch):
    """(client, history). The page talks to the internal API as it does between the two containers."""
    ncs, history = FastAPI(), []
    ncs.include_router(internal.router)
    monkeypatch.setattr(internal, 'MONITOR_API_KEY', 'k')

    async def webui(path, method='GET', timeout=20, json_body=None, **params):
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=ncs), base_url='http://n') as c:
            answer = await c.request(method, path, json=json_body, params=params, headers={'X-Monitor-Key': 'k'})
        return answer.json() if answer.status_code == 200 else {'error': answer.json().get('detail')}

    async def record(conn, name, label, group, old, new, client):
        history.append((label, group, old, new))

    # The monitor's own app connects to PostgreSQL when it is imported.
    monkeypatch.setitem(sys.modules, 'open_webui.monitoring.server.app', types.SimpleNamespace(webui=webui))
    monkeypatch.setattr(access, '_engine', _Engine)
    monkeypatch.setattr(access, 'record_change', record)
    monkeypatch.setitem(admin._sessions, 't', (9_999_999_999, '127.0.0.1'))
    server = FastAPI()
    server.include_router(access.router)
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=server), base_url='http://m', headers={'X-Edit-Token': 't'}) as client:
        yield client, history


async def _project(name):
    from open_webui.models.channels import Channels, CreateChannelForm

    owner = await _user('Lan', role='admin')
    return await Channels.insert_new_channel(CreateChannelForm(name=name, type='group'), owner.id)


async def test_nothing_without_an_edit_session_or_the_shared_key(monitor):
    client, _ = monitor
    calls = [('GET', '/settings'), ('POST', '/sla'), ('POST', '/week'), ('GET', '/week/preview'), ('POST', '/week/test'), ('GET', '/groups'),
             ('POST', '/groups'), ('GET', '/groups/x/members'), ('POST', '/groups/x/members'), ('POST', '/groups/x/timesheet'), ('GET', '/users'),
             ('GET', '/changes')]
    assert len(calls) == len(access.router.routes)
    for method, path in calls:
        assert (await client.request(method, HOME + path, json={}, headers={'X-Edit-Token': 'no'})).status_code == 401
    ncs = FastAPI()
    ncs.include_router(internal.router)
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=ncs), base_url='http://n') as c:
        assert (await c.get('/access/groups')).status_code == 401
        assert (await c.post('/access/groups', json={'name': 'x'})).status_code == 401


async def test_settings_are_the_ones_of_the_admin_page_and_changes_are_in_the_history(monitor):
    client, history = monitor
    channel = await _project('kênh sla')
    await Config.upsert({sla.ENABLE_KEY: False, sla.CHANNELS_KEY: [], timesheet_week.ENABLE_KEY: False, timesheet_week.CHANNELS_KEY: [],
                         timesheet_week.HOURS_KEY: 40})
    body = {'enable': True, 'start': '2027-01-04', 'time': '09:00', 'channels': [channel.id]}
    assert (await client.post(f'{HOME}/sla', json=body)).status_code == 200
    assert await sla.get_settings() == body
    assert ('SLA việc quá hạn', 'timesheet', False, True) in history
    assert ('SLA: kênh áp dụng', 'timesheet', 'mọi dự án', ['kênh sla']) in history
    count = len(history)
    assert (await client.post(f'{HOME}/sla', json=body)).json()['changed'] == 0 and len(history) == count

    week = {'enable': True, 'hours': 37.5, 'when': 'mon', 'time': '10:30', 'channels': []}
    assert (await client.post(f'{HOME}/week', json=week)).status_code == 200
    read = (await client.get(f'{HOME}/settings')).json()
    assert read['week'] == week and read['sla'] == body and {'id': channel.id, 'name': 'kênh sla'} in read['known']

    for path, wrong in (('sla', {**body, 'time': '25:00'}), ('sla', {**body, 'channels': ['gone']}), ('week', {**week, 'hours': 0})):
        count = len(history)
        refused = await client.post(f'{HOME}/{path}', json=wrong)
        assert refused.status_code == 502 and isinstance(refused.json()['detail'], str) and len(history) == count
    assert await sla.get_settings() == body
    await Config.upsert({sla.ENABLE_KEY: False, sla.CHANNELS_KEY: [], timesheet_week.ENABLE_KEY: False})


async def test_a_test_email_goes_only_to_an_account(monitor, monkeypatch):
    client, _ = monitor
    sent = []

    async def send(to, subject, body, *args):
        sent.append(to)

    monkeypatch.setattr(mailer, 'send', send)
    user = await _user('An')
    assert (await client.post(f'{HOME}/week/test', json={'email': f' {user.email.upper()} '})).json() == {'email': user.email}
    assert (await client.post(f'{HOME}/week/test', json={'email': 'ai-do@ngoai.vn'})).status_code == 502
    assert sent == [user.email]


async def test_a_new_group_gives_its_people_the_timesheets_and_nothing_else(monitor):
    client, history = monitor
    an, name = await _user('An'), f'Chấm công {uuid.uuid4().hex[:6]}'
    made = await client.post(f'{HOME}/groups', json={'name': f' {name} ', 'timesheet_all': True})
    group_id = made.json()['id']
    assert (await Groups.get_group_by_id(group_id)).permissions == {'features': {'timesheet_all': True}}
    assert (await client.post(f'{HOME}/groups', json={'name': name.upper()})).status_code == 502  # the name is taken
    assert not await timesheet.sees_everyone(an)

    found = (await client.get(f'{HOME}/users', params={'q': an.email})).json()
    assert [u['id'] for u in found['users']] == [an.id]
    put = {'user_id': an.id, 'member': True}
    assert (await client.post(f'{HOME}/groups/{group_id}/members', json=put)).json()['changed'] == 1
    assert (await client.post(f'{HOME}/groups/{group_id}/members', json=put)).json()['changed'] == 0
    assert await timesheet.sees_everyone(an)
    assert [m['id'] for m in (await client.get(f'{HOME}/groups/{group_id}/members')).json()['members']] == [an.id]

    await client.post(f'{HOME}/groups/{group_id}/members', json={'user_id': an.id, 'member': False})
    assert not await timesheet.sees_everyone(an)
    who = f'An ({an.email})'
    assert [h for h in history if h[1] == 'groups'] == [
        (f'Nhóm {name}', 'groups', None, 'tạo nhóm, xem bảng giờ mọi dự án'),
        (f'Nhóm {name}: thêm người', 'groups', None, who),
        (f'Nhóm {name}: bớt người', 'groups', who, None),
    ]
    assert (await client.post(f'{HOME}/groups/gone/members', json=put)).status_code == 502


async def test_the_permission_changes_alone_and_child_groups_say_where_it_comes_from(monitor):
    client, _ = monitor
    kept = {'chat': {'delete': False}, 'features': {'notes': True}}
    parent = await Groups.insert_new_group('u', GroupForm(name=f'cha {uuid.uuid4().hex[:6]}', description='x', permissions=kept,
                                                          data={'config': {'share': False}}))
    child = await Groups.insert_new_group('u', GroupForm(name=f'con {uuid.uuid4().hex[:6]}', description='', parent_group_id=parent.id))
    await client.post(f'{HOME}/groups/{parent.id}/timesheet', json={'on': True})
    now = await Groups.get_group_by_id(parent.id)
    assert now.permissions == {'chat': {'delete': False}, 'features': {'notes': True, 'timesheet_all': True}}
    assert (now.description, now.data) == ('x', parent.data)
    listed = {g['id']: g for g in (await client.get(f'{HOME}/groups')).json()['groups']}
    assert listed[parent.id]['timesheet_all'] and not listed[child.id]['timesheet_all']
    assert listed[child.id]['timesheet_from'] == parent.name and (await Groups.get_group_by_id(child.id)).parent_group_id == parent.id
    await client.post(f'{HOME}/groups/{parent.id}/timesheet', json={'on': False})
    assert (await Groups.get_group_by_id(parent.id)).permissions == {'chat': {'delete': False}, 'features': {'notes': True, 'timesheet_all': False}}
