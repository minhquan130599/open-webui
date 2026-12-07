"""Stable fingerprint of an event's source version and values; scoped to a task for idempotency."""
import hashlib
import json


def event_id(patch, sources, version):
    fields = ('ten', 'phu_trach', 'trang_thai', 'tien_do', 'han', 'han_gio',
              'vuong_mac', 'go_vuong_mac', 'ngay_bat_dau', 'moc_ban_giao',
              'ket_qua', 'tiep_theo', 'dau_ra', 'phoi_hop', 'ly_do_huy',
              'de_nghi_huy', 'partial_self', 'bao_cao_boi', 'owner_remove', 'han_dieu_kien',
              'tien_do_pham_vi', 'tien_do_do_chinh_xac')
    values = {k: getattr(patch, k, None) for k in fields}
    payload = json.dumps([sorted(set(sources)), version, values], sort_keys=True,
                         ensure_ascii=False, default=str)
    return hashlib.sha256(payload.encode()).hexdigest()



def state_hash(state):
    return hashlib.sha256(json.dumps(state or {},sort_keys=True,ensure_ascii=False,default=str).encode()).hexdigest()


def state_delta(before, after):
    """Top-level fields plus task-level upserts/removals; no need to store whole state every batch."""
    before,after=before or {},after or {}
    old={i['id']:i for i in before.get('hang_muc',[]) if i.get('id')}
    new={i['id']:i for i in after.get('hang_muc',[]) if i.get('id')}
    return {'set':{k:v for k,v in after.items() if k!='hang_muc' and (k not in before or before.get(k)!=v)},
            'remove_keys':[k for k in before if k not in after and k!='hang_muc'],
            'upsert':[v for k,v in new.items() if old.get(k)!=v],
            'remove':[k for k in old if k not in new],
            'order':list(new),
            # Legacy items with no stable ID must not silently disappear.
            'full_items':after.get('hang_muc',[]) if len(new)!=len(after.get('hang_muc',[])) else None}


def replay_delta(before, change):
    out=dict(before or {})
    for key in change['remove_keys']:out.pop(key,None)
    out.update(change['set'])
    if change.get('full_items') is not None:
        out['hang_muc']=change['full_items']
    else:
        items={i['id']:i for i in out.get('hang_muc',[]) if i.get('id')}
        for key in change['remove']:items.pop(key,None)
        items.update({i['id']:i for i in change['upsert']})
        out['hang_muc']=[items[k] for k in change['order']]
    return out


def batch_record(before, after, events, prior_hash=None):
    return {'before_hash':state_hash(before),'after_hash':state_hash(after),
            'checkpoint':before or {} if prior_hash!=state_hash(before) else None,
            'delta':state_delta(before,after),'events':events}


def replay_batches(records):
    state={}
    for record in records:
        if record.get('checkpoint') is not None:state=record['checkpoint']
        if state_hash(state)!=record['before_hash']:
            raise ValueError('Missing or changed event checkpoint')
        state=replay_delta(state,record['delta'])
        if state_hash(state)!=record['after_hash']:
            raise ValueError('Event replay hash mismatch')
    return state
