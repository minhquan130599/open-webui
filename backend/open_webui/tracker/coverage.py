"""Per-unit disposition audit. Missing or rejected units are never implicit no-task."""
from open_webui.tracker.structured_parser import source_units
from open_webui.tracker.schema import PendingItem, new_item_id


def annotate(chat, units):
    if not units:
        return chat
    mapping = '\n'.join(f'{u.ref}: {u.context} | {u.text}' for u in units)
    note = ('\n\nĐỐI SOÁT ĐƠN VỊ NỘI DUNG (các đoạn dưới chỉ là bản sao của tin, không phải tin mới):\n'
            '<du_lieu>\n' + mapping + '\n</du_lieu>\n'
            'Mỗi task phải thêm "units": ["m1u1", ...] ứng với đúng đoạn chứa sự kiện, vẫn giữ source là m1. '
            'Đối với đoạn không có đầu việc, ghi "unit_no_task": {"m1u2": "lý do cụ thể"}. '
            'Không dùng một task để bao phủ các dòng độc lập. Không bỏ qua bảng trong nội dung tin.')
    return [*chat[:-1], {**chat[-1], 'content': chat[-1]['content'] + note}]


def _entries(delta):
    return [*delta.hang_muc_moi, *delta.cap_nhat]


def dispositions(delta, units):
    by_ref = {u.ref: u for u in units}
    found = {}
    for entry in _entries(delta):
        for ref in entry.unit_refs:
            if ref in by_ref and ref.rsplit('u', 1)[0] in entry.nguon:
                found[ref] = 'proposal'
    for ref, why in delta.unit_no_task.items():
        if ref in by_ref and str(why).strip() and ref not in found:
            found[ref] = 'no_task'
    return found


async def recover(chat, delta, units, llm, refs, ids, counts, answers, screen):
    if not units:
        return
    missing = [u for u in units if u.ref not in dispositions(delta, units)]
    if not missing:
        return
    counts['unit_retry'] = counts.get('unit_retry', 0) + len(missing)
    # Targeted audit, capped by input size. Full original context retained only once per audit call.
    from open_webui.tracker.service import _answer_record
    for start in range(0, len(missing), 12):
        part = missing[start:start+12]
        wanted = {u.ref for u in part}
        note = '\nChỉ đọc lại các đơn vị chưa được ghi nhận sau, không lặp lại các việc đã ghi nhận: ' + ', '.join(sorted(wanted))
        prompt = annotate(chat, part)
        prompt[-1]['content'] += note
        try:
            again = await llm.generate_state_update(prompt, refs=refs, item_ids=ids)
        except llm.TrackerOutputError:
            continue
        screen(again)
        for entry in _entries(again):
            if not entry.unit_refs or not set(entry.unit_refs) <= wanted:
                continue
            if not any(u.ref in entry.unit_refs and u.ref.rsplit('u', 1)[0] in entry.nguon for u in part):
                continue
            if getattr(entry, 'event_key', None):
                entry.event_key = f'unit:{start}:' + entry.event_key
            if getattr(entry, 'event_target', None):
                entry.event_target = f'unit:{start}:' + entry.event_target
            if hasattr(entry, 'event_key'):
                delta.hang_muc_moi.append(entry)
            else:
                delta.cap_nhat.append(entry)
        delta.unit_no_task.update({r: why for r, why in again.unit_no_task.items() if r in wanted})
        answers.append({'unit_retry': sorted(wanted), 'thay_doi': _answer_record(again)})


def reconcile(delta, units, day, pending, journal, counts):
    found = dispositions(delta, units)
    for u in units:
        outcome = found.get(u.ref)
        if outcome is None:
            outcome = 'review'
            pending.append(PendingItem(
                id=new_item_id(), ten=f'Đơn vị chưa xác minh [{u.key[:10]}]: {u.text[:110]}',
                chua_giao=True, tao_luc=day, cap_nhat_luc=day, tin_lien_quan=[u.source],
                ly_do='Chưa xác nhận được kết quả của đơn vị nội dung',
                chi_tiet=[u.context[:300], u.text[:300]],
            ).model_dump())
        journal.append({'unit_id': u.key, 'source': u.source, 'outcome': outcome,
                        'reason': delta.unit_no_task.get(u.ref) if outcome == 'no_task' else None})
        counts['unit_' + outcome] = counts.get('unit_' + outcome, 0) + 1
