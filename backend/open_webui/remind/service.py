"""Scheduled reminders: who may make them, who receives them, what each person gets, and sending on time.

Recipients come from channels the maker may use (owners and managers: the channels they run; admins: any channel),
per channel the whole channel, picked members, or members of declared roles ("Members & roles" of the channel).
Admins are left out unless asked (picked by name, or "include admins"); the maker gets a copy only when asked.
Admins can also remind anybody (people) or user groups. A person in several channels gets one message naming
all their channels.

The text is sent exactly as written (the AI does not rewrite it). Optionally each person sees their own items
due soon or overdue in those channels, from the progress tables.

Ways: web notification, email (the reminder mailbox) and Telegram, which goes through each recipient's own bot to
their linked Telegram (and only when the maker has an own bot and a linked Telegram too). A recipient who turned
email or Telegram reminders off in Settings → Notifications does not get them that way.

One worker sends (a lease in report_lock); each reminder goes out at most `remind.max_sends_per_day` times a day.
"""

import asyncio
import datetime as dt
import html
import logging
import random
import time
from typing import Optional

from open_webui.remind import schedule as timing_
from open_webui.remind.models import Logs, ScheduleModel, Schedules
from open_webui.remind.settings import get_settings

log = logging.getLogger(__name__)

LOCK = 'remind_send'
LEASE_SECONDS = 120
CHECK_SECONDS = 30
TITLE_MAX = 200
BODY_MAX = 4000
DUE_BUCKETS = ('overdue', 'today', 'week')  # overdue, due today, due within the week
TELEGRAM_OPT_IN = 'trackerTelegramReminders'  # Settings → Notifications (False = turned off)


# ---------------------------------------------------------------- who may do what


def _project(channels: list) -> list:
    return [c for c in channels if c.type != 'dm' and not getattr(c, 'deleted_at', None) and not getattr(c, 'archived_at', None)]


async def allowed_channels(user, settings: dict) -> list:
    """Channels the user may remind, always among the channels they are in (an admin too: a channel an admin has
    not joined is neither shown nor accepted); by the admin's choice, the ones they run (owner or manager) or all
    of them."""
    from open_webui.tracker import mywork

    if user.role == 'admin':
        return _project(await mywork.readable_channels(user))
    if settings['remind.who'] == 'admins':
        return []
    if settings['remind.who'] == 'members':
        return _project(await mywork.readable_channels(user))
    return _project(await mywork.managed_channels(user))


async def can_create(user, settings: dict) -> bool:
    if not settings['remind.enable'] or user.role not in ('user', 'admin'):
        return False
    return user.role == 'admin' or bool(await allowed_channels(user, settings))


async def telegram_ready(user_id: str) -> tuple[bool, str]:
    from open_webui.telegram.deliver import reachable

    return await reachable(user_id)


# ---------------------------------------------------------------- channels as the form shows them


async def channel_view(channel) -> dict:
    """Members (with Telegram status) and declared roles of a channel, for "1. Remind whom"."""
    from open_webui.telegram.bots import Bots
    from open_webui.telegram.models import Accounts
    from open_webui.tracker import team

    data = await team.team(channel)
    members = [m for m in data['members'] if not m['left']]
    ids = [m['id'] for m in members]
    accounts, bots = await Accounts.by_users(ids), await Bots.by_users(ids)
    return {
        'id': channel.id,
        'name': channel.name,
        'members': [
            {
                'id': m['id'],
                'name': m['name'],
                'email': m['email'],
                'is_admin': m['is_admin'],
                'is_owner': m['is_owner'],
                'is_manager': m['is_manager'],
                'telegram': m['id'] in accounts and m['id'] in bots,
            }
            for m in members
        ],
        'roles': [{'key': r['key'], 'name': r['ten'], 'ids': [i for i in r['ids'] if i in ids]} for r in data['roles']],
    }


# ---------------------------------------------------------------- the form


def _text(value, limit: int, what: str, required: bool = True) -> str:
    text = str(value or '').strip()
    if required and not text:
        raise ValueError(f'{what}: không được để trống')
    if len(text) > limit:
        raise ValueError(f'{what}: tối đa {limit} ký tự')
    return text


async def normalize_config(raw: dict, user, settings: dict) -> dict:
    """The form checked against what the maker may do. Raises ValueError with a reason in words."""
    allowed = {c.id for c in await allowed_channels(user, settings)}
    targets, seen = [], set()
    for target in raw.get('targets') or []:
        channel_id = str((target or {}).get('channel_id') or '')
        if channel_id in seen:
            continue
        if channel_id not in allowed:
            raise ValueError('Có kênh bạn không được nhắc (chỉ các kênh bạn đang tham gia và được phép nhắc)')
        mode = target.get('mode') or 'all'
        if mode not in ('all', 'pick', 'roles'):
            raise ValueError('Cách chọn người nhận không đúng')
        seen.add(channel_id)
        targets.append({
            'channel_id': channel_id,
            'mode': mode,
            'user_ids': [str(i) for i in target.get('user_ids') or []][:1000] if mode == 'pick' else [],
            'roles': [str(r) for r in target.get('roles') or []][:100] if mode == 'roles' else [],
        })
    admin = user.role == 'admin'
    people = [str(i) for i in raw.get('people') or []][:1000] if admin else []
    groups = [str(i) for i in raw.get('groups') or []][:100] if admin else []
    copy_me = bool(raw.get('copy_me'))
    if not targets and not people and not groups and not copy_me:
        raise ValueError('Chọn ít nhất một kênh hoặc người nhận')
    for target in targets:
        if target['mode'] == 'pick' and not target['user_ids']:
            raise ValueError('Kênh chọn người: hãy chọn ít nhất một người')
        if target['mode'] == 'roles' and not target['roles']:
            raise ValueError('Kênh theo vai trò: hãy chọn ít nhất một vai trò')
    via_raw = raw.get('via') or {}
    via = {
        'notify': bool(via_raw.get('notify', True)),
        'email': bool(via_raw.get('email')) and settings['remind.email'],
        'telegram': bool(via_raw.get('telegram')) and settings['remind.telegram'],
    }
    if via['telegram']:
        ok, why = await telegram_ready(user.id)
        if not ok:
            raise ValueError(f'Gửi qua Telegram cần bot riêng và Telegram đã liên kết của bạn: bạn {why} '
                             '(Cài đặt → Tài khoản → Telegram)')
    if not any(via.values()):
        raise ValueError('Chọn ít nhất một cách gửi')
    return {
        'targets': targets,
        'people': people,
        'groups': groups,
        'include_admins': bool(raw.get('include_admins')),
        'copy_me': copy_me,
        'title': _text(raw.get('title'), TITLE_MAX, 'Tiêu đề'),
        'body': _text(raw.get('body'), BODY_MAX, 'Nội dung'),
        'with_due': bool(raw.get('with_due', True)),
        'timing': timing_.normalize_timing(raw.get('timing') or {}),
        'via': via,
    }


# ---------------------------------------------------------------- recipients


async def resolve(maker_id: str, config: dict) -> dict[str, list[str]]:
    """Who receives the reminder: user id -> the channels of the reminder they are in (empty for people added by
    name or group). Accounts that are disabled are left out."""
    from open_webui.models.channels import Channels
    from open_webui.models.groups import Groups
    from open_webui.models.users import Users
    from open_webui.tracker import team

    out: dict[str, list[str]] = {}
    admins: set[str] = set()
    for target in config.get('targets') or []:
        channel = await Channels.get_channel_by_id(target['channel_id'])
        if not channel:
            continue
        data = await team.team(channel)
        members = {m['id']: m for m in data['members'] if not m['left']}
        admins |= {i for i, m in members.items() if m['is_admin']}
        if target['mode'] == 'pick':
            ids = [i for i in target['user_ids'] if i in members]
        elif target['mode'] == 'roles':
            wanted = set(target['roles'])
            ids = [i for r in data['roles'] if r['key'] in wanted for i in r['ids'] if i in members]
            ids = [i for i in ids if config.get('include_admins') or not members[i]['is_admin']]
        else:
            ids = [i for i, m in members.items() if config.get('include_admins') or not m['is_admin']]
        for user_id in ids:
            if user_id == maker_id:
                continue  # the maker gets a copy only when asked
            channels = out.setdefault(user_id, [])
            if channel.id not in channels:
                channels.append(channel.id)
    extra = list(config.get('people') or [])
    if config.get('groups'):
        for ids in (await Groups.get_group_user_ids_by_ids(config['groups'])).values():
            extra += ids
    for user_id in extra:
        if user_id != maker_id:
            out.setdefault(user_id, [])
    if config.get('copy_me'):
        mine = [t['channel_id'] for t in config.get('targets') or []]
        out[maker_id] = out.get(maker_id) or mine
    if out:
        active = {u.id for u in await Users.get_users_by_user_ids(list(out)) if u.role in ('user', 'admin')}
        out = {i: c for i, c in out.items() if i in active}
    return out


# ---------------------------------------------------------------- what each person gets


async def due_items(recipients: dict[str, list[str]]) -> dict[str, list]:
    """Each person's open items due soon or overdue, in the reminder's channels (all their channels for people added
    by name or group)."""
    from open_webui.models.channels import Channels
    from open_webui.tracker import mywork

    wanted = {c for channels in recipients.values() for c in channels}
    by_person: dict[str, list] = {}
    loose = [u for u, channels in recipients.items() if not channels]
    channels = [c for c in [await Channels.get_channel_by_id(i) for i in wanted] if c]
    entries = await mywork.collect(channels) if channels else []
    for user_id, mine in recipients.items():
        if mine:
            by_person[user_id] = [e for e in entries if e.channel_id in mine and user_id in e.owner_ids and e.bucket in DUE_BUCKETS]
    for user_id in loose:
        from open_webui.models.users import Users

        user = await Users.get_user_by_id(user_id)
        if user:
            own = await mywork.collect(await mywork.readable_channels(user))
            by_person[user_id] = [e for e in own if user_id in e.owner_ids and e.bucket in DUE_BUCKETS]
    return by_person


def _date_vn(value: Optional[str]) -> str:
    return f'{value[8:10]}/{value[5:7]}' if value and len(value) >= 10 else (value or '')


def compose(config: dict, channel_names: dict[str, str], channels: list[str], items: list, maker: str,
            several: bool) -> dict:
    """The reminder for one person: title (with their channel when the reminder covers several channels), the text
    exactly as written, their due items by channel; as plain text, email HTML and Telegram HTML."""
    title = config['title']
    if several and channels:
        title += f' · #{channel_names.get(channels[0], "")}' if len(channels) == 1 else f' · {len(channels)} kênh'
    names = [f'#{channel_names.get(c, "")}' for c in channels]
    groups: dict[str, list] = {}
    for entry in items or []:
        groups.setdefault(entry.channel_name, []).append(entry)
    lines = [f'Kênh: {", ".join(names)}'] if names else []
    lines.append(config['body'])
    if config.get('with_due') and groups:
        lines.append('Việc của bạn đến hạn:')
        for name, entries in groups.items():
            lines.append(f'#{name}')
            lines += [f'• {e.ten}' + (f' – hạn {_date_vn(e.han)}' if e.han else '') + (' (quá hạn)' if e.bucket == 'overdue' else '')
                      for e in entries]
    footer = f'Gửi bởi {maker} qua NCS AI'
    esc = html.escape
    tg = [f'<b>{esc(title)}</b>']
    if names:
        tg.append(f'<i>Kênh: {esc(", ".join(names))}</i>')
    tg.append(esc(config['body']))
    if config.get('with_due') and groups:
        tg.append('<b>Việc của bạn đến hạn</b>')
        for name, entries in groups.items():
            tg.append(f'#{esc(name)}\n' + '\n'.join(
                f'• {esc(e.ten)}' + (f' – hạn {_date_vn(e.han)}' if e.han else '') + (' <b>(quá hạn)</b>' if e.bucket == 'overdue' else '')
                for e in entries))
    tg.append(f'<i>{esc(footer)}</i>')
    body_html = esc(config['body']).replace('\n', '<br>')
    due_html = ''
    if config.get('with_due') and groups:
        due_html = '<h3 style="font-size:15px;margin:18px 0 6px">Việc của bạn đến hạn</h3>' + ''.join(
            f'<div style="margin:8px 0 2px;font-weight:600">#{esc(name)}</div><ul style="margin:0;padding-left:18px">'
            + ''.join(f'<li>{esc(e.ten)}' + (f' – hạn {_date_vn(e.han)}' if e.han else '')
                      + (' <b style="color:#b91c1c">(quá hạn)</b>' if e.bucket == 'overdue' else '') + '</li>' for e in entries)
            + '</ul>'
            for name, entries in groups.items()
        )
    email = (
        '<div style="font-family:Arial,sans-serif;font-size:14px;color:#111827;max-width:640px">'
        f'<h2 style="font-size:18px;margin:0 0 8px">{esc(title)}</h2>'
        + (f'<div style="color:#6b7280;margin-bottom:12px">Kênh: {esc(", ".join(names))}</div>' if names else '')
        + f'<div style="line-height:1.6">{body_html}</div>{due_html}'
        f'<p style="color:#6b7280;font-size:12px;margin-top:20px">{esc(footer)}</p></div>'
    )
    return {'title': title, 'text': '\n'.join(lines + [footer]), 'telegram': '\n\n'.join(tg), 'email': email}


# ---------------------------------------------------------------- sending


def _ui(user) -> dict:
    settings = user.settings.model_dump() if hasattr(user.settings, 'model_dump') else user.settings
    return ((settings or {}).get('ui') or {}) if user else {}


async def _notify(schedule_id: str, run: int, user_id: str, channels: list[str], message: str, actor_id: str) -> bool:
    from open_webui.internal.db import get_async_db_context
    from open_webui.models.notifications import emit_changes, insert_notifications

    channel = channels[0] if channels else None
    async with get_async_db_context() as db:
        if channel:
            done = await insert_notifications(
                recipients={user_id: 'tracker.due'}, event_key=f'remind:{schedule_id}:{run}:{user_id}',
                resource_type='channel', resource_id=channel, object_type='channel', object_id=channel,
                data={'message': message[:2000], 'kind': 'scheduled'}, db=db,
            )
        else:
            done = await insert_notifications(
                recipients={user_id: 'system.announcement'}, event_key=f'remind:{schedule_id}:{run}:{user_id}',
                data={'message': message[:2000]}, db=db,
            )
        await db.commit()
    if done:
        await emit_changes(done)
    return bool(done)


async def send(schedule: ScheduleModel, test: bool = False) -> dict:
    """Send the reminder now (test: only to its maker, as one recipient would get it). Returns the counts."""
    from open_webui.models.channels import Channels
    from open_webui.models.users import Users
    from open_webui.telegram.deliver import NotReachable, send_to_user
    from open_webui.tracker import mailer

    settings = await get_settings()
    config = schedule.config
    maker = await Users.get_user_by_id(schedule.user_id)
    result = {'people': 0, 'notify': 0, 'email': 0, 'telegram': 0, 'skipped': [], 'errors': []}
    if not maker or not await can_create(maker, settings):
        result['errors'].append('Người tạo không còn quyền tạo nhắc việc')
        return result
    if test:
        recipients = {maker.id: [t['channel_id'] for t in config.get('targets') or []]}
    else:
        recipients = await resolve(maker.id, config)
    result['people'] = len(recipients)
    channel_names = {}
    for channel_id in {c for channels in recipients.values() for c in channels}:
        channel = await Channels.get_channel_by_id(channel_id)
        channel_names[channel_id] = channel.name if channel else channel_id
    items = await due_items(recipients) if config.get('with_due') else {}
    several = len(config.get('targets') or []) > 1
    via = config.get('via') or {}
    mail_settings = await mailer.settings() if via.get('email') and settings['remind.email'] else None
    mail_ok = bool(mail_settings and mail_settings.get('enable') and not mailer.missing(mail_settings))
    if via.get('email') and settings['remind.email'] and not mail_ok:
        result['errors'].append('Email nhắc việc chưa được cấu hình (trang giám sát → Email nhắc việc)')
    telegram_on = via.get('telegram') and settings['remind.telegram'] and (await telegram_ready(maker.id))[0]
    run = time.time_ns()
    sent_to: dict[str, list[str]] = {}
    for user_id, channels in recipients.items():
        user = maker if user_id == maker.id else await Users.get_user_by_id(user_id)
        if not user:
            continue
        message = compose(config, channel_names, channels, items.get(user_id, []), maker.name or maker.email, several)
        if test:
            message['title'] = f'[Gửi thử] {message["title"]}'
        ways: list[str] = []
        if via.get('notify', True):
            try:
                if await _notify(schedule.id, run, user_id, channels, f'{message["title"]}: {config["body"]}', maker.id):
                    ways.append('notify')
            except Exception as error:
                result['errors'].append(f'Thông báo {user.name}: {error}')
        if mail_ok and user.email and '@' in user.email and _ui(user).get(mailer.USER_OPT_OUT) is not False:
            try:
                await mailer.send(user.email, message['title'], message['email'], mail_settings)
                ways.append('email')
            except Exception as error:
                result['errors'].append(f'Email {user.email}: {error}')
        if telegram_on and _ui(user).get(TELEGRAM_OPT_IN) is not False:
            try:
                await send_to_user(user_id, message['telegram'])
                ways.append('telegram')
            except NotReachable as why:
                result['skipped'].append(f'{user.name}: Telegram {why}')
            except Exception as error:
                result['errors'].append(f'Telegram {user.name}: {error}')
        for way in ways:
            result[way] += 1
        if ways:
            sent_to[user_id] = ways
    await Logs.add(schedule.id, config['title'], sent_to, test=test)
    result['skipped'] = result['skipped'][:50]
    result['errors'] = result['errors'][:50]
    return result


async def _today() -> str:
    from open_webui.reports.schedule import TZ

    return dt.datetime.now(TZ).date().isoformat()


async def run_due() -> int:
    """Send every reminder whose time came; returns how many went out."""
    settings = await get_settings()
    if not settings['remind.enable']:
        return 0
    now = time.time_ns()
    count = 0
    for schedule in await Schedules.due(now):
        today = await _today()
        sends = schedule.sends or {}
        used = sends.get('count', 0) if sends.get('day') == today else 0
        fields = {'next_run_at': timing_.next_run(schedule.config['timing'], settings['remind.holidays'])}
        if used >= settings['remind.max_sends_per_day']:
            fields['last_result'] = {**(schedule.last_result or {}), 'errors': [
                f'Đã gửi {used} lần hôm nay (tối đa {settings["remind.max_sends_per_day"]}): bỏ qua lần này']}
        else:
            try:
                result = await send(schedule)
            except Exception as error:
                log.exception('Reminder %s failed', schedule.id)
                result = {'people': 0, 'errors': [str(error)[:300]]}
            fields.update(last_run_at=now, last_result=result, sends={'day': today, 'count': used + 1})
            count += 1
        await Schedules.update(schedule.id, **fields)
    return count


async def remind_loop() -> None:
    from open_webui.reports.models import Locks

    log.info('Scheduled reminders started')
    lease_id = None
    while True:
        try:
            await asyncio.sleep(CHECK_SECONDS + random.uniform(0, 5))
            held = await Locks.acquire(LOCK, LEASE_SECONDS, lease_id)
            if not held:
                lease_id = None
                continue
            lease_id = held['lease_id']
            sent = await run_due()
            if sent:
                log.info('Scheduled reminders: %s sent', sent)
        except asyncio.CancelledError:
            if lease_id:
                try:
                    await asyncio.shield(Locks.release(LOCK, lease_id))
                except BaseException:
                    pass
            raise
        except Exception:
            log.exception('Scheduled reminders loop failed')
