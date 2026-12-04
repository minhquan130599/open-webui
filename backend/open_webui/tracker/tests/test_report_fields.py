"""What a K9 report states is kept on the item: the time of the deadline, the latest result, output, next step and the
people helping; a request to cancel never cancels by itself (pure functions)."""

from open_webui.tracker.schema import (
    ProjectState,
    StateDelta,
    WorkItem,
    apply_delta,
    NewItem,
    clean_time,
    normalize_key,
    report_details,
)


def _state():
    return ProjectState(hang_muc=[WorkItem(id='a1', ten='Nghiệm thu đợt 3 DVC25098', phu_trach=['Bùi Trí Thành'],
                                           han='2026-12-31', trang_thai='chua_bat_dau',
                                           chi_tiet=['Mã dự án: EPJ_DVC25098_SOC'], nguon=['msg:old'])])


def _delta(task: dict) -> StateDelta:
    return StateDelta.model_validate({'tasks': [{'source': ['m1'], **task}], 'summary': 's'})


def test_a_report_writes_its_result_next_step_and_helpers_into_the_details():
    delta = _delta({'id': 'a1', 'status': 'doing', 'progress': 60, 'result': 'Đã gửi hồ sơ nghiệm thu',
                    'next': 'Theo dõi khách ký biên bản', 'helpers': ['Kế toán', 'AM'], 'output': 'Biên bản nghiệm thu'})
    state, _ = apply_delta(_state(), delta, {'m1': 'msg:x'}, '2026-12-03')
    details = state.hang_muc[0].chi_tiet
    assert details[:4] == ['Kết quả báo cáo 03/12: Đã gửi hồ sơ nghiệm thu', 'Đầu ra: Biên bản nghiệm thu',
                           'Tiếp theo: Theo dõi khách ký biên bản', 'Phối hợp: Kế toán, AM']
    assert 'Mã dự án: EPJ_DVC25098_SOC' in details  # the file's details stay
    later = _delta({'id': 'a1', 'result': 'Khách đã ký biên bản', 'next': 'Kế toán xuất hóa đơn'})
    state, _ = apply_delta(state, later, {'m1': 'msg:y'}, '2026-12-05')
    details = state.hang_muc[0].chi_tiet
    assert details[0] == 'Kết quả báo cáo 05/12: Khách đã ký biên bản' and details[1] == 'Tiếp theo: Kế toán xuất hóa đơn'
    assert not any('Đã gửi hồ sơ' in d or 'Theo dõi khách' in d for d in details)  # the newer report replaces them
    assert 'Phối hợp: Kế toán, AM' in details


def test_the_time_of_the_deadline_is_kept():
    delta = _delta({'title': 'Hoàn thiện giao diện bảng tiến độ', 'due': '2026-12-05', 'due_time': '17:00'})
    state, _ = apply_delta(_state(), delta, {'m1': 'msg:x'}, '2026-12-02')
    new = next(i for i in state.hang_muc if i.ten.startswith('Hoàn thiện'))
    assert new.han == '2026-12-05' and new.han_gio == '17:00'
    assert clean_time('9h') == '09:00' and clean_time('17:30') == '17:30' and clean_time('cuối ngày') is None


def test_a_cancel_request_is_listed_never_applied_as_a_status():
    delta = _delta({'id': 'a1', 'status': 'cancelled', 'cancel_reason': 'Khách dừng hợp đồng'})
    state, _ = apply_delta(_state(), delta, {'m1': 'msg:x'}, '2026-12-08')
    assert state.hang_muc[0].trang_thai == 'chua_bat_dau'  # not done, not paused
    assert delta.huy == [{'id': 'a1', 'ly_do': 'Khách dừng hợp đồng', 'nguon': ['m1']}]


def test_details_without_a_report_stay_as_they_were():
    assert report_details(['a', 'b'], '2026-12-01') == ['a', 'b']


def test_a_cancel_request_waits_with_its_grounds_and_becomes_the_same_item_again():
    from open_webui.tracker.schema import PENDING_ONLY, PendingItem, to_review

    entry = PendingItem.model_validate(to_review(_state().hang_muc[0], 'Tin nhắn đề nghị hủy việc này: Khách dừng', 'Khách dừng'))
    assert entry.de_nghi_huy == 'Khách dừng' and entry.phu_trach_doc_duoc == ['Bùi Trí Thành']
    back = WorkItem.model_validate(entry.model_dump(exclude=PENDING_ONLY))
    assert (back.id, back.ten, back.phu_trach, back.han) == ('a1', 'Nghiệm thu đợt 3 DVC25098', ['Bùi Trí Thành'], '2026-12-31')
    # Other waiting entries carry no request.
    assert PendingItem.model_validate(to_review(back, 'Bước dự kiến')).de_nghi_huy == ''


def _cancelled(at_ns: int) -> dict:
    item = _state().hang_muc[0].model_dump()
    return {**item, 'archive_kind': 'huy', 'archived_at': at_ns, 'archived_by': 'u1'}


def test_work_asked_again_after_it_was_cancelled_is_a_new_item_noted_with_the_cancelled_one():
    cancelled_at = 1_765_000_000 * 10**9
    entry = _cancelled(cancelled_at)
    empty = ProjectState()
    archive = {'a1': entry}
    keys = frozenset({normalize_key(entry['ten'])})
    # The model relates it to the cancelled item it was shown and says it is asked again (the service turns the
    # task with the closed id into this new item, _closed_as_relations).
    again = StateDelta(hang_muc_moi=[NewItem(ten='Nghiệm thu đợt 3 DVC25098', viec_cu='a1', quan_he='lap_lai', nguon=['m1'])])
    state, _ = apply_delta(empty, again, {'m1': 'msg:x'}, '2026-12-10', keys, archive, sent_ns=cancelled_at + 1)
    assert len(state.hang_muc) == 1 and state.hang_muc[0].id != 'a1'
    assert any('việc đã hủy' in d for d in state.hang_muc[0].chi_tiet)
    # The same name without a relation, after the cancelling: also new work, noted.
    same = StateDelta.model_validate({'tasks': [{'source': ['m1'], 'title': 'Nghiệm thu đợt 3 DVC25098'}], 'summary': 's'})
    state, _ = apply_delta(empty, same, {'m1': 'msg:x'}, '2026-12-10', keys, archive, sent_ns=cancelled_at + 1)
    assert len(state.hang_muc) == 1 and any('Trùng tên việc đã hủy' in d for d in state.hang_muc[0].chi_tiet)
    # Read again from before the cancelling (a rebuild): the cancelled work stays cancelled.
    state, _ = apply_delta(empty, same, {'m1': 'msg:x'}, '2026-12-10', keys, archive, sent_ns=cancelled_at - 1)
    assert state.hang_muc == []


def test_an_older_message_read_later_never_takes_back_newer_values():
    # khcv: the to-do of 01/12 (edited, read again) after the plan file of 02/12 set KIS to "đang làm 40%, hạn 15/12".
    from open_webui.tracker.schema import ItemChange

    state = ProjectState(hang_muc=[WorkItem(id='k1', ten='Pentest KIS', trang_thai='dang_lam', tien_do=40,
                                            han='2026-12-15', moc={'trang_thai': '2026-12-02', 'tien_do': '2026-12-02',
                                                                    'han': '2026-12-02'}, nguon=['table:x'])])
    delta = StateDelta()
    delta.cap_nhat = [ItemChange(id='k1', han='2026-12-01', trang_thai='chua_bat_dau', ket_qua='Làm việc nội dung pentest',
                                 nguon=['m1'])]
    new, _ = apply_delta(state, delta, {'m1': 'msg:a'}, '2026-12-04', ref_days={'m1': '2026-12-01'})
    item = new.hang_muc[0]
    assert (item.trang_thai, item.tien_do, item.han) == ('dang_lam', 40, '2026-12-15')
    assert 'msg:a' in item.nguon
    # The same message on the day of the values (or later) changes them as before.
    new, _ = apply_delta(state, delta, {'m1': 'msg:a'}, '2026-12-04', ref_days={'m1': '2026-12-02'})
    assert (new.hang_muc[0].trang_thai, new.hang_muc[0].han) == ('chua_bat_dau', '2026-12-01')


def test_an_edit_is_dated_when_it_was_made():
    from open_webui.tracker.prompts import PromptMessage
    from open_webui.tracker.service import _group_time

    sent, edited = 1_764_576_000 * 10**9, 1_764_590_000 * 10**9  # 01/12, a few hours later
    message = PromptMessage(id='a', created_at=sent, user_name='T', content='to-do 01/12', edited=True, edited_at=edited)
    assert _group_time([message]) == edited
    plain = PromptMessage(id='b', created_at=sent, user_name='T', content='x')
    assert _group_time([plain]) == sent


def test_a_key_reference_without_a_key_folds_into_the_new_task_of_the_same_title():
    # test-k9-meo: the new tasks had no "key"; later changes said "id": "n1" (first with the title, then without).
    from open_webui.tracker.schema import from_answer

    data = {'tasks': [
        {'title': 'Hoàn thiện báo cáo HDBank', 'status': 'doing', 'progress': 20, 'source': ['m1']},
        {'id': 'n1', 'title': 'Hoàn thiện báo cáo HDBank', 'progress': 50, 'source': ['m4']},
        {'id': 'n1', 'status': 'blocked', 'progress': 70, 'blocker': 'Chờ sơ đồ DMZ', 'source': ['m9']},
    ], 'summary': ''}
    delta = from_answer(data)
    assert delta['cap_nhat'] == [] and len(delta['hang_muc_moi']) == 1
    task = delta['hang_muc_moi'][0]
    assert (task['trang_thai'], task['tien_do'], task['vuong_mac'], task['nguon']) == ('blocked', 70, 'Chờ sơ đồ DMZ', ['m1', 'm4', 'm9'])


def test_new_work_cancelled_later_in_the_same_answer_waits_as_a_cancel_request():
    # test-k9-meo: M6 gives "Viết tài liệu SOAR" (key n6), M11 "Trạng thái: Hủy" -> {"id": "n6", "status": "cancelled"}.
    # Folded as a status, "cancelled" was read as open and the item stayed open. It is a cancel request: the work keeps
    # its own status and waits for a manager like an item already in the progress asked to be cancelled.
    from open_webui.tracker.schema import ProjectState, StateDelta, apply_delta, from_answer

    data = {'tasks': [
        {'key': 'n6', 'title': 'Viết tài liệu SOAR', 'status': 'todo', 'source': ['m6']},
        {'key': 'n7', 'title': 'Viết tài liệu K9', 'status': 'doing', 'source': ['m7']},
        {'id': 'n6', 'status': 'cancelled', 'cancel_reason': 'KH dùng tài liệu của hãng', 'source': ['m11']},
    ], 'summary': ''}
    raw = from_answer(data)
    assert raw['cap_nhat'] == [] and [t['ten'] for t in raw['hang_muc_moi']] == ['Viết tài liệu SOAR', 'Viết tài liệu K9']
    delta = StateDelta.model_validate(raw)
    soar = delta.hang_muc_moi[0]
    assert soar.de_nghi_huy == 'KH dùng tài liệu của hãng' and soar.nguon == ['m6', 'm11']
    assert delta.hang_muc_moi[1].de_nghi_huy is None
    state, _ = apply_delta(ProjectState(), delta, {'m6': 'msg:a', 'm7': 'msg:b', 'm11': 'msg:c'}, '2026-12-03')
    made = {i.ten: i for i in state.hang_muc}
    assert delta.huy == [{'id': made['Viết tài liệu SOAR'].id, 'ly_do': 'KH dùng tài liệu của hãng', 'nguon': ['m6', 'm11']}]
    assert made['Viết tài liệu SOAR'].trang_thai == 'chua_bat_dau'
