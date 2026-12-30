"""SLA, weekly timesheet reminder and user groups, changed from the monitor page.

Same rules and same stored values as the NCS AI admin pages. Every change answers `change`: what was and what is now,
[{'name', 'label', 'old', 'new'}], which the monitor writes to its history (monitoring/server/access.py).
"""

from copy import deepcopy
from typing import Optional

from open_webui.models.config import Config
from open_webui.models.groups import GroupForm, Groups, GroupUpdateForm
from open_webui.models.users import Users

SEE_ALL = 'timesheet_all'  # user.permissions.features: read the timesheets of every project (tracker.timesheet)
FOUND_AT_ONCE = 20
SLA_LABELS = {
    'enable': 'SLA việc quá hạn',
    'start': 'SLA: tính việc có hạn từ ngày',
    'time': 'SLA: giờ gửi email',
    'channels': 'SLA: kênh áp dụng',
}
WEEK_LABELS = {
    'enable': 'Nhắc timesheet hằng tuần',
    'hours': 'Nhắc timesheet: số giờ mỗi tuần',
    'when': 'Nhắc timesheet: ngày gửi',
    'time': 'Nhắc timesheet: giờ gửi',
    'channels': 'Nhắc timesheet: người của kênh',
}


class AccessError(ValueError):
    """Shown to the person."""


# ---- SLA and weekly timesheet reminder ----


async def _projects() -> dict[str, str]:
    from open_webui.models.channels import Channels
    from open_webui.tracker import mywork

    channels = mywork.project_channels(await Channels.get_channels())
    return {c.id: c.name for c in sorted(channels, key=lambda c: (c.name or '').lower())}


async def settings() -> dict:
    from open_webui.tracker import sla, timesheet_week

    return {
        'sla': await sla.get_settings(),
        'week': await timesheet_week.get_settings(),
        'known': [{'id': i, 'name': name} for i, name in (await _projects()).items()],
    }


async def _changed(prefix: str, labels: dict[str, str], old: dict, new: dict) -> list[dict]:
    names = await _projects()

    def shown(key, value):
        return ([names.get(c, c) for c in value] or 'mọi dự án') if key == 'channels' else value

    return [
        {'name': f'{prefix}.{key}', 'label': label, 'old': shown(key, old[key]), 'new': shown(key, new[key])}
        for key, label in labels.items()
        if old[key] != new[key]
    ]


async def save_sla(enable: bool, start: Optional[str], at: str, channels: list[str]) -> dict:
    from open_webui.tracker import sla

    old = await sla.get_settings()
    new = await sla.save_settings(enable, start, at, channels)
    return {'settings': new, 'change': await _changed('tracker.sla', SLA_LABELS, old, new)}


async def save_week(enable: bool, hours: float, when: str, at: str, channels: list[str]) -> dict:
    from open_webui.tracker import timesheet_week

    old = await timesheet_week.get_settings()
    new = await timesheet_week.save_settings(enable, hours, when, at, channels)
    return {'settings': new, 'change': await _changed('tracker.timesheet_week', WEEK_LABELS, old, new)}


async def send_week_sample(email: str) -> dict:
    """The email with the current week of the account with this address, sent to it."""
    from open_webui.tracker import timesheet_week

    user = await Users.get_user_by_email(email.strip())
    if not user:
        raise AccessError('Không có tài khoản nào dùng email này')
    await timesheet_week.send_sample(user)
    return {'email': user.email}


# ---- Groups ----


def _grants(group) -> bool:
    return bool(((group.permissions or {}).get('features') or {}).get(SEE_ALL))


def _parent_granting(group, by_id: dict) -> Optional[str]:
    """The nearest parent group that gives the permission, which its child groups get too."""
    seen = {group.id}
    above = by_id.get(group.parent_group_id)
    while above and above.id not in seen:
        if _grants(above):
            return above.name
        seen.add(above.id)
        above = by_id.get(above.parent_group_id)
    return None


async def groups() -> dict:
    listed = await Groups.get_groups({})
    by_id = {g.id: g for g in listed}
    everyone = ((await Config.get('user.permissions') or {}).get('features') or {}).get(SEE_ALL)
    return {
        'everyone': bool(everyone),  # the default permissions already give it to every user
        'groups': [
            {
                'id': g.id,
                'name': g.name,
                'description': g.description or '',
                'members': g.member_count or 0,
                'timesheet_all': _grants(g),
                'timesheet_from': _parent_granting(g, by_id),
            }
            for g in sorted(listed, key=lambda g: (g.name or '').lower())
        ],
    }


def _person(user) -> dict:
    return {'id': user.id, 'name': user.name or user.email, 'email': user.email, 'role': user.role}


async def _group(group_id: str):
    group = await Groups.get_group_by_id(group_id)
    if not group:
        raise AccessError('Nhóm này không còn')
    return group


async def members(group_id: str) -> dict:
    group = await _group(group_id)
    users = await Users.get_users_by_group_id(group.id)
    return {
        'id': group.id,
        'name': group.name,
        'members': sorted((_person(u) for u in users), key=lambda u: u['name'].lower()),
    }


async def find_users(query: str) -> dict:
    found = await Users.get_users(
        filter={'query': query.strip(), 'roles': ['!pending']},
        sort={'order_by': 'name', 'direction': 'asc'},
        limit=FOUND_AT_ONCE,
    )
    return {'users': [_person(u) for u in found['users']], 'total': found['total']}


async def create_group(name: str, description: str, timesheet_all: bool) -> tuple:
    """(group, change). The group gives nothing but the timesheet permission when asked for."""
    name = name.strip()
    if not name:
        raise AccessError('Nhập tên nhóm')
    if any((g.name or '').strip().lower() == name.lower() for g in await Groups.get_all_groups()):
        raise AccessError(f'Đã có nhóm tên "{name}"')
    owner = await Users.get_super_admin_user()
    group = await Groups.insert_new_group(
        owner.id if owner else '',
        GroupForm(
            name=name,
            description=description.strip(),
            permissions={'features': {SEE_ALL: True}} if timesheet_all else None,
        ),
    )
    new = 'tạo nhóm, xem bảng giờ mọi dự án' if timesheet_all else 'tạo nhóm'
    return group, [{'name': f'group.{group.id}', 'label': f'Nhóm {name}', 'old': None, 'new': new}]


async def set_timesheet_all(group_id: str, on: bool) -> tuple:
    """(group, change). Every other permission of the group stays as it is."""
    group = await _group(group_id)
    if _grants(group) == on:
        return group, []
    permissions = deepcopy(group.permissions or {})
    permissions['features'] = {**(permissions.get('features') or {}), SEE_ALL: on}
    updated = await Groups.update_group_by_id(
        group.id, GroupUpdateForm(name=group.name, description=group.description or '', permissions=permissions)
    )
    label = f'Nhóm {group.name}: xem bảng giờ mọi dự án'
    return updated, [{'name': f'group.{group.id}', 'label': label, 'old': not on, 'new': on}]


async def set_member(group_id: str, user_id: str, member: bool) -> tuple:
    """(group, change). One person put in the group or taken out."""
    group = await _group(group_id)
    user = await Users.get_user_by_id(user_id)
    if not user:
        raise AccessError('Tài khoản này không còn')
    if (user.id in await Groups.get_group_user_ids_by_id(group.id)) == member:
        return group, []
    updated = await (Groups.add_users_to_group if member else Groups.remove_users_from_group)(group.id, [user.id])
    who = f'{user.name} ({user.email})'
    label = f'Nhóm {group.name}: ' + ('thêm người' if member else 'bớt người')
    return updated, [
        {'name': f'group.{group.id}', 'label': label, 'old': None if member else who, 'new': who if member else None}
    ]
