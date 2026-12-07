"""Bounded process cache; only exact same input/state/model namespace may reuse extraction."""
import copy
import hashlib
import json
import time
from collections import OrderedDict

class ExtractionCache:
    def __init__(self, max_entries=64, ttl=300):
        self.entries=OrderedDict()
        self.max_entries=max_entries
        self.ttl=ttl

    def key(self, channel, namespace, messages, refs, ids, revisions):
        return hashlib.sha256(json.dumps([channel,namespace,messages,refs,ids,revisions],
                    ensure_ascii=False,sort_keys=True,default=str).encode()).hexdigest()

    def get(self,key):
        entry=self.entries.get(key)
        if not entry:return None
        when,value=entry
        if time.monotonic()-when>self.ttl:
            self.entries.pop(key,None)
            return None
        self.entries.move_to_end(key)
        return copy.deepcopy(value)

    def put(self,key,value):
        self.entries[key]=(time.monotonic(),copy.deepcopy(value))
        self.entries.move_to_end(key)
        while len(self.entries)>self.max_entries:self.entries.popitem(last=False)


_cache=ExtractionCache()


async def extract_cached(channel, messages, refs, ids, revisions, llm, counts):
    # Opt-in; failover may serve a different model and mutable endpoint aliases cannot safely be cached.
    import os
    namespace=os.getenv('TRACKER_EXTRACTION_CACHE_NAMESPACE','')
    if not namespace:
        return await llm.generate_state_update(messages,refs=refs,item_ids=ids)
    key=_cache.key(channel,namespace,messages,refs,ids,revisions)
    cached=_cache.get(key)
    if cached is not None:
        counts['extraction_cache_hit']=counts.get('extraction_cache_hit',0)+1
        return cached
    result=await llm.generate_state_update(messages,refs=refs,item_ids=ids)
    _cache.put(key,result)
    return result
