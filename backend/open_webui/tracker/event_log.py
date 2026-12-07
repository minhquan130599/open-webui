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
