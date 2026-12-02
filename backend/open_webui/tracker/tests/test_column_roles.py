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


def _read(answers: dict) -> dict:
    async def fake(prompt: str, max_tokens: int = 6000) -> dict:
        for word, answer in answers.items():
            if word in prompt:
                return json.loads(json.dumps(answer))
        return {}

    real = extract._ask_json
    extract._ask_json = fake
    try:
        return asyncio.run(extract.extract_table('KH.xlsx', [SHEET], '2026-12-01'))
    finally:
        extract._ask_json = real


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
