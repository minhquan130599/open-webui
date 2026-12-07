"""Memories recalled with a message are only those close to it in meaning (no database; the stores are faked)."""

import asyncio
from types import SimpleNamespace

from open_webui.utils import memory


def test_a_greeting_recalls_no_unrelated_project_memory(monkeypatch):
    rows = [SimpleNamespace(id='m1', type='context', path='', content='Dự án CAHN: hạn cài EDR 20/12', updated_at=1),
            SimpleNamespace(id='m2', type='context', path='', content='Khách hàng PH04 dùng RAR-EP', updated_at=1)]

    async def all_memories(user_id):
        return rows

    async def query(request, form, user):
        # (1 + cosine) / 2: m1 is close to the message (cosine 0.7), m2 is not (cosine 0.35)
        return SimpleNamespace(ids=[['m1', 'm2']], documents=[[rows[0].content, rows[1].content]],
                               metadatas=[[{'type': 'context'}, {'type': 'context'}]], distances=[[0.85, 0.675]])

    async def config(*keys):
        return {}

    monkeypatch.setattr(memory, 'model_allows_memory', lambda model: True)
    monkeypatch.setattr(memory.Memories, 'get_memories_by_user_id', all_memories)
    monkeypatch.setattr(memory, 'memory_path_hints', lambda query, rows: [])
    monkeypatch.setattr(memory.Config, 'get_many', config)
    import open_webui.routers.memories as routes
    monkeypatch.setattr(routes, 'query_memory', query)
    text = asyncio.run(memory.recall_memories(None, [{'role': 'user', 'content': 'chào'}], SimpleNamespace(id='u1')))
    assert 'CAHN' in text and 'RAR-EP' not in text
    assert abs(memory.MEMORY_RECALL_MIN_SCORE - 0.775) < 1e-9
