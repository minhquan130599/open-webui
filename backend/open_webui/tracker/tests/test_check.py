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
    change = ItemChange(id='i14', trang_thai='hoan_thanh', han='2026-12-05', tien_do=100, nguon=['m2'],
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


def test_a_change_on_the_wrong_item_becomes_the_work_the_message_names():
    # A row of a plan table read as a change of another item, without a name: the check copies the name from the
    # message; it is kept only when written there, then checked as new work.
    change = ItemChange(id='i14', han='2026-12-05', nguon=['m1'], giao_cho=Assignment(ten=['Vương Bá Tuấn']))
    delta = _changes(change)
    pending, counts, _ = _run(delta, {
        'cập nhật việc đang có': {'cung_viec': False, 'ten_moi': 'cập nhật lại report theo mẫu mới', 'han': False},
        '- Việc: cập nhật lại report': {'la_viec': True, 'nguoi': True, 'han': False},
    }, [M14])
    assert delta.cap_nhat == [] and pending == []
    new = delta.hang_muc_moi[0]
    assert new.ten == 'cập nhật lại report theo mẫu mới' and new.giao_cho.ten == ['Vương Bá Tuấn'] and new.han is None
    # A name the message does not write: nothing is made, the message waits for a manager.
    delta = _changes(ItemChange(id='i14', han='2026-12-05', nguon=['m1']))
    pending, _, _ = _run(delta, {'cập nhật việc đang có': {'cung_viec': False, 'ten_moi': 'Soạn hợp đồng', 'han': False}},
                         [M14])
    assert delta.hang_muc_moi == [] and len(pending) == 1


def test_the_check_answer_is_held_to_the_keys_asked():
    # The model once wrote "trang_thati": a cancelling it had confirmed was dropped. The schema allows only the keys asked.
    schema = check._answer_schema(['cung_viec', 'trang_thai', 'ten_moi'])
    assert schema['required'] == ['ly_do', 'cung_viec', 'trang_thai', 'ten_moi']
    assert schema['additionalProperties'] is False
    assert schema['properties']['trang_thai'] == {'type': 'boolean'}
    assert schema['properties']['ten_moi'] == {'type': ['string', 'null']}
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
    _, counts, record = _run(delta, {'Vướng mắc: Ngày dự kiến': {'cung_viec': True, 'ten_moi': None, 'vuong_mac': False,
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


def test_work_given_to_a_team_goes_to_the_person_the_message_names():
    # vncert26105 M4: "PIC: Quyết team EDR" was given to the team "EDR".
    readable = _one_message('Đầu việc: Kiểm tra hiệu năng máy sau khi cài agent. PIC: Quyết team EDR - đang thực hiện')
    new = NewItem(ten='Kiểm tra hiệu năng máy', nguon=['m1'], giao_cho=Assignment(kieu='chuc_vu', chuc_vu='EDR'))
    _, counts, _ = _run_on(readable, StateDelta(hang_muc_moi=[new]),
                           {'Kiểm tra hiệu năng': {'la_viec': True, 'nguoi': False, 'nguoi_ten': ['Quyết', 'Tuấn'], 'ly_do': ''}})
    assert (new.giao_cho.kieu, new.giao_cho.ten, new.giao_cho.chuc_vu) == ('ten', ['Quyết'], 'EDR')  # "Tuấn" not written
    alone = NewItem(ten='Kiểm tra hiệu năng máy', nguon=['m1'], giao_cho=Assignment(kieu='chuc_vu', chuc_vu='EDR'))
    _run_on(readable, StateDelta(hang_muc_moi=[alone]),
            {'Kiểm tra hiệu năng': {'la_viec': True, 'nguoi': True, 'nguoi_ten': [], 'ly_do': ''}})
    assert alone.giao_cho.kieu == 'chuc_vu'


def test_a_change_on_the_wrong_item_does_not_repeat_new_work_of_the_same_message():
    # vncert26105 M8: the new work was proposed, and the change written on another item came back as the same work.
    text = 'Đã cài đặt xong EDR. Cần đồng bộ về thời gian nộp báo cáo EDR (nếu cần) với VNCERT'
    readable = _one_message(text)
    new = NewItem(ten='Cần đồng bộ về thời gian nộp báo cáo EDR (nếu cần) với VNCERT', nguon=['m1'])
    change = ItemChange(id='g1', trang_thai='dang_lam', nguon=['m1'])
    item = WorkItem(id='g1', ten='Giục VNCERT về hồ sơ nghiệm thu')
    delta = StateDelta(hang_muc_moi=[new])
    delta.cap_nhat = [change]
    pending, _, record = _run_on(readable, delta, {
        'cập nhật việc đang có': {'cung_viec': False, 'ten_moi': 'Cần đồng bộ về thời gian nộp báo cáo EDR (nếu cần) với VNCERT',
                                  'trang_thai': False, 'ly_do': 'việc khác'},
        '- Việc: Cần đồng bộ': {'la_viec': True, 'ly_do': ''}}, [item])
    assert [n.ten for n in delta.hang_muc_moi] == [new.ten] and delta.cap_nhat == []


def test_the_status_the_message_gives_replaces_a_wrong_one():
    # cahn26124 M7: "Đã hoàn thành chia 160 nhóm…" proposed as "đang làm"; the check said no and it became not started.
    readable = _one_message('Cập nhật ngày 18/11: Đã hoàn thành chia 160 nhóm các đơn vị triển khai theo kế hoạch.')
    new = NewItem(ten='Chia 160 nhóm các đơn vị triển khai', trang_thai='dang_lam', nguon=['m1'])
    _, counts, _ = _run_on(readable, StateDelta(hang_muc_moi=[new]), {'Chia 160 nhóm': {
        'ly_do': 'tin báo đã hoàn thành', 'la_viec': True, 'trang_thai': False, 'trang_thai_dung': 'hoan_thanh'}})
    assert new.trang_thai == 'hoan_thanh' and counts['kiem_tra_sua_trang_thai'] == 1
    # A confirmed status (a cancelling) is never replaced.
    change = ItemChange(id='i14', trang_thai='cancelled', nguon=['m1'])
    delta = StateDelta()
    delta.cap_nhat = [change]
    _run_on(readable, delta, {'cập nhật việc đang có': {'ly_do': '', 'cung_viec': True, 'ten_moi': None,
                                                         'trang_thai': True, 'trang_thai_dung': 'tam_dung'}}, [M14])
    assert delta.cap_nhat[0].trang_thai == 'cancelled'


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
        'cập nhật việc đang có': {'ly_do': 'việc khác', 'cung_viec': False, 'ten_moi': None},
        '- Việc: Đồng bộ': {'ly_do': '', 'la_viec': True}}, [item])
    assert pending == [] and counts['kiem_tra_bo_khong_ro'] == 1 and [n.ten for n in delta.hang_muc_moi] == [new.ten]
    # Alone, the same unsure change waits, named after the item, the message in its details.
    alone = StateDelta()
    alone.cap_nhat = [ItemChange(id='p1', ket_qua='Đã cài đặt xong EDR', nguon=['m1'])]
    pending, _, _ = _run_on(readable, alone, {'cập nhật việc đang có': {'ly_do': 'việc khác', 'cung_viec': False, 'ten_moi': None}}, [item])
    assert pending[0]['ten'] == 'Có thể cập nhật "Kiểm tra hiệu năng máy"' and pending[0]['chi_tiet'][0].startswith('Tin: ')


def test_the_split_question_lists_the_other_items_the_message_updates():
    # cahn26124 M7: the plan step was updated, and the same sentence came back as new work from another change.
    readable = _one_message('Đã hoàn thành chia 160 nhóm các đơn vị triển khai theo kế hoạch. Khách đang chuẩn bị máy.')
    step = WorkItem(id='s1', ten='Hoàn thành chia 160 nhóm các đơn vị triển khai')
    test = WorkItem(id='s2', ten='Cài đặt thử nghiệm tại PH04')
    delta = StateDelta()
    delta.cap_nhat = [ItemChange(id='s1', trang_thai='hoan_thanh', nguon=['m1']),
                      ItemChange(id='s2', tiep_theo='Khách chuẩn bị máy', nguon=['m1'])]
    prompts = []

    async def fake(messages, **kwargs):
        prompts.append(messages[-1]['content'])
        return json.dumps({'ly_do': '', 'cung_viec': True, 'ten_moi': None, 'trang_thai': True})

    real = llm.generate_text
    llm.generate_text = fake
    try:
        asyncio.run(check.check_delta('c', delta, readable, {'m1': 'msg:a'}, {'s1': step, 's2': test}, '2026-11-18', {}, []))
    finally:
        llm.generate_text = real
    about_test = next(p for p in prompts if 'Việc đang có: Cài đặt thử nghiệm' in p)
    assert 'tin này đã được ghi cho các việc: "Hoàn thành chia 160 nhóm các đơn vị triển khai"' in about_test
