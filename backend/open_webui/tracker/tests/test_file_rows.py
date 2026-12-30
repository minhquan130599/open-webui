"""The answer in English keys read into the internal delta; file rows chosen by the model by ref and made into items
from the file reading; items dated by their own message; owners only from the channel's members."""

import asyncio

import pytest

from open_webui.tracker import assign, filerows, service
from open_webui.tracker.config import TRACKER_RECONCILE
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
    archive = [{'ten': 'Bước 1', 'archived_at': 200, 'nguon': ['file:f-1']},
               {'ten': 'Khác', 'archived_at': 200, 'nguon': ['file:f-1', 'table:S:6#1']}]
    before = service._file_candidates([result], archive, 100, frozenset())
    assert [r['ten'] for r in before] == ['Bước 3'] and before[0]['noi'] == 'sheet "S" dòng 7'
    after = service._file_candidates([result], archive, 300, frozenset())
    assert [r['ten'] for r in after] == ['Bước 1', 'Bước 2', 'Bước 3']  # sent after the closing: new information
    assert service._file_candidates([result], [], 0, frozenset({'f-1'})) == []
    # Another file with the same sheet and row numbers is not this closed work: its rows go to the model.
    other = {**result, 'file_id': 'f-2'}
    assert len(service._file_candidates([other], archive, 100, frozenset())) == 3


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
    # f2 was both new and an unknown id: not applied (unresolved); the unknown ref f9 is nobody's row.
    assert counts == {'new': 1, 'existing': 1, 'closed': 0, 'reopen': 0, 'planned': 0, 'skip': 0, 'unresolved': 1}
    first = state.hang_muc[1]
    assert first.ten == 'Bước 1 – OPP_A' and first.han == '2026-12-01' and first.trang_thai == 'hoan_thanh'
    assert first.hoan_thanh_luc == '2026-11-16' and first.tao_luc == '2026-11-16' and first.chi_tiet == ['chi tiết 1']
    assert first.phu_trach == ['Vũ Tuấn Long'] and first.phu_trach_links == {'Vũ Tuấn Long': 'u4'}
    assert first.nguon == ['msg:msg1', 'file:f-1', 'table:Theo doi:5#1']
    existing = state.hang_muc[0]
    assert existing.han == '2026-12-03' and existing.trang_thai == 'chua_bat_dau' and 'table:Theo doi:7#1' in existing.nguon
    assert existing.phu_trach == ['Vũ Tuấn Long'] and existing.chi_tiet == ['chi tiết 3']  # the row names its owner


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
    assert counts == {'new': 1, 'existing': 0, 'closed': 1, 'reopen': 1, 'planned': 0, 'skip': 0, 'unresolved': 0}
    names = [i.ten for i in state.hang_muc]
    assert names == ['Bước 2 – OPP_A', 'Bước 3 – OPP_A']  # in row order; the unchanged closed step is not made again
    assert 'Mở lại việc đã đóng ngày' in state.hang_muc[0].chi_tiet[-1]


def test_the_row_prompt_lists_closed_work():
    text = filerows.CHOOSE_PROMPT.format(name='x', channel='c', kind='k', reason='r', sender='s', sent='2026-11-30', message='m', rows='[f1] a',
                                         items='-', closed='old1 | Bước 1 | đóng 2026-11-28', note='', template_skip='',
                                         context='[sau] Hà: file này chỉ để tham khảo', items_origin='',
                                         existing_rule=filerows.EXISTING_ONE, dropped_rule='', dropped_key='')
    assert 'old1 | Bước 1' in text and '"closed"' in text and '"reopen"' in text
    assert 'file này chỉ để tham khảo' in text


def test_the_conversation_around_a_file_is_shown(monkeypatch):
    import asyncio
    from types import SimpleNamespace

    def message(id, at, user, content, parent=None, meta=None):
        return SimpleNamespace(id=id, created_at=at, user_id=user, content=content, parent_id=parent, meta=meta or {},
                               data={}, app_id=None)

    async def near(channel_id, message_id, created_at, parent_id, before, after):
        return ([message('a', 1, 'u3', 'Anh gửi khung mẫu để các em dựa theo'), message('b', 2, 'u3', 'ok')],
                [message('c', 4, 'u4', 'Em cập nhật file này giúp nhé', parent='m'),
                 message('d', 5, 'u4', 'Bản tóm tắt', meta={'model_id': 'knight'})])

    async def users(ids):
        return [SimpleNamespace(id='u3', name='Hoàng Thu Hà'), SimpleNamespace(id='u4', name='Vũ Tuấn Long')]

    monkeypatch.setattr(service.Trackers, 'get_messages_near', near)
    monkeypatch.setattr(service.Users, 'get_users_by_user_ids', users)
    sent = service.PromptMessage(id='m', created_at=3, user_name='Hà', content='', files=['KH.xlsx'])
    text = asyncio.run(service._file_context('ch', sent))
    lines = text.split('\n')
    assert len(lines) == 2  # "ok" and the assistant's reply are left out
    assert lines[0].startswith('[trước]') and 'Hoàng Thu Hà: Anh gửi khung mẫu' in lines[0]
    assert lines[1].startswith('[sau]') and 'trả lời trong luồng của tin gửi tệp' in lines[1]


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
    # Only the conversation around writes the name: a member of the channel counts, a phrase written there does not
    # ("hợp đồng mua hàng" is no owner "Mua hàng").
    around = '[sau] Hà: hôm nay cần xong hợp đồng mua hàng; file này là kế hoạch của chị Chu Thị Thanh Thủy'
    for names, owners in ((['Mua hàng'], []), (['Chu Thị Thanh Thủy'], ['Chu Thị Thanh Thủy'])):
        state = ProjectState()
        choices = [{'refs': {'f1': rows[0]}, 'answer': {'owner_if_missing': {'type': 'named', 'names': names}, 'new': {'': ['f1']}}}]
        filerows.apply_choices(state, choices, 'm', '2026-11-26', ctx, 'u4', {}, 'Gửi kế hoạch\nKH.xlsx', around=around)
        assert state.hang_muc[0].phu_trach == owners


def test_a_newer_row_moves_the_task_to_its_new_owner():
    rows = _rows(1)
    row = {**rows[0], 'phu_trach': ['Vũ Việt Tiến'], 'chi_tiet': ['chuyển cho Tiến']}
    # An item read from an earlier version of the file: the newer version moves it.
    item = WorkItem(id='e1', ten='Bước 1', phu_trach=['Vũ Tuấn Long'], phu_trach_links={'Vũ Tuấn Long': 'u4'},
                    chi_tiet=['chi tiết 1'], nguon=['msg:old', 'file:f-1', 'table:Theo doi:5#1'])
    state = ProjectState(hang_muc=[item])
    filerows.apply_choices(state, [{'refs': {'f1': row}, 'answer': {'existing': {'f1': 'e1'}}}], 'msg2', '2026-11-20', _ctx(), 'u3')
    assert item.phu_trach == ['Vũ Việt Tiến'] and item.phu_trach_links == {'Vũ Việt Tiến': 'u2'}
    assert item.chi_tiet == ['chuyển cho Tiến', 'chi tiết 1']  # the newer version of the table describes it first
    # A row that names nobody keeps the owner the item has.
    filerows.apply_choices(state, [{'refs': {'f1': {**rows[0], 'phu_trach': []}}, 'answer': {'existing': {'f1': 'e1'}}}],
                           'msg3', '2026-11-21', _ctx(), 'u3')
    assert item.phu_trach == ['Vũ Việt Tiến']


def test_a_file_reporting_on_an_earlier_day_does_not_take_back_newer_values():
    # 03/12 a message reports the work done; 04/12 someone sends again the report of 02/12, where it is 60%.
    delta = StateDelta.model_validate({'tasks': [{'id': 'e1', 'status': 'done', 'due': '2026-12-05', 'source': ['m1']}]})
    item = WorkItem(id='e1', ten='Triển khai SIEM', trang_thai='dang_lam', tien_do=40, nguon=['msg:a'])
    state, _ = apply_delta(ProjectState(hang_muc=[item]), delta, {'m1': 'msg:b'}, '2026-12-03')
    item = state.hang_muc[0]
    assert item.trang_thai == 'hoan_thanh' and item.moc['trang_thai'] == '2026-12-03' and item.moc['han'] == '2026-12-03'
    row = {'ten': 'Triển khai SIEM', 'trang_thai': 'dang_lam', 'tien_do': 60, 'han': '2026-12-10', 'chi_tiet': ['đã cài 3/5 máy'],
           'vuong_mac': 'chờ license', 'key': 'table:BC:4#1', 'file_id': 'f1'}
    counts = filerows.apply_choices(state, [{'refs': {'f1': row}, 'answer': {'existing': {'f1': 'e1'}}}], 'msg2',
                                    '2026-12-04', _ctx(), 'u3', report_day='2026-12-02')
    # Done work is 100% (schema._set_status), and the older report's 60% does not take it back.
    assert (item.trang_thai, item.han, item.tien_do) == ('hoan_thanh', '2026-12-05', 100)
    assert item.vuong_mac == 'chờ license' and 'đã cài 3/5 máy' in item.chi_tiet  # nothing newer said about these
    assert counts['giu_gia_tri_moi_hon'] == 1 and item.cap_nhat_luc == '2026-12-04'
    # The report of the day itself (or a later one) does update the work.
    filerows.apply_choices(state, [{'refs': {'f1': {**row, 'trang_thai': 'bi_chan'}}, 'answer': {'existing': {'f1': 'e1'}}}],
                           'msg3', '2026-12-05', _ctx(), 'u3', report_day='2026-12-05')
    assert (item.trang_thai, item.tien_do, item.moc['trang_thai']) == ('bi_chan', 60, '2026-12-05')


def test_a_deadline_the_message_sent_with_the_file_gives_is_of_that_day():
    item = WorkItem(id='e1', ten='Bước 1', han='2026-12-01', nguon=['msg:a'], moc={'han': '2026-12-03'})
    row = {'ten': 'Bước 1', 'han': '2026-12-20', 'han_tu_tin': True, 'key': 'table:KH:5#1', 'file_id': 'f1'}
    filerows._update_from_row(item, row, 'msg2', '2026-12-04', report_day='2026-11-30')
    assert item.han == '2026-12-20' and item.moc['han'] == '2026-12-04'


def test_every_row_gets_exactly_one_outcome():
    refs = {f'f{i}': {'ten': f'r{i}'} for i in range(1, 7)}
    answer = {'new': {'A': ['f1', 'f1'], 'B': ['f2']}, 'existing': {'f2': 'e1', 'f3': 'e1', 'f4': 'zz'},
              'skip': ['f5']}
    decided, problems = filerows.check_answer(answer, refs, {'e1'}, set())
    # f1 twice in one place counts once; f6, written nowhere, is skipped as the prompt says.
    assert decided == {'f1': ('new', 'A'), 'f3': ('existing', 'e1'), 'f5': ('skip', ''), 'f6': ('skip', '')}
    assert set(problems) == {'f2', 'f4'}
    assert 'nhiều mục' in problems['f2'] and 'zz' in problems['f4']


@pytest.mark.skipif(TRACKER_RECONCILE, reason='old pipeline only (reconcile mode: one call sees every item, sizes for 256k)')
def test_unclear_rows_are_asked_again_and_two_rows_never_share_an_item(monkeypatch):
    import asyncio

    rows = _rows(3)
    asked = []

    async def fake_ask(prompt, max_tokens):
        asked.append(prompt)
        if len(asked) == 1:  # f1 and f2 both on e1, f3 left out (skipped)
            return {'reason': 'f3 không phải việc', 'existing': {'f1': 'e1', 'f2': 'e1'}}
        # Asked in a small question with only that item and the two rows that went to it (r1 = f1, r2 = f2).
        assert 'Bước 1 | phụ trách: -' in prompt and 'ghi từ tin nhắn' in prompt and '[r1]' in prompt and '[r2]' in prompt and '[r3]' not in prompt
        return {'chinh_la': 'r1', 'ly_do': 'r2 là bước khác'}

    async def no_neighbours(items, part):
        return list(range(len(items)))

    monkeypatch.setattr(filerows, '_ask', fake_ask)
    monkeypatch.setattr(filerows, '_neighbours', no_neighbours)
    items = [WorkItem(id='e1', ten='Bước 1', nguon=['msg:old'])]
    choices = asyncio.run(filerows.choose_rows('c', 'x', {'type': 'task_list'}, rows, items, 's', 'm'))
    assert len(asked) == 2
    assert choices[0]['decided'] == {'f1': ('existing', 'e1'), 'f2': ('new', ''), 'f3': ('skip', '')}
    assert choices[0]['unresolved'] == {}


def test_the_channel_name_is_never_an_object_label(monkeypatch):
    import asyncio

    rows = _rows(1)

    async def fake_ask(prompt, max_tokens):
        return {'new': {'da9926034_si-anm': ['f1']}}

    async def no_neighbours(items, part):
        return []

    monkeypatch.setattr(filerows, '_ask', fake_ask)
    monkeypatch.setattr(filerows, '_neighbours', no_neighbours)
    choices = asyncio.run(filerows.choose_rows('da9926034_si-anm', 'x', {'type': 'task_list'}, rows, [], 's', 'm'))
    assert choices[0]['decided'] == {'f1': ('new', '')}


def test_a_file_sent_before_the_closing_never_reopens_it():
    rows = _rows(1)
    closed = {'old1': {'id': 'old1', 'ten': 'Bước 1', 'archive_kind': 'dong', 'archived_at': 500}}
    state = ProjectState()
    counts = filerows.apply_choices(state, [{'refs': {'f1': rows[0]}, 'answer': {'reopen': {'f1': 'old1'}}}],
                                    'msg1', '2026-11-30', _ctx(), 'u4', closed, '', 100)
    assert counts['reopen'] == 0 and counts['closed'] == 1 and state.hang_muc == []


def test_an_edited_message_withdraws_only_what_it_made():
    state = ProjectState(hang_muc=[
        WorkItem(id='a', ten='Làm X', nguon=['msg:e']),
        WorkItem(id='b', ten='Làm Y', nguon=['msg:e', 'msg:other']),
        WorkItem(id='c', ten='Dòng tệp', nguon=['msg:e', 'file:f', 'table:S:5#1']),
        WorkItem(id='d', ten='Làm Z', nguon=['msg:n']),
    ])
    delta = StateDelta.model_validate({'withdraw': [
        {'id': 'a', 'source': 'm1'}, {'id': 'b', 'source': ['m1']}, {'id': 'c', 'source': 'm1'}, {'id': 'd', 'source': 'm2'}],
        'tasks': [{'id': 'a', 'progress': 10}]})
    counts: dict = {}
    removed = service._withdraw(state, delta, {'m1': 'msg:e', 'm2': 'msg:n'}, {'e'}, counts)
    assert removed == ['Làm X'] and [c.id for c in delta.cap_nhat] == []
    assert [i.id for i in state.hang_muc] == ['b', 'c', 'd'] and state.hang_muc[0].nguon == ['msg:other']
    assert counts == {'rut_khong_hop_le': 2}  # a file row, and a message that was not edited


def test_a_reply_shows_the_message_it_answers_and_its_tasks():
    import datetime as dt

    from open_webui.tracker.prompts import PromptMessage, build_update_messages

    state = ProjectState(hang_muc=[WorkItem(id='t1', ten='Gửi báo giá PH04', nguon=['msg:p'])])
    parent = PromptMessage(id='p', created_at=1_700_000_000_000_000_000, user_name='Hà', content='@Long gửi báo giá PH04 nhé')
    reply = PromptMessage(id='r', created_at=1_700_000_100_000_000_000, user_name='Long', content='xong rồi', parent_id='p')
    chat, _ = build_update_messages('c', state, [reply], dt.UTC, 500, reply.created_at, parents={'p': parent})
    text = chat[1]['content']
    assert '«@Long gửi báo giá PH04 nhé»' in text and '#t1' in text and 'việc của luồng mà m1 trả lời' in text


def test_the_open_work_of_the_same_sender_is_always_shown():
    from open_webui.tracker.schema import state_for_prompt

    items = [WorkItem(id=f'x{i}', ten=f'Việc khác số {i} ' + 'a' * 80, nguon=['msg:o']) for i in range(40)]
    items.append(WorkItem(id='plan', ten='Theo dõi các máy được cài', trang_thai='chua_bat_dau', nguon=['msg:p']))
    text = state_for_prompt(ProjectState(hang_muc=items), 'Kế hoạch mới: Duy theo dõi máy tính đã cài EDR', 1500,
                            pinned={'plan'})
    assert '#plan' in text and 'chỉ liệt kê' in text


def test_a_live_update_gets_a_free_model_slot_before_a_rebuild(monkeypatch):
    import asyncio

    from open_webui.tracker import llm

    monkeypatch.setattr(llm, 'TRACKER_LLM_MAX_PARALLEL', 1)
    limiter = llm._Limiter()
    order = []

    async def call(name, background):
        await limiter.acquire(background)
        order.append(name)
        await asyncio.sleep(0)
        limiter.release()

    async def main():
        await limiter.acquire(False)  # the slot is busy
        tasks = [asyncio.create_task(call('rebuild', True)), asyncio.create_task(call('live', False))]
        await asyncio.sleep(0)
        limiter.release()
        await asyncio.gather(*tasks)

    asyncio.run(main())
    assert order == ['live', 'rebuild'] and limiter.busy == 0


def test_withdrawn_work_waits_for_a_manager_instead_of_being_removed():
    state = ProjectState(hang_muc=[WorkItem(id='a', ten='Làm X', phu_trach=['Hoàng Thu Hà'], han='2026-12-05', nguon=['msg:e'])])
    delta = StateDelta.model_validate({'withdraw': [{'id': 'a', 'source': 'm1'}]})
    review: list = []
    service._withdraw(state, delta, {'m1': 'msg:e'}, {'e'}, {}, review)
    assert state.hang_muc == [] and review[0]['id'] == 'a' and review[0]['ly_do']
    # Its owners, due date and sources are kept, so adding it back restores it.
    assert review[0]['phu_trach'] == ['Hoàng Thu Hà'] and review[0]['han'] == '2026-12-05'
    assert review[0]['tin_lien_quan'] == ['msg:e']


def test_planned_and_unclear_rows_wait_for_a_manager():
    rows = _rows(3)
    state = ProjectState()
    # A planned step without a deadline waits (with a deadline and an owner it is work: see below).
    choices = [{'refs': {'f1': rows[0], 'f2': {**rows[1], 'han': None}, 'f3': rows[2]},
                'answer': {'new': {'OPP_A': ['f1']}, 'planned': {'OPP_B': ['f2']}},
                'decided': {'f1': ('new', 'OPP_A'), 'f2': ('planned', 'OPP_B')}, 'unresolved': {'f3': 'xếp vào hai mục'}}]
    review: list = []
    counts = filerows.apply_choices(state, choices, 'msg1', '2026-11-16', _ctx(), 'u4', review=review, file_name='BD2.xlsx')
    assert [i.ten for i in state.hang_muc] == ['Bước 1 – OPP_A']  # only the deployed row is in the progress
    assert counts['planned'] == 1 and counts['unresolved'] == 1
    assert [r['ten'] for r in review] == ['Bước 3', 'Bước 2 – OPP_B']
    assert 'chưa triển khai' in review[1]['ly_do'] and 'BD2.xlsx' in review[1]['ly_do']
    assert review[1]['tin_lien_quan'] == ['msg:msg1', 'file:f-1', 'table:Theo doi:6#1']


def test_a_planned_row_is_read_from_the_answer():
    refs = {'f1': {}, 'f2': {}}
    decided, problems = filerows.check_answer({'new': {'': ['f1']}, 'planned': {'OPP_X': ['f2']}}, refs, set(), set())
    assert decided == {'f1': ('new', ''), 'f2': ('planned', 'OPP_X')} and problems == {}


def test_the_waiting_list_is_never_cut_and_loses_what_became_open_work():
    from open_webui.tracker.schema import merge_pending

    current = {'cho_xac_nhan': [{'id': f'w{i}', 'ten': f'Bước {i}'} for i in range(120)]}
    merged = {'hang_muc': [{'id': 'x', 'ten': 'Bước 5'}]}
    waiting = merge_pending(current, merged, [{'ten': 'Việc đã đóng'}], [
        {'id': 'n1', 'ten': 'Việc đã đóng'},  # read without a source: closed work, not asked about again
        {'id': 'n2', 'ten': 'Việc đã đóng', 'ly_do': 'Tin nhắn nguồn đã bị xóa'},  # taken out of the progress: waits
    ], promoted={'w7'})
    ids = [w['id'] for w in waiting]
    assert len(ids) == 118 + 1 and 'w5' not in ids and 'w7' not in ids and 'n2' in ids and 'n1' not in ids


def test_a_message_that_assigns_a_waiting_item_puts_it_in_the_progress():
    from open_webui.tracker.schema import PendingItem

    state = ProjectState(cho_xac_nhan=[PendingItem(id='w1', ten='Lập HSMT – OPP_B', tin_lien_quan=['msg:f', 'file:x'],
                                                   ly_do='Bước dự kiến')])
    delta = StateDelta.model_validate({'tasks': [{'id': 'w1', 'due': '2026-12-20', 'owner': {'type': 'named', 'names': ['Hà']},
                                                  'source': ['m1']}]})
    promoted = service._promote_waiting(state, delta)
    assert promoted == {'w1'} and state.cho_xac_nhan == []
    assert state.hang_muc[0].id == 'w1' and state.hang_muc[0].nguon == ['msg:f', 'file:x']
    state, _ = apply_delta(state, delta, {'m1': 'msg:a'}, '2026-12-01')
    assert state.hang_muc[0].han == '2026-12-20'


def test_every_message_gets_an_outcome(monkeypatch):
    import asyncio

    from open_webui.tracker import llm

    asked = []

    async def again(messages, **kwargs):
        asked.append(messages[-1]['content'])
        return StateDelta.model_validate({'tasks': [{'title': 'Move data SharePoint về server', 'source': ['m2']}],
                                          'no_task': {'m3': 'nhờ trợ lý lọc việc'}})

    monkeypatch.setattr(llm, 'generate_state_update', again)
    delta = StateDelta.model_validate({'tasks': [{'title': 'Báo cáo tuần', 'source': ['m1']}]})
    counts: dict = {}
    answers: list = []
    chat = [{'role': 'system', 'content': 's'}, {'role': 'user', 'content': 'u'}]
    still = asyncio.run(service._cover_messages(
        chat, delta, ['m1', 'm2', 'm3', 'm4'], {'m2': 'Cập nhật các việc maintain về move data', 'm4': 'ok anh'},
        ['m1', 'm2', 'm3', 'm4'], [], counts, answers))
    assert 'm2: «Cập nhật các việc maintain về move data»' in asked[0] and 'm1:' not in asked[0]
    assert [n.ten for n in delta.hang_muc_moi] == ['Báo cáo tuần', 'Move data SharePoint về server']
    assert still == ['m4'] and counts == {'tin_hoi_lai': 3, 'tin_chua_ro': 1} and answers[0]['hoi_lai_tin'] == ['m2', 'm3', 'm4']


def test_a_message_is_never_about_an_item_made_after_it():
    from open_webui.tracker.prompts import PromptMessage

    early = PromptMessage(id='a', created_at=100, user_name='Giang', content='Cập nhật move data sharepoint')
    late = PromptMessage(id='b', created_at=200, user_name='Giang', content='Báo cáo tuần', files=['bc.xlsx'])
    state = ProjectState(hang_muc=[
        WorkItem(id='plan', ten='Xử lý yêu cầu Teams và SharePoint', nguon=['msg:b', 'file:x', 'table:KH:1#1']),
        WorkItem(id='old', ten='Việc cũ', nguon=['msg:z']),
    ])
    delta = StateDelta.model_validate({'tasks': [
        {'id': 'plan', 'status': 'doing', 'source': ['m1']},  # m1 was sent before the plan was made: dropped
        {'id': 'plan', 'progress': 10, 'source': ['m2']},
        {'id': 'old', 'status': 'done', 'source': ['m1']},  # made in an earlier batch: kept
    ]})
    counts: dict = {}
    service._changes_before_their_items(delta, state, {'m1': 'msg:a', 'm2': 'msg:b'}, [early, late], counts)
    assert [(c.id, c.nguon) for c in delta.cap_nhat] == [('plan', ['m2']), ('old', ['m1'])]
    assert counts == {'cap_nhat_truoc_khi_co_viec': 1}


def test_items_show_where_they_come_from():
    import datetime as dt

    from open_webui.tracker.prompts import PromptMessage, build_update_messages

    early = PromptMessage(id='a', created_at=1_700_000_000_000_000_000, user_name='Giang', content='move data')
    late = PromptMessage(id='b', created_at=1_700_000_100_000_000_000, user_name='Giang', content='Báo cáo tuần')
    state = ProjectState(hang_muc=[
        WorkItem(id='plan', ten='Xử lý yêu cầu Teams', nguon=['msg:b', 'file:x'], tao_luc='2026-11-27'),
        WorkItem(id='old', ten='Việc cũ', nguon=['msg:z'], tao_luc='2026-11-20'),
    ])
    chat, _ = build_update_messages('c', state, [early, late], dt.UTC, 500, late.created_at)
    text = chat[1]['content']
    assert '#plan' in text and 'từ m2 (tệp đính kèm)' in text and 'tạo 2026-11-20' in text
    state.hang_muc[0].tao_luc = '2023-11-01'  # made before: its older sources are gone
    text = build_update_messages('c', state, [early, late], dt.UTC, 500, late.created_at)[0][1]['content']
    assert '#plan' in text and 'từ m2 (tệp đính kèm)' not in text


def test_a_closed_item_made_from_a_message_of_the_batch_says_so():
    # pentest M2 (the message of the closed "Trao đổi với KH") was read as that work done again.
    import datetime as dt

    from open_webui.tracker.prompts import PromptMessage, build_update_messages

    first = PromptMessage(id='a', created_at=1_700_000_000_000_000_000, user_name='Nghĩa', content='Gia hạn gói')
    talk = PromptMessage(id='b', created_at=1_700_000_100_000_000_000, user_name='Thành', content='hẹn KH chiều 18/11')
    closed = [{'id': 'c1', 'ten': 'Trao đổi với KH', 'nguon': ['msg:b'], 'archived_at': talk.created_at},
              {'id': 'c2', 'ten': 'Việc cũ', 'nguon': ['msg:z'], 'archived_at': talk.created_at}]
    chat, _ = build_update_messages('c', ProjectState(), [first, talk], dt.UTC, 500, talk.created_at, closed=closed)
    lines = {l.split(' | ')[0]: l for l in chat[1]['content'].splitlines() if l.startswith('- #c')}
    assert lines['- #c1'].endswith('| từ m2') and 'từ m' not in lines['- #c2']


def test_a_channel_read_again_says_its_list_of_open_work_starts_empty():
    # cat-lạng-sơn read again: beside its closed items and no open one, the model took every message as recorded and the
    # work at 80% was lost.
    import datetime as dt

    from open_webui.tracker.prompts import PromptMessage, build_update_messages

    message = PromptMessage(id='a', created_at=1_700_000_000_000_000_000, user_name='Nghĩa', content='Hoàn thiện báo cáo, 80%')
    closed = [{'id': 'c1', 'ten': 'Gửi dự thảo', 'nguon': ['msg:a'], 'archived_at': message.created_at}]

    def asked(state, **kwargs):
        return build_update_messages('c', state, [message], dt.UTC, 500, message.created_at, closed=closed, **kwargs)[0][1]['content']

    empty, some = ProjectState(), ProjectState(hang_muc=[WorkItem(id='e1', ten='Bước 1')])
    assert 'ĐỌC LẠI TỪ ĐẦU' not in asked(empty) and 'hiện CHƯA CÓ việc nào đang mở' in asked(empty, rebuilding=True)
    again = asked(some, rebuilding=True)
    assert 'ĐỌC LẠI TỪ ĐẦU' in again and 'CHƯA CÓ việc nào' not in again and '#c1' in again


@pytest.mark.asyncio
async def test_closed_items_of_the_messages_read_again_are_all_shown(monkeypatch):
    async def no_scores(*args):
        return None

    monkeypatch.setattr(service.relevance, 'item_scores', no_scores)
    archive = {f'c{i}': {'id': f'c{i}', 'ten': f'Tên {i}', 'nguon': ['msg:a' if i < 8 else 'msg:z']} for i in range(12)}
    assert await service._closed_for_prompt(archive, ['khác hẳn']) == []
    shown = await service._closed_for_prompt(archive, ['khác hẳn'], frozenset({'a'}))
    assert [e['id'] for e in shown] == [f'c{i}' for i in range(8)]


def test_the_message_sent_with_a_file_wins_over_the_file():
    row = {**_rows(1)[0], 'han': '2026-11-19'}
    item = WorkItem(id='e1', ten='Bước 1', han='2026-11-20', nguon=['msg:old'])
    state = ProjectState(hang_muc=[item])
    said = 'Đọc file kế hoạch. Cập nhật deadline cho Bước 1 là 20/11, nhân sự Vũ Việt Tiến\nKH.csv'
    answer = {'existing': {'f1': 'e1'},
              'message_values': {'f1': {'han': '2026-11-20', 'han_goc': '20/11', 'phu_trach': ['Vũ Việt Tiến']}}}
    counts = filerows.apply_choices(state, [{'refs': {'f1': row}, 'answer': answer}], 'm', '2026-11-19', _ctx(), 'u3',
                                    said=said)
    assert item.han == '2026-11-20' and item.phu_trach == ['Vũ Việt Tiến'] and counts['message_values'] == 2
    # A value the message does not write is not taken: the file's row stands.
    answer = {'existing': {'f1': 'e1'},
              'message_values': {'f1': {'han': '2026-11-25', 'han_goc': '25/11', 'phu_trach': ['Hoàng Thu Hà']}}}
    counts = filerows.apply_choices(state, [{'refs': {'f1': row}, 'answer': answer}], 'm2', '2026-11-20', _ctx(), 'u3',
                                    said='Gửi kế hoạch mới\nKH.csv')
    assert item.han == '2026-11-19' and counts['message_values_rejected'] == 2


@pytest.mark.skipif(TRACKER_RECONCILE, reason='old pipeline only (reconcile mode: one call sees every item, sizes for 256k)')
def test_a_new_row_that_is_work_told_in_chat_is_asked_about(monkeypatch):
    import asyncio

    from open_webui.tracker import relevance

    rows = service._file_candidates([{'file_id': 'f-1', 'name': 'KH.csv', 'items': [
        {'ten': 'Kiểm tra kết quả xử lý sự cố cho khách CG10115', 'trich_dan': 'KH-03-04 | kiểm tra nhanh qua điện thoại',
         'dong': 10, 'khoa': 'table:CSV:KH-03-04#1', 'xac_minh': True, 'han': '2026-12-25'},
        {'ten': 'Thiết kế quick survey cho Pentest', 'trich_dan': 'KH-06-01', 'dong': 17, 'khoa': 'table:CSV:KH-06-01#1',
         'xac_minh': True}]}], [], 0, frozenset())
    items = [
        WorkItem(id='c1', ten='Khảo sát nhanh lại sau khi xử lý sự cố qua điện thoại (CG10115)', nguon=['msg:a']),
        # Read from a file earlier: the row prompt already compared it, never asked again here.
        WorkItem(id='t1', ten='Thiết kế quick survey', nguon=['msg:b', 'file:f-0', 'table:CSV:KH-06-01#1']),
    ]
    asked = []

    async def fake_ask(prompt, max_tokens):
        asked.append(prompt)
        if 'CHÍNH LÀ việc đang có không' in prompt:
            assert 'Khảo sát nhanh lại' in prompt and 'Thiết kế quick survey' not in prompt.split('Việc đang có')[1]
            return {'chinh_la': 'CG10115' in prompt.split('Dòng trong tệp')[1].split('\n')[0], 'ly_do': '...'}
        return {'new': {'': ['f1', 'f2']}}

    async def no_neighbours(items, part):
        return list(range(len(items)))

    async def no_embeddings(texts, queries):
        return None

    monkeypatch.setattr(filerows, '_ask', fake_ask)
    monkeypatch.setattr(filerows, '_neighbours', no_neighbours)
    monkeypatch.setattr(relevance, '_matrix', no_embeddings)
    choices = asyncio.run(filerows.choose_rows('c', 'KH.csv', {'type': 'task_list'}, rows, items, 's', 'm'))
    assert choices[0]['decided'] == {'f1': ('existing', 'c1'), 'f2': ('new', '')}
    assert choices[0]['verify'] and all(v['viec'] == 'c1' for v in choices[0]['verify'])


def test_a_later_message_of_the_batch_changes_a_task_written_above():
    # cat-lạng-sơn: m1 gives the tasks, m2 reports one done and moves another; in one batch the model writes the
    # change with the key of the new task (never a position: "1", "4" were lost).
    delta = StateDelta.model_validate({'tasks': [
        {'key': 'n1', 'title': 'Gửi bản dự thảo Báo cáo NCKT', 'due': '2026-11-23', 'status': 'doing', 'source': ['m1'],
         'owner': {'type': 'named', 'names': ['Tiến Vũ']}},
        {'key': 'n2', 'title': 'Phối hợp PA05 rà soát Báo cáo NCKT', 'due': '2026-11-25', 'source': ['m1']},
        {'id': 'n1', 'status': 'done', 'due': '2026-11-25', 'result': 'Đã gửi dự thảo', 'source': ['m2']},
        {'id': 'n2', 'due': '2026-12-20', 'source': ['m2']},
        {'id': 'a1b2c3d4', 'progress': 80, 'source': ['m6']},
    ]})
    first, second = delta.hang_muc_moi
    assert (first.trang_thai, first.han, first.nguon, first.ket_qua) == ('hoan_thanh', '2026-11-25', ['m1', 'm2'], 'Đã gửi dự thảo')
    assert first.giao_cho.ten == ['Tiến Vũ']
    assert (second.han, second.nguon) == ('2026-12-20', ['m1', 'm2'])
    assert [c.id for c in delta.cap_nhat] == ['a1b2c3d4']


def test_a_message_that_says_the_blocker_is_gone_clears_it():
    # cat-thái-nguyên: m1 waits for the province's council, m2 says the budget was approved.
    item = WorkItem(id='a1b2c3d4', ten='Hoàn thiện BC Đề xuất chủ trương', vuong_mac='Đợi hội đồng thẩm định của tỉnh')
    delta = StateDelta.model_validate({'tasks': [{'id': 'a1b2c3d4', 'blocker_cleared': True, 'source': ['m2']}]})
    assert delta.cap_nhat[0].go_vuong_mac is True
    state, _ = apply_delta(ProjectState(hang_muc=[item]), delta, {'m2': 'msg:b'}, '2026-11-19')
    assert state.hang_muc[0].vuong_mac is None
    # The same in one batch: the work given in m1 is written without the blocker m2 says is gone.
    delta = StateDelta.model_validate({'tasks': [
        {'key': 'n1', 'title': 'Hoàn thiện BC Đề xuất chủ trương', 'blocker': 'Đợi hội đồng thẩm định', 'source': ['m1']},
        {'id': 'n1', 'blocker_cleared': True, 'source': ['m2']},
    ]})
    assert delta.hang_muc_moi[0].vuong_mac is None and delta.hang_muc_moi[0].nguon == ['m1', 'm2']


@pytest.mark.skipif(TRACKER_RECONCILE, reason='old pipeline only (reconcile mode: one call sees every item, sizes for 256k)')
def test_messages_are_grouped_by_their_length_not_their_day():
    from open_webui.tracker.prompts import PromptMessage

    day = 86_400 * 10**9
    # Short messages of different days share one call (each is shown with its own time).
    short = [PromptMessage(id=f's{i}', created_at=i * day, user_name='A', content='xong việc') for i in range(17)]
    assert [len(g) for g in service._prompt_groups(short)] == [17]
    # 40 short ones: 30 a call. Long reports (6000 characters: weight 4) go fewer per call.
    many = [PromptMessage(id=f'm{i}', created_at=i, user_name='A', content='x') for i in range(40)]
    assert [len(g) for g in service._prompt_groups(many)] == [30, 10]
    long = [PromptMessage(id=f'l{i}', created_at=i, user_name='A', content='y' * 5920) for i in range(9)]
    assert [len(g) for g in service._prompt_groups(long)] == [6, 3]  # 36k characters a call


def test_work_done_again_keeps_the_time_of_its_deadline():
    # test-k9-meo M14: the cancelled meeting prep is done again, due 15/12/2026, 09:00.
    delta = StateDelta.model_validate({'tasks': [{'id': 'old1', 'relation': 'repeat', 'title': 'Chuẩn bị tài liệu họp',
                                                  'due': '2026-12-15', 'due_time': '09:00', 'source': ['m1']}]})
    service._closed_as_relations(delta, {'old1'})
    assert (delta.hang_muc_moi[0].han, delta.hang_muc_moi[0].han_gio) == ('2026-12-15', '09:00')


def test_cancelling_work_already_closed_does_nothing():
    delta = StateDelta.model_validate({'tasks': [{'id': 'old1', 'status': 'cancelled', 'source': ['m1']}]})
    service._closed_as_relations(delta, {'old1'})
    assert delta.cap_nhat == [] and delta.hang_muc_moi == []


def test_closed_work_reopened_without_a_name_keeps_the_closed_name():
    # test-k9-meo M12: the reopened work was named "việc đã đóng".
    archive = {'old1': {'id': 'old1', 'ten': 'Chuẩn bị tài liệu họp tổng kết', 'archive_kind': 'huy', 'archived_at': 100}}
    delta = StateDelta.model_validate({'tasks': [{'id': 'old1', 'relation': 'reopen', 'status': 'todo', 'source': ['m1']}]})
    service._closed_as_relations(delta, archive)
    assert delta.hang_muc_moi[0].ten == 'Chuẩn bị tài liệu họp tổng kết'


def test_cancelling_closed_work_that_was_reopened_cancels_the_open_one():
    # test-k9-meo M13: the cancelling was written on the closed item; the reopened one with its name stays open.
    archive = {'old1': {'id': 'old1', 'ten': 'Chuẩn bị tài liệu họp tổng kết', 'archive_kind': 'huy', 'archived_at': 100}}
    open_items = [WorkItem(id='v5', ten='Chuẩn bị tài liệu họp tổng kết'), WorkItem(id='v6', ten='Khác')]
    delta = StateDelta.model_validate({'tasks': [
        {'id': 'old1', 'status': 'cancelled', 'cancel_reason': 'Khách hoãn họp', 'source': ['m1']}]})
    service._closed_as_relations(delta, archive, open_items)
    assert [(c.id, c.trang_thai, c.ly_do_huy) for c in delta.cap_nhat] == [('v5', 'cancelled', 'Khách hoãn họp')]
    assert delta.hang_muc_moi == []
    other = StateDelta.model_validate({'tasks': [{'id': 'old1', 'status': 'cancelled', 'source': ['m1']}]})
    service._closed_as_relations(other, archive, [WorkItem(id='v6', ten='Khác')])
    assert other.cap_nhat == []


def test_a_deadline_given_a_wrong_year_falls_near_the_message():
    from open_webui.tracker.schema import due_date

    # An image of a table dated "16/11" (no year) read by the model as 2025, sent in December 2026.
    assert due_date('2025-11-16', '2026-12-01') == '2026-11-16'
    assert due_date('2025-01-10', '2026-12-01') == '2027-01-10'
    # A date of the same year, even long past, and a near future year are kept as written.
    assert due_date('2026-03-15', '2026-12-01') == '2026-03-15'
    assert due_date('2027-01-15', '2026-12-01') == '2027-01-15'
    assert due_date('2025-12-20', '2026-01-05') == '2025-12-20'


def test_a_file_date_without_a_year_takes_the_year_nearest_the_reading_day():
    from open_webui.tracker import extract

    extract._READ_DAY.set('2026-12-01')
    folded = ' ' + ' '.join(['16', '11', 'in', 'ban', 'cung']) + ' '
    assert extract._checked_date('2025-11-16', '16/11', folded) == ('2026-11-16', False)
    assert extract._checked_date('2025-11-16', '16/11/2025', ' 16 11 2025 ') == ('2025-11-16', False)
    # cahn_ttanm: "D+269" (days from the plan's start) gives no day or month: the model's year stays.
    assert extract._checked_date('2027-07-19', 'D+269', ' d 269 ') == ('2027-07-19', False)


def test_a_row_of_other_people_never_takes_over_work_written_from_messages():
    # hcm-bd4-prj-bca-26: a row of the presale file (owner Quốc Trung) matched to the work Cao Thị Tuyết reported in her
    # to-do list, and the item changed owner and deadline. Work from messages keeps its owners; the row waits.
    rows = _rows(1)
    row = {**rows[0], 'phu_trach': ['Vũ Việt Tiến'], 'han': '2026-12-20'}
    item = WorkItem(id='e1', ten='Bước 1', phu_trach=['Vũ Tuấn Long'], phu_trach_links={'Vũ Tuấn Long': 'u4'},
                    han='2026-12-06', nguon=['msg:todo'])
    state, review = ProjectState(hang_muc=[item]), []
    counts = filerows.apply_choices(state, [{'refs': {'f1': row}, 'answer': {'existing': {'f1': 'e1'}}}], 'msg2',
                                    '2026-11-30', _ctx(), 'u3', review=review, file_name='Presale.xlsx')
    assert item.phu_trach == ['Vũ Tuấn Long'] and item.han == '2026-12-06' and item.nguon == ['msg:todo']
    assert counts['existing'] == 0 and counts['unresolved'] == 1
    assert review[0]['ten'] == 'Bước 1' and 'Presale.xlsx' in review[0]['ly_do'] and 'Vũ Tuấn Long' in review[0]['ly_do']
    # A row naming the same person among others still updates it; the owners stay those of the messages.
    same = {**rows[0], 'phu_trach': ['Vũ Tuấn Long', 'Vũ Việt Tiến'], 'han': '2026-12-08'}
    filerows.apply_choices(state, [{'refs': {'f1': same}, 'answer': {'existing': {'f1': 'e1'}}}], 'msg3', '2026-12-01',
                           _ctx(), 'u3')
    assert item.han == '2026-12-08' and item.phu_trach == ['Vũ Tuấn Long']


def test_a_planned_step_with_a_deadline_and_an_owner_is_work():
    rows = _rows(2)
    state, review = ProjectState(), []
    choices = [{'refs': {'f1': rows[0], 'f2': {**rows[1], 'han': None}}, 'answer': {},
                'decided': {'f1': ('planned', 'OPP_B'), 'f2': ('planned', 'OPP_B')}, 'unresolved': {}}]
    counts = filerows.apply_choices(state, choices, 'msg1', '2026-11-16', _ctx(), 'u4', review=review, file_name='T.xlsx')
    assert [i.ten for i in state.hang_muc] == ['Bước 1 – OPP_B'] and state.hang_muc[0].phu_trach == ['Vũ Tuấn Long']
    assert counts['new'] == 1 and counts['planned'] == 1 and [r['ten'] for r in review] == ['Bước 2 – OPP_B']


def test_the_second_look_at_a_matched_row_shows_where_the_item_came_from():
    item = WorkItem(id='e1', ten='CAT X - TTANM: tư vấn lập HSYC', phu_trach=['Vũ Tuấn Long'], tao_luc='2026-11-30',
                    chi_tiet=['Phối hợp: PA05'], nguon=['msg:todo'])
    line = filerows._item_detail_line(item)
    assert 'ghi từ tin nhắn ngày 2026-11-30' in line and 'Phối hợp: PA05' in line
    assert 'ghi từ mục 5 của bảng "S"' in filerows._item_detail_line(item.model_copy(update={'nguon': ['table:S:5#1']}))


def test_a_newer_version_of_the_table_renames_its_item_and_a_daily_report_does_not():
    # khcv: the monthly item matched to the first of its two new step rows kept the monthly name covering both steps,
    # and the look for twins merged the second step back into it.
    item = WorkItem(id='e1', ten='Hỗ trợ KH đăng ký và triển khai license thay thế, xử lý license RAR-EP – PC06',
                    chi_tiet=['Phương án gia hạn/thay thế license'], nguon=['file:old', 'table:KHCV_12:10#1'])
    row = {'ten': 'Làm việc với Tech về license RAR-EP – PC06', 'chi_tiet': ['Tư vấn license RAR-EP'],
           'key': 'table:KHCV_12:19#1', 'file_id': 'new'}
    filerows._update_from_row(item, row, 'msg2', '2026-12-03')
    assert item.ten == row['ten'] and item.chi_tiet[0] == 'Tư vấn license RAR-EP'
    report = {'ten': 'Tiếp tục làm việc với Tech', 'chi_tiet': ['Đã họp'], 'key': 'table:02.12:7#1', 'file_id': 'bc'}
    filerows._update_from_row(item, report, 'msg3', '2026-12-03')
    assert item.ten == row['ten'] and item.chi_tiet[-1] == 'Đã họp'


def test_the_object_label_of_an_item_stays_when_a_newer_version_of_its_table_renames_it():
    # bd3_provincial: four provinces' masterplans, the province only in the file name; a newer version of Lạng Sơn's
    # plan renamed "Lập Báo cáo khảo sát – Lạng Sơn" to the row's name and the four provinces' steps read the same.
    row = {'ten': 'Lập Báo cáo khảo sát', 'chi_tiet': [], 'key': 'table:Master plan 2609:10#1', 'file_id': 'f1'}
    item = filerows._item_from_row(row, 'Lạng Sơn', 'msg1', '2026-11-16', None, None)
    assert (item.ten, item.nhan) == ('Lập Báo cáo khảo sát – Lạng Sơn', 'Lạng Sơn')
    newer = {**row, 'ten': 'Lập báo cáo khảo sát (bổ sung)', 'key': 'table:Master plan 2609:11#1', 'file_id': 'f2'}
    filerows._update_from_row(item, newer, 'msg2', '2026-12-03')
    assert item.ten == 'Lập báo cáo khảo sát (bổ sung) – Lạng Sơn'


def test_an_item_said_dropped_that_is_one_of_the_new_rows_keeps_going(monkeypatch):
    asked = []

    async def fake(prompt, max_tokens):
        asked.append(prompt)
        return {'o1': 'r1'}

    monkeypatch.setattr(filerows, '_ask', fake)
    item = WorkItem(id='a', ten='Thu thập log 150-300 server tại CA Ninh Bình')

    def run(kind):
        result = {'refs': {'f1': {'ten': 'Thu thập log 150-300 server CA Ninh Bình', 'key': 'k'}}, 'decided': {'f1': kind}, 'dropped': ['a']}
        asyncio.run(filerows._dropped_or_new([result], {'a': item}, 'KH.xlsx', 'c', 's', 'm'))
        return result

    result = run(('new', ''))
    assert result['decided'] == {'f1': ('existing', 'a')} and result['dropped'] == []
    assert run(('skip', ''))['dropped'] == ['a'] and len(asked) == 1


def test_a_message_may_change_work_made_on_an_earlier_day_whose_first_sources_are_gone():
    from types import SimpleNamespace

    day = 86400 * 10**9
    group = [SimpleNamespace(id='a', created_at=20000 * day), SimpleNamespace(id='b', created_at=20002 * day)]

    def kept(made):
        delta = StateDelta.model_validate({'tasks': [{'id': 'i', 'status': 'done', 'source': ['m1']}]})
        state = ProjectState(hang_muc=[WorkItem(id='i', ten='x', nguon=['msg:b'], tao_luc=made)])
        service._changes_before_their_items(delta, state, {'m1': 'msg:a', 'm2': 'msg:b'}, group, {})
        return len(delta.cap_nhat)

    assert (kept('2024-10-01'), kept('2024-10-06')) == (1, 0)  # sent on 2024-10-04
