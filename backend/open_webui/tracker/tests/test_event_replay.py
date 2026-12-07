import pytest
from open_webui.tracker.event_log import batch_record,replay_batches,state_hash
from open_webui.tracker.cache import ExtractionCache

def test_replay_checkpoint_then_delta():
    a={'hang_muc':[{'id':'a','ten':'A','tien_do':20}]}
    b={'hang_muc':[{'id':'a','ten':'A','tien_do':70},{'id':'b','ten':'B'}]}
    c={'hang_muc':[{'id':'b','ten':'B'}]}
    r1=batch_record(a,b,[])
    r2=batch_record(b,c,[],state_hash(b))
    assert r2['checkpoint'] is None
    assert replay_batches([r1,r2])==c
    with pytest.raises(ValueError):replay_batches([r2])

def test_cache_isolation():
    cache=ExtractionCache()
    k=cache.key('channel-a','model-v1',[],[],[],[])
    assert k!=cache.key('channel-b','model-v1',[],[],[],[])
    cache.put(k,{'events':[1]})
    cache.get(k)['events'].append(2)
    assert cache.get(k)=={'events':[1]}
