"""Changes written for an id that is not listed and without a name: the model is asked which work they are about;
code keeps only an answer naming one of the candidates shown (test-k9-meo: "n1" 50%, "n2" 100%, "n4" cancelled)."""
import asyncio
import json

from open_webui.tracker import llm, relevance, service
from open_webui.tracker.prompts import PromptMessage
from open_webui.tracker.schema import StateDelta, WorkItem


def _messages():
    texts = {
        'm1': 'Nội dung công việc: Hoàn thiện báo cáo HDBank\nTrạng thái: Đang thực hiện - 20%',
        'm2': 'Nâng cấp EDR HDBank\nTrạng thái: Đang thực hiện - 30%',
        'm4': 'Hoàn thiện báo cáo HDBank\nTrạng thái và tiến độ: Bị chặn - 70%\nVướng mắc: chưa có sơ đồ DMZ',
        'm5': 'Viết tài liệu SOAR\nTrạng thái: Hủy',
    }
    return {ref: PromptMessage(id=ref, created_at=i, user_name='An', content=t) for i, (ref, t) in enumerate(texts.items())}


def _delta():
    return StateDelta.model_validate({
        'hang_muc_moi': [
            {'ten': 'Hoàn thiện báo cáo HDBank', 'trang_thai': 'dang_lam', 'tien_do': 20, 'nguon': ['m1']},
            {'ten': 'Nâng cấp EDR HDBank', 'trang_thai': 'dang_lam', 'tien_do': 30, 'nguon': ['m2']},
        ],
        'cap_nhat': [
            {'id': 'n1', 'trang_thai': 'blocked', 'tien_do': 70, 'vuong_mac': 'chưa có sơ đồ DMZ', 'nguon': ['m4']},
            {'id': 'n4', 'trang_thai': 'cancelled', 'ly_do_huy': 'khách dùng tài liệu hãng', 'nguon': ['m5']},
            {'id': 'n9', 'tien_do': 10, 'nguon': ['m4']},
        ],
    })


def _run(monkeypatch, answer, items=()):
    asked = []

    async def nearest(queries, texts, k):
        return [list(range(len(texts)))[:k]]

    async def generate_text(messages, **kwargs):
        asked.append(messages[0]['content'])
        return json.dumps(answer)

    monkeypatch.setattr(relevance, 'nearest', nearest)
    monkeypatch.setattr(llm, 'generate_text', generate_text)
    delta, counts = _delta(), {}
    asyncio.run(service._resolve_unknown_ids('k9', delta, _messages(), list(items), counts))
    return delta, counts, asked


def test_a_numbered_change_goes_into_the_new_item_the_model_names(monkeypatch):
    delta, counts, asked = _run(monkeypatch, {'U1': {'ly_do': 'cùng báo cáo', 'viec': 'A'}, 'U2': {'viec': ''},
                                              'U3': {'viec': 'B'}})
    report = delta.hang_muc_moi[0]
    assert (report.trang_thai, report.tien_do, report.vuong_mac, report.nguon) == ('bi_chan', 70, 'chưa có sơ đồ DMZ', ['m1', 'm4'])
    assert delta.hang_muc_moi[1].tien_do == 10
    assert [c.id for c in delta.cap_nhat] == ['n4']  # not answered: left for _unknown_ids_as_new to drop
    assert counts == {'id_tim_lai': 2, 'id_khong_tim_lai': 1}
    assert 'Hoàn thiện báo cáo HDBank' in asked[0] and 'Bị chặn - 70%' in asked[0]


def test_a_cancel_of_a_new_item_waits_for_a_manager(monkeypatch):
    soar = WorkItem(id='s1', ten='Viết tài liệu SOAR', trang_thai='chua_bat_dau')
    delta, counts, _ = _run(monkeypatch, {'U2': {'viec': 'A'}}, items=[soar])
    assert [c.id for c in delta.cap_nhat if c.nguon == ['m5']] == ['s1']  # an open item: its id, checked as any change


def test_an_answer_outside_the_candidates_changes_nothing(monkeypatch):
    delta, counts, _ = _run(monkeypatch, {'U1': {'viec': 'Z'}, 'U2': {'viec': 'C'}, 'U3': {'viec': '#abc'}})
    assert delta.hang_muc_moi[0].tien_do == 20
    assert counts == {'id_khong_tim_lai': 3}
