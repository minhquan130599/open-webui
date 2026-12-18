"""Who writes the work of a channel message: the tracker, or the AI assistant that took it.

Every channel message is read by the tracker unless the assistant holds a live claim on it. A claim starts when the
assistant's reply to the message starts, and ends one of three ways:

- 'da_ghi'          the assistant's tool saved the work: the tracker never reads the message;
- 'cho_nguoi_dung'  the tool asked the sender first (which item, who, a preview to confirm): the tracker leaves the
                    message until expires_at; the sender's answer, saved by the assistant, turns it 'da_ghi'; with no
                    answer by then it goes back to the tracker;
- 'tra_lai'         the assistant wrote nothing (a question, a report it left to the tracker, a failed answer): the
                    tracker reads the message as any other.

While a claim is 'dang_xu_ly' (the reply is being written) the tracker waits for it (service.awaiting_ai). So one
message is written by one side, and none is left unread: a claim that is not 'da_ghi' always ends back with the
tracker. Code decides only by these states, never by what the words say.
"""

import logging
import time
from typing import Iterable, Optional

from sqlalchemy import select, update

from open_webui.internal.db import get_async_db_context
from open_webui.tracker.models import TrackerClaim

log = logging.getLogger(__name__)

WORKING, WAITING, SAVED, RETURNED = 'dang_xu_ly', 'cho_nguoi_dung', 'da_ghi', 'tra_lai'
WORDS = {WORKING: 'trợ lý AI đang xử lý', WAITING: 'chờ người gửi trả lời', SAVED: 'trợ lý AI đã ghi',
         RETURNED: 'trả lại cho tracker'}
WAIT_HOURS = 24
WORKING_MAX_NS = 30 * 60 * 1_000_000_000  # a reply never marked done (the model failed): the claim lapses


def _wait_ns() -> int:
    from open_webui.tracker import config

    return int(getattr(config, 'TRACKER_AI_WAIT_HOURS', WAIT_HOURS)) * 3600 * 1_000_000_000


def skips(claim: Optional[TrackerClaim], now: int) -> bool:
    """The tracker leaves this message: the assistant saved its work, or is waiting for the sender in time."""
    if claim is None:
        return False
    if claim.status == SAVED:
        return True
    return claim.status == WAITING and (claim.expires_at or 0) > now


async def _upsert(db, channel_id: str, message_id: str, status: str, now: int, **values) -> None:
    row = await db.get(TrackerClaim, message_id)
    if row is None:
        db.add(TrackerClaim(message_id=message_id, channel_id=channel_id, status=status, created_at=now, updated_at=now,
                            **values))
        return
    if row.status == SAVED and status != SAVED:
        return  # saved stays saved: a later turn that asks again or writes nothing does not undo it
    row.status, row.updated_at = status, now
    for key, value in values.items():
        setattr(row, key, value)


async def start(channel_id: str, message_id: str, reply_id: str) -> None:
    """The assistant's reply to this message started: it holds the message while it answers."""
    now = time.time_ns()
    try:
        async with get_async_db_context() as db:
            await _upsert(db, channel_id, message_id, WORKING, now, reply_id=reply_id, expires_at=now + WORKING_MAX_NS)
            await db.commit()
    except Exception:
        log.exception('Tracker: could not record that the assistant took message %s', message_id)


async def mark(channel_id: str, message_ids: Iterable[str], status: str, note: str = '') -> None:
    """What the assistant's tool did with these messages: SAVED, or WAITING for the sender (until the wait ends)."""
    now = time.time_ns()
    expires = now + _wait_ns() if status == WAITING else None
    try:
        async with get_async_db_context() as db:
            for message_id in dict.fromkeys(m for m in message_ids if m):
                await _upsert(db, channel_id, message_id, status, now, note=note[:300] or None, expires_at=expires)
            await db.commit()
    except Exception:
        log.exception('Tracker: could not record the claim of %s', list(message_ids))


async def reply_done(reply_id: str) -> None:
    """The assistant's reply finished: a claim it neither saved nor left waiting goes back to the tracker."""
    if not reply_id:
        return
    try:
        async with get_async_db_context() as db:
            await db.execute(
                update(TrackerClaim)
                .where(TrackerClaim.reply_id == reply_id, TrackerClaim.status == WORKING)
                .values(status=RETURNED, updated_at=time.time_ns(), expires_at=None)
            )
            await db.commit()
    except Exception:
        log.exception('Tracker: could not close the claim of reply %s', reply_id)


async def of(channel_id: str, message_ids: Iterable[str]) -> dict[str, TrackerClaim]:
    ids = list(dict.fromkeys(i for i in message_ids if i))
    if not ids:
        return {}
    async with get_async_db_context() as db:
        rows = (await db.execute(
            select(TrackerClaim).where(TrackerClaim.channel_id == channel_id, TrackerClaim.message_id.in_(ids))
        )).scalars().all()
    return {r.message_id: r for r in rows}


async def lapsed(channel_id: str, now: int, limit: int = 50) -> list[str]:
    """Messages whose wait for the sender ended with no answer saved: the tracker reads them now, so their work is
    not lost. (A reply that never finished needs nothing here: the tracker stops waiting for it and reads the message
    in order, service.awaiting_ai, and that closes its claim, read_by_tracker.)"""
    async with get_async_db_context() as db:
        rows = (await db.execute(
            select(TrackerClaim.message_id)
            .where(TrackerClaim.channel_id == channel_id, TrackerClaim.status == WAITING,
                   TrackerClaim.expires_at.is_not(None), TrackerClaim.expires_at <= now)
            .order_by(TrackerClaim.created_at)
            .limit(limit)
        )).all()
    return [r[0] for r in rows]


async def channels_lapsed(now: int) -> list[str]:
    """Channels with a claim whose time ran out: they are run once more so the tracker reads those messages."""
    async with get_async_db_context() as db:
        rows = (await db.execute(
            select(TrackerClaim.channel_id)
            .where(TrackerClaim.status == WAITING, TrackerClaim.expires_at.is_not(None),
                   TrackerClaim.expires_at <= now)
            .distinct()
        )).all()
    return [r[0] for r in rows]


async def read_by_tracker(message_ids: Iterable[str]) -> None:
    """The tracker read these messages: a claim still open on them (a reply that never finished, a wait that ran out)
    is closed, so they are never read a second time."""
    ids = [i for i in message_ids if i]
    if not ids:
        return
    async with get_async_db_context() as db:
        await db.execute(
            update(TrackerClaim)
            .where(TrackerClaim.message_id.in_(ids), TrackerClaim.status.in_([WORKING, WAITING]))
            .values(status=RETURNED, note='tracker đã đọc', expires_at=None, updated_at=time.time_ns())
        )
        await db.commit()
