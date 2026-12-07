"""High precision validation path for a single, explicit, already-known task.
Anything not exactly covered by the parser goes to the regular checker."""
import re
from open_webui.tracker.evidence import fold, explicit_date
from open_webui.tracker.schema import due_date, WorkItem


def direct_fields(entry, item, readable, items):
    if item is None or len(entry.nguon) != 1 or entry.nguon[0] not in readable:
        return False
    msg = readable[entry.nguon[0]]
    if getattr(msg, 'asks_ai', False) or getattr(msg, 'attachments', None):
        return False
    # No owner changes, rename, lifecycle actions, scope-sensitive free prose, or extra fields.
    if any(getattr(entry, key, None) for key in (
        'giao_cho', 'phu_trach', 'quan_he', 'ly_do_huy', 'go_vuong_mac', 'ket_qua',
        'tiep_theo', 'dau_ra', 'phoi_hop', 'ngay_bat_dau', 'moc_ban_giao', 'han_gio',
        'partial_self', 'vuong_mac', 'han_dieu_kien', 'owner_remove', 'tien_do_pham_vi'
    )):
        return False
    if entry.ten and fold(entry.ten) != fold(item.ten):
        return False
    fields = {}
    for line in (msg.content or '').strip().splitlines():
        if not line.strip():
            continue
        match = re.fullmatch(r'\s*([^:]+):\s*(.+?)\s*', line)
        if not match:
            return False
        key, val = fold(match.group(1)), match.group(2)
        if key not in ('ten viec', 'tien do', 'han hoan thanh', 'han ban giao', 'deadline', 'trang thai') or key in fields:
            return False
        fields[key] = val
    title = fields.get('ten viec')
    if not title or fold(title) != fold(item.ten):
        return False
    if sum(fold(i.ten) == fold(title) for i in items.values()) != 1:
        return False
    # Never fast-confirm completion, cancellation, or an ambiguous status/progress pair.
    status = fields.get('trang thai')
    if status is not None:
        known = {'dang lam': 'dang_lam', 'chua bat dau': 'chua_bat_dau',
                 'bi chan': 'bi_chan', 'tam dung': 'tam_dung'}
        if not entry.trang_thai or known.get(fold(status)) is None or known[fold(status)] != WorkItem._status(entry.trang_thai):
            return False
    elif entry.trang_thai:
        return False
    p = fields.get('tien do')
    if p is not None:
        match = re.fullmatch(r'(100|\d{1,2})\s*%', p)
        if not match or int(match.group(1)) != entry.tien_do or entry.tien_do == 100:
            return False
        if fold(status or '') == 'chua bat dau' and entry.tien_do != 0:
            return False
    elif entry.tien_do is not None:
        return False
    dates = [fields[k] for k in ('han hoan thanh', 'han ban giao', 'deadline') if k in fields]
    if dates:
        if len(dates) != 1 or not entry.han or not explicit_date(dates[0], entry.han):
            return False
    elif entry.han:
        return False
    return bool(p is not None or dates or status)



def extract_group(readable, items, day):
    """No-model path only if EVERY input is an explicit update to a unique known item.
    Mixed batches go through the normal extractor, so no conversational context is lost.
    """
    from open_webui.tracker.schema import ItemChange, StateDelta
    by_id = {i.id: i for i in items if i.id}
    changes = []
    for ref, msg in readable.items():
        if any(getattr(msg, k, None) for k in ('edited', 'deleted', 'parent_id', 'files', 'attachments', 'asks_ai', 'part')):
            return None
        fields = {}
        for line in (msg.content or '').strip().splitlines():
            if not line.strip():
                continue
            match = re.fullmatch(r'\s*([^:]+):\s*(.+?)\s*', line)
            if not match:
                return None
            key = fold(match.group(1))
            if key in fields:
                return None
            fields[key] = match.group(2)
        title = fields.get('ten viec')
        matches = [i for i in items if title and fold(i.ten) == fold(title)]
        if len(matches) != 1 or matches[0].trang_thai == 'hoan_thanh':
            return None
        p = fields.get('tien do')
        percent = re.fullmatch(r'(100|\d{1,2})\s*%', p or '')
        dates = [fields[k] for k in ('han hoan thanh', 'han ban giao', 'deadline') if k in fields]
        status = {'dang lam': 'dang_lam', 'chua bat dau': 'chua_bat_dau',
                  'bi chan': 'bi_chan', 'tam dung': 'tam_dung'}.get(fold(fields.get('trang thai', '')))
        entry = ItemChange(id=matches[0].id, nguon=[ref],
                           tien_do=int(percent.group(1)) if percent else None,
                           han=due_date(dates[0], day) if len(dates) == 1 else None,
                           trang_thai=status)
        if not direct_fields(entry, matches[0], readable, by_id):
            return None
        changes.append(entry)
    return StateDelta(cap_nhat=changes) if changes else None
