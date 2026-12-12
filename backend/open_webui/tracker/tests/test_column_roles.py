"""Reading a spreadsheet: an owner, deadline or progress read from a row is kept only when it is in a column of that
kind (the model says what each column holds). A customer's contact person never becomes the owner (no database;
the model is faked)."""

import asyncio
import json

from open_webui.tracker import extract

SHEET = {'name': 'KH đang phát triển', 'rows': [
    ['CÁC KHÁCH HÀNG ĐANG PHÁT TRIỂN'],
    ['STT', 'Tên công ty', 'Đầu mối', 'Số liên hệ', 'Phụ trách', 'Hạn', 'Ngày gặp', 'Tiến độ'],
    ['1', 'Mobifone Lai Châu', 'Lê Duy', '0888 823 370', '', '', '05/11/2026', ''],
    ['2', 'Công ty Siêu Việt', 'Anh Nam', '091 345 8338', 'Chu Thị Thanh Thủy', '30/11/2026', '', '40%'],
]}


def _read(answers: dict, fast: bool = False, seen: list | None = None) -> dict:
    async def fake(prompt: str, max_tokens: int = 6000) -> dict:
        if seen is not None:
            seen.append(prompt)
        for word, answer in answers.items():
            if word in prompt:
                return json.loads(json.dumps(answer))
        return {}

    real, real_fast = extract._ask_json, extract.TRACKER_FAST_TABLES
    extract._ask_json = fake
    extract._table_answers.clear()  # each test fakes its own answers to the same questions
    extract.TRACKER_FAST_TABLES = fast  # the full reading, unless asked
    try:
        return asyncio.run(extract.extract_table('KH.xlsx', [SHEET], '2026-12-01'))
    finally:
        extract._ask_json, extract.TRACKER_FAST_TABLES = real, real_fast


TASKS = {'viec': [
    {'sheet': 'KH đang phát triển', 'dong': 3, 'ten': 'Chốt báo giá Mobifone Lai Châu', 'phu_trach': ['Lê Duy'],
     'han': '2026-11-05', 'han_goc': '05/11/2026'},
    {'sheet': 'KH đang phát triển', 'dong': 4, 'ten': 'Theo dõi phản hồi Công ty Siêu Việt',
     'phu_trach': ['Anh Nam', 'Chu Thị Thanh Thủy'], 'han': '2026-11-30', 'han_goc': '30/11/2026', 'tien_do': 40,
     'tien_do_goc': '40%'},
], 'khong_phai_viec': [{'sheet': 'KH đang phát triển', 'dong': [1, 2]}]}
ROLES = {'cot': {'A': 'ma', 'B': 'ten_viec', 'C': 'lien_he', 'D': 'khac', 'E': 'phu_trach', 'F': 'han', 'G': 'ngay_khac',
                 'H': 'tien_do'}}


def test_a_contact_person_or_a_meeting_date_never_becomes_owner_or_deadline():
    result = _read({'Mỗi cột (theo chữ cái)': ROLES, 'Đọc bảng như một người quản lý': TASKS})
    by_name = {i['ten']: i for i in result['items']}
    mobifone, sieu_viet = by_name['Chốt báo giá Mobifone Lai Châu'], by_name['Theo dõi phản hồi Công ty Siêu Việt']
    assert mobifone['phu_trach'] == [] and mobifone['han'] is None  # Lê Duy is the contact, 05/11 the meeting day
    assert sieu_viet['phu_trach'] == ['Chu Thị Thanh Thủy'] and sieu_viet['han'] == '2026-11-30' and sieu_viet['tien_do'] == 40
    assert result['report']['roles_owner_dropped'] == 2 and result['report']['roles_due_dropped'] == 1


def test_without_a_reading_of_the_columns_the_row_checks_stand():
    result = _read({'Đọc bảng như một người quản lý': TASKS})
    by_name = {i['ten']: i for i in result['items']}
    assert by_name['Chốt báo giá Mobifone Lai Châu']['phu_trach'] == ['Lê Duy']
    assert result['report']['roles_unread'] == 1


STRUCTURE = {'dong_du_lieu_dau': 3, **ROLES}
VALUES = {'phu_trach': {'1': ['Chu Thị Thanh Thủy']}, 'tien_do': {'2': 40}, 'han': {'3': '2026-11-30'}}  # numbered across groups


def test_a_sheet_is_read_from_its_cells_the_model_saying_what_columns_and_rows_are():
    seen = []
    result = _read({'"dong_du_lieu_dau"': STRUCTURE, 'Mặc định mỗi dòng trên là MỘT việc': {'khong_phai_viec': []},
                    'Các giá trị khác nhau trong các cột': VALUES}, fast=True, seen=seen)
    by_name = {i['ten']: i for i in result['items']}
    assert set(by_name) == {'Mobifone Lai Châu', 'Công ty Siêu Việt'}  # the task-name cells, rows 3-4
    mobifone, sieu_viet = by_name['Mobifone Lai Châu'], by_name['Công ty Siêu Việt']
    assert mobifone['phu_trach'] == [] and mobifone['han'] is None and mobifone['trang_thai'] == 'chua_bat_dau'
    assert sieu_viet['phu_trach'] == ['Chu Thị Thanh Thủy'] and sieu_viet['han'] == '2026-11-30'
    assert (sieu_viet['tien_do'], sieu_viet['trang_thai']) == (40, 'dang_lam')
    assert result['report']['fast_sheets'] == ['KH đang phát triển'] and result['report']['fast_tasks'] == 2
    assert not any('Đọc bảng như một người quản lý' in p for p in seen)  # no row written again by the model
    assert not any('Mỗi cột (theo chữ cái)' in p for p in seen)  # the columns are not asked twice


def test_rows_giving_parts_to_different_people_are_read_the_full_way():
    tasks = {'viec': [{'sheet': 'KH đang phát triển', 'dong': 4, 'ten': 'Gửi báo giá Siêu Việt', 'phu_trach': ['Chu Thị Thanh Thủy']},
                      {'sheet': 'KH đang phát triển', 'dong': 4, 'ten': 'Gặp khách Siêu Việt', 'phu_trach': []}]}
    seen = []
    result = _read({'"dong_du_lieu_dau"': STRUCTURE, 'Mặc định mỗi dòng trên là MỘT việc': {'tach': [4]},
                    'Các giá trị khác nhau trong các cột': VALUES, 'Đọc bảng như một người quản lý': tasks}, fast=True, seen=seen)
    names = sorted(i['ten'] for i in result['items'])
    assert names == ['Gặp khách Siêu Việt', 'Gửi báo giá Siêu Việt', 'Mobifone Lai Châu']
    full = [p for p in seen if 'Đọc bảng như một người quản lý' in p]
    assert len(full) == 1 and 'lập MỖI phần một việc' in full[0] and 'dòng 3' not in full[0].split('<tai_lieu>')[1]


def test_a_value_the_model_gives_that_the_cell_does_not_write_is_not_kept():
    values = {'phu_trach': {'1': ['Nguyễn Văn A']}, 'tien_do': {'2': 40}, 'han': {'3': '2026-11-30'}}
    result = _read({'"dong_du_lieu_dau"': STRUCTURE, 'Mặc định mỗi dòng trên là MỘT việc': {'khong_phai_viec': []},
                    'Các giá trị khác nhau trong các cột': values}, fast=True)
    sieu_viet = next(i for i in result['items'] if i['ten'] == 'Công ty Siêu Việt')
    assert sieu_viet['phu_trach'] == []


def test_the_object_column_goes_into_the_name_and_a_blocker_column_is_copied():
    sheet = {'name': 'KHCV', 'rows': [
        ['Dự án', 'Việc', 'Vướng mắc'],
        ['PC06 Khánh Hòa – EDR', 'Theo dõi phương án xử lý kỹ thuật', 'Vướng tương thích RAR-EP'],
        ['PC06 Gia Lai – EDR', 'Theo dõi phương án xử lý kỹ thuật', ''],
    ]}
    seen = []

    async def fake(prompt: str, max_tokens: int = 6000) -> dict:
        seen.append(prompt)
        if '"dong_du_lieu_dau"' in prompt:
            return {'dong_du_lieu_dau': 2, 'cot': {'A': 'doi_tuong', 'B': 'ten_viec', 'C': 'vuong_mac'}}
        if 'Mặc định mỗi dòng trên là MỘT việc' in prompt:
            return {'khong_phai_viec': []}
        return {}

    real, real_fast = extract._ask_json, extract.TRACKER_FAST_TABLES
    extract._ask_json, extract.TRACKER_FAST_TABLES = fake, True
    extract._table_answers.clear()
    try:
        result = asyncio.run(extract.extract_table('KHCV.xlsx', [sheet], '2026-12-01'))
    finally:
        extract._ask_json, extract.TRACKER_FAST_TABLES = real, real_fast
    items = {i['ten']: i for i in result['items']}
    assert set(items) == {'Theo dõi phương án xử lý kỹ thuật – PC06 Khánh Hòa – EDR',
                          'Theo dõi phương án xử lý kỹ thuật – PC06 Gia Lai – EDR'}
    assert items['Theo dõi phương án xử lý kỹ thuật – PC06 Khánh Hòa – EDR']['vuong_mac'] == 'Vướng tương thích RAR-EP'
    rows_prompt = next(p for p in seen if 'Mặc định mỗi dòng trên là MỘT việc' in p)
    assert '"vuong_mac": dòng có ô' not in rows_prompt  # the blocker column is copied, not asked
