from open_webui.tracker.coverage import finalize
from open_webui.tracker.structured_parser import Unit
from open_webui.tracker.schema import StateDelta, NewItem

def test_proposal_without_applied_event_goes_to_review():
    u=Unit('m1u1','abc','msg:a','Long làm A')
    d=StateDelta(hang_muc_moi=[NewItem(ten='A',nguon=['m1'],unit_refs=['m1u1'])])
    pending=[];journal=[];counts={}
    finalize(d,[u],'2026-12-07',pending,journal,counts,0)
    assert counts['unit_review']==1 and pending

def test_applied_unit_is_not_retried():
    u=Unit('m1u1','abc','msg:a','Long làm A')
    pending=[];journal=[{'outcome':'applied','unit_ids':['abc']}];counts={}
    finalize(StateDelta(),[u],'2026-12-07',pending,journal,counts,0)
    assert counts['unit_applied']==1 and not pending
