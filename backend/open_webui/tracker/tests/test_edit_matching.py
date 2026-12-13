import asyncio

from open_webui.tracker import edits, llm, relevance


def _state():
    return {'hang_muc': [
        {'id': 'a1', 'ten': 'Hoàn thiện báo cáo NCKT – Lạng Sơn', 'nguon': ['file:f2', 'table:KH:12#1']},
        {'id': 'b2', 'ten': 'Trình thẩm định báo cáo NCKT – Lạng Sơn', 'nguon': ['file:f2', 'table:KH:13#1']},
    ]}


def test_an_edit_the_rebuild_cannot_find_is_matched_by_the_model_among_its_own_candidates(monkeypatch):
    lost = {'id': 'edit:1', 'action': 'sua', 'item_id': 'old', 'day': '2026-12-01', 'user_name': 'Hà',
            'fields': {'han': '2026-12-20'}, 'item_ref': {'ten': 'Hoàn thiện Báo cáo nghiên cứu khả thi Lạng Sơn',
                                                          'nguon': ['file:f1']}}
    asked = []

    async def history(channel_id, item_id=None, since=0, limit=500):
        return [lost]

    async def generate_text(messages, **kwargs):
        asked.append(messages[-1]['content'])
        return '{"E1": "#a1"}'

    async def no_scores(*args):
        return None

    monkeypatch.setattr(edits, 'history', history)
    monkeypatch.setattr(llm, 'generate_text', generate_text)
    monkeypatch.setattr(relevance, 'item_scores', no_scores)
    found = asyncio.run(edits.match_unmatched('bd3', 'c1', _state(), []))
    assert found == {'edit:1': 'a1'}
    assert '#a1' in asked[0] and '#b2' in asked[0]
    state = asyncio.run(edits.replay('c1', _state(), [], found=found))
    assert next(i for i in state['hang_muc'] if i['id'] == 'a1')['han'] == '2026-12-20'
    assert not [p for p in state.get('cho_xac_nhan') or [] if p['ten'].startswith('Sửa tay chưa áp lại')]


def test_an_answer_naming_an_item_outside_the_candidates_is_not_used(monkeypatch):
    lost = {'id': 'edit:2', 'action': 'sua', 'item_id': 'old', 'day': '2026-12-01', 'fields': {'han': '2026-12-20'},
            'item_ref': {'ten': 'Việc khác hẳn', 'nguon': []}}

    async def history(channel_id, item_id=None, since=0, limit=500):
        return [lost]

    async def generate_text(messages, **kwargs):
        return '{"E1": "zz9"}'

    async def no_scores(*args):
        return None

    monkeypatch.setattr(edits, 'history', history)
    monkeypatch.setattr(llm, 'generate_text', generate_text)
    monkeypatch.setattr(relevance, 'item_scores', no_scores)
    assert asyncio.run(edits.match_unmatched('bd3', 'c1', _state(), [])) == {}
