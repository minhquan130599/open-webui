"""Chatting with channels from Telegram as the linked user, through the same code paths as the web.

A message sent to the bot is posted into the channel the user chose (or, when it replies to a relayed message,
into that message's thread), under the user's name, as an ordinary message (meta.source = 'telegram' so the web
shows where it came from). Like on the web, the AI answers only when the message calls a model (@Knight) or replies
to an answer of the AI. A model is called with Telegram's own mention entity (@Knight typed in Telegram) whose name
is a model the user may use; any other text is left as it is. Permissions are the web's: channel write access
checked by new_message_handler, models filtered for the user.
"""

import io
import logging
from typing import Optional

from open_webui.models.users import UserModel

log = logging.getLogger(__name__)


# ---------------------------------------------------------------- models


async def allowed_models(request, user: UserModel) -> list[dict]:
    """Models the user may call (the web's filter), without hidden ones and terminal agents."""
    from open_webui.utils.models import get_all_models, get_filtered_models

    models = await get_filtered_models(await get_all_models(request, user=user), user)
    out = []
    for model in models:
        meta = (model.get('info') or {}).get('meta') or {}
        if meta.get('hidden') or str(model.get('id', '')).startswith('agent:') or model.get('arena'):
            continue
        out.append(model)
    return out


def _utf16_to_index(text: str, offset: int) -> int:
    """Telegram counts entity offsets in UTF-16 code units; Python indexes code points."""
    units = 0
    for index, char in enumerate(text):
        if units >= offset:
            return index
        units += 2 if ord(char) > 0xFFFF else 1
    return len(text)


def _key(name: str) -> str:
    return ''.join((name or '').split()).lower()


def mention_models(text: str, entities: list, models: list[dict]) -> tuple[str, int]:
    """Telegram's mention entities (@Knight) that name a model the user may use become the web's model mention
    (<@M:id|Name>), so the channel answers as when the model is called on the web. Returns (text, models called)."""
    by_name: dict[str, dict] = {}
    for model in models:
        for name in (model.get('id'), model.get('name')):
            if name:
                by_name.setdefault(_key(name), model)
    spans = []
    for entity in entities or []:
        if entity.get('type') != 'mention':
            continue
        start = _utf16_to_index(text, int(entity.get('offset', 0)))
        end = _utf16_to_index(text, int(entity.get('offset', 0)) + int(entity.get('length', 0)))
        model = by_name.get(_key(text[start:end].lstrip('@')))
        if model:
            spans.append((start, end, model))
    for start, end, model in sorted(spans, key=lambda span: span[0], reverse=True):
        name = (model.get('name') or model['id']).replace('|', ' ').replace('>', ' ')
        text = f'{text[:start]}<@M:{model["id"]}|{name}>{text[end:]}'
    return text, len(spans)


# ---------------------------------------------------------------- channels


async def can_post(user: UserModel, channel) -> bool:
    from open_webui.models.channels import Channels
    from open_webui.routers.channels import channel_has_access

    if not channel or channel.archived_at:
        return False
    if channel.type in ('group', 'dm'):
        return await Channels.is_user_channel_member(channel.id, user.id)
    return user.role == 'admin' or await channel_has_access(user.id, channel, permission='write', strict=False)


async def channels_enabled_for(user: UserModel) -> bool:
    from open_webui.models.config import Config
    from open_webui.utils.access_control import has_permission

    if not await Config.get('channels.enable'):
        return False
    return user.role == 'admin' or await has_permission(user.id, 'features.channels', await Config.get('user.permissions'))


async def user_channels(user: UserModel, settings: dict) -> list:
    """Channels the user can ask in (like the sidebar, write access), most recently active first."""
    from open_webui.models.channels import Channels
    from open_webui.models.messages import Messages

    if not await channels_enabled_for(user):
        return []
    blocked = set(settings.get('telegram.blocked_channels') or [])
    out = []
    for channel in await Channels.get_channels_by_user_id(user.id):
        if channel.id in blocked or channel.type == 'dm':
            continue
        if await can_post(user, channel):
            out.append(channel)
    times = await Messages.get_last_message_times_by_channel_ids([c.id for c in out]) if out else {}
    out.sort(key=lambda c: times.get(c.id) or c.updated_at or 0, reverse=True)
    return out


async def get_channel_for(user: UserModel, channel_id: str, settings: dict):
    """The channel if the user may still ask in it from Telegram, else None."""
    from open_webui.models.channels import Channels

    if not channel_id or channel_id in set(settings.get('telegram.blocked_channels') or []):
        return None
    if not await channels_enabled_for(user):
        return None
    channel = await Channels.get_channel_by_id(channel_id)
    return channel if channel and channel.type != 'dm' and await can_post(user, channel) else None


# ---------------------------------------------------------------- files from Telegram


def failed_file_message(data: dict) -> str:
    """Why a file could not be taken: its text was read (so the processing after it failed, e.g. the embedding
    server) or not (the file itself)."""
    if (data.get('content') or '').strip():
        return ('Đã đọc được nội dung file nhưng máy chủ xử lý tài liệu (embedding) đang lỗi nên chưa nhận được file. '
                'Hãy báo quản trị viên kiểm tra cấu hình Embedding, rồi gửi lại file.')
    return ('Không đọc được nội dung file (file hỏng, bị khóa mật khẩu hoặc định dạng chưa hỗ trợ). '
            'Hãy kiểm tra file rồi gửi lại.')


async def save_upload(request, user: UserModel, name: str, data: bytes, content_type: str, channel_id: Optional[str] = None) -> dict:
    """A file sent to the bot, stored and processed like an upload on the web; returns the message file entry."""
    from fastapi import UploadFile

    from open_webui.routers.files import upload_file_handler

    metadata = {'channel_id': channel_id} if channel_id else {}
    item = await upload_file_handler(
        request,
        file=UploadFile(file=io.BytesIO(data), filename=name, headers={'content-type': content_type}),
        metadata=metadata,
        process=True,
        process_in_background=False,
        user=user,
    )
    # The handler returns the file as a dict when it processed it, as a model otherwise.
    file = item if isinstance(item, dict) else (item.model_dump() if item else None)
    if not file or not file.get('id'):
        raise ValueError('Không lưu được file')
    file.pop('status', None)
    file_id = file['id']
    # Processed now (not in the background): a file that could not be read is reported to the sender instead of
    # being handed to the AI, which would only find it empty.
    from open_webui.models.files import Files

    stored = await Files.get_file_by_id(file_id)
    if stored and (stored.data or {}).get('status') == 'failed':
        log.warning('Telegram: file %s could not be processed: %s', file_id, (stored.data or {}).get('error'))
        raise ValueError(failed_file_message(stored.data or {}))
    meta = file.get('meta') or {}
    # The same entry as an upload on the web (MessageInput): the chat pipeline reads the processed file from it.
    return {
        'type': 'file',  # images too: the pipeline recognises them by content type, as for web uploads
        'file': file,
        'id': file_id,
        'url': file_id,
        'name': name,
        'size': len(data),
        'collection_name': meta.get('collection_name') or file.get('collection_name'),
        'content_type': meta.get('content_type') or content_type,
        'status': 'uploaded',
    }


# ---------------------------------------------------------------- posting


async def post_to_channel(request, user: UserModel, channel, text: str, files: Optional[list] = None,
                          parent_id: Optional[str] = None, reply_to_id: Optional[str] = None):
    """Post the message in the channel (or a thread of it) under the user's name; members are notified like for a
    message written on the web. The AI is not started here (answer_in_channel)."""
    from open_webui.models.channels import Channels
    from open_webui.models.messages import MessageForm
    from open_webui.routers.channels import check_channels_access, new_message_handler, send_notification
    from open_webui.socket.main import get_user_ids_from_room

    await check_channels_access(request, user)
    form = MessageForm(
        content=text, parent_id=parent_id, reply_to_id=reply_to_id,
        data={'files': files} if files else {}, meta={'source': 'telegram'},
    )
    message, channel = await new_message_handler(request, channel.id, form, user, None)
    for file in files or []:
        try:
            await Channels.set_file_message_id_in_channel_by_id(channel.id, file.get('id', ''), message.id)
        except Exception:
            log.debug('Telegram: could not link a file to its channel message', exc_info=True)
    try:
        await send_notification(request, channel, message, await get_user_ids_from_room(f'channel:{channel.id}'))
    except Exception:
        log.debug('Telegram: channel notification failed', exc_info=True)
    return message


async def answer_in_channel(request, channel, message, user: UserModel) -> list[dict]:
    """Start the answers of the models the message calls (or of the model it replies to), exactly like the web.
    Returns one entry per answer started: {'message_id', 'thread_id', 'task_ids'}; empty when nothing is called."""
    from open_webui.routers.channels import model_response_handler

    collected: list = []
    await model_response_handler(request, channel, message, user, collect=collected)
    return collected


K9_NAMES = ('@k9', '@knight')  # the words that call Knight in a message


def k9_question(text: str) -> Optional[str]:
    """The question when the message starts with @k9 or @knight; '' when nothing follows; None otherwise."""
    parts = (text or '').strip().split(maxsplit=1)
    if not parts or parts[0].lower().rstrip(',:') not in K9_NAMES:
        return None
    return parts[1].strip() if len(parts) > 1 else ''


def call_k9(text: str, call: str) -> tuple[str, int]:
    """Each word "@k9" or "@knight" left in a channel message becomes the mention that calls the AI (Telegram has no
    account @k9, so it is not a mention entity). Returns (text, times called)."""
    total = 0
    if call:
        for name in K9_NAMES:
            text, n = _replace_word(text, name, call)
            total += n
    return text, total


def _replace_word(text: str, word: str, call: str) -> tuple[str, int]:
    out, count, i, lower = [], 0, 0, text.lower()
    while True:
        j = lower.find(word, i)
        if j < 0:
            out.append(text[i:])
            break
        end = j + len(word)
        before_ok = j == 0 or text[j - 1].isspace()
        after_ok = end == len(text) or not (text[end].isalnum() or text[end] == '_')
        if before_ok and after_ok:
            out.append(text[i:j] + call)
            count += 1
        else:
            out.append(text[i:end])
        i = end
    return ''.join(out), count


def knight_call(models: list[dict]) -> str:
    """The mention that calls the AI in a channel message, for the buttons that ask it (overview, export): Knight
    when the user may use it, else the first model the user may use; '' when none."""
    model = next((m for m in models if _is_knight(m)), None) or (models[0] if models else None)
    if not model:
        return ''
    name = (model.get('name') or model['id']).replace('|', ' ').replace('>', ' ')
    return f'<@M:{model["id"]}|{name}>'


def _is_knight(model: dict) -> bool:
    return (model.get('name') or model.get('id') or '').strip().lower() == 'knight'


# ---------------------------------------------------------------- asking directly (outside channels)

def default_model_id(user: UserModel, models: list[dict], chosen: Optional[str] = None) -> Optional[str]:
    """The model to ask directly: the one chosen in the bot, the user's default on the web, Knight, the first one."""
    ids = [m['id'] for m in models]
    ui = (user.settings.ui or {}) if getattr(user, 'settings', None) else {}
    knight = next((m['id'] for m in models if _is_knight(m)), None)
    for candidate in (chosen, *(ui.get('models') or []), knight):
        if candidate and candidate in ids:
            return candidate
    return ids[0] if ids else None


def _history(messages_map: dict, last_id: Optional[str]) -> list[dict]:
    """The conversation up to `last_id` (oldest first) as chat-completion messages."""
    from open_webui.telegram import format as fmt

    chain, seen, current = [], set(), last_id
    while current and current in messages_map and current not in seen:
        seen.add(current)
        chain.append(messages_map[current])
        current = messages_map[current].get('parentId')
    out = []
    for message in reversed(chain):
        content = message.get('content') or ''
        if message.get('role') == 'assistant':
            content = fmt.clean(content)
        if content:
            out.append({'role': message.get('role') or 'user', 'content': content})
    return out[-40:]


def web_context(user: UserModel, now=None) -> dict:
    """What a web chat of this user sends with every question and a Telegram question did not: the prompt variables
    ({{USER_NAME}}, {{USER_EMAIL}}, the date and time…, the web's getPromptVariables), the user's own system prompt and
    model settings (Settings → General). Without them Knight did not know who "tôi" is ("công việc của tôi"). The
    system message also names the user, so a question about "my" work finds their work whatever the prompts say.
    Returns {'variables', 'system', 'params'}."""
    import datetime as dt

    ui = (user.settings.ui or {}) if getattr(user, 'settings', None) else {}
    tz = dt.timezone(dt.timedelta(hours=7))
    now = now or dt.datetime.now(tz)
    name, email = (user.name or '').strip(), (user.email or '').strip()
    variables = {
        '{{USER_NAME}}': name,
        '{{USER_EMAIL}}': email or 'Unknown',
        '{{USER_LOCATION}}': 'Unknown',
        '{{CURRENT_DATETIME}}': now.strftime('%Y-%m-%d %H:%M:%S'),
        '{{CURRENT_DATE}}': now.strftime('%Y-%m-%d'),
        '{{CURRENT_TIME}}': now.strftime('%H:%M:%S'),
        '{{CURRENT_WEEKDAY}}': now.strftime('%A'),
        '{{CURRENT_TIMEZONE}}': 'Asia/Ho_Chi_Minh',
        '{{USER_LANGUAGE}}': ui.get('language') or 'vi-VN',
    }
    params = {k: v for k, v in (ui.get('params') or {}).items() if v is not None and k != 'system'}
    own = str(ui.get('system') or (ui.get('params') or {}).get('system') or '').strip()
    who = (f'Người dùng đang hỏi (qua Telegram) là chủ tài khoản NCS AI tên "{name}"' + (f', email {email}' if email else '')
           + ' (tài khoản đã liên kết với Telegram này). Bạn là trợ lý; người hỏi là chủ tài khoản đó, kể cả khi tên tài'
           ' khoản trùng tên trợ lý. "Tôi", "của tôi", "em", "mình" là người này.')
    return {'variables': variables, 'system': f'{own}\n\n{who}' if own else who, 'params': params}


async def ask_direct(app, request, user: UserModel, session, model_id: str, text: str,
                     files: Optional[list] = None) -> dict:
    """Ask outside any channel: a real chat of the user (saved by the chat pipeline, opened on the web like any
    other), continued while the user keeps asking, until /chat starts a new one.
    Returns {'chat_id', 'message_id', 'task_ids', 'new'}."""
    import time
    import uuid

    from open_webui.models.chats import Chats
    from open_webui.telegram import format as fmt
    from open_webui.utils.automations import _resolve_model_defaults

    chat_id, parent_id, history = None, None, []
    if session.chat_ref and session.last_message_id:
        chat = await Chats.get_chat_by_id_and_user_id(session.chat_ref, user.id)
        if chat:
            messages_map = await Chats.get_messages_map_by_chat_id(chat.id) or {}
            if session.last_message_id in messages_map:
                chat_id, parent_id = chat.id, session.last_message_id
                history = _history(messages_map, parent_id)

    user_message_id, assistant_id = str(uuid.uuid4()), str(uuid.uuid4())
    user_message = {
        'id': user_message_id, 'parentId': parent_id, 'childrenIds': [assistant_id], 'role': 'user', 'content': text,
        'timestamp': int(time.time()), 'models': [model_id], 'meta': {'source': 'telegram'},
    }
    if files:
        user_message['files'] = files
    context = web_context(user)
    form_data = {
        **await _resolve_model_defaults(app, model_id),
        'model': model_id,
        # As the web sends it: the system message first, then the conversation, the prompt variables and the user's
        # model settings.
        'messages': [{'role': 'system', 'content': context['system']}, *history, {'role': 'user', 'content': text}],
        'variables': context['variables'],
        **({'params': context['params']} if context['params'] else {}),
        'stream': True,
        'parent_id': parent_id,
        'id': assistant_id,
        'user_message': user_message,
        'session_id': f'telegram:{session.chat_id}',
        'background_tasks': {},
    }
    if chat_id:
        form_data['chat_id'] = chat_id
    if files:
        form_data['files'] = files
    ui = (user.settings.ui or {}) if getattr(user, 'settings', None) else {}
    if ui.get('memory'):
        form_data.setdefault('features', {})['memory'] = True

    result = await app.state.CHAT_COMPLETION_HANDLER(request, form_data, user=user)
    new_chat_id = (result or {}).get('chat_id') if isinstance(result, dict) else None
    if not new_chat_id:
        raise RuntimeError('Không tạo được cuộc trò chuyện')
    if not chat_id:
        try:
            await Chats.update_chat_title_by_id(new_chat_id, f'Telegram · {fmt.short(text, 50)}')
        except Exception:
            log.debug('Telegram: could not set the chat title', exc_info=True)
    return {'chat_id': new_chat_id, 'message_id': assistant_id, 'task_ids': (result or {}).get('task_ids', []),
            'new': not chat_id}


async def fetch_chat_answer(chat_id: str, message_id: str) -> dict:
    """{'content', 'done', 'error', 'files'} of a direct answer now."""
    from open_webui.models.chats import Chats
    from open_webui.utils.misc import get_output_text

    message = await Chats.get_message_by_id_and_message_id(chat_id, message_id) or {}
    error = message.get('error')
    if isinstance(error, dict):
        error = error.get('content') or error.get('message') or str(error)
    content = message.get('content') or get_output_text(message.get('output')) or ''
    return {'content': content, 'done': bool(message.get('done')) or bool(error), 'error': error,
            'files': message.get('files') or []}


async def readable_file(user: UserModel, entry: dict) -> Optional[tuple[str, bytes, str]]:
    """(name, bytes, content type) of an answer's attachment the user may read, else None."""
    import asyncio

    from open_webui.models.files import Files
    from open_webui.storage.provider import Storage

    file_id = entry.get('id') or (entry.get('file') or {}).get('id')
    if not file_id:
        return None
    item = await Files.get_file_by_id(file_id)
    if not item or not item.path:
        return None
    allowed = item.user_id == user.id or user.role == 'admin'
    if not allowed:
        meta = item.meta or {}
        channel_id = (meta.get('data') or {}).get('channel_id') or meta.get('channel_id')
        if channel_id:
            from open_webui.models.channels import Channels

            channel = await Channels.get_channel_by_id(channel_id)
            allowed = bool(channel) and await can_post(user, channel)
    if not allowed:
        return None
    path = await asyncio.to_thread(Storage.get_file, item.path)
    with open(path, 'rb') as handle:
        data = handle.read()
    content_type = (item.meta or {}).get('content_type') or entry.get('content_type') or 'application/octet-stream'
    return item.filename or entry.get('name') or 'file', data, content_type
