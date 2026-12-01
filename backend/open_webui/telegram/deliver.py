"""Sending a message to one NCS AI user by Telegram: through the user's own bot, to the Telegram linked to them.

Used by scheduled reports and reminders. Nothing is sent when the user has no own bot, has not linked a Telegram,
or has not pressed Start in the bot (Telegram does not let a bot write first); the reason is given in words.
"""

from typing import Optional

from open_webui.telegram import api
from open_webui.telegram.bots import Bots
from open_webui.telegram.models import Accounts


class NotReachable(Exception):
    """The user cannot be reached by Telegram; the text says why (shown in results and to the sender)."""


async def reachable(user_id: str) -> tuple[bool, str]:
    """(True, '') when a message to the user can go out by Telegram, else (False, why)."""
    bot = await Bots.get(user_id)
    if not bot or not bot.token:
        return False, 'chưa cài bot Telegram riêng'
    account = await Accounts.by_user(user_id)
    if not account:
        return False, 'chưa liên kết Telegram'
    if not bot.started:
        return False, f'chưa bấm Start trong bot @{bot.username}' if bot.username else 'chưa bấm Start trong bot'
    return True, ''


async def send_to_user(user_id: str, html_text: str, button: Optional[tuple[str, str]] = None) -> None:
    """Send (split when long); the button goes on the last part. Raises NotReachable or api.TelegramError."""
    bot = await Bots.get(user_id)
    account = await Accounts.by_user(user_id)
    token = bot.token if bot else ''
    if not token:
        raise NotReachable('chưa cài bot Telegram riêng')
    if not account:
        raise NotReachable('chưa liên kết Telegram')
    parts = api.split_message(html_text)
    for index, part in enumerate(parts):
        markup = None
        if button and index == len(parts) - 1 and button[1].startswith(('http://', 'https://')):
            markup = {'inline_keyboard': [[{'text': button[0], 'url': button[1]}]]}
        try:
            await api.send_message(token, account.telegram_user_id, part, markup)
        except api.TelegramError as error:
            text = str(error).lower()
            if api.gone_chat(error) or "can't initiate" in text or 'forbidden' in text:
                await Bots.mark_started(bot.bot_id, False)
                raise NotReachable(f'bot @{bot.username or bot.bot_id} chưa được bấm Start hoặc đã bị chặn')
            raise
    if not bot.started:
        await Bots.mark_started(bot.bot_id)
