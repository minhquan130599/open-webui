"""Channel -> Telegram: what a channel sends back to its members' own bots (two-way chat).

What is sent is chosen by the admin (monitor page → Telegram, `telegram.relay`):
  knight   - only the answers of Knight to the user's own messages sent from Telegram that call it   [default]
  mentions - those, plus messages of any channel that mention the user (<@U:id|name>)
  all      - those, plus every message of the channel the user chose in the bot
  off      - nothing goes back (Telegram -> channel only)

A message is never sent back to its author. Each user receives through their own bot only, and only when they can
still use the channel. A relayed message is mapped to the channel message, so replying to it in Telegram writes in
that thread (and replying to an answer of Knight asks Knight again, as on the web).

Answers of Knight are followed until they are complete (the placeholder message is filled while the model writes),
then sent once.
"""

import asyncio
import html
import logging
import time
from typing import Optional

log = logging.getLogger(__name__)

FOLLOW_EVERY = 2.0  # seconds between two looks at an answer being written
_asked: dict[str, tuple[str, float]] = {}  # answer message id -> (user id asking from Telegram, when)
_tasks: set = set()


def _spawn(coro) -> None:
    task = asyncio.create_task(coro)
    _tasks.add(task)
    task.add_done_callback(_tasks.discard)


def asked_from_telegram(answer_id: str, user_id: str) -> None:
    """The answer is followed by the Telegram flow of the person who asked (sent to them there): the relay does not
    send it to them a second time."""
    now = time.monotonic()
    _asked[answer_id] = (user_id, now)
    for key in [k for k, (_, at) in _asked.items() if now - at > 3600]:
        _asked.pop(key, None)


def mentioned_user_ids(content: str) -> set[str]:
    from open_webui.utils.channels import extract_mentions

    return {m['id'] for m in extract_mentions(content or '') if m['id_type'] == 'U'}


def recipients(mode: str, author_id: str, mentioned: set[str], watching: set[str], is_answer: bool) -> set[str]:
    """Who gets a channel message in Telegram, by the admin's mode. `watching`: users whose bot has this channel
    chosen. Answers of Knight to Telegram questions are sent by the asking flow, not here (see asked_from_telegram).
    """
    if mode in ('off', 'knight'):
        return set()
    out = set() if is_answer else set(mentioned)
    if mode == 'all':
        out |= watching
    out.discard(author_id)
    return out


async def _watching(channel_id: str) -> set[str]:
    """Users whose own bot has this channel chosen right now."""
    from sqlalchemy import select

    from open_webui.internal.db import get_async_db_context
    from open_webui.telegram.models import TelegramAccount, TelegramSession

    async with get_async_db_context() as db:
        rows = (
            await db.execute(
                select(TelegramAccount.user_id)
                .join(TelegramSession, TelegramSession.telegram_user_id == TelegramAccount.telegram_user_id)
                .where(TelegramSession.mode == 'channel', TelegramSession.channel_id == channel_id)
            )
        ).all()
    return {row[0] for row in rows}


async def follow_answer(message_id: str, channel_id: str, minutes: int) -> Optional[object]:
    """The answer message once complete (or None when it was deleted / took too long)."""
    from open_webui.models.messages import Messages

    deadline = time.monotonic() + minutes * 60
    while time.monotonic() < deadline:
        message = await Messages.get_message_by_id(message_id, include_thread_replies=False)
        if not message or message.channel_id != channel_id:
            return None
        meta = message.meta or {}
        if meta.get('done') or meta.get('error') or (message.data or {}).get('error'):
            return message
        await asyncio.sleep(FOLLOW_EVERY)
    return None


def render(channel_name: str, author: str, content: str, is_answer: bool, files: list, limit: int = 0) -> list[str]:
    """The message as Telegram HTML pieces: '#channel · author' on top, Markdown of answers converted; an answer of
    the AI cut at `limit` characters (format.clip_answer)."""
    from open_webui.telegram import format as fmt
    from open_webui.utils.channels import replace_mentions

    header = f'<b>#{html.escape(channel_name or "")}</b> · {html.escape(author or "")}'
    text = replace_mentions(content or '')
    full = text
    if is_answer:
        text = fmt.clip_answer(text, limit)
    names = [f.get('name') or (f.get('file') or {}).get('filename') or '' for f in files or []]
    names = [n for n in names if n]
    if names:
        text += '\n' + '\n'.join(f'📎 {n}' for n in names)
    if is_answer:
        parts = fmt.messages(text, header)
        if fmt.clip_answer(full, limit) != full and parts:
            parts[-1] += f'\n\n<b><i>{html.escape(fmt.WEB_NOTE)}</i></b>'
        return parts
    return [f'{header}\n{html.escape(text, quote=False)}'[:4000]]


async def deliver(user_id: str, channel, message, author: str, is_answer: bool) -> bool:
    """Send one channel message to one user's Telegram through their own bot, mapped for replies."""
    from open_webui.telegram import api, ask
    from open_webui.telegram.access import active_user, can_ask
    from open_webui.telegram.bots import Bots
    from open_webui.telegram.models import Accounts, MessageMap
    from open_webui.telegram.settings import get_settings

    settings = await get_settings()
    bot, account, user = await Bots.get(user_id), await Accounts.by_user(user_id), await active_user(user_id)
    if not bot or not account or not user or not bot.token:
        return False
    if not await can_ask(user, settings) or not await ask.get_channel_for(user, channel.id, settings):
        return False  # chat from Telegram switched off, or the user can no longer use the channel
    thread_id = message.parent_id or message.id
    sent_any = False
    files = (message.data or {}).get('files') or []
    for piece in render(channel.name, author, message.content, is_answer, files, settings['telegram.answer_max_chars']):
        try:
            result = await api.send_message(bot.token, account.telegram_user_id, piece)
        except api.TelegramError as error:
            log.info('Telegram relay to %s failed: %s', user_id, error)
            return sent_any
        sent_any = True
        if isinstance(result, dict) and result.get('message_id'):
            await MessageMap.add(bot.bot_id, account.telegram_user_id, result['message_id'], 'channel', channel.id,
                                 message.id, thread_id)
    return sent_any


async def _relay(channel, message) -> None:
    from open_webui.models.users import Users
    from open_webui.telegram.settings import get_settings

    settings = await get_settings()
    mode = settings['telegram.relay']
    if mode in ('off', 'knight') or not settings['telegram.ask']:
        return
    meta = message.meta or {}
    is_answer = bool(meta.get('model_id'))
    if is_answer:
        done = await follow_answer(message.id, channel.id, settings['telegram.answer_minutes'])
        if not done or not (done.content or '').strip():
            return
        message = done
        author = meta.get('model_name') or meta.get('model_id') or 'AI'
    else:
        user = await Users.get_user_by_id(message.user_id)
        author = user.name if user else ''
    mentioned = set() if is_answer else mentioned_user_ids(message.content)
    watching = await _watching(channel.id) if mode == 'all' else set()
    targets = recipients(mode, message.user_id, mentioned, watching, is_answer)
    asked = _asked.get(message.id) if is_answer else None
    if asked:
        targets.discard(asked[0])  # the asking flow sends it to them
    for user_id in targets:
        try:
            await deliver(user_id, channel, message, author, is_answer)
        except Exception:
            log.exception('Telegram relay of message %s to %s failed', message.id, user_id)


def on_channel_message(channel, message) -> None:
    """Called for every new channel message (new_message_handler); returns at once, the relay runs aside."""
    if not channel or not message or channel.type == 'dm':
        return
    try:
        _spawn(_relay(channel, message))
    except RuntimeError:
        pass  # no running loop (scripts, tests)
