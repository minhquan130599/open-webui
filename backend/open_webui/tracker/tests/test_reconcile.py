"""Reconcile mode (config.TRACKER_RECONCILE): one call sees every open item, code only checks what can be checked.
No database and no model: the model's answers are given."""

import asyncio

import pytest

from open_webui.tracker import assign, check, dedupe, filerows, llm, service
from open_webui.tracker.config import TRACKER_RECONCILE
from open_webui.tracker.people import Person
from open_webui.tracker.prompts import PromptMessage
from open_webui.tracker.schema import ProjectState, StateDelta, WorkItem, _set_status, apply_delta

pytestmark = pytest.mark.skipif(not TRACKER_RECONCILE, reason='reconcile mode only')

PEOPLE = [
    Person(id='u1', name='Vũ Công Duy'),
    Person(id='u2', name='Nguyễn Tuấn Đạt'),
    Person(id='u3', name='Trần Thục Anh'),
]


def _ctx() -> assign.Context:
    return assign.Context(people=PEOPLE, member_ids=[p.id for p in PEOPLE], owner_id=None, manager_ids=set(),
                          admin_ids=set(), config={'vai_tro': {}, 'bi_danh': {}})


def _row(owner: str, due: str, status: str = 'chua_bat_dau', line: int = 5) -> dict:
    result = {'file_id': 'f-2', 'name': 'KH.xlsx', 'items': [
        {'ten': 'Triển khai FW giai đoạn 1 – CA Hà Tĩnh', 'phu_trach': [owner], 'han': due, 'trang_thai': status,
         'chi_tiet': [f'Nhân sự: {owner}'], 'trich_dan': f'FW GĐ1 | {owner}', 'dong': line, 'khoa': f'table:KH:{line}#1',
         'xac_minh': True}]}
    return service._file_candidates([result], [], 0, frozenset())[0]


def test_done_work_is_100_percent_and_reopened_work_drops_it():
    item = WorkItem(id='a', ten='Cài SIEM', trang_thai='dang_lam', tien_do=80)
    _set_status(item, 'hoan_thanh', '2026-12-10')
    assert (item.trang_thai, item.tien_do, item.hoan_thanh_luc) == ('hoan_thanh', 100, '2026-12-10')
    _set_status(item, 'dang_lam', '2026-12-11')
    assert (item.trang_thai, item.tien_do) == ('dang_lam', None)


def test_new_work_reported_done_is_100_percent():
    delta = StateDelta.model_validate({'tasks': [{'title': 'Ký bàn giao tại kho', 'status': 'done', 'source': ['m1']}]})
    state, _ = apply_delta(ProjectState(), delta, {'m1': 'msg:x'}, '2026-12-10')
    assert (state.hang_muc[0].trang_thai, state.hang_muc[0].tien_do) == ('hoan_thanh', 100)


def test_verify_keeps_the_models_status_and_checks_only_numbers():
    # epj_da3826037_soc_si 11/12: the model closed the 11/12 work; the old check turned it back to "not started" with
    # the next day's plan line. Reconcile keeps the model's status; a % not written in the message goes.
    delta = StateDelta.model_validate({'tasks': [
        {'id': 'e0bd4260', 'status': 'done', 'progress': 80, 'source': ['m1']},
        {'id': 'd4b7eb3c', 'status': 'doing', 'progress': 61, 'source': ['m1']},
        {'id': '2132f1fa', 'progress': 38, 'source': ['m1']},
    ]})
    message = PromptMessage(id='x', created_at=0, user_name='Hằng', content='Đã lắp đặt cấu hình xong 27/71; tiền trạm 42/69')
    counts: dict = {}
    check.verify_delta(delta, {'m1': message}, counts)
    by_id = {c.id: c for c in delta.cap_nhat}
    status = lambda c: WorkItem._status(c.trang_thai)  # noqa: E731 (a change keeps the model's word until applied)
    assert status(by_id['e0bd4260']) == 'hoan_thanh' and by_id['e0bd4260'].tien_do is None  # 100 when applied
    assert status(by_id['d4b7eb3c']) == 'dang_lam' and by_id['d4b7eb3c'].tien_do is None  # 61 is not written
    assert by_id['2132f1fa'].tien_do is None


def test_rows_of_one_work_written_per_person_are_one_item():
    # org_sys_kehoachduan: the plan writes one row per person for the same work; the model names the item for each.
    item = WorkItem(id='85a2fcd6', ten='Triển khai FW giai đoạn 1 – CA Hà Tĩnh', phu_trach=['Vũ Công Duy'],
                    han='2026-12-10', trang_thai='dang_lam', nguon=['msg:a', 'file:f-1', 'table:KH:4#1'])
    state = ProjectState(hang_muc=[item])
    rows = {'f1': _row('Vũ Công Duy', '2026-12-10', 'dang_lam', 5), 'f2': _row('Nguyễn Tuấn Đạt', '2026-12-15', line=6)}
    counts = filerows.apply_choices(state, [{'refs': rows, 'answer': {'existing': {'f1': '85a2fcd6', 'f2': '85a2fcd6'}},
                                             'dropped': []}], 'msg2', '2026-12-11', _ctx(), 'u1')
    assert counts['existing'] == 2 and counts['new'] == 0 and len(state.hang_muc) == 1
    assert item.phu_trach == ['Vũ Công Duy', 'Nguyễn Tuấn Đạt'] and item.han == '2026-12-15'
    assert 'table:KH:6#1' in item.nguon


def test_work_a_newer_plan_dropped_goes_to_the_waiting_list_not_away():
    old = WorkItem(id='o1', ten='Lắp đặt 6 điểm ngày 02/12', trang_thai='dang_lam', han='2026-12-02',
                   nguon=['msg:a', 'file:f-1', 'table:KH:9#1'])
    chat = WorkItem(id='c1', ten='Họp PA05', trang_thai='chua_bat_dau', nguon=['msg:b'])
    state = ProjectState(hang_muc=[old, chat])
    review: list = []
    counts = filerows.apply_choices(state, [{'refs': {'f1': _row('Vũ Công Duy', '2026-12-10')},
                                             'answer': {'new': {'': ['f1']}}, 'dropped': ['o1', 'c1']}],
                                    'msg2', '2026-12-11', _ctx(), 'u1', review=review, file_name='KH v3.12.xlsx')
    ids = [i.id for i in state.hang_muc]
    assert 'o1' not in ids and 'c1' in ids  # an item written from messages only is never dropped by a file
    assert counts['dropped'] == 1 and review and 'không còn việc này' in str(review[0])


def test_the_sender_named_instead_of_self_is_kept():
    # bd3_monthly_plan_kpi_26: Thục Anh adds her own task; the model wrote her name, the message does not.
    source = assign.Source(text='Thêm task: báo giá Pentest VNDATAX hạn 15/12', sender_id='u3')
    assert assign.verify_person('Trần Thục Anh', [source], _ctx()) == ('Trần Thục Anh', 'u3')
    assert assign.verify_person('Nguyễn Tuấn Đạt', [source], _ctx()) is None


def test_the_whole_list_is_looked_over_in_one_call(monkeypatch):
    items = [
        WorkItem(id='a', ten='Lắp đặt vùng Kỳ Anh cũ (Nhóm 2)', phu_trach=['Vũ Công Duy'], han='2026-12-11',
                 trang_thai='chua_bat_dau', tao_luc='2026-12-10'),
        WorkItem(id='b', ten='Lắp đặt vùng Kỳ Anh cũ – Nhóm 2', phu_trach=['Nguyễn Tuấn Đạt'], han='2026-12-12',
                 trang_thai='chua_bat_dau', tao_luc='2026-12-11'),
        WorkItem(id='c', ten='Lắp đặt vùng Nghi Xuân cũ (Nhóm 3)', trang_thai='chua_bat_dau', tao_luc='2026-12-11'),
    ]
    state = ProjectState(hang_muc=items)
    calls = []

    async def fake_text(messages, **kwargs):
        calls.append(messages[-1]['content'])
        return '{"nhom": [{"ids": ["b", "a", "zz"], "giu": "a", "ly_do": "cùng việc"}, {"ids": ["c"], "giu": "c"}]}'

    monkeypatch.setattr(llm, 'generate_text', fake_text)
    counts, answers = {}, []
    merged = asyncio.run(dedupe.review_all('epj', state, counts, answers, '2026-12-12'))
    assert len(calls) == 1 and '#c' in calls[0]
    assert merged == {'b'} and [i.id for i in state.hang_muc] == ['a', 'c']
    assert state.hang_muc[0].phu_trach == ['Vũ Công Duy', 'Nguyễn Tuấn Đạt']
    assert counts['ra_trung_gop'] == 1


def test_a_file_sent_again_unchanged_is_not_asked_about_again():
    # bd2-report-proj-26: KHCV_thang_12_Thuy.chu_theo_tuan.xlsx posted 7 times, 29 files for 21 contents.
    item = WorkItem(id='k1', ten='Gặp BTC', trang_thai='dang_lam', nguon=['msg:m1', 'file:f-1', 'table:KHCV:5#1'])
    state = ProjectState(hang_muc=[item])
    message = PromptMessage(id='m2', created_at=1, user_name='Thủy', content='gửi lại')
    seen = {'tasks:v37:h:10': ('f-1', 'KHCV.xlsx')}
    result = {'cache_id': 'tasks:v37:h:10', 'file_id': 'f-2', 'name': 'KHCV.xlsx', 'items': [{'ten': 'x'}]}
    lines, records = asyncio.run(service._file_rows('bd2', message, [result], state, _ctx(), 'u1', [], frozenset(),
                                                    seen_contents=seen))
    assert 'giống hệt' in lines[0] and not records
    assert item.nguon[-2:] == ['msg:m2', 'file:f-2']


def test_only_the_whole_list_calls_think(monkeypatch):
    sent = []

    async def fake_post(session, payload, **kwargs):
        sent.append(payload['chat_template_kwargs']['enable_thinking'])
        return 200, {'choices': [{'message': {'content': '{}'}, 'finish_reason': 'stop'}]}

    monkeypatch.setattr(llm, 'TRACKER_DISABLE_THINKING', False)
    monkeypatch.setattr(llm, '_post', fake_post)
    monkeypatch.setattr(llm, '_raw_content', lambda status, body: '{}')
    for purpose in ('tracker_extract', 'tracker_rows', 'tracker_dedupe'):
        asyncio.run(llm.generate_text([{'role': 'user', 'content': 'x'}], purpose=purpose))
    assert sent == [False, False, True]


def test_a_long_list_is_shown_in_two_tiers():
    from open_webui.tracker.schema import state_for_prompt

    items = [WorkItem(id=f'i{n:02d}', ten=f'Việc số {n}', chi_tiet=[f'chi tiết riêng {n}'], trang_thai='chua_bat_dau',
                      cap_nhat_luc=f'2026-12-{(n % 28) + 1:02d}', nguon=['msg:a', f'table:KH:{n}#1'])
             for n in range(30)]
    shown: list = []
    text = state_for_prompt(ProjectState(hang_muc=items), 'việc số 7', 300_000, None, None, shown, {}, {'i03'}, {},
                            detail=5)
    index, details = text.split('chi_tiet_viec_lien_quan')
    assert all(f'#i{n:02d}' in index for n in range(30)) and len(shown) == 30  # every item, in one short line each
    assert 'chi tiết riêng' not in index  # details only in the second tier
    assert details.count('\n- ') == 5 and '#i03' in details  # the pinned item is among the five shown in full
    assert 'mục 7 của bảng "KH"' in index  # the source row, to find an item by its row or code
    # A short list stays one tier.
    one = state_for_prompt(ProjectState(hang_muc=items[:4]), '', 300_000, detail=5)
    assert 'danh_muc_viec' not in one and 'chi tiết riêng 1' in one
