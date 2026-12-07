"""Join links of channels and the requests to join made through them.

A channel has at most one active link: /channels/join/<channel id>.<secret>. Making a new one turns the old one off.
Anyone signed in who opens the link may ask to join; the channel's owner, its managers and admins approve or reject.
The requests are kept apart from the members (channel_member): a row there lets people in, a request never does.
"""

import hmac
import secrets
import time
import uuid
from typing import Optional

from pydantic import BaseModel, ConfigDict
from sqlalchemy import BigInteger, Column, Index, Text, select, update
from sqlalchemy.ext.asyncio import AsyncSession

from open_webui.internal.db import Base, get_async_db_context


class ChannelJoin(Base):
    __tablename__ = 'channel_join'

    id = Column(Text, primary_key=True)
    channel_id = Column(Text, nullable=False)
    kind = Column(Text, nullable=False)
    user_id = Column(Text, nullable=True)
    secret = Column(Text, nullable=True)
    status = Column(Text, nullable=False)
    note = Column(Text, nullable=True)
    decided_by = Column(Text, nullable=True)
    decided_at = Column(BigInteger, nullable=True)
    created_at = Column(BigInteger, nullable=False)
    updated_at = Column(BigInteger, nullable=False)

    __table_args__ = (Index('ix_channel_join_channel', 'channel_id', 'kind', 'status'),)


class ChannelJoinModel(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: str
    channel_id: str
    kind: str
    user_id: Optional[str] = None
    status: str
    note: Optional[str] = None
    decided_by: Optional[str] = None
    decided_at: Optional[int] = None
    created_at: int
    updated_at: int


def make_token(channel_id: str, secret: str) -> str:
    return f'{channel_id}.{secret}'


def split_token(token: str) -> tuple[str, str]:
    channel_id, _, secret = (token or '').rpartition('.')
    return channel_id, secret


class ChannelJoins:
    async def active_link(self, channel_id: str, db: Optional[AsyncSession] = None) -> Optional[str]:
        """The channel's active link token, or None."""
        async with get_async_db_context(db) as db:
            row = (await db.execute(select(ChannelJoin).where(
                ChannelJoin.channel_id == channel_id, ChannelJoin.kind == 'link', ChannelJoin.status == 'active',
            ))).scalars().first()
            return make_token(channel_id, row.secret) if row else None

    async def new_link(self, channel_id: str, user_id: str, db: Optional[AsyncSession] = None) -> str:
        """A new link for the channel; the old one stops working."""
        now = time.time_ns()
        secret = secrets.token_urlsafe(18)
        async with get_async_db_context(db) as db:
            await db.execute(update(ChannelJoin).where(
                ChannelJoin.channel_id == channel_id, ChannelJoin.kind == 'link', ChannelJoin.status == 'active',
            ).values(status='off', updated_at=now))
            db.add(ChannelJoin(id=str(uuid.uuid4()), channel_id=channel_id, kind='link', user_id=user_id, secret=secret,
                               status='active', created_at=now, updated_at=now))
            await db.commit()
        return make_token(channel_id, secret)

    async def turn_off_link(self, channel_id: str, db: Optional[AsyncSession] = None) -> bool:
        now = time.time_ns()
        async with get_async_db_context(db) as db:
            result = await db.execute(update(ChannelJoin).where(
                ChannelJoin.channel_id == channel_id, ChannelJoin.kind == 'link', ChannelJoin.status == 'active',
            ).values(status='off', updated_at=now))
            await db.commit()
            return bool(result.rowcount)

    async def channel_of(self, token: str, db: Optional[AsyncSession] = None) -> Optional[str]:
        """The channel an active link token opens, or None (wrong, turned off or replaced)."""
        channel_id, secret = split_token(token)
        if not channel_id or not secret:
            return None
        current = await self.active_link(channel_id, db=db)
        if current and hmac.compare_digest(split_token(current)[1], secret):
            return channel_id
        return None

    async def request(self, channel_id: str, user_id: str, note: Optional[str] = None,
                      db: Optional[AsyncSession] = None) -> ChannelJoinModel:
        """Ask to join (asking again while pending keeps one request, with the latest note)."""
        now = time.time_ns()
        async with get_async_db_context(db) as db:
            row = (await db.execute(select(ChannelJoin).where(
                ChannelJoin.channel_id == channel_id, ChannelJoin.kind == 'request', ChannelJoin.user_id == user_id,
                ChannelJoin.status == 'pending',
            ))).scalars().first()
            if row is None:
                row = ChannelJoin(id=str(uuid.uuid4()), channel_id=channel_id, kind='request', user_id=user_id,
                                  status='pending', note=note, created_at=now, updated_at=now)
                db.add(row)
            else:
                row.note, row.updated_at = note or row.note, now
            await db.commit()
            return ChannelJoinModel.model_validate(row)

    async def pending(self, channel_id: str, user_id: Optional[str] = None,
                      db: Optional[AsyncSession] = None) -> list[ChannelJoinModel]:
        async with get_async_db_context(db) as db:
            query = select(ChannelJoin).where(
                ChannelJoin.channel_id == channel_id, ChannelJoin.kind == 'request', ChannelJoin.status == 'pending',
            )
            if user_id:
                query = query.where(ChannelJoin.user_id == user_id)
            rows = (await db.execute(query.order_by(ChannelJoin.created_at))).scalars().all()
            return [ChannelJoinModel.model_validate(r) for r in rows]

    async def decide(self, channel_id: str, user_id: str, approve: bool, by: str,
                     db: Optional[AsyncSession] = None) -> bool:
        """Mark the pending request approved or rejected. False when there is none."""
        now = time.time_ns()
        async with get_async_db_context(db) as db:
            result = await db.execute(update(ChannelJoin).where(
                ChannelJoin.channel_id == channel_id, ChannelJoin.kind == 'request', ChannelJoin.user_id == user_id,
                ChannelJoin.status == 'pending',
            ).values(status='approved' if approve else 'rejected', decided_by=by, decided_at=now, updated_at=now))
            await db.commit()
            return bool(result.rowcount)


ChannelJoins = ChannelJoins()
