"""The users' own bots: reads their Telegram updates, handles commands and buttons, and posts the owner's messages
into the channel they chose.

Each user has an own bot (bots.py): there is no shared bot. One worker of the app reads every bot (a lease in
report_lock), one task per bot; the list of bots is read again every few seconds, so a bot added, removed or given
a new token on the web is picked up without a restart.

Who a bot answers: only the Telegram account linked to its owner (access.answers). Anybody else gets no answer at
all, whatever they send; the only thing read from them is a link code made by the owner on the web (pressing Start
in the t.me link), which emails a 6-digit code to the owner's account, and the link is made only when that code is
entered on the web page that is waiting.

Two-way chat: messages are posted under the owner's name as ordinary channel messages (marked as sent from
Telegram). Like on the web, Knight answers only when called (@Knight typed in Telegram, or a reply to one of its
answers); its answer is sent back to the Telegram chat. What else the channel sends back is the admin's choice
(relay.py). Replying in Telegram to a message the bot relayed writes in that message's thread.

Many users at once: each update is handled in its own task; `telegram.rate_per_minute` messages per user per
minute; sends go through one rate limiter (api.py).
"""

import asyncio
import html
import logging
import time
from typing import Optional

from open_webui.reports.models import Locks
from open_webui.telegram import access, api, ask, relay
from open_webui.telegram import keyboards as kb
from open_webui.telegram.bots import BotModel, Bots
from open_webui.telegram.models import Accounts, MessageMap, Sessions
from open_webui.telegram.settings import get_settings

log = logging.getLogger(__name__)

POLL_LOCK = 'telegram_poll'
# The owner's messages to the bot are not logged for the auto-delete (cleanup.py) for now: only the bot's own messages
# are deleted from the chat. True logs them again, and both are deleted.
DELETE_OWNER_MESSAGES = False
LEASE_SECONDS = 75
REFRESH_SECONDS = 15  # the list of bots is read again this often (and the lease renewed)
POLL_SECONDS = 25
TEXT_LIMIT = 4000
COMMANDS = [
    ('start', 'Bắt đầu / menu chính'),
    ('chat', 'Cuộc trò chuyện mới với Knight (lưu trên web)'),
    ('kenh', 'Chọn kênh để gửi tin (/kenh tên để tìm)'),
    ('caidat', 'Cài đặt, hủy liên kết'),
    ('help', 'Hướng dẫn'),
]
ABOUT = 'Đây là bot riêng của bạn: bot chỉ trả lời Telegram đã liên kết với tài khoản NCS AI của bạn.'
HELP = (
    '<b>Cách dùng bot NCS AI trên Telegram</b>\n'
    f'• {ABOUT}\n'
    f'• <b>{kb.CHAT}</b> (/chat): mở một cuộc trò chuyện mới với Knight (ngoài kênh), lưu trên web. Các câu hỏi '
    'tiếp theo vào cùng cuộc trò chuyện đó; bấm /chat lần nữa để mở cuộc khác.\n'
    f'• Bấm <b>{kb.CHOOSE_CHANNEL}</b> (hoặc gõ /kenh, /kenh tên để tìm) rồi gửi tin nhắn: tin được đăng vào kênh '
    'dưới tên bạn như tin nhắn thường, có nhãn "Gửi từ Telegram".\n'
    f'• Trong kênh: <b>{kb.OVERVIEW}</b>, <b>{kb.OVERDUE}</b>, <b>{kb.MINE}</b> hỏi Knight về tiến độ kênh; '
    f'<b>{kb.EXPORT}</b> gửi về đây file báo cáo tiến độ (PDF / Word / Excel).\n'
    '• Gọi Knight: gõ <code>@k9 câu hỏi</code> hoặc <code>@Knight câu hỏi</code> (trong kênh: hỏi trong kênh, ngoài kênh: hỏi trực tiếp); '
    'gõ riêng <code>@k9</code> thì bot mở ô để gõ câu hỏi. Câu trả lời được gửi về đây. '
    'Trả lời (reply) vào câu trả lời '
    'của Knight để hỏi tiếp trong cùng luồng.\n'
    '• Trả lời (reply) vào một tin bot chuyển từ kênh về: tin của bạn vào đúng luồng của tin đó.\n'
    '• Có thể gửi file hoặc ảnh (tối đa 20 MB), chú thích đi kèm thành nội dung tin.\n'
    '• Lịch sử chat với bot tự xóa sau thời gian quản trị viên cài đặt (mặc định 1 ngày).\n'
    f'• <b>{kb.SETTINGS}</b> (/caidat) để xem tài khoản hoặc hủy liên kết.\n'
    'Bot chỉ làm được những gì tài khoản NCS AI của bạn được phép.'
)
MAIL_MISSING = (
    'Chưa liên kết được: liên kết Telegram cần gửi mã xác nhận qua email, nhưng quản trị viên chưa cấu hình gửi '
    'email. Hãy liên hệ quản trị viên.'
)

STATUS: dict = {}
_tasks: set = set()
_uploading: set = set()  # telegram user ids sending a file

_recent_updates: dict[tuple, None] = {}
_already_told: dict[str, float] = {}


def _seen(bot_id: str, update_id) -> bool:
    """True when this update of this bot was already handled by this worker (kept for the last 5000 updates)."""
    if update_id is None:
        return False
    key = (bot_id, update_id)
    if key in _recent_updates:
        return True
    _recent_updates[key] = None
    while len(_recent_updates) > 5000:
        _recent_updates.pop(next(iter(_recent_updates)))
    return False


UPDATES_PER_READ = 100  # Telegram's getUpdates page size


def _stale(update: dict, reading_since: int, draining: bool) -> bool:
    """Sent while nobody was reading (the app stopped, restarting or being updated): everything is skipped, link
    codes included, and only what is sent once the bot reads again is handled. A message carries its send time;
    a button tap does not, so taps still waiting when reading starts (`draining`) are the old ones."""
    if 'callback_query' in update:
        return draining
    message = update.get('message')
    return bool(message) and (message.get('date') or 0) < reading_since


def _sender_of(update: dict) -> str:
    part = update.get('callback_query') or update.get('message') or {}
    return str((part.get('from') or {}).get('id') or '')


async def _skip_stale(bot: BotModel, token: str, updates: list) -> None:
    """One note to the owner instead of answering what was sent while the bot was stopped (others get nothing)."""
    account = await Accounts.by_user(bot.user_id)
    count = 0
    for update in updates:
        if not access.answers(account, _sender_of(update)):
            continue
        count += 1
        callback = update.get('callback_query')
        if callback:
            try:
                await api.answer_callback(token, callback.get('id', ''))
            except Exception:
                pass  # too old to answer: nothing to do
    if not count:
        return
    log.info('Telegram: bot %s skipped %s stale update(s) of its owner', bot.bot_id, count)
    try:
        await api.send_message(
            token, account.telegram_user_id,
            f'⏸ Bot vừa tạm dừng (cập nhật hoặc khởi động lại) nên đã bỏ qua {count} tin nhắn / thao tác bạn gửi '
            'trong lúc đó. Nếu vẫn cần, hãy gửi hoặc bấm lại.',
        )
    except Exception:
        log.debug('Telegram: could not send the skipped note of bot %s', bot.bot_id, exc_info=True)


def _spawn(coro) -> None:
    task = asyncio.create_task(coro)
    _tasks.add(task)
    task.add_done_callback(_tasks.discard)


async def _base() -> str:
    from open_webui.reports.build import public_url

    return await public_url()


class Ctx:
    """One update: the bot (its token and owner), the chat, the sender, the linked user and the chat session."""

    def __init__(self, app, settings: dict, bot: BotModel, token: str, chat_id, sender: dict):
        self.app = app
        self.settings = settings
        self.bot = bot
        self.token = token
        self.chat_id = chat_id
        self.sender = sender
        self.tg_id = str(sender.get('id'))
        self.account = None
        self.user = None
        self.session = None
        self._request = None

    async def request(self):
        if self._request is None:
            self._request = await access.user_request(self.app, self.user)
        return self._request

    async def send(self, text: str, markup: Optional[dict] = None, **extra) -> Optional[dict]:
        try:
            return await api.send_message(self.token, self.chat_id, text, markup, **extra)
        except api.TelegramError as error:
            if markup and ('url' in str(error).lower() or 'button' in str(error).lower()):
                return await api.send_message(self.token, self.chat_id, text, kb.strip_urls(markup), **extra)
            if api.gone_chat(error):
                log.info('Telegram: chat %s no longer reachable', self.chat_id)
                return None
            raise

    async def edit(self, message_id: int, text: str, markup: Optional[dict] = None) -> None:
        try:
            await api.edit_message(self.token, self.chat_id, message_id, text, markup)
        except api.TelegramError as error:
            if markup and ('url' in str(error).lower() or 'button' in str(error).lower()):
                await api.edit_message(self.token, self.chat_id, message_id, text, kb.strip_urls(markup))
            else:
                raise


# ---------------------------------------------------------------- polling


def _error_text(error: api.TelegramError) -> str:
    if error.code == 401:
        return 'Token không còn dùng được (bot đã bị xóa hoặc token đã đổi ở @BotFather): hãy nhập token mới.'
    if error.code == 409:
        return 'Bot đang được một chương trình khác đọc tin (409 Conflict): mỗi bot chỉ dùng cho NCS AI.'
    return str(error)


async def _poll_bot(app, bot: BotModel) -> None:
    """Read one bot's updates until it is removed or its token changes (the loop then cancels this task)."""
    token = bot.token
    if not token:
        await Bots.set_error(bot.bot_id, 'Không đọc được token đã lưu (khóa bí mật của hệ thống đã đổi): hãy nhập lại token.')
        return
    offset = int(bot.update_offset or 0)
    reading_since, draining = int(time.time()), True  # what waited while nobody read is skipped
    skipped: list = []
    commands_set = False
    while True:
        try:
            if not commands_set:
                await api.set_commands(token, COMMANDS)
                commands_set = True
            updates = await api.get_updates(token, offset, 0 if draining else POLL_SECONDS)
            new_offset = max((int(update.get('update_id', 0)) + 1 for update in updates), default=offset)
            # Saved before handling: an update is handled at most once even if this worker stops. Not saved when the
            # bot was removed or got another token meanwhile: then nothing read with the old token is handled.
            if not await Bots.save_offset(bot.bot_id, new_offset, bot.token_enc):
                log.info('Telegram: bot %s was removed or changed; stops reading', bot.bot_id)
                return
            offset = new_offset
            for update in updates:
                if _seen(bot.bot_id, update.get('update_id')):
                    continue
                if _stale(update, reading_since, draining):
                    skipped.append(update)
                    continue
                _spawn(_handle_update(app, bot, token, update))
            if len(updates) < UPDATES_PER_READ:
                draining = False
            if skipped and not draining:
                _spawn(_skip_stale(bot, token, skipped))
                skipped = []
        except asyncio.CancelledError:
            raise
        except api.TelegramError as error:
            log.warning('Telegram: bot %s: %s', bot.bot_id, error)
            await Bots.set_error(bot.bot_id, _error_text(error))
            await asyncio.sleep(300 if error.code == 401 else 15 if error.code == 409 else 30)
        except Exception:
            log.exception('Telegram: reading bot %s failed', bot.bot_id)
            await asyncio.sleep(30)


async def bot_loop(app) -> None:
    """One worker reads every user's bot (a lease); one task per bot, following the bots saved on the web."""
    lease_id = None
    running: dict[str, tuple[str, asyncio.Task]] = {}  # bot id -> (encrypted token, task)

    def stop(bot_id: str) -> None:
        _token_enc, task = running.pop(bot_id)
        task.cancel()

    log.info('Telegram bot loop started')
    while True:
        try:
            held = await Locks.acquire(POLL_LOCK, LEASE_SECONDS, lease_id)
            if not held:
                lease_id = None
                for bot_id in list(running):
                    stop(bot_id)
                await asyncio.sleep(20)
                continue
            lease_id = held['lease_id']
            bots = {bot.bot_id: bot for bot in await Bots.list()}
            for bot_id, (token_enc, task) in list(running.items()):
                if bot_id not in bots or bots[bot_id].token_enc != token_enc or task.done():
                    stop(bot_id)
            for bot_id, bot in bots.items():
                if bot_id not in running:
                    running[bot_id] = (bot.token_enc, asyncio.create_task(_poll_bot(app, bot)))
            STATUS.update({'bots': len(running), 'last_ok': int(time.time())})
            await Locks.save(POLL_LOCK, lease_id, {'bots': len(running), 'last_ok': int(time.time())})
            await asyncio.sleep(REFRESH_SECONDS)
        except asyncio.CancelledError:
            for bot_id in list(running):
                stop(bot_id)
            # Shutting down: hand the lease back so the next start reads at once instead of waiting it out.
            if lease_id:
                try:
                    await asyncio.shield(Locks.release(POLL_LOCK, lease_id))
                except BaseException:
                    pass
            raise
        except Exception:
            log.exception('Telegram bot loop failed')
            await asyncio.sleep(30)


async def poll_status() -> dict:
    """Last state saved by the worker reading the bots (for the admin page)."""
    from open_webui.internal.db import get_async_db_context
    from open_webui.reports.models import ReportLock

    async with get_async_db_context() as db:
        row = await db.get(ReportLock, POLL_LOCK)
        data = dict(row.data or {}) if row else {}
        data['reading'] = bool(row and row.lease_until and row.lease_until > time.time_ns())
        return data


# ---------------------------------------------------------------- updates


async def _handle_update(app, bot: BotModel, token: str, update: dict) -> None:
    """Only the owner's linked Telegram is answered. From anybody else only a link code of the owner is read."""
    try:
        settings = await get_settings()
        account = await Accounts.by_user(bot.user_id)
        sender = _sender_of(update)
        if 'callback_query' in update:
            if access.answers(account, sender):
                await _on_callback(app, settings, bot, token, update['callback_query'])
            return
        message = update.get('message') or {}
        chat = message.get('chat') or {}
        if chat.get('type') != 'private' or (message.get('from') or {}).get('is_bot'):
            return  # groups are never answered
        if access.answers(account, sender):
            await _on_message(app, settings, bot, token, message)
            return
        text = (message.get('text') or '').strip()
        if text.startswith('/start acc_'):
            ctx = Ctx(app, settings, bot, token, chat['id'], message.get('from') or {})
            if access.rate_ok(f'{bot.bot_id}:{ctx.tg_id}:link', 5):
                await _link_account(ctx, text.split(maxsplit=1)[1][4:] if len(text.split(maxsplit=1)) > 1 else '')
    except Exception:
        log.exception('Telegram: update %s of bot %s not handled', update.get('update_id'), bot.bot_id)


async def _load(ctx: Ctx) -> bool:
    """The owner's account, if it still works and may use Telegram."""
    ctx.account, ctx.user = await access.resolve(ctx.tg_id)
    if not ctx.account or ctx.account.user_id != ctx.bot.user_id:
        return False
    if not ctx.user:
        await ctx.send('Tài khoản NCS AI đã liên kết hiện không dùng được (bị khóa hoặc chưa được duyệt). Liên hệ quản trị viên.')
        return False
    if not await access.can_use_bot(ctx.user):
        await ctx.send('Tài khoản của bạn không còn được dùng Telegram (quản trị viên đã tắt quyền).', kb.remove_keyboard())
        return False
    ctx.session = await Sessions.get(str(ctx.chat_id), ctx.tg_id)
    return True


async def _on_message(app, settings: dict, bot: BotModel, token: str, message: dict) -> None:
    chat = message.get('chat') or {}
    sender = message.get('from') or {}
    if not chat.get('id') or not sender.get('id'):
        return
    text = (message.get('text') or message.get('caption') or '').strip()
    # Only the bot's own messages are auto-deleted for now (cleanup.py): the owner's messages stay in the chat.
    if DELETE_OWNER_MESSAGES:
        await api.remember(token, chat['id'], message)
    if not bot.started:
        await Bots.mark_started(bot.bot_id)
    ctx = Ctx(app, settings, bot, token, chat['id'], sender)
    if not access.rate_ok(ctx.tg_id, settings['telegram.rate_per_minute']):
        if access.rate_ok(f'{ctx.tg_id}:warned', 1):
            await ctx.send('Bạn gửi hơi nhanh, đợi một chút rồi gửi lại nhé.')
        return

    if text.startswith('/start'):
        code = text.split(maxsplit=1)[1].strip() if len(text.split(maxsplit=1)) > 1 else ''
        if code.startswith('acc_'):
            await _link_account(ctx, code[4:])
            return
        if await _load(ctx):
            await _welcome(ctx)
        return

    if not await _load(ctx):
        return
    await Accounts.touch(ctx.tg_id, sender.get('username') or '', _display(sender))

    command = text.split()[0].split('@')[0].lower() if text.startswith('/') else ''
    if command == '/help':
        await ctx.send(HELP, _keyboard(ctx))
        return
    if command == '/caidat' or text == kb.SETTINGS:
        await _settings(ctx)
        return
    if not await access.can_ask(ctx.user, settings):
        await ctx.send(
            'Quản trị viên chưa bật hỏi Knight và gửi tin nhắn vào kênh từ Telegram. Bot vẫn gửi nhắc việc và báo cáo cho bạn.',
            kb.remove_keyboard(),
        )
        return
    if command == '/kenh' or text in (kb.CHOOSE_CHANNEL, kb.CHANGE_CHANNEL, *kb.OLD_BUTTONS):
        query = text.split(maxsplit=1)[1] if command == '/kenh' and len(text.split(maxsplit=1)) > 1 else ''
        await _pick_channel(ctx, 0, query)
        return
    if command in ('/chat', '/hoi', '/moi') or text == kb.CHAT or text in kb.OLD_CHAT_BUTTONS:
        await _new_chat(ctx)
        return
    question = ask.k9_question(text)
    replied = message.get('reply_to_message') or {}
    prompt_id = (ctx.session.data or {}).get('k9_prompt')
    if question is None and prompt_id and replied.get('message_id') == prompt_id and text and not command:
        question = text  # the answer to the bot's "Câu hỏi cho Knight?" (sent after a bare @k9)
    if question is not None:
        channel = await _current_channel(ctx)
        data = dict(ctx.session.data or {})
        data.pop('k9_prompt', None)
        if not question:
            # A bare @k9: ask for the question in a reply box.
            sent = await ctx.send('💬 Câu hỏi cho Knight?' + (f' (trong <b>#{html.escape(channel.name)}</b>)' if channel else ''),
                                  {'force_reply': True, 'input_field_placeholder': 'Gõ câu hỏi cho Knight…'})
            if sent and sent.get('message_id'):
                data['k9_prompt'] = sent['message_id']
            ctx.session.data = data
            await Sessions.save(ctx.session)
            return
        ctx.session.data = data
        await Sessions.save(ctx.session)
        if channel:
            await _ask_channel_ai(ctx, channel, question)
        else:
            await _ask_direct(ctx, message, question)
        return
    if command:
        await ctx.send('Không có lệnh này. Dùng /chat để chat với Knight, /kenh để chọn kênh, /caidat để cài đặt, '
                       '/help để xem hướng dẫn.', _keyboard(ctx))
        return
    if text in kb.PRESETS or text == kb.EXPORT:
        channel = await _current_channel(ctx)
        if not channel:
            await ctx.send(f'Nút này dùng trong một kênh: bấm <b>{kb.CHOOSE_CHANNEL}</b> trước.', _keyboard(ctx))
        elif text == kb.EXPORT:
            await ctx.send(f'Xuất báo cáo tiến độ của <b>#{html.escape(channel.name)}</b> ra file nào?', kb.export_formats())
        else:
            await _ask_channel_ai(ctx, channel, kb.PRESETS[text])
        return

    replied = await _replied_chat(ctx, message)
    channel, parent_id, reply_to_id = (None, None, None) if replied else await _target(ctx, message)
    if channel is False:
        return
    if not channel:
        await _ask_direct(ctx, message, text)
        return

    files = []
    if message.get('document') or message.get('photo'):
        if ctx.tg_id in _uploading:
            await ctx.send('⏳ Đang nhận file trước của bạn, gửi lại sau ít phút nhé.')
            return
        _uploading.add(ctx.tg_id)
        try:
            entry = await _receive_file(ctx, message, channel.id)
        finally:
            _uploading.discard(ctx.tg_id)
        if not entry:
            return
        files.append(entry)
    if not text and not files:
        await ctx.send('Bot chỉ chuyển được tin nhắn chữ, file hoặc ảnh vào kênh.', _keyboard(ctx))
        return
    if len(text) > TEXT_LIMIT:
        await ctx.send(f'Tin nhắn dài quá ({len(text)} ký tự). Rút gọn dưới {TEXT_LIMIT} ký tự, hoặc gửi nội dung dạng file.')
        return
    request = await ctx.request()
    entities = message.get('entities') or message.get('caption_entities') or []
    models = await ask.allowed_models(request, ctx.user)
    content, called = ask.mention_models(text, entities, models) if entities else (text, 0)
    content, called_k9 = ask.call_k9(content, ask.knight_call(models))
    called += called_k9
    if (called or await _replies_to_ai(reply_to_id)) and not await _ai_allowed(ctx):
        return
    try:
        posted = await ask.post_to_channel(request, ctx.user, channel, content, files, parent_id, reply_to_id)
        answers = await ask.answer_in_channel(request, channel, posted, ctx.user)
    except Exception as error:
        detail = getattr(error, 'detail', None) or str(error)
        log.warning('Telegram: posting into channel %s failed for %s: %s', channel.id, ctx.user.id, detail)
        await ctx.send(f'⚠️ Không gửi được vào #{html.escape(channel.name)}: {html.escape(str(detail))}', _keyboard(ctx))
        return
    data = dict(ctx.session.data or {})
    data['recent'] = [channel.id, *[i for i in data.get('recent', []) if i != channel.id]][:4]
    ctx.session.data = data
    await Sessions.save(ctx.session)
    where = f'<b>#{html.escape(channel.name)}</b>' + (' (trong luồng)' if parent_id else '')
    if answers:
        follow = settings['telegram.relay'] != 'off'
        await ctx.send(f'✅ Đã gửi vào {where}. ' + ('Knight đang trả lời…' if follow else 'Knight trả lời trong kênh trên web.'), _keyboard(ctx))
        for answer in answers:
            relay.asked_from_telegram(answer['message_id'], ctx.user.id)
            if follow:
                _spawn(_send_answer(ctx, channel, answer['message_id']))
        return
    if called:
        await ctx.send(f'✅ Đã gửi vào {where}, nhưng AI không trả lời được trong kênh này (model không còn quyền dùng?).', _keyboard(ctx))
        return
    await ctx.send(f'✅ Đã gửi vào {where}.', _keyboard(ctx))


async def _target(ctx: Ctx, message: dict):
    """Where the message goes: replying to a message the bot relayed -> that message's channel and thread; else the
    channel chosen in the bot. Returns (channel, parent_id, reply_to_id); channel False when the user was told why."""
    replied = message.get('reply_to_message') or {}
    if replied.get('message_id'):
        mapped = await MessageMap.get(ctx.bot.bot_id, str(ctx.chat_id), int(replied['message_id']))
        if mapped and mapped.target == 'channel':
            channel = await ask.get_channel_for(ctx.user, mapped.target_id, ctx.settings)
            if not channel:
                await ctx.send('Bạn không còn gửi được vào kênh của tin này.', _keyboard(ctx))
                return False, None, None
            return channel, mapped.thread_id or mapped.message_id, mapped.message_id
    in_channel = ctx.session.mode == 'channel' and bool(ctx.session.channel_id)
    channel = await _current_channel(ctx)
    # A message for a channel the user can no longer use was not meant for Knight: told, not asked directly.
    return (False if in_channel and not channel else channel), None, None


async def _send_answer(ctx: Ctx, channel, answer_id: str) -> None:
    """Follow an answer of Knight to the user's message and send it here once complete, with its files (an
    exported report)."""
    try:
        await api.chat_action(ctx.token, ctx.chat_id, 'typing')
        done = await relay.follow_answer(answer_id, channel.id, ctx.settings['telegram.answer_minutes'])
        if not done:
            await ctx.send(f'⌛ Knight chưa trả lời xong trong #{html.escape(channel.name)}. Xem câu trả lời trên web.')
            return
        error = (done.meta or {}).get('error') or (done.data or {}).get('error')
        if error and not (done.content or '').strip():
            await ctx.send(f'⚠️ Knight không trả lời được: {html.escape(str(error)[:300])}')
            return
        author = (done.meta or {}).get('model_name') or (done.meta or {}).get('model_id') or 'AI'
        await relay.deliver(ctx.user.id, channel, done, author, True)
        await _send_files(ctx, (done.data or {}).get('files') or [])
    except Exception:
        log.exception('Telegram: sending the answer %s failed', answer_id)


async def _send_files(ctx: Ctx, entries: list) -> None:
    """The files of an answer (a report exported to PDF / Word / Excel), as documents in this chat."""
    for entry in entries[:10]:
        name = entry.get('name') or (entry.get('file') or {}).get('filename') or 'file'
        try:
            got = await ask.readable_file(ctx.user, entry)
            if not got:
                continue
            name, data, content_type = got
            if len(data) > api.UPLOAD_LIMIT:
                await ctx.send(f'📎 {html.escape(name)} lớn hơn 50 MB, tải trên web.')
                continue
            await api.chat_action(ctx.token, ctx.chat_id, 'upload_document')
            await api.send_document(ctx.token, ctx.chat_id, name, data, content_type, f'📎 {html.escape(name)}')
        except Exception as error:
            log.warning('Telegram: sending a file failed: %s', error)
            await ctx.send(f'Không gửi được file {html.escape(name)}: {html.escape(str(error))}')


async def _ai_allowed(ctx: Ctx) -> bool:
    """One more question to the AI from Telegram today (telegram.ai_per_day, 0: no limit), counted per account in
    the chat session and reset every day (Vietnam time). Says so and returns False when today's questions are used."""
    import datetime as dt

    limit = ctx.settings.get('telegram.ai_per_day', 0)
    if not limit:
        return True
    today = dt.datetime.now(dt.timezone(dt.timedelta(hours=7))).strftime('%Y-%m-%d')
    data = dict(ctx.session.data or {})
    used = data.get('ai_count', 0) if data.get('ai_day') == today else 0
    if used >= limit:
        await ctx.send(f'⛔ Bạn đã dùng hết {limit} lượt hỏi AI hôm nay qua Telegram. Hỏi tiếp trên giao diện web, '
                       'hoặc thử lại vào ngày mai.', _keyboard(ctx))
        return False
    data['ai_day'], data['ai_count'] = today, used + 1
    ctx.session.data = data
    await Sessions.save(ctx.session)
    return True


async def _replies_to_ai(message_id: Optional[str]) -> bool:
    """The message answers an answer of the AI: a reply to it calls the AI again, as on the web."""
    if not message_id:
        return False
    from open_webui.models.messages import Messages

    replied = await Messages.get_message_by_id(message_id)
    return bool(replied and (replied.meta or {}).get('model_id'))


async def _ask_channel_ai(ctx: Ctx, channel, question: str) -> None:
    """A button that asks the AI in the channel (overview, overdue, my work, export): posted in the channel with the
    AI called, as if the user typed @Knight; the answer comes back here."""
    if not await _ai_allowed(ctx):
        return
    request = await ctx.request()
    call = ask.knight_call(await ask.allowed_models(request, ctx.user))
    if not call:
        await ctx.send('Bạn chưa được dùng model nào. Liên hệ quản trị viên.', _keyboard(ctx))
        return
    try:
        posted = await ask.post_to_channel(request, ctx.user, channel, f'{call} {question}')
        answers = await ask.answer_in_channel(request, channel, posted, ctx.user)
    except Exception as error:
        detail = getattr(error, 'detail', None) or str(error)
        await ctx.send(f'⚠️ Không gửi được vào #{html.escape(channel.name)}: {html.escape(str(detail))}', _keyboard(ctx))
        return
    if not answers:
        await ctx.send(f'⚠️ AI không trả lời được trong #{html.escape(channel.name)}.', _keyboard(ctx))
        return
    await ctx.send(f'✅ Đã hỏi Knight trong <b>#{html.escape(channel.name)}</b>, đang trả lời…', _keyboard(ctx))
    for answer in answers:
        relay.asked_from_telegram(answer['message_id'], ctx.user.id)
        _spawn(_send_answer(ctx, channel, answer['message_id']))


# ---------------------------------------------------------------- asking directly (outside channels)

_asking: set = set()  # telegram user ids with a direct question being answered


async def _new_chat(ctx: Ctx) -> None:
    """/chat: leave the channel and start a new conversation with Knight; the next question creates it on the web
    and the questions after it go into the same conversation, until /chat is pressed again."""
    ctx.session.mode, ctx.session.channel_id = 'direct', None
    data = dict(ctx.session.data or {})
    data.pop('channel_name', None)
    ctx.session.data = data
    ctx.session.chat_ref, ctx.session.last_message_id = None, None
    await Sessions.save(ctx.session)
    await ctx.send(
        '💬 Cuộc trò chuyện mới với Knight. Gõ câu hỏi: cuộc trò chuyện được lưu trên web, các câu hỏi tiếp theo vào '
        f'cùng cuộc này. Bấm /chat lần nữa để mở cuộc khác, <b>{kb.CHOOSE_CHANNEL}</b> để gửi tin vào kênh.',
        kb.main_keyboard())


async def _replied_chat(ctx: Ctx, message: dict) -> bool:
    """A reply to a direct answer continues that conversation, however long ago it was."""
    replied = message.get('reply_to_message') or {}
    if not replied.get('message_id'):
        return False
    mapped = await MessageMap.get(ctx.bot.bot_id, str(ctx.chat_id), int(replied['message_id']))
    if not mapped or mapped.target != 'chat':
        return False
    from open_webui.models.chats import Chats

    if not await Chats.get_chat_by_id_and_user_id(mapped.target_id, ctx.user.id):
        return False
    ctx.session.chat_ref, ctx.session.last_message_id = mapped.target_id, mapped.message_id
    ctx.session.updated_at = time.time_ns()
    return True


async def _ask_direct(ctx: Ctx, message: dict, text: str) -> None:
    """Ask Knight outside any channel and send the answer here when it is written."""
    if ctx.tg_id in _asking:
        await ctx.send('⏳ Knight đang trả lời câu trước, đợi xong rồi hỏi tiếp nhé.')
        return
    if not await _ai_allowed(ctx):
        return
    _asking.add(ctx.tg_id)
    try:
        files = []
        if message.get('document') or message.get('photo'):
            entry = await _receive_file(ctx, message, None)
            if not entry:
                return
            files.append(entry)
        if not text and not files:
            await ctx.send('Hãy gửi câu hỏi bằng chữ, hoặc gửi file / ảnh kèm câu hỏi.', _keyboard(ctx))
            return
        if len(text) > TEXT_LIMIT:
            await ctx.send(f'Câu hỏi dài quá ({len(text)} ký tự). Rút gọn dưới {TEXT_LIMIT} ký tự, hoặc gửi dạng file.')
            return
        request = await ctx.request()
        models = await ask.allowed_models(request, ctx.user)
        model_id = ask.default_model_id(ctx.user, models, ctx.session.model_id)
        if not model_id:
            await ctx.send('Bạn chưa được dùng model nào. Liên hệ quản trị viên.')
            return
        name = next((m.get('name') or m['id'] for m in models if m['id'] == model_id), model_id)
        header = f'💬 <b>{html.escape(name)}</b>'
        progress = await ctx.send(f'{header}\n⏳ Đang trả lời…')
        try:
            handle = await ask.ask_direct(ctx.app, request, ctx.user, ctx.session, model_id, text or 'Xem file đính kèm.', files)
        except Exception as error:
            detail = getattr(error, 'detail', None) or str(error)
            log.warning('Telegram: asking directly failed for %s: %s', ctx.user.id, detail)
            await ctx.send(f'⚠️ Không hỏi được: {html.escape(str(detail))}')
            return
        ctx.session.chat_ref, ctx.session.last_message_id = handle['chat_id'], handle['message_id']
        await Sessions.save(ctx.session)
        answer = await _wait_direct(ctx, handle, header, progress)
        base = await _base()
        url = f'{base}/c/{handle["chat_id"]}' if base else ''
        if not answer['content'].strip():
            reason = answer['error'] or ('Knight chưa trả lời xong trong thời gian cho phép' if not answer['done'] else 'Knight không trả lời')
            await ctx.send(f'{header}\n⚠️ {html.escape(str(reason))}', kb.open_on_web(url))
            return
        from open_webui.telegram import format as fmt

        parts = fmt.answer_messages(answer['content'], header, ctx.settings['telegram.answer_max_chars'])
        if not answer['done']:
            parts[-1] += '\n\n<i>… câu trả lời còn dài, xem tiếp trên web.</i>'
        if progress:
            try:
                await api.delete_message(ctx.token, ctx.chat_id, progress['message_id'])
            except Exception:
                log.debug('Telegram: could not delete the progress message', exc_info=True)
        for index, part in enumerate(parts):
            sent = await ctx.send(part, kb.open_on_web(url) if index == len(parts) - 1 else None)
            if sent and sent.get('message_id'):
                await MessageMap.add(ctx.bot.bot_id, str(ctx.chat_id), sent['message_id'], 'chat', handle['chat_id'],
                                     handle['message_id'], None, text)
        await _send_files(ctx, answer['files'])
    finally:
        _asking.discard(ctx.tg_id)


async def _wait_direct(ctx: Ctx, handle: dict, header: str, progress: Optional[dict]) -> dict:
    """Wait for the direct answer, keeping 'typing' shown and a progress line updated."""
    deadline = time.monotonic() + ctx.settings['telegram.answer_minutes'] * 60
    started = last_action = last_edit = time.monotonic()
    answer = {'content': '', 'done': False, 'error': None, 'files': []}
    while time.monotonic() < deadline:
        await asyncio.sleep(1.5)
        try:
            answer = await ask.fetch_chat_answer(handle['chat_id'], handle['message_id'])
        except Exception:
            log.debug('Telegram: fetching the direct answer failed', exc_info=True)
            continue
        if answer['done']:
            break
        now = time.monotonic()
        if now - last_action > 5:
            last_action = now
            await api.chat_action(ctx.token, ctx.chat_id)
        if progress and now - last_edit > 15:
            last_edit = now
            try:
                await ctx.edit(progress['message_id'], f'{header}\n⏳ Đang trả lời… {int(now - started)} giây')
            except Exception:
                log.debug('Telegram: progress edit failed', exc_info=True)
    return answer


async def _current_channel(ctx: Ctx):
    """The channel chosen in this chat, if the user may still post in it (else the choice is dropped)."""
    if ctx.session.mode != 'channel' or not ctx.session.channel_id:
        return None
    channel = await ask.get_channel_for(ctx.user, ctx.session.channel_id, ctx.settings)
    if not channel:
        ctx.session.mode, ctx.session.channel_id = 'direct', None
        data = dict(ctx.session.data or {})
        data.pop('channel_name', None)
        ctx.session.data = data
        await Sessions.save(ctx.session)
        await ctx.send('Bạn không còn gửi được vào kênh đã chọn. Hãy chọn kênh khác.', kb.main_keyboard())
    return channel


def _display(sender: dict) -> str:
    return ' '.join(x for x in (sender.get('first_name'), sender.get('last_name')) if x) or sender.get('username') or ''


def _keyboard(ctx: Ctx) -> dict:
    if ctx.session and ctx.session.mode == 'channel' and (ctx.session.data or {}).get('channel_name'):
        return kb.channel_keyboard(ctx.session.data['channel_name'])
    return kb.main_keyboard()


def _intro(ctx: Ctx) -> str:
    name = (ctx.session.data or {}).get('channel_name') if ctx.session and ctx.session.mode == 'channel' else ''
    if name:
        return f'Tin nhắn bạn gửi ở đây sẽ được đăng vào <b>#{html.escape(name)}</b>. Bấm <b>{kb.CHANGE_CHANNEL}</b> để đổi kênh.'
    return ('Gửi câu hỏi để chat với Knight (ngoài kênh; /chat để mở cuộc trò chuyện mới), hoặc bấm '
            f'<b>{kb.CHOOSE_CHANNEL}</b> (/kenh) để gửi tin nhắn vào một kênh.')


async def _welcome(ctx: Ctx) -> None:
    name = html.escape(ctx.user.name or '')
    if not await access.can_ask(ctx.user, ctx.settings):
        await ctx.send(
            f'Chào <b>{name}</b> 👋\n{ABOUT}\nBot gửi nhắc việc và báo cáo cho bạn ở đây. Quản trị viên chưa bật gửi '
            'tin nhắn vào kênh từ Telegram.',
            kb.remove_keyboard(),
        )
        return
    await ctx.send(f'Chào <b>{name}</b> 👋\n{ABOUT}\n{_intro(ctx)}', _keyboard(ctx))


# ---------------------------------------------------------------- linking


async def _link_account(ctx: Ctx, code: str) -> None:
    """Start pressed with a link code from the web, in the owner's own bot: nothing is linked yet. A 6-digit code
    is emailed to the owner's account, and the link is made when it is entered on the web page that is waiting
    (router: /me/link/verify). A code that is not the owner's gets no answer at all."""
    from open_webui.telegram import link_mail
    from open_webui.telegram.models import mask_email

    if not code or len(code) > 64:
        return
    ok, mail_settings = await link_mail.ready()
    status, otp, user_id = (
        await Accounts.request_otp(
            code, ctx.tg_id, str(ctx.chat_id), ctx.sender.get('username') or '', _display(ctx.sender), ctx.bot.user_id
        )
        if ok
        else ('nomail', None, None)
    )
    log.info('Telegram: link code in bot %s from %s: %s', ctx.bot.bot_id, ctx.tg_id, status)
    if status == 'foreign':
        return
    if status == 'nomail':
        await Accounts.link_failed(code, 'mail')
        await ctx.send(MAIL_MISSING)
        return
    if status == 'invalid':
        await ctx.send('Mã liên kết không đúng hoặc đã hết hạn (10 phút). Vào web bấm <b>Liên kết Telegram</b> để bắt đầu lại.')
        return
    if status == 'other':
        await ctx.send('Liên kết này đang được xác nhận cho một Telegram khác. Vào web bấm <b>Liên kết Telegram</b> để bắt đầu lại.')
        return
    if status == 'locked':
        await ctx.send('Đã nhập sai mã xác nhận quá nhiều lần. Vào web bấm <b>Liên kết Telegram</b> để bắt đầu lại.')
        return
    if status == 'already':
        # A link opened again (browser and app both open it, Start pressed twice) is answered once per 10 minutes.
        if time.monotonic() - _already_told.get(ctx.tg_id, -1e9) < 600:
            return
        _already_told[ctx.tg_id] = time.monotonic()
        if await _load(ctx):
            await ctx.send('Telegram này đã liên kết với tài khoản rồi.', _keyboard(ctx))
        return
    user = await access.active_user(user_id) if user_id else None
    if not user:
        await Accounts.link_failed(code, 'account')
        await ctx.send('Tài khoản NCS AI này hiện không dùng được (bị khóa hoặc chưa được duyệt).')
        return
    masked = html.escape(mask_email(user.email or ''))
    if status == 'recent':
        await ctx.send(
            f'Mã xác nhận vừa được gửi tới email <b>{masked}</b>. Kiểm tra hộp thư (cả thư rác) rồi nhập mã trên '
            'trang web NCS AI đang chờ liên kết.'
        )
        return
    telegram_name = f'@{ctx.sender["username"]}' if ctx.sender.get('username') else _display(ctx.sender)
    try:
        await link_mail.send_code(user, otp, telegram_name, mail_settings)
    except Exception as error:
        log.warning('Telegram: link code email to user %s failed: %s', user.id, error)
        await Accounts.link_failed(code, 'send')
        await ctx.send(
            'Không gửi được email mã xác nhận nên chưa liên kết được. Thử lại sau ít phút (vào web bấm '
            '<b>Liên kết Telegram</b>), hoặc liên hệ quản trị viên.'
        )
        return
    await Accounts.otp_sent(code, mask_email(user.email or ''))
    await ctx.send(
        f'📧 Mã xác nhận gồm 6 chữ số đã được gửi tới email <b>{masked}</b> của tài khoản NCS AI.\n'
        'Nhập mã đó trên <b>trang web NCS AI</b> đang chờ liên kết để hoàn tất (không gửi mã vào đây). '
        'Mã có hiệu lực 10 phút.'
    )


async def announce_linked(app, settings: dict, account, chat_id: Optional[str] = None) -> None:
    """The email code was entered on the web: tell the owner's chat with the bot that it is linked now."""
    bot = await Bots.get(account.user_id)
    user = await access.active_user(account.user_id)
    if not bot or not bot.token or not user:
        return
    await Bots.mark_started(bot.bot_id)  # the linked Telegram pressed Start in this bot
    ctx = Ctx(app, settings, bot, bot.token, chat_id or account.telegram_user_id, {'id': account.telegram_user_id})
    ctx.account, ctx.user = account, user
    ctx.session = await Sessions.get(str(ctx.chat_id), ctx.tg_id)
    lines = [f'✅ Đã liên kết với <b>{html.escape(user.name or "")}</b> ({html.escape(user.email or "")}).', ABOUT]
    can_post = await access.can_ask(user, settings)
    if can_post:
        lines.append(_intro(ctx))
    try:
        await ctx.send('\n'.join(lines), _keyboard(ctx) if can_post else kb.remove_keyboard())
    except api.TelegramError as error:
        log.info('Telegram: could not tell chat %s it is linked: %s', ctx.chat_id, error)


# ---------------------------------------------------------------- channels and menus


async def _pick_channel(ctx: Ctx, page: int, query: str = '', edit_id: Optional[int] = None) -> None:
    channels = await ask.user_channels(ctx.user, ctx.settings)
    if query:
        needle = query.lower().lstrip('#')
        channels = [c for c in channels if needle in (c.name or '').lower()]
    if not channels:
        await ctx.send('Không tìm thấy kênh nào bạn được gửi tin.' if query else 'Bạn chưa ở kênh nào có thể gửi tin.', _keyboard(ctx))
        return
    by_id = {c.id: c for c in channels}
    recent = [by_id[i] for i in (ctx.session.data or {}).get('recent', []) if i in by_id] if not query else []
    text = 'Chọn kênh để gửi tin nhắn' + (f' (lọc "{html.escape(query)}")' if query else ' — gõ <code>/kenh tên</code> để tìm') + ':'
    markup = kb.channel_picker(channels, recent, page)
    if edit_id:
        await ctx.edit(edit_id, text, markup)
    else:
        await ctx.send(text, markup)


async def _choose_channel(ctx: Ctx, channel_id: str) -> None:
    channel = await ask.get_channel_for(ctx.user, channel_id, ctx.settings)
    if not channel:
        await ctx.send('Bạn không còn gửi được tin vào kênh này.', _keyboard(ctx))
        return
    data = dict(ctx.session.data or {})
    data['recent'] = [channel.id, *[i for i in data.get('recent', []) if i != channel.id]][:4]
    data['channel_name'] = channel.name
    ctx.session.data = data
    ctx.session.mode = 'channel'
    ctx.session.channel_id = channel.id
    await Sessions.save(ctx.session)
    await ctx.send(
        f'📁 Đang gửi vào <b>#{html.escape(channel.name)}</b>.\n'
        'Tin nhắn, file và ảnh bạn gửi ở đây được đăng vào kênh dưới tên bạn như tin nhắn thường (có nhãn "Gửi từ '
        'Telegram"). Gọi Knight: gõ <code>@k9 câu hỏi</code> hoặc <code>@Knight câu hỏi</code> trong tin; '
        'câu trả lời được gửi về đây.',
        kb.channel_keyboard(channel.name),
    )


def _duration(hours: int) -> str:
    return f'{hours // 24} ngày' if hours % 24 == 0 else f'{hours} giờ'


async def _settings(ctx: Ctx) -> None:
    can_post = await access.can_ask(ctx.user, ctx.settings)
    lines = ['<b>⚙️ Cài đặt</b>', f'Tài khoản: {html.escape(ctx.user.name or "")} ({html.escape(ctx.user.email or "")})']
    if can_post and ctx.session.mode == 'channel' and (ctx.session.data or {}).get('channel_name'):
        lines.append(f'Đang gửi vào: #{html.escape(ctx.session.data["channel_name"])}')
    hours = ctx.settings.get('telegram.delete_after_hours') or 0
    lines.append(f'Lịch sử chat tự xóa sau {_duration(hours)} (quản trị viên cài đặt).' if hours else 'Không tự xóa lịch sử chat.')
    await ctx.send('\n'.join(lines), kb.settings_menu(can_post))


# ---------------------------------------------------------------- callbacks


async def _on_callback(app, settings: dict, bot: BotModel, token: str, callback: dict) -> None:
    sender = callback.get('from') or {}
    message = callback.get('message') or {}
    chat = message.get('chat') or {}
    data = callback.get('data') or ''
    if chat.get('type') != 'private' or not sender.get('id'):
        await api.answer_callback(token, callback.get('id', ''))
        return
    ctx = Ctx(app, settings, bot, token, chat['id'], sender)
    if not access.rate_ok(f'{ctx.tg_id}:buttons', 60):
        await api.answer_callback(token, callback.get('id', ''), 'Bạn bấm hơi nhanh, đợi một chút nhé.')
        return
    if not await _load(ctx):
        await api.answer_callback(token, callback.get('id', ''))
        return
    answered = False

    async def note(text: str = '', alert: bool = False):
        nonlocal answered
        if not answered:
            answered = True
            await api.answer_callback(token, callback.get('id', ''), text, alert)

    try:
        if data == 'noop':
            return
        if data == 'help':
            await note()
            await ctx.send(HELP, _keyboard(ctx))
            return
        if data.startswith('unl'):
            await note()
            if data == 'unl':
                await ctx.send('Hủy liên kết Telegram với tài khoản NCS AI? Bot sẽ không nhận lệnh của bạn nữa.', kb.confirm_unlink())
            elif data == 'unl:yes':
                await Accounts.unlink_user(ctx.user.id)
                log.info('Telegram: account %s unlinked by the user', ctx.tg_id)
                await ctx.send('Đã hủy liên kết. Muốn dùng lại, vào web bấm <b>Liên kết Telegram</b>.', kb.remove_keyboard())
            else:
                await ctx.send('Đã giữ liên kết.', _keyboard(ctx))
            return
        if data.startswith('exp:'):
            kind = data[4:]
            channel = await _current_channel(ctx) if await access.can_ask(ctx.user, settings) else None
            if kind not in kb.EXPORT_FORMATS or not channel:
                await note('Chọn lại kênh rồi bấm Xuất báo cáo.', True)
                return
            await note(f'Đang lập báo cáo {kb.EXPORT_FORMATS[kind]}…')
            await _ask_channel_ai(ctx, channel, kb.EXPORT_QUESTION.format(label=kb.EXPORT_FORMATS[kind]))
            return
        if data.startswith('chp:') or data.startswith('ch:'):
            if not await access.can_ask(ctx.user, settings):
                await note('Quản trị viên chưa bật gửi tin vào kênh từ Telegram', True)
                return
            await note()
            if data.startswith('chp:'):
                page = data[4:]
                await _pick_channel(ctx, int(page) if page.isdigit() else 0, edit_id=message.get('message_id'))
            else:
                await _choose_channel(ctx, data[3:])
            return
        await note('Nút này không còn dùng được.', True)
    finally:
        if not answered:
            await api.answer_callback(token, callback.get('id', ''))


# ---------------------------------------------------------------- files


async def _receive_file(ctx: Ctx, message: dict, channel_id: str) -> Optional[dict]:
    """A file or photo sent to the bot, stored like an upload in the channel on the web."""
    if message.get('photo'):
        photo = max(message['photo'], key=lambda p: p.get('file_size') or 0)
        file_id, name, content_type, size = photo['file_id'], f'anh-{int(time.time())}.jpg', 'image/jpeg', photo.get('file_size') or 0
    else:
        document = message['document']
        file_id = document['file_id']
        name = (document.get('file_name') or f'file-{int(time.time())}')[:200]
        content_type = document.get('mime_type') or 'application/octet-stream'
        size = document.get('file_size') or 0
    if size > api.DOWNLOAD_LIMIT:
        await ctx.send('File lớn hơn 20 MB: Telegram không cho bot tải. Hãy tải lên trên web.')
        return None
    await api.chat_action(ctx.token, ctx.chat_id, 'upload_document')
    try:
        data = await api.download_file(ctx.token, file_id)
        return await ask.save_upload(await ctx.request(), ctx.user, name, data, content_type, channel_id)
    except Exception as error:
        log.warning('Telegram: receiving a file failed', exc_info=True)
        # HTTP errors of the upload (type not allowed, too large) are written for users; others are internal.
        detail = getattr(error, 'detail', None) or (str(error) if isinstance(error, ValueError) else 'lỗi khi lưu hoặc đọc file')
        await ctx.send(f'Không nhận được file: {html.escape(str(detail))}')
        return None
