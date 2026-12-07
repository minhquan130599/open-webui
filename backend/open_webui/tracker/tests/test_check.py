"""The second look at what the update model proposes (check.py): only confirmed values are applied, a change the
model cannot tie to its item never overwrites it (no database; the model is faked)."""

import asyncio
import json

from open_webui.tracker import check, llm
from open_webui.tracker.prompts import PromptMessage
from open_webui.tracker.schema import Assignment, ItemChange, NewItem, StateDelta, WorkItem

NS = 1_764_633_600 * 10**9  # 2026-12-01


def _readable():
    return {
        'm1': PromptMessage(id='a', created_at=NS, user_name='Vũ Tuấn Long',
                            content='cập nhật lại report theo mẫu mới nhé @Vương Bá Tuấn @Chu Thị Thanh Thủy'),
        'm2': PromptMessage(id='b', created_at=NS, user_name='Hoàng Thị Thùy Dương',
                            content='nhờ mọi người note lại tiến độ các deal đang follow trước 30/11'),
    }


def _changes(*changes):
    delta = StateDelta()
    delta.cap_nhat = list(changes)  # set directly: the answer's validator takes the model's dicts
    return delta


def _run(delta, answers_by_word, items=None):
    async def fake(messages, **kwargs):
        prompt = messages[-1]['content']
        for word, answer in answers_by_word.items():
            if word in prompt:
                return json.dumps(answer, ensure_ascii=False)
        return 'không phải json'

    real = llm.generate_text
    llm.generate_text = fake
    try:
        counts, record = {}, []
        pending = asyncio.run(check.check_delta('bd2', delta, _readable(), {'m1': 'msg:a', 'm2': 'msg:b'},
                                                {i.id: i for i in items or []}, '2026-12-01', counts, record))
    finally:
        llm.generate_text = real
    return pending, counts, record


M14 = WorkItem(id='i14', ten='Note lại tiến độ các deal đang follow', han='2026-11-30', trang_thai='chua_bat_dau',
               phu_trach=['Hoàng Thị Thùy Dương'])


def test_a_message_about_other_work_never_overwrites_an_item():
    change = ItemChange(id='i14', ten='Cập nhật lại report theo mẫu mới', nguon=['m1'],
                        giao_cho=Assignment(ten=['Vương Bá Tuấn', 'Chu Thị Thanh Thủy'], thay_the=True))
    delta = _changes(change)
    pending, counts, _ = _run(delta, {'đổi tên thành': {'cung_viec': False, 'ten': False, 'nguoi': True, 'ly_do': 'việc khác'}},
                              [M14])
    assert delta.cap_nhat == []  # the M14 item is left as it was
    new = delta.hang_muc_moi[0]
    assert new.ten == 'Cập nhật lại report theo mẫu mới' and new.han is None
    assert new.giao_cho.ten == ['Vương Bá Tuấn', 'Chu Thị Thanh Thủy']
    assert counts['doi_ten_thanh_viec_moi'] == 1 and pending == []  # the message never names the item: new work


def test_a_change_not_surely_about_the_item_waits_for_a_manager():
    change = ItemChange(id='i14', trang_thai='hoan_thanh', nguon=['m2'])
    delta = _changes(change)
    pending, counts, _ = _run(delta, {'cập nhật việc đang có': {'trang_thai': False, 'ly_do': 'không rõ'}}, [M14])
    assert delta.cap_nhat == [] and len(pending) == 1
    assert pending[0]['tin_lien_quan'] == ['msg:b'] and 'Kiểm tra lại' in pending[0]['ly_do']


def test_only_confirmed_values_of_a_change_are_applied():
    change = ItemChange(id='i14', trang_thai='hoan_thanh', han='2026-12-05', tien_do=30, nguon=['m2'],
                        giao_cho=Assignment(kieu='ca_nhom'))
    delta = _changes(change)
    _, counts, _ = _run(delta, {'cập nhật việc đang có': {'cung_viec': True, 'nguoi': True, 'han': False,
                                                         'trang_thai': False, 'tien_do': False}}, [M14])
    kept = delta.cap_nhat[0]
    assert (kept.trang_thai, kept.han, kept.tien_do) == (None, None, None)
    assert kept.giao_cho.kieu == 'ca_nhom'
    assert counts['kiem_tra_bo_han'] == counts['kiem_tra_bo_trang_thai'] == counts['kiem_tra_bo_tien_do'] == 1


def test_new_work_the_message_does_not_give_waits_and_unconfirmed_owner_is_left_empty():
    ask_ai = NewItem(ten='Thống kê tiến độ các deal', nguon=['m2'])
    real = NewItem(ten='Note lại tiến độ các deal đang follow', han='2026-11-30', nguon=['m2'],
                   giao_cho=Assignment(ten=['Lê Duy']))
    delta = StateDelta(hang_muc_moi=[ask_ai, real])
    pending, _, _ = _run(delta, {'Thống kê': {'la_viec': False, 'ly_do': 'nhờ trợ lý'},
                                 'Note lại': {'la_viec': True, 'nguoi': False, 'han': True}})
    assert [n.ten for n in delta.hang_muc_moi] == ['Note lại tiến độ các deal đang follow']
    assert delta.hang_muc_moi[0].giao_cho is None and delta.hang_muc_moi[0].han == '2026-11-30'
    assert len(pending) == 1 and pending[0]['ten'] == 'Thống kê tiến độ các deal'


def test_work_split_off_a_wrong_item_is_checked_again_as_new_work():
    # The values were judged against the wrong item ("not that item, so not its owner"): asked again as new work.
    change = ItemChange(id='i14', ten='Cập nhật lại report theo mẫu mới', han='2026-12-05', nguon=['m1'],
                        giao_cho=Assignment(ten=['Vương Bá Tuấn', 'Chu Thị Thanh Thủy'], thay_the=True))
    delta = _changes(change)
    pending, counts, record = _run(delta, {
        'đổi tên thành': {'cung_viec': False, 'ten': False, 'nguoi': False, 'han': False, 'ly_do': 'việc khác'},
        '- Việc: Cập nhật lại report': {'la_viec': True, 'nguoi': True, 'han': False},
    }, [M14])
    new = delta.hang_muc_moi[0]
    assert delta.cap_nhat == [] and pending == []
    assert new.giao_cho.ten == ['Vương Bá Tuấn', 'Chu Thị Thanh Thủy'] and new.han is None
    assert counts['kiem_tra'] == 1 and len(record[0]['kiem_tra']) == 1  # asked once, as new work


def test_unclear_changes_from_one_message_wait_as_one_entry():
    other = WorkItem(id='i15', ten='Rà soát danh sách khách', han='2026-12-10', trang_thai='dang_lam')
    delta = _changes(ItemChange(id='i14', han='2026-12-05', nguon=['m2']), ItemChange(id='i15', han='2026-12-15', nguon=['m2']))
    pending, counts, _ = _run(delta, {'cập nhật việc đang có': {'cung_viec': False, 'han': False, 'ly_do': 'việc khác'}},
                              [M14, other])
    assert delta.cap_nhat == [] and len(pending) == 1 and counts['kiem_tra_khong_ro_viec'] == 2
    assert 'Note lại tiến độ' in pending[0]['ten'] and 'Rà soát danh sách khách' in pending[0]['ten']


def test_an_unreadable_check_leaves_the_proposal_as_it_was():
    new = NewItem(ten='Việc X', han='2026-12-03', nguon=['m1'])
    delta = StateDelta(hang_muc_moi=[new])
    pending, counts, record = _run(delta, {})
    assert delta.hang_muc_moi[0].han == '2026-12-03' and pending == []
    assert counts['kiem_tra_loi'] == 1 and record[0]['kiem_tra'][0]['loi']


def test_a_change_on_the_wrong_item_is_dropped_never_made_new_work_from_the_message():
    # The check only verifies: a change not about its item is dropped; the message, with no other outcome, waits.
    # Copying words of the message into new work made duplicates (vncert26105 M8, cahn26124 M7).
    change = ItemChange(id='i14', han='2026-12-05', nguon=['m1'], giao_cho=Assignment(ten=['Vương Bá Tuấn']))
    delta = _changes(change)
    pending, counts, _ = _run(delta, {'cập nhật việc đang có': {'ly_do': 'việc khác', 'cung_viec': False, 'han': False}},
                              [M14])
    assert delta.cap_nhat == [] and delta.hang_muc_moi == [] and len(pending) == 1
    assert pending[0]['ten'] == 'Có thể cập nhật "Note lại tiến độ các deal đang follow"'
    assert pending[0]['chi_tiet'][0].startswith('Tin: cập nhật lại report')


def test_the_check_answer_is_held_to_the_keys_asked():
    # The model once wrote "trang_thati": a cancelling it had confirmed was dropped. The schema allows only the keys asked.
    schema = check._answer_schema(['cung_viec', 'trang_thai'])
    assert schema['required'] == ['ly_do', 'cung_viec', 'trang_thai']
    assert schema['additionalProperties'] is False
    assert schema['properties']['trang_thai'] == {'type': 'boolean'}
    seen = {}

    async def fake(messages, **kwargs):
        seen.update(kwargs)
        return '{"la_viec": true, "ly_do": "x"}'

    real = llm.generate_text
    llm.generate_text = fake
    try:
        assert asyncio.run(check._ask('p', ['la_viec'])) == {'la_viec': True, 'ly_do': 'x'}
    finally:
        llm.generate_text = real
    assert seen['json_schema']['required'] == ['ly_do', 'la_viec']  # the reason first (vncert26105 M6)


def test_a_blocker_not_confirmed_is_not_written():
    # hcm-bd4-prj-nonbca-26 M6: a request to review a date was written as the item's blocker.
    change = ItemChange(id='i14', vuong_mac='Ngày dự kiến ký không phù hợp thực tế', nguon=['m2'])
    delta = _changes(change)
    _, counts, record = _run(delta, {'Note lại tiến độ': {'cung_viec': True, 'vuong_mac': False,
                                                               'ly_do': 'là đề nghị cập nhật'}}, [M14])
    assert delta.cap_nhat[0].vuong_mac is None and counts['kiem_tra_bo_vuong_mac'] == 1
    assert 'vuong_mac' in check._answer_schema(['cung_viec', 'vuong_mac'])['required']


def test_a_new_item_without_a_stated_status_is_not_started():
    # hcm-bd4-prj-nonbca-26 M7: "Đề nghị … bổ sung ngày kí dự kiến" became "đang làm" (the old default).
    from open_webui.tracker.schema import ProjectState, apply_delta

    delta = StateDelta.model_validate({'tasks': [
        {'title': 'Bổ sung ngày ký dự kiến cho các trường hợp KT2', 'source': ['m1']},
        {'title': 'Triển khai EDR', 'status': 'doing', 'source': ['m1']}]})
    assert delta.hang_muc_moi[0].trang_thai is None and delta.hang_muc_moi[1].trang_thai == 'dang_lam'
    state, _ = apply_delta(ProjectState(), delta, {'m1': 'msg:a'}, '2026-12-01')
    assert [i.trang_thai for i in state.hang_muc] == ['chua_bat_dau', 'dang_lam']
    # A status the check did not confirm: not started too; an item it is matched to keeps its own.
    again = StateDelta.model_validate({'tasks': [{'title': 'Triển khai EDR', 'source': ['m1']}]})
    state, _ = apply_delta(state, again, {'m1': 'msg:a'}, '2026-12-02')
    assert state.hang_muc[1].trang_thai == 'dang_lam'


def _one_message(text: str) -> dict:
    return {'m1': PromptMessage(id='a', created_at=NS, user_name='Đỗ Dũng Việt Hà', content=text)}


def _run_on(readable, delta, answers_by_word, items=None):
    async def fake(messages, **kwargs):
        prompt = messages[-1]['content']
        for word, answer in answers_by_word.items():
            if word in prompt:
                return json.dumps(answer, ensure_ascii=False)
        return 'không phải json'

    real = llm.generate_text
    llm.generate_text = fake
    try:
        counts, record = {}, []
        pending = asyncio.run(check.check_delta('vn', delta, readable, {'m1': 'msg:a'},
                                                {i.id: i for i in items or []}, '2026-11-26', counts, record))
    finally:
        llm.generate_text = real
    return pending, counts, record


def test_a_status_not_confirmed_is_left_empty_never_replaced_by_the_check():
    # The check answers yes / no about what was proposed; it does not write values of its own.
    readable = _one_message('Cập nhật ngày 18/11: Đã hoàn thành chia 160 nhóm các đơn vị triển khai theo kế hoạch.')
    new = NewItem(ten='Chia 160 nhóm các đơn vị triển khai', trang_thai='dang_lam', nguon=['m1'])
    _run_on(readable, StateDelta(hang_muc_moi=[new]), {'Chia 160 nhóm': {
        'ly_do': 'tin báo đã hoàn thành', 'la_viec': True, 'trang_thai': False}})
    assert new.trang_thai is None
    assert set(check._answer_schema(['la_viec', 'trang_thai'])['properties']) == {'ly_do', 'la_viec', 'trang_thai'}


def test_a_change_denied_while_the_message_is_recorded_makes_no_waiting_entry():
    # vncert26105 M8: its new work was kept; the change it was also written as ("may update the perf check") made a
    # waiting entry named after the raw message.
    text = 'Đã cài đặt xong EDR. Cần đồng bộ thời gian nộp báo cáo với VNCERT'
    readable = _one_message(text)
    new = NewItem(ten='Đồng bộ thời gian nộp báo cáo với VNCERT', nguon=['m1'])
    item = WorkItem(id='p1', ten='Kiểm tra hiệu năng máy')
    delta = StateDelta(hang_muc_moi=[new])
    delta.cap_nhat = [ItemChange(id='p1', ket_qua='Đã cài đặt xong EDR', nguon=['m1'])]
    pending, counts, _ = _run_on(readable, delta, {
        'cập nhật việc đang có': {'ly_do': 'việc khác', 'cung_viec': False},
        '- Việc: Đồng bộ': {'ly_do': '', 'la_viec': True}}, [item])
    assert pending == [] and counts['kiem_tra_bo_thay_doi'] == 1 and [n.ten for n in delta.hang_muc_moi] == [new.ten]
    # Alone, the same unsure change waits, named after the item, the message in its details.
    alone = StateDelta()
    alone.cap_nhat = [ItemChange(id='p1', ket_qua='Đã cài đặt xong EDR', nguon=['m1'])]
    pending, _, _ = _run_on(readable, alone, {'cập nhật việc đang có': {'ly_do': 'việc khác', 'cung_viec': False}}, [item])
    assert pending[0]['ten'] == 'Có thể cập nhật "Kiểm tra hiệu năng máy"' and pending[0]['chi_tiet'][0].startswith('Tin: ')




def test_a_percentage_no_message_writes_is_not_kept():
    # cahn26124 M8: "Đã cài đặt thử nghiệm tại PH04 1 máy và đang theo dõi" proposed and confirmed as 10%.
    readable = _one_message('Đã cài đặt thử nghiệm tại PH04 1 máy và đang theo dõi. Báo cáo 70% xong phần A.')
    invented = NewItem(ten='Cài đặt thử nghiệm tại PH04', tien_do=10, nguon=['m1'])
    written = NewItem(ten='Phần A', tien_do=70, nguon=['m1'])
    _, counts, _ = _run_on(readable, StateDelta(hang_muc_moi=[invented, written]), {
        'Cài đặt thử nghiệm': {'ly_do': '', 'la_viec': True}, 'Phần A': {'ly_do': '', 'la_viec': True, 'tien_do': True}})
    assert invented.tien_do is None and written.tien_do == 70 and counts['tien_do_khong_co_trong_tin'] == 1


def test_the_values_of_a_change_are_judged_on_the_message_alone():
    # test-k9-meo M11 "Chưa bắt đầu - 100%": the check denied done 100% because the item's details said "12/40 máy chủ".
    readable = _one_message('Nâng cấp phiên bản EDR cho máy chủ HDBank\nTrạng thái và tiến độ: Chưa bắt đầu - 100%')
    item = WorkItem(id='e1', ten='Nâng cấp phiên bản EDR cho máy chủ HDBank', trang_thai='dang_lam', tien_do=30,
                    chi_tiet=['Kết quả báo cáo 02/12: Đã nâng cấp 12/40 máy chủ'])
    delta = StateDelta()
    delta.cap_nhat = [ItemChange(id='e1', trang_thai='hoan_thanh', tien_do=100, nguon=['m1'])]
    prompts = []

    async def fake(messages, **kwargs):
        prompts.append(messages[-1]['content'])
        if 'Việc đang có:' in messages[-1]['content']:
            return json.dumps({'ly_do': 'cùng việc', 'cung_viec': True})
        return json.dumps({'ly_do': '100% là xong', 'trang_thai': True, 'tien_do': True,
                           'cau_trang_thai': 'Trạng thái và tiến độ: Chưa bắt đầu - 100%'})

    real = llm.generate_text
    llm.generate_text = fake
    try:
        counts, record = {}, []
        asyncio.run(check.check_delta('m', delta, readable, {'m1': 'msg:a'}, {'e1': item}, '2026-12-05', counts, record))
    finally:
        llm.generate_text = real
    identity, values = [p for p in prompts if "=== D1" not in p]  # the done asked again comes after
    assert '12/40' in identity and '→ cung_viec' in identity and '→ trang_thai' not in identity
    assert '12/40' not in values and '→ trang_thai' in values and '→ tien_do' in values
    assert (delta.cap_nhat[0].trang_thai, delta.cap_nhat[0].tien_do) == ('hoan_thanh', 100)
    # Not about the item: the values are not asked at all.
    other = StateDelta()
    other.cap_nhat = [ItemChange(id='e1', trang_thai='hoan_thanh', nguon=['m1'])]
    prompts.clear()

    async def deny(messages, **kwargs):
        prompts.append(messages[-1]['content'])
        return json.dumps({'ly_do': 'việc khác', 'cung_viec': False})

    llm.generate_text = deny
    try:
        asyncio.run(check.check_delta('m', other, readable, {'m1': 'msg:a'}, {'e1': item}, '2026-12-05', {}, []))
    finally:
        llm.generate_text = real
    assert len(prompts) == 1 and other.cap_nhat == []


def test_an_update_of_unclear_work_waits_with_the_possible_items():
    # pentest-bộ-tài-chính M9 "cập nhật trạng thái task đang thực hiện 50%": the model could not tell which task and
    # put it in "no task", the update was lost. "unclear" sends it to the waiting list with the possible items.
    delta = StateDelta.model_validate({'unclear': {'m1': {'why': 'không nêu task nào', 'tasks': ['i14', 'zz']}}})
    assert delta.chua_ro == {'m1': {'ly_do': 'không nêu task nào', 'ids': ['i14', 'zz']}}
    pending, counts, record = _run(delta, {}, items=[M14])
    assert len(pending) == 1 and 'Note lại tiến độ các deal đang follow' in pending[0]['ten']
    assert counts['tin_khong_ro_viec'] == 1


def test_the_possible_items_are_read_with_or_without_the_hash():
    # pentest M9: the model wrote "#0db8c593"; the ids were not found and the entry said "một việc đang có".
    delta = StateDelta.model_validate({'unclear': {'m1': {'why': 'không nêu task nào', 'tasks': ['#i14']}}})
    pending, _, _ = _run(delta, {}, items=[M14])
    assert pending[0]['ten'] == 'Có thể cập nhật "Note lại tiến độ các deal đang follow"'


def test_without_possible_items_the_senders_open_work_is_shown():
    mine = WorkItem(id='t1', ten='Gia hạn gói dịch vụ', phu_trach=['Vũ Tuấn Long'], trang_thai='bi_chan')
    done = WorkItem(id='t2', ten='Họp kỹ thuật', phu_trach=['Vũ Tuấn Long'], trang_thai='hoan_thanh')
    delta = StateDelta.model_validate({'unclear': {'m1': {'why': 'không nêu task nào', 'tasks': []}}})
    pending, _, _ = _run(delta, {}, items=[M14, mine, done])
    assert pending[0]['ten'] == 'Có thể cập nhật "Gia hạn gói dịch vụ"'


def _fake_check(answers_by_word, seen=None):
    async def fake(messages, **kwargs):
        prompt = messages[-1]['content']
        if seen is not None:
            seen.append(prompt)
        return json.dumps(next((a for w, a in answers_by_word.items() if w in prompt), {}), ensure_ascii=False)
    return fake


def test_a_rejected_change_is_returned_to_be_read_again():
    readable = _one_message('k/h hẹn chiều tối 18/11 sang trao đổi nhé')
    item = WorkItem(id='p1', ten='Gia hạn gói dịch vụ', phu_trach=['Đỗ Dũng Việt Hà'])
    delta = StateDelta()
    delta.cap_nhat = [ItemChange(id='p1', go_vuong_mac=True, nguon=['m1'])]
    real = llm.generate_text
    llm.generate_text = _fake_check({'cập nhật việc đang có': {'ly_do': 'không liên quan', 'cung_viec': False}})
    try:
        counts, reread = {}, {}
        pending = asyncio.run(check.check_delta('vn', delta, readable, {'m1': 'msg:a'}, {'p1': item}, '2026-11-18',
                                                counts, [], reread=reread))
    finally:
        llm.generate_text = real
    assert pending == [] and delta.cap_nhat == []
    assert reread == {('m1',): [('Gia hạn gói dịch vụ', 'không liên quan', [], 'p1')]}


def test_work_the_check_does_not_confirm_waits_with_its_deadline():
    readable = _one_message('Dự kiến 20/12 mở thầu')
    delta = StateDelta(hang_muc_moi=[NewItem(ten='Mở thầu', han='2026-12-20', nguon=['m1'])])
    pending, _, _ = _run_on(readable, delta, {'- Việc: Mở thầu': {'ly_do': 'không phải việc', 'la_viec': False}})
    assert pending[0]['ten'] == 'Mở thầu' and pending[0]['han'] == '2026-12-20'


def test_the_item_is_shown_with_the_day_it_was_recorded():
    item = WorkItem(id='p1', ten='Update báo cáo tuần', tao_luc='2026-11-26')
    readable = _one_message('cập nhật lại report theo mẫu mới nhé')
    delta = StateDelta()
    delta.cap_nhat = [ItemChange(id='p1', ten='Update report theo mẫu mới', nguon=['m1'])]
    seen = []
    real = llm.generate_text
    llm.generate_text = _fake_check({'': {'ly_do': 'yêu cầu mới', 'cung_viec': False, 'ten': False}}, seen)
    try:
        asyncio.run(check.check_delta('vn', delta, readable, {'m1': 'msg:a'}, {'p1': item}, '2026-12-01', {}, []))
    finally:
        llm.generate_text = real
    assert 'ghi nhận từ ngày 26/11/2026' in seen[0]


def test_a_message_read_again_after_a_rejected_change_can_give_new_work():
    # pentest M2: "@Tiến k/h hẹn chiều tối 18/11 sang trao đổi… note task này" was written as a change of the only
    # open item, rejected, and the work for Tiến was lost to the waiting list. Read again, it is new work.
    from open_webui.tracker import service
    from open_webui.tracker.schema import ProjectState

    readable = _one_message('k/h hẹn chiều tối 18/11 sang trao đổi nhé, note task này')
    item = WorkItem(id='p1', ten='Gia hạn gói dịch vụ', phu_trach=['Đỗ Dũng Việt Hà'])
    delta = StateDelta()
    rejected = {('m1',): [('Gia hạn gói dịch vụ', 'không liên quan', [], 'p1')]}
    chat = [{'role': 'system', 'content': 's'}, {'role': 'user', 'content': 'u'}]
    asked = []

    async def update(messages, **kwargs):
        asked.append(messages[-1]['content'])
        again = StateDelta(hang_muc_moi=[NewItem(ten='Trao đổi với khách hàng', han='2026-11-18', nguon=['m1'])])
        again.cap_nhat = [ItemChange(id='p1', go_vuong_mac=True, nguon=['m1'])]  # the same rejected change: dropped
        return again

    real_update, real_text = llm.generate_state_update, llm.generate_text
    llm.generate_state_update = update
    llm.generate_text = _fake_check({'- Việc: Trao đổi': {'ly_do': 'giao việc', 'la_viec': True, 'han': True}})
    try:
        counts, answers = {}, []
        pending = asyncio.run(service._reread_rejected(
            chat, delta, rejected, readable, {'m1': 'msg:a'}, ['m1'], ['p1'], ProjectState(hang_muc=[item]), {}, 'vn',
            '2026-11-18', counts, answers))
    finally:
        llm.generate_state_update, llm.generate_text = real_update, real_text
    assert 'không nói về việc đó' in asked[0] and '#p1 "Gia hạn gói dịch vụ"' in asked[0]
    assert pending == [] and [n.ten for n in delta.hang_muc_moi] == ['Trao đổi với khách hàng'] and delta.cap_nhat == []
    assert counts['doc_lai_tin_bi_bac'] == 1 and counts['doc_lai_tin_bi_bac_ghi_nhan'] == 1


def test_a_message_still_unclear_after_reading_again_waits_with_the_item():
    from open_webui.tracker import service
    from open_webui.tracker.schema import ProjectState

    readable = _one_message('task đang làm 50%')
    item = WorkItem(id='p1', ten='Gia hạn gói dịch vụ')
    rejected = {('m1',): [('Gia hạn gói dịch vụ', 'không rõ', [], 'p1')]}

    async def update(messages, **kwargs):
        return StateDelta(khong_viec={'m1': 'không rõ việc'})

    real_update = llm.generate_state_update
    llm.generate_state_update = update
    try:
        pending = asyncio.run(service._reread_rejected(
            [{'role': 'user', 'content': 'u'}], StateDelta(), rejected, readable, {'m1': 'msg:a'}, ['m1'], ['p1'],
            ProjectState(hang_muc=[item]), {}, 'vn', '2026-11-18', {}, []))
    finally:
        llm.generate_state_update = real_update
    assert [p['ten'] for p in pending] == ['Có thể cập nhật "Gia hạn gói dịch vụ"']


def test_edited_text_message_does_not_retract_items_from_another_messages_file():
    """An item read from a file sent with one message and updated by a text message: editing the text message does
    not take the file away from the item (the file was never on it). A file really removed from it still does."""
    from types import SimpleNamespace

    from open_webui.tracker import service
    from open_webui.tracker.schema import ProjectState

    item = WorkItem(id='a1', ten='Lập kế hoạch Pentest', nguon=['file:f1', 'table:KHCV:5#1', 'msg:m5'])
    own = WorkItem(id='a2', ten='Việc trong tệp của tin sửa', nguon=['file:f2', 'msg:m9'])
    state = ProjectState(hang_muc=[item, own])
    edited = [SimpleNamespace(id='m5', data={'files': []}), SimpleNamespace(id='m9', data={'files': []})]
    review = []
    removed = service._retract(state, set(), edited, review, attached={'file:f1'})
    assert removed == ['Việc trong tệp của tin sửa'] and [i.id for i in state.hang_muc] == ['a1']
    assert state.hang_muc[0].nguon == ['file:f1', 'table:KHCV:5#1', 'msg:m5']
    assert [r['ten'] for r in review] == ['Việc trong tệp của tin sửa']



def test_which_item_a_message_is_about_is_asked_with_the_messages_that_wrote_it_not_its_status():
    # cahn26124 M3: "máy vật lý đã cài lại Ubuntu" judged not about "Cài lại OS sang Ubuntu" because the item was still
    # "chưa bắt đầu". The identity question shows what the work is and the messages that wrote it, not its values.
    readable = {
        'm1': PromptMessage(id='a', created_at=NS, user_name='Bình', content='Phương án: cài lại OS sang Ubuntu'),
        'm2': PromptMessage(id='b', created_at=NS + 10**9, user_name='Bình', content='Máy vật lý đã cài lại Ubuntu'),
    }
    item = WorkItem(id='p1', ten='Cài lại OS máy chủ sang Ubuntu', trang_thai='chua_bat_dau', tien_do=0,
                    han='2026-11-20', phu_trach=['System'], chi_tiet=['Máy chủ đang cài OS trial'],
                    vuong_mac='Chờ backup VM', nguon=['msg:z'])
    source = PromptMessage(id='z', created_at=NS - 10**12, user_name='Minh', content='Giao System cài lại OS sang Ubuntu')
    change = ItemChange(id='p1', trang_thai='hoan_thanh', nguon=['m2'])
    delta = StateDelta()
    delta.cap_nhat = [change]
    asked_ids = []

    async def sources(ids):
        asked_ids.append(set(ids))
        return {'p1': [source]}

    seen = []
    real = llm.generate_text
    llm.generate_text = _fake_check({'Việc đang có:': {'ly_do': '', 'cung_viec': True},
                                     'Tin này cập nhật việc đang có': {'ly_do': '', 'trang_thai': True,
                                                                       'cau_trang_thai': 'Máy vật lý đã cài lại Ubuntu'}}, seen)
    try:
        asyncio.run(check.check_delta('vn', delta, readable, {'m1': 'msg:a', 'm2': 'msg:b'}, {'p1': item},
                                      '2026-11-16', {}, [], item_sources=sources))
    finally:
        llm.generate_text = real
    identity = next(p for p in seen if 'Việc đang có: Cài lại OS' in p)
    assert asked_ids == [{'p1'}]
    assert 'Giao System cài lại OS sang Ubuntu' in identity and 'Các tin đã ghi việc này' in identity
    assert 'Máy chủ đang cài OS trial' in identity and 'vướng mắc: Chờ backup VM' in identity
    for value in ('chưa bắt đầu', 'tiến độ', '20/11/2026', 'phụ trách: System'):
        assert value not in identity.split('Một trợ lý đã đọc')[0].split('</du_lieu>')[1]
    # The sender's earlier message of the call is shown before it, as context.
    assert '(Tin trước đó, chỉ để hiểu ngữ cảnh:)' in identity and 'Phương án: cài lại OS' in identity
    assert delta.cap_nhat[0].trang_thai == 'hoan_thanh'


def test_item_identity_keeps_the_first_and_latest_sources():
    item = WorkItem(id='p1', ten='Việc', nguon=['table:S:3#1'], tao_luc='2026-11-30')
    msgs = [PromptMessage(id=str(i), created_at=NS + i * 10**9, user_name='A', content=f'tin {i}') for i in range(5)]
    text = check._item_identity(item, msgs, shown={'4'})
    assert 'tin 0' in text and 'tin 2' in text and 'tin 3' in text and 'tin 1' not in text and 'tin 4' not in text
    assert 'ghi nhận từ ngày 30/11/2026' in text and 'ghi từ một dòng của tệp' in text


def _batch_fake(answers_by_word, seen):
    """Answers a batched check per proposal block (=== Pn ... ===), a single one as a whole."""
    async def fake(messages, **kwargs):
        prompt = messages[-1]['content']
        seen.append(prompt)
        if '=== P1' not in prompt:
            return json.dumps(next((a for w, a in answers_by_word.items() if w in prompt), {}), ensure_ascii=False)
        body = prompt.split('</du_lieu>', 1)[1]
        out = {}
        for block in body.split('=== P')[1:]:
            label = 'P' + block.split(' ', 1)[0]
            text = block.split('Đối chiếu từng mục', 1)[0]
            out[label] = next((a for w, a in answers_by_word.items() if w in text), {})
        return json.dumps(out, ensure_ascii=False)
    return fake


def test_the_proposals_of_one_call_are_checked_together():
    readable = _one_message('Giao Long khảo sát PH01 trước 05/12; Hà làm báo giá PH02, đã xong 50%')
    a = NewItem(ten='Khảo sát PH01', han='2026-12-05', nguon=['m1'], giao_cho=Assignment(ten=['Long']))
    b = NewItem(ten='Báo giá PH02', tien_do=50, nguon=['m1'], giao_cho=Assignment(ten=['Hà']))
    c = NewItem(ten='Thống kê việc tuần', nguon=['m1'])
    delta = StateDelta(hang_muc_moi=[a, b, c])
    seen = []
    real = llm.generate_text
    llm.generate_text = _batch_fake({'Khảo sát PH01': {'ly_do': '', 'la_viec': True, 'nguoi': True, 'han': True},
                                     'Báo giá PH02': {'ly_do': '', 'la_viec': True, 'nguoi': True, 'tien_do': False},
                                     'Thống kê': {'ly_do': 'nhờ trợ lý', 'la_viec': False}}, seen)
    try:
        counts = {}
        pending = asyncio.run(check.check_delta('vn', delta, readable, {'m1': 'msg:a'}, {}, '2026-12-01', counts, []))
    finally:
        llm.generate_text = real
    assert seen[0].count('=== P') == 3  # one call for the three proposals
    # "not work" asked again alone, with the same answer: it waits for a manager
    assert len(seen) == 2 and '=== P' not in seen[1] and 'Thống kê việc tuần' in seen[1]
    assert [n.ten for n in delta.hang_muc_moi] == ['Khảo sát PH01', 'Báo giá PH02']
    assert a.han == '2026-12-05' and b.tien_do is None and b.giao_cho.ten == ['Hà']
    assert [p['ten'] for p in pending] == ['Thống kê việc tuần'] and counts['kiem_tra'] == 3


def test_a_proposal_left_out_of_the_batched_answer_is_asked_alone():
    readable = _one_message('Long khảo sát PH01, Hà báo giá PH02')
    a, b = NewItem(ten='Khảo sát PH01', nguon=['m1']), NewItem(ten='Báo giá PH02', nguon=['m1'])
    seen = []

    async def fake(messages, **kwargs):
        prompt = messages[-1]['content']
        seen.append(prompt)
        if '=== P1' in prompt:
            return json.dumps({'P1': {'ly_do': '', 'la_viec': True}})  # P2 missing
        return json.dumps({'ly_do': '', 'la_viec': False})

    real = llm.generate_text
    llm.generate_text = fake
    try:
        asyncio.run(check.check_delta('vn', StateDelta(hang_muc_moi=[a, b]), readable, {'m1': 'msg:a'}, {}, '2026-12-01', {}, []))
    finally:
        llm.generate_text = real
    assert '=== P' not in seen[1] and 'Báo giá PH02' in seen[1]
    assert len(seen) == 3 and 'Báo giá PH02' in seen[2]  # its "not work" asked once more


def test_new_work_judged_not_work_is_kept_when_asked_again_alone_it_is_work():
    # pentest M7: plan milestones "dự kiến 20/12 mở thầu, giữa tháng 1 ký hợp đồng" judged not work in a batch.
    readable = _one_message('Update kế hoạch team Presale: dự kiến 20/12 mở thầu, giữa tháng 1/2027 ký hợp đồng')
    sign = NewItem(ten='Ký hợp đồng gói Pentest', han='2027-01-15', nguon=['m1'])
    seen = []

    async def fake(messages, **kwargs):
        prompt = messages[-1]['content']
        seen.append(prompt)
        if len(seen) == 1:
            return json.dumps({'ly_do': 'mốc kế hoạch', 'la_viec': False, 'han': False})
        return json.dumps({'ly_do': 'mốc trong kế hoạch là việc', 'la_viec': True, 'han': True})

    real = llm.generate_text
    llm.generate_text = fake
    try:
        counts = {}
        pending = asyncio.run(check.check_delta('pt', StateDelta(hang_muc_moi=[sign]), readable, {'m1': 'msg:a'}, {},
                                                '2026-12-01', counts, []))
    finally:
        llm.generate_text = real
    assert pending == [] and len(seen) == 2 and sign.han == '2027-01-15'
    assert counts['kiem_tra_viec_hoi_lai_giu'] == 1


def test_a_change_of_progress_alone_gets_the_status_the_message_reports():
    # pentest M9 "cập nhật trạng thái task đang thực hiện 50%" written as progress 50 only: left "not started".
    readable = _one_message('cập nhật trạng thái task đang thực hiện 50%')
    item = WorkItem(id='h1', ten='Hoàn thiện hồ sơ kỹ thuật', trang_thai='chua_bat_dau')
    delta = _changes(ItemChange(id='h1', tien_do=50, nguon=['m1']))
    real = llm.generate_text
    llm.generate_text = _batch_fake({'Việc đang có: Hoàn thiện': {'ly_do': '', 'cung_viec': True},
                                     'cập nhật việc đang có': {'ly_do': '', 'tien_do': True, 'trang_thai_tin': 'dang_lam',
                                                               'cau_trang_thai': 'task đang thực hiện 50%'}}, [])
    try:
        asyncio.run(check.check_delta('pt', delta, readable, {'m1': 'msg:a'}, {'h1': item}, '2026-12-01', {}, []))
    finally:
        llm.generate_text = real
    assert [(c.tien_do, c.trang_thai) for c in delta.cap_nhat] == [(50, 'dang_lam')]


def test_changes_are_asked_which_item_together_then_their_values_together():
    readable = {
        'm1': PromptMessage(id='a', created_at=NS, user_name='Bình', content='SIEM PH01 đã xong'),
        'm2': PromptMessage(id='b', created_at=NS + 10**9, user_name='Bình', content='EDR PH02 dời sang 10/12'),
    }
    siem = WorkItem(id='s1', ten='Triển khai SIEM PH01', chi_tiet=['cài 3 máy'])
    edr = WorkItem(id='e1', ten='Triển khai EDR PH02')
    delta = StateDelta()
    delta.cap_nhat = [ItemChange(id='s1', trang_thai='hoan_thanh', nguon=['m1']),
                      ItemChange(id='e1', han='2026-12-10', nguon=['m2'])]
    seen = []
    real = llm.generate_text
    llm.generate_text = _batch_fake({'Việc đang có: Triển khai SIEM': {'ly_do': '', 'cung_viec': True},
                                     'Việc đang có: Triển khai EDR': {'ly_do': 'việc khác', 'cung_viec': False},
                                     'cập nhật việc đang có: Triển khai SIEM': {'ly_do': '', 'trang_thai': True,
                                                                                 'cau_trang_thai': 'SIEM PH01 đã xong'}}, seen)
    try:
        asyncio.run(check.check_delta('vn', delta, readable, {'m1': 'msg:a', 'm2': 'msg:b'}, {'s1': siem, 'e1': edr},
                                      '2026-12-01', {}, []))
    finally:
        llm.generate_text = real
    identity, values = [p for p in seen if "=== D1" not in p]  # the done asked again comes after
    assert identity.count('=== P') == 2 and 'cài 3 máy' in identity
    assert '=== P' not in values and 'cài 3 máy' not in values  # one change left: asked alone, without the details
    assert [(c.id, c.trang_thai) for c in delta.cap_nhat] == [('s1', 'hoan_thanh')]


def test_a_new_item_the_check_finds_is_an_open_item_becomes_a_change_of_it():
    readable = _one_message('Đã cài xong SIEM cho PH01')
    item = WorkItem(id='s1', ten='Triển khai SIEM PH01', chi_tiet=['cài 3 máy'])
    other = WorkItem(id='s2', ten='Triển khai SIEM PH02')
    new = NewItem(ten='Cài SIEM cho PH01', trang_thai='hoan_thanh', nguon=['m1'])
    seen = []

    async def neighbours(news):
        return {id(n): [item, other] for n in news}

    real = llm.generate_text
    llm.generate_text = _batch_fake({'→ trung_voi': {'ly_do': 'cùng việc PH01', 'trung_voi': 's1'},
                                     '- Việc: Cài SIEM': {'ly_do': '', 'la_viec': True, 'trang_thai': True,
                                                          'cau_trang_thai': 'Đã cài xong SIEM cho PH01'}}, seen)
    try:
        counts, record = {}, []
        asyncio.run(check.check_delta('vn', StateDelta(hang_muc_moi=[new]), readable, {'m1': 'msg:a'},
                                      {'s1': item, 's2': other}, '2026-12-01', counts, record, neighbours=neighbours))
    finally:
        llm.generate_text = real
    twin_prompt = next(p for p in seen if '→ trung_voi' in p)
    assert '[s1] Triển khai SIEM PH01' in twin_prompt and '[s2] Triển khai SIEM PH02' in twin_prompt
    assert (new.viec_cu, new.quan_he, new.trang_thai) == ('s1', 'cung_viec', 'hoan_thanh')
    assert counts['kiem_tra_trung_viec'] == 1 and record[0]['kiem_tra'][0]['tra_loi']['trung_voi'] == 's1'
    # An id that was not shown is not taken.
    stray = NewItem(ten='Cài SIEM cho PH01', nguon=['m1'])
    llm.generate_text = _batch_fake({'→ trung_voi': {'ly_do': '', 'trung_voi': 'zz'},
                                     '- Việc:': {'ly_do': '', 'la_viec': True}}, [])
    try:
        asyncio.run(check.check_delta('vn', StateDelta(hang_muc_moi=[stray]), readable, {'m1': 'msg:a'}, {}, '2026-12-01',
                                      {}, [], neighbours=neighbours))
    finally:
        llm.generate_text = real
    assert stray.viec_cu is None


def test_a_step_of_a_plan_sent_again_in_the_same_batch_joins_the_step_of_the_first_plan():
    # cahn26124: M6 "23/11: PH04 phát hành công văn gửi 160 đơn vị" and M15 "05/12: Khách hàng hành công văn gửi 160
    # đơn vị" were two new items of one answer; nothing asked whether they were one work.
    readable = {
        'm6': PromptMessage(id='a', created_at=NS, user_name='Việt Anh', content='Kế hoạch 23/11: PH04 phát hành công văn gửi 160 đơn vị'),
        'm7': PromptMessage(id='b', created_at=NS + 10**9, user_name='Việt Anh', content='Kế hoạch 22/11: Theo dõi các máy được cài'),
        'm15': PromptMessage(id='c', created_at=NS + 2 * 10**9, user_name='Việt Anh',
                             content='Kế hoạch mới 05/12: Khách hàng hành công văn gửi 160 đơn vị. Đang trình ký'),
    }
    first = NewItem(ten='PH04 phát hành công văn gửi 160 đơn vị', han='2026-11-23', nguon=['m6'])
    other = NewItem(ten='Theo dõi các máy được cài', han='2026-11-22', nguon=['m7'])
    again = NewItem(ten='Khách hàng hành công văn gửi 160 đơn vị', han='2026-12-05', trang_thai='dang_lam', nguon=['m15'])
    delta = StateDelta(hang_muc_moi=[first, other, again])
    shown_to = {}

    async def neighbours(news):
        shown_to.update({n.ten: [i.ten for i in news if i is not n] for n in news})
        return {id(n): [i for i in news if i is not n] for n in news}

    seen = []
    real = llm.generate_text
    llm.generate_text = _batch_fake({'Việc mới: Khách hàng hành': {'ly_do': 'kế hoạch gửi lại', 'trung_voi': 'moi1'},
                                     '→ trung_voi': {'ly_do': '', 'trung_voi': ''},
                                     '- Việc:': {'ly_do': '', 'la_viec': True, 'han': True, 'trang_thai': True,
                                                 'cau_trang_thai': 'Đang trình ký'}}, seen)
    try:
        counts = {}
        asyncio.run(check.check_delta('cahn', delta, readable, {'m6': 'msg:a', 'm7': 'msg:b', 'm15': 'msg:c'}, {},
                                      '2026-12-03', counts, [], neighbours=neighbours))
    finally:
        llm.generate_text = real
    twin_prompts = [p for p in seen if '→ trung_voi' in p]
    # Only work of earlier messages is offered, with the message that wrote it; the first step is asked about nothing.
    asked = next(p for p in twin_prompts if 'Việc mới: Khách hàng hành' in p)
    assert '[moi1] PH04 phát hành' in asked and '· ghi từ tin m6' in asked and asked.count('Kế hoạch 23/11') == 1
    assert not any('Việc mới: PH04' in p for p in twin_prompts)
    assert [n.ten for n in delta.hang_muc_moi] == ['PH04 phát hành công văn gửi 160 đơn vị', 'Theo dõi các máy được cài']
    assert (first.nguon, first.han, first.trang_thai) == (['m6', 'm15'], '2026-12-05', 'dang_lam')
    assert other.han == '2026-11-22' and counts['kiem_tra_trung_viec_moi'] == 1


def test_a_done_is_asked_again_alone_with_its_sentence():
    # cahn26124 M17: "Khách hàng đã được ký công văn…" kept as the công văn sent, though it is sent on 04/12.
    text = 'Khách hàng đã được ký công văn triển khai 160 đơn vị. Ngày 04/12 công văn sẽ được gửi'
    readable = _one_message(text)
    sent = NewItem(ten='Phát hành công văn gửi 160 đơn vị', trang_thai='hoan_thanh', nguon=['m1'])
    seen = []
    real = llm.generate_text
    llm.generate_text = _batch_fake({'=== D1': {'D1': {'ly_do': 'mới ký, 04/12 mới gửi', 'xong': False, 'trang_thai': 'dang_lam'}},
                                     '- Việc: Phát hành': {'ly_do': '', 'la_viec': True, 'trang_thai': True,
                                                           'cau_trang_thai': 'Khách hàng đã được ký công văn triển khai 160 đơn vị'}},
                                    seen)
    try:
        counts = {}
        asyncio.run(check.check_delta('cahn', StateDelta(hang_muc_moi=[sent]), readable, {'m1': 'msg:a'}, {},
                                      '2026-12-03', counts, []))
    finally:
        llm.generate_text = real
    again = seen[-1]
    assert '«Khách hàng đã được ký công văn' in again and 'Ngày 04/12 công văn sẽ được gửi' in again
    assert sent.trang_thai == 'dang_lam' and counts['kiem_tra_bac_xong'] == 1
    # Said done, but with a part of the work the message leaves for later, copied from it: under way.
    sent.trang_thai = 'hoan_thanh'
    llm.generate_text = _batch_fake({'=== D1': {'D1': {'ly_do': 'đã ký', 'xong': True, 'trang_thai': '',
                                                       'con_lai': 'Ngày 04/12 công văn sẽ được gửi'}},
                                     '- Việc: Phát hành': {'ly_do': '', 'la_viec': True, 'trang_thai': True,
                                                           'cau_trang_thai': 'Khách hàng đã được ký công văn triển khai 160 đơn vị'}},
                                    [])
    try:
        asyncio.run(check.check_delta('cahn', StateDelta(hang_muc_moi=[sent]), readable, {'m1': 'msg:a'}, {},
                                      '2026-12-03', {}, []))
    finally:
        llm.generate_text = real
    assert sent.trang_thai == 'dang_lam'


def test_done_is_kept_only_with_a_sentence_of_the_messages_saying_so():
    # cahn26124: "Theo dõi các máy được cài" confirmed done ("PM báo đã theo dõi xong") though no message says it.
    readable = _one_message('Sau khi cài thử EDR agent thì đội kỹ thuật báo EDR không chạy được')
    invented = NewItem(ten='Theo dõi các máy được cài', trang_thai='hoan_thanh', nguon=['m1'])
    real = llm.generate_text
    seen = []
    llm.generate_text = _batch_fake({'- Việc: Theo dõi': {'ly_do': 'PM báo đã theo dõi xong', 'la_viec': True,
                                                          'trang_thai': True, 'cau_trang_thai': 'đã theo dõi xong các máy'}}, seen)
    try:
        counts = {}
        asyncio.run(check.check_delta('vn', StateDelta(hang_muc_moi=[invented]), readable, {'m1': 'msg:a'}, {}, '2026-12-01',
                                      counts, []))
    finally:
        llm.generate_text = real
    assert invented.trang_thai is None and counts['kiem_tra_xong_khong_co_cau'] == 1
    assert '→ cau_trang_thai' in seen[0]


def test_a_rejected_status_is_replaced_by_the_one_the_messages_report_with_its_sentence():
    # cahn26124 V3: "done" rejected ("vẫn đang cài test") left the test install "not started".
    readable = _one_message('Đã cài đặt thử nghiệm tại PH04 1 máy và đang theo dõi. Kế hoạch 20/11: Tiếp tục cài test')
    test = NewItem(ten='Cài đặt thử nghiệm tại PH04', trang_thai='hoan_thanh', nguon=['m1'])
    guess = NewItem(ten='Cài đặt thử nghiệm tại PH05', trang_thai='hoan_thanh', nguon=['m1'])
    real = llm.generate_text
    llm.generate_text = _batch_fake({
        'tại PH04  →': {'ly_do': 'vẫn đang cài test', 'la_viec': True, 'trang_thai': False, 'trang_thai_tin': 'dang_lam',
                 'cau_trang_thai': 'Đã cài đặt thử nghiệm tại PH04 1 máy và đang theo dõi'},
        # A status without a sentence of the messages: not taken (asked again alone, the same answer).
        'tại PH05  →': {'ly_do': '', 'la_viec': True, 'trang_thai': False, 'trang_thai_tin': 'dang_lam', 'cau_trang_thai': 'đang cài PH05'},
    }, [])
    try:
        counts, record = {}, []
        asyncio.run(check.check_delta('vn', StateDelta(hang_muc_moi=[test, guess]), readable, {'m1': 'msg:a'}, {}, '2026-12-01',
                                      counts, record))
    finally:
        llm.generate_text = real
    assert test.trang_thai == 'dang_lam' and guess.trang_thai is None
    assert counts['kiem_tra_sua_trang_thai'] == 1
    assert record[0]['kiem_tra'][0]['tra_loi']['trang_thai_de_xuat'] == 'hoan_thanh'


def test_a_status_said_false_but_quoted_as_reported_is_kept():
    # pentest "Mở thầu": an answer said "false" for the proposed status while copying the sentence that reports it.
    readable = _one_message('Điều chỉnh lại thời gian mở thầu, không phải là 20/12 mà đã mở thầu từ 1/12.')
    entry = NewItem(ten='Mở thầu', trang_thai='dang_lam', nguon=['m1'])
    answer = {'la_viec': True, 'trang_thai': False, 'trang_thai_tin': 'dang_lam', 'cau_trang_thai': 'đã mở thầu từ 1/12'}
    check._drop_unconfirmed(entry, answer, ['la_viec', 'trang_thai', 'trang_thai_tin', 'cau_trang_thai'], {}, ['m1'], readable)
    assert entry.trang_thai == 'dang_lam' and answer['trang_thai'] is True
    # Without a sentence of the messages it is not kept.
    other = NewItem(ten='Mở thầu', trang_thai='dang_lam', nguon=['m1'])
    answer = {'la_viec': True, 'trang_thai': False, 'trang_thai_tin': 'dang_lam', 'cau_trang_thai': ''}
    check._drop_unconfirmed(other, answer, ['la_viec', 'trang_thai', 'trang_thai_tin', 'cau_trang_thai'], {}, ['m1'], readable)
    assert other.trang_thai is None


def test_a_status_short_of_done_may_be_quoted_from_another_message_of_the_batch_but_done_may_not():
    # cahn26124 "Theo dõi các máy được cài" (sources M6, M10): "đang theo dõi" is in M8.
    readable = {**_one_message('Kế hoạch 21/11: Theo dõi các máy được cài'),
                'm8': PromptMessage(id='c', created_at=NS, user_name='A', content='Đã cài thử tại PH04 1 máy và đang theo dõi.')}
    keys = ['la_viec', 'trang_thai', 'trang_thai_tin', 'cau_trang_thai']
    watch = NewItem(ten='Theo dõi các máy được cài', trang_thai='hoan_thanh', nguon=['m1'])
    answer = {'la_viec': True, 'trang_thai': False, 'trang_thai_tin': 'dang_lam', 'cau_trang_thai': 'Đã cài thử tại PH04 1 máy và đang theo dõi.'}
    check._drop_unconfirmed(watch, answer, keys, {}, ['m1'], readable)
    assert watch.trang_thai == 'dang_lam'
    done = NewItem(ten='Theo dõi các máy được cài', trang_thai='dang_lam', nguon=['m1'])
    answer = {'la_viec': True, 'trang_thai': False, 'trang_thai_tin': 'hoan_thanh', 'cau_trang_thai': 'Đã cài thử tại PH04 1 máy'}
    check._drop_unconfirmed(done, answer, keys, {}, ['m1'], readable)
    assert done.trang_thai is None


def test_a_change_said_to_be_other_work_is_split_off_only_when_asked_alone_says_so_too():
    # hcm-bd4-report-khcv M5: to-do lines written on their items with the line as name, judged "other work" in a batch
    # of four, became ownerless twins of six items. Asked alone, the same work: the change stays on its item.
    change = ItemChange(id='i14', ten='Note lại tiến độ các deal đang follow – gửi trước 30/11', han='2026-11-30',
                        nguon=['m2'])
    delta = _changes(change)
    calls = []

    async def fake(messages, **kwargs):
        prompt = messages[-1]['content']
        calls.append(prompt)
        if 'đổi tên thành' in prompt and len([c for c in calls if 'đổi tên thành' in c]) == 1:
            return json.dumps({'ly_do': 'việc khác', 'cung_viec': False, 'ten': False})
        if 'đổi tên thành' in prompt:
            return json.dumps({'ly_do': 'cùng việc', 'cung_viec': True, 'ten': False})
        return json.dumps({'ly_do': 'đúng', 'han': True})

    real = llm.generate_text
    llm.generate_text = fake
    try:
        counts = {}
        asyncio.run(check.check_delta('bd2', delta, _readable(), {'m1': 'msg:a', 'm2': 'msg:b'}, {'i14': M14},
                                      '2026-12-01', counts, []))
    finally:
        llm.generate_text = real
    assert delta.hang_muc_moi == [] and len(delta.cap_nhat) == 1
    kept = delta.cap_nhat[0]
    assert kept.ten is None and kept.han == '2026-11-30'  # the rename is not confirmed; the deadline is
    assert counts['kiem_tra_cung_viec_hoi_lai_giu'] == 1 and 'kiem_tra_tach_viec_moi' not in counts


def test_a_new_item_said_to_be_an_open_item_in_a_batch_is_joined_only_when_asked_alone_agrees():
    # cahn26124: "Theo dõi tiến độ và cập nhật hàng ngày" (m13) said in a batch to be "Theo dõi các máy được cài".
    readable = _one_message('Kế hoạch: Việt Anh theo dõi tiến độ và cập nhật hàng ngày; Duy cài SIEM cho PH01')
    machines = WorkItem(id='s1', ten='Theo dõi các máy được cài')
    siem = WorkItem(id='s2', ten='Triển khai SIEM PH01')
    daily = NewItem(ten='Theo dõi tiến độ và cập nhật hàng ngày', nguon=['m1'])
    install = NewItem(ten='Cài SIEM cho PH01', nguon=['m1'])

    async def neighbours(news):
        return {id(daily): [machines], id(install): [siem]}

    async def fake(messages, **kwargs):
        prompt = messages[-1]['content']
        if '=== P1' in prompt:  # the batch: both said to be the listed item
            body = prompt.split('</du_lieu>', 1)[1]
            out = {}
            for block in body.split('=== P')[1:]:
                label = 'P' + block.split(' ', 1)[0]
                text = block.split('Đối chiếu từng mục', 1)[0]
                out[label] = ({'ly_do': '', 'trung_voi': 's1' if '[s1]' in text else 's2'} if '→ trung_voi' in text
                              else {'ly_do': '', 'la_viec': True})
            return json.dumps(out)
        if '[s1]' in prompt:  # alone: not the same work
            return json.dumps({'ly_do': 'khác việc', 'trung_voi': ''})
        if '[s2]' in prompt:
            return json.dumps({'ly_do': 'cùng việc', 'trung_voi': 's2'})
        return json.dumps({'ly_do': '', 'la_viec': True})

    real = llm.generate_text
    llm.generate_text = fake
    try:
        counts = {}
        asyncio.run(check.check_delta('cahn', StateDelta(hang_muc_moi=[daily, install]), readable, {'m1': 'msg:a'},
                                      {'s1': machines, 's2': siem}, '2026-12-01', counts, [], neighbours=neighbours))
    finally:
        llm.generate_text = real
    assert daily.viec_cu is None and install.viec_cu == 's2'
    assert counts['kiem_tra_trung_hoi_lai_bo'] == 1 and counts['kiem_tra_trung_viec'] == 1


def test_a_change_written_on_a_closed_item_is_asked_and_read_again_when_not_about_it():
    # cat-lạng-sơn m2: one step done (a closed item) and "Phối hợp PA05 rà soát, hoàn thiện Báo cáo NCKT, hạn 20/12"
    # written on the closed "Hỗ trợ PA05 hoàn thiện hồ sơ gửi thẩm định": asked, not about it, the message is read again
    # although it has another outcome.
    readable = _one_message('Gửi dự thảo NCKT: Hoàn thành. Phối hợp PA05 rà soát, hoàn thiện Báo cáo NCKT, hạn 20/12/2026')
    done = NewItem(ten='Gửi dự thảo NCKT', viec_cu='c1', quan_he='cung_viec', trang_thai='hoan_thanh', nguon=['m1'])
    wrong = NewItem(ten='Hỗ trợ PA05 hoàn thiện hồ sơ gửi thẩm định', viec_cu='c2', quan_he='cung_viec',
                    han='2026-12-20', nguon=['m1'])
    seen = []
    real = llm.generate_text
    llm.generate_text = _batch_fake({'Việc đang có: Gửi dự thảo NCKT': {'ly_do': '', 'cung_viec': True},
                                     'Việc đang có: Hỗ trợ PA05': {'ly_do': 'bước khác', 'cung_viec': False}}, seen)
    try:
        counts, reread = {}, {}
        asyncio.run(check.check_delta('cat', StateDelta(hang_muc_moi=[done, wrong]), readable, {'m1': 'msg:a'}, {},
                                      '2026-12-02', counts, [], reread=reread,
                                      closed={'c1': 'Gửi dự thảo NCKT', 'c2': 'Hỗ trợ PA05 hoàn thiện hồ sơ gửi thẩm định'}))
    finally:
        llm.generate_text = real
    # Each asked alone, which item only (nothing is applied to a closed item, so no values round).
    assert len(seen) == 2 and not any('=== P' in p for p in seen)
    assert reread == {('m1',): [('Hỗ trợ PA05 hoàn thiện hồ sơ gửi thẩm định', 'bước khác; đã ghi: hạn 20/12/2026', [], 'c2')]}
    assert counts['kiem_tra_khong_phai_viec_da_dong'] == 1


def test_a_status_rejected_in_a_batch_without_a_sentence_is_asked_again_alone():
    # pentest M12 "đã mở thầu từ 1/12": in a batch the "done" was called a plan milestone with no sentence copied.
    readable = _one_message('Điều chỉnh lại thời gian mở thầu, không phải là 20/12 mà đã mở thầu từ 1/12. Giao Long khảo sát PH01')
    bid = NewItem(ten='Mở thầu gói Pentest', trang_thai='hoan_thanh', nguon=['m1'])
    survey = NewItem(ten='Khảo sát PH01', nguon=['m1'], giao_cho=Assignment(ten=['Long']))

    async def fake(messages, **kwargs):
        prompt = messages[-1]['content']
        if '=== P1' in prompt:
            body = prompt.split('</du_lieu>', 1)[1]
            out = {}
            for block in body.split('=== P')[1:]:
                label = 'P' + block.split(' ', 1)[0]
                out[label] = ({'ly_do': 'mốc kế hoạch', 'la_viec': True, 'trang_thai': False, 'trang_thai_tin': 'chua_bat_dau',
                               'cau_trang_thai': ''} if 'Mở thầu' in block else {'ly_do': '', 'la_viec': True, 'nguoi': True})
            return json.dumps(out, ensure_ascii=False)
        if '=== D1' in prompt:
            return json.dumps({'D1': {'ly_do': 'đã mở', 'xong': True, 'con_lai': '', 'trang_thai': ''}})
        return json.dumps({'ly_do': 'đã mở thầu', 'la_viec': True, 'trang_thai': True, 'trang_thai_tin': 'hoan_thanh',
                           'cau_trang_thai': 'đã mở thầu từ 1/12'}, ensure_ascii=False)

    real = llm.generate_text
    llm.generate_text = fake
    try:
        counts = {}
        asyncio.run(check.check_delta('pt', StateDelta(hang_muc_moi=[bid, survey]), readable, {'m1': 'msg:a'}, {},
                                      '2026-12-03', counts, []))
    finally:
        llm.generate_text = real
    assert bid.trang_thai == 'hoan_thanh' and counts['kiem_tra_trang_thai_hoi_lai_giu'] == 1


def test_ownerless_work_split_off_its_item_is_read_again_not_made_ownerless_new_work():
    # khcv M5: a to-do line written on its project item (no owner of its own), "other work" twice: read again.
    change = ItemChange(id='i14', ten='Chủ động liên hệ anh Nghĩa trao đổi thông tin', nguon=['m2'])
    delta = _changes(change)
    real = llm.generate_text
    llm.generate_text = _fake_check({'đổi tên thành': {'ly_do': 'việc khác', 'cung_viec': False, 'ten': False}})
    try:
        counts, reread = {}, {}
        asyncio.run(check.check_delta('khcv', delta, _readable(), {'m1': 'msg:a', 'm2': 'msg:b'}, {'i14': M14},
                                      '2026-12-01', counts, [], reread=reread))
    finally:
        llm.generate_text = real
    assert delta.hang_muc_moi == [] and delta.cap_nhat == []
    assert reread == {('m2',): [('Note lại tiến độ các deal đang follow',
                                   'việc khác; đã ghi: tên "Chủ động liên hệ anh Nghĩa trao đổi thông tin"',
                                   ['Hoàng Thị Thùy Dương'], 'i14')]}


def test_a_cancel_request_is_not_asked_as_a_status_and_conflicting_progress_is_not_applied():
    readable = _one_message('Viết tài liệu SOAR - Trạng thái: Hủy. Nâng cấp EDR HDBank - Trạng thái và tiến độ: Chưa bắt đầu - 100%')
    item = WorkItem(id='s1', ten='Viết tài liệu hướng dẫn vận hành SOAR')
    edr = NewItem(ten='Nâng cấp EDR HDBank', trang_thai='hoan_thanh', tien_do=100, nguon=['m1'])
    delta = StateDelta(hang_muc_moi=[edr])
    delta.cap_nhat = [ItemChange(id='s1', trang_thai='cancelled', nguon=['m1'])]
    seen = []
    real = llm.generate_text
    llm.generate_text = _batch_fake({'Việc đang có: Viết tài liệu': {'ly_do': '', 'cung_viec': True},
                                     '- Việc: Nâng cấp EDR': {'ly_do': '100%', 'la_viec': True, 'trang_thai': True,
                                                              'tien_do': True, 'cau_trang_thai': 'Chưa bắt đầu - 100%'}}, seen)
    try:
        asyncio.run(check.check_delta('k9', delta, readable, {'m1': 'msg:a'}, {'s1': item}, '2026-12-03', {}, []))
    finally:
        llm.generate_text = real
    assert not any('→ trang_thai' in p and 'Viết tài liệu' in p and 'Nâng cấp' not in p for p in seen)
    assert [c.trang_thai for c in delta.cap_nhat] == ['cancelled']
    assert edr.trang_thai is None and edr.tien_do is None and not any('=== D1' in p for p in seen)


def test_a_self_owner_joined_into_an_earlier_item_stays_the_later_sender():
    readable = {
        'm6': PromptMessage(id='a', created_at=NS, user_name='Hoàng Thị Thùy Dương', content='Đề nghị Nhân cập nhật ngày ký HOSE'),
        'm8': PromptMessage(id='b', created_at=NS + 10**9, user_name='Lê Thành Nhân', content='Em đã cập nhật ngày ký dự kiến'),
    }
    first = NewItem(ten='Cập nhật ngày ký HOSE', nguon=['m6'], giao_cho=Assignment(ten=['Lê Thành Nhân']))
    later = NewItem(ten='Cập nhật ngày ký dự kiến', nguon=['m8'], giao_cho=Assignment(kieu='tu_nhan'))
    joined = check._join_same_new([first, later], {id(later): first}, set(), readable)
    assert joined == {id(later)} and first.nguon == ['m6', 'm8']
    assert (first.giao_cho.kieu, first.giao_cho.ten) == ('ten', ['Lê Thành Nhân'])


def test_one_owners_report_joined_into_a_request_to_several_adds_and_does_not_replace():
    # bd2-si-ent&sme: M13 asks Long, Thủy and Tuấn to update CRM; Thủy's M18 "mình đã hoàn thành CRM của mình" (self) is
    # the same work: the owners stay the three; a later assignment that says it replaces them still replaces.
    readable = {
        'm13': PromptMessage(id='a', created_at=NS, user_name='Dương', content='@Long @Thủy @Tuấn update CRM trước 12g'),
        'm18': PromptMessage(id='b', created_at=NS + 10**9, user_name='Thủy', content='mình đã hoàn thành CRM của mình'),
    }
    first = NewItem(ten='Update CRM', nguon=['m13'], giao_cho=Assignment(ten=['Long', 'Thủy', 'Tuấn']))
    later = NewItem(ten='Update CRM', nguon=['m18'], giao_cho=Assignment(kieu='tu_nhan'))
    check._join_same_new([first, later], {id(later): first}, set(), readable)
    assert first.giao_cho.ten == ['Long', 'Thủy', 'Tuấn']
    again = NewItem(ten='Update CRM', nguon=['m13'], giao_cho=Assignment(ten=['Long']))
    swap = NewItem(ten='Update CRM', nguon=['m18'], giao_cho=Assignment(ten=['Hà'], thay_the=True))
    check._join_same_new([again, swap], {id(swap): again}, set(), readable)
    assert again.giao_cho.ten == ['Hà']


def test_a_status_replaced_by_blocked_keeps_the_copied_sentence_as_the_blocker():
    readable = _one_message('Đã cài thêm. Vướng mắc: EDR của NCS đang không chạy real-time, đang xin log')
    entry = NewItem(ten='Cài đặt thử nghiệm', trang_thai='hoan_thanh', nguon=['m1'])
    answer = {'la_viec': True, 'trang_thai': False, 'trang_thai_tin': 'bi_chan',
              'cau_trang_thai': 'EDR của NCS đang không chạy real-time'}
    check._drop_unconfirmed(entry, answer, ['la_viec', 'trang_thai', 'trang_thai_tin', 'cau_trang_thai'], {}, ['m1'], readable)
    assert (entry.trang_thai, entry.vuong_mac) == ('bi_chan', 'EDR của NCS đang không chạy real-time')


def test_closed_items_from_the_same_message_are_shown_as_twins_of_its_new_work():
    # soc-quang-ninh: the edited M10 read again wrote "Lấy log access UBND (4 máy)" as new work, beside the item it
    # had made and that M11/M12 closed; that closed item is offered as the work it may be (the model says if it is).
    import asyncio

    from open_webui.tracker import service
    from open_webui.tracker.schema import NewItem, ProjectState

    archive = {
        'a42e5a30': {'id': 'a42e5a30', 'ten': 'Lấy log access tại UBND (4 máy)', 'nguon': ['msg:x10'], 'archived_at': 1764547200 * 10**9},
        'b0000001': {'id': 'b0000001', 'ten': 'Việc của tin khác', 'nguon': ['msg:x2']},
    }
    new = NewItem(ten='Lấy log access UBND (4 máy)', nguon=['m3'])
    found = asyncio.run(service._twins(ProjectState(), archive, {'m3': 'msg:x10'})([new]))
    shown = found[id(new)]
    assert [i.id for i in shown] == ['a42e5a30'] and shown[0].chi_tiet[0].startswith('đã đóng ngày ')
    assert asyncio.run(service._twins(ProjectState())([new])) == {}
