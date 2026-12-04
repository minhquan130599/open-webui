"""Second looks asked to the model in small questions: rows that clash over one item, and messages put in "no_task".
Only the detection is tested here (pure functions); what a row or a message means stays the model's call."""

from types import SimpleNamespace

from open_webui.tracker import filerows, service
from open_webui.tracker.schema import WorkItem


def _item(id, ten, owners):
    return WorkItem(id=id, ten=ten, phu_trach=owners)


def _part(rows, decided, plan_owner=None):
    refs = {f'f{i + 1}': row for i, row in enumerate(rows)}
    answer = {'owner_if_missing': {'type': 'named', 'names': plan_owner}} if plan_owner else {}
    return {'refs': refs, 'decided': decided, 'answer': answer}


def test_several_rows_on_one_item_are_asked_about():
    items = {'a1': _item('a1', 'Lập HSDT TTANM cho CAT Đồng Tháp', ['Trung'])}
    part = _part([{'ten': 'Rà soát E-HSMT'}, {'ten': 'Hoàn thiện HSDT kỹ thuật'}, {'ten': 'Rà soát chéo và bàn giao'}],
                 {'f1': ('existing', 'a1'), 'f2': ('existing', 'a1'), 'f3': ('existing', 'a1')})
    assert filerows._clashes([part], items) == {'a1': [(0, 'f1'), (0, 'f2'), (0, 'f3')]}


def test_rows_in_different_parts_on_one_item_are_asked_about_together():
    items = {'a1': _item('a1', 'Thiết kế giải pháp cho Nam A Bank', ['Luận'])}
    first = _part([{'ten': 'x'}], {'f1': ('existing', 'a1')})
    second = _part([{'ten': 'y'}], {'f1': ('existing', 'a1')})
    assert filerows._clashes([first, second], items) == {'a1': [(0, 'f1'), (1, 'f1')]}


def test_a_row_of_one_persons_plan_on_another_persons_item_is_asked_about():
    items = {'b1': _item('b1', 'Phối hợp nghiệm thu dự án trong tháng', ['Hoàng Thu Hà'])}
    part = _part([{'ten': 'Phối hợp nghiệm thu CAT Hưng Yên'}], {'f1': ('existing', 'b1')}, plan_owner=['Bùi Trí Thành'])
    assert filerows._clashes([part], items) == {'b1': [(0, 'f1')]}


def test_one_row_on_its_owners_item_is_not_asked_about():
    items = {'b1': _item('b1', 'Nghiệm thu AGR24029', ['Bùi Trí Thành'])}
    part = _part([{'ten': 'Nghiệm thu AGR24029'}], {'f1': ('existing', 'b1')}, plan_owner=['Bùi Trí Thành'])
    unassigned = {'c1': _item('c1', 'Việc chưa giao', [])}
    other = _part([{'ten': 'Việc chưa giao'}], {'f1': ('existing', 'c1')}, plan_owner=['Bùi Trí Thành'])
    assert filerows._clashes([part], items) == {}
    assert filerows._clashes([other], unassigned) == {}


def test_only_messages_that_tag_someone_get_a_second_look():
    tagged = SimpleNamespace(content='<@U:abc|Thủy> update thêm thời hạn nhé')
    short = SimpleNamespace(content='ok em')
    long_text = 'Cuối ngày hôm nay Trần Thục Anh và Nguyễn Hương Trà sẽ upload kế hoạch công việc tháng 12 lên kênh này nhé'
    assert service._worth_second_look(tagged, 'Thủy update thêm thời hạn nhé')
    assert not service._worth_second_look(short, 'ok em')
    # A long message that tags nobody (often a request to the assistant) is not asked about again.
    assert not service._worth_second_look(SimpleNamespace(content=long_text), long_text)


def test_work_found_by_the_second_look_becomes_new_work_of_that_message():
    # bd2-sibca M8 "@Long @Thủy đề nghị team update báo cáo công việc tuần này": found again with its people, it is
    # proposed as new work of m8 (the check then asks about owner and deadline), not left unassigned in the waiting list.
    answer = {'viec': [
        {'ten': 'Update báo cáo công việc tuần', 'nguoi': ['Long', ' Thủy ', ''], 'han': '2026-11-27'},
        {'ten': 'Việc không hạn', 'han': '27/11'},
        {'ten': '  '},
        'không phải việc',
    ]}
    items = service.second_look_items(answer, 'm8')
    assert [i.ten for i in items] == ['Update báo cáo công việc tuần', 'Việc không hạn']
    assert all(i.nguon == ['m8'] for i in items)
    assert items[0].han == '2026-11-27' and items[0].giao_cho.ten == ['Long', 'Thủy']
    assert items[1].han is None and items[1].giao_cho is None
    assert service.second_look_items({}, 'm1') == []
