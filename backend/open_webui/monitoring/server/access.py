"""Monitor page for the SLA, the weekly timesheet reminder and user groups. All of it behind the admin edit session
(reveal key + Google Authenticator code): groups decide what people may see. Every change goes to the history."""

from typing import Optional

from fastapi import APIRouter, Depends, HTTPException, Request
from pydantic import BaseModel, Field

from open_webui.monitoring.server.admin import _client, _engine, record_change, require_session

router = APIRouter(prefix='/api/admin/access', dependencies=[Depends(require_session)])


async def _read(path: str, timeout: int = 20, **params):
    from open_webui.monitoring.server.app import webui

    result = await webui(path, timeout=timeout, **params)
    if result.get('error'):
        raise HTTPException(502, result['error'])
    return result


async def _change(request: Request, path: str, body: BaseModel, group: str) -> dict:
    from open_webui.monitoring.server.app import webui

    engine = _engine()  # no database, no history: refuse before anything changes
    result = await webui(path, method='POST', timeout=30, json_body=body.model_dump())
    if result.get('error'):
        raise HTTPException(502, result['error'])
    changes = result.pop('change', [])
    if changes:
        async with engine.begin() as conn:
            for c in changes:
                await record_change(conn, c['name'], c['label'], group, c['old'], c['new'], _client(request))
    return {**result, 'changed': len(changes)}


@router.get('/settings')
async def get_settings():
    return await _read('/access/settings')


class SlaForm(BaseModel):
    enable: bool
    start: Optional[str] = None
    time: str
    channels: list[str] = []


@router.post('/sla')
async def save_sla(form: SlaForm, request: Request):
    return await _change(request, '/access/sla', form, 'timesheet')


class WeekForm(BaseModel):
    enable: bool
    hours: float
    when: str
    time: str
    channels: list[str] = []


@router.post('/week')
async def save_week(form: WeekForm, request: Request):
    return await _change(request, '/access/week', form, 'timesheet')


@router.get('/week/preview')
async def week_preview():
    return await _read('/access/week/preview', timeout=60)


class EmailForm(BaseModel):
    email: str


@router.post('/week/test')
async def week_test(form: EmailForm):
    from open_webui.monitoring.server.app import webui

    result = await webui('/access/week/test', method='POST', timeout=60, json_body=form.model_dump())
    if result.get('error'):
        raise HTTPException(502, result['error'])
    return result


@router.get('/groups')
async def groups():
    return await _read('/access/groups')


class GroupForm(BaseModel):
    name: str = Field(max_length=200)
    description: str = Field('', max_length=1000)
    timesheet_all: bool = False


@router.post('/groups')
async def create_group(form: GroupForm, request: Request):
    return await _change(request, '/access/groups', form, 'groups')


@router.get('/groups/{group_id}/members')
async def members(group_id: str):
    return await _read(f'/access/groups/{group_id}/members')


class MemberForm(BaseModel):
    user_id: str
    member: bool


@router.post('/groups/{group_id}/members')
async def set_member(group_id: str, form: MemberForm, request: Request):
    return await _change(request, f'/access/groups/{group_id}/members', form, 'groups')


class PermissionForm(BaseModel):
    on: bool


@router.post('/groups/{group_id}/timesheet')
async def set_timesheet_all(group_id: str, form: PermissionForm, request: Request):
    return await _change(request, f'/access/groups/{group_id}/timesheet', form, 'groups')


@router.get('/users')
async def users(q: str = ''):
    return await _read('/access/users', q=q)


@router.get('/changes')
async def changes(group: str):
    """The latest changes made on this page ('timesheet' or 'groups')."""
    from sqlalchemy import text

    async with _engine().connect() as conn:
        found = await conn.execute(
            text(
                """SELECT ts, name, meta FROM perf_event WHERE kind = 'config_change' AND meta->>'group' = :group
                   ORDER BY ts DESC LIMIT 20"""
            ),
            {'group': group},
        )
        return {'items': [dict(r._mapping) for r in found]}
