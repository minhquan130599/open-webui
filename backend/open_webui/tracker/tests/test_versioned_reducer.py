from open_webui.tracker.schema import StateDelta, ProjectState, WorkItem, ItemChange, from_answer, apply_delta
from open_webui.tracker.reducer import merge_items


def test_atomic_out_of_order_updates():
    raw = {'tasks': [
        {'key': 'n1', 'title': 'Báo cáo Alpha', 'progress': 20, 'source': ['m1']},
        {'id': 'n1', 'progress': 70, 'status': 'blocked', 'blocker': 'Chờ sơ đồ', 'source': ['m3']},
        {'id': 'n1', 'progress': 50, 'source': ['m2']},
    ]}
    delta = StateDelta.model_validate(from_answer(raw, atomic=True))
    versions = {f'm{i}': f'2026-12-03T0{i}:00:00' for i in range(1, 4)}
    refs = {r: 'msg:' + r for r in versions}
    state, _ = apply_delta(ProjectState(), delta, refs, '2026-12-03', ref_versions=versions)
    task = state.hang_muc[0]
    assert (task.tien_do, task.trang_thai, task.vuong_mac) == (70, 'bi_chan', 'Chờ sơ đồ')
    assert task.bang_chung['tien_do'] == ['msg:m3']
    assert len(state.hang_muc) == 1


def test_older_same_day_update_does_not_overwrite():
    state = ProjectState(hang_muc=[WorkItem(id='a', ten='Báo cáo', tien_do=70,
                                          moc={'tien_do': '2026-12-03T17:00:00'})])
    delta = StateDelta(cap_nhat=[ItemChange(id='a', tien_do=50, nguon=['m1'])])
    result, _ = apply_delta(state, delta, {'m1': 'msg:a'}, '2026-12-03',
                            ref_versions={'m1': '2026-12-03T10:00:00'})
    assert result.hang_muc[0].tien_do == 70


def test_merge_preserves_explicit_clear():
    a = WorkItem(ten='Báo cáo', vuong_mac='Chờ sơ đồ', moc={'vuong_mac': '2026-12-01'})
    b = WorkItem(ten='Báo cáo', moc={'vuong_mac': '2026-12-02'}, bang_chung={'vuong_mac': ['msg:b']})
    merge_items(a, b)
    assert a.vuong_mac is None and a.bang_chung['vuong_mac'] == ['msg:b']
