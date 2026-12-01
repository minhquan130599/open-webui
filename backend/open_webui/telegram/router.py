"""Telegram API (/api/v1/telegram): the user's own bot and linked Telegram account, and the settings for admins."""

from typing import Optional

from fastapi import APIRouter, Depends, HTTPException, Request, status
from pydantic import BaseModel

from open_webui.models.users import Users
from open_webui.telegram import access, api
from open_webui.telegram.bots import DELETE_CHOICES, DELETE_DEFAULT_HOURS, BotTaken, Bots, clean_delete_hours, looks_like_token
from open_webui.telegram.models import Accounts, ChatLog
from open_webui.telegram.settings import get_settings, public, save_settings
from open_webui.utils.auth import get_admin_user, get_verified_user

router = APIRouter()


class SettingsForm(BaseModel):
    changes: dict


class CodeForm(BaseModel):
    code: str


class VerifyForm(BaseModel):
    code: str
    otp: str


class BotForm(BaseModel):
    token: str
    delete_after_hours: Optional[int] = DELETE_DEFAULT_HOURS


class BotDeleteForm(BaseModel):
    delete_after_hours: Optional[int] = None


def _account_view(account) -> dict:
    return {
        'telegram_user_id': account.telegram_user_id,
        'username': account.username,
        'display_name': account.display_name,
        'linked_at': account.linked_at,
        'last_seen_at': account.last_seen_at,
    }


def _bad(detail: str, code: int = status.HTTP_400_BAD_REQUEST):
    raise HTTPException(status_code=code, detail=detail)


async def _require_telegram(user):
    if not await access.can_use_bot(user):
        _bad('Tài khoản của bạn chưa được dùng Telegram (quản trị viên chưa cấp quyền)', status.HTTP_403_FORBIDDEN)


# ---------------------------------------------------------------- user


@router.get('/me')
async def me(user=Depends(get_verified_user)):
    settings = await get_settings()
    account = await Accounts.by_user(user.id)
    bot = await Bots.get(user.id)
    available = await access.can_use_bot(user)
    return {
        'available': available,
        'can_ask': available and await access.can_ask(user, settings),
        'reports': settings['telegram.reports'],
        'bot': bot.view() if bot else None,
        'delete_choices': list(DELETE_CHOICES),
        'account': _account_view(account) if account else None,
    }


@router.put('/me/bot')
async def set_bot(form: BotForm, user=Depends(get_verified_user)):
    """Set (or replace) the user's own bot: the token is checked with Telegram before it is saved (encrypted)."""
    await _require_telegram(user)
    token = (form.token or '').strip()
    if not looks_like_token(token):
        _bad('Token không đúng dạng. Lấy token ở @BotFather (lệnh /newbot), dạng 123456789:AA...')
    try:
        hours = clean_delete_hours(form.delete_after_hours)
    except ValueError as error:
        _bad(str(error))
    try:
        info = await api.bot_info(token)
    except api.TelegramError as error:
        _bad(f'Telegram không nhận token này: {error}')
    old = await Bots.get(user.id)
    try:
        bot = await Bots.save(user.id, token, info, hours)
    except BotTaken:
        _bad('Bot này đã được một tài khoản khác dùng. Mỗi người tạo một bot riêng.', status.HTTP_409_CONFLICT)
    if old and old.bot_id != bot.bot_id:
        await ChatLog.forget_bot(old.bot_id)
    return {'bot': bot.view()}


@router.patch('/me/bot')
async def set_bot_delete(form: BotDeleteForm, user=Depends(get_verified_user)):
    """Auto-delete of the chat history with the bot: None = never, else after 1-47 hours."""
    try:
        hours = clean_delete_hours(form.delete_after_hours)
    except ValueError as error:
        _bad(str(error))
    bot = await Bots.set_delete(user.id, hours)
    if not bot:
        _bad('Bạn chưa cài bot Telegram riêng', status.HTTP_404_NOT_FOUND)
    return {'bot': bot.view()}


@router.delete('/me/bot')
async def remove_bot(user=Depends(get_verified_user)):
    """The bot is forgotten (its token deleted); the linked Telegram account stays, for the next bot."""
    bot = await Bots.remove(user.id)
    if bot:
        await ChatLog.forget_bot(bot.bot_id)
    return {'ok': bool(bot)}


MAIL_MISSING = (
    'Liên kết Telegram cần gửi mã xác nhận qua email, nhưng quản trị viên chưa cấu hình gửi email. '
    'Hãy liên hệ quản trị viên.'
)


@router.post('/me/link')
async def new_link(user=Depends(get_verified_user)):
    """A one-time code (10 minutes) inside the t.me link that opens the user's own bot. Pressing Start there emails
    a second code to this account; the link is made when that one is entered here (/me/link/verify)."""
    from open_webui.telegram import link_mail

    await _require_telegram(user)
    bot = await Bots.get(user.id)
    if not bot or not bot.username:
        _bad('Hãy nhập token bot Telegram riêng của bạn trước')
    # Checked here too (the bot checks again on Start): no point opening Telegram when the code cannot be emailed.
    if not (await link_mail.ready())[0]:
        _bad(MAIL_MISSING)
    if not user.email:
        _bad('Tài khoản chưa có email để nhận mã xác nhận')
    code = await Accounts.new_code(user.id)
    return {'code': code, 'url': f'https://t.me/{bot.username}?start=acc_{code}', 'bot': bot.username, 'minutes': 10}


@router.post('/me/link/status')
async def link_status(form: CodeForm, user=Depends(get_verified_user)):
    """Polled by the page waiting for the link: waiting for Start, then for the email code (`otp`), then linked."""
    result = await Accounts.code_status(user.id, form.code)
    account = await Accounts.by_user(user.id) if result.get('linked') else None
    return {**result, 'account': _account_view(account) if account else None}


@router.post('/me/link/verify')
async def link_verify(request: Request, form: VerifyForm, user=Depends(get_verified_user)):
    """The code from the email: only the right one, in time, links the Telegram that pressed Start."""
    otp = (form.otp or '').strip()
    if len(otp) != 6 or not otp.isdigit():
        _bad('Mã xác nhận gồm 6 chữ số')
    chat_id = await Accounts.pending_chat(form.code)
    result, account, left = await Accounts.verify_otp(user.id, form.code, otp)
    if result == 'linked' and account:
        try:
            from open_webui.telegram.bot import announce_linked

            await announce_linked(request.app, await get_settings(), account, chat_id)
        except Exception:
            pass  # linked anyway; the bot's message is only a courtesy
        return {'status': 'linked', 'account': _account_view(account)}
    return {'status': result, 'attempts_left': left}


@router.delete('/me')
async def unlink(user=Depends(get_verified_user)):
    account = await Accounts.unlink_user(user.id)
    bot = await Bots.get(user.id)
    if account and bot and bot.token:
        try:
            await api.send_message(
                bot.token, account.telegram_user_id,
                'Đã hủy liên kết Telegram với tài khoản NCS AI (từ trang web). Bot không nhận lệnh của bạn nữa.',
                {'remove_keyboard': True},
            )
        except api.TelegramError:
            pass
    return {'ok': bool(account)}


# ---------------------------------------------------------------- admin


@router.get('/admin/settings')
async def admin_settings(user=Depends(get_admin_user)):
    return public(await get_settings())


@router.post('/admin/settings')
async def admin_save(form: SettingsForm, user=Depends(get_admin_user)):
    try:
        return public(await save_settings(form.changes))
    except ValueError as error:
        _bad(str(error))


@router.get('/admin/status')
async def admin_status(user=Depends(get_admin_user)):
    from open_webui.telegram.bot import poll_status

    return await poll_status()


@router.get('/admin/accounts')
async def admin_accounts(user=Depends(get_admin_user)):
    """Every user with an own bot or a linked Telegram (the token is never shown)."""
    accounts = {a.user_id: a for a in await Accounts.list()}
    bots = {b.user_id: b for b in await Bots.list()}
    user_ids = list({*accounts, *bots})
    users = {u.id: u for u in await Users.get_users_by_user_ids(user_ids)} if user_ids else {}
    out = []
    for user_id in user_ids:
        account, bot = accounts.get(user_id), bots.get(user_id)
        out.append({
            **(_account_view(account) if account else {'telegram_user_id': '', 'username': None, 'display_name': None,
                                                       'linked_at': None, 'last_seen_at': None}),
            'user_id': user_id,
            'user_name': users[user_id].name if user_id in users else '',
            'user_email': users[user_id].email if user_id in users else '',
            'bot': bot.view() if bot else None,
        })
    out.sort(key=lambda row: (row['user_name'] or row['user_email'] or '').lower())
    return out


@router.delete('/admin/accounts/{user_id}')
async def admin_unlink(user_id: str, user=Depends(get_admin_user)):
    return {'ok': bool(await Accounts.unlink_user(user_id))}


@router.delete('/admin/bots/{user_id}')
async def admin_remove_bot(user_id: str, user=Depends(get_admin_user)):
    """Stop a user's bot (e.g. its token leaked): the token is deleted; the user enters a new one."""
    bot = await Bots.remove(user_id)
    if bot:
        await ChatLog.forget_bot(bot.bot_id)
    return {'ok': bool(bot)}
