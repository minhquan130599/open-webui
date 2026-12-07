from open_webui.tracker.schema import WorkItem, ItemChange, ProjectState, StateDelta, apply_delta
from open_webui.tracker.reducer import apply_patch


def test_idempotent_patch():
    item = WorkItem(id='a', ten='Việc A')
    patch = ItemChange(id='a', tien_do=70, nguon=['m1'])
    assert apply_patch(item, patch, '2026-12-03', '2026-12-03T09:00:00', ['msg:a'])
    assert not apply_patch(item, patch, '2026-12-03', '2026-12-03T09:00:00', ['msg:a'])
    assert len(item.event_ids) == 1


def test_reopen_keeps_archived_identity_in_live_pipeline():
    archived = {'old': {'id': 'old', 'ten': 'Báo cáo', 'trang_thai': 'hoan_thanh',
                         'phu_trach': ['An'], 'archived_at': 10}}
    from open_webui.tracker.schema import NewItem
    delta = StateDelta(hang_muc_moi=[NewItem(ten='Báo cáo', viec_cu='old', quan_he='mo_lai', nguon=['m1'])])
    reopened = set()
    state, _ = apply_delta(ProjectState(), delta, {'m1': 'msg:a'}, '2026-12-03',
                            archived=archived, sent_ns=20, reopened=reopened)
    assert reopened == {'old'} and state.hang_muc[0].id == 'old'
    assert state.hang_muc[0].phu_trach == ['An']
