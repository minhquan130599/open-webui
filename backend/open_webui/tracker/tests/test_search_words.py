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


def test_words_match_word_starts_not_word_middles():
    assert matches_all(query_words('cahn'), 'Kênh cahn26124 triển khai EDR')
    assert not matches_all(query_words('ahn'), 'Kênh cahn26124 triển khai EDR')


def test_first_position_points_into_original_text():
    message = 'Cập nhật: Công an TP Hà Nội đã gửi lên C06'
    i = first_position(query_words('ha noi'), message)
    assert message[i : i + 6] == 'Hà Nội'


def _project(name, description, overview, items):
    channel = SimpleNamespace(name=name, description=description)
    state = SimpleNamespace(tong_quan=overview, hang_muc=[SimpleNamespace(ten=t) for t in items])
    return channel, state


def test_project_found_by_work_item_and_overview_not_only_by_name():
    channel, state = _project(
        'hcm-bd4-prj-bca-26',
        '',
        'Theo dõi các dự án Bộ Công an khu vực phía Nam.',
        ['Bàn giao triển khai EDR cho CATP Cần Thơ (PA05)', 'Thiết kế giải pháp TTANM CAT Gia Lai'],
    )
    hit, items = project_matches(query_words('EDR Cần Thơ'), channel, state)
    assert hit and items == ['Bàn giao triển khai EDR cho CATP Cần Thơ (PA05)']
    assert project_matches(query_words('Bộ Công an'), channel, state)[0]
    assert not project_matches(query_words('EDR Hải Phòng'), channel, state)[0]


def test_project_found_by_channel_description():
    channel, state = _project('cahn26124', 'EDR - Công an TP Hà Nội', 'Đã thống nhất phương án với C06.', [])
    assert project_matches(query_words('EDR Hà Nội'), channel, state) == (True, [])
    assert not project_matches(query_words('Cần Thơ'), channel, state)[0]


def test_described_shows_channel_description():
    assert _described(SimpleNamespace(description='EDR - Công an TP Hà Nội')) == ' | mô tả kênh: EDR - Công an TP Hà Nội'
    assert _described(SimpleNamespace(description='')) == ''
