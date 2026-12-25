"""The code of each project (one channel = one project): what people look a project up by, and the start of the work
codes given here ("DA3826037-CV012", tracker.codes). Every channel but direct messages has one, and no two channels have
the same. The person who makes a channel gives it; a channel made before this, or without one, gets a random code ending
in K9 that its managers can change.
"""

import secrets
import time
from typing import Optional

from sqlalchemy import BigInteger, Boolean, Column, Text, UniqueConstraint, select

from open_webui.internal.db import Base, get_async_db_context
from open_webui.tracker.schema import clean_code, code_key

LETTERS = 'ABCDEFGHJKLMNPQRSTUVWXYZ23456789'  # without the ones read for each other: I and 1, O and 0
SUFFIX = 'K9'
WORK_MARK = '-CV'  # between the project's code and a work's number


class ProjectCode(Base):
    __tablename__ = 'tracker_project'

    channel_id = Column(Text, primary_key=True)
    ma = Column(Text, nullable=False)
    ma_khoa = Column(Text, nullable=False)
    tu_sinh = Column(Boolean, nullable=False, default=False)  # a random code, not one people gave
    updated_at = Column(BigInteger, nullable=False)

    __table_args__ = (UniqueConstraint('ma_khoa', name='uq_tracker_project_ma'),)


class ProjectCodeError(ValueError):
    pass


def random_code() -> str:
    return ''.join(secrets.choice(LETTERS) for _ in range(5)) + f'-{SUFFIX}'


def work_code(project: str, number: int) -> str:
    """The code given to work people gave none. The mark keeps it apart from any project's code: "DA38-012" may be one."""
    return f'{project}{WORK_MARK}{number:03d}'


def _like_work_code(key: str) -> bool:
    head, mark, number = key.rpartition(code_key(WORK_MARK))
    return bool(head and mark and number.isdigit())


async def ensure(db, channel_id: str) -> str:
    """The channel's code, in the caller's transaction; a random one is given to a channel that has none."""
    row = await db.get(ProjectCode, channel_id)
    if row is None:
        code = random_code()
        while (await db.execute(select(ProjectCode.channel_id).where(ProjectCode.ma_khoa == code_key(code)))).first():
            code = random_code()
        row = ProjectCode(channel_id=channel_id, ma=code, ma_khoa=code_key(code), tu_sinh=True, updated_at=time.time_ns())
        db.add(row)
        await db.flush()
    return row.ma


async def of(channel_id: str) -> str:
    async with get_async_db_context() as db:
        code = await ensure(db, channel_id)
        await db.commit()
        return code


async def codes_of(channel_ids: list[str], db=None) -> dict[str, str]:
    """{channel id: its code} for the channels that have one."""
    if not channel_ids:
        return {}
    async with get_async_db_context(db) as db:
        rows = await db.execute(select(ProjectCode.channel_id, ProjectCode.ma).where(ProjectCode.channel_id.in_(channel_ids)))
        return dict(rows.all())


async def _free(db, code: Optional[str], channel_id: Optional[str]) -> str:
    """The code as it is kept, when this channel may have it."""
    from open_webui.models.channels import Channel

    code = clean_code(code)
    if not code:
        raise ProjectCodeError('Cần nhập mã dự án')
    key = code_key(code)
    if _like_work_code(key):
        raise ProjectCodeError(f'Mã «{code}» giống mã việc do K9 cấp, hãy chọn mã khác')
    holder = (await db.execute(select(ProjectCode).where(ProjectCode.ma_khoa == key))).scalars().first()
    if holder is not None and holder.channel_id != channel_id:
        if await db.get(Channel, holder.channel_id) is not None:
            # The other project is not named: this person may not be in it.
            raise ProjectCodeError(f'Mã dự án «{code}» đã được một kênh khác dùng, hãy chọn mã khác')
        await db.delete(holder)  # its channel was deleted
        await db.flush()
    return code


async def check(code: Optional[str], channel_id: Optional[str] = None) -> str:
    async with get_async_db_context() as db:
        code = await _free(db, code, channel_id)
        await db.commit()
        return code


async def set_code(channel_id: str, code: Optional[str]) -> str:
    """Give the channel this code. Raises ProjectCodeError when it is empty or another channel's."""
    from sqlalchemy.exc import IntegrityError

    async with get_async_db_context() as db:
        code = await _free(db, code, channel_id)
        row = await db.get(ProjectCode, channel_id)
        if row is None:
            row = ProjectCode(channel_id=channel_id)
            db.add(row)
        if row.ma != code:
            row.ma, row.ma_khoa, row.tu_sinh, row.updated_at = code, code_key(code), False, time.time_ns()
        try:
            await db.commit()
        except IntegrityError:  # given to another channel at the same moment
            await db.rollback()
            raise ProjectCodeError(f'Mã dự án «{code}» đã được một kênh khác dùng, hãy chọn mã khác')
    return code
