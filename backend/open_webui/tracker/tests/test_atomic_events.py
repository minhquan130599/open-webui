from open_webui.tracker.schema import StateDelta, ProjectState, from_answer, apply_delta


def test_atomic_parse_preserves_updates():
    raw = {'tasks': [
        {'key': 'n1', 'title': 'Báo cáo Alpha', 'progress': 20, 'source': ['m1']},
        {'id': 'n1', 'progress': 50, 'source': ['m2']},
        {'id': 'n1', 'progress': 70, 'status': 'blocked', 'blocker': 'Chờ sơ đồ', 'source': ['m3']},
    ]}
    delta = StateDelta.model_validate(from_answer(raw, atomic=True))
    assert [n.nguon for n in delta.hang_muc_moi] == [['m1'], ['m2'], ['m3']]
    assert all(n.event_target == delta.hang_muc_moi[0].event_key for n in delta.hang_muc_moi[1:])
    refs = {r: 'msg:' + r for r in ('m1', 'm2', 'm3')}
    state, _ = apply_delta(ProjectState(), delta, refs, '2026-12-03')
    task = state.hang_muc[0]
    assert (task.tien_do, task.trang_thai, task.vuong_mac) == (70, 'bi_chan', 'Chờ sơ đồ')
    assert len(state.hang_muc) == 1
