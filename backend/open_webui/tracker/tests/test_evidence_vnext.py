"""Synthetic regressions: no customer data or private trace content in the repository."""
from types import SimpleNamespace

from open_webui.tracker import check, service
from open_webui.tracker.evidence import (conflicting_progress, exact_candidates, explicit_date,
                                          explicit_time, needs_second_look, partial_self_report)
from open_webui.tracker.schema import ItemChange, NewItem, ProjectState, StateDelta, WorkItem, apply_delta


def test_evidence_helpers():
    assert exact_candidates('Báo cáo ATTT Alpha - 70%', ['Báo cáo ATTT Alpha', 'Báo cáo ATTT Beta']) == [0]
    assert exact_candidates('Báo cáo ATTT Alpha', ['Báo cáo ATTT Alpha'] * 2) == [0, 1]
    assert explicit_date('Sẽ gửi ngày 04/12/2026.', '2026-12-04')
    assert not explicit_date('Từ 03/12/2026 đến 04/12/2026', '2026-12-04')
    assert explicit_time('Deadline 12g ngày 27/11/2026', '12:00')
    assert explicit_time('Deadline 17:30 ngày 05/12/2026', '17:30')
    assert not explicit_time('Deadline 17:30', '17:00')
    assert conflicting_progress('Trạng thái: Chưa bắt đầu - 100%', 100)
    assert not conflicting_progress('Bị chặn - 70%', 70)
    assert partial_self_report('Mình đã hoàn thành CRM của mình rồi')
    assert needs_second_look('Trạng thái: Hủy')
    assert not needs_second_look('ok em')


def test_orphan_update_preserves_source_and_reaches_reducer():
    title = 'Hoàn thiện báo cáo Alpha'
    delta = StateDelta(hang_muc_moi=[NewItem(ten=title, tien_do=20, nguon=['m1'])],
                       cap_nhat=[ItemChange(id='n9', tien_do=50, nguon=['m2']),
                                 ItemChange(id='n9', tien_do=70, trang_thai='blocked', vuong_mac='Chờ tài liệu', nguon=['m3'])])
    readable = {f'm{i}': SimpleNamespace(content=title, created_at=i) for i in range(1, 4)}
    refs = {r: 'msg:' + r for r in readable}
    counts, pending = {}, []
    service._unknown_ids_as_new(delta, set(), counts, readable=readable, ref_map=refs,
                                day='2026-12-03', pending=pending)
    assert counts['id_phuc_hoi'] == 2 and not pending and not delta.cap_nhat
    assert [x.nguon for x in delta.hang_muc_moi] == [['m1'], ['m2'], ['m3']]
    state, _ = apply_delta(ProjectState(), delta, refs, '2026-12-03')
    assert len(state.hang_muc) == 1
    item = state.hang_muc[0]
    assert (item.tien_do, item.trang_thai, item.vuong_mac) == (70, 'bi_chan', 'Chờ tài liệu')


def test_orphan_update_without_identity_goes_to_review():
    delta = StateDelta(cap_nhat=[ItemChange(id='n9', tien_do=70, nguon=['m2'])])
    pending, counts = [], {}
    service._unknown_ids_as_new(delta, set(), counts,
                                readable={'m2': SimpleNamespace(content='70%', created_at=2)},
                                ref_map={'m2': 'msg:b'}, day='2026-12-03', pending=pending)
    assert not delta.cap_nhat and not delta.hang_muc_moi
    assert pending[0]['tin_lien_quan'] == ['msg:b'] and pending[0]['tien_do'] == 70
    assert counts['id_cho_xac_nhan'] == 1


def test_deadline_correction_requires_grounded_quote():
    readable = {'m1': SimpleNamespace(content='Sẽ gửi ngày 04/12/2026.', attachments=[])}
    entry = NewItem(ten='Gửi báo cáo', han='2026-11-23', nguon=['m1'])
    answer = {'han': False, 'han_tin': '2026-12-04', 'cau_han': 'Sẽ gửi ngày 04/12/2026.'}
    check._drop_unconfirmed(entry, answer, ['han'], {}, ['m1'], readable)
    assert entry.han == '2026-12-04'
    check._drop_unconfirmed(entry, {**answer, 'han_tin': '2026-12-05'}, ['han'], {}, ['m1'], readable)
    assert entry.han is None


def test_second_look_keeps_fields():
    items = service.second_look_items({'viec': [{'ten': 'Báo cáo', 'han': '2026-12-05', 'han_gio': '17:00',
                                                'tien_do': 70, 'trang_thai': 'bi_chan', 'vuong_mac': 'Chờ tài liệu'}]}, 'm1')
    assert (items[0].han_gio, items[0].tien_do, items[0].trang_thai, items[0].vuong_mac) == (
        '17:00', 70, 'bi_chan', 'Chờ tài liệu')


def test_explicit_merge_preserves_newer_fields():
    keep = WorkItem(id='a', ten='Báo cáo', han='2026-12-01', tien_do=20,
                    moc={'han': '2026-11-25', 'tien_do': '2026-11-25'})
    drop = WorkItem(id='b', ten='Báo cáo Alpha', han='2026-12-04', han_gio='12:00', tien_do=70,
                    vuong_mac='Chờ tài liệu', chi_tiet=['Kết quả mới'],
                    moc={'han': '2026-12-02', 'tien_do': '2026-12-02', 'vuong_mac': '2026-12-02'})
    delta = StateDelta(gop=[{'vao': 'a', 'tu': ['b']}])
    state, merged = apply_delta(ProjectState(hang_muc=[keep, drop]), delta, {}, '2026-12-03')
    assert merged == {'b'}
    item = state.hang_muc[0]
    assert (item.han, item.han_gio, item.tien_do, item.vuong_mac) == ('2026-12-04', '12:00', 70, 'Chờ tài liệu')
    assert 'Kết quả mới' in item.chi_tiet
