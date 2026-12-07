"""Per-proposal event binding. A temporary key is not authority to update a task."""
from open_webui.tracker.evidence import exact_candidates
from open_webui.tracker.schema import PendingItem, new_item_id


def bind_validated_events(news, same_new, dropped, readable, ref_map, day):
    """Preserve independently verified events until reduction; never apply an orphan as a new task."""
    waiting, rejected = [], set()
    for i, entry in enumerate(news):
        if not entry.event_key:
            entry.event_key = f'checked:{i}'
    by_key = {n.event_key: n for n in news}
    for entry in news:
        if id(entry) in dropped:
            continue
        target = same_new.get(id(entry))
        expected = by_key.get(entry.event_target)
        if expected is not None:
            text = '\n'.join(readable[r].content or '' for r in entry.nguon if r in readable)
            prior = [n for n in news if n is not entry and not n.event_target and id(n) not in dropped
                     and any(r in readable and readable[r].created_at <= min(
                         (readable[s].created_at for s in entry.nguon if s in readable), default=-1
                     ) for r in n.nguon)]
            match = exact_candidates(text, [n.ten for n in prior])
            if target is not expected and not (len(match) == 1 and prior[match[0]] is expected):
                target = None
            else:
                target = expected
        if target is not None and id(target) not in dropped and target is not entry and not entry.viec_cu:
            entry.event_target = target.event_key
            continue
        if entry.event_target:
            rejected.add(id(entry))
            waiting.append(PendingItem(
                id=new_item_id(), ten=f'Cập nhật cần xác minh: {entry.ten}'[:200], chua_giao=True,
                tao_luc=day, cap_nhat_luc=day, tin_lien_quan=[ref_map[r] for r in entry.nguon if r in ref_map],
                ly_do='Chưa xác nhận quan hệ với đầu việc gốc',
                chi_tiet=[entry.model_dump_json(exclude_none=True)[:300]],
            ).model_dump())
    return rejected, waiting
