"""Auto-delete of the chat history with the users' bots, after the hours the administrator set for everybody
(telegram.delete_after_hours, default 24; 0 = never). The messages the bot sent are deleted from Telegram (the owner's
own messages stay: they are not logged for now, bot.DELETE_OWNER_MESSAGES), and the local records of them (chat log,
message map) are forgotten.

Telegram lets a bot delete a message only while it is younger than 48 hours, so the setting is at most 47 hours and
this runs every few minutes; a message that got older meanwhile (the app was stopped) cannot be deleted any more
and is only forgotten locally. Telegram's answers are not checked one by one: a message the user already deleted
is simply skipped. Bots without auto-delete only forget their records once Telegram no longer allows deleting.

One worker runs it at a time (a lease in report_lock, like the bots' reading loop).
"""

import asyncio
import logging
import random
import time

from open_webui.reports.models import Locks
from open_webui.telegram import api
from open_webui.telegram.bots import BotModel, Bots
from open_webui.telegram.models import ChatLog, MessageMap
from open_webui.telegram.settings import get_settings

log = logging.getLogger(__name__)

LOCK = 'telegram_cleanup'
LEASE_SECONDS = 600
CHECK_SECONDS = 300
DELETABLE_SECONDS = 47 * 3600  # Telegram's limit is 48 hours; one hour kept as margin
BATCH = 100  # deleteMessages takes at most 100 ids at once
HOUR_NS = 3600 * 10**9


def due(rows: list[tuple[int, int]], now_ns: int, delete_after_hours) -> tuple[list[int], list[int]]:
    """Of one chat's logged messages (id, logged at): those to delete from Telegram now, and those to forget.

    With auto-delete, a message is due once it is older than the administrator's setting; it is deleted while Telegram still
    allows it and forgotten either way. Without auto-delete, nothing is deleted and a record is forgotten only when
    Telegram would no longer allow deleting it anyway."""
    deletable_after = now_ns - DELETABLE_SECONDS * 10**9
    if not delete_after_hours:
        return [], [message_id for message_id, logged_at in rows if logged_at < deletable_after]
    due_before = now_ns - int(delete_after_hours) * HOUR_NS
    old = [(message_id, logged_at) for message_id, logged_at in rows if logged_at < due_before]
    return sorted({message_id for message_id, logged_at in old if logged_at >= deletable_after}), [m for m, _ in old]


async def _delete_chat(token: str, chat_id: str, message_ids: list[int]) -> int:
    """Delete messages of one chat in batches; returns how many batches Telegram refused (ignored)."""
    failed = 0
    for start in range(0, len(message_ids), BATCH):
        part = message_ids[start : start + BATCH]
        try:
            await api.call(token, 'deleteMessages', chat_id=chat_id, message_ids=part)
        except api.TelegramError as error:
            failed += 1
            log.debug('Telegram cleanup: chat %s, %s message(s) not deleted: %s', chat_id, len(part), error)
            if api.gone_chat(error) or error.code == 401:
                break  # the user blocked the bot / the token no longer works: nothing more can be deleted here
    return failed


async def clean_bot(bot: BotModel, now_ns: int, delete_after_hours: int) -> dict:
    deleted = forgotten = failed = 0
    token = bot.token if delete_after_hours else ''
    by_chat = await ChatLog.before(bot.bot_id, now_ns)
    for chat_id, rows in by_chat.items():
        to_delete, to_forget = due(rows, now_ns, delete_after_hours)
        if to_delete and token:
            failed += await _delete_chat(token, chat_id, to_delete)
            deleted += len(to_delete)
        await ChatLog.forget(bot.bot_id, chat_id, to_forget)
        forgotten += len(to_forget)
    return {'asked': deleted, 'forgotten': forgotten, 'refused_batches': failed}


async def run_cleanup() -> dict:
    now_ns = time.time_ns()
    total = {'bots': 0, 'asked': 0, 'forgotten': 0, 'refused_batches': 0}
    hours = (await get_settings())['telegram.delete_after_hours']
    for bot in await Bots.list():
        try:
            result = await clean_bot(bot, now_ns, hours)
        except Exception:
            log.exception('Telegram cleanup of bot %s failed', bot.bot_id)
            continue
        total['bots'] += 1
        for key, value in result.items():
            total[key] += value
    # Mappings of messages that were never logged as deletable (kept 30 days at most).
    total['mapped'] = await MessageMap.prune()
    return total


async def cleanup_loop() -> None:
    log.info('Telegram auto-delete started')
    while True:
        try:
            await asyncio.sleep(CHECK_SECONDS + random.uniform(0, 30))
            held = await Locks.acquire(LOCK, LEASE_SECONDS)
            if not held:
                continue  # another worker is running it
            lease_id, data = held['lease_id'], held['data'] or {}
            try:
                result = await run_cleanup()
                if result['asked'] or result['forgotten']:
                    log.info('Telegram auto-delete: %s', result)
                await Locks.save(LOCK, lease_id, {**data, 'last_run': int(time.time()), **result})
            finally:
                await Locks.release(LOCK, lease_id)
        except asyncio.CancelledError:
            raise
        except Exception:
            log.exception('Telegram auto-delete failed')
