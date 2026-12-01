"""Each user's own Telegram bot.

There is no shared bot of the system any more: a user who wants Telegram (chat with channels, reminders, reports)
creates a bot with @BotFather and enters its token on the web. One leaked token then exposes only that user's
chats, never the messages of everyone.

The token is stored encrypted (Fernet, key derived from WEBUI_SECRET_KEY) and never sent back to the browser.
A bot only answers the Telegram account linked to its owner (checked on every update in bot.py); anybody else
writing to it gets no answer at all.

Auto-delete: the owner chooses whether the bot deletes the chat history and after how many hours. Telegram lets a
bot delete a message only while it is younger than 48 hours, so the longest choice is 47 hours.
"""

from __future__ import annotations

import base64
import hashlib
import logging
import time
from typing import Optional

from cryptography.fernet import Fernet, InvalidToken
from pydantic import BaseModel, ConfigDict
from sqlalchemy import JSON, BigInteger, Boolean, Column, Integer, Text, delete, select, update

from open_webui.internal.db import Base, get_async_db_context

log = logging.getLogger(__name__)

DELETE_MAX_HOURS = 47  # Telegram: a bot deletes messages younger than 48 hours only
DELETE_DEFAULT_HOURS = 24
DELETE_CHOICES = (1, 6, 12, 24, 47)


def _fernet() -> Fernet:
    from open_webui.env import WEBUI_SECRET_KEY

    return Fernet(base64.urlsafe_b64encode(hashlib.sha256(f'telegram-bot:{WEBUI_SECRET_KEY}'.encode()).digest()))


def encrypt_token(token: str) -> str:
    return _fernet().encrypt(token.encode('utf-8')).decode('ascii')


def decrypt_token(value: str) -> str:
    try:
        return _fernet().decrypt((value or '').encode('ascii')).decode('utf-8')
    except (InvalidToken, ValueError, TypeError):
        return ''


def bot_id_of(token: str) -> str:
    """The bot's numeric id is the part of the token before the colon."""
    return (token or '').split(':', 1)[0]


def looks_like_token(token: str) -> bool:
    """A token from @BotFather: '<digits>:<35 or so characters>'. Checked for real with getMe before saving."""
    head, _, tail = (token or '').partition(':')
    return head.isdigit() and len(tail) >= 30 and all(c.isalnum() or c in '-_' for c in tail)


def clean_delete_hours(value) -> Optional[int]:
    """None = keep the history; otherwise 1-47 hours."""
    if value in (None, '', 0, '0', False):
        return None
    try:
        hours = int(value)
    except (TypeError, ValueError):
        raise ValueError('Số giờ tự xóa không đúng')
    if not 1 <= hours <= DELETE_MAX_HOURS:
        raise ValueError(f'Tự xóa sau 1-{DELETE_MAX_HOURS} giờ (Telegram chỉ cho bot xóa tin dưới 48 giờ)')
    return hours


class TelegramBot(Base):
    __tablename__ = 'telegram_bot'

    user_id = Column(Text, primary_key=True)  # the owner: one bot per user
    bot_id = Column(Text, nullable=False, unique=True)  # numeric id from the token: one owner per bot
    token_enc = Column(Text, nullable=False)
    username = Column(Text, nullable=True)
    name = Column(Text, nullable=True)
    delete_after_hours = Column(Integer, nullable=True)  # None = keep the chat history
    update_offset = Column(BigInteger, nullable=False, default=0)
    started = Column(Boolean, nullable=False, default=False)  # the linked Telegram pressed Start in this bot
    status = Column(JSON, nullable=True)  # last_ok, error, error_at
    created_at = Column(BigInteger, nullable=False)
    updated_at = Column(BigInteger, nullable=False)


class BotModel(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    user_id: str
    bot_id: str
    token_enc: str
    username: Optional[str] = None
    name: Optional[str] = None
    delete_after_hours: Optional[int] = None
    update_offset: int = 0
    started: bool = False
    status: Optional[dict] = None
    created_at: int
    updated_at: int

    @property
    def token(self) -> str:
        return decrypt_token(self.token_enc)

    def view(self) -> dict:
        """What the owner (and admins) see: never the token."""
        status = self.status or {}
        return {
            'bot_id': self.bot_id,
            'username': self.username or '',
            'name': self.name or '',
            'delete_after_hours': self.delete_after_hours,
            'started': self.started,
            'error': status.get('error') or '',
            'error_at': status.get('error_at'),
            'last_ok': status.get('last_ok'),
            'created_at': self.created_at,
        }


class BotTaken(Exception):
    """The bot is already registered by another user."""


class BotTable:
    async def get(self, user_id: str) -> Optional[BotModel]:
        async with get_async_db_context() as db:
            row = await db.get(TelegramBot, user_id)
            return BotModel.model_validate(row) if row else None

    async def by_bot_id(self, bot_id: str) -> Optional[BotModel]:
        async with get_async_db_context() as db:
            row = (await db.execute(select(TelegramBot).where(TelegramBot.bot_id == str(bot_id)))).scalars().first()
            return BotModel.model_validate(row) if row else None

    async def by_users(self, user_ids: list[str]) -> dict[str, BotModel]:
        if not user_ids:
            return {}
        async with get_async_db_context() as db:
            rows = (await db.execute(select(TelegramBot).where(TelegramBot.user_id.in_(user_ids)))).scalars().all()
            return {r.user_id: BotModel.model_validate(r) for r in rows}

    async def list(self) -> list[BotModel]:
        async with get_async_db_context() as db:
            rows = (await db.execute(select(TelegramBot).order_by(TelegramBot.created_at))).scalars().all()
            return [BotModel.model_validate(r) for r in rows]

    async def save(self, user_id: str, token: str, info: dict, delete_after_hours: Optional[int]) -> BotModel:
        """Set (or replace) the user's bot. A new bot starts reading from the beginning and must be started by
        the linked Telegram again (Telegram does not let a bot write first)."""
        bot_id = bot_id_of(token)
        now = time.time_ns()
        async with get_async_db_context() as db:
            other = (await db.execute(select(TelegramBot).where(TelegramBot.bot_id == bot_id))).scalars().first()
            if other and other.user_id != user_id:
                raise BotTaken()
            row = await db.get(TelegramBot, user_id)
            same_bot = bool(row and row.bot_id == bot_id)
            fields = {
                'bot_id': bot_id,
                'token_enc': encrypt_token(token),
                'username': info.get('username') or '',
                'name': info.get('name') or '',
                'delete_after_hours': delete_after_hours,
                'updated_at': now,
            }
            if row is None:
                db.add(TelegramBot(user_id=user_id, update_offset=0, started=False, status={}, created_at=now, **fields))
            else:
                for key, value in fields.items():
                    setattr(row, key, value)
                if not same_bot:
                    row.update_offset, row.started, row.status = 0, False, {}
            await db.commit()
        return await self.get(user_id)

    async def set_delete(self, user_id: str, hours: Optional[int]) -> Optional[BotModel]:
        async with get_async_db_context() as db:
            await db.execute(
                update(TelegramBot).where(TelegramBot.user_id == user_id).values(delete_after_hours=hours, updated_at=time.time_ns())
            )
            await db.commit()
        return await self.get(user_id)

    async def remove(self, user_id: str) -> Optional[BotModel]:
        bot = await self.get(user_id)
        if bot:
            async with get_async_db_context() as db:
                await db.execute(delete(TelegramBot).where(TelegramBot.user_id == user_id))
                await db.commit()
        return bot

    async def save_offset(self, bot_id: str, offset: int, token_enc: str) -> bool:
        """Saved before the updates are handled (each is handled at most once). False when the bot was removed or
        its token changed meanwhile: then nothing read with the old token is handled."""
        async with get_async_db_context() as db:
            result = await db.execute(
                update(TelegramBot)
                .where(TelegramBot.bot_id == str(bot_id), TelegramBot.token_enc == token_enc)
                .values(update_offset=offset, status={'last_ok': int(time.time()), 'error': None})
            )
            await db.commit()
            return bool(result.rowcount)

    async def set_error(self, bot_id: str, error: str) -> None:
        async with get_async_db_context() as db:
            row = (await db.execute(select(TelegramBot).where(TelegramBot.bot_id == str(bot_id)))).scalars().first()
            if row:
                row.status = {**(row.status or {}), 'error': error[:300], 'error_at': int(time.time())}
                await db.commit()

    async def mark_started(self, bot_id: str, started: bool = True) -> None:
        async with get_async_db_context() as db:
            await db.execute(update(TelegramBot).where(TelegramBot.bot_id == str(bot_id)).values(started=started))
            await db.commit()


Bots = BotTable()


async def token_for(user_id: str) -> str:
    """The token of the user's own bot ('' when the user has none)."""
    bot = await Bots.get(user_id)
    return bot.token if bot else ''
