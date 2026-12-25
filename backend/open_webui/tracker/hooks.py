"""Entry points called from upstream code. Each is a no-op when the tracker is disabled and never raises."""

import logging
from typing import Optional

from open_webui.tracker.config import ENABLE_PROJECT_TRACKER

log = logging.getLogger(__name__)


async def on_channel_activity(channel_id: Optional[str]) -> None:
    """A message was posted, edited or deleted in the channel."""
    if not ENABLE_PROJECT_TRACKER or not channel_id:
        return
    try:
        from open_webui.tracker.models import Trackers

        await Trackers.mark_dirty(channel_id)
    except Exception:
        log.exception('Tracker: failed to mark channel %s dirty', channel_id)


async def on_ai_reply_started(channel_id: Optional[str], message_id: Optional[str], reply_id: Optional[str]) -> None:
    """The AI assistant started answering a channel message: it holds the message's work while it answers
    (tracker.claims)."""
    if not ENABLE_PROJECT_TRACKER or not channel_id or not message_id or not reply_id:
        return
    try:
        from open_webui.tracker import claims, config

        if config.TRACKER_ENABLE_CHANNEL_EDITS:
            await claims.start(channel_id, message_id, reply_id)
    except Exception:
        log.exception('Tracker: failed to record the reply to message %s', message_id)


async def on_ai_reply_done(reply_id: Optional[str]) -> None:
    """The AI assistant's reply in a channel finished: what it did not save goes back to the tracker."""
    if not ENABLE_PROJECT_TRACKER or not reply_id:
        return
    try:
        from open_webui.tracker import claims

        await claims.reply_done(reply_id)
    except Exception:
        log.exception('Tracker: failed to close the reply %s', reply_id)


async def on_message_deleted(message) -> None:
    """Called before a channel message is deleted, while its content is still available."""
    if not ENABLE_PROJECT_TRACKER or not getattr(message, 'channel_id', None):
        return
    try:
        from open_webui.models.users import Users
        from open_webui.tracker.models import Trackers

        user = await Users.get_user_by_id(message.user_id) if message.user_id else None
        await Trackers.add_deletion(
            message.channel_id,
            {
                'id': message.id,
                'user_name': user.name if user else 'Không rõ',
                'content': (message.content or '')[:1000],
                'created_at': message.created_at,
            },
        )
    except Exception:
        log.exception('Tracker: failed to record deletion of message %s', getattr(message, 'id', None))


async def on_channel_members_changed(channel_id: Optional[str]) -> None:
    """People joined the channel (or it was shared with more people): work already written to their name is linked
    to their account."""
    if not ENABLE_PROJECT_TRACKER or not channel_id:
        return
    try:
        from open_webui.tracker.people import relink_channel

        await relink_channel(channel_id)
    except Exception:
        log.exception('Tracker: failed to link owners again in channel %s', channel_id)


async def check_project_code(code: Optional[str]) -> Optional[str]:
    """The project code given to a new channel, when it may have it. The one hook that refuses: a channel is not made
    without a code, or with another channel's."""
    if not ENABLE_PROJECT_TRACKER:
        return None
    from fastapi import HTTPException

    from open_webui.tracker import projects

    try:
        return await projects.check(code)
    except projects.ProjectCodeError as error:
        raise HTTPException(status_code=400, detail=str(error))


async def on_channel_created(channel_id: Optional[str], code: Optional[str]) -> None:
    """The new channel gets its project code. Taken by another channel since it was checked: a random one, which its
    managers can change, rather than losing the channel."""
    if not ENABLE_PROJECT_TRACKER or not channel_id:
        return
    try:
        from open_webui.tracker import projects

        try:
            await projects.set_code(channel_id, code)
        except projects.ProjectCodeError:
            await projects.of(channel_id)
    except Exception:
        log.exception('Tracker: failed to give channel %s its project code', channel_id)


async def get_project_codes(channel_ids: list[str]) -> dict[str, str]:
    """{channel id: project code}, to show and to look channels up by."""
    if not ENABLE_PROJECT_TRACKER:
        return {}
    try:
        from open_webui.tracker import projects

        return await projects.codes_of(channel_ids)
    except Exception:
        log.exception('Tracker: failed to read the project codes')
        return {}


async def on_channel_deleted(channel_id: Optional[str]) -> None:
    """The channel is gone: its progress and update history go with it (file readings shared by content stay)."""
    if not ENABLE_PROJECT_TRACKER or not channel_id:
        return
    try:
        from open_webui.tracker.models import Trackers

        await Trackers.delete_channel(channel_id)
    except Exception:
        log.exception('Tracker: failed to remove the progress of deleted channel %s', channel_id)


async def get_channel_prompt_context(channel_id: str, exclude_message_ids: Optional[set[str]] = None) -> str:
    """Text appended to the system prompt when a model is mentioned in the channel; '' when disabled."""
    if not ENABLE_PROJECT_TRACKER:
        return ''
    try:
        from open_webui.tracker.service import build_channel_context

        return await build_channel_context(channel_id, exclude_message_ids)
    except Exception:
        log.exception('Tracker: failed to build context for channel %s', channel_id)
        return ''
