"""OPP codes, fused ranking, per-field sources, the context check."""
from open_webui.tracker.identity import fuse, incompatible, lexical_ranks
from open_webui.tracker.schema import ItemChange, ProjectState, StateDelta, WorkItem, apply_delta
from open_webui.tracker.token_budget import fits


def test_different_opportunity_codes_are_never_the_same_deal():
    assert incompatible('Ký HĐ OPP_2026_0012 HDBank', 'Ký HĐ OPP_2026_0047 HDBank')
    assert not incompatible('Ký HĐ OPP_2026_0012', 'Ký hợp đồng HDBank')
    assert not incompatible('Ký HĐ OPP_2026_0012 HDBank', 'Gửi báo giá opp_2026_0012')
    names = ['Ký HĐ OPP_2026_0047 HDBank', 'Họp kickoff', 'Ký HĐ OPP_2026_0012 HDBank']
    assert fuse('Ký hợp đồng OPP_2026_0012 HDBank', names, [0, 1, 2], 2) == [2, 1]


def test_words_rank_a_near_identical_name_the_meaning_ranked_low():
    names = ['Họp tổng kết dự án', 'Cài đặt thử nghiệm EDR tại PH04', 'Mua sắm thiết bị']
    assert lexical_ranks('cài đặt thử nghiệm tại PH04', names)[0] == 1
    assert fuse('cài đặt thử nghiệm tại PH04', names, [0, 2, 1], 1) == [1]


def test_each_value_keeps_the_message_it_came_from():
    state = ProjectState(hang_muc=[WorkItem(id='a', ten='Ký hợp đồng', nguon=['msg:1'])])
    delta = StateDelta.model_validate({'cap_nhat': [{'id': 'a', 'han': '2026-12-10', 'trang_thai': 'dang_lam', 'nguon': ['m1']}]})
    assert isinstance(delta.cap_nhat[0], ItemChange)
    new, _ = apply_delta(state, delta, {'m1': 'msg:2'}, '2026-12-02')
    item = new.hang_muc[0]
    assert item.bang_chung == {'trang_thai': ['msg:2'], 'han': ['msg:2']}
    assert WorkItem.model_validate(item.model_dump()).bang_chung == item.bang_chung


def test_a_call_that_does_not_fit_the_context_is_refused_before_it_is_sent():
    small = [{'role': 'user', 'content': 'x' * 1000}]
    assert fits(small, 8192, context=65_536)
    assert not fits([{'role': 'user', 'content': 'ệ' * 100_000}], 8192, context=65_536)
