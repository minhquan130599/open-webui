import pytest
from open_webui.tracker.semantic_evidence import progress_decision, EvidenceStatus
from open_webui.tracker.temporal import resolve_date

@pytest.mark.parametrize('text', ['xong bảy mươi phần trăm', 'xong 70 phan tram', 'đã làm được khoảng bảy phần mười'])
def test_semantic_progress_not_rejected_by_format(text):
    result = progress_decision(70, {'tien_do': True, 'cau_tien_do': text, 'tien_do_tin': '70'}, [text])
    assert result.value == 70

def test_no_fabricated_quote():
    assert progress_decision(70, {'tien_do': True, 'cau_tien_do': 'đã làm bảy mươi phần trăm', 'tien_do_tin': '70'}, ['dự kiến làm']).status == EvidenceStatus.UNKNOWN

def test_relative_dates():
    assert resolve_date('ngày mai gửi', '2026-12-07').date == '2026-12-08'
    assert resolve_date('thứ 6 tuần này', '2026-12-07').date == '2026-12-11'
    assert resolve_date('sau khi khách duyệt 3 ngày', '2026-12-07').kind == 'event_relative'
    assert resolve_date('tuần sau', '2026-12-07').date is None
