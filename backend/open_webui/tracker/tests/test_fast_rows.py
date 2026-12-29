"""The sheet structure read for the fast row reading (fastrows.structure): no model, answers faked."""

import asyncio

from open_webui.tracker import fastrows

ROWS = [
    (1, ['Mã', 'Bước công việc', 'Stage hiện tại', 'Trạng thái', 'Ngày kết thúc', 'Cảnh báo tiến độ']),
    (2, ['O1', 'Lập thiết kế', 'Opp', 'Đang thực hiện', '2026-11-20', 'Quá hạn']),
    (3, ['O1', 'Phê duyệt KHLCNT', 'Opp', 'Chưa bắt đầu', '2026-11-25', 'Trong hạn']),
]


def _ask_with(answers: list, seen: list):
    async def ask(prompt: str, max_tokens: int) -> dict:
        seen.append(prompt)
        return answers.pop(0)
    return ask


def test_a_role_given_to_several_columns_keeps_the_one_the_model_says_holds_it():
    # bd2-sibca: "Stage hiện tại" (= "Opp"), "Trạng thái" and "Cảnh báo tiến độ" all trang_thai; the first won.
    seen = []
    roles = {'A': 'ma', 'B': 'ten_viec', 'C': 'trang_thai', 'D': 'trang_thai', 'E': 'han', 'F': 'trang_thai'}
    ask = _ask_with([{'dong_du_lieu_dau': 2, 'cot': roles}, {'ly_do': 'cột Trạng thái', 'cot': 'D'}], seen)
    out = asyncio.run(fastrows.structure('t.xlsx', 'S', ROWS, None, ask, need_doc=False))
    assert out['roles'] == {'A': 'ma', 'B': 'ten_viec', 'C': 'khac', 'D': 'trang_thai', 'E': 'han', 'F': 'khac'}
    asked = seen[1]
    assert 'cột C: tiêu đề "Stage hiện tại"; giá trị: "Opp"' in asked and '"Chưa bắt đầu"' in asked
    assert len(seen) == 2  # one deadline column: nothing asked about it


def test_an_answer_naming_no_listed_column_leaves_the_roles():
    seen = []
    roles = {'B': 'ten_viec', 'C': 'trang_thai', 'D': 'trang_thai'}
    ask = _ask_with([{'dong_du_lieu_dau': 2, 'cot': roles}, {'ly_do': '', 'cot': ''}], seen)
    out = asyncio.run(fastrows.structure('t.xlsx', 'S', ROWS, None, ask, need_doc=False))
    assert out['roles'] == roles


def test_owner_columns_the_model_says_are_not_people_given_the_work_become_helpers():
    # bd2-sibca: J "Đơn vị chủ trì/phối hợp" (Chủ đầu tư; tư vấn) read as owners next to N "Người phụ trách nội bộ".
    rows = [(1, ['Việc', 'Đơn vị chủ trì/phối hợp', 'Người phụ trách nội bộ']),
            (2, ['Lập thiết kế', 'Chủ đầu tư; tư vấn thiết kế', 'Chu Thị Thanh Thuỷ'])]
    seen = []
    roles = {'A': 'ten_viec', 'B': 'phu_trach', 'C': 'phu_trach'}
    ask = _ask_with([{'dong_du_lieu_dau': 2, 'cot': roles}, {'ly_do': 'C là người nội bộ', 'cot': ['C']}], seen)
    out = asyncio.run(fastrows.structure('t.xlsx', 'S', rows, None, ask, need_doc=False))
    assert out['roles'] == {'A': 'ten_viec', 'B': 'phoi_hop', 'C': 'phu_trach'}
    assert 'cột B: tiêu đề "Đơn vị chủ trì/phối hợp"' in seen[1]


def _read(rows, roles, values_answer):
    seen = []

    async def ask(prompt: str, max_tokens: int) -> dict:
        seen.append(prompt)
        return values_answer if 'Các giá trị khác nhau' in prompt else {'khong_phai_viec': []}

    report = {}
    fastrows._memory.clear()  # each call is a first reading of the sheet (no rows or values known from before)
    out = asyncio.run(fastrows.read_sheet('t.xlsx', 'S', rows, 2, roles, ask, '2026-12-04', report))
    return out, report, next(p for p in seen if 'Các giá trị khác nhau' in p)


def test_the_values_are_numbered_across_groups_and_a_group_answered_with_other_numbers_is_not_used():
    # khcv: statuses answered with the owners' numbers 1-8 for a list of 5: "5. Chưa thực hiện" became under way.
    rows = [(1, ['Việc', 'Người', 'Trạng thái']), (2, ['Rà soát HĐ', 'Long', 'Chưa thực hiện']),
            (3, ['Gửi báo giá', 'Hà', 'Đang thực hiện'])]
    roles = {'A': 'ten_viec', 'B': 'phu_trach', 'C': 'trang_thai'}
    out, _, asked = _read(rows, roles, {'phu_trach': {'1': ['Long'], '2': ['Hà']},
                                        'trang_thai': {'3': 'chua_bat_dau', '4': 'dang_lam'}})
    assert '3. Chưa thực hiện' in asked and '4. Đang thực hiện' in asked
    assert [(t['ten'], t['phu_trach'], t['trang_thai']) for t in out['tasks']] == [
        ('Rà soát HĐ', ['Long'], 'chua_bat_dau'), ('Gửi báo giá', ['Hà'], 'dang_lam')]
    out, report, _ = _read(rows, roles, {'phu_trach': {'1': ['Long'], '2': ['Hà']},
                                         'trang_thai': {'1': 'dang_lam', '2': 'dang_lam', '3': 'chua_bat_dau'}})
    assert [t['trang_thai'] for t in out['tasks']] == ['chua_bat_dau', 'chua_bat_dau']  # no status read: none given
    assert report['fast_values_misnumbered'] == 1


def test_a_sheet_without_a_status_column_gives_no_status_to_the_rows():
    # khcv "BC Ngày" has no status column: its rows were shown "trạng thái: chua_bat_dau" and the Vietbank renewal under
    # way was read as a planned step. The row says no status; a new item from it starts as not started (filerows).
    from open_webui.tracker.service import _candidate

    rows = [(1, ['Việc', 'Người']), (2, ['Trình ký báo giá gia hạn SOC', 'Nhan.Le'])]
    out, _, _ = _read(rows, {'A': 'ten_viec', 'B': 'phu_trach'}, {'phu_trach': {'1': ['Nhan.Le']}})
    task = out['tasks'][0]
    assert task['trang_thai_tu_tep'] is False
    assert _candidate({'ten': task['ten'], 'trang_thai': task['trang_thai'], 'trang_thai_tu_tep': False}, {})['trang_thai'] is None
    assert _candidate({'ten': 'X', 'trang_thai': 'dang_lam'}, {})['trang_thai'] == 'dang_lam'  # older readings as before


def test_a_row_with_an_empty_task_cell_is_kept_when_the_model_names_it():
    # bd2-si-ent&sme "Công ty follow": one customer per row, next-step column empty, named "Follow …" by the model.
    rows = [(1, ['STT', 'Công ty', 'Bước tiếp theo']), (2, ['1', 'Ủy ban Chứng khoán Nhà nước', '']),
            (3, ['2', 'Bảo hiểm xã hội', ''])]
    roles = {'A': 'ma', 'B': 'doi_tuong', 'C': 'ten_viec'}

    async def ask(prompt: str, max_tokens: int) -> dict:
        return {'khong_phai_viec': [3], 'ten': {'2': 'Follow Ủy ban Chứng khoán Nhà nước'}}

    out = asyncio.run(fastrows.read_sheet('t.xlsx', 'S', rows, 2, roles, ask, '2026-12-04', {}))
    assert [t['ten'] for t in out['tasks']] == ['Follow Ủy ban Chứng khoán Nhà nước']


def test_rows_of_one_work_written_once_per_person_become_one_task_with_all_the_owners():
    # org_sys's plan: "Triển khai FW giai đoạn 2" on one row per engineer, read as one item per engineer.
    rows = [(1, ['Việc', 'Người', 'Hạn']),
            (2, ['Triển khai FW giai đoạn 2', 'Tuyên', '20/12']),
            (3, ['Triển khai FW giai đoạn 2', 'An', '20/12']),
            (4, ['Triển khai FW giai đoạn 2', 'Đạt', '25/12']),  # another deadline: kept apart
            (5, ['Khảo sát 10 xã', 'Hợp', '31/12'])]
    roles = {'A': 'ten_viec', 'B': 'phu_trach', 'C': 'han'}

    async def ask(prompt: str, max_tokens: int) -> dict:
        if 'Các giá trị khác nhau' in prompt:
            return {'phu_trach': {'1': ['Tuyên'], '2': ['An'], '3': ['Đạt'], '4': ['Hợp']}}
        return {'khong_phai_viec': [], 'cung_viec': [[2, 3], [3, 4, 5]]}

    report = {}
    out = asyncio.run(fastrows.read_sheet('t.xlsx', 'S', rows, 2, roles, ask, '2026-12-04', report))
    tasks = {t['dong']: t for t in out['tasks']}
    assert sorted(tasks) == [2, 4, 5]
    assert tasks[2]['phu_trach'] == ['Tuyên', 'An'] and tasks[2]['cac_dong'] == [3]
    assert tasks[4]['phu_trach'] == ['Đạt'] and tasks[5]['phu_trach'] == ['Hợp']
    assert report['fast_rows_joined'] == 1


def test_a_row_listing_a_deals_steps_gets_a_name_of_its_own_asked_again_when_left_out():
    # bd2's OPP sheet: the model answered "ten": {} and "- Ký hợp đồng … - Đốc thúc giao hàng …" became the names.
    steps = '- Ký hợp đồng với Nexthub trước 10/12 - Đốc thúc giao hàng trước 15/12 - Thu tạm ứng trước 20/12\n- Gửi hồ sơ'
    rows = [(1, ['Việc', 'Người', 'Khách hàng']),
            (2, [steps, 'Thủy', 'Nexthub']),
            (3, ['Gửi báo giá', 'Thủy', 'HCTech'])]
    roles = {'A': 'ten_viec', 'B': 'phu_trach', 'C': 'doi_tuong'}
    asked = []

    async def ask(prompt: str, max_tokens: int) -> dict:
        if 'Các giá trị khác nhau' in prompt:
            return {'phu_trach': {'1': ['Thủy']}}
        if 'Đặt cho MỖI dòng tên việc riêng' in prompt:
            asked.append(prompt)
            return {'ten': {'2': 'Ký hợp đồng, giao hàng và thu tạm ứng với Nexthub'}}
        return {'khong_phai_viec': [], 'ten': {}}

    report = {}
    out = asyncio.run(fastrows.read_sheet('n.xlsx', 'OPP', rows, 2, roles, ask, '2026-12-04', report))
    tasks = {t['dong']: t for t in out['tasks']}
    assert len(asked) == 1 and 'dòng 3' not in asked[0]  # only the marked row is asked again
    # The model's name has the object already: no " – Nexthub" added, the steps kept in the details.
    assert tasks[2]['ten'] == 'Ký hợp đồng, giao hàng và thu tạm ứng với Nexthub'
    assert any('Ký hợp đồng với Nexthub trước 10/12' in d for d in tasks[2]['chi_tiet'])
    # A short name cell keeps the object in its name, as before.
    assert tasks[3]['ten'] == 'Gửi báo giá – HCTech'
    assert report['fast_names_asked_again'] == 1


def test_one_object_column_names_the_work_and_the_other_object_columns_become_details():
    rows = [(1, ['Việc', 'Tên cơ hội', 'Khách hàng', 'Giải pháp']),
            (2, ['Gửi báo giá', 'Mua sắm tường lửa sản xuất tại Việt Nam', 'HCTech', 'Tường lửa NCS']),
            (3, ['Gặp khách hàng', 'Thuê dịch vụ SOC 24/7', 'BHXH', 'SOC'])]
    roles = {'A': 'ten_viec', 'B': 'doi_tuong', 'C': 'doi_tuong', 'D': 'doi_tuong'}

    async def ask(prompt: str, max_tokens: int) -> dict:
        if 'Chọn đúng một cột' in prompt:
            return {'cot': 'C'}
        return {}

    asyncio.run(fastrows._one_column_each('o.xlsx', 'OPP', rows, 2, roles, ask))
    assert roles == {'A': 'ten_viec', 'B': 'ghi_chu', 'C': 'doi_tuong', 'D': 'ghi_chu'}


def test_a_short_name_cell_that_does_not_tell_the_work_takes_the_name_the_model_gives():
    rows = [(1, ['Việc', 'Người']), (2, ['- Tuần sau ký HĐ', 'Thủy']), (3, ['Gửi báo giá HCTech', 'Thủy'])]
    roles = {'A': 'ten_viec', 'B': 'phu_trach'}

    async def ask(prompt: str, max_tokens: int) -> dict:
        if 'Các giá trị khác nhau' in prompt:
            return {'phu_trach': {'1': ['Thủy']}}
        return {'ten': {'2': 'Ký hợp đồng với HCTech'}}

    out = asyncio.run(fastrows.read_sheet('s.xlsx', 'TQ', rows, 2, roles, ask, '2026-12-04', {}))
    tasks = {t['dong']: t for t in out['tasks']}
    assert tasks[2]['ten'] == 'Ký hợp đồng với HCTech' and '- Tuần sau ký HĐ' in tasks[2]['chi_tiet']
    assert tasks[3]['ten'] == 'Gửi báo giá HCTech'


def test_a_deadline_is_asked_with_the_other_dates_of_its_row():
    # epj: "08/12" typed, Excel stored 2026-08-12, the row starting 04/12/2026; read alone it was 12 August.
    rows = [(1, ['Việc', 'Bắt đầu', 'Hạn']), (2, ['Kiểm tra kết nối MGMT', '04/12/2026', '2026-08-12'])]
    roles = {'A': 'ten_viec', 'B': 'ngay_khac', 'C': 'han'}
    seen = []

    async def ask(prompt: str, max_tokens: int) -> dict:
        if 'Các giá trị khác nhau' in prompt:
            seen.append(prompt)
            return {'han': {'1': '2026-12-08'}}
        return {'khong_phai_viec': []}

    out = asyncio.run(fastrows.read_sheet('d.xlsx', 'KH', rows, 2, roles, ask, '2026-12-04', {}))
    assert '1. 2026-08-12 (ngày khác ghi cùng dòng: 04/12/2026)' in seen[0]
    assert out['tasks'][0]['han'] == '2026-12-08'


def test_the_day_work_starts_is_read_from_its_column_or_from_a_span_of_days():
    rows = [(1, ['Việc', 'Bắt đầu', 'Thời hạn']), (2, ['Lắp thiết bị', '01/12/2026', '19/12/2026']),
            (3, ['Đào tạo', '', '05/12/2026 - 20/12/2026']), (4, ['Nghiệm thu', '', '2026-08-12'])]
    roles = {'A': 'ten_viec', 'B': 'bat_dau', 'C': 'han'}
    seen = []

    async def ask(prompt: str, max_tokens: int) -> dict:
        if 'Các giá trị khác nhau' in prompt:
            seen.append(prompt)
            return {'han': {'1': '2026-12-19', '2': '2026-12-20', '3': '2026-12-08'}, 'bat_dau': {'4': '2026-12-01'},
                    'tu_ngay': {'2': '2026-12-05'}}
        return {'khong_phai_viec': []}

    out = asyncio.run(fastrows.read_sheet('d.xlsx', 'KH bắt đầu', rows, 2, roles, ask, '2026-12-04', {}))
    assert [(t['bat_dau'], t['han']) for t in out['tasks']] == [
        ('2026-12-01', '2026-12-19'), ('2026-12-05', '2026-12-20'), (None, '2026-12-08')]
    assert '1. 19/12/2026 (ngày khác ghi cùng dòng: 01/12/2026)' in seen[0]
    # The same sheet again: what its values read as is remembered, the span too.
    out = asyncio.run(fastrows.read_sheet('d.xlsx', 'KH bắt đầu', rows, 2, roles, ask, '2026-12-04', {}))
    assert (out['tasks'][1]['bat_dau'], len(seen)) == ('2026-12-05', 1)


def test_a_name_that_is_not_the_work_of_the_row_leaves_the_one_in_its_cell():
    # The row's code cell is empty: the model named the work "Tạo mã công việc".
    rows = [(1, ['Mã công việc', 'Tên công việc', 'Người']), (2, ['', 'Đào tạo người dùng', 'Chi'])]

    async def ask(prompt: str, max_tokens: int) -> dict:
        if 'tên đặt lại: "Tạo mã công việc"' in prompt:
            return {'2': 'viec_khac'}
        return {'phu_trach': {'1': ['Chi']}} if 'Các giá trị khác nhau' in prompt else {'khong_phai_viec': [], 'ten': {'2': 'Tạo mã công việc'}}

    fastrows._memory.clear()
    out = asyncio.run(fastrows.read_sheet('t.xlsx', 'S', rows, 2, {'A': 'ma_viec', 'B': 'ten_viec', 'C': 'phu_trach'}, ask, '2026-12-04', {}))
    assert [t['ten'] for t in out['tasks']] == ['Đào tạo người dùng']
