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
    monkeypatch.setattr(llm, 'TRACKER_THINKING_PURPOSES', frozenset({'tracker_dedupe'}))
    monkeypatch.setattr(llm, '_post', fake_post)
    monkeypatch.setattr(llm, '_raw_content', lambda status, body: '{}')
    for purpose in ('tracker_extract', 'tracker_rows', 'tracker_dedupe'):
        asyncio.run(llm.generate_text([{'role': 'user', 'content': 'x'}], purpose=purpose))
    assert sent == [False, False, True]


def test_an_answer_lost_in_thinking_is_asked_again_without_it(monkeypatch):
    # bd2: the whole-list review thought until the token limit four times without writing a word (17 minutes).
    sent = []

    async def fake_post(session, payload, **kwargs):
        thinking = payload['chat_template_kwargs']['enable_thinking']
        sent.append(thinking)
        if thinking:
            return 200, {'choices': [{'message': {'content': ''}, 'finish_reason': 'length'}]}
        return 200, {'choices': [{'message': {'content': '{"nhom": []}'}, 'finish_reason': 'stop'}]}

    monkeypatch.setattr(llm, 'TRACKER_DISABLE_THINKING', False)
    monkeypatch.setattr(llm, 'TRACKER_THINKING_PURPOSES', frozenset({'tracker_dedupe'}))
    monkeypatch.setattr(llm, '_post', fake_post)
    monkeypatch.setattr(llm, '_raw_content', lambda status, body: body['choices'][0]['message']['content'])
    text = asyncio.run(llm.generate_text([{'role': 'user', 'content': 'x'}], purpose='tracker_dedupe'))
    assert text == '{"nhom": []}' and sent == [True, False]


def test_steps_already_waiting_are_not_added_again_by_a_newer_version():
    entry = {'ten': 'Bước 5: Khảo sát', 'trang_thai': 'chua_bat_dau', 'trich_dan': 'OPP12 | Bước 5', 'khoa': 'table:OPP:7#1'}
    row = service._candidate(entry, {'file_id': 'f-2'})
    waiting = filerows._item_from_row(row, '', 'm1', '2026-12-01', _ctx(), 'u1')
    from open_webui.tracker.schema import to_review
    state = ProjectState(cho_xac_nhan=[to_review(waiting, 'Bước dự kiến')])
    rest, kept, settled = service._unchanged_rows([row], state, [], 'm2')
    assert rest == [] and not kept and settled == 1
    rest, _, _ = service._unchanged_rows([row], ProjectState(), [], 'm2', [to_review(waiting, 'x')])
    assert rest == []


def _plan_sheet(rows: list[list[str]]) -> list[tuple[int, list[str]]]:
    head = [['KẾ HOẠCH THÁNG 12'], ['STT', 'Việc', 'Phụ trách', 'Hạn']]
    return [(n, r) for n, r in enumerate(head + rows, 1)]


def test_a_newer_version_of_a_sheet_asks_only_about_its_new_rows():
    # bd2-report-proj-26: v1.1, v1.2, v1.3 of one plan; each version used to be read whole.
    from open_webui.tracker import fastrows

    roles = {'A': 'ma', 'B': 'ten_viec', 'C': 'phu_trach', 'D': 'han'}
    asked: list[str] = []

    async def ask(prompt: str, max_tokens: int) -> dict:
        asked.append(prompt)
        if 'Mặc định mỗi dòng' in prompt:
            return {'khong_phai_viec': [], 'ten': {}}
        return {'phu_trach': {'1': ['Thủy']}, 'han': {'2': '2026-12-10'}}

    old = _plan_sheet([['1', 'Gặp BTC', 'Thủy', '10/12/2026'], ['2', 'Gửi báo giá VNPT', 'Thủy', '10/12/2026']])
    new = _plan_sheet([['1', 'Gặp BTC', 'Thủy', '10/12/2026'], ['2', 'Gửi báo giá VNPT', 'Thủy', '10/12/2026'],
                       ['3', 'Demo SIEM cho Sở TT', 'Thủy', '10/12/2026']])
    report: dict = {}
    first = asyncio.run(fastrows.read_sheet('v1.2.xlsx', 'KH', old, 3, roles, ask, '2026-12-02', report))
    rows_prompts = [p for p in asked if 'Mặc định mỗi dòng' in p]
    assert len(first['tasks']) == 2 and len(rows_prompts) == 1
    asked.clear()
    second = asyncio.run(fastrows.read_sheet('v1.3.xlsx', 'KH', new, 3, roles, ask, '2026-12-02', report))
    rows_prompts = [p for p in asked if 'Mặc định mỗi dòng' in p]
    assert [t['ten'] for t in second['tasks']] == ['Gặp BTC', 'Gửi báo giá VNPT', 'Demo SIEM cho Sở TT']
    assert len(rows_prompts) == 1 and 'Demo SIEM' in rows_prompts[0] and 'Gặp BTC' not in rows_prompts[0]
    assert not any('Các giá trị khác nhau' in p for p in asked)  # owners and deadlines read before
    assert second['tasks'][0]['phu_trach'] == ['Thủy'] and second['tasks'][2]['han'] == '2026-12-10'
    assert report['fast_rows_known'] == 2


def test_what_was_learnt_of_a_sheet_is_asked_again_when_a_prompt_changes(monkeypatch):
    # bd3_monthly_plan_kpi_26: "06/12" in a December plan stayed read as 12 June after the date prompt was fixed.
    from open_webui.tracker import fastrows

    before = fastrows._prompts_digest()
    monkeypatch.setattr(fastrows, 'VALUES_PROMPT', fastrows.VALUES_PROMPT + ' ')
    assert fastrows._prompts_digest() != before


def test_a_sheet_with_the_same_head_keeps_its_structure():
    from open_webui.tracker import fastrows

    calls = []

    async def ask(prompt: str, max_tokens: int) -> dict:
        calls.append(prompt)
        return {'dong_du_lieu_dau': 3, 'cot': {'A': 'ma', 'B': 'ten_viec'}}

    rows = _plan_sheet([['1', 'Gặp BTC', 'Thủy', '10/12/2026']])
    one = asyncio.run(fastrows.structure('v1.2.xlsx', 'KH', rows, None, ask, False))
    two = asyncio.run(fastrows.structure('v1.3.xlsx', 'KH', rows, None, ask, False))
    assert len(calls) == 1 and one['roles'] == two['roles'] == {'A': 'ma', 'B': 'ten_viec'} and two['first'] == 3


def test_rows_a_newer_file_repeats_unchanged_keep_their_items_without_the_model():
    entry = {'ten': 'Gặp BTC', 'phu_trach': ['Thủy'], 'han': '2026-12-10', 'trang_thai': 'dang_lam',
             'trich_dan': '1 | Gặp BTC | Thủy | 10/12/2026', 'dong': 3, 'khoa': 'table:KH:3#1'}
    old = service._candidate(entry, {'file_id': 'f-1', 'name': 'v1.2.xlsx'})
    moved = service._candidate({**entry, 'dong': 9, 'khoa': 'table:KH:9#1'}, {'file_id': 'f-2', 'name': 'v1.3.xlsx'})
    changed = service._candidate({**entry, 'han': '2026-12-20', 'khoa': 'table:KH:3#1'}, {'file_id': 'f-2', 'name': 'v1.3.xlsx'})
    assert old['print'] == moved['print'] != changed['print']  # where the row is does not matter, what it says does
    item = WorkItem(id='k1', ten='Gặp BTC', trang_thai='dang_lam', nguon=['msg:m1', 'file:f-1'], dong_tep=[old['print']])
    closed_print = service._candidate({**entry, 'ten': 'Ký HĐ'}, {'file_id': 'f-1'})['print']
    state = ProjectState(hang_muc=[item])
    rest, kept, closed_same = service._unchanged_rows(
        [moved, changed, {**moved, 'print': closed_print}], state, [{'id': 'c1', 'dong_tep': [closed_print]}], 'm2')
    assert rest == [changed] and kept == {'k1'} and closed_same == 1
    assert 'file:f-2' in item.nguon and 'msg:m2' in item.nguon
    # A file's dropped list never takes the items it repeats unchanged.
    choice = {'refs': {}, 'answer': {}, 'decided': {}, 'dropped': []}
    assert filerows.KEPT_NOTE.format(count=1, ids='#k1').count('#k1') == 1 and choice


def test_the_model_may_look_up_items_listed_in_one_line():
    delta = StateDelta.model_validate({'look_up': ['#a1', 'b2'], 'summary': ''})
    assert delta.xem_them == ['a1', 'b2'] and not delta.cap_nhat


def test_file_rows_list_every_item_first_in_the_same_order_then_the_closest():
    items = [WorkItem(id=f'i{n:03d}', ten=f'Việc số {n} ' + 'triển khai hệ thống ' * 6, trang_thai='chua_bat_dau',
                      phu_trach=['Nguyễn Văn An'], han='2026-12-20') for n in range(400)]
    block, shown = filerows._items_block(items, [7, 3], None)
    index, details = block.split('Chi tiết các việc gần')
    assert index.index('i000') < index.index('i399') and len(shown) == 400
    assert details.index('i007') < details.index('i003')
    again, _ = filerows._items_block(items, [5], None)
    assert again.split('Chi tiết')[0] == block.split('Chi tiết')[0]  # the same start for every call on one list


def test_the_whole_list_review_answers_one_line_per_group(monkeypatch):
    items = [WorkItem(id=i, ten=f'Việc {i}', trang_thai='chua_bat_dau', tao_luc='2026-12-10') for i in ('a1', 'b2', 'c3')]
    state = ProjectState(hang_muc=items)

    async def fake_text(messages, **kwargs):
        return '#b2 #a1 > #a1 | Việc | cùng việc\n#c3 > #c3 | Việc | một mình\nKHONG'

    monkeypatch.setattr(llm, 'generate_text', fake_text)
    merged = asyncio.run(dedupe.review_all('bd2', state, {}, [], '2026-12-12'))
    assert merged == {'b2'} and [i.id for i in state.hang_muc] == ['a1', 'c3']


def test_a_group_whose_object_is_not_in_every_item_is_not_merged(monkeypatch):
    # bd2-si-ent&sme: the HCTech plan's steps merged into the Nexthub plan's steps of the same names.
    items = [
        WorkItem(id='n1', ten='Xác nhận tồn kho và lịch hàng – Nexthub_FW&EDR', trang_thai='chua_bat_dau',
                 nguon=['table:Nexthub_FW_EDR:12#1']),
        WorkItem(id='h1', ten='Xác nhận tồn kho và lịch hàng', trang_thai='chua_bat_dau', nguon=['table:HCTech_Firewall:9#1']),
        WorkItem(id='n2', ten='Xác nhận tồn kho, lịch hàng sẵn sàng', trang_thai='chua_bat_dau',
                 nguon=['table:Nexthub_FW_EDR:12#1']),
    ]
    state = ProjectState(hang_muc=items)

    async def fake_text(messages, **kwargs):
        return '#n1 #h1 > #n1 | Nexthub FW&EDR | cùng xác nhận tồn kho\n#n1 #n2 > #n1 | Nexthub FW EDR | cùng việc'

    monkeypatch.setattr(llm, 'generate_text', fake_text)
    counts: dict = {}
    merged = asyncio.run(dedupe.review_all('bd2-si', state, counts, [], '2026-12-12'))
    assert merged == {'n2'} and counts['ra_trung_bo'] == 1 and {i.id for i in state.hang_muc} == {'n1', 'h1'}


def test_different_rows_of_one_file_are_never_merged():
    # hcm_teh_presale: "Chốt scope, sizing" and "Lập BoM/dự toán" of one customer, two rows of one plan, merged into one.
    a = WorkItem(id='a', ten='Chốt scope, sizing – HuaNa | SOC', trang_thai='chua_bat_dau',
                 nguon=['msg:m1', 'file:f1', 'table:Plan:4#1'])
    b = WorkItem(id='b', ten='Lập BoM/dự toán – HuaNa | SOC', trang_thai='chua_bat_dau', nguon=['msg:m1', 'file:f1', 'table:Plan:5#1'])
    a2 = WorkItem(id='a2', ten='Chốt scope, sizing – HuaNa | SOC', trang_thai='chua_bat_dau',
                  nguon=['msg:m2', 'file:f2', 'table:Plan:4#1'])
    assert dedupe._rows_of_one_file([a, b])
    assert not dedupe._rows_of_one_file([a, a2])  # the same row in two versions of the file
    other_sheet = WorkItem(id='c', ten='Chốt scope – HuaNa', trang_thai='chua_bat_dau',
                           nguon=['msg:m1', 'file:f1', 'table:Kich ban:2#1'])
    assert not dedupe._rows_of_one_file([a, other_sheet])  # two sheets of one file may write the same work
    assert not dedupe._rows_of_one_file([a, WorkItem(id='m', ten='Lập BoM SOC cho HuaNa', trang_thai='dang_lam',
                                                     nguon=['msg:m3'])])


def test_the_whole_list_review_points_at_pairs_of_one_table_entry_or_one_day():
    # bd2: the weekly row 87 read once without an owner and once with Vũ Tuấn Long; bd3: one quote in two messages.
    a = WorkItem(id='a', ten='Bộ Tài chính – Phối hợp OPP IAM/MFA', trang_thai='chua_bat_dau', han='2026-12-11',
                 nguon=['file:f1', 'table:Ke hoach:87#1'])
    b = WorkItem(id='b', ten='Bộ Tài chính – phối hợp OPP IAM/MFA', phu_trach=['Vũ Tuấn Long'], trang_thai='chua_bat_dau',
                 han='2026-12-11', nguon=['file:f2', 'table:Ke hoach:87#1'])
    c = WorkItem(id='c', ten='Thực hiện báo giá Pentest – VNDATAX', trang_thai='chua_bat_dau', han='2026-12-18', nguon=['msg:1'])
    d = WorkItem(id='d', ten='Thực hiện báo giá Pentest với VNDATAX', trang_thai='chua_bat_dau', han='2026-12-18', nguon=['msg:2'])
    e = WorkItem(id='e', ten='Rà soát doanh thu tuần 3', trang_thai='chua_bat_dau', han='2026-12-18', nguon=['msg:3'])
    hints = dedupe._hints([a, b, c, d, e])
    assert '#a #b: cùng mục 87 của bảng "Ke hoach"' in hints and '#c #d: cùng hạn 2026-12-18' in hints
    assert '#e' not in hints and dedupe._hints([e]) == ''


def test_the_company_named_as_owner_is_nobody_else():
    # epj: v3.12 row B.3 "Cấu hình cặp NGFW 1050", owner NCS, done; the item Huy Đào reported stayed overdue.
    item = WorkItem(id='x', ten='Cấu hình cặp NGFW 1050', phu_trach=['Huy Đào'], trang_thai='chua_bat_dau',
                    nguon=['msg:m1'])
    row = {'ten': 'Cấu hình cặp NGFW 1050 (HA)', 'phu_trach': ['NCS'], 'key': 'table:KH:B.3#1'}
    assert not filerows._other_peoples_row(item, row, _ctx(), 'u1')
    assert filerows._other_peoples_row(item, {**row, 'phu_trach': ['Nguyễn Tuấn Đạt']}, _ctx(), 'u1')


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
