"""Scheduled reminders and the log of what was sent (who received which reminder, when, by which ways)."""

from __future__ import annotations

import time
import uuid
from typing import Optional

from pydantic import BaseModel, ConfigDict
from sqlalchemy import JSON, BigInteger, Boolean, Column, Index, Text, and_, delete, select, update

from open_webui.internal.db import Base, get_async_db_context

LOG_KEEP_DAYS = 90


def now_ns() -> int:
    return time.time_ns()


class RemindSchedule(Base):
    __tablename__ = 'remind_schedule'

    id = Column(Text, primary_key=True)
    user_id = Column(Text, nullable=False)  # who made it (sends "from" them)
    name = Column(Text, nullable=False)
    enabled = Column(Boolean, nullable=False, default=True)
    # targets, people, title, body, timing, delivery (service.normalize_config)
    config = Column(JSON, nullable=False)
    next_run_at = Column(BigInteger, nullable=True)
    last_run_at = Column(BigInteger, nullable=True)
    last_result = Column(JSON, nullable=True)  # {'people': n, 'sent': {...}, 'errors': [...]}
    sends = Column(JSON, nullable=True)  # {'day': 'YYYY-MM-DD', 'count': n}: the daily cap
    created_at = Column(BigInteger, nullable=False)
    updated_at = Column(BigInteger, nullable=False)

    __table_args__ = (
        Index('ix_remind_schedule_user', 'user_id'),
        Index('ix_remind_schedule_next_run', 'next_run_at'),
    )


class RemindLog(Base):
    """One row per person and send: what they received (shown in "Reminders I receive")."""

    __tablename__ = 'remind_log'

    id = Column(Text, primary_key=True)
    schedule_id = Column(Text, nullable=False)
    user_id = Column(Text, nullable=False)  # the recipient
    title = Column(Text, nullable=False)
    via = Column(JSON, nullable=True)  # ['notify', 'email', 'telegram']
    test = Column(Boolean, nullable=False, default=False)
    sent_at = Column(BigInteger, nullable=False)

    __table_args__ = (
        Index('ix_remind_log_user', 'user_id', 'sent_at'),
        Index('ix_remind_log_schedule', 'schedule_id', 'sent_at'),
    )


class ScheduleModel(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: str
    user_id: str
    name: str
    enabled: bool = True
    config: dict
    next_run_at: Optional[int] = None
    last_run_at: Optional[int] = None
    last_result: Optional[dict] = None
    sends: Optional[dict] = None
    created_at: int
    updated_at: int


class LogModel(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: str
    schedule_id: str
    user_id: str
    title: str
    via: Optional[list] = None
    test: bool = False
    sent_at: int


class ScheduleTable:
    async def get(self, schedule_id: str) -> Optional[ScheduleModel]:
        async with get_async_db_context() as db:
            row = await db.get(RemindSchedule, schedule_id)
            return ScheduleModel.model_validate(row) if row else None

    async def list(self, user_id: Optional[str] = None) -> list[ScheduleModel]:
        async with get_async_db_context() as db:
            query = select(RemindSchedule).order_by(RemindSchedule.created_at)
            if user_id:
                query = query.where(RemindSchedule.user_id == user_id)
            return [ScheduleModel.model_validate(r) for r in (await db.execute(query)).scalars().all()]

    async def count(self, user_id: str) -> int:
        return len(await self.list(user_id))

    async def create(self, user_id: str, name: str, enabled: bool, config: dict, next_run_at: Optional[int]) -> ScheduleModel:
        now = now_ns()
        row = RemindSchedule(id=str(uuid.uuid4()), user_id=user_id, name=name, enabled=enabled, config=config,
                             next_run_at=next_run_at, created_at=now, updated_at=now)
        async with get_async_db_context() as db:
            db.add(row)
            await db.commit()
            await db.refresh(row)
            return ScheduleModel.model_validate(row)

    async def update(self, schedule_id: str, **fields) -> Optional[ScheduleModel]:
        fields['updated_at'] = now_ns()
        async with get_async_db_context() as db:
            await db.execute(update(RemindSchedule).where(RemindSchedule.id == schedule_id).values(**fields))
            await db.commit()
        return await self.get(schedule_id)

    async def delete(self, schedule_id: str) -> bool:
        async with get_async_db_context() as db:
            result = await db.execute(delete(RemindSchedule).where(RemindSchedule.id == schedule_id))
            await db.commit()
            return bool(result.rowcount)

    async def due(self, now: int) -> list[ScheduleModel]:
        async with get_async_db_context() as db:
            rows = (
                await db.execute(
                    select(RemindSchedule)
                    .where(and_(RemindSchedule.enabled.is_(True), RemindSchedule.next_run_at.is_not(None),
                                RemindSchedule.next_run_at <= now))
                    .order_by(RemindSchedule.next_run_at)
                    .limit(50)
                )
            ).scalars().all()
            return [ScheduleModel.model_validate(r) for r in rows]


class LogTable:
    async def add(self, schedule_id: str, title: str, by_user: dict[str, list[str]], test: bool = False) -> None:
        if not by_user:
            return
        now = now_ns()
        async with get_async_db_context() as db:
            for user_id, via in by_user.items():
                db.add(RemindLog(id=str(uuid.uuid4()), schedule_id=schedule_id, user_id=user_id, title=title[:300],
                                 via=via, test=test, sent_at=now))
            await db.execute(delete(RemindLog).where(RemindLog.sent_at < now - LOG_KEEP_DAYS * 86_400 * 10**9))
            await db.commit()

    async def recent_for_user(self, user_id: str, limit: int = 20) -> list[LogModel]:
        async with get_async_db_context() as db:
            rows = (
                await db.execute(
                    select(RemindLog).where(RemindLog.user_id == user_id).order_by(RemindLog.sent_at.desc()).limit(limit)
                )
            ).scalars().all()
            return [LogModel.model_validate(r) for r in rows]


Schedules = ScheduleTable()
Logs = LogTable()
