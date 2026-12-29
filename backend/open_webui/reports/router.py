"""Scheduled reports API (/api/v1/reports): the user's schedules, preview and test send, reports they receive,
Telegram chats they linked, and the admin settings."""

from typing import Optional

from fastapi import APIRouter, Depends, HTTPException, status
from pydantic import BaseModel

from open_webui.models.users import Users
from open_webui.reports import build, service
from open_webui.reports.models import Schedules
from open_webui.reports.schedule import describe, next_run, normalize_config
from open_webui.reports.settings import get_settings, public, save_settings
from open_webui.utils.auth import get_admin_user, get_verified_user

router = APIRouter()


class ScheduleForm(BaseModel):
    name: str
    enabled: bool = True
    config: dict = {}


class SettingsForm(BaseModel):
    changes: dict


def _bad(message: str):
    raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=message)


async def _settings_or_404() -> dict:
    settings = await get_settings()
    if not settings['reports.enable']:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail='Báo cáo định kỳ đang tắt')
    return settings


async def _require_creator(user) -> dict:
    settings = await _settings_or_404()
    if not await build.can_create(user, settings):
        raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail='Bạn không có quyền tạo báo cáo định kỳ')
    return settings


def _view(schedule, users: Optional[dict] = None) -> dict:
    out = schedule.model_dump(exclude={'last_digest'})
    out['when'] = describe(schedule.config or {})
    if users is not None:
        owner = users.get(schedule.user_id)
        out['owner'] = {'id': schedule.user_id, 'name': owner.name if owner else '', 'email': owner.email if owner else ''}
    return out


async def _validated(user, form: ScheduleForm, settings: dict, schedule_id: Optional[str] | bool = None) -> dict:
    """`schedule_id`: None when creating, the id when updating, False for preview / test (name not checked)."""
    name = (form.name or '').strip()[:200]
    if not name:
        _bad('Đặt tên cho báo cáo')
    if schedule_id is not False and any(
        s.id != schedule_id and s.name.strip().lower() == name.lower() for s in await Schedules.list(user.id)
    ):
        _bad(f'Đã có báo cáo tên "{name}". Đặt tên khác để dễ phân biệt.')
    try:
        config = normalize_config(form.config)
    except ValueError as error:
        _bad(str(error))
    allowed = {c.id for c in await build.eligible_channels(user, settings)}
    if config['scope'] == 'pick':
        config['channel_ids'] = [c for c in config['channel_ids'] if c in allowed]
        if not config['channel_ids']:
            _bad('Không có kênh nào bạn được chọn trong báo cáo')
        if len(config['channel_ids']) > settings['reports.max_channels']:
            _bad(f'Tối đa {settings["reports.max_channels"]} kênh mỗi báo cáo')
    if not settings['reports.allow_prompt']:
        config['prompt'] = ''
    if config['email']['enabled'] and not settings['reports.email.enable']:
        _bad('Quản trị viên chưa bật gửi qua email')
    if config['telegram']['enabled']:
        # Only to the owner's own Telegram, through the owner's own bot (no shared bot, no invited chats).
        if not settings['reports.telegram.enable']:
            _bad('Quản trị viên chưa bật gửi qua Telegram')
        from open_webui.telegram.deliver import reachable

        ok, why = await reachable(user.id)
        if not ok:
            _bad(f'Gửi qua Telegram cần bot riêng và Telegram đã liên kết: bạn {why} (Cài đặt → Tài khoản → Telegram)')
        config['telegram']['link_ids'] = ['account']
    return {'name': name, 'config': config}


# ---------------------------------------------------------------- user


@router.get('/access')
async def access(user=Depends(get_verified_user)):
    """What the reports page shows this user (also whether the sidebar shows it)."""
    settings = await get_settings()
    can = await build.can_create(user, settings)
    receiving = await _receiving(user) if settings['reports.enable'] else []
    show = settings['reports.enable'] and (can or (settings['reports.hidden_mode'] == 'receiving' and bool(receiving)))
    return {
        'enabled': settings['reports.enable'],
        'can_create': can,
        'show': bool(show),
        'allow_prompt': settings['reports.allow_prompt'],
        'allow_outside': settings['reports.allow_outside'],
        'email_enabled': settings['reports.email.enable'],
        'telegram_enabled': settings['reports.telegram.enable'],
        'telegram_paused': False,
        'telegram_bot': '',
        'allow_groups': False,
        'max_schedules': settings['reports.max_schedules'],
        'max_channels': settings['reports.max_channels'],
        'default_prompt': settings['reports.default_prompt'],
        'owners_only': settings['reports.who'] == 'owners' and user.role != 'admin',
        'email': user.email,
    }


@router.get('/channels')
async def channels(user=Depends(get_verified_user)):
    settings = await _require_creator(user)
    return [{'id': c.id, 'name': c.name} for c in await build.eligible_channels(user, settings)]


@router.get('/')
async def list_schedules(user=Depends(get_verified_user)):
    await _settings_or_404()
    return [_view(s) for s in await Schedules.list(user.id)]


@router.post('/')
async def create_schedule(form: ScheduleForm, user=Depends(get_verified_user)):
    settings = await _require_creator(user)
    if await Schedules.count(user.id) >= settings['reports.max_schedules']:
        _bad(f'Tối đa {settings["reports.max_schedules"]} lịch báo cáo mỗi người')
    data = await _validated(user, form, settings)
    schedule = await Schedules.create(user.id, data['name'], form.enabled, data['config'], next_run(data['config']))
    return _view(schedule)


async def _own(schedule_id: str, user):
    schedule = await Schedules.get(schedule_id)
    if not schedule or (schedule.user_id != user.id):
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail='Không có lịch báo cáo này')
    return schedule


@router.put('/{schedule_id}')
async def update_schedule(schedule_id: str, form: ScheduleForm, user=Depends(get_verified_user)):
    settings = await _require_creator(user)
    await _own(schedule_id, user)
    data = await _validated(user, form, settings, schedule_id)
    schedule = await Schedules.update(
        schedule_id, name=data['name'], enabled=form.enabled, config=data['config'], next_run_at=next_run(data['config'])
    )
    await service.cancel_jobs(schedule_id)
    return _view(schedule)


@router.delete('/{schedule_id}')
async def delete_schedule(schedule_id: str, user=Depends(get_verified_user)):
    await _own(schedule_id, user)
    await service.cancel_jobs(schedule_id)
    return {'ok': await Schedules.delete(schedule_id)}


@router.post('/preview')
async def preview(form: ScheduleForm, user=Depends(get_verified_user)):
    """The report as it would be sent now, from the settings on the form (saved or not)."""
    settings = await _require_creator(user)
    data = await _validated(user, form, settings, schedule_id=False)
    built = await build.build(data['name'], user, data['config'], settings)
    return {k: built[k] for k in ('subject', 'html', 'telegram', 'totals', 'channels')}


@router.post('/test')
async def send_test(form: ScheduleForm, user=Depends(get_verified_user)):
    """Send the report now to the user's own email and the chosen Telegram chats (nobody else)."""
    settings = await _require_creator(user)
    data = await _validated(user, form, settings, schedule_id=False)
    built = await build.build(data['name'], user, data['config'], settings)
    return await service.deliver(data['name'], user, data['config'], settings, built, test=True)


async def _receiving(user) -> list:
    email = (user.email or '').lower()
    if not email:
        return []
    out = []
    for schedule in await Schedules.list():
        if schedule.user_id != user.id and email in ((schedule.config or {}).get('email') or {}).get('to', []):
            out.append(schedule)
    return out


@router.get('/receiving')
async def receiving(user=Depends(get_verified_user)):
    """Reports others send to this user's email, so they can stop receiving them."""
    await _settings_or_404()
    schedules = await _receiving(user)
    owners = {u.id: u for u in await Users.get_users_by_user_ids(list({s.user_id for s in schedules}))} if schedules else {}
    return [
        {
            'id': s.id,
            'name': s.name,
            'when': describe(s.config or {}),
            'enabled': s.enabled,
            'owner': owners[s.user_id].name if s.user_id in owners else '',
            'channels': len(s.config.get('channel_ids') or []) if s.config.get('scope') == 'pick' else None,
        }
        for s in schedules
    ]


@router.post('/receiving/{schedule_id}/unsubscribe')
async def unsubscribe(schedule_id: str, user=Depends(get_verified_user)):
    schedule = await Schedules.get(schedule_id)
    email = (user.email or '').lower()
    if not schedule or email not in ((schedule.config or {}).get('email') or {}).get('to', []):
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail='Bạn không nhận báo cáo này')
    config = dict(schedule.config)
    config['email'] = {**config['email'], 'to': [a for a in config['email']['to'] if a != email]}
    await Schedules.update(schedule_id, config=config)
    return {'ok': True}


# ---------------------------------------------------------------- Telegram


async def _account(user):
    from open_webui.telegram.models import Accounts

    return await Accounts.by_user(user.id)


@router.get('/telegram')
async def telegram_links(user=Depends(get_verified_user)):
    """Where reports can go by Telegram: only the user's own linked Telegram ("My Telegram"), through the user's
    own bot. Chats invited with a link of the old shared bot are no longer offered."""
    await _settings_or_404()
    account = await _account(user)
    if not account:
        return []
    from open_webui.telegram.deliver import reachable

    ok, why = await reachable(user.id)
    return [{
        'id': 'account',
        'user_id': user.id,
        'chat_id': account.telegram_user_id,
        'chat_title': (f'@{account.username}' if account.username else (account.display_name or '')) + ('' if ok else f' ({why})'),
        'chat_type': 'account',
        'created_at': account.linked_at,
        'linked_at': account.linked_at,
    }]


@router.post('/telegram/link')
async def telegram_new_link(user=Depends(get_verified_user)):
    _bad('Báo cáo chỉ gửi tới Telegram của bạn, qua bot riêng: cài ở Cài đặt → Tài khoản → Telegram')


@router.delete('/telegram/{link_id}')
async def telegram_unlink(link_id: str, user=Depends(get_verified_user)):
    from open_webui.reports.models import TelegramLinks

    return {'ok': await TelegramLinks.delete(link_id, user.id)}


# ---------------------------------------------------------------- admin


@router.get('/admin/settings')
async def admin_get_settings(user=Depends(get_admin_user)):
    return public(await get_settings())


@router.post('/admin/settings')
async def admin_save_settings(form: SettingsForm, user=Depends(get_admin_user)):
    try:
        values = await save_settings(form.changes)
    except ValueError as error:
        _bad(str(error))
    return public(values)


# Every user's schedules, for the admin page Settings → Scheduled reports.


async def _any_schedule(schedule_id: str):
    schedule = await Schedules.get(schedule_id)
    if not schedule:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail='Không có lịch báo cáo này')
    return schedule


@router.get('/admin/schedules')
async def admin_schedules(user=Depends(get_admin_user)):
    schedules = await Schedules.list()
    users = {u.id: u for u in await Users.get_users_by_user_ids(list({s.user_id for s in schedules}))} if schedules else {}
    return [_view(s, users) for s in schedules]


@router.post('/admin/schedules/{schedule_id}/enabled')
async def admin_set_enabled(schedule_id: str, enabled: bool, user=Depends(get_admin_user)):
    schedule = await _any_schedule(schedule_id)
    await Schedules.update(
        schedule_id, enabled=enabled, next_run_at=next_run(schedule.config) if enabled else schedule.next_run_at
    )
    await service.cancel_jobs(schedule_id)
    return {'ok': True}


@router.post('/admin/schedules/{schedule_id}/run')
async def admin_run(schedule_id: str, user=Depends(get_admin_user)):
    return await service.run(await _any_schedule(schedule_id), force=True)


@router.delete('/admin/schedules/{schedule_id}')
async def admin_delete(schedule_id: str, user=Depends(get_admin_user)):
    await service.cancel_jobs(schedule_id)
    return {'ok': await Schedules.delete(schedule_id)}
