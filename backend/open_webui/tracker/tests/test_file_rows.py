"""The answer in English keys read into the internal delta; file rows chosen by the model by ref and made into items
from the file reading; items dated by their own message; owners only from the channel's members."""

from open_webui.tracker import assign, filerows, service
from open_webui.tracker.people import Person, link_owners, match_person
from open_webui.tracker.schema import ProjectState, StateDelta, WorkItem, apply_delta, normalize_key

PEOPLE = [
    Person(id='u1', name='Vương Bá Tuấn (NCS.HN.SALES-02)'),
    Person(id='u2', name='Vũ Việt Tiến (NCS.HN.PRESALES)'),
    Person(id='u3', name='Hoàng Thu Hà'),
    Person(id='u4', name='Vũ Tuấn Long (NCS.HN.SALES-02)'),
]


def _ctx() -> assign.Context:
    return assign.Context(people=PEOPLE, member_ids=[p.id for p in PEOPLE], owner_id=None, manager_ids=set(),
                          admin_ids=set(), config={'vai_tro': {}, 'bi_danh': {}})


def test_one_task_list_in_english_keys():
    delta = StateDelta.model_validate({
        'tasks': [
            {'title': 'Xử lý sự cố SIEM', 'status': 'doing', 'blocker': 'chờ TTDL', 'owner': {'type': 'none'}, 'source': ['m1']},
            {'id': 'a1b2c3d4', 'status': 'done', 'due': '2026-11-25', 'source': ['m2']},
            {'id': 'old1', 'relation': 'reopen', 'title': 'Khảo sát lại', 'source': ['m2']},
        ],
        'merge': [{'keep': 'x1', 'drop': ['x2']}],
        'decisions': [{'text': 'Duyệt 228 tỷ', 'date': '2026-11-19', 'source': ['m1']}],
        'summary': 'SIEM chậm, việc a xong.',
    })
    new = delta.hang_muc_moi[0]
    assert new.ten == 'Xử lý sự cố SIEM' and new.trang_thai == 'dang_lam' and new.giao_cho.kieu == 'khong_ro'
    assert 'han' not in new.model_fields_set and new.tien_do is None
    assert [(c.id, c.trang_thai, c.han) for c in delta.cap_nhat[:1]] == [('a1b2c3d4', 'done', '2026-11-25')]
    assert delta.cap_nhat[1].quan_he == 'mo_lai'
    assert delta.gop[0].vao == 'x1' and delta.quyet_dinh_moi[0].noi_dung == 'Duyệt 228 tỷ'
    assert delta.tom_tat_lo == 'SIEM chậm, việc a xong.' and delta.rui_ro is None
    state, _ = apply_delta(ProjectState(hang_muc=[WorkItem(id='a1b2c3d4', ten='Gửi dự thảo')]), delta, {'m1': 'msg:a', 'm2': 'msg:b'}, '2026-11-27')
    assert state.hang_muc[0].trang_thai == 'hoan_thanh'


def test_a_task_on_a_closed_item_keeps_its_relation():
    delta = StateDelta.model_validate({'tasks': [{'id': 'old1', 'relation': 'repeat', 'title': 'Họp tuần', 'source': ['m1']}]})
    service._closed_as_relations(delta, {'old1'})
    assert delta.cap_nhat == [] and delta.hang_muc_moi[0].viec_cu == 'old1' and delta.hang_muc_moi[0].quan_he == 'lap_lai'


def test_a_task_with_an_unknown_id_is_a_new_item():
    delta = StateDelta.model_validate({'tasks': [
        {'id': 'm1_item_4', 'title': 'Phối hợp PA05 rà soát Báo cáo NCKT', 'due': '2026-12-20', 'source': ['m1']},
        {'id': 'zzz', 'progress': 50},
        {'id': 'abc', 'progress': 20},
    ]})
    counts: dict = {}
    service._unknown_ids_as_new(delta, {'abc'}, counts)
    assert [c.id for c in delta.cap_nhat] == ['abc']
    assert delta.hang_muc_moi[0].ten == 'Phối hợp PA05 rà soát Báo cáo NCKT' and delta.hang_muc_moi[0].han == '2026-12-20'
    assert counts == {'id_la_viec_moi': 1, 'id_khong_ton_tai': 1}


def _rows(n: int = 3) -> list[dict]:
    result = {'file_id': 'f-1', 'name': 'BD2.xlsx', 'items': [
        {'ten': f'Bước {i}', 'phu_trach': ['Vũ Tuấn Long'], 'han': f'2026-12-0{i}', 'trang_thai': 'hoan_thanh' if i == 1 else 'chua_bat_dau',
         'chi_tiet': [f'chi tiết {i}'], 'trich_dan': f'OPP_A | Bước {i} | Vũ Tuấn Long', 'dong': 4 + i,
         'khoa': f'table:Theo doi:{4 + i}#1', 'xac_minh': True}
        for i in range(1, n + 1)]}
    return service._file_candidates([result], [], 0, frozenset())


def test_rows_of_closed_items_are_left_out_only_for_files_sent_before_the_closing():
    result = {'file_id': 'f-1', 'name': 'x', 'items': [
        {'ten': 'Bước 1', 'khoa': 'table:S:5#1'}, {'ten': 'Bước 2', 'khoa': 'table:S:6#1'}, {'ten': 'Bước 3', 'khoa': 'table:S:7#1'}]}
    archive = [{'ten': 'Bước 1', 'archived_at': 200, 'nguon': []}, {'ten': 'Khác', 'archived_at': 200, 'nguon': ['table:S:6#1']}]
    before = service._file_candidates([result], archive, 100, frozenset())
    assert [r['ten'] for r in before] == ['Bước 3'] and before[0]['noi'] == 'sheet "S" dòng 7'
    after = service._file_candidates([result], archive, 300, frozenset())
    assert [r['ten'] for r in after] == ['Bước 1', 'Bước 2', 'Bước 3']  # sent after the closing: new information
    assert service._file_candidates([result], [], 0, frozenset({'f-1'})) == []


def test_closed_work_mentioned_again_after_the_closing_is_a_new_item():
    archive = {'old1': {'id': 'old1', 'ten': 'Khảo sát PH04', 'archive_kind': 'dong', 'archived_at': 100}}
    delta = StateDelta.model_validate({'tasks': [{'id': 'old1', 'relation': 'reopen', 'title': 'Khảo sát PH04', 'source': ['m1']}]})
    service._closed_as_relations(delta, set(archive))
    state, _ = apply_delta(ProjectState(), delta, {'m1': 'msg:a'}, '2026-11-30', archived=archive, sent_ns=200)
    assert len(state.hang_muc) == 1 and state.hang_muc[0].id != 'old1'
    assert 'Mở lại việc đã đóng' in state.hang_muc[0].chi_tiet[-1]
    earlier, _ = apply_delta(ProjectState(), delta, {'m1': 'msg:a'}, '2026-11-30', archived=archive, sent_ns=50)
    assert earlier.hang_muc == []  # a message from before the closing changes nothing


def test_chosen_rows_become_items_from_the_file_reading():
    rows = _rows(3)
    state = ProjectState(hang_muc=[WorkItem(id='e1', ten='Bước 3 cũ', trang_thai='dang_lam', nguon=['msg:old'])])
    choices = [{'refs': {'f1': rows[0], 'f2': rows[1], 'f3': rows[2]}, 'answer': {
        'new': {'OPP_A': ['f1', 'f2', 'f9']}, 'existing': {'f3': 'e1', 'f2': 'nope'}, 'skip': ''}}]
    counts = filerows.apply_choices(state, choices, 'msg1', '2026-11-16', _ctx(), 'u4')
    assert counts == {'new': 2, 'existing': 1, 'closed': 0, 'reopen': 0, 'unknown': 2}
    first = state.hang_muc[1]
    assert first.ten == 'Bước 1 – OPP_A' and first.han == '2026-12-01' and first.trang_thai == 'hoan_thanh'
    assert first.hoan_thanh_luc == '2026-11-16' and first.tao_luc == '2026-11-16' and first.chi_tiet == ['chi tiết 1']
    assert first.phu_trach == ['Vũ Tuấn Long'] and first.phu_trach_links == {'Vũ Tuấn Long': 'u4'}
    assert first.nguon == ['msg:msg1', 'file:f-1', 'table:Theo doi:5#1']
    existing = state.hang_muc[0]
    assert existing.han == '2026-12-03' and existing.trang_thai == 'chua_bat_dau' and 'table:Theo doi:7#1' in existing.nguon


def test_the_row_prompt_asks_for_refs_only():
    rows = _rows(2)
    line = filerows.row_line('f1', rows[0])
    assert line.startswith('[f1] sheet "Theo doi" dòng 5: Bước 1') and 'dòng gốc: OPP_A' in line
    assert 'Chỉ ghi mã dòng và id' in filerows.CHOOSE_PROMPT


def test_items_are_dated_by_their_own_message():
    delta = StateDelta.model_validate({'tasks': [{'title': 'Việc tin 1', 'source': ['m1']}, {'title': 'Việc tin 3', 'source': ['m3']}]})
    days = {'m1': '2026-11-17', 'm3': '2026-11-27'}
    state, _ = apply_delta(ProjectState(), delta, {'m1': 'msg:a', 'm3': 'msg:c'}, '2026-11-27', ref_days=days)
    assert [i.tao_luc for i in state.hang_muc] == ['2026-11-17', '2026-11-27']


def test_the_answer_record_keeps_how_work_was_given():
    delta = StateDelta.model_validate({'tasks': [{'title': 'Xin ý kiến anh Sơn', 'owner': {'type': 'self'}, 'source': ['m1']}]})
    assert service._answer_record(delta)['hang_muc_moi'][0]['giao_cho'] == {'kieu': 'tu_nhan'}


def test_names_in_any_order_match_one_member():
    assert match_person('Tiến Vũ', PEOPLE) == 'u2'
    assert match_person('Hà Thu', PEOPLE) == 'u3'
    assert match_person('Nguyễn Văn Thiết', PEOPLE) is None  # not in the channel: never linked


def test_a_member_marked_outside_is_linked_again():
    state = ProjectState(hang_muc=[WorkItem(id='x', ten='Theo dõi mời thầu', phu_trach=['Vương Bá Tuấn', 'Chủ đầu tư'],
                                           ben_ngoai=['Vương Bá Tuấn', 'Chủ đầu tư'])])
    assert link_owners(state, PEOPLE)
    assert state.hang_muc[0].ben_ngoai == ['Chủ đầu tư'] and state.hang_muc[0].phu_trach_ids == ['u1']
    state = ProjectState(hang_muc=[WorkItem(id='y', ten='Gặp chị Hà', phu_trach=['Hà'], ben_ngoai=['Hà'])])
    link_owners(state, PEOPLE)
    assert state.hang_muc[0].ben_ngoai == ['Hà'] and state.hang_muc[0].phu_trach_ids == []


def test_a_member_the_model_called_outside_or_a_role_is_that_person():
    sources = [assign.Source(text='Vương Bá Tuấn theo dõi mời thầu; Vũ Việt Tiến lập hồ sơ', sender_id='u3')]
    outside = assign.resolve({'kieu': 'khong_ro', 'ben_ngoai': ['Vương Bá Tuấn']}, [], sources, _ctx())
    assert outside.names == ['Vương Bá Tuấn'] and outside.external == [] and outside.links == {'Vương Bá Tuấn': 'u1'}
    role = assign.resolve({'kieu': 'chuc_vu', 'chuc_vu': 'Vũ Việt Tiến'}, [], sources, _ctx())
    assert role.names == ['Vũ Việt Tiến'] and role.group is None and role.teams == []


def test_a_file_is_put_aside_only_with_the_sentence_that_says_so():
    delta = StateDelta.model_validate({'ignore_files': [
        {'file': 'BD2.xlsx', 'quote': 'update thêm một số thông tin'},
        {'file': 'Mau.docx', 'quote': 'file Mẫu.docx chỉ là tài liệu tham khảo'},
        'Khac.xlsx',
    ]})
    counts: dict = {}
    kept = service._quoted_drops(delta, ['@Knight file mẫu.docx chỉ là tài liệu tham khảo, không phải đầu việc'], counts)
    assert kept == ['Mau.docx'] and counts == {'bo_tep_khong_bang_chung': 2}


def test_rows_of_closed_work_stay_closed_unless_the_file_shows_it_again():
    rows = _rows(3)
    closed = {'old1': {'id': 'old1', 'ten': 'Bước 1 – OPP_A', 'archive_kind': 'dong', 'archived_at': 1_700_000_000_000_000_000},
              'old2': {'id': 'old2', 'ten': 'Bước 2 – OPP_A', 'archive_kind': 'dong', 'archived_at': 1_700_000_000_000_000_000}}
    state = ProjectState()
    choices = [{'refs': {'f1': rows[0], 'f2': rows[1], 'f3': rows[2]},
                'answer': {'closed': {'f1': 'old1'}, 'reopen': {'f2': 'old2'}, 'new': {'OPP_A': ['f3']}}}]
    counts = filerows.apply_choices(state, choices, 'msg1', '2026-11-30', _ctx(), 'u4', closed)
    assert counts == {'new': 1, 'existing': 0, 'closed': 1, 'reopen': 1, 'unknown': 0}
    names = [i.ten for i in state.hang_muc]
    assert names == ['Bước 3 – OPP_A', 'Bước 2 – OPP_A']  # the unchanged closed step is not made again
    assert 'Mở lại việc đã đóng ngày' in state.hang_muc[1].chi_tiet[-1]


def test_the_row_prompt_lists_closed_work():
    text = filerows.CHOOSE_PROMPT.format(name='x', channel='c', kind='k', reason='r', sender='s', message='m', rows='[f1] a',
                                         items='-', closed='old1 | Bước 1 | đóng 2026-11-28', note='', template_skip='')
    assert 'old1 | Bước 1' in text and '"closed"' in text and '"reopen"' in text


def test_rows_without_an_owner_go_to_who_the_message_says():
    thuy = Person(id='u5', name='Chu Thị Thanh Thủy (NCS.HN.SALES-02)', email='thuy.chu@example.com')
    ctx = assign.Context(people=[*PEOPLE, thuy], member_ids=[p.id for p in [*PEOPLE, thuy]], owner_id=None,
                         manager_ids=set(), admin_ids=set(), config={'vai_tro': {}, 'bi_danh': {}})
    result = {'file_id': 'f-2', 'name': 'Thuy.chu_Báo cáo phát triển KH.xlsx', 'items': [
        {'ten': 'Follow UBCKNN', 'trang_thai': 'chua_bat_dau', 'khoa': 'table:Công ty follow:2#1', 'dong': 2},
        {'ten': 'Ký hợp đồng HCTech', 'phu_trach': ['Vũ Tuấn Long'], 'khoa': 'table:Công ty follow:3#1', 'dong': 3}]}
    rows = service._file_candidates([result], [], 0, frozenset())
    said = 'Em xin update báo cáo của em. Nhờ @Knight tổng hợp\nThuy.chu_Báo cáo phát triển KH.xlsx'
    for owner, sender in (({'type': 'self'}, 'u5'), ({'type': 'named', 'names': ['Thuy.chu']}, 'u4')):
        state = ProjectState()
        choices = [{'refs': {'f1': rows[0], 'f2': rows[1]}, 'answer': {'owner_if_missing': owner, 'new': {'': ['f1', 'f2']}}}]
        filerows.apply_choices(state, choices, 'm', '2026-11-26', ctx, sender, {}, said)
        first, second = state.hang_muc
        assert first.phu_trach_links == {'Chu Thị Thanh Thủy': 'u5'} and not first.chua_giao
        assert second.phu_trach == ['Vũ Tuấn Long']  # a row that names its owner keeps it
    state = ProjectState()
    choices = [{'refs': {'f1': rows[0]}, 'answer': {'owner_if_missing': {'type': 'named', 'names': ['Nguyễn Văn X']}, 'new': {'': ['f1']}}}]
    filerows.apply_choices(state, choices, 'm', '2026-11-26', ctx, 'u4', {}, said)
    assert state.hang_muc[0].phu_trach == []  # a name the message does not hold is not taken
