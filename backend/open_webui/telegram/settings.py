"""Settings of Telegram (config table): what the users' own bots may do.

There is no shared bot any more: each user enters the token of an own bot (bots.py). The admin only switches the
features on or off and sets limits.
"""

from typing import Any

from open_webui.models.config import Config

# What a channel sends back to the user's Telegram (the user chooses a channel in the bot):
#   knight   - only the answers of the AI to the user's own messages that call it (@Knight)  [default]
#   mentions - those, plus channel messages that mention the user
#   all      - every message of the channel
#   off      - nothing: messages only go Telegram -> channel
RELAY_MODES = ('knight', 'mentions', 'all', 'off')

# key, type, default
SETTINGS: list[tuple[str, str, Any]] = [
    ('telegram.reports', 'bool', True),  # send scheduled reports to the owner's own Telegram (own bot)
    # Chat with channels from Telegram (users with the features.telegram permission): messages are posted under the
    # user's name as ordinary messages; the AI answers only when the message calls it (@Knight), as on the web.
    ('telegram.ask', 'bool', False),
    ('telegram.relay', 'choice:' + '|'.join(RELAY_MODES), 'knight'),
    ('telegram.rate_per_minute', 'int:1-120', 10),
    ('telegram.answer_minutes', 'int:1-30', 10),  # how long an answer of the AI is waited for
    # Answers of the AI sent to Telegram are cut at this many characters (the full answer stays on the web), and an
    # account may ask the AI this many times a day from Telegram (0: no limit): Telegram must not be a way to pull
    # the company's data out in bulk.
    ('telegram.answer_max_chars', 'int:100-4000', 2500),
    ('telegram.ai_per_day', 'int:0-1000', 30),
    ('telegram.blocked_channels', 'list', []),  # channel ids that cannot be used from Telegram
    # The chat history with every user's bot is deleted after this many hours (0: never). Telegram lets a bot delete
    # a message only while it is younger than 48 hours, hence at most 47.
    ('telegram.delete_after_hours', 'int:0-47', 24),
]
BY_KEY = {key: (kind, default) for key, kind, default in SETTINGS}


def _coerce(key: str, value):
    kind, default = BY_KEY[key]
    if value is None:
        return default
    if kind == 'bool':
        return value if isinstance(value, bool) else str(value).lower() in ('1', 'true', 'on', 'yes')
    if kind.startswith('int:'):
        low, high = (int(x) for x in kind[4:].split('-'))
        try:
            number = int(value)
        except (TypeError, ValueError):
            raise ValueError(f'{key}: phải là số nguyên')
        if not low <= number <= high:
            raise ValueError(f'{key}: phải trong khoảng {low}–{high}')
        return number
    if kind.startswith('choice:'):
        choices = kind[7:].split('|')
        if str(value) not in choices:
            raise ValueError(f'{key}: phải là một trong {", ".join(choices)}')
        return str(value)
    if kind == 'list':
        if isinstance(value, str):
            value = [v for v in value.replace('\n', ',').split(',')]
        if not isinstance(value, list):
            raise ValueError(f'{key}: phải là danh sách')
        return [str(v).strip() for v in value if str(v).strip()][:500]
    return str(value).strip()


async def get_settings() -> dict:
    stored = await Config.get_many(*BY_KEY)
    values = {}
    for key, (kind, default) in BY_KEY.items():
        raw = stored.get(key)
        try:
            values[key] = _coerce(key, raw) if raw is not None else default
        except ValueError:
            values[key] = default
    return values


def public(values: dict) -> dict:
    return dict(values)


async def save_settings(changes: dict) -> dict:
    unknown = [k for k in changes if k not in BY_KEY]
    if unknown:
        raise ValueError('Không có cài đặt: ' + ', '.join(unknown))
    updates = {key: _coerce(key, value) for key, value in changes.items()}
    if updates:
        await Config.upsert(updates)
    return await get_settings()
