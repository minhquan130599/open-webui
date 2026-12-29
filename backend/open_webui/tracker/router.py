import datetime as dt
import time
from typing import Literal, Optional

from fastapi import APIRouter, Depends, HTTPException, Response, status
from pydantic import BaseModel

from open_webui.constants import ERROR_MESSAGES
from open_webui.models.channels import Channels
from open_webui.models.users import Users
from open_webui.tracker import codes, edits, media, mywork, projects, reminders, sla, sla_report, sla_send, team, timesheet, timesheet_week, worklog
from open_webui.tracker.config import EDIT_LEVELS, ENABLE_PROJECT_TRACKER
from open_webui.tracker.models import TrackerItemModel, Trackers
from open_webui.tracker.schema import drop_marked_files, load_state, render_state_markdown
from open_webui.utils.auth import get_admin_user, get_verified_user

router = APIRouter()


class TrackerStateResponse(BaseModel):
    channel_id: str
    state: Optional[dict] = None
    markdown: str = ''
    version: int = 0
    processed_at: Optional[int] = None
    pending_count: int = 0
    # A run holds a lease while it calls the LLM.
    processing: bool = False
    # Set after a failed run: the channel is not retried before this time (ns), except on refresh.
    next_attempt_at: Optional[int] = None
    last_error: Optional[str] = None
    # Closed ('dong') and cancelled ('huy') work items, newest first.
    archive: list[dict] = []
    # The viewer owns the channel or is an admin: may close, cancel and reopen items.
    can_manage: bool = False
    # Changes by hand (tracker.edits.can_edit): the channel's level, whether the viewer may change items (all of them
    # when can_manage or at the 'moi_nguoi' level; at the 'thanh_vien' level a member only the work given to them),
    # and may choose the level.
    edit_level: str = 'moi_nguoi'
    can_edit: bool = False
    can_set_level: bool = False
    # {item id: {'id': its work code's row, 'phut': minutes recorded, 'ma_nhom': the code of its group}} (tracker.codes)
    codes: dict[str, dict] = {}


class ArchiveForm(BaseModel):
    ids: list[str]
    kind: Literal['dong', 'huy', 'xoa']


async def _can_manage(channel, user) -> bool:
    """Admins, the channel owner and its managers (team leads) run the channel's progress."""
    return await team.can_manage(channel, user)


async def _get_readable_channel(channel_id: str, user):
    if not ENABLE_PROJECT_TRACKER:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=ERROR_MESSAGES.NOT_FOUND)
    if user.role == 'admin':
        channel = await Channels.get_channel_by_id(channel_id)
    else:
        channel = await Channels.get_channel_by_id_and_user_id(channel_id, user.id)
    if not channel:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=ERROR_MESSAGES.NOT_FOUND)
    return channel


@router.get('/channels/{channel_id}', response_model=TrackerStateResponse)
async def get_channel_state(channel_id: str, user=Depends(get_verified_user)):
    channel = await _get_readable_channel(channel_id, user)
    row = await Trackers.get_state(channel_id)
    if not row:
        return TrackerStateResponse(channel_id=channel_id, can_manage=await _can_manage(channel, user),
                                    **await _edit_rights(channel, user))
    if row.state and any(not item.get('id') for item in row.state.get('hang_muc') or []):
        await Trackers.ensure_item_ids(channel_id)  # state stored before items had ids
        row = await Trackers.get_state(channel_id)
    if row.state:
        await codes.ensure(channel_id)
        row = await Trackers.get_state(channel_id)
    listed, _ = await codes.register(channel_id)
    return TrackerStateResponse(
        channel_id=channel_id,
        state=row.state,
        markdown=render_state_markdown(load_state(row.state)) if row.state else '',
        version=row.version,
        processed_at=row.processed_at,
        pending_count=row.pending_count,
        processing=bool(row.lease_until and row.lease_until > time.time_ns()),
        # next_attempt_at is also set while waiting for file extraction; only report it for failures.
        next_attempt_at=row.next_attempt_at if row.fail_count else None,
        last_error=row.last_error if user.role == 'admin' else None,
        archive=sorted(row.archive or [], key=lambda e: e.get('archived_at') or 0, reverse=True),
        can_manage=await _can_manage(channel, user),
        codes={c['item_id']: {'id': c['id'], 'phut': c['phut'], 'ma_nhom': c['ma_nhom']} for c in listed if c['item_id']},
        **await _edit_rights(channel, user),
    )


async def _edit_rights(channel, user) -> dict:
    level = await edits.edit_level(channel.id)
    return {'edit_level': level, 'can_edit': await edits.can_edit(channel, user),
            'can_set_level': await edits.can_set_level(channel, user, level)}


async def _get_editable_channel(channel_id: str, user, action: str, item_ids=(), fields: Optional[dict] = None):
    """The channel, when this person may make this change by hand on these items (tracker.edits.can_edit)."""
    channel = await _get_readable_channel(channel_id, user)
    if item_ids:
        row = await Trackers.get_state(channel_id)
        state = load_state(row.state if row else None)
        found = {i.id: i for i in [*state.hang_muc, *state.cho_xac_nhan]}
        for item_id in item_ids:
            if not await edits.can_edit(channel, user, action, found.get(item_id), fields or {}):
                raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail=ERROR_MESSAGES.ACCESS_PROHIBITED)
    elif not await edits.can_edit(channel, user, action, None, fields):
        raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail=ERROR_MESSAGES.ACCESS_PROHIBITED)
    return channel


async def _get_managed_channel(channel_id: str, user):
    channel = await _get_readable_channel(channel_id, user)
    if not await _can_manage(channel, user):
        raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail=ERROR_MESSAGES.ACCESS_PROHIBITED)
    return channel


@router.post('/channels/{channel_id}/items/archive')
async def archive_work_items(channel_id: str, form: ArchiveForm, user=Depends(get_verified_user)):
    """Close ('dong'), cancel ('huy') or delete ('xoa': not real work, left out of reports) work items; they leave the
    panel and the LLM's view. Logged (tracker.edits)."""
    await _get_editable_channel(channel_id, user, form.kind)
    return {'archived': len(await edits.archive(channel_id, form.ids, form.kind, user=user))}


@router.post('/channels/{channel_id}/items/close-done')
async def close_done_work_items(channel_id: str, user=Depends(get_verified_user)):
    """Close every completed work item at once."""
    await _get_editable_channel(channel_id, user, 'dong')
    row = await Trackers.get_state(channel_id)
    done = (
        [i.get('id') for i in (row.state or {}).get('hang_muc') or [] if i.get('trang_thai') == 'hoan_thanh']
        if row
        else []
    )
    return {'archived': len(await edits.archive(channel_id, [i for i in done if i], 'dong', user=user))}


@router.post('/channels/{channel_id}/items/{item_id}/reopen')
async def reopen_work_item(channel_id: str, item_id: str, user=Depends(get_verified_user)):
    await _get_editable_channel(channel_id, user, 'mo_lai')
    if not await edits.reopen(channel_id, item_id, user=user):
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=ERROR_MESSAGES.NOT_FOUND)
    return {'status': True}


@router.post('/channels/{channel_id}/pending/{item_id}/confirm')
async def confirm_pending_item(channel_id: str, item_id: str, user=Depends(get_verified_user)):
    """A work item read without a source message joins the progress (open, nobody assigned yet)."""
    await _get_editable_channel(channel_id, user, 'duyet_cho')
    try:
        result = await edits.resolve_pending(channel_id, item_id, True, user=user)
    except edits.EditError as error:  # a proposed change whose item is gone (tracker.permits)
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=str(error))
    if result is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=ERROR_MESSAGES.NOT_FOUND)
    return {'status': True, 'id': result}


@router.post('/channels/{channel_id}/pending/{item_id}/cancel')
async def cancel_pending_item(channel_id: str, item_id: str, user=Depends(get_verified_user)):
    """Confirm a message's request to cancel: the waiting item is archived as cancelled, as cancelling by hand is."""
    await _get_editable_channel(channel_id, user, 'huy_cho')
    if not await edits.cancel_pending(channel_id, item_id, user=user):
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=ERROR_MESSAGES.NOT_FOUND)
    return {'status': True}


@router.delete('/channels/{channel_id}/pending/{item_id}')
async def delete_pending_item(channel_id: str, item_id: str, user=Depends(get_verified_user)):
    await _get_editable_channel(channel_id, user, 'bo_cho')
    if await edits.resolve_pending(channel_id, item_id, False, user=user) is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=ERROR_MESSAGES.NOT_FOUND)
    return {'status': True}


class PendingManyForm(BaseModel):
    ids: list[str]
    confirm: bool  # True: add them to the progress; False: delete them


@router.post('/channels/{channel_id}/pending/resolve')
async def resolve_pending_items(channel_id: str, form: PendingManyForm, user=Depends(get_verified_user)):
    """Add several waiting items to the progress at once, or delete them (a file's planned steps)."""
    await _get_editable_channel(channel_id, user, 'duyet_cho' if form.confirm else 'bo_cho')
    logged: list = []
    done = []
    for item_id in form.ids:
        try:
            if await edits.resolve_pending(channel_id, item_id, form.confirm, user=user, notify=False, out=logged) is not None:
                done.append(item_id)
        except edits.EditError:
            continue  # a proposed change whose item is gone stays for the manager to delete
    await edits.announce(channel_id, logged, user)  # one message for the whole choice
    return {'status': True, 'count': len(done)}


class DueForm(BaseModel):
    han: Optional[str] = None  # YYYY-MM-DD; empty clears the due date


@router.post('/channels/{channel_id}/items/{item_id}/due')
async def set_work_item_due(channel_id: str, item_id: str, form: DueForm, user=Depends(get_verified_user)):
    """Set an item's due date by hand (an open item, or one still waiting for confirmation). Logged."""
    await _get_editable_channel(channel_id, user, 'sua', [item_id], {'han': form.han})
    return await _edit(channel_id, item_id, {'han': form.han}, user)


async def _edit(channel_id: str, item_id: str, fields: dict, user) -> dict:
    try:
        if 'phu_trach' not in fields:
            fields = edits.clean_fields(fields)
        edit = await edits.edit_item(channel_id, item_id, fields, user=user)
    except edits.EditError as error:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=str(error))
    except LookupError:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=ERROR_MESSAGES.NOT_FOUND)
    # cho_duyet: the new deadline waits for a manager (overdue work under the SLA), the other changes are saved
    return {'status': True, 'edit': edit, 'cho_duyet': (edit or {}).get('cho_duyet')}


class ItemEditForm(BaseModel):
    ten: Optional[str] = None
    bat_dau: Optional[str] = None
    han: Optional[str] = None
    han_gio: Optional[str] = None
    trang_thai: Optional[str] = None
    tien_do: Optional[int] = None
    vuong_mac: Optional[str] = None
    ma: Optional[str] = None  # the work's own code, in place of the one given by K9
    phu_trach_ids: Optional[list[str]] = None  # owners as accounts


@router.post('/channels/{channel_id}/items/{item_id}/edit')
async def edit_work_item(channel_id: str, item_id: str, form: ItemEditForm, user=Depends(get_verified_user)):
    """Change an item's fields by hand (only the fields sent). Logged and kept through later runs and rebuilds; a
    message sent later that says otherwise still wins."""
    given = form.model_dump(exclude_unset=True)
    await _get_editable_channel(channel_id, user, 'sua', [item_id], given)
    try:
        fields = edits.clean_fields(given)
        if 'phu_trach_ids' in given:
            fields.update(await edits.owner_fields(channel_id, given['phu_trach_ids'] or []))
    except edits.EditError as error:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=str(error))
    return await _edit(channel_id, item_id, fields, user)


class ItemAddForm(ItemEditForm):
    ten: str
    chi_tiet: Optional[list[str]] = None


@router.post('/channels/{channel_id}/items')
async def add_work_item(channel_id: str, form: ItemAddForm, user=Depends(get_verified_user)):
    """Add a work item by hand. Logged; made again by every rebuild."""
    given = form.model_dump(exclude_unset=True)
    await _get_editable_channel(channel_id, user, 'them', (), given)
    try:
        fields = edits.clean_fields(given)
        if given.get('phu_trach_ids'):
            fields.update(await edits.owner_fields(channel_id, given['phu_trach_ids']))
        fields['chi_tiet'] = [str(d)[:300] for d in given.get('chi_tiet') or []][:4]
        edit = await edits.add_item(channel_id, fields, user=user)
    except edits.EditError as error:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=str(error))
    except LookupError:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=ERROR_MESSAGES.NOT_FOUND)
    return {'status': True, 'id': edit['item_id'], 'edit': edit}


@router.get('/channels/{channel_id}/edits')
async def get_work_item_edits(channel_id: str, item_id: Optional[str] = None, user=Depends(get_verified_user)):
    """The changes people made by hand, newest first: all of the channel's, or one item's."""
    await _get_readable_channel(channel_id, user)
    return list(reversed(await edits.history(channel_id, item_id=item_id)))


class FileMarkForm(BaseModel):
    message_id: str
    # True: mark the file as reference material (its items are dropped); False: unmark it (read again).
    skip: bool


async def _file_marks_response(channel, user) -> dict:
    row = await Trackers.get_state(channel.id)
    marks = (row.file_marks if row else None) or {}
    return {
        'channel_id': channel.id,
        'marks': marks.get('skip') or {},
        'pending': list((marks.get('reread') or {}).keys()),
        'can_manage': await _can_manage(channel, user),
    }


@router.get('/channels/{channel_id}/file-marks')
async def get_file_marks(channel_id: str, user=Depends(get_verified_user)):
    """Files marked as reference material (no task updates) and files being read again after an unmark."""
    channel = await _get_readable_channel(channel_id, user)
    return await _file_marks_response(channel, user)


@router.post('/channels/{channel_id}/files/{file_id}/mark')
async def mark_file(channel_id: str, file_id: str, form: FileMarkForm, user=Depends(get_verified_user)):
    """Mark an attached file as reference material, or unmark it. Its uploader and the channel's managers may do so."""
    channel = await _get_readable_channel(channel_id, user)
    message = next(iter(await Trackers.get_messages_by_ids(channel_id, {form.message_id})), None)
    files = [f for f in ((message.data or {}).get('files') or []) if isinstance(f, dict)] if message else []
    entry = next((f for f in files if media._file_id(f) == file_id), None)
    if not entry:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=ERROR_MESSAGES.NOT_FOUND)
    if message.user_id != user.id and not await _can_manage(channel, user):
        raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail=ERROR_MESSAGES.ACCESS_PROHIBITED)

    await Trackers.mark_dirty(channel_id, force=True)
    if form.skip:
        mark = {
            'msg': message.id,
            'ten': str(entry.get('name') or entry.get('filename') or 'tệp'),
            'boi': user.id,
            'boi_ten': user.name,
            'tu': 'nguoi',
            'luc': time.time_ns(),
        }
        await Trackers.set_file_mark(channel_id, file_id, mark, message.id)
        # Its items go at once; the next run keeps them out too.
        row = await Trackers.get_state(channel_id)
        skip = ((row.file_marks if row else None) or {}).get('skip') or {}

        def drop(state):
            drop_marked_files(state, skip)
            return True

        await Trackers.edit_state(channel_id, drop)
    else:
        await Trackers.set_file_mark(channel_id, file_id, None, message.id)
    return await _file_marks_response(channel, user)


class RolesForm(BaseModel):
    roles: list[dict]  # [{'ten': 'AM', 'ids': [user ids]}]


class IdsForm(BaseModel):
    ids: list[str]


class AssignForm(BaseModel):
    user_ids: list[str]
    remember: Optional[str] = None  # the unlinked name the item had ("Duy"), remembered as this account's alias


class ManagerForm(BaseModel):
    user_id: str
    manager: bool


class OwnerForm(BaseModel):
    user_id: str


class EditSettingsForm(BaseModel):
    quyen_sua: Optional[Literal['admin', 'quan_ly', 'thanh_vien', 'moi_nguoi']] = None  # None: the system default
    thong_bao_sua: Optional[bool] = None


@router.post('/channels/{channel_id}/edit-settings')
async def set_edit_settings(channel_id: str, form: EditSettingsForm, user=Depends(get_verified_user)):
    """Who may change the progress by hand, and whether changes are announced in the channel. The owner and admins;
    only an admin sets or lifts the 'admin' level."""
    from open_webui.tracker import channel_config

    channel = await _get_readable_channel(channel_id, user)
    given = form.model_dump(exclude_unset=True)
    if 'quyen_sua' in given and not await edits.can_set_level(channel, user, given['quyen_sua']):
        raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail=ERROR_MESSAGES.ACCESS_PROHIBITED)
    if 'thong_bao_sua' in given and not (user.role == 'admin' or channel.user_id == user.id):
        raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail=ERROR_MESSAGES.ACCESS_PROHIBITED)

    def change(config):
        config.update(given)

    config = await channel_config.update(channel_id, change)
    return {'quyen_sua': config['quyen_sua'], 'thong_bao_sua': config['thong_bao_sua'],
            'edit_level': await edits.edit_level(channel_id)}


@router.get('/channels/{channel_id}/team')
async def get_channel_team(channel_id: str, user=Depends(get_verified_user)):
    """Members (owner, managers, left-out, left the company), the role table and aliases of a channel."""
    channel = await _get_readable_channel(channel_id, user)
    from open_webui.tracker import channel_config

    config = await channel_config.get(channel.id)
    level = await edits.edit_level(channel.id)
    return {**await team.team(channel), 'can_manage': await _can_manage(channel, user),
            'can_change_owner': user.role == 'admin' or channel.user_id == user.id,
            'edit_settings': {'quyen_sua': config['quyen_sua'], 'thong_bao_sua': config['thong_bao_sua'],
                              'edit_level': level, 'can_set_level': await edits.can_set_level(channel, user, level),
                              'can_set_notices': user.role == 'admin' or channel.user_id == user.id}}


@router.post('/channels/{channel_id}/roles')
async def set_channel_roles(channel_id: str, form: RolesForm, user=Depends(get_verified_user)):
    """Replace the channel's roles and teams; open items given to a role follow its new people."""
    await _get_managed_channel(channel_id, user)
    await team.set_roles(channel_id, form.roles)
    return {'status': True}


@router.post('/channels/{channel_id}/left-out')
async def set_channel_left_out(channel_id: str, form: IdsForm, user=Depends(get_verified_user)):
    """People never given work meant for everyone (besides admins, the owner and managers)."""
    await _get_managed_channel(channel_id, user)
    await team.set_left_out(channel_id, form.ids)
    return {'status': True}


@router.post('/channels/{channel_id}/items/{item_id}/assign')
async def assign_work_item(channel_id: str, item_id: str, form: AssignForm, user=Depends(get_verified_user)):
    await _get_editable_channel(channel_id, user, 'sua', [item_id], {'phu_trach_ids': form.user_ids})
    try:
        fields = await edits.owner_fields(channel_id, form.user_ids)
    except edits.EditError:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=ERROR_MESSAGES.NOT_FOUND)
    result = await _edit(channel_id, item_id, fields, user)
    if form.remember and len(fields['phu_trach_ids']) == 1:
        await team.remember_alias(channel_id, form.remember, fields['phu_trach_ids'][0])
    return result


@router.delete('/channels/{channel_id}/aliases/{name}')
async def delete_channel_alias(channel_id: str, name: str, user=Depends(get_verified_user)):
    await _get_managed_channel(channel_id, user)
    await team.remove_alias(channel_id, name)
    return {'status': True}


@router.post('/channels/{channel_id}/managers')
async def set_channel_manager(channel_id: str, form: ManagerForm, user=Depends(get_verified_user)):
    """Name or remove a manager (team lead). The owner and admins only."""
    channel = await _get_readable_channel(channel_id, user)
    if not (user.role == 'admin' or channel.user_id == user.id):
        raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail=ERROR_MESSAGES.ACCESS_PROHIBITED)
    if not await team.set_manager(channel_id, form.user_id, form.manager):
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail='Người này không phải thành viên kênh')
    return {'status': True}


@router.post('/channels/{channel_id}/owner')
async def transfer_channel_owner(channel_id: str, form: OwnerForm, user=Depends(get_verified_user)):
    """Hand the channel over to another member; the previous owner stays as a manager. The owner and admins only."""
    channel = await _get_readable_channel(channel_id, user)
    if not (user.role == 'admin' or channel.user_id == user.id):
        raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail=ERROR_MESSAGES.ACCESS_PROHIBITED)
    if not await team.transfer_owner(channel_id, form.user_id):
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail='Người này không phải thành viên kênh')
    return {'status': True}


@router.post('/channels/{channel_id}/refresh')
async def refresh_channel_state(channel_id: str, user=Depends(get_verified_user)):
    await _get_readable_channel(channel_id, user)
    # Not mark_dirty: a refresh is not a message, and it must also skip the retry backoff of a failed run.
    await Trackers.request_refresh(channel_id)
    return {'status': True}


@router.get('/channels/{channel_id}/items', response_model=list[TrackerItemModel])
async def get_channel_items(
    channel_id: str,
    start: Optional[int] = None,
    end: Optional[int] = None,
    limit: int = 50,
    user=Depends(get_verified_user),
):
    """Processed batches with their summaries; start/end are unix seconds."""
    await _get_readable_channel(channel_id, user)
    start_ns = (start or 0) * 1_000_000_000
    end_ns = (end or int(time.time()) + 1) * 1_000_000_000
    return await Trackers.get_items(channel_id, start_ns, end_ns, min(max(limit, 1), 200))


# ---- Work codes and time spent (tracker.codes, tracker.timesheet) ----

MAX_DAYS = 100  # days one timesheet request may cover
LOGGABLE = ('mo', 'cho_duyet', 'dong')  # work people can record time on: not cancelled, deleted or not found again


def _period(start: Optional[str], end: Optional[str]) -> tuple[str, str]:
    """The days asked for (YYYY-MM-DD), the current week (from Monday) by default."""
    today = dt.date.fromisoformat(mywork.today())
    try:
        first = dt.date.fromisoformat(start) if start else today - dt.timedelta(days=today.weekday())
        last = dt.date.fromisoformat(end) if end else first + dt.timedelta(days=6)
    except ValueError:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail='Ngày không hợp lệ (YYYY-MM-DD)')
    if not 0 <= (last - first).days < MAX_DAYS:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=f'Khoảng ngày tối đa {MAX_DAYS} ngày')
    return first.isoformat(), last.isoformat()


@router.get('/channels/{channel_id}/timesheet')
async def get_timesheet(
    channel_id: str, start: Optional[str] = None, end: Optional[str] = None, user=Depends(get_verified_user)
):
    """The time entries of a period (its managers, and who reads all timesheets: everyone's; a member: their own), the channel's work codes with the
    minutes recorded in all, and its members."""
    channel = await _get_readable_channel(channel_id, user)
    can_manage = await _can_manage(channel, user)
    sees_all = can_manage or await timesheet.sees_everyone(user)
    first, last = _period(start, end)
    await codes.ensure(channel_id)
    listed, roots = await codes.register(channel_id)
    entries = [{**e, 'code_id': roots.get(e['code_id'], e['code_id'])}
               for e in await timesheet.listed(first, last, channel_id=channel_id,
                                               user_id=None if sees_all else user.id)]
    people = await team.workers(channel)
    if can_manage and user.id not in people:  # an admin outside the channel records for its members, or for themselves
        people.update(await team._names([user.id], channel_id))
    members = [{'id': i, 'name': n} for i, n in sorted(people.items(), key=lambda p: p[1].lower())]
    gone = {e['user_id'] for e in entries} - {m['id'] for m in members}
    return {
        'channel_id': channel_id, 'start': first, 'end': last, 'today': mywork.today(), 'user_id': user.id,
        'can_manage': can_manage, 'sees_all': sees_all, 'project_code': await projects.of(channel_id),
        'codes': listed, 'entries': entries, 'members': members,
        'former': [{'id': i, 'name': n} for i, n in (await team._names(sorted(gone), channel_id)).items()],
    }


@router.get('/channels/{channel_id}/items/{item_id}/history')
async def get_work_item_history(channel_id: str, item_id: str, user=Depends(get_verified_user)):
    """One piece of work, open or closed: how it changed and from which messages and files, and the time recorded on it since the start (its managers:
    everyone's lines; a member: their own, with the total of all, as on the work's card)."""
    channel = await _get_readable_channel(channel_id, user)
    work = await worklog.all_work(channel_id)
    item = next((i for i in work.hang_muc if i.id == item_id), None)
    if item is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail='Không tìm thấy việc này')
    can_manage = await _can_manage(channel, user)
    sees_all = can_manage or await timesheet.sees_everyone(user)
    await codes.ensure(channel_id)
    listed, roots = await codes.register(channel_id)
    code = next((c for c in listed if c['item_id'] == item_id), None)
    entries = [{**e, 'code_id': code['id']}
               for e in await timesheet.listed('0000-01-01', '9999-12-31', channel_id=channel_id,
                                               user_id=None if sees_all else user.id)
               if code and roots.get(e['code_id']) == code['id']]
    return {
        'channel_id': channel_id, 'channel_name': channel.name, 'today': mywork.today(), 'user_id': user.id,
        'can_manage': can_manage, 'sees_all': sees_all,
        'item': {k: getattr(item, k) for k in ('id', 'ten', 'trang_thai', 'tien_do', 'bat_dau', 'han', 'vuong_mac', 'phu_trach')},
        'code': code, 'can_log': bool(code) and code['tinh_trang'] in LOGGABLE,
        'lam_tu': await timesheet.first_day(channel_id, [c for c, root in roots.items() if code and root == code['id']]),
        **await worklog.story(channel_id, item, work), 'entries': entries,
        'names': await team._names(sorted({e['user_id'] for e in entries}), channel_id),
    }


class TimeEntryForm(BaseModel):
    code_id: Optional[str] = None
    item_id: Optional[str] = None  # in place of code_id: the work item, by its id in the progress
    ngay: str
    phut: int
    ghi_chu: Optional[str] = None
    user_id: Optional[str] = None  # who did the work; the channel's managers may record for a member


class TimeEntryEditForm(BaseModel):
    code_id: Optional[str] = None
    ngay: Optional[str] = None
    phut: Optional[int] = None
    ghi_chu: Optional[str] = None


async def _loggable_code(channel_id: str, code_id: Optional[str], item_id: Optional[str] = None) -> str:
    """The code to record time on, when its work can take it."""
    await codes.ensure(channel_id)
    listed, roots = await codes.register(channel_id)
    wanted = roots.get(code_id) if code_id else None
    code = next((c for c in listed if (c['id'] == wanted if code_id else item_id and c['item_id'] == item_id)), None)
    if code is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail='Không tìm thấy việc này')
    if code['tinh_trang'] not in LOGGABLE:
        reason = 'chưa gắn được với việc nào trong tiến độ' if code['tinh_trang'] == 'chua_gan' else 'đã hủy hoặc đã xóa'
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=f'Việc {code["ma"]} {reason}, không ghi giờ được')
    return code['id']


async def _own_entry(channel_id: str, entry_id: str, user) -> dict:
    """The entry, when this person may change it: their own, or anyone's for the channel's managers."""
    channel = await _get_readable_channel(channel_id, user)
    entry = await timesheet.get(entry_id)
    if entry is None or entry['channel_id'] != channel_id:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=ERROR_MESSAGES.NOT_FOUND)
    if entry['user_id'] != user.id and not await _can_manage(channel, user):
        raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail=ERROR_MESSAGES.ACCESS_PROHIBITED)
    return entry


@router.post('/channels/{channel_id}/timesheet')
async def add_time_entry(channel_id: str, form: TimeEntryForm, user=Depends(get_verified_user)):
    channel = await _get_readable_channel(channel_id, user)
    worker = form.user_id or user.id
    if worker != user.id:
        if not await _can_manage(channel, user):
            raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail=ERROR_MESSAGES.ACCESS_PROHIBITED)
        if worker not in await team.workers(channel):
            raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail='Người này không phải thành viên kênh')
    code_id = await _loggable_code(channel_id, form.code_id, form.item_id)
    try:
        return await timesheet.add(channel_id, code_id, worker, form.ngay, form.phut, form.ghi_chu, by=user.id)
    except timesheet.TimesheetError as error:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=str(error))


@router.put('/channels/{channel_id}/timesheet/{entry_id}')
async def edit_time_entry(channel_id: str, entry_id: str, form: TimeEntryEditForm, user=Depends(get_verified_user)):
    """Change an entry (only the fields sent); the values before are kept with it."""
    entry = await _own_entry(channel_id, entry_id, user)
    given = form.model_dump(exclude_unset=True)
    if given.get('code_id') and given['code_id'] != entry['code_id']:
        _, roots = await codes.register(channel_id)
        if roots.get(given['code_id']) == roots.get(entry['code_id']):
            given.pop('code_id')  # the same work, under the code it was merged into
        else:
            given['code_id'] = await _loggable_code(channel_id, given['code_id'])
    try:
        changed = await timesheet.change(entry_id, given, by=user.id)
    except timesheet.TimesheetError as error:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=str(error))
    if changed is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=ERROR_MESSAGES.NOT_FOUND)
    return changed


@router.delete('/channels/{channel_id}/timesheet/{entry_id}')
async def delete_time_entry(channel_id: str, entry_id: str, user=Depends(get_verified_user)):
    await _own_entry(channel_id, entry_id, user)
    return {'status': await timesheet.remove(entry_id, by=user.id)}


class BindForm(BaseModel):
    item_id: str


@router.post('/channels/{channel_id}/codes/{code_id}/bind')
async def bind_work_code(channel_id: str, code_id: str, form: BindForm, user=Depends(get_verified_user)):
    """Which open item a code still looking for its work is (after the channel was summed up again)."""
    await _get_managed_channel(channel_id, user)
    listed, _ = await codes.register(channel_id)
    code = next((c for c in listed if c['id'] == code_id), None)
    if code is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=ERROR_MESSAGES.NOT_FOUND)
    if code['tinh_trang'] != 'chua_gan':
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=f'Mã {code["ma"]} đang gắn với việc «{code["ten"]}»')
    if not await codes.bind(channel_id, code_id, form.item_id):
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail='Không tìm thấy việc này')
    return {'status': True}


class ProjectCodeForm(BaseModel):
    ma: str


@router.post('/channels/{channel_id}/project-code')
async def set_channel_project_code(channel_id: str, form: ProjectCodeForm, user=Depends(get_verified_user)):
    """The project's code, no other project's; the K9 codes given before follow it, the old ones still lead to their work."""
    await _get_managed_channel(channel_id, user)
    try:
        return {'project_code': await codes.set_project_code(channel_id, form.ma)}
    except projects.ProjectCodeError as error:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=str(error))


@router.get('/timesheet/mine')
async def get_my_timesheet(start: Optional[str] = None, end: Optional[str] = None, user=Depends(get_verified_user)):
    """The viewer's own time entries of a period in every project, with the work they can record time on."""
    _require_tracker()
    first, last = _period(start, end)
    channels = {c.id: c for c in await mywork.readable_channels(user)}
    entries = [e for e in await timesheet.listed(first, last, user_id=user.id) if e['channel_id'] in channels]
    mine = {(w.channel_id, w.id) for w in await mywork.work_of(user, user.id) or []}
    listed = []
    for channel_id in {c for c, _ in mine} | {e['channel_id'] for e in entries}:
        await codes.ensure(channel_id)
        known, roots = await codes.register(channel_id)
        for entry in entries:
            if entry['channel_id'] == channel_id:
                entry['code_id'] = roots.get(entry['code_id'], entry['code_id'])
        used = {e['code_id'] for e in entries}
        listed += [c for c in known if c['id'] in used or (channel_id, c['item_id']) in mine]
    return {
        'start': first, 'end': last, 'today': mywork.today(), 'user_id': user.id, 'entries': entries, 'codes': listed,
        'channels': [{'id': i, 'name': channels[i].name} for i in {c['channel_id'] for c in listed}],
        'week': await timesheet_week.week_of(user, first, list(channels)),
    }


class TimesheetWeekForm(BaseModel):
    enable: bool
    hours: float
    when: Literal['fri', 'mon']
    time: str
    channels: list[str] = []  # empty: every project


@router.get('/timesheet/week-settings')
async def get_timesheet_week_settings(user=Depends(get_admin_user)):
    _require_tracker()
    return await _with_projects(await timesheet_week.get_settings())


@router.post('/timesheet/week-settings')
async def update_timesheet_week_settings(form: TimesheetWeekForm, user=Depends(get_admin_user)):
    _require_tracker()
    try:
        return await _with_projects(
            await timesheet_week.save_settings(form.enable, form.hours, form.when, form.time, form.channels))
    except timesheet_week.WeekError as error:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=str(error))


@router.get('/timesheet/week-preview')
async def preview_timesheet_week(user=Depends(get_admin_user)):
    """Who is short of hours now and would be emailed. Sends nothing."""
    _require_tracker()
    return await timesheet_week.preview()


@router.post('/timesheet/week-test')
async def test_timesheet_week(user=Depends(get_admin_user)):
    """One email to the admin asking for it, with their own week."""
    from open_webui.tracker import mailer

    _require_tracker()
    try:
        await timesheet_week.send_sample(user)
    except mailer.MailError as error:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=str(error))
    return {'email': user.email}


def _require_tracker():
    if not ENABLE_PROJECT_TRACKER:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=ERROR_MESSAGES.NOT_FOUND)


@router.get('/my-work')
async def get_my_work(user_id: Optional[str] = None, user=Depends(get_verified_user)):
    """Open work items of the user, or of a member when the viewer owns their channels (admins: anyone)."""
    _require_tracker()
    target_id = user_id or user.id
    entries = await mywork.work_of(user, target_id)
    if entries is None:
        raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail=ERROR_MESSAGES.ACCESS_PROHIBITED)
    target = user if target_id == user.id else await Users.get_user_by_id(target_id)
    return {
        'user': {'id': target_id, 'name': target.name if target else ''},
        'today': mywork.today(),
        'items': [e.to_dict() for e in entries],
        'can_view_team': bool(await mywork.managed_channels(user)),
    }


@router.get('/board')
async def get_board(mode: Literal['mine', 'team'] = 'mine', user=Depends(get_verified_user)):
    """The "My work" page: work items grouped by channel, for the viewer ('mine') or their team ('team')."""
    _require_tracker()
    return await mywork.board(user, mode)


@router.get('/team')
async def get_team(user=Depends(get_verified_user)):
    """People in the channels the viewer owns (admins: all channels) with counts of their open items."""
    _require_tracker()
    return await mywork.team_of(user)


class ReminderSettingsForm(BaseModel):
    enable: bool
    time: str
    day_before: bool


class EditLevelForm(BaseModel):
    # None or '': back to the server's default (TRACKER_EDIT_LEVEL)
    edit_level: Optional[Literal['admin', 'quan_ly', 'thanh_vien', 'moi_nguoi', '']] = None


@router.get('/edit-level')
async def get_edit_level(user=Depends(get_admin_user)):
    """Who may change the progress by hand in channels that did not choose (admins)."""
    from open_webui.models.config import Config
    from open_webui.tracker.config import TRACKER_EDIT_LEVEL

    _require_tracker()
    stored = (await Config.get_many('tracker.edit_level')).get('tracker.edit_level')
    return {'edit_level': stored if stored in EDIT_LEVELS else '', 'server_default': TRACKER_EDIT_LEVEL}


@router.post('/edit-level')
async def set_edit_level(form: EditLevelForm, user=Depends(get_admin_user)):
    from open_webui.models.config import Config
    from open_webui.tracker.config import reset_runtime_cache

    _require_tracker()
    await Config.upsert({'tracker.edit_level': form.edit_level or None})
    reset_runtime_cache()
    return await get_edit_level(user)


# ---- SLA of overdue work (tracker.sla) ----


@router.get('/sla')
async def get_sla(month: Optional[str] = None, user=Depends(get_verified_user)):
    """The SLA missed in a month (YYYY-MM) and the overdue work being reminded of, as far as the viewer may see."""
    _require_tracker()
    try:
        return await sla.view(user, month)
    except sla.SlaError as error:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=str(error))


@router.get('/sla/report')
async def get_sla_file(month: Optional[str] = None, user=Depends(get_verified_user)):
    """The month's SLA report as an Excel file, as far as the viewer may see."""
    _require_tracker()
    try:
        data = await sla_report.figures(user, month)
    except sla.SlaError as error:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=str(error))
    return Response(await sla_report.workbook(data), media_type=sla_report.XLSX,
                    headers={'Content-Disposition': f'attachment; filename="{sla_report.file_name(data)}"'})


@router.get('/sla/sends')
async def get_sla_sends(user=Depends(get_verified_user)):
    """The SLA reports the viewer asked to be emailed on some day."""
    _require_tracker()
    return await sla_send.listed(user)


@router.delete('/sla/sends/{send_id}')
async def cancel_sla_send(send_id: str, user=Depends(get_verified_user)):
    _require_tracker()
    if not await sla_send.cancel(user, send_id):
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=ERROR_MESSAGES.NOT_FOUND)
    return {'status': True}


class SlaSettingsForm(BaseModel):
    enable: bool
    start: Optional[str] = None  # empty: the day it is switched on
    time: str
    channels: list[str] = []  # empty: every project


async def _with_projects(settings: dict) -> dict:
    known = sorted(mywork.project_channels(await Channels.get_channels()), key=lambda c: (c.name or '').lower())
    return {**settings, 'known': [{'id': c.id, 'name': c.name} for c in known]}


@router.get('/sla/settings')
async def get_sla_settings(user=Depends(get_admin_user)):
    _require_tracker()
    return await _with_projects(await sla.get_settings())


@router.post('/sla/settings')
async def update_sla_settings(form: SlaSettingsForm, user=Depends(get_admin_user)):
    _require_tracker()
    try:
        return await _with_projects(await sla.save_settings(form.enable, form.start, form.time, form.channels))
    except sla.SlaError as error:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=str(error))


class SlaExemptForm(BaseModel):
    ly_do: str = ''  # empty: take the exemption back


@router.post('/sla/{row_id}/exempt')
async def exempt_sla(row_id: str, form: SlaExemptForm, user=Depends(get_verified_user)):
    """Exempt one person's missed SLA, with a reason (the channel's managers)."""
    _require_tracker()
    try:
        return await sla.exempt(row_id, form.ly_do, user)
    except PermissionError:
        raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail=ERROR_MESSAGES.ACCESS_PROHIBITED)
    except LookupError:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=ERROR_MESSAGES.NOT_FOUND)


@router.post('/sla/run')
async def run_sla_now(user=Depends(get_admin_user)):
    """Do today's SLA run now (real emails); what was already sent or recorded is not done again."""
    _require_tracker()
    if not (await sla.get_settings())['enable']:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail='SLA đang tắt')
    day = dt.date.fromisoformat(mywork.today())
    if not sla.is_working_day(day, await sla._holidays()):
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail='Hôm nay không phải ngày làm việc')
    result = await sla.run_locked(day)
    if result is None:
        raise HTTPException(status_code=status.HTTP_409_CONFLICT, detail='Lượt chạy SLA khác đang diễn ra')
    return result


@router.get('/reminders/settings')
async def get_reminder_settings(user=Depends(get_admin_user)):
    _require_tracker()
    return await reminders.get_settings()


@router.post('/reminders/settings')
async def update_reminder_settings(form: ReminderSettingsForm, user=Depends(get_admin_user)):
    _require_tracker()
    try:
        return await reminders.set_settings(form.enable, form.time, form.day_before)
    except ValueError as e:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=str(e))


@router.post('/reminders/send')
async def send_reminders_now(user=Depends(get_admin_user)):
    """Send today's reminders now; owners already reminded today are not notified again."""
    _require_tracker()
    settings = await reminders.get_settings()
    return {'created': await reminders.send_due_reminders(settings['day_before'])}


@router.get('/stats')
async def get_stats(user=Depends(get_admin_user)):
    if not ENABLE_PROJECT_TRACKER:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=ERROR_MESSAGES.NOT_FOUND)
    return await Trackers.get_stats(time.time_ns())
