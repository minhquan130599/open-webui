"""Deterministic source-versioned field updates shared by tracker inputs."""
from open_webui.tracker.schema import (
    CANCELLED, MAX_DETAILS, VALUE_FIELDS, _add_sources, _mark, _set_status,
    due_date, newer_than, report_details,
)


def apply_patch(item, patch, day, version, sources, *, owner_mode='add'):
    from open_webui.tracker.event_log import event_id
    fingerprint = event_id(patch, sources, version)
    if fingerprint in item.event_ids:
        return False
    def fresh(field):
        return not newer_than(item, field, version)

    def mark(field):
        _mark(item, version, field)
        item.bang_chung[field] = list(dict.fromkeys(sources))

    partial = getattr(patch, 'partial_self', False) and len(item.phu_trach) > 1
    owners = getattr(patch, 'phu_trach', None)
    if owners and fresh('phu_trach') and not partial:
        item.phu_trach = (list(dict.fromkeys([*item.phu_trach, *owners]))
                          if owner_mode == 'add' else list(owners))
        item.chua_giao = False
        for field in ('nhom', 'ben_ngoai', 'doi_nhom'):
            value = getattr(patch, field, None)
            if value:
                setattr(item, field, value)
        links = getattr(patch, 'phu_trach_links', {}) or {}
        item.phu_trach_links = {n: i for n, i in {**item.phu_trach_links, **links}.items()
                               if n in item.phu_trach}
        mark('phu_trach')
    remove = getattr(patch, 'owner_remove', []) or []
    if remove and fresh('phu_trach') and not partial:
        item.phu_trach = [n for n in item.phu_trach if n not in remove]
        item.phu_trach_links = {n:i for n,i in item.phu_trach_links.items() if n in item.phu_trach}
        item.chua_giao = not item.phu_trach
        mark('phu_trach')
    status, progress = getattr(patch, 'trang_thai', None), getattr(patch, 'tien_do', None)
    if partial or getattr(patch, 'tien_do_pham_vi', None) == 'personal':
        person = getattr(patch, 'bao_cao_boi', None)
        if person and version >= item.ket_qua_ca_nhan.get(person, {}).get('version', ''):
            item.ket_qua_ca_nhan[person] = {'status': status, 'progress': progress,
                                          'version': version, 'source': list(sources)}
    else:
        if status and status.lower() not in CANCELLED and fresh('trang_thai'):
            _set_status(item, status, day)
            mark('trang_thai')
        if progress is not None and fresh('tien_do'):
            item.tien_do = progress
            item.tien_do_pham_vi = 'task'
            item.tien_do_do_chinh_xac = getattr(patch, 'tien_do_do_chinh_xac', None)
            mark('tien_do')
    due = due_date(getattr(patch, 'han', None), day)
    hour = getattr(patch, 'han_gio', None)
    if fresh('han') and (due or (hour and item.han)):
        if due and due != item.han:
            item.han_gio = None
        if due:
            item.han = due
        if hour:
            item.han_gio = hour
        mark('han')
    condition = getattr(patch, 'han_dieu_kien', None)
    if condition and fresh('han'):
        item.han_dieu_kien = condition
        if not due:
            item.han, item.han_gio = None, None
        mark('han')
    elif due and fresh('han'):
        item.han_dieu_kien = None
    blocker = getattr(patch, 'vuong_mac', None)
    if fresh('vuong_mac'):
        if blocker:
            item.vuong_mac = blocker
            mark('vuong_mac')
        elif getattr(patch, 'go_vuong_mac', False):
            item.vuong_mac = None
            mark('vuong_mac')
    start = due_date(getattr(patch, 'ngay_bat_dau', None), day)
    if start and fresh('ngay_bat_dau'):
        item.ngay_bat_dau = start
        mark('ngay_bat_dau')
    milestones = getattr(patch, 'moc_ban_giao', None)
    if milestones and fresh('moc_ban_giao'):
        by_name = {str(m.get('title', '')).casefold(): m for m in item.moc_ban_giao if isinstance(m, dict)}
        for m in milestones:
            if isinstance(m, dict) and m.get('title') and due_date(m.get('date'), day):
                by_name[str(m['title']).casefold()] = {'title': m['title'], 'date': due_date(m['date'], day)}
        item.moc_ban_giao = list(by_name.values())
        mark('moc_ban_giao')
    item.chi_tiet = report_details(item.chi_tiet, day, getattr(patch, 'ket_qua', None),
                                 getattr(patch, 'tiep_theo', None), getattr(patch, 'phoi_hop', None),
                                 getattr(patch, 'dau_ra', None))
    item.nguon = _add_sources(item.nguon, list(sources))
    item.cap_nhat_luc = max(item.cap_nhat_luc or '', day)
    item.event_ids = list(dict.fromkeys([*item.event_ids, fingerprint]))[-512:]
    return True


def merge_items(keep, drop):
    """Merge only after identity is confirmed; explicit clears and zero are real values."""
    keep.nguon = _add_sources(keep.nguon, drop.nguon)
    keep.chi_tiet = list(dict.fromkeys([*keep.chi_tiet, *drop.chi_tiet]))[-MAX_DETAILS:]
    for field in (*VALUE_FIELDS, 'ngay_bat_dau', 'moc_ban_giao'):
        before, after = keep.moc.get(field, ''), drop.moc.get(field, '')
        value = getattr(drop, field)
        if (after and after > before) or (not before and getattr(keep, field) in (None, '', []) and value not in (None, '', [])):
            setattr(keep, field, value)
            if after:
                keep.moc[field] = after
            keep.bang_chung[field] = list(drop.bang_chung.get(field, drop.nguon))
            if field == 'han':
                keep.han_gio = drop.han_gio
                keep.han_dieu_kien = drop.han_dieu_kien
            elif field == 'tien_do':
                keep.tien_do_pham_vi = drop.tien_do_pham_vi
                keep.tien_do_do_chinh_xac = drop.tien_do_do_chinh_xac
            elif field == 'trang_thai':
                keep.hoan_thanh_luc = drop.hoan_thanh_luc
            elif field == 'phu_trach':
                keep.phu_trach_links = dict(drop.phu_trach_links)
                keep.phu_trach_ids = list(drop.phu_trach_ids)
                keep.chua_giao, keep.nhom = drop.chua_giao, drop.nhom
                keep.ben_ngoai, keep.doi_nhom = list(drop.ben_ngoai), list(drop.doi_nhom)
    for person, info in drop.ket_qua_ca_nhan.items():
        if info.get('version', '') >= keep.ket_qua_ca_nhan.get(person, {}).get('version', ''):
            keep.ket_qua_ca_nhan[person] = info
    keep.event_ids = list(dict.fromkeys([*keep.event_ids, *drop.event_ids]))[-512:]
    keep.cap_nhat_luc = max(keep.cap_nhat_luc or '', drop.cap_nhat_luc or '') or None
