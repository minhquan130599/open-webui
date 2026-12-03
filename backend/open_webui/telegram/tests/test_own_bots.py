"""Each user's own bot: who a bot answers, what it reads from strangers, auto-delete and the token checks.
No database or network: the tables and Telegram calls are replaced."""

import asyncio
import time

import pytest

from open_webui.telegram import access, bot, bots, cleanup
from open_webui.telegram.bots import BotModel
from open_webui.telegram.models import AccountModel

OWNER_TG = '111'
STRANGER_TG = '999'


def _bot(**fields) -> BotModel:
    now = time.time_ns()
    base = dict(user_id='owner', bot_id='42', token_enc=bots.encrypt_token('42:' + 'a' * 35), username='my_bot',
                started=True, created_at=now, updated_at=now)
    return BotModel(**{**base, **fields})


def _account() -> AccountModel:
    return AccountModel(telegram_user_id=OWNER_TG, user_id='owner', linked_at=1)


def _message(sender: str, text: str, chat_type: str = 'private') -> dict:
    return {'update_id': 1, 'message': {'message_id': 5, 'date': int(time.time()), 'text': text,
                                         'chat': {'id': int(sender), 'type': chat_type}, 'from': {'id': int(sender)}}}


@pytest.fixture
def calls(monkeypatch):
    seen = {'message': [], 'callback': [], 'link': []}

    async def by_user(user_id):
        return _account() if user_id == 'owner' else None

    async def settings():
        return {'telegram.ask': True, 'telegram.rate_per_minute': 10}

    async def on_message(app, settings, b, token, message):
        seen['message'].append(message['from']['id'])

    async def on_callback(app, settings, b, token, callback):
        seen['callback'].append(callback['from']['id'])

    async def link(ctx, code):
        seen['link'].append((ctx.tg_id, code))

    monkeypatch.setattr(bot.Accounts, 'by_user', by_user)
    monkeypatch.setattr(bot, 'get_settings', settings)
    monkeypatch.setattr(bot, '_on_message', on_message)
    monkeypatch.setattr(bot, '_on_callback', on_callback)
    monkeypatch.setattr(bot, '_link_account', link)
    return seen


def _handle(update: dict) -> None:
    b = _bot()
    asyncio.run(bot._handle_update(None, b, b.token, update))


def test_a_bot_answers_only_the_telegram_linked_to_its_owner():
    assert access.answers(_account(), OWNER_TG)
    assert not access.answers(_account(), STRANGER_TG)
    assert not access.answers(None, OWNER_TG)  # not linked yet: nobody is answered


def test_the_owner_is_handled_and_a_stranger_gets_nothing(calls):
    _handle(_message(OWNER_TG, 'xin chào'))
    _handle(_message(STRANGER_TG, 'xin chào'))
    _handle(_message(STRANGER_TG, '/kenh'))
    _handle({'update_id': 2, 'callback_query': {'id': 'c', 'from': {'id': int(STRANGER_TG)}, 'data': 'chp:0',
                                                 'message': {'chat': {'id': int(STRANGER_TG), 'type': 'private'}}}})
    assert calls['message'] == [int(OWNER_TG)]
    assert calls['callback'] == []
    assert calls['link'] == []


def test_from_a_stranger_only_a_link_code_is_read(calls):
    _handle(_message(STRANGER_TG, '/start acc_abc123'))
    assert calls['link'] == [(STRANGER_TG, 'abc123')]
    assert calls['message'] == []


def test_groups_are_never_answered(calls):
    _handle(_message(OWNER_TG, 'xin chào', chat_type='group'))
    assert calls['message'] == []


def test_auto_delete_takes_what_is_older_than_the_setting():
    now = time.time_ns()
    hour = 3600 * 10**9
    rows = [(1, now - 2 * hour), (2, now - 30 * hour), (3, now - 50 * hour), (4, now - 10 * 60 * 10**9)]
    to_delete, to_forget = cleanup.due(rows, now, 1)
    assert to_delete == [1, 2]  # message 3 is too old for Telegram: only forgotten
    assert sorted(to_forget) == [1, 2, 3]  # message 4 is younger than one hour: kept
    to_delete, to_forget = cleanup.due(rows, now, 24)
    assert to_delete == [2] and sorted(to_forget) == [2, 3]


def test_without_auto_delete_nothing_is_deleted():
    now = time.time_ns()
    hour = 3600 * 10**9
    to_delete, to_forget = cleanup.due([(1, now - 2 * hour), (3, now - 50 * hour)], now, None)
    assert to_delete == [] and to_forget == [3]  # only records Telegram would no longer delete anyway


def test_auto_delete_is_set_by_the_administrator():
    from open_webui.telegram.settings import BY_KEY, _coerce

    assert BY_KEY['telegram.delete_after_hours'] == ('int:0-47', 24)  # default: one day; 0 = never
    assert _coerce('telegram.delete_after_hours', 0) == 0
    for wrong in (48, 72, -1, 'abc'):  # Telegram lets a bot delete messages younger than 48 hours only
        with pytest.raises(ValueError):
            _coerce('telegram.delete_after_hours', wrong)


def test_tokens_are_checked_and_stored_encrypted():
    token = '123456789:' + 'A' * 35
    assert bots.looks_like_token(token)
    assert not bots.looks_like_token('123:short') and not bots.looks_like_token('abc:' + 'A' * 35)
    stored = bots.encrypt_token(token)
    assert token not in stored and bots.decrypt_token(stored) == token
    assert bots.bot_id_of(token) == '123456789'
    assert 'token' not in _bot().view() and 'token_enc' not in _bot().view()
