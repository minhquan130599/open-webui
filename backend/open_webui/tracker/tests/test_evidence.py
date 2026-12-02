"""Regression cases for the evidence pipeline. All semantic answers are explicit model fixtures, not heuristics."""

import copy
import json
from types import SimpleNamespace

import pytest

from open_webui.tracker import evidence as ep
from open_webui.tracker import evidence_sources as src
from open_webui.tracker.schema import ProjectState, WorkItem, merge_pending

PEOPLE = [
    SimpleNamespace(id='reporter', name='Hoàng', email='hoang@example.test'),
    SimpleNamespace(id='performer', name='Thiết', email='thiet.nguyen@example.test'),
]
DAY = '2026-12-02'


@pytest.fixture(autouse=True)
def isolate_structural_contracts(monkeypatch):
    # Most fixtures test the deterministic contract boundary with explicit semantic answers. A dedicated test
    # below enables the complete two-stage semantic workflow, which worker tests also run by default.
    monkeypatch.setattr(ep, 'SEMANTIC_REVIEW', False)


def sources(text='Thiết kiểm tra phòng; đã hoàn thành'):
    return {'m1': {'data': {'text': text, 'sender_id': 'reporter'}, 'refs': ['msg:message-1']}}


def operation(ref='O1', action='create', **kwargs):
    if kwargs.get('owners'):
        owners = kwargs['owners']
        owners.setdefault('account_names', {p.id: p.name for p in PEOPLE if p.id in owners.get('user_ids', [])})
    return {
        'ref': ref,
        'action': action,
        'changes': {'ten': 'Kiểm tra phòng', 'trang_thai': 'dang_lam'},
        'evidence': [{'source': 'm1', 'quote': 'Thiết'}],
        'reason': 'Tin giao cho Thiết',
        **kwargs,
    }


def plan(*ops, kind=None):
    return ep.Plan.model_validate(
        {
            'operations': list(ops),
            'outcomes': [
                {
                    'source': 'm1',
                    'kind': kind or ('operations' if ops else 'no_change'),
                    'operation_refs': [o['ref'] for o in ops],
                    'reason': 'Đã đối chiếu nguồn',
                }
            ],
        }
    )


def assert_valid(p, state=None, evidence=None, archive=None):
    errors = ep.validate_plan(p, evidence or sources(), state or ProjectState(), PEOPLE, archive or [])
    assert errors == []


def test_create_and_update_in_same_batch_use_declared_alias():
    p = plan(
        operation(ref='NEW_A', owners={'user_ids': ['performer']}),
        operation(
            ref='DONE_A',
            action='update',
            target='NEW_A',
            changes={'trang_thai': 'hoan_thanh', 'tien_do': 100, 'han': '2026-12-20'},
        ),
    )
    original = ProjectState()
    assert_valid(p)
    result = ep.apply_plan(original, p, sources(), PEOPLE, [], DAY)
    assert original.hang_muc == []
    assert len(result.state.hang_muc) == 1
    item = result.state.hang_muc[0]
    assert item.id != 'NEW_A' and item.han == '2026-12-20'
    assert item.trang_thai == 'hoan_thanh' and item.tien_do == 100
    assert item.phu_trach_ids == ['performer'] and item.phu_trach == ['Thiết']
    assert result.receipts[1]['targets'] == [item.id]
    assert result.receipts[1]['changes'][0]['before']['trang_thai'] != 'hoan_thanh'


def test_same_titles_do_not_establish_identity():
    p = plan(operation(ref='a'), operation(ref='b'))
    assert_valid(p)
    result = ep.apply_plan(ProjectState(), p, sources(), PEOPLE, [], DAY)
    assert len(result.state.hang_muc) == 2
    assert result.state.hang_muc[0].id != result.state.hang_muc[1].id


def test_create_requires_explicit_model_status():
    p = plan(operation(changes={'ten': 'Việc chưa rõ trạng thái'}))
    assert ep.validate_plan(p, sources(), ProjectState(), PEOPLE, [])


def test_owner_id_and_asserted_name_must_agree_and_unknown_name_is_preserved():
    p = plan(operation(owners={'user_ids': ['reporter'], 'account_names': {'reporter': 'Thiết'}}))
    assert ep.validate_plan(p, sources(), ProjectState(), PEOPLE, [])
    p = plan(operation(owners={'unresolved': ['Thiết']}))
    assert_valid(p)
    item = ep.apply_plan(ProjectState(), p, sources(), PEOPLE, [], DAY).state.hang_muc[0]
    assert item.phu_trach == ['Thiết'] and item.phu_trach_ids == [] and item.ben_ngoai == []


def test_context_changes_preserve_unrelated_fields_and_record_before_after():
    from open_webui.tracker.schema import Decision, Risk

    state = ProjectState(
        quyet_dinh=[Decision(noi_dung='Giữ quyết định cũ', nguon=['msg:old'])], rui_ro=[Risk(noi_dung='Rủi ro cũ')]
    )
    p = ep.Plan(
        context_changes=[
            ep.ContextChange(
                ref='context',
                field='quyet_dinh',
                value=[{'noi_dung': 'Giữ quyết định cũ', 'nguon': ['msg:old']}, {'noi_dung': 'Quyết định mới'}],
                evidence=[ep.Evidence(source='m1', quote='Thiết')],
                reason='Ghi quyết định từ nguồn',
            )
        ],
        outcomes=[ep.Outcome(source='m1', kind='operations', operation_refs=['context'], reason='Ghi nhận')],
    )
    assert_valid(p, state)
    result = ep.apply_plan(state, p, sources(), PEOPLE, [], DAY)
    assert len(result.state.quyet_dinh) == 2 and len(state.quyet_dinh) == 1
    assert result.state.rui_ro == state.rui_ro
    assert result.state.quyet_dinh[1].nguon == ['msg:message-1']
    assert result.receipts[0]['action'] == 'context_replace' and len(result.receipts[0]['before']) == 1
    p.context_changes[0].value = [{'noi_dung': 'Bịa nguồn', 'nguon': ['msg:missing']}]
    assert ep.validate_plan(p, sources(), state, PEOPLE, [])


def test_context_changes_cannot_coerce_bad_risk_level_or_date():
    for field, value in [
        ('rui_ro', [{'noi_dung': 'Risk', 'muc_do': 'whatever'}]),
        ('quyet_dinh', [{'noi_dung': 'Decision', 'ngay': 'next week'}]),
    ]:
        p = ep.Plan(
            context_changes=[
                ep.ContextChange(
                    ref='context',
                    field=field,
                    value=value,
                    evidence=[ep.Evidence(source='m1', quote='Thiết')],
                    reason='Test',
                )
            ],
            outcomes=[ep.Outcome(source='m1', kind='operations', operation_refs=['context'], reason='Test')],
        )
        assert ep.validate_plan(p, sources(), ProjectState(), PEOPLE, [])


def test_scope_observes_tasks_created_earlier_in_same_plan():
    p = plan(
        operation(ref='new'),
        operation(ref='bulk', action='update', scope={'all_tasks': True}, changes={'han': '2026-12-15'}),
    )
    assert_valid(p)
    result = ep.apply_plan(ProjectState(), p, sources(), PEOPLE, [], DAY)
    assert result.state.hang_muc[0].han == '2026-12-15'


def test_two_updates_promote_waiting_item_once_and_preserve_both_changes():
    from open_webui.tracker.schema import PendingItem

    state = ProjectState(cho_xac_nhan=[PendingItem(id='waiting', ten='Việc', ly_do='Chưa rõ')])
    p = plan(
        operation(action='update', target='waiting', changes={'han': '2026-12-15'}),
        operation(ref='later', action='update', target='waiting', changes={'vuong_mac': 'Chờ khách hàng'}),
    )
    assert_valid(p, state)
    result = ep.apply_plan(state, p, sources(), PEOPLE, [], DAY)
    assert len(result.state.hang_muc) == 1 and result.state.cho_xac_nhan == []
    assert result.state.hang_muc[0].han == '2026-12-15'
    assert result.state.hang_muc[0].vuong_mac == 'Chờ khách hàng'


def test_reopen_preserves_identity_while_repeat_gets_a_new_id():
    archived = [WorkItem(id='closed', ten='Việc', trang_thai='hoan_thanh', tien_do=100).model_dump()]
    for action in ('reopen', 'repeat'):
        p = plan(operation(action=action, target='closed', changes={'trang_thai': 'dang_lam', 'tien_do': 20}))
        assert_valid(p, archive=archived)
        result = ep.apply_plan(ProjectState(), p, sources(), PEOPLE, archived, DAY)
        assert (result.state.hang_muc[0].id == 'closed') == (action == 'reopen')
        assert result.reopened == ({'closed'} if action == 'reopen' else set())


def test_same_display_name_cannot_drop_explicit_owner_ids():
    from open_webui.tracker.people import link_owners

    people = [
        SimpleNamespace(id='a', name='Same', email='a@test'),
        SimpleNamespace(id='b', name='Same', email='b@test'),
    ]
    p = plan(operation(owners={'user_ids': ['a', 'b'], 'account_names': {'a': 'Same', 'b': 'Same'}}))
    assert ep.validate_plan(p, sources(), ProjectState(), people, []) == []
    result = ep.apply_plan(ProjectState(evidence_pipeline_version=ep.PIPELINE_VERSION), p, sources(), people, [], DAY)
    assert result.state.hang_muc[0].phu_trach_ids == ['a', 'b']
    assert not link_owners(result.state, people)
    assert result.state.hang_muc[0].phu_trach_ids == ['a', 'b']


def test_uncertain_file_row_is_pending_and_not_cacheable():
    evidence = {
        'file': {'data': {'rows': [{'row': 3, 'cells': [{'cell': 'A3', 'value': 'Unclear'}]}]}, 'refs': ['file:f']}
    }
    p = ep.Plan(
        outcomes=[ep.Outcome(source='file', kind='reference', reason='Read')],
        row_outcomes=[ep.RowOutcome(source='file', row=3, kind='needs_confirmation', reason='Unclear owner')],
    )
    assert_valid(p, evidence=evidence)
    result = ep.apply_plan(ProjectState(), p, evidence, PEOPLE, [], DAY)
    assert len(result.pending) == 1 and 'row:3' in result.pending[0]['nguon']
    assert not ep._cache_result(result.state, result, 'key', DAY, 'timestamp')


@pytest.mark.asyncio
async def test_semantic_review_sees_complete_sources_and_only_final_plan_is_applied(monkeypatch):
    monkeypatch.setattr(ep, 'SEMANTIC_REVIEW', True)
    calls = []

    async def fake(messages):
        body = json.loads(messages[1]['content'])
        calls.append(body)
        if 'proposed_plan' not in body:
            return plan(operation(owners={'user_ids': ['reporter']})).model_dump_json()
        assert body['sources'] == sources() and body['proposed_plan']['operations'][0]['owners']['user_ids'] == [
            'reporter'
        ]
        return plan(operation(owners={'user_ids': ['performer']})).model_dump_json()

    monkeypatch.setattr(ep, 'generate', fake)
    result = await ep.process(sources(), ProjectState(), PEOPLE, [], DAY, {})
    assert len(calls) == 2
    assert result.state.hang_muc[0].phu_trach_ids == ['performer']
    assert [p['phase'] for p in result.plans] == ['plan', 'semantic_review']


@pytest.mark.asyncio
async def test_earlier_chat_is_applied_before_later_file_revision(monkeypatch):
    calls = []

    async def fake(messages):
        body = json.loads(messages[1]['content'])
        if 'file' in body['sources']:
            marker = body['sources']['file']['data']['rows'][0]['cells'][0]['value']
            calls.append('file:' + marker)
            if marker == 'first':
                return ep.Plan(
                    operations=[ep.Operation(**operation(evidence=[{'source': 'file', 'quote': 'first'}]))],
                    outcomes=[ep.Outcome(source='file', kind='operations', operation_refs=['O1'], reason='Create')],
                    row_outcomes=[
                        ep.RowOutcome(source='file', row=1, kind='operations', operation_refs=['O1'], reason='Create')
                    ],
                ).model_dump_json()
            assert body['tasks'][0]['trang_thai'] == 'hoan_thanh'
            uid = body['tasks'][0]['id']
            return ep.Plan(
                outcomes=[ep.Outcome(source='file', kind='no_change', task_ids=[uid], reason='Matched')],
                row_outcomes=[ep.RowOutcome(source='file', row=1, kind='no_change', task_ids=[uid], reason='Matched')],
            ).model_dump_json()
        calls.append('chat:' + str(len(body['sources'])))
        if len(body['sources']) == 2:
            uid = body['tasks'][0]['id']
            return ep.Plan(
                operations=[
                    ep.Operation(
                        **operation(
                            action='update',
                            target=uid,
                            changes={'trang_thai': 'hoan_thanh', 'tien_do': 100},
                            evidence=[{'source': 'm2', 'quote': 'DONE'}],
                        )
                    )
                ],
                outcomes=[
                    ep.Outcome(source='m1', kind='no_change', reason='File read'),
                    ep.Outcome(source='m2', kind='operations', operation_refs=['O1'], reason='Completed'),
                ],
            ).model_dump_json()
        return ep.Plan(outcomes=[ep.Outcome(source='m1', kind='no_change', reason='File read')]).model_dump_json()

    monkeypatch.setattr(ep, 'generate', fake)
    messages = [message('first'), message('done', text='DONE'), message('second')]
    extractions = {
        name: [
            {
                **src.package(src.workbook_blocks(src.from_grid([{'name': 'S', 'rows': [[name]]}]))),
                'file_id': name,
                'name': 'Plan.xlsx',
            }
        ]
        for name in ('first', 'second')
    }
    result = await ep.process_group('Channel', messages, extractions, ProjectState(), PEOPLE, {}, [], DAY, {})
    assert calls == ['file:first', 'chat:2', 'file:second', 'chat:1']
    assert result.state.hang_muc[0].trang_thai == 'hoan_thanh'


def test_file_scope_uses_full_source_relationships():
    state = ProjectState(hang_muc=[WorkItem(id=str(i), ten=f'Work {i}', nguon=['file:plan']) for i in range(150)])
    p = plan(operation(action='update', scope={'source_refs': ['file:plan']}, changes={'han': '2026-12-15'}))
    assert_valid(p, state)
    result = ep.apply_plan(state, p, sources(), PEOPLE, [], DAY)
    assert len(result.receipts[0]['targets']) == 150
    assert all(item.han == '2026-12-15' for item in result.state.hang_muc)


def test_unknown_id_is_rejected_instead_of_discarded_or_guessed():
    p = plan(operation(action='update', target='1', changes={'han': '2026-12-20'}))
    assert any('target' in e for e in ep.validate_plan(p, sources(), ProjectState(), PEOPLE, []))


def test_forward_alias_and_duplicate_refs_are_invalid():
    p = plan(operation(action='update', target='later'), operation(ref='later'))
    assert ep.validate_plan(p, sources(), ProjectState(), PEOPLE, [])
    p = plan(operation(), operation())
    assert ep.validate_plan(p, sources(), ProjectState(), PEOPLE, [])


def test_alias_final_state_conflict_is_not_silently_accepted():
    p = plan(
        operation(ref='new', changes={'ten': 'Việc', 'trang_thai': 'dang_lam', 'tien_do': 70}),
        operation(ref='done', action='update', target='new', changes={'trang_thai': 'hoan_thanh'}),
    )
    assert any('mâu thuẫn' in e for e in ep.validate_plan(p, sources(), ProjectState(), PEOPLE, []))


@pytest.mark.parametrize(
    'changes',
    [
        {'ten': 'Việc', 'tien_do': '70%'},
        {'ten': 'Việc', 'tien_do': True},
        {'ten': 'Việc', 'tien_do': 101},
        {'ten': 'Việc', 'han': '20/12'},
        {'ten': 'Việc', 'han': '2026-02-31'},
        {'ten': 'Việc', 'han_gio': '25:00'},
        {'ten': 'Việc', 'trang_thai': 'done'},
        {'ten': 'Việc', 'phu_trach': ['Hoàng']},
        {'ten': 'Việc', 'trang_thai': 'hoan_thanh', 'tien_do': 70},
    ],
)
def test_values_are_checked_not_permissively_coerced(changes):
    assert ep.validate_plan(plan(operation(changes=changes)), sources(), ProjectState(), PEOPLE, [])


def test_performer_is_not_replaced_by_sender():
    p = plan(operation(owners={'user_ids': ['performer']}))
    assert_valid(p)
    result = ep.apply_plan(ProjectState(), p, sources(), PEOPLE, [], DAY)
    assert result.state.hang_muc[0].phu_trach_ids == ['performer']
    bad = plan(operation(owners={'user_ids': ['not-provided']}))
    assert ep.validate_plan(bad, sources(), ProjectState(), PEOPLE, [])


def test_explicit_clear_is_distinct_from_omission():
    state = ProjectState(hang_muc=[WorkItem(id='t', ten='Việc', han='2026-12-20', vuong_mac='Chờ')])
    p = plan(operation(action='update', target='t', changes={'han': None, 'vuong_mac': None}))
    assert_valid(p, state)
    item = ep.apply_plan(state, p, sources(), PEOPLE, [], DAY).state.hang_muc[0]
    assert item.han is None and item.vuong_mac is None
    assert state.hang_muc[0].han == '2026-12-20'


def test_bulk_targets_are_applied_and_receipted_individually():
    state = ProjectState(hang_muc=[WorkItem(id=str(i), ten=f'Việc {i}') for i in range(3)])
    p = plan(operation(action='update', targets=['0', '2'], changes={'han': '2026-12-15'}))
    assert_valid(p, state)
    result = ep.apply_plan(state, p, sources(), PEOPLE, [], DAY)
    assert [i.han for i in result.state.hang_muc] == ['2026-12-15', None, '2026-12-15']
    assert len(result.receipts[0]['changes']) == 2


def test_evidence_and_coverage_must_be_real():
    p = plan(operation(evidence=[{'source': 'm1', 'quote': 'Không tồn tại'}]))
    assert ep.validate_plan(p, sources(), ProjectState(), PEOPLE, [])
    p = ep.Plan(operations=[], outcomes=[])
    assert ep.validate_plan(p, sources(), ProjectState(), PEOPLE, [])


def test_waiting_entries_with_equal_titles_are_not_dropped_by_name():
    current = {'cho_xac_nhan': [{'id': 'a', 'ten': 'Báo cáo'}]}
    merged = {'evidence_pipeline_version': 1, 'hang_muc': [{'id': 'b', 'ten': 'Báo cáo'}]}
    pending = merge_pending(current, merged, [], [{'id': 'c', 'ten': 'Báo cáo'}])
    assert [i['id'] for i in pending] == ['a', 'c']


@pytest.mark.asyncio
async def test_invalid_plan_is_repaired_once_and_never_partially_written(monkeypatch):
    calls = []
    bad = plan(operation(ref='new'), operation(ref='lost', action='update', target='unknown'))

    async def fake(messages):
        calls.append(messages)
        return bad.model_dump_json()

    monkeypatch.setattr(ep, 'generate', fake)
    result = await ep.process(sources(), ProjectState(), PEOPLE, [], DAY, {})
    assert len(calls) == 2
    assert result.state.hang_muc == [] and len(result.pending) == 1
    assert result.receipts[0]['status'] == 'needs_confirmation'
    assert 'unknown' in json.dumps(result.plans)


def test_source_packaging_keeps_numeric_boolean_and_long_cells(monkeypatch):
    monkeypatch.setattr(src, 'BLOCK_ROWS', 2)
    text = 'x' * 5000
    sheets = src.from_grid([{'name': 'S', 'rows': [['Tiêu đề', 'Người'], [0, False], [text, 'Thiết']]}])
    blocks = src.workbook_blocks(sheets)
    assert len(blocks) == 2
    all_rows = [r for b in blocks for r in b['data']['rows']]
    assert len(all_rows) == 3
    assert all_rows[1]['cells'][0]['value'] == 0
    assert all_rows[1]['cells'][1]['value'] is False
    assert all_rows[2]['cells'][0]['value'] == text


def test_document_packaging_preserves_all_characters():
    text = 'Đoạn dài\n' * 5000
    assert ''.join(b['data']['text'] for b in src.document_blocks(text)) == text


def test_native_workbook_preserves_formulas_and_merged_coordinates(tmp_path):
    from openpyxl import Workbook

    book = Workbook()
    ws = book.active
    ws['A1'] = 'Tiêu đề'
    ws.merge_cells('A1:B1')
    ws['A2'] = '=1+2'
    path = tmp_path / 'file.xlsx'
    book.save(path)
    data = src.read_workbook(str(path), path.name)
    assert data[0]['merged'] == ['A1:B1']
    assert data[0]['rows'][1]['cells'][0] == {'cell': 'A2', 'value': None, 'formula': '=1+2'}


def test_internal_cell_change_only_invalidates_its_block_but_opening_changes_all(monkeypatch):
    monkeypatch.setattr(src, 'BLOCK_ROWS', 20)
    sheets = src.from_grid([{'name': 'S', 'rows': [[str(i)] for i in range(60)]}])
    original = src.workbook_blocks(sheets)
    changed = copy.deepcopy(sheets)
    changed[0]['rows'][45]['cells'][0]['value'] = 'đã thay đổi'
    after = src.workbook_blocks(changed)
    assert [a['key'] == b['key'] for a, b in zip(original, after)] == [True, True, False]
    changed[0]['rows'][0]['cells'][0]['value'] = 'đổi ngữ cảnh đầu bảng'
    assert all(a['key'] != b['key'] for a, b in zip(original, src.workbook_blocks(changed)))


def test_every_file_row_needs_a_semantic_outcome():
    evidence = {'file': {'data': {'rows': [{'row': 1, 'cells': [{'cell': 'A1', 'value': 'Mẫu'}]}]}, 'refs': ['file:f']}}
    p = ep.Plan(outcomes=[ep.Outcome(source='file', kind='reference', reason='Tài liệu mẫu')])
    assert ep.validate_plan(p, evidence, ProjectState(), PEOPLE, [])
    p.row_outcomes = [ep.RowOutcome(source='file', row=1, kind='reference', reason='Mẫu tham khảo')]
    assert_valid(p, evidence=evidence)


def message(mid='m', text='Cập nhật file', sender='reporter'):
    return SimpleNamespace(
        id=mid,
        content=text,
        user_name='Hoàng',
        created_at=1,
        parent_id=None,
        edited=False,
        deleted=False,
        files=['Kế hoạch.xlsx'],
    )


@pytest.mark.asyncio
async def test_exact_file_reuse_avoids_semantic_reprocessing_and_keeps_new_provenance(monkeypatch):
    calls = []

    async def fake(messages):
        body = json.loads(messages[1]['content'])
        calls.append(body)
        if 'file' in body['sources']:
            return ep.Plan(
                operations=[
                    ep.Operation(
                        **operation(evidence=[{'source': 'file', 'quote': 'Thiết'}], owners={'user_ids': ['performer']})
                    )
                ],
                outcomes=[ep.Outcome(source='file', kind='operations', operation_refs=['O1'], reason='Có việc')],
                row_outcomes=[
                    ep.RowOutcome(source='file', row=1, kind='operations', operation_refs=['O1'], reason='Giao việc')
                ],
                time_sensitive=False,
            ).model_dump_json()
        return ep.Plan(
            outcomes=[ep.Outcome(source=s, kind='no_change', reason='Tệp đã được đọc riêng') for s in body['sources']],
            time_sensitive=False,
        ).model_dump_json()

    monkeypatch.setattr(ep, 'generate', fake)
    blocks = src.workbook_blocks(src.from_grid([{'name': 'S', 'rows': [['Thiết kiểm tra phòng']]}]))
    extraction = {**src.package(blocks), 'file_id': 'f1', 'name': 'Kế hoạch.xlsx'}
    first = await ep.process_group(
        'Kênh',
        [message()],
        {'m': [extraction]},
        ProjectState(),
        PEOPLE,
        {'m': SimpleNamespace(user_id='reporter')},
        [],
        DAY,
        {},
    )
    assert len(calls) == 2 and len(first.state.hang_muc) == 1
    second = await ep.process_group(
        'Kênh',
        [message('m2')],
        {'m2': [{**extraction, 'file_id': 'f2'}]},
        first.state,
        PEOPLE,
        {'m2': SimpleNamespace(user_id='reporter')},
        [],
        '2026-12-03',
        {},
    )
    assert len(calls) == 3  # chat only; the model never reads the same workbook block twice
    assert len(second.state.hang_muc) == 1
    assert 'file:f2' in second.state.hang_muc[0].nguon
    assert second.receipts[0]['status'] == 'reused'
    second.state.hang_muc[0].han = '2026-12-25'
    entry = next(iter(second.state.evidence_cache.values()))
    assert not ep.cache_valid(entry, second.state, DAY)


def test_relative_date_cache_is_not_reused_on_another_day():
    assert not ep.cache_valid({'day': DAY, 'time_sensitive': True, 'targets': {}}, ProjectState(), '2026-12-03')


def test_archived_target_invalidates_cached_interpretation():
    state = ProjectState(hang_muc=[WorkItem(id='t', ten='Việc')])
    entry = {'day': DAY, 'targets': {'t': src.digest(ep.task_view(state.hang_muc[0]))}}
    assert ep.cache_valid(entry, state, DAY)
    assert not ep.cache_valid(entry, ProjectState(), DAY)


def test_bulk_scope_queries_whole_state_and_keeps_contacts_separate_from_owner():
    state = ProjectState(
        hang_muc=[WorkItem(id=f't{i}', ten=f'Việc {i}', doi_nhom=['SOC'], phu_trach=['SOC']) for i in range(150)]
    )
    state.hang_muc.append(WorkItem(id='other', ten='Khác', doi_nhom=['TI']))
    p = plan(
        operation(
            action='update', scope={'teams': ['SOC']}, changes={'han': '2026-12-15', 'dau_moi_ids': ['performer']}
        )
    )
    assert_valid(p, state)
    result = ep.apply_plan(state, p, sources(), PEOPLE, [], DAY)
    assert len(result.receipts[0]['targets']) == 150
    assert all(i.dau_moi_ids == ['performer'] and i.phu_trach == ['SOC'] for i in result.state.hang_muc[:150])
    assert result.state.hang_muc[-1].han is None


def test_empty_or_unmatched_scope_cannot_claim_success():
    for scope in ({}, {'teams': ['SOC']}):
        p = plan(operation(action='update', scope=scope, changes={'han': '2026-12-15'}))
        assert ep.validate_plan(p, sources(), ProjectState(), PEOPLE, [])


def test_no_change_row_must_keep_the_task_binding():
    evidence = {'file': {'data': {'rows': [{'row': 1, 'cells': [{'value': 'Việc'}]}]}, 'refs': ['file:f']}}
    p = ep.Plan(
        outcomes=[ep.Outcome(source='file', kind='no_change', reason='Không đổi')],
        row_outcomes=[ep.RowOutcome(source='file', row=1, kind='no_change', reason='Không đổi')],
    )
    assert ep.validate_plan(p, evidence, ProjectState(), PEOPLE, [])
    p.outcomes[0].task_ids = ['t']
    p.row_outcomes[0].task_ids = ['t']
    state = ProjectState(hang_muc=[WorkItem(id='t', ten='Việc')])
    assert_valid(p, state, evidence)
    result = ep.apply_plan(state, p, evidence, PEOPLE, [], DAY)
    assert result.receipts[0]['bound_tasks'] == ['t']


def test_source_dates_are_used_instead_of_latest_batch_day():
    evidence = sources()
    evidence['m1']['day'] = '2026-11-20'
    p = plan(operation(changes={'ten': 'Việc', 'trang_thai': 'hoan_thanh'}))
    result = ep.apply_plan(ProjectState(), p, evidence, PEOPLE, [], DAY)
    assert result.state.hang_muc[0].hoan_thanh_luc == '2026-11-20'


def test_cancelled_task_cannot_be_updated_later_in_same_plan():
    state = ProjectState(hang_muc=[WorkItem(id='t', ten='Việc')])
    p = plan(
        operation(action='cancel', target='t', changes={}),
        operation(ref='again', action='update', target='t', changes={'han': '2026-12-20'}),
    )
    assert ep.validate_plan(p, sources(), state, PEOPLE, [])
