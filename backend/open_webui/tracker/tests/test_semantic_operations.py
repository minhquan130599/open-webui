from open_webui.tracker.schema import WorkItem, ItemChange
from open_webui.tracker.reducer import apply_patch

def test_owner_remove_does_not_replace_others():
    task=WorkItem(ten='A',phu_trach=['An','Long','Tuấn'])
    apply_patch(task,ItemChange(id='a',owner_remove=['Long']),'2026-12-07','2026-12-07',['msg:a'])
    assert task.phu_trach==['An','Tuấn']

def test_conditional_deadline_keeps_raw_evidence():
    task=WorkItem(ten='A',han='2026-12-10')
    apply_patch(task,ItemChange(id='a',han_dieu_kien='sau khi duyệt 3 ngày'),'2026-12-07','2026-12-07',['msg:a'])
    assert task.han is None and task.han_dieu_kien=='sau khi duyệt 3 ngày'
