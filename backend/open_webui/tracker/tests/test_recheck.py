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
