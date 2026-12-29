"""The admin page of scheduled reports: every user's schedules, paused, sent now, deleted. Members are refused."""
import httpx
import pytest
from fastapi import FastAPI, HTTPException

from open_webui.reports import router, service
from open_webui.reports.models import Schedules
from open_webui.reports.schedule import normalize_config
from open_webui.tracker.tests.test_sla import _user
from open_webui.utils.auth import get_admin_user

pytestmark = pytest.mark.asyncio(loop_scope='module')


def _client(admin=True):
    app = FastAPI()
    app.include_router(router.router, prefix='/reports')

    def who():
        if not admin:
            raise HTTPException(401)

    app.dependency_overrides[get_admin_user] = who
    return httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url='http://t')


async def test_admin_sees_and_manages_every_schedule(monkeypatch):
    an = await _user('An')
    schedule = await Schedules.create(an.id, 'Báo cáo tuần', True, normalize_config({'weekdays': [0], 'email': {'enabled': True, 'self': True}}), None)
    ran = []

    async def run(s, force=False, job=None):
        ran.append((s.id, force))
        return {'status': 'sent', 'sent': ['a'], 'errors': []}

    monkeypatch.setattr(service, 'run', run)
    path = f'/reports/admin/schedules/{schedule.id}'
    async with _client() as client:
        line = next(s for s in (await client.get('/reports/admin/schedules')).json() if s['id'] == schedule.id)
        assert line['owner']['name'] == an.name and line['when']
        assert (await client.post(f'{path}/enabled?enabled=false')).status_code == 200
        assert (await Schedules.get(schedule.id)).enabled is False
        await client.post(f'{path}/enabled?enabled=true')
        resumed = await Schedules.get(schedule.id)
        assert resumed.enabled is True and resumed.next_run_at
        assert (await client.post(f'{path}/run')).json()['sent'] == ['a'] and ran == [(schedule.id, True)]
        assert (await client.delete(path)).json() == {'ok': True}
        assert (await client.post(f'{path}/run')).status_code == 404


async def test_a_member_is_refused():
    async with _client(admin=False) as client:
        for method, path in (('GET', ''), ('POST', '/x/enabled?enabled=true'), ('POST', '/x/run'), ('DELETE', '/x')):
            assert (await client.request(method, f'/reports/admin/schedules{path}')).status_code == 401
