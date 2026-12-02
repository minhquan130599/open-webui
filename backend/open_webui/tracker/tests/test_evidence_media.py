"""Source-reading regressions; no LLM decisions are needed to read a workbook."""

from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock

import pytest

from open_webui.tracker import config, evidence_sources, llm, media
from open_webui.tracker.models import Trackers


def test_plan_calls_are_counted_as_tracker_work(monkeypatch):
    record = Mock()
    monkeypatch.setattr(llm.perf, 'record', record)
    llm._record(
        SimpleNamespace(url='local', name='test'),
        'model',
        SimpleNamespace(ts=1, ms=20),
        200,
        '{"usage":{"prompt_tokens":50,"completion_tokens":10}}',
        False,
        False,
        purpose='tracker_plan',
    )
    assert record.call_args.args[0] == 'tracker' and record.call_args.kwargs['source'] == 'tracker'
    assert record.call_args.kwargs['input_tokens'] == 50


@pytest.fixture(autouse=True)
def evidence_mode(monkeypatch):
    monkeypatch.setattr(config, 'TRACKER_EVIDENCE_PIPELINE', True)
    monkeypatch.setattr(media, 'TRACKER_ENABLE_FILES', True)
    monkeypatch.setattr(media, 'TRACKER_ENABLE_IMAGES', True)
    monkeypatch.setattr(Trackers, 'get_cached_item', AsyncMock(return_value=None))
    monkeypatch.setattr(Trackers, 'put_cached_item', AsyncMock())


@pytest.mark.asyncio
async def test_native_excel_does_not_wait_for_text_pipeline(tmp_path, monkeypatch):
    import openpyxl

    from open_webui.file_pipeline import status

    path = tmp_path / 'plan.xlsx'
    workbook = openpyxl.Workbook()
    workbook.active.append(['Task', 'Assigned to'])
    workbook.active.append(['Deploy', 'Team A'])
    # Formatting a distant cell must not expand the scan into a huge empty rectangle.
    workbook.active.cell(1_000_000, 1000).number_format = '0.00'
    workbook.save(path)
    workbook.close()
    monkeypatch.setattr(media.Storage, 'get_file', lambda value: value)
    processing = AsyncMock(side_effect=AssertionError('Native Excel does not depend on OCR'))
    monkeypatch.setattr(status, 'processing_state', processing)
    monkeypatch.setattr(llm, 'generate_text', AsyncMock(side_effect=AssertionError('Reading requires no LLM')))
    file = SimpleNamespace(id='f', filename='plan.xlsx', path=str(path), data={'status': 'processing'}, meta={})
    _, waiting, extraction = await media._summarize_document_file('channel', file, file.filename, 'hash')
    assert not waiting and extraction['kind'] == 'evidence'
    rows = extraction['blocks'][0]['data']['rows']
    assert [row['row'] for row in rows] == [1, 2]
    assert rows[1]['cells'][0]['value'] == 'Deploy'
    assert Trackers.put_cached_item.await_args.args[0].startswith('tasks:vevidence')
    processing.assert_not_awaited()


@pytest.mark.asyncio
async def test_empty_document_is_not_successfully_consumed(monkeypatch):
    from open_webui.file_pipeline import status

    monkeypatch.setattr(status, 'processing_state', AsyncMock(return_value=False))
    file = SimpleNamespace(id='f', filename='plan.docx', path='', data={'status': 'completed'}, meta={})
    with pytest.raises(llm.TrackerOutputError):
        await media._summarize_document_file('channel', file, file.filename, 'hash')
    Trackers.put_cached_item.assert_not_awaited()


@pytest.mark.asyncio
async def test_expired_text_pipeline_does_not_silently_consume_the_file():
    file = SimpleNamespace(id='f', filename='plan.docx', path='', created_at=1, data={'status': 'processing'}, meta={})
    with pytest.raises(llm.TrackerOutputError):
        await media._summarize_document_file('channel', file, file.filename, 'hash')
    Trackers.put_cached_item.assert_not_awaited()


@pytest.mark.asyncio
async def test_image_blocks_survive_empty_legacy_items(monkeypatch):
    file = SimpleNamespace(id='f', user_id='u', filename='plan.png', path='image', meta={}, hash='h')
    monkeypatch.setattr(media.Files, 'get_file_by_id', AsyncMock(return_value=file))
    extraction = evidence_sources.package(evidence_sources.document_blocks('Read the whole board'))
    monkeypatch.setattr(media, '_image_extraction', AsyncMock(return_value=extraction))
    monkeypatch.setattr(media, '_summarize_image', AsyncMock(side_effect=AssertionError('No second image pass')))
    _, waiting, result = await media._summarize_item('c', SimpleNamespace(user_id='u'), {'id': 'f', 'type': 'image'})
    assert not waiting and result['blocks'] and result['items'] == []


@pytest.mark.asyncio
async def test_every_attachment_is_read_and_failures_propagate(monkeypatch):
    read = AsyncMock(return_value=('source', False, {'blocks': []}))
    monkeypatch.setattr(media, '_summarize_item', read)
    message = SimpleNamespace(data={'files': [{'id': str(i)} for i in range(9)]})
    result = await media.summarize_attachments('c', message)
    assert read.await_count == 9 and len(result.extractions) == 9
    read.side_effect = OSError('Cannot open source')
    with pytest.raises(llm.TrackerOutputError):
        await media.summarize_attachments('c', message)


@pytest.mark.asyncio
async def test_image_read_failure_is_not_cached_as_empty(monkeypatch):
    monkeypatch.setattr(media, '_read_file_bytes', lambda _: (_ for _ in ()).throw(OSError('Unreadable')))
    with pytest.raises(llm.TrackerOutputError):
        await media._image_extraction('c', SimpleNamespace(id='f', path='missing'), 'plan.png', 'hash')
    Trackers.put_cached_item.assert_not_awaited()
