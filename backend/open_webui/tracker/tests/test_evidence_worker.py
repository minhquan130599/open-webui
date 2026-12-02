"""Evidence planning through the real worker/commit boundary in an isolated SQLite database."""

import json
import os
import time
import uuid

import pytest
import pytest_asyncio
from sqlalchemy import delete, update

from open_webui.internal.db import Base, engine, get_async_db_context
from open_webui.models.channels import Channels, CreateChannelForm
from open_webui.models.messages import Message, MessageForm, Messages
from open_webui.models.users import Users
from open_webui.tracker import config, evidence, service
from open_webui.tracker.models import Trackers, TrackerState


@pytest_asyncio.fixture
async def project(monkeypatch):
    assert os.environ.get('DATA_DIR'), 'Set DATA_DIR to an isolated scratch directory before running DB tests'
    Base.metadata.create_all(engine)
    monkeypatch.setattr(config, 'TRACKER_EVIDENCE_PIPELINE', True)
    monkeypatch.setattr(service, 'TRACKER_EVIDENCE_PIPELINE', True)
    user = await Users.insert_new_user(
        str(uuid.uuid4()), 'Người báo cáo', f'{uuid.uuid4().hex}@test.local', role='admin'
    )
    channel = await Channels.insert_new_channel(CreateChannelForm(name=f'evidence-{uuid.uuid4().hex}'), user.id)
    yield user, channel
    async with get_async_db_context() as db:
        await db.execute(delete(TrackerState).where(TrackerState.channel_id == channel.id))
        await db.commit()


async def post(user, channel, text, **extra):
    message = await Messages.insert_new_message(MessageForm(content=text, **extra), channel.id, user.id)
    await Trackers.mark_dirty(channel.id, force=True)
    return message


async def claim(channel):
    leases = await Trackers.claim_due(now=time.time_ns(), batch_size=1, idle_ns=0, lease_ns=60 * 10**9, max_active=100)
    return next(lease for lease in leases if lease[0] == channel.id)


@pytest.mark.asyncio
async def test_worker_creates_then_updates_and_commits_full_receipts(project, monkeypatch):
    user, channel = project
    first = await post(user, channel, 'Giao chuẩn hóa tài liệu')
    await post(user, channel, 'Đã hoàn thành chuẩn hóa tài liệu')

    async def generate(messages):
        body = json.loads(messages[1]['content'])
        refs = list(body['sources'])
        return json.dumps(
            {
                'operations': [
                    {
                        'ref': 'new',
                        'action': 'create',
                        'changes': {'ten': 'Chuẩn hóa tài liệu', 'trang_thai': 'dang_lam'},
                        'evidence': [{'source': refs[0], 'quote': 'chuẩn hóa tài liệu'}],
                        'reason': 'Được giao',
                    },
                    {
                        'ref': 'done',
                        'action': 'update',
                        'target': 'new',
                        'changes': {'trang_thai': 'hoan_thanh', 'tien_do': 100},
                        'evidence': [{'source': refs[1], 'quote': 'Đã hoàn thành'}],
                        'reason': 'Báo xong',
                    },
                ],
                'outcomes': [
                    {'source': refs[0], 'kind': 'operations', 'operation_refs': ['new'], 'reason': 'Tạo việc'},
                    {'source': refs[1], 'kind': 'operations', 'operation_refs': ['done'], 'reason': 'Cập nhật'},
                ],
            },
            ensure_ascii=False,
        )

    monkeypatch.setattr(evidence, 'generate', generate)
    await service.process_channel(*(await claim(channel)))
    row = await Trackers.get_state(channel.id)
    assert row.last_error is None
    assert len(row.state['hang_muc']) == 1
    assert row.state['hang_muc'][0]['trang_thai'] == 'hoan_thanh'
    assert row.watermark >= first.created_at
    batches = await Trackers.search_items(channel.id)
    assert batches[0].data['tra_loi_model'][0]['receipts'][1]['status'] == 'applied'
    assert batches[0].data['tra_loi_model'][0]['plans'][0]['errors'] == []


@pytest.mark.asyncio
async def test_worker_sends_greetings_to_model_instead_of_keyword_filter(project, monkeypatch):
    user, channel = project
    await post(user, channel, 'ok')
    calls = []

    async def generate(messages):
        body = json.loads(messages[1]['content'])
        calls.append(body)
        return json.dumps(
            {
                'outcomes': [
                    {'source': ref, 'kind': 'no_change', 'reason': 'Xác nhận, không giao việc'}
                    for ref in body['sources']
                ]
            }
        )

    monkeypatch.setattr(evidence, 'generate', generate)
    await service.process_channel(*(await claim(channel)))
    assert calls and calls[0]['sources']['m1']['data']['text'] == 'ok'
    assert (await Trackers.get_state(channel.id)).pending_count == 0


@pytest.mark.asyncio
@pytest.mark.parametrize('change', ['state', 'source'])
async def test_concurrent_edits_are_retried_without_advancing_watermark(project, monkeypatch, change):
    user, channel = project
    message = await post(user, channel, 'Tin gốc')

    async def generate(messages):
        async with get_async_db_context() as db:
            if change == 'state':
                await db.execute(update(TrackerState).where(TrackerState.channel_id == channel.id).values(version=99))
            else:
                await db.execute(
                    update(Message)
                    .where(Message.id == message.id)
                    .values(content='Tin đã sửa', updated_at=time.time_ns())
                )
            await db.commit()
        return json.dumps({'outcomes': [{'source': 'm1', 'kind': 'no_change', 'reason': 'Không giao việc'}]})

    monkeypatch.setattr(evidence, 'generate', generate)
    await service.process_channel(*(await claim(channel)))
    row = await Trackers.get_state(channel.id)
    assert row.watermark == 0 and row.lease_until is None
    async with get_async_db_context() as db:
        stored = await db.get(TrackerState, channel.id)
        assert stored.lease_id is None and stored.force
    assert await Trackers.search_items(channel.id) == []


@pytest.mark.asyncio
async def test_invalid_target_waits_instead_of_losing_the_message(project, monkeypatch):
    user, channel = project
    await post(user, channel, 'Đổi hạn đến 20/12')

    async def generate(messages):
        return json.dumps(
            {
                'operations': [
                    {
                        'ref': 'bad',
                        'action': 'update',
                        'target': '1',
                        'changes': {'han': '2026-12-20'},
                        'evidence': [{'source': 'm1', 'quote': 'Đổi hạn'}],
                        'reason': 'Đổi hạn',
                    }
                ],
                'outcomes': [{'source': 'm1', 'kind': 'operations', 'operation_refs': ['bad'], 'reason': 'Cập nhật'}],
            }
        )

    monkeypatch.setattr(evidence, 'generate', generate)
    await service.process_channel(*(await claim(channel)))
    row = await Trackers.get_state(channel.id)
    assert row.last_error is None and row.state['hang_muc'] == []
    assert len(row.state['cho_xac_nhan']) == 1
    assert len((await Trackers.search_items(channel.id))[0].data['tra_loi_model'][0]['plans']) == 2
