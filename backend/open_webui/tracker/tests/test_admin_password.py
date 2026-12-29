"""An admin sets a password for an account: it signs in with it, also when the account never had one."""
import uuid
from types import SimpleNamespace

import pytest

pytestmark = pytest.mark.asyncio(loop_scope='module')


async def test_a_password_set_by_an_admin_signs_in(monkeypatch):
    from open_webui.internal.db import get_async_db_context
    from open_webui.models.auths import Auths
    from open_webui.models.users import Users, UserUpdateForm
    from open_webui.routers import users
    from open_webui.socket import main as socket_main
    from open_webui.utils.auth import verify_password

    async def nothing(*args, **kwargs):
        return None

    monkeypatch.setattr(users, 'publish_event', nothing)
    monkeypatch.setattr(socket_main, 'disconnect_user_sessions', nothing)

    async def made(role):
        return await Users.insert_new_user(str(uuid.uuid4()), role, f'{uuid.uuid4().hex}@test.local', role=role)

    async def signs_in(email, password):
        return bool(await Auths.authenticate_user(email, lambda hashed: verify_password(password, hashed)))

    admin, member = await made('admin'), await made('user')
    moved = f'{uuid.uuid4().hex}@test.local'
    for email, password in ((member.email, 'mat-khau-1'), (member.email, 'mat-khau-2'), (moved, 'mat-khau-3')):
        async with get_async_db_context() as db:
            await users.update_user_by_id(SimpleNamespace(), member.id, UserUpdateForm(
                role='user', name=member.name, email=email, profile_image_url='/user.png', password=password), admin, db)
        assert await signs_in(email, password) and not await signs_in(email, 'sai')
    assert not await signs_in(moved, 'mat-khau-1')
