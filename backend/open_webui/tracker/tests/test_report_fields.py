"""What a K9 report states is kept on the item: the time of the deadline, the latest result, output, next step and the
people helping; a request to cancel never cancels by itself (pure functions)."""

from open_webui.tracker.schema import ProjectState, StateDelta, WorkItem, apply_delta, clean_time, report_details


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
