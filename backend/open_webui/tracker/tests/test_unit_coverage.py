from types import SimpleNamespace
from open_webui.tracker.structured_parser import blocks, source_units, split_text
from open_webui.tracker.coverage import dispositions, reconcile
from open_webui.tracker.schema import StateDelta, from_answer


def test_structured_units_preserve_table_and_field_blocks():
    text = '# An\n- Báo cáo A\n  Phụ trách: An\n- Báo cáo B\n  Tiến độ: 70%'
    msg = SimpleNamespace(id='a', content=text, created_at=1)
    units = source_units({'m1': msg})
    assert len(units) == 2
    assert 'Phụ trách: An' in units[0].text and units[1].context == '# An'
    assert ''.join(split_text(text, 20)) == text
    assert len(blocks('| A | B |\n|---|---|\n| 1 | 2 |\n| 3 | 4 |')) == 2


def test_partial_message_does_not_cover_second_unit():
    msg = SimpleNamespace(id='a', content='- Báo cáo A\n- Báo cáo B', created_at=1)
    units = source_units({'m1': msg})
    d = StateDelta.model_validate(from_answer({'tasks': [
        {'title': 'Báo cáo A', 'source': ['m1'], 'units': ['m1u1']}
    ]}, atomic=True))
    assert dispositions(d, units) == {'m1u1': 'proposal'}
    pending, journal, counts = [], [], {}
    reconcile(d, units, '2026-12-03', pending, journal, counts)
    assert len(pending) == 1 and counts['unit_review'] == 1
    assert journal[1]['outcome'] == 'review'


def test_excel_missing_is_not_skip():
    from open_webui.tracker.row_coverage import check_answer
    decided, problems = check_answer({'skip': ['f1']}, {'f1': {}, 'f2': {}}, set(), set())
    assert decided == {'f1': ('skip', '')} and 'f2' in problems
