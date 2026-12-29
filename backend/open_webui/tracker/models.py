"""Tracker tables and queries.

`tracker_state` doubles as the work queue: posting a message bumps `pending_count`/`dirty_at`, and
workers claim dirty rows with a lease (FOR UPDATE SKIP LOCKED on PostgreSQL), so any number of
processes can run the loop without double-processing a channel.
"""

import logging
import time
import uuid
from typing import Optional

from pydantic import BaseModel, ConfigDict
from sqlalchemy import JSON, BigInteger, Boolean, Column, Index, Integer, Text, and_, case, delete, func, or_, select, update
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from open_webui.internal.db import Base, get_async_db_context
from open_webui.models.channels import Channel
from open_webui.models.messages import Message
from open_webui.tracker.schema import (
    MAX_DETAILS,
    PENDING_ONLY,
    SCHEMA_VERSION,
    WorkItem,
    drop_marked_files,
    ensure_item_ids,
    load_state,
    merge_pending,
    reconcile,
)


def _archive_entry(item: WorkItem, kind: str, now: int, user_id: str) -> dict:
    """An item as the archive keeps it. 'dong' closes it as done: an unfinished item is marked completed (progress 100,
    completed today) so reports count it as done, and reopening restores the status it had; 'huy' keeps it as it stands."""
    entry = {**item.model_dump(), 'archive_kind': kind, 'archived_at': now, 'archived_by': user_id}
    if kind == 'dong' and item.trang_thai != 'hoan_thanh':
        entry['closed_from'] = {'trang_thai': item.trang_thai, 'tien_do': item.tien_do, 'hoan_thanh_luc': item.hoan_thanh_luc}
        entry.update(trang_thai='hoan_thanh', tien_do=100, hoan_thanh_luc=_today(), cap_nhat_luc=_today())
    return entry


def _today() -> str:
    from open_webui.tracker.config import TRACKER_TIMEZONE
    from open_webui.tracker.prompts import format_time, get_tz

    return format_time(time.time_ns(), get_tz(TRACKER_TIMEZONE))[:10]


log = logging.getLogger(__name__)


class TrackerState(Base):
    __tablename__ = 'tracker_state'

    channel_id = Column(Text, primary_key=True)
    state = Column(JSON, nullable=True)
    schema_version = Column(Integer, nullable=False, default=1)
    version = Column(Integer, nullable=False, default=0)

    # created_at (ns) of the last message folded into the state, and the latest edit seen.
    watermark = Column(BigInteger, nullable=False, default=0)
    edit_watermark = Column(BigInteger, nullable=False, default=0)
    # Already-processed messages deleted since the last run: [{id, user_name, content, created_at}].
    pending_deletions = Column(JSON, nullable=True)
    # Work items closed or cancelled by the channel owner/admin, kept out of the LLM's view:
    # [{...work item, archive_kind: 'dong'|'huy', archived_at: ns, archived_by: user_id}].
    archive = Column(JSON, nullable=True)
    # Files marked as reference material (their items are dropped) and files waiting to be read again:
    # {'skip': {file_id: {msg, ten, boi, boi_ten, tu, luc}}, 'reread': {file_id: message_id}}.
    file_marks = Column(JSON, nullable=True)
    # A rebuild under way (files_admin.rebuild_channel): the summary being read again from the first message, kept
    # here while `state` stays the one users, reminders and reports see; swapped in when every message is read.
    # {'state': dict | None, 'watermark': ns, 'edit_watermark': ns, 'started_at': ns, 'total': messages at start}.
    rebuild = Column(JSON(none_as_null=True), nullable=True)

    dirty_at = Column(BigInteger, nullable=True)
    last_activity_at = Column(BigInteger, nullable=True)
    pending_count = Column(Integer, nullable=False, default=0)
    force = Column(Boolean, nullable=False, default=False)

    lease_id = Column(Text, nullable=True)
    lease_until = Column(BigInteger, nullable=True)
    fail_count = Column(Integer, nullable=False, default=0)
    next_attempt_at = Column(BigInteger, nullable=True)
    last_error = Column(Text, nullable=True)

    processed_at = Column(BigInteger, nullable=True)
    created_at = Column(BigInteger, nullable=False)
    updated_at = Column(BigInteger, nullable=False)

    __table_args__ = (
        Index('ix_tracker_state_dirty', 'dirty_at'),
        Index('ix_tracker_state_lease', 'lease_until'),
    )


class TrackerItem(Base):
    """One processed unit with its summary.

    source_type is message_batch (per state update), file or image. File and image rows are a cache keyed by
    content hash (id = "file:<hash>" / "image:<hash>"), so the same attachment is summarized once.
    """

    __tablename__ = 'tracker_item'

    id = Column(Text, primary_key=True)
    channel_id = Column(Text, nullable=False)
    source_type = Column(Text, nullable=False)
    source_ids = Column(JSON, nullable=False)
    period_start = Column(BigInteger, nullable=False)
    period_end = Column(BigInteger, nullable=False)
    summary = Column(Text, nullable=True)
    data = Column(JSON, nullable=True)
    created_at = Column(BigInteger, nullable=False)

    __table_args__ = (Index('ix_tracker_item_channel_period', 'channel_id', 'period_end'),)


class TrackerClaim(Base):
    """A channel message the AI assistant took: who writes its work and how it ended (tracker.claims)."""

    __tablename__ = 'tracker_claim'

    message_id = Column(Text, primary_key=True)
    channel_id = Column(Text, nullable=False)
    status = Column(Text, nullable=False)
    reply_id = Column(Text, nullable=True)
    note = Column(Text, nullable=True)
    expires_at = Column(BigInteger, nullable=True)
    created_at = Column(BigInteger, nullable=False)
    updated_at = Column(BigInteger, nullable=False)

    __table_args__ = (
        Index('ix_tracker_claim_channel', 'channel_id', 'status'),
        Index('ix_tracker_claim_reply', 'reply_id'),
    )


class TrackerStateModel(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    channel_id: str
    state: Optional[dict] = None
    schema_version: int = 1
    version: int = 0
    watermark: int = 0
    edit_watermark: int = 0
    pending_deletions: Optional[list[dict]] = None
    archive: Optional[list[dict]] = None
    file_marks: Optional[dict] = None
    rebuild: Optional[dict] = None
    dirty_at: Optional[int] = None
    pending_count: int = 0
    force: bool = False
    lease_until: Optional[int] = None
    fail_count: int = 0
    next_attempt_at: Optional[int] = None
    last_error: Optional[str] = None
    processed_at: Optional[int] = None
    updated_at: int


class TrackerItemModel(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: str
    channel_id: str
    source_type: str
    source_ids: list[str]
    period_start: int
    period_end: int
    summary: Optional[str] = None
    data: Optional[dict] = None
    created_at: int


def _new_state_row(channel_id: str, now: int, **values) -> TrackerState:
    defaults = {
        'schema_version': 1,
        'version': 0,
        'watermark': 0,
        'edit_watermark': 0,
        'pending_count': 0,
        'force': False,
        'fail_count': 0,
        'created_at': now,
        'updated_at': now,
    }
    return TrackerState(channel_id=channel_id, **{**defaults, **values})


class TrackerTable:
    async def mark_dirty(self, channel_id: str, force: bool = False, db: Optional[AsyncSession] = None) -> None:
        """Record channel activity. Cheap enough to call on every message."""
        now = time.time_ns()
        values = {
            'pending_count': TrackerState.pending_count + 1,
            'last_activity_at': now,
            'dirty_at': func.coalesce(TrackerState.dirty_at, now),
            'updated_at': now,
        }
        if force:
            values['force'] = True

        async with get_async_db_context(db) as db:
            result = await db.execute(
                update(TrackerState).where(TrackerState.channel_id == channel_id).values(**values)
            )
            if result.rowcount == 0:
                db.add(
                    _new_state_row(channel_id, now, pending_count=1, last_activity_at=now, dirty_at=now, force=force)
                )
                try:
                    await db.commit()
                    return
                except IntegrityError:
                    # Another request created the row first; apply the increment to it.
                    await db.rollback()
                    await db.execute(update(TrackerState).where(TrackerState.channel_id == channel_id).values(**values))
            await db.commit()

    async def mark_changed(self, channel_id: str, db: Optional[AsyncSession] = None) -> None:
        """A change made outside the channel's messages (the assistant added an item): the channel is run like after a
        message, once it has been quiet for TRACKER_IDLE_SECONDS, never at once."""
        now = time.time_ns()
        async with get_async_db_context(db) as db:
            await db.execute(
                update(TrackerState)
                .where(TrackerState.channel_id == channel_id)
                .values(last_activity_at=now, dirty_at=func.coalesce(TrackerState.dirty_at, now), updated_at=now)
            )
            await db.commit()

    async def request_refresh(self, channel_id: str, db: Optional[AsyncSession] = None) -> None:
        """Process the channel on the next poll (used when someone asks). With nothing pending the run only checks
        that the items' messages still exist (no model call)."""
        async with get_async_db_context(db) as db:
            await db.execute(
                update(TrackerState)
                .where(TrackerState.channel_id == channel_id)
                .values(force=True, next_attempt_at=None, dirty_at=func.coalesce(TrackerState.dirty_at, time.time_ns()))
            )
            await db.commit()

    async def claim_due(
        self,
        now: int,
        batch_size: int,
        idle_ns: int,
        lease_ns: int,
        max_active: int,
        db: Optional[AsyncSession] = None,
        max_rebuilds: int = 1,
    ) -> list[tuple[str, str]]:
        """Lease up to (max_active - active leases) due channels. Returns (channel_id, lease_id) pairs.
        max_rebuilds: rebuilds that may run at once, kept below max_active so new messages always have a slot."""
        async with get_async_db_context(db) as db:
            active = (
                await db.execute(select(func.count()).select_from(TrackerState).where(TrackerState.lease_until > now))
            ).scalar() or 0
            limit = max_active - active
            if limit <= 0:
                return []
            # A rebuild reads a whole channel again (hundreds of model calls): at most max_rebuilds run at a time,
            # always leaving a slot for new messages, and the channels with new messages go first, so day-to-day
            # updates do not wait behind them.
            rebuild_slots = max(1, min(max_rebuilds, max_active - 1))
            rebuilding = (
                await db.execute(
                    select(func.count())
                    .select_from(TrackerState)
                    .where(TrackerState.lease_until > now, TrackerState.rebuild.is_not(None))
                )
            ).scalar() or 0

            conditions = [
                TrackerState.dirty_at.is_not(None),
                or_(TrackerState.lease_until.is_(None), TrackerState.lease_until <= now),
                or_(TrackerState.next_attempt_at.is_(None), TrackerState.next_attempt_at <= now),
                or_(
                    TrackerState.force == True,  # noqa: E712
                    TrackerState.pending_count >= batch_size,
                    TrackerState.last_activity_at <= now - idle_ns,
                ),
            ]
            if rebuilding >= rebuild_slots:
                conditions.append(TrackerState.rebuild.is_(None))
            stmt = (
                select(TrackerState)
                .where(*conditions)
                .order_by(TrackerState.rebuild.is_not(None), TrackerState.force.desc(), TrackerState.dirty_at)
                .limit(limit)
            )
            if db.bind.dialect.name == 'postgresql':
                stmt = stmt.with_for_update(skip_locked=True)

            rows = (await db.execute(stmt)).scalars().all()
            claimed = []
            for row in rows:
                if row.rebuild is not None:
                    if rebuilding >= rebuild_slots:
                        continue
                    rebuilding += 1
                row.lease_id = str(uuid.uuid4())
                row.lease_until = now + lease_ns
                claimed.append((row.channel_id, row.lease_id))
            await db.commit()
            return claimed

    async def get_state(self, channel_id: str, db: Optional[AsyncSession] = None) -> Optional[TrackerStateModel]:
        async with get_async_db_context(db) as db:
            row = await db.get(TrackerState, channel_id)
            return TrackerStateModel.model_validate(row) if row else None

    async def get_states(self, channel_ids: list[str], db: Optional[AsyncSession] = None) -> list[TrackerStateModel]:
        if not channel_ids:
            return []
        async with get_async_db_context(db) as db:
            rows = (await db.execute(select(TrackerState).where(TrackerState.channel_id.in_(channel_ids)))).scalars()
            return [TrackerStateModel.model_validate(row) for row in rows]

    async def get_new_messages(
        self, channel_id: str, watermark: int, limit: int, db: Optional[AsyncSession] = None
    ) -> list[Message]:
        async with get_async_db_context(db) as db:
            result = await db.execute(
                select(Message)
                .where(Message.channel_id == channel_id, Message.created_at > watermark)
                .order_by(Message.created_at)
                .limit(limit)
            )
            return list(result.scalars().all())

    async def missing_message_ids(self, channel_id: str, ids: set[str], db: Optional[AsyncSession] = None) -> set[str]:
        """Of the given message ids, those no longer in the channel (deleted, or a reply deleted with its thread)."""
        if not ids:
            return set()
        async with get_async_db_context(db) as db:
            found = set(
                (
                    await db.execute(select(Message.id).where(Message.channel_id == channel_id, Message.id.in_(list(ids))))
                ).scalars()
            )
        return set(ids) - found

    async def get_messages_by_ids(self, channel_id: str, ids: set[str], db: Optional[AsyncSession] = None) -> list[Message]:
        if not ids:
            return []
        async with get_async_db_context(db) as db:
            result = await db.execute(
                select(Message).where(Message.channel_id == channel_id, Message.id.in_(list(ids)))
            )
            return list(result.scalars().all())

    async def get_same_messages(
        self, channel_id: str, user_id: str, content: str, db: Optional[AsyncSession] = None
    ) -> list[Message]:
        """The messages of this person in the channel with exactly these words."""
        async with get_async_db_context(db) as db:
            return list((await db.execute(select(Message).where(
                Message.channel_id == channel_id, Message.user_id == user_id, Message.content == content))).scalars().all())

    async def get_authors(self, channel_id: str, ids: set[str], db: Optional[AsyncSession] = None) -> dict[str, str]:
        """Who sent each of these messages ({message id: user id})."""
        if not ids:
            return {}
        async with get_async_db_context(db) as db:
            rows = (await db.execute(
                select(Message.id, Message.user_id).where(Message.channel_id == channel_id, Message.id.in_(list(ids)))
            )).all()
        return {r.id: r.user_id for r in rows if r.user_id}

    async def get_messages_near(
        self, channel_id: str, message_id: str, created_at: int, parent_id: Optional[str], before: int, after: int,
        db: Optional[AsyncSession] = None,
    ) -> tuple[list[Message], list[Message]]:
        """The conversation around one message: the messages just before it, and those just after it plus its thread
        (the replies to it, the message it replies to), oldest first."""
        async with get_async_db_context(db) as db:
            older = (await db.execute(
                select(Message).where(Message.channel_id == channel_id, Message.created_at < created_at,
                                      Message.id != message_id)
                .order_by(Message.created_at.desc()).limit(before)
            )).scalars().all()
            newer = (await db.execute(
                select(Message).where(Message.channel_id == channel_id, Message.created_at > created_at,
                                      Message.id != message_id)
                .order_by(Message.created_at).limit(after)
            )).scalars().all()
            replies = (await db.execute(
                select(Message).where(Message.channel_id == channel_id, Message.parent_id == message_id)
                .order_by(Message.created_at).limit(after)
            )).scalars().all()
            parent = (await db.execute(
                select(Message).where(Message.channel_id == channel_id, Message.id == parent_id)
            )).scalars().all() if parent_id else []
        seen = {m.id for m in older}
        before_list = list(reversed(older)) + [m for m in parent if m.id not in seen]
        before_list.sort(key=lambda m: m.created_at)
        seen = {m.id for m in before_list}
        after_list = []
        for m in [*newer, *replies]:
            if m.id not in seen:
                seen.add(m.id)
                after_list.append(m)
        after_list.sort(key=lambda m: m.created_at)
        return before_list, after_list

    async def get_file_messages(self, channel_id: str, limit: int, db: Optional[AsyncSession] = None) -> list[Message]:
        """The channel's newest messages, for looking up files by name."""
        async with get_async_db_context(db) as db:
            result = await db.execute(
                select(Message).where(Message.channel_id == channel_id).order_by(Message.created_at.desc()).limit(limit)
            )
            return list(result.scalars().all())

    async def set_file_mark(
        self, channel_id: str, file_id: str, mark: Optional[dict], message_id: str, db: Optional[AsyncSession] = None
    ) -> bool:
        """Mark a file as reference material (mark given), or unmark it so it is read again (mark None)."""
        async with get_async_db_context(db) as db:
            row = await self._locked_row(db, channel_id)
            if not row:
                return False
            marks = row.file_marks or {}
            skip = dict(marks.get('skip') or {})
            reread = dict(marks.get('reread') or {})
            if mark:
                skip[file_id] = mark
                reread.pop(file_id, None)
            elif file_id in skip:
                skip.pop(file_id)
                reread[file_id] = message_id
            else:
                return False
            row.file_marks = {'skip': skip, 'reread': reread}
            row.updated_at = time.time_ns()
            await db.commit()
            return True

    async def get_edited_messages(
        self, channel_id: str, watermark: int, edit_watermark: int, limit: int, until: Optional[int] = None,
        db: Optional[AsyncSession] = None,
    ) -> list[Message]:
        """Already-processed messages edited after the last run (until: up to then)."""
        async with get_async_db_context(db) as db:
            result = await db.execute(
                select(Message)
                .where(
                    Message.channel_id == channel_id,
                    Message.created_at <= watermark,
                    Message.updated_at > edit_watermark,
                    Message.updated_at > Message.created_at,
                    *([Message.updated_at <= until] if until is not None else []),
                )
                .order_by(Message.updated_at)
                .limit(limit)
            )
            return list(result.scalars().all())

    async def get_ai_replies(
        self, channel_id: str, message_ids: set[str], db: Optional[AsyncSession] = None
    ) -> dict[str, list[tuple[bool, int]]]:
        """For each of message_ids an AI model answers (its reply's meta.asked_by): (done, last update ns) per reply."""
        if not message_ids:
            return {}
        async with get_async_db_context(db) as db:
            asked_by = Message.meta['asked_by'].as_string()
            result = await db.execute(
                select(asked_by, Message.meta, Message.updated_at, Message.created_at).where(
                    Message.channel_id == channel_id, asked_by.in_(list(message_ids))
                )
            )
            replies: dict[str, list[tuple[bool, int]]] = {}
            for asked, meta, updated_at, created_at in result.all():
                if asked:
                    replies.setdefault(asked, []).append(
                        (bool((meta or {}).get('done')), int(updated_at or created_at or 0))
                    )
            return replies

    async def get_tail_messages(
        self, channel_id: str, watermark: int, limit: int, db: Optional[AsyncSession] = None
    ) -> list[Message]:
        """The newest unprocessed messages, oldest first."""
        async with get_async_db_context(db) as db:
            result = await db.execute(
                select(Message)
                .where(Message.channel_id == channel_id, Message.created_at > watermark)
                .order_by(Message.created_at.desc())
                .limit(limit)
            )
            return list(reversed(result.scalars().all()))

    async def get_author_ids(self, channel_id: str, db: Optional[AsyncSession] = None) -> list[str]:
        """Users who have posted in the channel (candidates when resolving work item owners)."""
        async with get_async_db_context(db) as db:
            result = await db.execute(
                select(Message.user_id).where(Message.channel_id == channel_id, Message.user_id.is_not(None)).distinct()
            )
            return [row[0] for row in result.all()]

    async def complete(
        self,
        channel_id: str,
        lease_id: str,
        *,
        state: Optional[dict],
        watermark: int,
        edit_watermark: int,
        item: Optional[dict] = None,
        deletions_done: int = 0,
        retry_after_ns: int = 0,
        merged_away: Optional[set[str]] = None,
        reread_done: Optional[set[str]] = None,
        pending: Optional[list[dict]] = None,
        reopened: Optional[set[str]] = None,
        promoted: Optional[set[str]] = None,
        loaded_at: Optional[int] = None,
        edits_found: Optional[dict[str, str]] = None,
        merges: Optional[dict[str, str]] = None,
        codes_found: Optional[dict[str, str]] = None,
        db: Optional[AsyncSession] = None,
    ) -> bool:
        """Store a processed batch if the lease is still ours, and requeue if messages remain.

        loaded_at: when the run read the state (ns); edits made by hand since then are applied again to its result
        (tracker.edits), and every edit once more when a rebuild is swapped in.

        retry_after_ns > 0 means the remaining messages are waiting on something (file extraction), so the
        channel is retried after that delay instead of immediately. reread_done: files read again in this run.
        pending: entries added to the waiting list (schema.PendingItem); promoted: waiting entries a message of this
        run made open items (they leave the waiting list). merges ({item merged away: item kept}) and codes_found
        ({code row: item} the model found after a rebuild): for the work codes (tracker.codes).
        """
        from open_webui.tracker import codes

        now = time.time_ns()
        async with get_async_db_context(db) as db:
            stmt = select(TrackerState).where(TrackerState.channel_id == channel_id)
            if db.bind.dialect.name == 'postgresql':
                stmt = stmt.with_for_update()
            row = (await db.execute(stmt)).scalar_one_or_none()
            if not row or row.lease_id != lease_id:
                await db.rollback()
                log.warning('Tracker lease lost for channel %s; dropping result', channel_id)
                return False

            look_again = False  # a rebuild swapped in: run once more when the channel is quiet (no force)
            # Counted under the row lock, so a concurrent mark_dirty either waits for us or is counted here.
            remaining = (
                await db.execute(
                    select(func.count())
                    .select_from(Message)
                    .where(Message.channel_id == channel_id, Message.created_at > watermark)
                )
            ).scalar() or 0

            if reopened and state is not None:
                # Closed items a message reopened ("chưa xong, làm tiếp"): out of the archive, so they stay open.
                kept = [e for e in row.archive or [] if e.get('id') not in reopened]
                if len(kept) != len(row.archive or []):
                    row.archive = kept or None
            if row.rebuild is not None:
                self._store_rebuild(row, state, watermark, edit_watermark, remaining, pending, now, channel_id, promoted)
                if row.rebuild is None:
                    # Swapped in: the summary was read again from the first message; every edit made by hand or by
                    # the assistant is applied again (a message sent after an edit still wins, tracker.edits), also
                    # when the messages gave nothing (all of it came through the assistant: it was lost).
                    from open_webui.tracker import edits

                    row.state = await edits.replay(channel_id, row.state, row.archive, found=edits_found)
                    if row.state:
                        # Same work the tracker and the assistant both wrote was merged by the look over the list;
                        # a merge is not an edit, so the rebuild brought both back: the next run looks again.
                        row.state = {**row.state, 'ra_trung_den': 0, 'ra_trung_luc': None}
                        look_again = True
                    row.state = await codes.sync(db, channel_id, row.state, row.archive, found=codes_found, rebuilt=True)
                elif (row.rebuild or {}).get('state'):
                    # The part read so far shows the codes of the work it already found, so a later message naming
                    # one ("CV-012 xong") finds it.
                    row.rebuild = {**row.rebuild, 'state': await codes.label(db, channel_id, row.rebuild['state'],
                                                                             row.archive)}
            elif state is not None:
                # Closes/reopens by the channel owner may have happened while the LLM was running.
                merged = reconcile(state, row.state, row.archive, merged_away or set())
                # The waiting list as stored now (confirmed / deleted meanwhile) plus this run's.
                merged['cho_xac_nhan'] = merge_pending(row.state, merged, row.archive, pending or [], promoted)
                # A file marked while the LLM was running: its items are in this run's result, keep them out.
                skip = (row.file_marks or {}).get('skip')
                if skip:
                    marked = load_state(merged)
                    drop_marked_files(marked, skip)
                    merged = {**merged, **marked.model_dump()}
                if loaded_at:
                    # Edits made by hand while the run was reading (its result was computed without them).
                    from open_webui.tracker import edits

                    merged = await edits.replay(channel_id, merged, row.archive, since=loaded_at)
                row.state = await codes.sync(db, channel_id, merged, row.archive, merges=merges)
                row.version = (row.version or 0) + 1
                row.processed_at = now
            if row.rebuild is None:  # (a rebuild keeps its own watermark until it is swapped in)
                row.watermark = watermark
                row.edit_watermark = max(row.edit_watermark or 0, edit_watermark)
            if deletions_done and row.rebuild is None:
                row.pending_deletions = (row.pending_deletions or [])[deletions_done:] or None
            if reread_done and row.file_marks:
                marks = row.file_marks
                reread = {k: v for k, v in (marks.get('reread') or {}).items() if k not in reread_done}
                row.file_marks = {**marks, 'reread': reread}
            # Deletions recorded during a rebuild are not read by it (the deleted messages are simply not read again).
            if row.rebuild is None:
                remaining += len(row.pending_deletions or [])
            remaining += len((row.file_marks or {}).get('reread') or {})
            row.pending_count = remaining
            row.dirty_at = now if remaining or look_again else None
            if look_again:
                row.last_activity_at = now
            # Keep catching up without waiting for the idle timer, unless we are waiting on files.
            row.force = bool(remaining) and not retry_after_ns
            row.lease_id = None
            row.lease_until = None
            row.fail_count = 0
            row.next_attempt_at = now + retry_after_ns if retry_after_ns and remaining else None
            row.last_error = None
            row.updated_at = now

            if item:
                db.add(TrackerItem(id=str(uuid.uuid4()), channel_id=channel_id, created_at=now, **item))
            await db.commit()
            return True

    @staticmethod
    def _store_rebuild(
        row: TrackerState,
        state: Optional[dict],
        watermark: int,
        edit_watermark: int,
        remaining: int,
        pending: Optional[list[dict]],
        now: int,
        channel_id: str,
        promoted: Optional[set[str]] = None,
    ) -> None:
        """A rebuild run's result goes to row.rebuild; once no message is left after its watermark, it replaces the
        state in use in one step (users, reminders and reports never see a half-read channel)."""
        shadow = dict(row.rebuild or {})
        if state is not None:
            # Items closed or cancelled meanwhile stay closed; the waiting list is the rebuild's own.
            archived_ids = {e.get('id') for e in row.archive or [] if e.get('id')}
            fresh = {**state, 'hang_muc': [i for i in state.get('hang_muc') or [] if i.get('id') not in archived_ids]}
            fresh['cho_xac_nhan'] = merge_pending(shadow.get('state'), fresh, row.archive, pending or [], promoted)
            shadow['state'] = fresh
        shadow['watermark'] = watermark
        shadow['edit_watermark'] = max(shadow.get('edit_watermark') or 0, edit_watermark)
        if remaining:
            row.rebuild = shadow
            return
        final = shadow.get('state')
        skip = (row.file_marks or {}).get('skip')
        if final and skip:
            marked = load_state(final)
            drop_marked_files(marked, skip)
            final = {**final, **marked.model_dump()}
        row.state = final
        row.version = (row.version or 0) + 1
        row.processed_at = now
        row.watermark = watermark
        row.edit_watermark = shadow['edit_watermark']
        # Deleted messages were simply not read again.
        row.pending_deletions = None
        row.rebuild = None
        log.info('Tracker: rebuild of channel %s complete, swapped in', channel_id)

    async def _locked_row(self, db: AsyncSession, channel_id: str) -> Optional[TrackerState]:
        stmt = select(TrackerState).where(TrackerState.channel_id == channel_id)
        if db.bind.dialect.name == 'postgresql':
            stmt = stmt.with_for_update()
        return (await db.execute(stmt)).scalar_one_or_none()

    @staticmethod
    def _save_state(row: TrackerState, state, now: int) -> None:
        row.state = {**state.model_dump(), 'schema_version': SCHEMA_VERSION}
        row.version = (row.version or 0) + 1
        row.updated_at = now

    async def _sync_codes(self, db: AsyncSession, row: TrackerState) -> None:
        """Codes for the items just added to the state (tracker.codes), in the same transaction."""
        from open_webui.tracker import codes

        row.state = await codes.sync(db, row.channel_id, row.state, row.archive)

    async def sync_codes(self, channel_id: str, db: Optional[AsyncSession] = None) -> None:
        async with get_async_db_context(db) as db:
            row = await self._locked_row(db, channel_id)
            if row and row.state:
                await self._sync_codes(db, row)
                await db.commit()

    async def edit_state(
        self, channel_id: str, change, db: Optional[AsyncSession] = None, create: bool = False
    ) -> bool:
        """Apply change(state) -> bool to the stored state under the row lock; saved when it returns True.
        create: a channel the tracker has not summed up yet (new, nothing read) starts from an empty state, so an item
        added by hand is kept (the assistant adding the first item of a new channel failed: "123", 18/12/2026); the
        tracker's first run then reads the messages on top of it."""
        now = time.time_ns()
        async with get_async_db_context(db) as db:
            row = await self._locked_row(db, channel_id)
            if not create and (not row or not row.state):
                return False
            if row is None:
                row = _new_state_row(channel_id, now)
                db.add(row)
            state = load_state(row.state)
            ensure_item_ids(state)
            if not change(state):
                return False
            self._save_state(row, state, now)
            await self._sync_codes(db, row)
            await db.commit()
            return True

    async def delete_channel(self, channel_id: str, db: Optional[AsyncSession] = None) -> None:
        """Forget a deleted channel: its state and update history. The work codes and the minutes people recorded
        (tracker.codes, tracker.timesheet) are kept: they are the record of time spent. File readings are a cache shared by content
        (another channel may hold the same file) and stay."""
        async with get_async_db_context(db) as db:
            await db.execute(
                delete(TrackerItem).where(TrackerItem.channel_id == channel_id, TrackerItem.source_type == 'message_batch')
            )
            await db.execute(delete(TrackerState).where(TrackerState.channel_id == channel_id))
            await db.commit()

    async def ensure_item_ids(self, channel_id: str, db: Optional[AsyncSession] = None) -> None:
        """Give items stored before ids existed an id, so they can be closed or cancelled."""
        async with get_async_db_context(db) as db:
            row = await self._locked_row(db, channel_id)
            if not row or not row.state:
                return
            state = load_state(row.state)
            if ensure_item_ids(state):
                self._save_state(row, state, time.time_ns())
                await db.commit()

    async def archive_items(
        self, channel_id: str, item_ids: list[str], kind: str, user_id: str, db: Optional[AsyncSession] = None
    ) -> int:
        """Move open items to the archive. Returns how many moved.

        'dong' closes an item as done: an unfinished item is marked completed (progress 100, completed today) so
        reports count it as done; 'huy' cancels it as it stands. Reopen restores the status it had before.
        """
        now = time.time_ns()
        wanted = set(item_ids)
        async with get_async_db_context(db) as db:
            row = await self._locked_row(db, channel_id)
            if not row or not row.state:
                return 0
            state = load_state(row.state)
            ensure_item_ids(state)
            moved = [item for item in state.hang_muc if item.id in wanted]
            if not moved:
                return 0
            state.hang_muc = [item for item in state.hang_muc if item.id not in wanted]
            archived = [_archive_entry(item, kind, now, user_id) for item in moved]
            row.archive = [*(row.archive or []), *archived]
            self._save_state(row, state, now)
            await db.commit()
            return len(moved)

    async def cancel_pending(self, channel_id: str, item_id: str, user_id: str, db: Optional[AsyncSession] = None) -> bool:
        """Confirm a message's request to cancel a waiting item: it goes to the archive as cancelled, as cancelling by
        hand does (reports list it as cancelled, it can be reopened), with the grounds the message gave."""
        now = time.time_ns()
        async with get_async_db_context(db) as db:
            row = await self._locked_row(db, channel_id)
            if not row or not row.state:
                return False
            state = load_state(row.state)
            entry = next((p for p in state.cho_xac_nhan if p.id == item_id), None)
            if entry is None:
                return False
            state.cho_xac_nhan = [p for p in state.cho_xac_nhan if p.id != item_id]
            item = WorkItem.model_validate(entry.model_dump(exclude=PENDING_ONLY))
            if entry.de_nghi_huy:
                item.chi_tiet = [f'Căn cứ hủy: {entry.de_nghi_huy}', *item.chi_tiet][:MAX_DETAILS]
            row.archive = [*(row.archive or []), _archive_entry(item, 'huy', now, user_id)]
            self._save_state(row, state, now)
            await db.commit()
            log.info('Tracker: %s confirmed cancelling "%s" in %s', user_id, item.ten, channel_id)
            return True

    async def reopen_item(self, channel_id: str, item_id: str, db: Optional[AsyncSession] = None) -> bool:
        """Move an archived item back into the open list."""
        now = time.time_ns()
        async with get_async_db_context(db) as db:
            row = await self._locked_row(db, channel_id)
            if not row:
                return False
            entry = next((e for e in row.archive or [] if e.get('id') == item_id), None)
            if not entry:
                return False
            state = load_state(row.state)
            restored = {
                k: v for k, v in entry.items() if k not in ('archive_kind', 'archived_at', 'archived_by', 'closed_from')
            }
            restored.update(entry.get('closed_from') or {})
            state.hang_muc.append(WorkItem.model_validate(restored))
            row.archive = [e for e in row.archive or [] if e.get('id') != item_id] or None
            self._save_state(row, state, now)
            await self._sync_codes(db, row)
            await db.commit()
            return True

    async def resolve_pending(
        self, channel_id: str, item_id: str, confirm: bool, user_id: str, db: Optional[AsyncSession] = None
    ) -> Optional[str]:
        """Confirm a waiting item (it becomes an open, unassigned work item) or delete it. Returns its id in the
        open list when confirmed, '' when deleted, None when it is not waiting."""
        now = time.time_ns()
        async with get_async_db_context(db) as db:
            row = await self._locked_row(db, channel_id)
            if not row or not row.state:
                return None
            state = load_state(row.state)
            entry = next((p for p in state.cho_xac_nhan if p.id == item_id), None)
            if entry is None:
                return None
            state.cho_xac_nhan = [p for p in state.cho_xac_nhan if p.id != item_id]
            result = ''
            if confirm:
                data = entry.model_dump(exclude=PENDING_ONLY)
                # Its messages become its sources, so it can be traced and retracted like any other item.
                item = WorkItem.model_validate({**data, 'nguon': list(entry.tin_lien_quan), 'cap_nhat_luc': _today()})
                state.hang_muc.append(item)
                result = item.id or ''
                log.info('Tracker: %s confirmed waiting item "%s" in %s', user_id, item.ten, channel_id)
            else:
                log.info('Tracker: %s deleted waiting item "%s" in %s', user_id, entry.ten, channel_id)
            self._save_state(row, state, now)
            await self._sync_codes(db, row)
            await db.commit()
            return result

    async def add_deletion(self, channel_id: str, entry: dict, db: Optional[AsyncSession] = None) -> None:
        """Remember a deleted, already-processed message so the next run can retract what it said."""
        now = time.time_ns()
        async with get_async_db_context(db) as db:
            stmt = select(TrackerState).where(TrackerState.channel_id == channel_id)
            if db.bind.dialect.name == 'postgresql':
                stmt = stmt.with_for_update()
            row = (await db.execute(stmt)).scalar_one_or_none()
            # A message after the watermark was never folded into the state, unless a run reading it is under way
            # (a rebuild starts again from 0): that run commits its items, the next one retracts them.
            running = bool(row and row.lease_until and row.lease_until > now)
            if not row or (entry.get('created_at', 0) > (row.watermark or 0) and not running):
                return
            row.pending_deletions = [*(row.pending_deletions or []), entry][-50:]
            row.pending_count = (row.pending_count or 0) + 1
            row.dirty_at = row.dirty_at or now
            row.last_activity_at = now
            row.updated_at = now
            await db.commit()

    async def get_cached_item(self, item_id: str, db: Optional[AsyncSession] = None) -> Optional[TrackerItemModel]:
        async with get_async_db_context(db) as db:
            row = await db.get(TrackerItem, item_id)
            return TrackerItemModel.model_validate(row) if row else None

    async def put_cached_item(
        self,
        item_id: str,
        channel_id: str,
        source_type: str,
        source_ids: list[str],
        summary: str,
        data: Optional[dict] = None,
        db: Optional[AsyncSession] = None,
    ) -> None:
        now = time.time_ns()
        async with get_async_db_context(db) as db:
            db.add(
                TrackerItem(
                    id=item_id,
                    channel_id=channel_id,
                    source_type=source_type,
                    source_ids=source_ids,
                    period_start=now,
                    period_end=now,
                    summary=summary,
                    data=data,
                    created_at=now,
                )
            )
            try:
                await db.commit()
            except IntegrityError:
                await db.rollback()  # summarized concurrently by another worker; keep theirs

    async def replace_cached_item(
        self, item_id: str, channel_id: str, source_type: str, data: dict, db: Optional[AsyncSession] = None
    ) -> None:
        """A cached entry that grows (the rows of a sheet read so far, fastrows): written over the stored one."""
        now = time.time_ns()
        async with get_async_db_context(db) as db:
            row = await db.get(TrackerItem, item_id)
            if row is None:
                db.add(TrackerItem(id=item_id, channel_id=channel_id, source_type=source_type, source_ids=[],
                                   period_start=now, period_end=now, summary='', data=data, created_at=now))
            else:
                row.data = data
                row.period_end = now
            try:
                await db.commit()
            except IntegrityError:
                await db.rollback()

    async def search_items(
        self, channel_id: str, limit: int = 500, db: Optional[AsyncSession] = None
    ) -> list[TrackerItemModel]:
        """Recent batch summaries of a channel, newest first (for evidence search)."""
        async with get_async_db_context(db) as db:
            result = await db.execute(
                select(TrackerItem)
                .where(TrackerItem.channel_id == channel_id, TrackerItem.source_type == 'message_batch')
                .order_by(TrackerItem.period_end.desc())
                .limit(limit)
            )
            return [TrackerItemModel.model_validate(row) for row in result.scalars().all()]

    async def extend_lease(self, channel_id: str, lease_id: str, lease_ns: int, db: Optional[AsyncSession] = None) -> bool:
        """Push back the lease of a run still working (reading a long file); False when the lease is no longer ours."""
        async with get_async_db_context(db) as db:
            result = await db.execute(
                update(TrackerState)
                .where(TrackerState.channel_id == channel_id, TrackerState.lease_id == lease_id)
                .values(lease_until=time.time_ns() + lease_ns)
            )
            await db.commit()
            return bool(result.rowcount)

    async def requeue_forgotten(self, now: int, db: Optional[AsyncSession] = None) -> list[str]:
        """Channels with messages after their watermark but no dirty mark are never claimed again: their new messages
        would wait for ever (seen on a server whose data was restored). Mark them due; returns their ids."""
        async with get_async_db_context(db) as db:
            ids = list(
                (
                    await db.execute(
                        select(TrackerState.channel_id).where(
                            TrackerState.dirty_at.is_(None),
                            or_(TrackerState.lease_until.is_(None), TrackerState.lease_until <= now),
                            select(Message.id)
                            .where(Message.channel_id == TrackerState.channel_id, Message.created_at > TrackerState.watermark)
                            .exists(),
                            select(Channel.id)
                            .where(Channel.id == TrackerState.channel_id, Channel.deleted_at.is_(None))
                            .exists(),
                        )
                    )
                ).scalars()
            )
            if ids:
                await db.execute(
                    update(TrackerState)
                    .where(TrackerState.channel_id.in_(ids), TrackerState.dirty_at.is_(None))
                    .values(
                        dirty_at=now,
                        pending_count=case((TrackerState.pending_count < 1, 1), else_=TrackerState.pending_count),
                        updated_at=now,
                    )
                )
                await db.commit()
            return ids

    async def fail(self, channel_id: str, lease_id: str, error: str, db: Optional[AsyncSession] = None) -> None:
        now = time.time_ns()
        async with get_async_db_context(db) as db:
            row = await db.get(TrackerState, channel_id)
            if not row or row.lease_id != lease_id:
                return
            row.fail_count = (row.fail_count or 0) + 1
            backoff_s = min(30 * 2 ** (row.fail_count - 1), 3600)
            row.next_attempt_at = now + backoff_s * 1_000_000_000
            row.last_error = error[:2000]
            row.lease_id = None
            row.lease_until = None
            row.updated_at = now
            await db.commit()

    async def get_items(
        self, channel_id: str, start: int, end: int, limit: int = 50, db: Optional[AsyncSession] = None
    ) -> list[TrackerItemModel]:
        """The latest `limit` batch summaries in the window, oldest first."""
        async with get_async_db_context(db) as db:
            result = await db.execute(
                select(TrackerItem)
                .where(
                    TrackerItem.channel_id == channel_id,
                    TrackerItem.source_type == 'message_batch',
                    and_(TrackerItem.period_end >= start, TrackerItem.period_start <= end),
                )
                .order_by(TrackerItem.period_end.desc())
                .limit(limit)
            )
            return [TrackerItemModel.model_validate(row) for row in reversed(result.scalars().all())]

    async def get_stats(self, now: int, db: Optional[AsyncSession] = None) -> dict:
        async with get_async_db_context(db) as db:

            async def count(*conditions) -> int:
                stmt = select(func.count()).select_from(TrackerState)
                if conditions:
                    stmt = stmt.where(*conditions)
                return (await db.execute(stmt)).scalar() or 0

            oldest_dirty = (await db.execute(select(func.min(TrackerState.dirty_at)))).scalar()
            return {
                'channels': await count(),
                'dirty': await count(TrackerState.dirty_at.is_not(None)),
                'processing': await count(TrackerState.lease_until > now),
                'failing': await count(TrackerState.fail_count > 0),
                'max_lag_seconds': round((now - oldest_dirty) / 1e9) if oldest_dirty else 0,
            }


Trackers = TrackerTable()
