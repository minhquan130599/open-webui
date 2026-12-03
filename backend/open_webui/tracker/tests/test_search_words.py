"""Word search: Vietnamese accents kept when splitting chat queries, ignored when matching messages and projects."""

from types import SimpleNamespace

from open_webui.models.chats import chat_search_terms
from open_webui.tracker.tools import _described, project_matches
from open_webui.utils.search_words import first_position, fold_text, matches_all, query_words


def test_chat_search_terms_keep_vietnamese_words():
    # Before: ['d', 'n', 'edr', 'c', 'th'] — every chat with "EDR" matched "Dự án EDR Cần Thơ".
    assert chat_search_terms('Dự án EDR Cần Thơ') == ['dự', 'án', 'edr', 'cần', 'thơ']


def test_chat_search_terms_drop_single_letters():
    assert chat_search_terms('a b tiến độ x') == ['tiến', 'độ']


def test_fold_keeps_positions():
    text = 'Bàn giao EDR cho CATP Cần Thơ, Đồng Tháp'
    folded = fold_text(text)
    assert len(folded) == len(text)
    assert folded == 'ban giao edr cho catp can tho, dong thap'


def test_message_matches_every_word_in_any_order_without_accents():
    message = 'Bàn giao triển khai EDR cho CATP Cần Thơ (PA05)'
    assert matches_all(query_words('EDR Cần Thơ'), message)
    assert matches_all(query_words('can tho edr'), message)
    assert matches_all(query_words('PA05'), message)
    assert not matches_all(query_words('EDR Hải Phòng'), message)
    assert not matches_all(query_words(''), message)


def test_whole_words_and_codes():
    assert matches_all(query_words('cahn'), 'Kênh cahn26124 triển khai EDR')
    assert not matches_all(query_words('ahn'), 'Kênh cahn26124 triển khai EDR')
    assert matches_all(query_words('trien khai'), 'Kênh cahn26124 triển khai EDR')  # no accents typed: any accents


def test_accented_words_keep_their_accents():
    # Seen on W: prefix + accent-free matching found HDBank messages for "EDR Cần Thơ" (cần ~ cảnh, thơ ~ thời).
    hdbank = 'Nâng cấp phiên bản EDR cho máy chủ HDBank. Cần cập nhật. Thời hạn: 10/12/2026'
    assert not matches_all(query_words('EDR Cần Thơ'), hdbank)
    assert not matches_all(query_words('Cần Thơ'), 'Lắp đặt Cụm 6 - Can Lộc – Đức Thọ')
    assert matches_all(query_words('can tho'), 'Lắp đặt Cụm 6 - Can Lộc – Đức Thọ')  # no accents typed: any accents


def test_first_position_points_into_original_text():
    message = 'Cập nhật: Công an TP Hà Nội đã gửi lên C06'
    i = first_position(query_words('ha noi'), message)
    assert message[i : i + 6] == 'Hà Nội'


def _project(name, description, overview, items):
    from open_webui.tracker.schema import WorkItem

    channel = SimpleNamespace(name=name, description=description)
    state = SimpleNamespace(tong_quan=overview, hang_muc=[WorkItem(ten=t) for t in items])
    return channel, state


def test_project_found_by_work_item_and_overview_not_only_by_name():
    channel, state = _project(
        'hcm-bd4-prj-bca-26',
        '',
        'Theo dõi các dự án Bộ Công an khu vực phía Nam.',
        ['Bàn giao triển khai EDR cho CATP Cần Thơ (PA05)', 'Thiết kế giải pháp TTANM CAT Gia Lai'],
    )
    hit, items = project_matches(query_words('EDR Cần Thơ'), channel, state)
    assert hit and [i.ten for i in items] == ['Bàn giao triển khai EDR cho CATP Cần Thơ (PA05)']
    assert project_matches(query_words('Bộ Công an'), channel, state)[0]
    assert not project_matches(query_words('EDR Hải Phòng'), channel, state)[0]


def test_project_words_must_be_in_one_text():
    channel, state = _project('org-cx', '', 'Cần chuẩn hóa cảnh báo.', ['Viết thơ chúc mừng', 'Cài EDR'])
    assert not project_matches(query_words('Cần Thơ'), channel, state)[0]


def test_project_found_by_channel_description():
    channel, state = _project('cahn26124', 'EDR - Công an TP Hà Nội', 'Đã thống nhất phương án với C06.', [])
    assert project_matches(query_words('EDR Hà Nội'), channel, state) == (True, [])
    assert not project_matches(query_words('Cần Thơ'), channel, state)[0]


def test_described_shows_channel_description():
    assert _described(SimpleNamespace(description='EDR - Công an TP Hà Nội')) == ' | mô tả kênh: EDR - Công an TP Hà Nội'
    assert _described(SimpleNamespace(description='')) == ''


def test_empty_search_says_nothing_matched():
    from open_webui.utils.search_words import nothing_found

    note = nothing_found('dự án', 'EDR Cần Thơ')
    assert '"EDR Cần Thơ"' in note and 'không tìm thấy' in note


def test_an_item_is_found_by_its_details_and_blocker_too():
    from open_webui.tracker.report import item_search_text
    from open_webui.tracker.schema import WorkItem

    item = WorkItem(ten='Theo dõi hướng xử lý vướng mắc', chi_tiet=['Dự án: PC06 Cần Thơ – EDR'],
                    vuong_mac='Gỡ RAR-EP có thể làm mất kết nối C06 Agent')
    assert matches_all(query_words('EDR Cần Thơ'), item_search_text(item.model_dump()))
    assert matches_all(query_words('RAR-EP'), item_search_text(item.model_dump()))
    # A "CATP – EDR" item names no city: it is not work of Cần Thơ.
    other = WorkItem(ten='Nghiệm thu hợp đồng EDR CATP', chi_tiet=['Dự án: CATP – EDR'])
    assert not matches_all(query_words('EDR Cần Thơ'), item_search_text(other.model_dump()))
