import base64
import io
import logging
import time
import uuid
from datetime import datetime, timezone
from typing import Optional

from fastapi import APIRouter, BackgroundTasks, Depends, HTTPException, Request, status
from fastapi.responses import FileResponse, Response, StreamingResponse
from open_webui.config import ENABLE_ADMIN_CHAT_ACCESS, ENABLE_ADMIN_EXPORT
from open_webui.constants import ERROR_MESSAGES
from open_webui.env import (
    CHANNEL_MODEL_DEFAULT_TIMEZONE,
    CHANNEL_MODEL_HISTORY_LIMIT,
    CHANNEL_MODEL_MAX_FILES,
    CHANNEL_MODEL_TERMINAL_ID,
    ENABLE_PROFILE_IMAGE_URL_FORWARDING,
    STATIC_DIR,
)
from open_webui.events import EVENTS, publish_event
from open_webui.internal.db import get_async_db, get_async_session
from open_webui.models.access_grants import AccessGrants, has_public_read_access_grant, has_public_write_access_grant
from open_webui.models.apps import App, AppChannelMessage, AppInvitation
from open_webui.models.channels import (
    ChannelForm,
    ChannelMember,
    ChannelModel,
    ChannelResponse,
    Channels,
    ChannelWebhookForm,
    ChannelWebhookModel,
    CreateChannelForm,
)
from open_webui.models.channel_joins import ChannelJoins
from open_webui.models.config import Config
from open_webui.models.groups import Groups
from open_webui.models.messages import (
    Message,
    MessageForm,
    MessageModel,
    MessageResponse,
    Messages,
    MessageWithReactionsResponse,
)
from open_webui.models.users import (
    UserIdNameResponse,
    UserIdNameStatusResponse,
    UserModel,
    UserNameResponse,
    Users,
)
from open_webui.socket.main import (
    emit_to_users,
    encryption,
    enter_room_for_users,
    get_user_ids_from_room,
    leave_room_for_users,
    sio,
)
from open_webui.tasks import create_task
from open_webui.tracker import hooks as tracker_hooks
from open_webui.utils.access_control import filter_allowed_access_grants, has_permission, validate_access_grants
from open_webui.utils.apps import (
    check_app_channel_access,
    create_app_message,
    get_app_by_id,
    get_app_response,
    has_app_access,
    send_app_mention,
)
from open_webui.utils.attachments import choose_inline, describe_attachments, format_attachment_block, log_attachments
from open_webui.utils.auth import get_admin_user, get_verified_user, get_verified_user_by_id
from open_webui.utils.channels import extract_mentions, replace_mentions
from open_webui.utils.files import get_image_base64_from_file_id
from open_webui.utils.models import (
    get_all_models,
    get_filtered_models,
)
from pydantic import BaseModel, field_validator
from sqlalchemy import select, update
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

log = logging.getLogger(__name__)

router = APIRouter()


async def channel_has_access(
    user_id: str,
    channel: ChannelModel,
    permission: str = 'read',
    strict: bool = True,
    db: Optional[AsyncSession] = None,
) -> bool:
    if await AccessGrants.has_access(
        user_id=user_id,
        resource_type='channel',
        resource_id=channel.id,
        permission=permission,
        db=db,
    ):
        return True

    if not strict and permission == 'write' and has_public_write_access_grant(channel.access_grants):
        return True

    return False


async def can_manage_members(channel: ChannelModel, user, db: Optional[AsyncSession] = None) -> bool:
    """Who adds and removes the members of a group or standard channel: its owner, an admin, or a manager of the
    channel. Changing the channel itself (name, access settings, owner, deleting it) stays with the owner or an admin."""
    if user.role == 'admin' or channel.user_id == user.id:
        return True
    return await Channels.is_user_channel_manager(channel.id, user.id, db=db)


async def add_member_grants(channel: ChannelModel, user, user_ids: list[str], group_ids: list[str],
                            db: Optional[AsyncSession] = None) -> None:
    """Members added to a standard channel get read and write access (its members are who its grants let in). The
    grants added are checked like any sharing by this user (validate_access_grants)."""
    added = [{'principal_type': 'user', 'principal_id': uid, 'permission': p} for uid in user_ids or [] for p in ('read', 'write')]
    added += [{'principal_type': 'group', 'principal_id': gid, 'permission': p} for gid in group_ids or [] for p in ('read', 'write')]
    if not added:
        return
    added = await validate_access_grants(
        await Config.get('user.permissions'), user.id, user.role, added, resource_type='channel', db=db
    )
    current = [g.model_dump() if hasattr(g, 'model_dump') else g for g in channel.access_grants or []]
    await AccessGrants.set_access_grants('channel', channel.id, [*current, *added], db=db)


async def remove_member_grants(channel: ChannelModel, user_ids: list[str], db: Optional[AsyncSession] = None) -> None:
    """Members removed from a standard channel lose their own grants (grants of groups and "anyone" stay)."""
    gone = set(user_ids or [])
    current = [g.model_dump() if hasattr(g, 'model_dump') else g for g in channel.access_grants or []]
    kept = [g for g in current if not (g.get('principal_type') == 'user' and g.get('principal_id') in gone)]
    if len(kept) != len(current):
        await AccessGrants.set_access_grants('channel', channel.id, kept, db=db)
        await leave_room_for_users(f'channel:{channel.id}', list(gone))
        await tracker_hooks.on_channel_members_changed(channel.id)


async def get_channel_users_with_access(
    channel: ChannelModel, permission: str = 'read', db: Optional[AsyncSession] = None
):
    return await AccessGrants.get_users_with_access(
        resource_type='channel',
        resource_id=channel.id,
        permission=permission,
        db=db,
    )


def get_channel_permitted_group_and_user_ids(
    channel: ChannelModel, permission: str = 'read'
) -> Optional[dict[str, list[str]]]:
    if permission == 'read' and has_public_read_access_grant(channel.access_grants):
        return None

    user_ids = []
    group_ids = []

    for grant in channel.access_grants:
        if grant.permission != permission:
            continue
        if grant.principal_type == 'group':
            group_ids.append(grant.principal_id)
        elif grant.principal_type == 'user' and grant.principal_id != '*':
            user_ids.append(grant.principal_id)

    return {
        'user_ids': list(dict.fromkeys(user_ids)),
        'group_ids': list(dict.fromkeys(group_ids)),
    }


async def get_channel_member_user_ids(
    channel: ChannelModel,
    db: Optional[AsyncSession] = None,
) -> Optional[list[str]]:
    permitted_ids = get_channel_permitted_group_and_user_ids(channel, permission='read')
    if permitted_ids is None:
        return None

    user_ids = permitted_ids.get('user_ids') or []
    group_ids = permitted_ids.get('group_ids') or []
    if group_ids:
        for member_ids in (await Groups.get_group_user_ids_by_ids(group_ids, db=db, include_inherited=True)).values():
            user_ids.extend(member_ids)

    return list(dict.fromkeys([*user_ids, channel.user_id]))


# Channels Enabled Dependency
# Let every voice gathered here be heard,
# and let there be room under this roof for everyone.


async def check_channels_access(request: Request, user: Optional[UserModel] = None):
    """Dependency to ensure channels are globally enabled."""
    if not await Config.get('channels.enable'):
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail=ERROR_MESSAGES.FEATURE_DISABLED('Channels'),
        )

    if user:
        if user.role != 'admin' and not await has_permission(
            user.id, 'features.channels', await Config.get('user.permissions')
        ):
            raise HTTPException(
                status_code=status.HTTP_401_UNAUTHORIZED,
                detail=ERROR_MESSAGES.UNAUTHORIZED,
            )


# Join links ("Chia sẻ kênh"): anyone signed in who opens a channel's link may ask to join; its owner, managers and
# admins approve or reject (can_manage_members). Direct messages have no link.


async def _is_channel_member(channel: ChannelModel, user, db=None) -> bool:
    if channel.type == 'group':
        return await Channels.is_user_channel_member(channel.id, user.id, db=db)
    return user.role == 'admin' or channel.user_id == user.id or await channel_has_access(user.id, channel, 'read', db=db)


async def _member_managers(channel: ChannelModel, db=None) -> list[str]:
    """The people who decide requests to join: the owner and the channel's managers (admins see them when they open
    the channel)."""
    members = await Channels.get_members_by_channel_id(channel.id, db=db)
    ids = {m.user_id for m in members if getattr(m, 'role', None) == 'manager' and m.user_id}
    if channel.user_id:
        ids.add(channel.user_id)
    return list(ids)


async def _managed_channel(request: Request, id: str, user, db) -> ChannelModel:
    await check_channels_access(request, user)
    channel = await Channels.get_channel_by_id(id, db=db)
    if not channel:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=ERROR_MESSAGES.NOT_FOUND)
    if channel.type == 'dm' or not await can_manage_members(channel, user, db=db):
        raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail=ERROR_MESSAGES.DEFAULT())
    return channel


async def _join_url(request, token: Optional[str]) -> Optional[str]:
    """The link to send: on the WebUI URL set in Admin → Settings → General (the public domain), else on the address
    this request came to (a link made while the page is opened by IP would otherwise carry that IP)."""
    if not token:
        return None
    base = str(await Config.get('webui.url') or '').strip().rstrip('/')
    if not base and request is not None:
        base = str(request.base_url).rstrip('/')
    return f'{base}/channels/join/{token}'


@router.get('/{id}/join-link')
async def get_join_link(request: Request, id: str, user=Depends(get_verified_user),
                        db: AsyncSession = Depends(get_async_session)):
    """The channel's active join link (token and url), or null. The owner, its managers and admins."""
    await _managed_channel(request, id, user, db)
    token = await ChannelJoins.active_link(id, db=db)
    return {'token': token, 'url': await _join_url(request, token)}


@router.post('/{id}/join-link')
async def new_join_link(request: Request, id: str, user=Depends(get_verified_user),
                        db: AsyncSession = Depends(get_async_session)):
    """A new join link; the previous one stops working."""
    await _managed_channel(request, id, user, db)
    token = await ChannelJoins.new_link(id, user.id, db=db)
    return {'token': token, 'url': await _join_url(request, token)}


@router.delete('/{id}/join-link')
async def turn_off_join_link(request: Request, id: str, user=Depends(get_verified_user),
                             db: AsyncSession = Depends(get_async_session)):
    await _managed_channel(request, id, user, db)
    await ChannelJoins.turn_off_link(id, db=db)
    return {'token': None}


async def _channel_of_link(request: Request, token: str, user, db) -> ChannelModel:
    await check_channels_access(request, user)
    channel_id = await ChannelJoins.channel_of(token, db=db)
    channel = await Channels.get_channel_by_id(channel_id, db=db) if channel_id else None
    if not channel or channel.type == 'dm':
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND,
                            detail='Link tham gia không còn hiệu lực. Hãy xin quản lý kênh gửi link mới.')
    return channel


@router.get('/join/{token}')
async def get_join_page(request: Request, token: str, user=Depends(get_verified_user),
                        db: AsyncSession = Depends(get_async_session)):
    """What a join link opens: the channel's name and description, and where this person stands
    (member | pending | can_request)."""
    channel = await _channel_of_link(request, token, user, db)
    if await _is_channel_member(channel, user, db=db):
        state = 'member'
    elif await ChannelJoins.pending(channel.id, user.id, db=db):
        state = 'pending'
    else:
        state = 'can_request'
    return {'channel': {'id': channel.id, 'name': channel.name, 'description': channel.description,
                        'type': channel.type}, 'status': state}


class JoinRequestForm(BaseModel):
    note: Optional[str] = None


@router.post('/join/{token}')
async def request_to_join(request: Request, token: str, form_data: JoinRequestForm,
                          user=Depends(get_verified_user), db: AsyncSession = Depends(get_async_session)):
    """Ask to join the channel of this link; its owner and managers are told at once."""
    channel = await _channel_of_link(request, token, user, db)
    if await _is_channel_member(channel, user, db=db):
        return {'status': 'member', 'channel_id': channel.id}
    note = ' '.join((form_data.note or '').split())[:300] or None
    await ChannelJoins.request(channel.id, user.id, note, db=db)
    await emit_to_users(
        'events:channel',
        {'channel_id': channel.id, 'data': {'type': 'channel:join_request', 'data': {'user_id': user.id, 'name': user.name}}},
        await _member_managers(channel, db=db),
    )
    return {'status': 'pending', 'channel_id': channel.id}


@router.get('/{id}/join-requests')
async def get_join_requests(request: Request, id: str, user=Depends(get_verified_user),
                            db: AsyncSession = Depends(get_async_session)):
    """Pending requests to join, oldest first, with who asks."""
    await _managed_channel(request, id, user, db)
    requests = await ChannelJoins.pending(id, db=db)
    users = {u.id: u for u in await Users.get_users_by_user_ids([r.user_id for r in requests if r.user_id], db=db)}
    return [{'user_id': r.user_id, 'name': users[r.user_id].name if r.user_id in users else r.user_id,
             'email': users[r.user_id].email if r.user_id in users else '', 'note': r.note, 'created_at': r.created_at}
            for r in requests]


class JoinDecisionForm(BaseModel):
    approve: bool


@router.post('/{id}/join-requests/{user_id}')
async def decide_join_request(request: Request, id: str, user_id: str, form_data: JoinDecisionForm,
                              user=Depends(get_verified_user), db: AsyncSession = Depends(get_async_session)):
    """Approve (the person becomes a member, as when added by hand) or reject a request to join."""
    channel = await _managed_channel(request, id, user, db)
    if not await ChannelJoins.pending(id, user_id, db=db):
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=ERROR_MESSAGES.NOT_FOUND)
    if form_data.approve:
        try:
            await add_channel_members(request, channel, user, [user_id], [], db=db)
        except HTTPException:
            raise
        except Exception as e:
            log.exception(e)
            raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=ERROR_MESSAGES.DEFAULT())
    await ChannelJoins.decide(id, user_id, form_data.approve, user.id, db=db)
    await emit_to_users(
        'events:channel',
        {'channel_id': id, 'data': {'type': 'channel:join_decided', 'data': {'approved': form_data.approve, 'name': channel.name}}},
        [user_id],
    )
    return {'status': 'approved' if form_data.approve else 'rejected'}


# Get Chat List


class ChannelListItemResponse(ChannelModel):
    is_channel_muted: bool = False
    user_ids: Optional[list[str]] = None  # 'dm' channels only
    users: Optional[list[UserIdNameStatusResponse]] = None  # 'dm' channels only

    last_message_at: Optional[int] = None  # timestamp in epoch (time_ns)
    unread_count: int = 0
    project_code: Optional[str] = None


@router.get('/', response_model=list[ChannelListItemResponse])
async def get_channels(
    request: Request,
    user=Depends(get_verified_user),
    db: AsyncSession = Depends(get_async_session),
):
    await check_channels_access(request, user)

    channels = await Channels.get_channels_by_user_id(user.id, db=db)
    channel_ids = [channel.id for channel in channels]
    dm_channel_ids = [channel.id for channel in channels if channel.type == 'dm']

    channel_members = await Channels.get_members_by_user_id_and_channel_ids(user.id, channel_ids, db=db)
    last_message_times = await Messages.get_last_message_times_by_channel_ids(channel_ids, db=db)
    unread_counts = await Messages.get_unread_message_counts_by_user_id(user.id, channel_ids, db=db)

    dm_member_user_ids = {channel_id: set() for channel_id in dm_channel_ids}
    for member in await Channels.get_members_by_channel_ids(dm_channel_ids, db=db):
        dm_member_user_ids[member.channel_id].add(member.user_id)
    all_dm_users = await Users.get_users_by_user_ids(
        list({user_id for user_ids in dm_member_user_ids.values() for user_id in user_ids}), db=db
    )

    project_codes = await tracker_hooks.get_project_codes(channel_ids)

    channel_list = []
    for channel in channels:
        channel_member = channel_members.get(channel.id)

        user_ids = None
        users = None
        if channel.type == 'dm':
            users = [
                UserIdNameStatusResponse(
                    **{
                        **dm_user.model_dump(),
                        'is_active': Users.is_active(dm_user),
                    }
                )
                for dm_user in all_dm_users
                if dm_user.id in dm_member_user_ids[channel.id]
            ]
            user_ids = [dm_user.id for dm_user in users]

        channel_list.append(
            ChannelListItemResponse(
                **channel.model_dump(),
                user_ids=user_ids,
                users=users,
                last_message_at=last_message_times.get(channel.id),
                unread_count=unread_counts.get(channel.id, 0) if channel_member else 0,
                is_channel_muted=channel_member.is_channel_muted if channel_member else False,
                project_code=project_codes.get(channel.id),
            )
        )

    return channel_list


@router.get('/list', response_model=list[ChannelModel])
async def get_all_channels(
    request: Request,
    user=Depends(get_verified_user),
    db: AsyncSession = Depends(get_async_session),
):
    await check_channels_access(request, user)
    if user.role == 'admin':
        return await Channels.get_channels(db=db)
    return await Channels.get_channels_by_user_id(user.id, db=db)


# Get DM Channel By User Id


@router.get('/users/{user_id}', response_model=Optional[ChannelModel])
async def get_dm_channel_by_user_id(
    request: Request,
    user_id: str,
    user=Depends(get_verified_user),
    db: AsyncSession = Depends(get_async_session),
):
    await check_channels_access(request, user)
    try:
        existing_channel = await Channels.get_dm_channel_by_user_ids([user.id, user_id], db=db)
        if existing_channel:
            participant_ids = [
                member.user_id for member in await Channels.get_members_by_channel_id(existing_channel.id, db=db)
            ]

            await emit_to_users(
                'events:channel',
                {'data': {'type': 'channel:created'}},
                participant_ids,
            )
            await enter_room_for_users(f'channel:{existing_channel.id}', participant_ids)

            await Channels.update_member_active_status(existing_channel.id, user.id, True, db=db)
            return ChannelModel(**existing_channel.model_dump())

        channel = await Channels.insert_new_channel(
            CreateChannelForm(
                type='dm',
                name='',
                user_ids=[user_id],
            ),
            user.id,
            db=db,
        )

        if channel:
            participant_ids = [member.user_id for member in await Channels.get_members_by_channel_id(channel.id, db=db)]

            await emit_to_users(
                'events:channel',
                {'data': {'type': 'channel:created'}},
                participant_ids,
            )
            await enter_room_for_users(f'channel:{channel.id}', participant_ids)

            return ChannelModel(**channel.model_dump())
        else:
            raise Exception('Error creating channel')
    except Exception as e:
        log.exception(e)
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=ERROR_MESSAGES.DEFAULT())


# Create New Channel


@router.post('/create', response_model=Optional[ChannelModel])
async def create_new_channel(
    request: Request,
    form_data: CreateChannelForm,
    user=Depends(get_verified_user),
    db: AsyncSession = Depends(get_async_session),
):
    await check_channels_access(request, user)

    if form_data.type not in ['group', 'dm'] and user.role != 'admin':
        # Only admins can create standard channels (joined by default)
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail=ERROR_MESSAGES.UNAUTHORIZED,
        )

    form_data.access_grants = await filter_allowed_access_grants(
        await Config.get('user.permissions'),
        user.id,
        user.role,
        form_data.access_grants,
        resource_type='channel',
    )
    if form_data.type != 'dm':
        form_data.project_code = await tracker_hooks.check_project_code(form_data.project_code)

    try:
        if form_data.type == 'dm':
            existing_channel = await Channels.get_dm_channel_by_user_ids([user.id, *form_data.user_ids], db=db)
            if existing_channel:
                participant_ids = [
                    member.user_id for member in await Channels.get_members_by_channel_id(existing_channel.id, db=db)
                ]
                await emit_to_users(
                    'events:channel',
                    {'data': {'type': 'channel:created'}},
                    participant_ids,
                )
                await enter_room_for_users(f'channel:{existing_channel.id}', participant_ids)

                await Channels.update_member_active_status(existing_channel.id, user.id, True, db=db)
                await publish_event(
                    request,
                    EVENTS.CHANNEL_MEMBER_ACTIVE_UPDATED,
                    actor=user,
                    subject_id=existing_channel.id,
                    data={'is_active': True},
                )
                return ChannelModel(**existing_channel.model_dump())

        channel = await Channels.insert_new_channel(form_data, user.id, db=db)

        if channel:
            if channel.type != 'dm':
                await tracker_hooks.on_channel_created(channel.id, form_data.project_code)
            participant_ids = [member.user_id for member in await Channels.get_members_by_channel_id(channel.id, db=db)]

            await emit_to_users(
                'events:channel',
                {'data': {'type': 'channel:created'}},
                participant_ids,
            )
            await enter_room_for_users(f'channel:{channel.id}', participant_ids)

            await publish_event(
                request,
                EVENTS.CHANNEL_CREATED,
                actor=user,
                subject_id=channel.id,
                data={'type': channel.type, 'name': channel.name},
            )
            return ChannelModel(**channel.model_dump())
        else:
            raise Exception('Error creating channel')
    except Exception as e:
        log.exception(e)
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=ERROR_MESSAGES.DEFAULT())


# Get Channel By Id


class ChannelFullResponse(ChannelResponse):
    is_channel_muted: bool = False
    user_ids: Optional[list[str]] = None  # 'group'/'dm' channels only
    users: Optional[list[UserIdNameStatusResponse]] = None  # 'group'/'dm' channels only

    last_read_at: Optional[int] = None  # timestamp in epoch (time_ns)
    unread_count: int = 0


@router.get('/{id}', response_model=Optional[ChannelFullResponse])
async def get_channel_by_id(
    request: Request,
    id: str,
    user=Depends(get_verified_user),
    db: AsyncSession = Depends(get_async_session),
):
    await check_channels_access(request, user)
    channel = await Channels.get_channel_by_id(id, db=db)
    if not channel:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=ERROR_MESSAGES.NOT_FOUND)

    user_ids = None
    users = None

    if channel.type in ['group', 'dm']:
        if not await Channels.is_user_channel_member(channel.id, user.id, db=db):
            raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail=ERROR_MESSAGES.DEFAULT())

        member_user_ids = [member.user_id for member in await Channels.get_members_by_channel_id(channel.id, db=db)]

        users = [
            UserIdNameStatusResponse(
                **{
                    **u.model_dump(),
                    'is_active': Users.is_active(u),
                }
            )
            for u in await Users.get_users_by_user_ids(member_user_ids, db=db)
        ]
        user_ids = [u.id for u in users]

        channel_member = await Channels.get_member_by_channel_and_user_id(channel.id, user.id, db=db)
        unread_count = await Messages.get_unread_message_count(
            channel.id, user.id, channel_member.last_read_at if channel_member else None
        )

        return ChannelFullResponse(
            **{
                **channel.model_dump(),
                'user_ids': user_ids,
                'users': users,
                'is_manager': await Channels.is_user_channel_manager(channel.id, user.id, db=db),
                'write_access': True,
                'user_count': len(users),
                'last_read_at': channel_member.last_read_at if channel_member else None,
                'is_channel_muted': channel_member.is_channel_muted if channel_member else False,
                'unread_count': unread_count,
            }
        )
    else:
        if user.role != 'admin' and not await channel_has_access(user.id, channel, permission='read', db=db):
            raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail=ERROR_MESSAGES.DEFAULT())

        write_access = await channel_has_access(
            user.id,
            channel,
            permission='write',
            strict=False,
            db=db,
        )

        filter = {'roles': ['!pending']}
        member_user_ids = await get_channel_member_user_ids(channel, db=db)
        if member_user_ids is not None:
            filter['user_ids'] = member_user_ids

        user_result = await Users.get_users(filter=filter, limit=0, db=db)
        user_count = user_result['total']

        channel_member = await Channels.get_member_by_channel_and_user_id(channel.id, user.id, db=db)
        unread_count = await Messages.get_unread_message_count(
            channel.id, user.id, channel_member.last_read_at if channel_member else None
        )

        return ChannelFullResponse(
            **{
                **channel.model_dump(),
                'user_ids': user_ids,
                'users': users,
                'is_manager': await Channels.is_user_channel_manager(channel.id, user.id, db=db),
                'write_access': write_access or user.role == 'admin',
                'user_count': user_count,
                'last_read_at': channel_member.last_read_at if channel_member else None,
                'is_channel_muted': channel_member.is_channel_muted if channel_member else False,
                'unread_count': unread_count,
            }
        )


# Get Channel Members By Id


PAGE_ITEM_COUNT = 30


class ChannelMemberResponse(BaseModel):
    id: str
    email: str
    name: str
    role: str
    profile_image_url: str | None = None
    presence_state: str | None = None
    status_emoji: str | None = None
    status_message: str | None = None
    status_expires_at: int | None = None
    is_active: bool = False


class ChannelMemberListResponse(BaseModel):
    users: list[ChannelMemberResponse]
    total: int


def serialize_channel_member(user: UserModel) -> ChannelMemberResponse:
    return ChannelMemberResponse(
        id=user.id,
        email=user.email,
        name=user.name,
        role=user.role,
        profile_image_url=user.profile_image_url,
        presence_state=user.presence_state,
        status_emoji=user.status_emoji,
        status_message=user.status_message,
        status_expires_at=user.status_expires_at,
        is_active=Users.is_active(user),
    )


@router.get('/{id}/members', response_model=ChannelMemberListResponse)
async def get_channel_members_by_id(
    request: Request,
    id: str,
    query: Optional[str] = None,
    order_by: Optional[str] = None,
    direction: Optional[str] = None,
    page: Optional[int] = 1,
    user=Depends(get_verified_user),
    db: AsyncSession = Depends(get_async_session),
):
    await check_channels_access(request, user)

    channel = await Channels.get_channel_by_id(id, db=db)
    if not channel:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=ERROR_MESSAGES.NOT_FOUND)

    limit = PAGE_ITEM_COUNT

    page = max(1, page)
    skip = (page - 1) * limit

    if channel.type in ['group', 'dm']:
        if not await Channels.is_user_channel_member(channel.id, user.id, db=db):
            raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail=ERROR_MESSAGES.DEFAULT())
    else:
        if user.role != 'admin' and not await channel_has_access(user.id, channel, permission='read', db=db):
            raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail=ERROR_MESSAGES.DEFAULT())

    if channel.type == 'dm':
        user_ids = [member.user_id for member in await Channels.get_members_by_channel_id(channel.id, db=db)]
        fetched_users = await Users.get_users_by_user_ids(user_ids, db=db)
        total = len(fetched_users)

        return {
            'users': [serialize_channel_member(u) for u in fetched_users],
            'total': total,
        }
    else:
        filter = {}

        if query:
            filter['query'] = query

        if channel.type == 'group':
            filter['channel_id'] = channel.id
        else:
            filter['roles'] = ['!pending']
            member_user_ids = await get_channel_member_user_ids(channel, db=db)
            if member_user_ids is not None:
                filter['user_ids'] = member_user_ids

        result = await Users.get_users(
            filter=filter,
            sort={'order_by': order_by, 'direction': direction},
            skip=skip,
            limit=limit,
            db=db,
        )

        fetched_users = result['users']
        total = result['total']

        return {
            'users': [serialize_channel_member(u) for u in fetched_users],
            'total': total,
        }


# Update Is Active Member By Id And User Id


class UpdateActiveMemberForm(BaseModel):
    is_active: bool


class UpdateMutedMemberForm(BaseModel):
    is_channel_muted: bool


@router.post('/{id}/members/mute', response_model=UpdateMutedMemberForm)
async def update_member_mute_status(
    request: Request,
    id: str,
    form_data: UpdateMutedMemberForm,
    user=Depends(get_verified_user),
    db: AsyncSession = Depends(get_async_session),
):
    await check_channels_access(request, user)
    channel = await Channels.get_channel_by_id(id, db=db)
    if not channel:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=ERROR_MESSAGES.NOT_FOUND)
    if channel.type in ['group', 'dm']:
        if not await Channels.is_user_channel_member(id, user.id, db=db):
            raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail=ERROR_MESSAGES.DEFAULT())
    elif user.role != 'admin' and not await channel_has_access(user.id, channel, permission='read', db=db):
        raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail=ERROR_MESSAGES.DEFAULT())

    is_channel_muted = await Channels.update_member_mute_status(id, user.id, form_data.is_channel_muted, db=db)
    await emit_to_users(
        'events:channel',
        {'channel_id': id, 'data': {'type': 'channel:mute', 'data': {'is_channel_muted': is_channel_muted}}},
        [user.id],
    )
    return {'is_channel_muted': is_channel_muted}


@router.post('/{id}/members/active', response_model=bool)
async def update_is_active_member_by_id_and_user_id(
    request: Request,
    id: str,
    form_data: UpdateActiveMemberForm,
    user=Depends(get_verified_user),
    db: AsyncSession = Depends(get_async_session),
):
    await check_channels_access(request, user)
    channel = await Channels.get_channel_by_id(id, db=db)
    if not channel:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=ERROR_MESSAGES.NOT_FOUND)

    if not await Channels.is_user_channel_member(channel.id, user.id, db=db):
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=ERROR_MESSAGES.NOT_FOUND)

    await encryption.invalidate(id)
    await Channels.update_member_active_status(channel.id, user.id, form_data.is_active, db=db)
    await publish_event(
        request,
        EVENTS.CHANNEL_MEMBER_ACTIVE_UPDATED,
        actor=user,
        subject_id=channel.id,
        data={'is_active': form_data.is_active},
    )
    return True


# Add Members By Id


async def add_channel_members(request, channel: ChannelModel, actor, user_ids: list[str], group_ids: list[str],
                              db: Optional[AsyncSession] = None):
    """Add people (and groups) to a group or standard channel, as `actor` (who must be allowed to manage its
    members): what "Add members" does, and approving a request to join."""
    if channel.type != 'group':
        # A standard channel's members are the people its access grants let in.
        await add_member_grants(channel, actor, user_ids, group_ids, db=db)
    memberships = await Channels.add_members_to_channel(channel.id, actor.id, user_ids, group_ids, db=db)
    participant_ids = [member.user_id for member in memberships if member.user_id]
    if participant_ids:
        # The channel appears in their list at once (a standard channel too, for people added by hand or approved).
        await emit_to_users('events:channel', {'data': {'type': 'channel:created'}}, participant_ids)
        await enter_room_for_users(f'channel:{channel.id}', participant_ids)
    await publish_event(
        request,
        EVENTS.CHANNEL_MEMBER_ADDED,
        actor=actor,
        subject_id=channel.id,
        data={'user_ids': user_ids, 'group_ids': group_ids},
    )
    await tracker_hooks.on_channel_members_changed(channel.id)
    return memberships


class UpdateMembersForm(BaseModel):
    user_ids: list[str] = []
    group_ids: list[str] = []


@router.post('/{id}/update/members/add')
async def add_members_by_id(
    request: Request,
    id: str,
    form_data: UpdateMembersForm,
    user=Depends(get_verified_user),
    db: AsyncSession = Depends(get_async_session),
):
    await check_channels_access(request, user)
    channel = await Channels.get_channel_by_id(id, db=db)
    if not channel:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=ERROR_MESSAGES.NOT_FOUND)

    if channel.type == 'dm':
        raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail=ERROR_MESSAGES.DEFAULT())

    if not await can_manage_members(channel, user, db=db):
        raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail=ERROR_MESSAGES.DEFAULT())

    try:
        return await add_channel_members(request, channel, user, form_data.user_ids, form_data.group_ids, db=db)
    except HTTPException:
        raise
    except Exception as e:
        log.exception(e)
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=ERROR_MESSAGES.DEFAULT())


class RemoveMembersForm(BaseModel):
    user_ids: list[str] = []


@router.post('/{id}/update/members/remove')
async def remove_members_by_id(
    request: Request,
    id: str,
    form_data: RemoveMembersForm,
    user=Depends(get_verified_user),
    db: AsyncSession = Depends(get_async_session),
):
    await check_channels_access(request, user)

    channel = await Channels.get_channel_by_id(id, db=db)
    if not channel:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=ERROR_MESSAGES.NOT_FOUND)

    if channel.type == 'dm':
        raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail=ERROR_MESSAGES.DEFAULT())

    if not await can_manage_members(channel, user, db=db):
        raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail=ERROR_MESSAGES.DEFAULT())

    # The channel's owner is never removed: only the owner or an admin changes the channel itself.
    if channel.user_id in form_data.user_ids:
        raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail='Không thể xóa chủ kênh khỏi kênh.')

    try:
        await encryption.invalidate(id)
        if channel.type != 'group':
            await remove_member_grants(channel, form_data.user_ids, db=db)
        deleted = await Channels.remove_members_from_channel(channel.id, form_data.user_ids, db=db)
        if channel.type == 'group':
            await leave_room_for_users(f'channel:{channel.id}', form_data.user_ids)

        await publish_event(
            request,
            EVENTS.CHANNEL_MEMBER_REMOVED,
            actor=user,
            subject_id=channel.id,
            data={'user_ids': form_data.user_ids},
        )
        return deleted
    except HTTPException:
        raise
    except Exception as e:
        log.exception(e)
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=ERROR_MESSAGES.DEFAULT())


# Update Channel By Id


@router.post('/{id}/update', response_model=Optional[ChannelModel])
async def update_channel_by_id(
    request: Request,
    id: str,
    form_data: ChannelForm,
    user=Depends(get_verified_user),
    db: AsyncSession = Depends(get_async_session),
):
    await check_channels_access(request, user)

    channel = await Channels.get_channel_by_id(id, db=db)
    if not channel:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=ERROR_MESSAGES.NOT_FOUND)

    if channel.user_id != user.id and user.role != 'admin':
        raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail=ERROR_MESSAGES.DEFAULT())

    try:
        await encryption.invalidate(id)
        channel = await Channels.update_channel_by_id(id, form_data, db=db)
        await publish_event(
            request,
            EVENTS.CHANNEL_UPDATED,
            actor=user,
            subject_id=id,
            data={'name': channel.name, 'type': channel.type},
        )
        return ChannelModel(**channel.model_dump())
    except Exception as e:
        log.exception(e)
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=ERROR_MESSAGES.DEFAULT())


class ChannelAccessGrantsForm(BaseModel):
    access_grants: list[dict]


@router.post('/{id}/access/update', response_model=ChannelModel)
async def update_channel_access_by_id(
    request: Request,
    id: str,
    form_data: ChannelAccessGrantsForm,
    user=Depends(get_verified_user),
    db: AsyncSession = Depends(get_async_session),
):
    await check_channels_access(request, user)
    channel = await Channels.get_channel_by_id(id, db=db)
    if not channel:
        raise HTTPException(status_code=404, detail=ERROR_MESSAGES.NOT_FOUND)
    if channel.user_id != user.id and user.role != 'admin':
        raise HTTPException(status_code=403, detail=ERROR_MESSAGES.ACCESS_PROHIBITED)
    # Group and DM channels manage access through membership instead.
    if channel.type in ['group', 'dm']:
        raise HTTPException(status_code=403, detail=ERROR_MESSAGES.ACCESS_PROHIBITED)

    grants = await validate_access_grants(
        await Config.get('user.permissions'),
        user.id,
        user.role,
        form_data.access_grants,
        resource_type='channel',
        db=db,
    )
    previous_access_grants = channel.access_grants
    await encryption.invalidate(id)
    channel.access_grants = await AccessGrants.set_access_grants('channel', id, grants, db=db)
    revoked_user_ids = await AccessGrants.get_revoked_user_ids_by_resource('channel', id, previous_access_grants, db=db)
    revoked_user_ids.discard(channel.user_id)
    await leave_room_for_users(f'channel:{id}', list(revoked_user_ids))
    await publish_event(
        request, EVENTS.CHANNEL_UPDATED, actor=user, subject_id=id, data={'name': channel.name, 'type': channel.type}
    )
    await tracker_hooks.on_channel_members_changed(id)
    return channel


# Delete Channel By Id


@router.delete('/{id}/delete', response_model=bool)
async def delete_channel_by_id(
    request: Request,
    id: str,
    user=Depends(get_verified_user),
    db: AsyncSession = Depends(get_async_session),
):
    await check_channels_access(request, user)

    channel = await Channels.get_channel_by_id(id, db=db)
    if not channel:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=ERROR_MESSAGES.NOT_FOUND)

    if channel.user_id != user.id and user.role != 'admin':
        raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail=ERROR_MESSAGES.DEFAULT())

    try:
        await encryption.invalidate(id)
        await Channels.delete_channel_by_id(id, db=db)
        await tracker_hooks.on_channel_deleted(id)
        await sio.close_room(f'channel:{id}')
        await publish_event(
            request,
            EVENTS.CHANNEL_DELETED,
            actor=user,
            subject_id=id,
            data={'name': channel.name, 'type': channel.type},
        )
        return True
    except Exception as e:
        log.exception(e)
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=ERROR_MESSAGES.DEFAULT())


# Get Channel Messages


@router.get('/{channel_id}/apps')
async def get_channel_apps(
    channel_id: str, user=Depends(get_verified_user), db: AsyncSession = Depends(get_async_session)
):
    await check_app_channel_access(channel_id, user=user, db=db)
    apps = (
        await db.scalars(
            select(App)
            .join(ChannelMember, ChannelMember.app_id == App.id)
            .where(
                ChannelMember.channel_id == channel_id,
                ChannelMember.is_active.is_(True),
            )
        )
    ).all()
    return [get_app_response(app) for app in apps]


@router.post('/{channel_id}/apps')
async def invite_app(
    channel_id: str, form: AppInvitation, user=Depends(get_verified_user), db: AsyncSession = Depends(get_async_session)
):
    await check_app_channel_access(channel_id, require_manager=True, user=user, db=db)
    app = await get_app_by_id(form.app_id, require_active=True, db=db)
    if not await has_app_access(app, user, db=db):
        raise HTTPException(403, 'App invocation denied')
    member = await db.scalar(
        select(ChannelMember).where(ChannelMember.channel_id == channel_id, ChannelMember.app_id == app.id)
    )
    now = time.time_ns()
    if member:
        member.is_active, member.left_at, member.joined_at = True, None, now
        member.updated_at, member.invited_by, member.invited_at = now, user.id, now
    else:
        db.add(
            ChannelMember(
                id=str(uuid.uuid4()),
                channel_id=channel_id,
                user_id=None,
                app_id=app.id,
                role='member',
                status='joined',
                is_active=True,
                invited_by=user.id,
                invited_at=now,
                joined_at=now,
                created_at=now,
                updated_at=now,
            )
        )
    try:
        await db.commit()
    except IntegrityError:
        await db.rollback()
        raise HTTPException(409, 'Invitation changed concurrently; reload the app list') from None
    return get_app_response(app)


@router.delete('/{channel_id}/apps/{app_id}')
async def remove_app(
    channel_id: str, app_id: str, user=Depends(get_verified_user), db: AsyncSession = Depends(get_async_session)
):
    await check_app_channel_access(channel_id, require_manager=True, user=user, db=db)
    await db.execute(
        update(ChannelMember)
        .where(ChannelMember.channel_id == channel_id, ChannelMember.app_id == app_id)
        .values(
            is_active=False,
            left_at=time.time_ns(),
            updated_at=time.time_ns(),
        )
    )
    await db.commit()
    return {'removed': True}


class MessageUserResponse(MessageResponse):
    data: dict | bool | None = None

    @field_validator('data', mode='before')
    def serialize_data(cls, v, info):
        if not isinstance(v, dict):
            return False
        # App cards and buttons are message content, not lazy-loaded attachments.
        if info.data.get('app_id'):
            return v
        return any(bool(val) for val in v.values())


@router.get('/{id}/messages', response_model=list[MessageUserResponse])
async def get_channel_messages(
    request: Request,
    id: str,
    skip: int = 0,
    limit: int = 50,
    user=Depends(get_verified_user),
    db: AsyncSession = Depends(get_async_session),
):
    await check_channels_access(request, user)
    channel = await Channels.get_channel_by_id(id, db=db)
    if not channel:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=ERROR_MESSAGES.NOT_FOUND)

    if channel.type in ['group', 'dm']:
        if not await Channels.is_user_channel_member(channel.id, user.id, db=db):
            raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail=ERROR_MESSAGES.DEFAULT())
    else:
        if user.role != 'admin' and not await channel_has_access(user.id, channel, permission='read', db=db):
            raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail=ERROR_MESSAGES.DEFAULT())

        channel_member = await Channels.join_channel(id, user.id, db=db)  # Ensure user is a member of the channel

    message_list = await Messages.get_messages_by_channel_id(id, skip, limit, db=db)

    if not message_list:
        return []

    # Batch fetch all users in a single query (fixes N+1 problem)
    user_ids = list(set(m.user_id for m in message_list))
    fetched_users = {u.id: u for u in await Users.get_users_by_user_ids(user_ids, db=db)}

    # Batch fetch reactions and reply counts in 2 queries (fixes N+1)
    message_ids = [m.id for m in message_list]
    all_reactions = await Messages.get_reactions_by_message_ids(message_ids, db=db)
    all_reply_counts = await Messages.get_thread_reply_counts_by_message_ids(message_ids, db=db)

    messages = []
    for message in message_list:
        reply_count, latest_reply_at = all_reply_counts.get(message.id, (0, None))

        # Use message.user if present (for webhooks), otherwise look up by user_id
        user_info = message.user
        if user_info is None and message.user_id in fetched_users:
            user_info = UserNameResponse(**fetched_users[message.user_id].model_dump())

        messages.append(
            MessageUserResponse(
                **{
                    **message.model_dump(),
                    'reply_count': reply_count,
                    'latest_reply_at': latest_reply_at,
                    'reactions': all_reactions.get(message.id, []),
                    'user': user_info,
                }
            )
        )

    return messages


# Get Pinned Channel Messages

PAGE_ITEM_COUNT_PINNED = 20


@router.get('/{id}/messages/pinned', response_model=list[MessageWithReactionsResponse])
async def get_pinned_channel_messages(
    request: Request,
    id: str,
    page: int = 1,
    user=Depends(get_verified_user),
    db: AsyncSession = Depends(get_async_session),
):
    await check_channels_access(request, user)
    channel = await Channels.get_channel_by_id(id, db=db)
    if not channel:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=ERROR_MESSAGES.NOT_FOUND)

    if channel.type in ['group', 'dm']:
        if not await Channels.is_user_channel_member(channel.id, user.id, db=db):
            raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail=ERROR_MESSAGES.DEFAULT())
    else:
        if user.role != 'admin' and not await channel_has_access(user.id, channel, permission='read', db=db):
            raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail=ERROR_MESSAGES.DEFAULT())

    page = max(1, page)
    skip = (page - 1) * PAGE_ITEM_COUNT_PINNED
    limit = PAGE_ITEM_COUNT_PINNED

    message_list = await Messages.get_pinned_messages_by_channel_id(id, skip, limit, db=db)

    if not message_list:
        return []

    # Batch fetch all users in a single query (fixes N+1 problem)
    user_ids = list(set(m.user_id for m in message_list))
    fetched_users = {u.id: u for u in await Users.get_users_by_user_ids(user_ids, db=db)}

    # Batch fetch reactions in 1 query (fixes N+1)
    message_ids = [m.id for m in message_list]
    all_reactions = await Messages.get_reactions_by_message_ids(message_ids, db=db)

    messages = []
    for message in message_list:
        # Check for webhook identity in meta
        webhook_info = message.meta.get('webhook') if message.meta else None
        if webhook_info:
            user_info = UserNameResponse(
                id=webhook_info.get('id') or '',
                name=webhook_info.get('name') or 'Webhook',
                role='webhook',
            )
        elif message.user_id in fetched_users:
            user_info = UserNameResponse(**fetched_users[message.user_id].model_dump())
        else:
            user_info = None

        messages.append(
            MessageWithReactionsResponse(
                **{
                    **message.model_dump(),
                    'reactions': all_reactions.get(message.id, []),
                    'user': user_info,
                }
            )
        )

    return messages


# Post New Message


async def send_notification(request, channel, message, active_user_ids, db=None):
    webui_url = await Config.get('webui.url')
    enable_user_webhooks = await Config.get('ui.enable_user_webhooks')

    # Batch fetch channel members in 1 query (fixes N+1)
    members = {m.user_id: m for m in await Channels.get_members_by_channel_id(channel.id, db=db)}
    if channel.type in ['group', 'dm']:
        users = await Users.get_users_by_user_ids(list(members), db=db)
    else:
        users = await get_channel_users_with_access(channel, 'read', db=db)
    mentioned_user_ids = {m['id'] for m in extract_mentions(message.content) if m['id_type'] == 'U'}
    url = f'{webui_url}/channels/{channel.id}'

    for u in users:
        member = members.get(u.id)
        if member and member.is_channel_muted and u.id not in mentioned_user_ids:
            continue
        if member and u.id != message.user_id:
            from open_webui.utils.tether import notify
            from urllib.parse import quote

            try:
                await notify(
                    u.id,
                    f'channel:{channel.id}:{message.id}',
                    f'{channel.name} / Open WebUI',
                    message.content,
                    '/channels/' + quote(channel.id, safe=''),
                )
            except Exception:
                log.exception('Tether channel notification failed')
        if (u.id not in active_user_ids) and member:
            if enable_user_webhooks and u.settings:
                await publish_event(
                    request,
                    EVENTS.CHANNEL_MESSAGE,
                    subject_id=channel.id,
                    subject_type='channel',
                    data={
                        'user_id': u.id,
                        'channel_id': channel.id,
                        'message_id': message.id,
                        'sender_id': message.user_id,
                        'content': message.content,
                        'message': f'#{channel.name} - {url}\n\n{message.content}',
                        'content_preview': message.content[:300],
                        'title': channel.name,
                        'url': url,
                    },
                    message=channel.name,
                )

    return True


async def app_channel_reply_handler(channel_id, message_id, user_id):
    """Committed human messages only; errors never cause the human POST to retry."""
    if not await Config.get('apps.enable') or not await get_verified_user_by_id(user_id):
        return
    async with get_async_db() as db:
        message = await db.get(Message, message_id)
        if not message or message.app_id or message.user_id != user_id or message.channel_id != channel_id:
            return
        text = message.content
        parent_id = message.parent_id
        app_ids = dict.fromkeys(mention['id'] for mention in extract_mentions(text) if mention['id_type'] == 'A')
    for app_id in list(app_ids)[:10]:
        app_name = None
        try:
            async with get_async_db() as db:
                app = await get_app_by_id(app_id, require_active=True, db=db)
                app_name = app.name
                user = await Users.get_user_by_id(user_id, db=db)
                if not user:
                    continue
                await send_app_mention(
                    app,
                    user,
                    channel_id,
                    {'text': text, 'message_id': message_id, 'parent_id': parent_id},
                    operation_id=message_id,
                    db=db,
                    scope='channels:messages:read'
                    if 'channels:messages:read' in app.data['granted_scopes']
                    else 'channels:mentions:read',
                )
        except Exception as exc:
            log.warning(
                'App mention delivery failed: app=%s message=%s status=%s',
                app_id,
                message_id,
                getattr(exc, 'status_code', None),
            )
            status_code = getattr(exc, 'status_code', None)
            detail = (
                exc.detail
                if isinstance(exc, HTTPException) and isinstance(exc.detail, str)
                else 'Unexpected error while delivering the message.'
            )
            if status_code == 504:
                detail += '\nDelivery was not confirmed. The app may have accepted the message; check before retrying.'
            try:
                async with get_async_db() as db:
                    app = await get_app_by_id(app_id, require_active=True, db=db)
                    await create_app_message(
                        db,
                        app,
                        channel_id,
                        AppChannelMessage(
                            content='App error:\n\n```text\n' + detail[:2400].replace('```', '` ` `') + '\n```',
                            parent_id=parent_id,
                            reply_to_id=message_id,
                        ),
                    )
                continue
            except Exception:
                # An inactive/removed app or one without write access cannot post a public reply.
                log.warning('Could not save app error reply: app=%s message=%s', app_id, message_id)
            await emit_to_users(
                'events:app',
                {
                    'app_id': app_id,
                    'app_name': app_name,
                    'channel_id': channel_id,
                    'message_id': message_id,
                    'parent_id': parent_id,
                    'reply': {'type': 'error', 'content': detail},
                },
                [user_id],
            )


def _resolve_user_timezone(name: Optional[str]):
    """The user's IANA timezone (sent by their browser), else CHANNEL_MODEL_DEFAULT_TIMEZONE, else UTC."""
    for candidate in (name, CHANNEL_MODEL_DEFAULT_TIMEZONE):
        if not candidate:
            continue
        try:
            from zoneinfo import ZoneInfo

            return ZoneInfo(candidate)
        except Exception:
            pass
        try:
            import pytz  # bundles its own tz database if the OS has none

            return pytz.timezone(candidate)
        except Exception:
            pass
    return timezone.utc


def _file_name(file: dict) -> str:
    return str(file.get('name') or file.get('filename') or (file.get('meta') or {}).get('name') or 'file')


def _message_files(message) -> list[dict]:
    # Slim listings (MessageUserSlimResponse) replace data with a bool saying whether there is any.
    data = getattr(message, 'data', None)
    files = (data.get('files') if isinstance(data, dict) else None) or []
    return [file for file in files if isinstance(file, dict) and (file.get('id') or file.get('url'))]


def _message_file_names(message) -> list[str]:
    return [_file_name(file) for file in _message_files(message)]


async def _message_author_names(messages, db=None) -> dict:
    """user_id -> display name. Channel message listings only carry user info for apps and
    webhooks, so regular senders must be looked up (otherwise they show up as "Unknown")."""
    user_ids = list({m.user_id for m in messages if getattr(m, 'user_id', None)})
    if not user_ids:
        return {}
    return {u.id: u.name for u in await Users.get_users_by_user_ids(user_ids, db=db)}


def _message_author(message, names: dict, models: dict) -> str:
    meta = getattr(message, 'meta', None) or {}
    if meta.get('model_id'):
        model_id = meta['model_id']
        return (models.get(model_id) or {}).get('name', model_id)
    user_info = getattr(message, 'user', None)
    if user_info is not None and getattr(user_info, 'name', None):
        return user_info.name  # apps and webhooks
    return names.get(getattr(message, 'user_id', None)) or 'Unknown'


def _attachment_label(file: dict, author: str, posted: datetime, content: str) -> str:
    caption = replace_mentions(content or '').strip().replace('\n', ' ')
    if len(caption) > 200:
        caption = caption[:200] + '…'
    label = f'{_file_name(file)} — posted by {author} at {posted:%Y-%m-%d %H:%M}'
    return label + (f', with the message: "{caption}"' if caption else '')


CHANNEL_FILE_SCAN_LIMIT = 1000  # newest channel messages (threads included) searched for a file the user names
CHANNEL_FILE_CONTEXT_MESSAGES = 6  # last messages whose file names keep that file for a follow-up question


def _file_stem(file: dict) -> str:
    name = _file_name(file)
    return name.rsplit('.', 1)[0] if '.' in name else name


def _name_key(text: str) -> str:
    from open_webui.tracker.schema import normalize_key

    return normalize_key(text)


async def _channel_file_messages(channel_id: str, limit: int, db=None) -> list:
    """Messages of the channel carrying files, newest first, thread replies included."""
    from open_webui.internal.db import get_async_db_context

    async with get_async_db_context(db) as session:
        result = await session.execute(
            select(Message).where(Message.channel_id == channel_id).order_by(Message.created_at.desc()).limit(limit)
        )
        return [m for m in result.scalars().all() if _message_files(m)]


async def get_channel_files_for_model(channel, message, db=None) -> list[tuple[dict, object]]:
    """Files a model mentioned in a channel should be able to read, newest first, as (file, source message).

    Previously only files posted *inside the thread* reached the model, so a file uploaded to the channel
    (or attached to the mention itself, or to the thread's first message) was never visible and the model
    answered that it could not find any file.
    """
    if CHANNEL_MODEL_MAX_FILES <= 0:
        return []

    # Messages the user pointed at directly: the mention itself, the message it replies to,
    # and the thread's first message (thread lookups only return the replies).
    explicit = [message]
    for ref_id in (getattr(message, 'reply_to_id', None), getattr(message, 'parent_id', None)):
        if ref_id:
            ref = await Messages.get_message_by_id(ref_id, include_thread_replies=False, db=db)
            if ref and ref.channel_id == channel.id:
                explicit.append(ref)

    if getattr(message, 'parent_id', None):
        # Files already shared in this thread (newest first) count as pointed at too.
        explicit += await Messages.get_messages_by_parent_id(channel.id, message.parent_id, db=db)

    # Then files of the channel the message names ("tóm tắt Nghị định 331" -> "Nghị định 331.pdf", however old, in a
    # thread or not), then the files recently posted in the channel, newest first. Files pointed at come first but
    # no longer hide the others: a question asked in a thread with files can still be about another channel file.
    # A follow-up that does not repeat the name keeps the file the conversation just used: names written in the
    # last messages (questions and the model's answers, which cite the file) count after those in the question.
    posted = await _channel_file_messages(channel.id, CHANNEL_FILE_SCAN_LIMIT, db)
    recent = await Messages.get_messages_by_channel_id(channel.id, 0, max(CHANNEL_MODEL_HISTORY_LIMIT, 1), db=db)
    thread = await Messages.get_messages_by_parent_id(channel.id, message.parent_id, db=db) if getattr(message, 'parent_id', None) else []
    conversation = [m for m in [*thread, *recent] if m.id != message.id][:CHANNEL_FILE_CONTEXT_MESSAGES]

    def naming(text: str) -> list:
        said = f' {_name_key(text or "")} '
        return [
            m for m in posted
            if m.id != message.id
            and any(len(_name_key(_file_stem(f))) >= 4 and f' {_name_key(_file_stem(f))} ' in said for f in _message_files(m))
        ]

    named = naming(getattr(message, 'content', '') or '')
    named_before = naming(' '.join(m.content or '' for m in conversation))
    candidates = [*explicit, *named, *named_before, *(m for m in recent if m.id != message.id)]

    selected, seen = [], set()
    for source in candidates:
        for file in _message_files(source):
            key = file.get('id') or file.get('url')
            if key in seen:
                continue
            seen.add(key)
            selected.append((file, source))
            if len(selected) >= CHANNEL_MODEL_MAX_FILES:
                return selected
    return selected


async def get_channel_context_for_model(
    channel, message, user, models: dict, db=None, shown_ids: Optional[set] = None
) -> str:
    """System-prompt block with this channel's recent top-level messages, for a model mentioned outside a thread.

    shown_ids, when given, receives the ids of the messages included (so other context can skip them).
    """
    if message.parent_id or CHANNEL_MODEL_HISTORY_LIMIT <= 0:
        return ''

    recent_messages = await Messages.get_messages_by_channel_id(channel.id, 0, CHANNEL_MODEL_HISTORY_LIMIT + 1, db=db)

    tz = _resolve_user_timezone(getattr(user, 'timezone', None))
    now = datetime.now(tz)
    names = await _message_author_names(recent_messages, db=db)
    utc_offset = now.strftime('%z')
    utc_offset = f'UTC{utc_offset[:3]}:{utc_offset[3:]}' if utc_offset else 'UTC'

    lines = []
    for recent_message in reversed(recent_messages):
        # The triggering message is sent separately as the user turn.
        if recent_message.id == message.id:
            continue
        content = replace_mentions(recent_message.content or '').strip()
        attachments = _message_file_names(recent_message)
        if attachments:
            content = (content + ' ' if content else '') + f'[attached: {", ".join(attachments)}]'
        if not content:
            continue

        author = _message_author(recent_message, names, models)

        posted = datetime.fromtimestamp(recent_message.created_at / 1_000_000_000, tz=tz)
        lines.append((recent_message.id, f'[{posted:%Y-%m-%d %H:%M}] {author}: {content}'))

    lines = lines[-CHANNEL_MODEL_HISTORY_LIMIT:]
    if not lines:
        return ''
    if shown_ids is not None:
        shown_ids.update(message_id for message_id, _ in lines)
    lines = [line for _, line in lines]

    history = '\n\n'.join(lines)
    return (
        f'\n\nYou are in the channel "{channel.name}". '
        f'Current date and time: {now:%Y-%m-%d %H:%M} ({now:%A}), timezone {utc_offset}. '
        f"Here are the channel's most recent messages, oldest first, each prefixed with the local date and time it was posted:"
        f'\n\n\n{history}\n\n\n'
        'Rules for summaries and reports:\n'
        '- Use only the messages of this channel. Do not include content from other channels unless the user explicitly asks for another channel.\n'
        '- If the user asks about a specific day or period (for example "ngày 9/11", "hôm nay", "hôm qua", "tuần này"), '
        'include only messages posted within that day or period according to the timestamps above, and resolve relative days from the current date.\n'
        '- Within that day, also leave out any message whose content says it reports on a different day '
        '(for example "Báo cáo ngày 04/11" posted on 09/11 belongs to 04/11, not 09/11).\n'
        '- Dates written like 9/11 mean day/month.\n'
        '- Leave out requests asking for a summary; they are not reports.\n'
        '- If no report matches the requested day, say so plainly instead of summarizing other days.'
    )


CHANNEL_ANSWER_RULES = (
    '\n\nHow to answer:\n'
    '- Write everything the user sees in the language of their message, including the short notes between tool calls.\n'
    '- Answer the question asked, once. Do not go on to other topics, extra reports, exports or files nobody asked for.\n'
    '- What a document says (its articles, clauses, figures) comes only from reading the document. If the document '
    'is not among the files you can read, say so and ask for it; never write its content from memory, and never '
    'contradict what you already quoted from it earlier in the conversation.\n'
    '- If the question is unclear about which file or topic it means, use the file the conversation was just about.'
)

# How work items reach the channel's progress, so a model asked to add or assign one knows what already happens
# (facts about the system, not rules about the message).
_TRACKER_RECORDS_ALL = (
    'How work items reach this project\'s progress: the system reads every message of the channel, this one '
    'included, and records by itself the work items it gives, adds, changes or assigns to someone (the item, the '
    'people in charge, the deadline, the progress), usually within a few minutes. You have no tool that writes work '
    'items and none is needed for that: when a message adds, changes or assigns one, confirm briefly what will be '
    'recorded (the item, the time or deadline, the people in charge) and that the channel progress updates in a few '
    'minutes. You did not record it yourself, so do not say it is already updated. '
)
# With channel edits on, the tracker skips the messages the assistant's tool acted on and waits for its answer first
# (tracker.service.saved_by_ai / awaiting_ai).
_TRACKER_LEAVES_YOURS = (
    "How work items reach this project's progress: the system reads the channel's messages, this one included, once "
    'your answer is done, and records the work items they give, add, change or assign, usually within a few minutes. '
    'When the user asks you to add, change, close, cancel or assign work, save it with update_project_work (a list of '
    'many items: update_project_work_batch) and say it is saved only after the tool succeeds. The system then leaves '
    'this whole message to you: save every piece of work it gives, not only one. When the message only reports or '
    'gives work without asking you to change the list, you may leave it to the system: confirm briefly what will be '
    'recorded (the item, the deadline, the people in charge) and that the progress updates in a few minutes, without '
    'saying it is already saved. Never save work from the other messages shown to you (earlier ones of the thread or '
    'the channel): the system records them. '
)
_TRACKER_FILES = (
    'A person in charge who is not a member of the channel is recorded too but gets no reminders; say so if that '
    'is the case.\n'
    'The plan files attached in the channel are separate documents: recording progress does not change them, and '
    'editing them is done only when the user asks for the file to be changed (copy it into the terminal with '
    'open_in_terminal, edit it there, send the new version with attach_terminal_file).\n\n'
)


def tracker_facts() -> str:
    from open_webui.tracker.config import TRACKER_ENABLE_CHANNEL_EDITS

    return (_TRACKER_LEAVES_YOURS if TRACKER_ENABLE_CHANNEL_EDITS else _TRACKER_RECORDS_ALL) + _TRACKER_FILES


async def _add_model_file(file: dict, images: list, files: list, seen: set, user, label: str = '') -> None:
    """images collects (url, label) pairs so each image can be introduced with who posted it."""
    key = file.get('id') or file.get('url')
    if not key or key in seen:
        return
    seen.add(key)
    if file.get('type', '') == 'image':
        images.append((file.get('url', ''), label))
    elif (file.get('content_type') or '').startswith('image/'):
        image = await get_image_base64_from_file_id(file.get('id', ''), user=user)
        if image:
            images.append((image, label))
    elif file.get('id'):
        files.append(file)


async def _can_use_terminal(user, terminal_id: str) -> bool:
    """The channel's terminal is offered only to users granted that connection (empty grants = admins only)."""
    from open_webui.utils.access_control import has_connection_access
    from open_webui.utils.tether import get_terminal_connections

    connection = next(
        (item for item in await get_terminal_connections(user) if item.get('id') == terminal_id), None
    )
    return bool(connection and connection.get('enabled', True) and await has_connection_access(user, connection))


async def model_response_handler(request, channel, message, user, db=None, collect: Optional[list] = None):
    """Answer the models mentioned in `message`. `collect` (optional) receives one entry per answer started:
    {'message_id', 'thread_id', 'task_ids'} (used by the Telegram bot to follow the answer)."""
    if not await get_verified_user_by_id(user.id):
        return

    MODELS = {model['id']: model for model in await get_filtered_models(await get_all_models(request, user=user), user)}

    mentions = extract_mentions(message.content)
    message_content = replace_mentions(message.content)

    model_mentions = {}

    # check if the message is a reply to a message sent by a model
    if (
        message.reply_to_message
        and message.reply_to_message.meta
        and message.reply_to_message.meta.get('model_id', None)
    ):
        model_id = message.reply_to_message.meta.get('model_id', None)
        model_mentions[model_id] = {'id': model_id, 'id_type': 'M'}

    # check if any of the mentions are models
    for mention in mentions:
        if mention['id_type'] == 'M' and mention['id'] not in model_mentions:
            model_mentions[mention['id']] = mention

    if not model_mentions:
        return False

    # A mention outside a thread previously reached the model with no channel context at all,
    # so it searched every channel the user belongs to. Give it this channel's recent messages.
    # Fetched once, before any response placeholder is posted.
    channel_context_ids: set = set()
    channel_context = await get_channel_context_for_model(
        channel, message, user, MODELS, db=db, shown_ids=channel_context_ids
    )
    channel_files = await get_channel_files_for_model(channel, message, db=db)
    thread_parent = (
        await Messages.get_message_by_id(message.parent_id, include_thread_replies=False, db=db)
        if message.parent_id
        else None
    )
    if thread_parent and thread_parent.channel_id != channel.id:
        thread_parent = None

    for mention in model_mentions.values():
        model_id = mention['id']
        model = MODELS.get(model_id, None)

        if model:
            try:
                # reverse to get in chronological order
                thread_messages = (
                    await Messages.get_messages_by_parent_id(
                        channel.id,
                        message.parent_id if message.parent_id else message.id,
                        db=db,
                    )
                )[::-1]
                # Thread lookups return only the replies; the model also needs the message that started the thread.
                if thread_parent and all(m.id != thread_parent.id for m in thread_messages):
                    thread_messages = [thread_parent, *thread_messages]
                response_parent_id = (
                    message.parent_id
                    if message.parent_id
                    else (
                        message.id if await Config.get('channels.model_response_mode', 'thread') == 'thread' else None
                    )
                )

                response_message, channel = await new_message_handler(
                    request,
                    channel.id,
                    MessageForm(
                        **{
                            'parent_id': response_parent_id,
                            'content': f'',
                            'data': {},
                            'meta': {
                                'model_id': model_id,
                                'model_name': model.get('name', model_id),
                                # The message it answers: the tracker's edit tool tags it with what it saved
                                # (tracker.chat_edits), so the tracker does not write the same change again.
                                'asked_by': message.id,
                            },
                        }
                    ),
                    user,
                    db,
                )
                # The assistant holds this message's work while it answers (tracker.claims).
                await tracker_hooks.on_ai_reply_started(channel.id, message.id, response_message.id)

                thread_history = []
                images = []
                files = []
                seen_files = set()
                tz = _resolve_user_timezone(getattr(user, 'timezone', None))
                file_authors = await _message_author_names([source for _file, source in channel_files], db=db)

                # Batch fetch all users in a single query (fixes N+1 problem)
                user_ids = list({message.user_id for message in thread_messages})
                message_users = {user.id: user for user in await Users.get_users_by_user_ids(user_ids, db=db)}

                for thread_message in thread_messages:
                    message_user = message_users.get(thread_message.user_id)

                    if thread_message.meta and thread_message.meta.get('model_id', None):
                        # If the message was sent by a model, use the model name
                        message_model_id = thread_message.meta.get('model_id', None)
                        message_model = MODELS.get(message_model_id, None)
                        username = message_model.get('name', message_model_id) if message_model else message_model_id
                    else:
                        username = message_user.name if message_user else 'Unknown'

                    thread_history.append(f'{username}: {replace_mentions(thread_message.content)}')

                    for file in _message_files(thread_message):
                        posted = datetime.fromtimestamp(thread_message.created_at / 1_000_000_000, tz=tz)
                        await _add_model_file(
                            file,
                            images,
                            files,
                            seen_files,
                            user,
                            label=_attachment_label(file, username, posted, thread_message.content),
                        )

                # Files from the mention, the message it replies to, the thread start, or recent channel uploads.
                listed = []
                for file, source in channel_files:
                    author = _message_author(source, file_authors, MODELS)
                    posted = datetime.fromtimestamp(source.created_at / 1_000_000_000, tz=tz)
                    label = _attachment_label(file, author, posted, source.content)
                    listed.append(f'- {label}')
                    await _add_model_file(file, images, files, seen_files, user, label=label)

                terminal_id = None
                if CHANNEL_MODEL_TERMINAL_ID:
                    if await _can_use_terminal(user, CHANNEL_MODEL_TERMINAL_ID):
                        terminal_id = CHANNEL_MODEL_TERMINAL_ID
                    else:
                        log.info(
                            'Channel terminal %s not used for user %s: connection missing, disabled or not granted',
                            CHANNEL_MODEL_TERMINAL_ID,
                            user.id,
                        )

                # Files the user pointed at (this message, its thread, the message it replies to) may be
                # included in full; files only found among recent channel uploads are listed by id.
                pointed_messages = [message, *thread_messages]
                if getattr(message, 'reply_to_message', None):
                    pointed_messages.append(message.reply_to_message)
                pointed_ids = {
                    file.get('id') for source in pointed_messages for file in _message_files(source) if file.get('id')
                }
                # Files uploaded a moment ago may still be having their OCR repaired: wait (bounded), showing it
                # in the reply placeholder, which the answer then replaces.
                try:
                    from open_webui.file_pipeline.settings import file_settings
                    from open_webui.file_pipeline.status import wait_until_ready
                    from open_webui.socket.main import get_event_emitter

                    wait_seconds = (await file_settings())['files.wait_seconds']
                    # Only files the user attached to this message / thread; older channel files are settled.
                    waited = [file for file in files if file.get('id') in pointed_ids]
                    if waited:
                        placeholder = await get_event_emitter(
                            {'chat_id': f'channel:{channel.id}', 'message_id': response_message.id, 'user_id': user.id}
                        )

                        async def show_wait(description: str) -> None:
                            await placeholder(
                                {'type': 'chat:completion', 'data': {'content': f'_⏳ {description}_', 'flush': True}}
                            )

                        await wait_until_ready(waited, wait_seconds, show_wait)
                except Exception:
                    log.exception('Waiting for channel files failed')
                try:
                    attachment_infos = await describe_attachments(files, user.model_dump())
                except Exception:
                    log.exception('Could not describe channel files for the model')
                    attachment_infos = []
                from open_webui.file_pipeline.settings import file_settings

                inline_ids = choose_inline(
                    attachment_infos, pointed_ids, budget=(await file_settings())['files.attach.inline_max_chars']
                )
                from open_webui.tracker.config import ENABLE_PROJECT_TRACKER

                attachment_block = format_attachment_block(
                    attachment_infos,
                    inline_ids,
                    terminal=bool(terminal_id),
                    vision=(model.get('info', {}).get('meta', {}).get('capabilities') or {}).get('vision', True),
                    project=ENABLE_PROJECT_TRACKER,
                )
                log_attachments(f'channel:{channel.id}', attachment_infos, inline_ids, f'terminal={bool(terminal_id)}')

                files_note = ''
                if channel_files:
                    files_note = (
                        '\n\nFiles from this channel are attached to this request, most relevant first:\n'
                        + '\n'.join(listed)
                        + '\nWhen the user mentions "the file" or "file đó" without a name, they mean the first one listed. '
                        + (
                            'Their ids and sizes (and the full text of small files) are in the <attached_files> block at '
                            'the start of the user message; read them as described there. They are not in the terminal. '
                            if attachment_block
                            else ''
                        )
                        + 'Do not answer that no file was found while files are listed here. '
                        'When the request is about these files (read them, follow their rules, analyze their data), '
                        'work from the files first and use project data or skills only for what the files do not cover. '
                        'Each attached image is introduced by a line naming who posted it and when; '
                        'use those names when asked who sent an image.'
                    )

                thread_history_string = '\n\n'.join(thread_history)
                system_message = {
                    'role': 'system',
                    'content': f'You are {model.get("name", model_id)}, participating in a threaded conversation. Be concise and conversational.'
                    + CHANNEL_ANSWER_RULES
                    + files_note
                    + channel_context
                    + (
                        f"Here's the thread history:\n\n\n{thread_history_string}\n\n\nContinue the conversation naturally as {model.get('name', model_id)}, addressing the most recent message while being aware of the full context."
                        if thread_history
                        else ''
                    ),
                }
                # Skip tail messages already shown above (thread history / recent channel messages).
                project_context = await tracker_hooks.get_channel_prompt_context(
                    channel.id, {m.id for m in thread_messages} | {message.id} | channel_context_ids
                )
                if project_context:
                    system_message['content'] += (
                        f'\n\nThis channel is the project "{channel.name}". Use the project context below to answer '
                        'questions about progress, owners, deadlines and blockers; cite sources when helpful.\n\n'
                        + tracker_facts()
                        + project_context
                    )

                content = f'{user.name if user else "User"}: {message_content}'
                own_attachments = _message_file_names(message)
                if own_attachments:
                    content += f' [attached: {", ".join(own_attachments)}]'
                if attachment_block:
                    content = f'{attachment_block}\n\n{content}'
                if images:
                    content = [
                        {
                            'type': 'text',
                            'text': content,
                        },
                        *[
                            part
                            for index, (image, label) in enumerate(images, start=1)
                            for part in (
                                *([{'type': 'text', 'text': f'Image {index}: {label}'}] if label else []),
                                {
                                    'type': 'image_url',
                                    'image_url': {
                                        'url': image,
                                    },
                                },
                            )
                        ],
                    ]

                # Resolve model config (same path automations use)
                from open_webui.utils.automations import _resolve_model_defaults

                # The channel: chat-ID prefix routes pipeline events to the channel socket emitter.
                form_data = {
                    **await _resolve_model_defaults(request.app, model_id),
                    'model': model_id,
                    'messages': [
                        system_message,
                        {'role': 'user', 'content': content},
                    ],
                    'stream': True,
                    'chat_id': f'channel:{channel.id}',
                    'id': response_message.id,
                    'session_id': f'channel:{channel.id}',
                    'background_tasks': {},
                }
                if files:
                    form_data['files'] = files
                if terminal_id:
                    form_data['terminal_id'] = terminal_id

                # Run the chat pipeline as a task; the channel emitter streams progress over socket events.
                result = await request.app.state.CHAT_COMPLETION_HANDLER(request, form_data, user=user)
                if collect is not None:
                    collect.append(
                        {
                            'message_id': response_message.id,
                            'thread_id': response_parent_id,
                            'task_ids': (result or {}).get('task_ids', []) if isinstance(result, dict) else [],
                        }
                    )

            except Exception as e:
                log.exception(e)

    return True


async def new_message_handler(request: Request, id: str, form_data: MessageForm, user, db):
    channel = await Channels.get_channel_by_id(id, db=db)
    if not channel:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=ERROR_MESSAGES.NOT_FOUND)

    if channel.type in ['group', 'dm']:
        if not await Channels.is_user_channel_member(channel.id, user.id, db=db):
            raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail=ERROR_MESSAGES.DEFAULT())
    else:
        if user.role != 'admin' and not await channel_has_access(
            user.id,
            channel,
            permission='write',
            strict=False,
            db=db,
        ):
            raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail=ERROR_MESSAGES.DEFAULT())

    # Thread parent / reply target must belong to this channel (no cross-channel binding).
    for ref_id in (form_data.parent_id, form_data.reply_to_id):
        if ref_id:
            ref = await Messages.get_message_by_id(ref_id, include_thread_replies=False, db=db)
            if not ref or ref.channel_id != channel.id:
                raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=ERROR_MESSAGES.DEFAULT())

    try:
        message = await Messages.insert_new_message(
            form_data, channel.id, user.id, request=request, event_actor=user, db=db
        )
        if message:
            if channel.type in ['group', 'dm']:
                members = await Channels.get_members_by_channel_id(channel.id, db=db)
                for member in members:
                    if not member.is_active:
                        await Channels.update_member_active_status(channel.id, member.user_id, True, db=db)

            message = await Messages.get_message_by_id(message.id, db=db)
            event_data = {
                'channel_id': channel.id,
                'message_id': message.id,
                'data': {
                    'type': 'message',
                    'data': {'temp_id': form_data.temp_id, **message.model_dump()},
                },
                'user': UserNameResponse(**user.model_dump()).model_dump(),
                'channel': channel.model_dump(),
            }

            await sio.emit(
                'events:channel',
                event_data,
                to=f'channel:{channel.id}',
            )

            if message.parent_id:
                # If this message is a reply, emit to the parent message as well
                parent_message = await Messages.get_message_by_id(message.parent_id, db=db)

                if parent_message:
                    await sio.emit(
                        'events:channel',
                        {
                            'channel_id': channel.id,
                            'message_id': parent_message.id,
                            'data': {
                                'type': 'message:reply',
                                'data': parent_message.model_dump(),
                            },
                            'user': UserNameResponse(**user.model_dump()).model_dump(),
                            'channel': channel.model_dump(),
                        },
                        to=f'channel:{channel.id}',
                    )
            if not (message.meta or {}).get('model_id'):
                await tracker_hooks.on_channel_activity(channel.id)
            # Two-way Telegram: the message goes to the members' own bots as the admin chose (runs aside).
            try:
                from open_webui.telegram import relay as telegram_relay

                telegram_relay.on_channel_message(channel, message)
            except Exception:
                log.debug('Telegram relay could not start', exc_info=True)
            return message, channel
        else:
            raise Exception('Error creating message')
    except Exception as e:
        log.exception(e)
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=ERROR_MESSAGES.DEFAULT())


@router.post('/{id}/messages/post', response_model=Optional[MessageModel])
async def post_new_message(
    request: Request,
    id: str,
    form_data: MessageForm,
    background_tasks: BackgroundTasks,
    user=Depends(get_verified_user),
    db: AsyncSession = Depends(get_async_session),
):
    await check_channels_access(request, user)
    # Message metadata is set by the server only.
    form_data.meta = None

    try:
        message, channel = await new_message_handler(request, id, form_data, user, db)
        try:
            if files := message.data.get('files', []):
                for file in files:
                    await Channels.set_file_message_id_in_channel_by_id(
                        channel.id, file.get('id', ''), message.id, db=db
                    )
        except Exception as e:
            log.debug(e)

        # NOTE: We intentionally do NOT pass db to background_handler.
        # Background tasks should manage their own short-lived sessions to avoid
        # holding database connections during slow operations (e.g., LLM calls).
        async def background_handler():
            active_user_ids = await get_user_ids_from_room(f'channel:{channel.id}')
            await create_task(None, app_channel_reply_handler(channel.id, message.id, user.id))
            await model_response_handler(request, channel, message, user)
            await send_notification(
                request,
                channel,
                message,
                active_user_ids,
            )

        background_tasks.add_task(background_handler)

        return message

    except HTTPException as e:
        raise e
    except Exception as e:
        log.exception(e)
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=ERROR_MESSAGES.DEFAULT())


# Get Channel Message


@router.get('/{id}/messages/{message_id}', response_model=Optional[MessageResponse])
async def get_channel_message(
    request: Request,
    id: str,
    message_id: str,
    user=Depends(get_verified_user),
    db: AsyncSession = Depends(get_async_session),
):
    await check_channels_access(request, user)
    channel = await Channels.get_channel_by_id(id, db=db)
    if not channel:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=ERROR_MESSAGES.NOT_FOUND)

    if channel.type in ['group', 'dm']:
        if not await Channels.is_user_channel_member(channel.id, user.id, db=db):
            raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail=ERROR_MESSAGES.DEFAULT())
    else:
        if user.role != 'admin' and not await channel_has_access(user.id, channel, permission='read', db=db):
            raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail=ERROR_MESSAGES.DEFAULT())

    message = await Messages.get_message_by_id(message_id, db=db)
    if not message:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=ERROR_MESSAGES.NOT_FOUND)

    if message.channel_id != id:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=ERROR_MESSAGES.DEFAULT())

    message_user = await Users.get_user_by_id(message.user_id, db=db)
    return MessageResponse(
        **{
            **message.model_dump(),
            'user': UserNameResponse(**message_user.model_dump()) if message_user else getattr(message, 'user', None),
        }
    )


# Get Channel Message Data


@router.get('/{id}/messages/{message_id}/data', response_model=Optional[dict])
async def get_channel_message_data(
    request: Request,
    id: str,
    message_id: str,
    user=Depends(get_verified_user),
    db: AsyncSession = Depends(get_async_session),
):
    await check_channels_access(request, user)
    channel = await Channels.get_channel_by_id(id, db=db)
    if not channel:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=ERROR_MESSAGES.NOT_FOUND)

    if channel.type in ['group', 'dm']:
        if not await Channels.is_user_channel_member(channel.id, user.id, db=db):
            raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail=ERROR_MESSAGES.DEFAULT())
    else:
        if user.role != 'admin' and not await channel_has_access(user.id, channel, permission='read', db=db):
            raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail=ERROR_MESSAGES.DEFAULT())

    message = await Messages.get_message_by_id(message_id, db=db)
    if not message:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=ERROR_MESSAGES.NOT_FOUND)

    if message.channel_id != id:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=ERROR_MESSAGES.DEFAULT())

    return message.data


# Pin Channel Message


class PinMessageForm(BaseModel):
    is_pinned: bool


@router.post('/{id}/messages/{message_id}/pin', response_model=Optional[MessageUserResponse])
async def pin_channel_message(
    request: Request,
    id: str,
    message_id: str,
    form_data: PinMessageForm,
    user=Depends(get_verified_user),
    db: AsyncSession = Depends(get_async_session),
):
    await check_channels_access(request, user)
    channel = await Channels.get_channel_by_id(id, db=db)
    if not channel:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=ERROR_MESSAGES.NOT_FOUND)

    if channel.type in ['group', 'dm']:
        if not await Channels.is_user_channel_member(channel.id, user.id, db=db):
            raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail=ERROR_MESSAGES.DEFAULT())
    else:
        # Pin/unpin mutates is_pinned/pinned_by/pinned_at — require write.
        if user.role != 'admin' and not await channel_has_access(user.id, channel, permission='write', db=db):
            raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail=ERROR_MESSAGES.DEFAULT())

    message = await Messages.get_message_by_id(message_id, db=db)
    if not message:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=ERROR_MESSAGES.NOT_FOUND)

    if message.channel_id != id:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=ERROR_MESSAGES.DEFAULT())

    try:
        await Messages.update_is_pinned_by_id(message_id, form_data.is_pinned, user.id, db=db)
        message = await Messages.get_message_by_id(message_id, db=db)
        message_user = await Users.get_user_by_id(message.user_id, db=db)
        message_data = MessageUserResponse(
            **{
                **message.model_dump(),
                'user': UserNameResponse(**message_user.model_dump())
                if message_user
                else getattr(message, 'user', None),
            }
        )

        await sio.emit(
            'events:channel',
            {
                'channel_id': channel.id,
                'message_id': message.id,
                'data': {
                    'type': 'message:update',
                    'data': message_data.model_dump(),
                },
                'user': UserNameResponse(**user.model_dump()).model_dump(),
                'channel': channel.model_dump(),
            },
            to=f'channel:{channel.id}',
        )

        await publish_event(
            request,
            EVENTS.MESSAGE_PINNED if form_data.is_pinned else EVENTS.MESSAGE_UNPINNED,
            actor=user,
            subject_id=message_id,
            subject_type='message',
            data={'channel_id': id},
        )
        return message_data
    except Exception as e:
        log.exception(e)
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=ERROR_MESSAGES.DEFAULT())


# Get Channel Thread Messages


@router.get('/{id}/messages/{message_id}/thread', response_model=list[MessageUserResponse])
async def get_channel_thread_messages(
    request: Request,
    id: str,
    message_id: str,
    skip: int = 0,
    limit: int = 50,
    around: str | None = None,
    before: str | None = None,
    user=Depends(get_verified_user),
    db: AsyncSession = Depends(get_async_session),
):
    await check_channels_access(request, user)
    channel = await Channels.get_channel_by_id(id, db=db)
    if not channel:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=ERROR_MESSAGES.NOT_FOUND)

    if channel.type in ['group', 'dm']:
        if not await Channels.is_user_channel_member(channel.id, user.id, db=db):
            raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail=ERROR_MESSAGES.DEFAULT())
    else:
        if user.role != 'admin' and not await channel_has_access(user.id, channel, permission='read', db=db):
            raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail=ERROR_MESSAGES.DEFAULT())

    message_list = await Messages.get_messages_by_parent_id(
        id, message_id, skip, min(max(limit, 1), 100), db=db, around=around, before=before
    )

    if not message_list:
        return []

    # Batch fetch all users in a single query (fixes N+1 problem)
    user_ids = list(set(m.user_id for m in message_list))
    fetched_users = {u.id: u for u in await Users.get_users_by_user_ids(user_ids, db=db)}

    # Batch fetch reactions in 1 query (fixes N+1)
    message_ids = [m.id for m in message_list]
    all_reactions = await Messages.get_reactions_by_message_ids(message_ids, db=db)

    messages = []
    for message in message_list:
        # Use message.user if present (for webhooks), otherwise look up by user_id
        user_info = message.user
        if user_info is None and message.user_id in fetched_users:
            user_info = UserNameResponse(**fetched_users[message.user_id].model_dump())

        messages.append(
            MessageUserResponse(
                **{
                    **message.model_dump(),
                    'reply_count': 0,
                    'latest_reply_at': None,
                    'reactions': all_reactions.get(message.id, []),
                    'user': user_info,
                }
            )
        )

    return messages


# Update Message By Id


@router.post('/{id}/messages/{message_id}/update', response_model=Optional[MessageModel])
async def update_message_by_id(
    request: Request,
    id: str,
    message_id: str,
    form_data: MessageForm,
    user=Depends(get_verified_user),
    db: AsyncSession = Depends(get_async_session),
):
    await check_channels_access(request, user)
    channel = await Channels.get_channel_by_id(id, db=db)
    if not channel:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=ERROR_MESSAGES.NOT_FOUND)

    message = await Messages.get_message_by_id(message_id, db=db)
    if not message:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=ERROR_MESSAGES.NOT_FOUND)

    if message.channel_id != id:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=ERROR_MESSAGES.DEFAULT())

    if channel.type in ['group', 'dm']:
        if not await Channels.is_user_channel_member(channel.id, user.id, db=db):
            raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail=ERROR_MESSAGES.DEFAULT())
        # Membership is not authorship — block cross-member edits.
        if user.role != 'admin' and message.user_id != user.id:
            raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail=ERROR_MESSAGES.DEFAULT())
    else:
        if user.role != 'admin' and not await channel_has_access(
            user.id, channel, permission='write', strict=False, db=db
        ):
            raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail=ERROR_MESSAGES.DEFAULT())
        # Write access is not authorship — block cross-member edits.
        if user.role != 'admin' and message.user_id != user.id:
            raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail=ERROR_MESSAGES.DEFAULT())

    form_data.meta = None
    try:
        await Messages.update_message_by_id(message_id, form_data, db=db)
        message = await Messages.get_message_by_id(message_id, db=db)
        await tracker_hooks.on_channel_activity(channel.id)

        if message:
            await sio.emit(
                'events:channel',
                {
                    'channel_id': channel.id,
                    'message_id': message.id,
                    'data': {
                        'type': 'message:update',
                        'data': message.model_dump(),
                    },
                    'user': UserNameResponse(**user.model_dump()).model_dump(),
                    'channel': channel.model_dump(),
                },
                to=f'channel:{channel.id}',
            )

        await publish_event(
            request,
            EVENTS.MESSAGE_UPDATED,
            actor=user,
            subject_id=message_id,
            data={'channel_id': id, 'content_preview': form_data.content[:300]},
        )
        return MessageModel(**message.model_dump())
    except Exception as e:
        log.exception(e)
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=ERROR_MESSAGES.DEFAULT())


# Add Reaction To Message


class ReactionForm(BaseModel):
    name: str


@router.post('/{id}/messages/{message_id}/reactions/add', response_model=bool)
async def add_reaction_to_message(
    request: Request,
    id: str,
    message_id: str,
    form_data: ReactionForm,
    user=Depends(get_verified_user),
    db: AsyncSession = Depends(get_async_session),
):
    await check_channels_access(request, user)
    channel = await Channels.get_channel_by_id(id, db=db)
    if not channel:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=ERROR_MESSAGES.NOT_FOUND)

    if channel.type in ['group', 'dm']:
        if not await Channels.is_user_channel_member(channel.id, user.id, db=db):
            raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail=ERROR_MESSAGES.DEFAULT())
    else:
        if user.role != 'admin' and not await channel_has_access(
            user.id,
            channel,
            permission='write',
            strict=False,
            db=db,
        ):
            raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail=ERROR_MESSAGES.DEFAULT())

    message = await Messages.get_message_by_id(message_id, db=db)
    if not message:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=ERROR_MESSAGES.NOT_FOUND)

    if message.channel_id != id:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=ERROR_MESSAGES.DEFAULT())

    try:
        await Messages.add_reaction_to_message(message_id, user.id, form_data.name, db=db)
        message = await Messages.get_message_by_id(message_id, db=db)

        await sio.emit(
            'events:channel',
            {
                'channel_id': channel.id,
                'message_id': message.id,
                'data': {
                    'type': 'message:reaction:add',
                    'data': {
                        **message.model_dump(),
                        'name': form_data.name,
                    },
                },
                'user': UserNameResponse(**user.model_dump()).model_dump(),
                'channel': channel.model_dump(),
            },
            to=f'channel:{channel.id}',
        )

        await publish_event(
            request,
            EVENTS.MESSAGE_REACTION_ADDED,
            actor=user,
            subject_id=message_id,
            data={'channel_id': id, 'reaction': form_data.name},
        )
        return True
    except Exception as e:
        log.exception(e)
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=ERROR_MESSAGES.DEFAULT())


# Remove Reaction By Id


@router.post('/{id}/messages/{message_id}/reactions/remove', response_model=bool)
async def remove_reaction_by_id_and_user_id_and_name(
    request: Request,
    id: str,
    message_id: str,
    form_data: ReactionForm,
    user=Depends(get_verified_user),
    db: AsyncSession = Depends(get_async_session),
):
    await check_channels_access(request, user)
    channel = await Channels.get_channel_by_id(id, db=db)
    if not channel:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=ERROR_MESSAGES.NOT_FOUND)

    if channel.type in ['group', 'dm']:
        if not await Channels.is_user_channel_member(channel.id, user.id, db=db):
            raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail=ERROR_MESSAGES.DEFAULT())
    else:
        if user.role != 'admin' and not await channel_has_access(
            user.id,
            channel,
            permission='write',
            strict=False,
            db=db,
        ):
            raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail=ERROR_MESSAGES.DEFAULT())

    message = await Messages.get_message_by_id(message_id, db=db)
    if not message:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=ERROR_MESSAGES.NOT_FOUND)

    if message.channel_id != id:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=ERROR_MESSAGES.DEFAULT())

    try:
        await Messages.remove_reaction_by_id_and_user_id_and_name(message_id, user.id, form_data.name, db=db)

        message = await Messages.get_message_by_id(message_id, db=db)

        await sio.emit(
            'events:channel',
            {
                'channel_id': channel.id,
                'message_id': message.id,
                'data': {
                    'type': 'message:reaction:remove',
                    'data': {
                        **message.model_dump(),
                        'name': form_data.name,
                    },
                },
                'user': UserNameResponse(**user.model_dump()).model_dump(),
                'channel': channel.model_dump(),
            },
            to=f'channel:{channel.id}',
        )

        await publish_event(
            request,
            EVENTS.MESSAGE_REACTION_REMOVED,
            actor=user,
            subject_id=message_id,
            data={'channel_id': id, 'reaction': form_data.name},
        )
        return True
    except Exception as e:
        log.exception(e)
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=ERROR_MESSAGES.DEFAULT())


# Delete Message By Id


@router.delete('/{id}/messages/{message_id}/delete', response_model=bool)
async def delete_message_by_id(
    request: Request,
    id: str,
    message_id: str,
    user=Depends(get_verified_user),
    db: AsyncSession = Depends(get_async_session),
):
    await check_channels_access(request, user)
    channel = await Channels.get_channel_by_id(id, db=db)
    if not channel:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=ERROR_MESSAGES.NOT_FOUND)

    message = await Messages.get_message_by_id(message_id, db=db)
    if not message:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=ERROR_MESSAGES.NOT_FOUND)

    if message.channel_id != id:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=ERROR_MESSAGES.DEFAULT())

    if channel.type in ['group', 'dm']:
        if not await Channels.is_user_channel_member(channel.id, user.id, db=db):
            raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail=ERROR_MESSAGES.DEFAULT())
        # Membership is not authorship — block cross-member deletes.
        if user.role != 'admin' and message.user_id != user.id:
            raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail=ERROR_MESSAGES.DEFAULT())
    else:
        if user.role != 'admin' and not await channel_has_access(
            user.id,
            channel,
            permission='write',
            strict=False,
            db=db,
        ):
            raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail=ERROR_MESSAGES.DEFAULT())
        # Write access is not authorship — block cross-member deletes.
        if user.role != 'admin' and message.user_id != user.id:
            raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail=ERROR_MESSAGES.DEFAULT())

    try:
        await tracker_hooks.on_message_deleted(message)
        await Messages.delete_message_by_id(message_id, db=db)
        await Messages.delete_replies_by_id(message_id, db=db)
        await sio.emit(
            'events:channel',
            {
                'channel_id': channel.id,
                'message_id': message.id,
                'data': {
                    'type': 'message:delete',
                    'data': {
                        **message.model_dump(),
                        'user': UserNameResponse(**user.model_dump()).model_dump(),
                    },
                },
                'user': UserNameResponse(**user.model_dump()).model_dump(),
                'channel': channel.model_dump(),
            },
            to=f'channel:{channel.id}',
        )

        if message.parent_id:
            # If this message is a reply, emit to the parent message as well
            parent_message = await Messages.get_message_by_id(message.parent_id, db=db)

            if parent_message:
                await sio.emit(
                    'events:channel',
                    {
                        'channel_id': channel.id,
                        'message_id': parent_message.id,
                        'data': {
                            'type': 'message:reply',
                            'data': parent_message.model_dump(),
                        },
                        'user': UserNameResponse(**user.model_dump()).model_dump(),
                        'channel': channel.model_dump(),
                    },
                    to=f'channel:{channel.id}',
                )

        await publish_event(
            request,
            EVENTS.MESSAGE_DELETED,
            actor=user,
            subject_id=message_id,
            data={'channel_id': id},
        )
        return True
    except Exception as e:
        log.exception(e)
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=ERROR_MESSAGES.DEFAULT())


# Webhooks


@router.get('/webhooks/{webhook_id}/profile/image')
async def get_webhook_profile_image(
    request: Request,
    webhook_id: str,
    user=Depends(get_verified_user),
    db: AsyncSession = Depends(get_async_session),
):
    """Get webhook profile image by webhook ID."""
    await check_channels_access(request, user)
    webhook = await Channels.get_webhook_by_id(webhook_id, db=db)
    if not webhook:
        # Return default favicon if webhook not found
        # LICENSE covers this Open WebUI fallback logo.
        # Do not alter, remove, obscure, or replace it except as LICENSE permits:
        # https://docs.openwebui.com/license.
        return FileResponse(f'{STATIC_DIR}/favicon.png')

    channel = await Channels.get_channel_by_id(webhook.channel_id, db=db)
    if not channel:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=ERROR_MESSAGES.NOT_FOUND)

    if channel.type in ['group', 'dm']:
        if not await Channels.is_user_channel_member(channel.id, user.id, db=db):
            raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail=ERROR_MESSAGES.DEFAULT())
    else:
        if user.role != 'admin' and not await channel_has_access(user.id, channel, permission='read', db=db):
            raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail=ERROR_MESSAGES.DEFAULT())

    if webhook.profile_image_url:
        # Check if it's url or base64
        if webhook.profile_image_url.startswith('http'):
            if ENABLE_PROFILE_IMAGE_URL_FORWARDING:
                return Response(
                    status_code=status.HTTP_302_FOUND,
                    headers={'Location': webhook.profile_image_url},
                )
            # When forwarding is disabled, fall through to the default image to prevent client-side IP/UA/Referer leaks.
        elif webhook.profile_image_url.startswith('data:image'):
            try:
                header, base64_data = webhook.profile_image_url.split(',', 1)
                image_data = base64.b64decode(base64_data)
                image_buffer = io.BytesIO(image_data)
                media_type = header.split(';')[0].lstrip('data:')

                return StreamingResponse(
                    image_buffer,
                    media_type=media_type,
                    headers={'Content-Disposition': 'inline'},
                )
            except Exception as e:
                pass

    # Return default favicon if no profile image
    # LICENSE covers this Open WebUI fallback logo.
    # Do not alter, remove, obscure, or replace it except as LICENSE permits:
    # https://docs.openwebui.com/license.
    return FileResponse(f'{STATIC_DIR}/favicon.png')


@router.get('/{id}/webhooks', response_model=list[ChannelWebhookModel])
async def get_channel_webhooks(
    request: Request,
    id: str,
    user=Depends(get_verified_user),
    db: AsyncSession = Depends(get_async_session),
):
    await check_channels_access(request, user)
    channel = await Channels.get_channel_by_id(id, db=db)
    if not channel:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=ERROR_MESSAGES.NOT_FOUND)

    # Only channel managers can view webhooks
    if not await Channels.is_user_channel_manager(channel.id, user.id, db=db) and user.role != 'admin':
        raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail=ERROR_MESSAGES.UNAUTHORIZED)

    return await Channels.get_webhooks_by_channel_id(id, db=db)


@router.post('/{id}/webhooks/create', response_model=ChannelWebhookModel)
async def create_channel_webhook(
    request: Request,
    id: str,
    form_data: ChannelWebhookForm,
    user=Depends(get_verified_user),
    db: AsyncSession = Depends(get_async_session),
):
    await check_channels_access(request, user)
    channel = await Channels.get_channel_by_id(id, db=db)
    if not channel:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=ERROR_MESSAGES.NOT_FOUND)

    # Only channel managers can create webhooks
    if not await Channels.is_user_channel_manager(channel.id, user.id, db=db) and user.role != 'admin':
        raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail=ERROR_MESSAGES.UNAUTHORIZED)

    webhook = await Channels.insert_webhook(id, user.id, form_data, db=db)
    if not webhook:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=ERROR_MESSAGES.DEFAULT())

    await publish_event(
        request,
        EVENTS.CHANNEL_WEBHOOK_CREATED,
        actor=user,
        subject_id=webhook.id,
        data={'channel_id': id, 'name': webhook.name},
    )
    return webhook


@router.post('/{id}/webhooks/{webhook_id}/update', response_model=ChannelWebhookModel)
async def update_channel_webhook(
    request: Request,
    id: str,
    webhook_id: str,
    form_data: ChannelWebhookForm,
    user=Depends(get_verified_user),
    db: AsyncSession = Depends(get_async_session),
):
    await check_channels_access(request, user)
    channel = await Channels.get_channel_by_id(id, db=db)
    if not channel:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=ERROR_MESSAGES.NOT_FOUND)

    # Only channel managers can update webhooks
    if not await Channels.is_user_channel_manager(channel.id, user.id, db=db) and user.role != 'admin':
        raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail=ERROR_MESSAGES.UNAUTHORIZED)

    webhook = await Channels.get_webhook_by_id(webhook_id, db=db)
    if not webhook or webhook.channel_id != id:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=ERROR_MESSAGES.NOT_FOUND)

    updated = await Channels.update_webhook_by_id(webhook_id, form_data, db=db)
    if not updated:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=ERROR_MESSAGES.DEFAULT())

    await publish_event(
        request,
        EVENTS.CHANNEL_WEBHOOK_UPDATED,
        actor=user,
        subject_id=webhook_id,
        data={'channel_id': id, 'name': updated.name},
    )
    return updated


@router.delete('/{id}/webhooks/{webhook_id}/delete', response_model=bool)
async def delete_channel_webhook(
    request: Request,
    id: str,
    webhook_id: str,
    user=Depends(get_verified_user),
    db: AsyncSession = Depends(get_async_session),
):
    await check_channels_access(request, user)
    channel = await Channels.get_channel_by_id(id, db=db)
    if not channel:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=ERROR_MESSAGES.NOT_FOUND)

    # Only channel managers can delete webhooks
    if not await Channels.is_user_channel_manager(channel.id, user.id, db=db) and user.role != 'admin':
        raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail=ERROR_MESSAGES.UNAUTHORIZED)

    webhook = await Channels.get_webhook_by_id(webhook_id, db=db)
    if not webhook or webhook.channel_id != id:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=ERROR_MESSAGES.NOT_FOUND)

    deleted = await Channels.delete_webhook_by_id(webhook_id, db=db)
    if deleted:
        await publish_event(
            request,
            EVENTS.CHANNEL_WEBHOOK_DELETED,
            actor=user,
            subject_id=webhook_id,
            data={'channel_id': id},
        )
    return deleted


# Public Webhook Endpoint


class WebhookMessageForm(BaseModel):
    content: str


@router.post('/webhooks/{webhook_id}/{token}')
async def post_webhook_message(
    request: Request,
    webhook_id: str,
    token: str,
    form_data: WebhookMessageForm,
    db: AsyncSession = Depends(get_async_session),
):
    """Public endpoint to post messages via webhook. No authentication required."""
    await check_channels_access(request)

    # Validate webhook
    webhook = await Channels.get_webhook_by_id_and_token(webhook_id, token, db=db)
    if not webhook:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail=ERROR_MESSAGES.INVALID_URL,
        )

    channel = await Channels.get_channel_by_id(webhook.channel_id, db=db)
    if not channel:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=ERROR_MESSAGES.NOT_FOUND)

    # Create message with webhook identity stored in meta
    message = await Messages.insert_new_message(
        MessageForm(content=form_data.content, meta={'webhook': {'id': webhook.id}}),
        webhook.channel_id,
        webhook.user_id,  # Required for DB but webhook info in meta takes precedence
        request=request,
        event_actor={'id': webhook.id, 'name': webhook.name, 'role': 'webhook', 'type': 'webhook'},
        event_source='channel_webhook',
        db=db,
    )

    if not message:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail=ERROR_MESSAGES.DEFAULT('Failed to create message'),
        )

    # Update last_used_at
    await Channels.update_webhook_last_used_at(webhook_id, db=db)
    await tracker_hooks.on_channel_activity(webhook.channel_id)

    # Get full message and emit event
    message = await Messages.get_message_by_id(message.id, db=db)

    event_data = {
        'channel_id': channel.id,
        'message_id': message.id,
        'data': {
            'type': 'message',
            'data': {
                **message.model_dump(),
                'user': {
                    'id': webhook.id,
                    'name': webhook.name,
                    'role': 'webhook',
                },
            },
        },
        'user': {
            'id': webhook.id,
            'name': webhook.name,
            'role': 'webhook',
        },
        'channel': channel.model_dump(),
    }

    await sio.emit(
        'events:channel',
        event_data,
        to=f'channel:{channel.id}',
    )

    return {'success': True, 'message_id': message.id}
