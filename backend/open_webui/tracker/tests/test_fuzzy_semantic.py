from open_webui.tracker.fuzzy import similarity, ranks, source_name_match
from open_webui.tracker.identity import incompatible, candidate_conflict, fuse

def test_typo_candidates_not_identity():
    assert similarity('Hoan thien bao cao Alpha','Hoàn thiện báo cáo Alpha')==1
    assert ranks('Hoan thien bao caoo Alpha',['Triển khai EDR','Hoàn thiện báo cáo Alpha'])[0]==1
    assert fuse('báo cáo Alpha',['triển khai Beta','báo cáo Alpha'],[],1)==[1]
    assert not source_name_match('An','Long và An')

def test_close_opp_codes_are_not_hard_filtered():
    assert not candidate_conflict('OPP_ALPHA26001','OPP_ALPHA2600I')
    assert incompatible('OPP_ALPHA26001','OPP_ALPHA2600I')
    assert incompatible('OPP_ALPHA01','OPP_BETA01')
