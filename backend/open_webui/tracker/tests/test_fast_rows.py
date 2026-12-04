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
