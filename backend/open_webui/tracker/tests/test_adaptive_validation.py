from types import SimpleNamespace
from open_webui.tracker.fast_validation import direct_fields
from open_webui.tracker.identity import incompatible, fuse
from open_webui.tracker.schema import WorkItem, ItemChange


def test_fast_path_is_conservative():
    task = WorkItem(id='a', ten='Báo cáo Alpha')
    msg = SimpleNamespace(content='Tên việc: Báo cáo Alpha\nTiến độ: 70%\nHạn bàn giao: 04/12/2026', attachments=[])
    change = ItemChange(id='a', tien_do=70, han='2026-12-04', nguon=['m1'])
    assert direct_fields(change, task, {'m1': msg}, {'a': task})
    assert not direct_fields(change, task, {'m1': msg}, {'a': task, 'b': task})
    assert not direct_fields(change.model_copy(update={'tien_do': 100}), task, {'m1': msg}, {'a': task})
    msg.content += '\nChỉ báo phần việc của mình'
    assert not direct_fields(change, task, {'m1': msg}, {'a': task})


def test_explicit_business_identity_conflict():
    assert incompatible('Báo cáo OPP_ALPHA01', 'Báo cáo OPP_BETA01')
    assert not incompatible('Báo cáo', 'Báo cáo OPP_ALPHA01')
    assert fuse('Báo cáo OPP_ALPHA01', ['Báo cáo OPP_BETA01', 'Báo cáo OPP_ALPHA01'], [0, 1], 2) == [1]



def test_fast_extraction_group_does_not_call_model():
    from open_webui.tracker.fast_validation import extract_group
    task = WorkItem(id='a', ten='Báo cáo Alpha')
    msg = SimpleNamespace(content='Tên việc: Báo cáo Alpha\nTiến độ: 70%\nDeadline: 04/12/2026')
    delta = extract_group({'m1': msg}, [task], '2026-12-03')
    assert delta.cap_nhat[0].tien_do == 70
    assert extract_group({'m1': msg, 'm2': SimpleNamespace(content='xong rồi')}, [task], '2026-12-03') is None
