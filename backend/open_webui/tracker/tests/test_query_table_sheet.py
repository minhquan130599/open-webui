"""query_table without a sheet named reads the sheet holding the columns asked for, not always the first one."""

from open_webui.file_pipeline.tables import query

SHEETS = [
    {'name': 'Dashboard', 'rows': [['Tổng số cơ hội', '13'], ['Cách sử dụng', 'xem sheet sau']]},
    {'name': 'Theo doi', 'rows': [['Mã OPP', 'Bước công việc', 'Trạng thái'], ['OPP1', 'Lập hồ sơ', 'Đang thực hiện'],
                                  ['OPP2', 'Thẩm định', 'Chưa bắt đầu']]},
]


def test_the_sheet_with_the_columns_is_read():
    result = query(SHEETS, None, [{'column': 'Trạng thái', 'op': 'eq', 'value': 'Đang thực hiện'}],
                   ['Mã OPP', 'Bước công việc'], None, False, 50, None, None, 10_000)
    assert result['sheet'] == 'Theo doi' and 'error' not in result
    assert result['rows'] == [{'row': 2, 'Mã OPP': 'OPP1', 'Bước công việc': 'Lập hồ sơ'}]


def test_a_named_sheet_is_still_honoured():
    result = query(SHEETS, 'Dashboard', [{'column': 'Trạng thái', 'op': 'eq', 'value': 'x'}], None, None, False, 50,
                   None, None, 10_000)
    assert result['sheet'] == 'Dashboard' and 'not found' in result['error']
