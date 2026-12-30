"""The small questions beside the update call (tracker.recheck), with the model faked."""

import asyncio
from types import SimpleNamespace

import pytest

from open_webui.tracker import extract, recheck
from open_webui.tracker.schema import ProjectState, StateDelta, WorkItem, apply_delta


def _message(at, content):
    return SimpleNamespace(created_at=at, user_name='Bình', content=content)


READABLE = {
    'm1': _message(1, '003 lên 75%, còn 004 khách gửi ds IP rồi nên làm tiếp dc'),
    'm2': _message(2, 'KTTS01_004 nếu kịp thì xong sớm 15/01'),
    'm3': _message(3, 'KTTS01_004 xong hết rồi, 100%'),
    'm4': _message(4, 'KTTS01_002 dời hạn'),
}


def _asked(monkeypatch, answer):
    prompts = []

    async def fake(prompt, max_tokens=0):
        prompts.append(prompt)
        return answer

    monkeypatch.setattr(extract, '_ask_json', fake)
    return prompts


def _delta(**change):
    return StateDelta.model_validate({'cap_nhat': [{'id': 'a', 'nguon': ['m3', 'm1', 'm2'], **change}]})


def _run(delta):
    asyncio.run(recheck.full_but_open('Kênh', delta, READABLE, {'a': 'KTTS01_004 Cảnh báo'}, {}, []))


def test_work_at_100_but_still_open_is_asked_again_with_its_messages_in_order(monkeypatch):
    prompts = _asked(monkeypatch, {'v1': {'tin_cuoi': 'xong hết rồi, 100%', 'ca_viec': True, 'trang_thai': 'done'}})
    delta = _delta(trang_thai='doing', tien_do=100)
    _run(delta)
    assert prompts[0].index('[m1]') < prompts[0].index('[m2]') < prompts[0].index('[m3]') and '[m4]' not in prompts[0]
    state, _ = apply_delta(ProjectState(hang_muc=[WorkItem(id='a', ten='Cảnh báo')]), delta, {}, '2026-12-29')
    assert (state.hang_muc[0].trang_thai, state.hang_muc[0].tien_do) == ('hoan_thanh', 100)


def test_the_100_of_a_part_is_not_the_progress_of_the_work(monkeypatch):
    _asked(monkeypatch, {'v1': {'tin_cuoi': 'phần 1 xong 100%', 'ca_viec': False, 'trang_thai': 'doing'}})
    delta = _delta(trang_thai='doing', tien_do=100)
    _run(delta)
    state, _ = apply_delta(ProjectState(hang_muc=[WorkItem(id='a', ten='Cảnh báo', tien_do=40)]), delta, {}, '2026-12-29')
    assert (state.hang_muc[0].trang_thai, state.hang_muc[0].tien_do) == ('dang_lam', 40)


def test_answers_without_the_contradiction_are_not_asked_again(monkeypatch):
    prompts = _asked(monkeypatch, {})
    for change in ({'trang_thai': 'doing', 'tien_do': 70}, {'trang_thai': 'done', 'tien_do': 100}, {'trang_thai': 'doing'},
                   {'trang_thai': 'cancelled', 'tien_do': 100}):
        _run(_delta(**change))
    assert not prompts


def test_an_unreadable_second_answer_leaves_the_first(monkeypatch):
    _asked(monkeypatch, {})
    delta = _delta(trang_thai='doing', tien_do=100)
    _run(delta)
    assert delta.cap_nhat[0].tien_do == 100


def _next_after(monkeypatch, kept):
    _asked(monkeypatch, {'v1': {'con_hen': kept}})
    state = ProjectState(hang_muc=[WorkItem(id='a', ten='Báo cáo', chi_tiet=['Tiếp theo: Trao đổi dàn ý ngày 05/01/2027'])])
    delta = _delta(tiep_theo='Tối nay làm tiếp')
    asyncio.run(recheck.keep_appointments('Kênh', delta, READABLE, state, '2026-12-29', {}, []))
    return apply_delta(state, delta, {}, '2026-12-29')[0].hang_muc[0].chi_tiet


def test_an_appointment_still_to_come_stays_beside_the_new_step(monkeypatch):
    assert _next_after(monkeypatch, 'Trao đổi dàn ý ngày 05/01/2027') == ['Tiếp theo: Tối nay làm tiếp; Trao đổi dàn ý ngày 05/01/2027']


def test_a_next_step_with_nothing_to_come_is_replaced_and_nothing_is_made_up(monkeypatch):
    assert _next_after(monkeypatch, None) == _next_after(monkeypatch, 'Họp ngày 09/01') == ['Tiếp theo: Tối nay làm tiếp']


def test_a_failed_question_never_fails_the_run(monkeypatch):
    async def broken(prompt, max_tokens=0):
        raise RuntimeError('down')

    monkeypatch.setattr(extract, '_ask_json', broken)
    state = _state(trang_thai='tam_dung')
    _run(_delta(trang_thai='doing', tien_do=100))
    asyncio.run(recheck.overview('Kênh', state, _state(), '2026-12-29'))
    assert state.tong_quan == 'Cũ'


def _state(**first):
    return ProjectState(tong_quan='Cũ', hang_muc=[WorkItem(id='a', ten='Máy chủ', **first), WorkItem(id='b', ten='Báo cáo')])


def test_overview_is_written_from_the_whole_list_when_it_changed(monkeypatch):
    prompts = _asked(monkeypatch, {'tong_quan': 'Mới'})
    state = _state(trang_thai='tam_dung', vuong_mac='Chờ ổ cứng')
    asyncio.run(recheck.overview('Kênh', state, _state(), '2026-12-29'))
    assert state.tong_quan == 'Mới' and '1 tạm dừng' in prompts[0] and 'Chờ ổ cứng' in prompts[0]


def test_overview_of_an_unchanged_list_is_kept_without_a_call(monkeypatch):
    prompts = _asked(monkeypatch, {'tong_quan': 'Mới'})
    state = _state()
    asyncio.run(recheck.overview('Kênh', state, _state(), '2026-12-29'))
    assert state.tong_quan == 'Cũ' and not prompts


def _hours(monkeypatch, content, first, kind):
    """What is recorded of a message whose first answer is `first`, and how many times the model was asked."""
    from open_webui.tracker import timelog

    asked = []

    async def fake(prompt, max_tokens=0):
        asked.append(prompt)
        if '→' in prompt:
            return {'k1': {'can_cu': '', 'loai': kind}}
        if 'không dùng được' not in prompt:
            return first
        return {'khong_gio': {}, 'dong': [{'tin': 'm1', 'nguoi': 'nguoi_gui', 'gio_goc': '20 giờ', 'gio': 20, 'da_lam': True, 'tong': True,
                                           'viec': None, 'ma_viec': 'KTTS01_002'}]}

    monkeypatch.setattr(extract, '_ask_json', fake)
    works = [{'id': 'a', 'ma': 'KTTS01_002', 'ma_cu': [], 'ten': 'Báo cáo', 'phu_trach': [], 'chi_tiet': []}]
    message = SimpleNamespace(id='x', created_at=1, user_name='An', content=content)
    found = asyncio.run(timelog.read_messages('Kênh', [message], {'x': '2026-12-29'}, works))
    return [d['phut'] for d in (found.get('x') or {'dong': []})['dong']], len(asked)


ABOUT = 'Tuần này em làm khoảng 20 giờ cho KTTS01_002'
AS_PLANNED = {'khong_gio': {'m1': ['du_kien', 'khoảng 20 giờ']}, 'dong': []}


def _undone(hours, written):
    return {'khong_gio': {}, 'dong': [{'tin': 'm1', 'nguoi': 'nguoi_gui', 'gio_goc': written, 'gio': hours, 'da_lam': False, 'viec': None,
                                       'ma_viec': 'KTTS01_002'}]}


@pytest.mark.hours_in_messages
def test_hours_called_planned_but_reported_are_read_again(monkeypatch):
    assert _hours(monkeypatch, ABOUT, AS_PLANNED, 'bao_da_lam') == ([1200], 3)


@pytest.mark.hours_in_messages
def test_hours_really_planned_are_not_read_again(monkeypatch):
    assert _hours(monkeypatch, 'KTTS01_002 mất khoảng 20 giờ', AS_PLANNED, 'can_bao_lau') == ([], 2)


@pytest.mark.hours_in_messages
def test_a_promise_written_as_a_line_is_no_hours(monkeypatch):
    assert _hours(monkeypatch, 'KTTS01_002 8h tối nay em sẽ làm tiếp 2 tiếng', _undone(2, '2 tiếng'), 'se_lam') == ([], 2)


@pytest.mark.hours_in_messages
def test_a_line_for_a_day_to_come_stays_for_a_manager(monkeypatch):
    assert _hours(monkeypatch, 'Ngày 05/01/2027 KTTS01_002 viết phần kết luận 3 giờ', _undone(3, '3 giờ'), 'dong_ghi_gio') == ([180], 2)


@pytest.mark.hours_in_messages
def test_a_line_not_done_whose_time_stays_unknown_waits(monkeypatch):
    first = _undone(2, '2 tiếng')
    from open_webui.tracker import timelog

    async def fake(prompt, max_tokens=0):
        return {'k1': {'loai': 'khac'}} if '→' in prompt else {'khong_gio': {}, 'dong': [dict(d) for d in first['dong']]}

    monkeypatch.setattr(extract, '_ask_json', fake)
    message = SimpleNamespace(id='x', created_at=1, user_name='An', content='KTTS01_002 2 tiếng')
    line, = asyncio.run(timelog.read_messages('Kênh', [message], {'x': '2026-12-29'}, []))['x']['dong']
    assert line['phut'] is None and '2 tiếng' in line['noi']


# Contradictions other than 100%, done work with a rest, and messages put aside


@pytest.mark.parametrize('change, now', [({'trang_thai': 'todo', 'tien_do': 50}, None), ({'tien_do': 50}, 'chua_bat_dau')])
def test_part_done_but_not_started_is_asked_again(monkeypatch, change, now):
    prompts = _asked(monkeypatch, {'v1': {'tin_cuoi': '003 lên 75%', 'ca_viec': True, 'trang_thai': 'doing'}})
    delta = _delta(**change)
    asyncio.run(recheck.full_but_open('Kênh', delta, READABLE, {'a': 'KTTS01_004'}, {}, [], {'a': now}))
    assert 'ghi 50% nhưng chưa bắt đầu' in prompts[0]
    state, _ = apply_delta(ProjectState(hang_muc=[WorkItem(id='a', ten='Cảnh báo')]), delta, {}, '2026-12-29')
    assert (state.hang_muc[0].trang_thai, state.hang_muc[0].tien_do) == ('dang_lam', 50)


LOGS = {'m1': _message(1, 'Đã gửi danh sách mất log'), 'm2': _message(2, 'Đã lấy lại log. Chưa lấy log: 5 máy')}


def _done(monkeypatch, answer, refs=('m1', 'm2')):
    prompts = _asked(monkeypatch, answer)
    delta = StateDelta.model_validate({'hang_muc_moi': [{'ten': 'Rà soát mất log', 'trang_thai': 'hoan_thanh', 'nguon': list(refs)}]})
    asyncio.run(recheck.done_with_a_rest('Kênh', delta, LOGS, {}, {}, []))
    return prompts, delta.hang_muc_moi[0].trang_thai


def test_new_work_part_done_without_a_status_is_asked(monkeypatch):
    prompts = _asked(monkeypatch, {'v1': {'ca_viec': True, 'trang_thai': 'doing'}})
    delta = StateDelta.model_validate({'hang_muc_moi': [{'ten': 'x', 'tien_do': 50, 'nguon': ['m1']}]})
    asyncio.run(recheck.full_but_open('Kênh', delta, READABLE, {}, {}, []))
    assert prompts and delta.hang_muc_moi[0].trang_thai == 'dang_lam'


def test_done_work_with_a_part_left_stays_open(monkeypatch):
    assert _done(monkeypatch, {'v1': {'con_lai': 'Chưa lấy log: 5 máy', 'trang_thai': 'doing'}})[1] == 'dang_lam'


def test_done_work_stays_done_without_a_sentence_of_the_messages(monkeypatch):
    assert _done(monkeypatch, {'v1': {'con_lai': None, 'trang_thai': 'done'}})[1] == 'hoan_thanh'
    assert _done(monkeypatch, {'v1': {'con_lai': 'còn 9 máy hỏng', 'trang_thai': 'doing'}})[1] == 'hoan_thanh'


def test_done_work_of_one_message_is_not_asked(monkeypatch):
    assert not _done(monkeypatch, {}, ('m2',))[0]


ASIDE = {'m1': _message(1, 'Task Nghiệm thu đào tạo đã hoàn thành ngày 07/12. Bổ sung task Tuning nguồn log, Đạt làm'),
         'm2': _message(2, 'xóa bỏ nội dung Báo cáo Lào Cai'), 'm3': _message(3, 'Tóm tắt giúp tôi')}


def _aside(monkeypatch, found, skip=frozenset(), drop=None, right=True):
    prompts = _asked(monkeypatch, {'muc': found, 'yeu_cau_bo': drop or {}, **{f'c{n}': {'dung': right} for n in range(1, 9)}})
    delta = StateDelta.model_validate({'khong_viec': dict.fromkeys(ASIDE, 'đã có')})
    state = ProjectState(hang_muc=[WorkItem(id='a', ten='Nghiệm thu đào tạo', trang_thai='dang_lam'), WorkItem(id='b', ten='Báo cáo Lào Cai')])
    asyncio.run(recheck.left_out('Kênh', delta, ASIDE, state, ['Việc cũ'], '2026-12-09', dict.fromkeys(ASIDE, '2026-12-09'), skip, [], {}, []))
    return prompts, delta, apply_delta(state, delta, {}, '2026-12-09')[0]


def test_a_message_wrongly_put_aside_changes_its_work_and_adds_the_new_one(monkeypatch):
    prompts, delta, state = _aside(monkeypatch, [
        {'tin': 'm1', 'cau': 'Nghiệm thu đào tạo đã hoàn thành ngày 07/12', 'loai': 'sua', 'viec': 'w1', 'trang_thai': 'done'},
        {'tin': 'm1', 'cau': 'Bổ sung task Tuning nguồn log', 'loai': 'moi', 'viec': None, 'ten': 'Tuning nguồn log', 'nguoi': ['Đạt']}])
    assert 'Việc cũ' in prompts[0] and 'đang làm' in prompts[0]
    assert [(i.ten, i.trang_thai) for i in state.hang_muc] == [
        ('Nghiệm thu đào tạo', 'hoan_thanh'), ('Báo cáo Lào Cai', 'dang_lam'), ('Tuning nguồn log', 'chua_bat_dau')]
    assert delta.hang_muc_moi[0].giao_cho.ten == ['Đạt'] and set(delta.khong_viec) == {'m2', 'm3'}


def test_a_removal_put_aside_is_a_request_for_the_manager(monkeypatch):
    _, delta, state = _aside(monkeypatch, [], drop={'m2': 'w2', 'm9': 'w1'})
    assert delta.huy[0]['id'] == 'b' and len(state.hang_muc) == 2


def test_nothing_is_taken_from_words_no_message_has_and_time_sheets_are_not_asked(monkeypatch):
    prompts, delta, _ = _aside(monkeypatch, [{'tin': 'm1', 'cau': 'đã hủy', 'loai': 'sua', 'viec': 'w1', 'trang_thai': 'done'}], {'m3'})
    assert not delta.cap_nhat and len(delta.khong_viec) == 3 and '[m3]' not in prompts[0]
    _, delta, _ = _aside(monkeypatch, [{'tin': 'm1', 'cau': 'Bổ sung task', 'loai': 'sua', 'viec': 'w9', 'trang_thai': 'done'}])
    assert not delta.cap_nhat  # no such work


def test_what_does_not_hold_by_itself_or_is_closed_work_is_left(monkeypatch):
    new = {'tin': 'm1', 'cau': 'Bổ sung task Tuning nguồn log', 'loai': 'moi', 'viec': None, 'ten': 'Tuning nguồn log'}
    done = {'tin': 'm1', 'cau': 'đã hoàn thành ngày 07/12', 'loai': 'sua', 'viec': 'w1', 'trang_thai': 'done'}
    _, delta, _ = _aside(monkeypatch, [new, done], right=False)
    assert not delta.cap_nhat and not delta.hang_muc_moi
    assert not _aside(monkeypatch, [{**new, 'ten': 'Việc cũ'}])[1].hang_muc_moi
    assert not _aside(monkeypatch, [], set(ASIDE))[0]


def test_an_older_message_does_not_undo_a_later_one_and_a_missing_deadline_is_filled(monkeypatch):
    messages = {'m1': _message(1, 'Tư vấn: chưa bắt đầu, xong giữa tháng 1/2027'), 'm2': _message(2, 'Tư vấn hoàn thiện 50%')}
    _asked(monkeypatch, {'muc': [{'tin': 'm1', 'cau': 'chưa bắt đầu', 'loai': 'sua', 'viec': 'w1', 'trang_thai': 'todo', 'han': '2027-01-15'}]})
    delta = StateDelta.model_validate({'hang_muc_moi': [{'ten': 'Tư vấn', 'trang_thai': 'dang_lam', 'tien_do': 50, 'nguon': ['m1', 'm2']}]})
    days = {'m1': '2026-11-17', 'm2': '2026-12-01'}
    asyncio.run(recheck.left_out('Kênh', delta, messages, ProjectState(), [], '2026-12-01', days, set(), ['m1'], {}, []))
    assert (delta.hang_muc_moi[0].trang_thai, delta.hang_muc_moi[0].han) == ('dang_lam', '2027-01-15')


def test_a_result_told_of_work_not_started_is_asked_again(monkeypatch):
    prompts = _asked(monkeypatch, {'v1': {'ca_viec': True, 'trang_thai': 'done'}})
    delta = _delta(trang_thai='todo', ket_qua='Đã mở thầu từ 1/12')
    _run(delta)
    assert 'Đã mở thầu từ 1/12' in prompts[0] and delta.cap_nhat[0].trang_thai == 'hoan_thanh'
    _asked(monkeypatch, {'v1': {'ca_viec': False, 'trang_thai': 'done'}})
    delta = _delta(trang_thai='todo', ket_qua='Đã xong phần 1')
    _run(delta)
    assert delta.cap_nhat[0].trang_thai == 'dang_lam'
