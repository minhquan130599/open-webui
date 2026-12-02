"""Scheduled reminders API (/api/v1/reminders): the maker's reminders, what a person receives, admin settings."""

from typing import Optional

from fastapi import APIRouter, Depends, HTTPException, status
from pydantic import BaseModel

from open_webui.models.users import Users
from open_webui.remind import schedule as timing_
from open_webui.remind import service
from open_webui.remind.models import Logs, Schedules
from open_webui.remind.settings import get_settings, save_settings
from open_webui.utils.auth import get_admin_user, get_verified_user

router = APIRouter()


class ScheduleForm(BaseModel):
    name: str
    enabled: bool = True
    config: dict


class ConfigForm(BaseModel):
    config: dict


class EnabledForm(BaseModel):
    enabled: bool


class SettingsForm(BaseModel):
    changes: dict


def _bad(detail: str, code: int = status.HTTP_400_BAD_REQUEST):
    raise HTTPException(status_code=code, detail=detail)


async def _settings_for(user) -> dict:
    settings = await get_settings()
    if not settings['remind.enable']:
        _bad('Quản trị viên chưa bật Nhắc việc định kỳ', status.HTTP_404_NOT_FOUND)
    return settings


async def _maker(user) -> dict:
    settings = await _settings_for(user)
    if not await service.can_create(user, settings):
        _bad('Bạn chưa được tạo lịch nhắc', status.HTTP_403_FORBIDDEN)
    return settings


async def _view(schedule, users: Optional[dict] = None) -> dict:
    from open_webui.models.channels import Channels

    names = []
    for target in schedule.config.get('targets') or []:
        channel = await Channels.get_channel_by_id(target['channel_id'])
        names.append(channel.name if channel else target['channel_id'])
    owner = (users or {}).get(schedule.user_id) or await Users.get_user_by_id(schedule.user_id)
    return {
        **schedule.model_dump(),
        'when': timing_.describe(schedule.config['timing']),
        'channel_names': names,
        'owner': {'id': schedule.user_id, 'name': owner.name if owner else '', 'email': owner.email if owner else ''},
    }


async def _own(schedule_id: str, user):
    schedule = await Schedules.get(schedule_id)
    if not schedule or (schedule.user_id != user.id and user.role != 'admin'):
        _bad('Không tìm thấy lịch nhắc', status.HTTP_404_NOT_FOUND)
    return schedule


# ---------------------------------------------------------------- maker


@router.get('/access')
async def access(user=Depends(get_verified_user)):
    settings = await get_settings()
    ready, why = await service.telegram_ready(user.id)
    return {
        'enabled': settings['remind.enable'],
        'can_create': settings['remind.enable'] and await service.can_create(user, settings),
        'is_admin': user.role == 'admin',
        'email': settings['remind.email'],
        'telegram': settings['remind.telegram'],
        'telegram_ready': ready,
        'telegram_why': why,
        'max_schedules': settings['remind.max_schedules'],
        'max_recipients': settings['remind.max_recipients'],
        'max_sends_per_day': settings['remind.max_sends_per_day'],
    }


@router.get('/channels')
async def channels(user=Depends(get_verified_user)):
    """Channels the user may remind (the "+ Add channel" list, and "Select all channels"): only channels they are in."""
    settings = await _maker(user)
    from open_webui.models.channels import Channels

    out = []
    for channel in await service.allowed_channels(user, settings):
        out.append({'id': channel.id, 'name': channel.name, 'members': len(await Channels.get_members_by_channel_id(channel.id))})
    out.sort(key=lambda c: (c['name'] or '').lower())
    return out


class ViewsForm(BaseModel):
    ids: list[str]


@router.post('/channels/views')
async def channel_views(form: ViewsForm, user=Depends(get_verified_user)):
    """Members and roles of many channels in one call (a schedule with many channels, "Select all channels"):
    the allowed channels are read once and the page redraws once. Channels the user may not remind are left out."""
    settings = await _maker(user)
    allowed = {c.id: c for c in await service.allowed_channels(user, settings)}
    return [await service.channel_view(allowed[i]) for i in dict.fromkeys(form.ids[:500]) if i in allowed]


@router.get('/channels/{channel_id}')
async def channel(channel_id: str, user=Depends(get_verified_user)):
    settings = await _maker(user)
    found = next((c for c in await service.allowed_channels(user, settings) if c.id == channel_id), None)
    if not found:
        _bad('Bạn không được nhắc kênh này', status.HTTP_403_FORBIDDEN)
    return await service.channel_view(found)


@router.get('/people')
async def people(query: str = '', user=Depends(get_admin_user)):
    """Admins: anybody (search by name or email)."""
    result = await Users.get_users(filter={'query': query} if query else None, limit=30)
    users = result.get('users') if isinstance(result, dict) else getattr(result, 'users', result)
    return [{'id': u.id, 'name': u.name, 'email': u.email} for u in users or [] if u.role in ('user', 'admin')]


@router.get('/groups')
async def groups(user=Depends(get_admin_user)):
    from open_webui.models.groups import Groups

    rows = await Groups.get_groups(filter={})
    return [{'id': g.id, 'name': g.name, 'members': getattr(g, 'member_count', None)} for g in rows]


@router.get('/schedules')
async def my_schedules(user=Depends(get_verified_user)):
    await _settings_for(user)
    return [await _view(s) for s in await Schedules.list(user.id)]


async def _checked(form_config: dict, user, settings: dict) -> tuple[dict, dict]:
    try:
        config = await service.normalize_config(form_config, user, settings)
    except ValueError as error:
        _bad(str(error))
    recipients = await service.resolve(user.id, config)
    if len(recipients) > settings['remind.max_recipients']:
        _bad(f'Tối đa {settings["remind.max_recipients"]} người nhận mỗi lịch (đang chọn {len(recipients)} người)')
    return config, recipients


@router.post('/schedules')
async def create(form: ScheduleForm, user=Depends(get_verified_user)):
    settings = await _maker(user)
    if await Schedules.count(user.id) >= settings['remind.max_schedules']:
        _bad(f'Tối đa {settings["remind.max_schedules"]} lịch nhắc mỗi người')
    name = (form.name or '').strip()[:200] or 'Lịch nhắc'
    config, _ = await _checked(form.config, user, settings)
    next_run = timing_.next_run(config['timing'], settings['remind.holidays'])
    return await _view(await Schedules.create(user.id, name, form.enabled, config, next_run))


@router.put('/schedules/{schedule_id}')
async def edit(schedule_id: str, form: ScheduleForm, user=Depends(get_verified_user)):
    settings = await _maker(user)
    await _own(schedule_id, user)
    config, _ = await _checked(form.config, user, settings)
    next_run = timing_.next_run(config['timing'], settings['remind.holidays'])
    schedule = await Schedules.update(schedule_id, name=(form.name or '').strip()[:200] or 'Lịch nhắc',
                                      enabled=form.enabled, config=config, next_run_at=next_run)
    return await _view(schedule)


@router.delete('/schedules/{schedule_id}')
async def remove(schedule_id: str, user=Depends(get_verified_user)):
    await _own(schedule_id, user)
    return {'ok': await Schedules.delete(schedule_id)}


@router.post('/schedules/{schedule_id}/test')
async def test(schedule_id: str, user=Depends(get_verified_user)):
    """Send it now to the maker only, as a recipient would get it."""
    await _maker(user)
    schedule = await _own(schedule_id, user)
    return await service.send(schedule, test=True)


@router.post('/preview')
async def preview(form: ConfigForm, user=Depends(get_verified_user)):
    """What the form gives now: the recipients (who is in several channels), the next send time, and the message one
    person would get (a person in several channels when there is one)."""
    from open_webui.models.channels import Channels
    from open_webui.telegram.bots import Bots
    from open_webui.telegram.models import Accounts

    settings = await _maker(user)
    config, recipients = await _checked(form.config, user, settings)
    users = {u.id: u for u in await Users.get_users_by_user_ids(list(recipients))} if recipients else {}
    accounts, bots = await Accounts.by_users(list(recipients)), await Bots.by_users(list(recipients))
    names = {}
    for channel_id in {c for channels in recipients.values() for c in channels}:
        channel = await Channels.get_channel_by_id(channel_id)
        names[channel_id] = channel.name if channel else channel_id
    people = [
        {'id': i, 'name': users[i].name if i in users else i, 'channels': [names[c] for c in channels],
         'telegram': i in accounts and i in bots}
        for i, channels in recipients.items()
    ]
    people.sort(key=lambda p: (-len(p['channels']), p['name'].lower()))
    sample = people[0] if people else None
    message = None
    if sample:
        items = await service.due_items({sample['id']: recipients[sample['id']]}) if config['with_due'] else {}
        message = service.compose(config, names, recipients[sample['id']], items.get(sample['id'], []),
                                  user.name or user.email, len(config['targets']) > 1)
    return {
        'people': people,
        'total': len(people),
        'telegram_linked': sum(1 for p in people if p['telegram']),
        'next_run_at': timing_.next_run(config['timing'], settings['remind.holidays']),
        'when': timing_.describe(config['timing']),
        'sample': {'name': sample['name'], 'channels': sample['channels'], **message} if sample else None,
    }


# ---------------------------------------------------------------- receiving


@router.get('/received')
async def received(user=Depends(get_verified_user)):
    """The reminders this person receives now, what they received lately, and how they receive them."""
    from open_webui.tracker import mailer

    settings = await get_settings()
    out = []
    if settings['remind.enable']:
        for schedule in await Schedules.list():
            if not schedule.enabled:
                continue
            recipients = await service.resolve(schedule.user_id, schedule.config)
            if user.id not in recipients or schedule.user_id == user.id and not schedule.config.get('copy_me'):
                continue
            view = await _view(schedule)
            out.append({
                'id': schedule.id, 'title': schedule.config['title'], 'body': schedule.config['body'],
                'when': view['when'], 'next_run_at': schedule.next_run_at, 'owner': view['owner'],
                'channel_names': view['channel_names'], 'via': schedule.config.get('via') or {},
                'with_due': schedule.config.get('with_due'), 'whole_channel': all(t['mode'] == 'all' for t in schedule.config.get('targets') or []),
            })
    ui = service._ui(user)
    ready, why = await service.telegram_ready(user.id)
    recent = [log.model_dump() for log in await Logs.recent_for_user(user.id, 10)]
    return {
        'schedules': out,
        'recent': recent,
        'prefs': {
            'email': ui.get(mailer.USER_OPT_OUT) is not False,
            'telegram': ui.get(service.TELEGRAM_OPT_IN) is not False,
            'email_address': user.email,
            'telegram_ready': ready,
            'telegram_why': why,
        },
    }


# ---------------------------------------------------------------- admin


@router.get('/admin/settings')
async def admin_settings(user=Depends(get_admin_user)):
    return await get_settings()


@router.post('/admin/settings')
async def admin_save(form: SettingsForm, user=Depends(get_admin_user)):
    try:
        values = await save_settings(form.changes)
    except ValueError as error:
        _bad(str(error))
    # Holidays changed: every reminder's next time follows.
    if 'remind.holidays' in form.changes:
        for schedule in await Schedules.list():
            await Schedules.update(schedule.id, next_run_at=timing_.next_run(schedule.config['timing'], values['remind.holidays']))
    return values


@router.get('/admin/schedules')
async def admin_schedules(user=Depends(get_admin_user)):
    schedules = await Schedules.list()
    users = {u.id: u for u in await Users.get_users_by_user_ids(list({s.user_id for s in schedules}))} if schedules else {}
    return [await _view(s, users) for s in schedules]


@router.post('/admin/schedules/{schedule_id}/enabled')
async def admin_enable(schedule_id: str, form: EnabledForm, user=Depends(get_admin_user)):
    schedule = await Schedules.get(schedule_id)
    if not schedule:
        _bad('Không tìm thấy lịch nhắc', status.HTTP_404_NOT_FOUND)
    settings = await get_settings()
    fields = {'enabled': form.enabled}
    if form.enabled:
        fields['next_run_at'] = timing_.next_run(schedule.config['timing'], settings['remind.holidays'])
    return await _view(await Schedules.update(schedule_id, **fields))
