"""Per-unit disposition audit. Missing or rejected units are never implicit no-task."""
from open_webui.tracker.structured_parser import source_units
from open_webui.tracker.schema import PendingItem, new_item_id


def annotate(chat, units, *, focused=False):
    if not units:
        return chat
    from open_webui.tracker.prompts import format_time, get_tz
    from open_webui.tracker.config import TRACKER_TIMEZONE
    original = chat[-1]['content']
    header, sep, body = original.partition('TIN NHẮN MỚI:\n')
    note = ('\n\nĐỐI SOÁT ĐƠN VỊ NỘI DUNG: mã m1u1 là một đoạn của tin m1, không phải tin mới. '
            'Mỗi task thêm "units": ["m1u1", ...] ứng với đúng đoạn chứa sự kiện, source vẫn là m1. '
            'Đoạn không có đầu việc phải ghi "unit_no_task": {"m1u2": "lý do cụ thể"}. '
            'Không dùng một task để bao phủ các dòng độc lập; giữ người phụ trách từ tiêu đề.')
    if focused and sep:
        # Preserve the current item list and exact source metadata; omit unrelated message bodies.
        tz = get_tz(TRACKER_TIMEZONE)
        mapping = '\n'.join(f'[{u.ref.rsplit("u", 1)[0]}] {format_time(u.sent_ns, tz)} {u.sender}'
                            f' [{u.ref}] {u.context}\n{u.text}' for u in units)
        text = header + sep + '<du_lieu>\n' + mapping + '\n</du_lieu>' + note
    elif sep:
        # Mark source spans in-place instead of duplicating entire messages in the prompt.
        cursor = 0
        missing = []
        for u in units:
            at = body.find(u.text, cursor)
            if at < 0:
                missing.append(u)
                continue
            marker = f'[{u.ref}] '
            body = body[:at] + marker + body[at:]
            cursor = at + len(marker) + len(u.text)
        text = header + sep + body + note
        if missing:
            text += '\nĐoạn chưa gắn mã: <du_lieu>\n' + '\n'.join(f'[{u.ref}] {u.context} {u.text}' for u in missing) + '\n</du_lieu>'
    else:
        text = original + note + '\n<du_lieu>\n' + '\n'.join(f'[{u.ref}] {u.text}' for u in units) + '\n</du_lieu>'
    return [*chat[:-1], {**chat[-1], 'content': text}]


def _entries(delta):
    return [*delta.hang_muc_moi, *delta.cap_nhat]


def dispositions(delta, units):
    by_ref = {u.ref: u for u in units}
    found = {}
    for entry in _entries(delta):
        for ref in entry.unit_refs:
            if ref in by_ref and (ref in entry.nguon or ref.rsplit('u', 1)[0] in entry.nguon):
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
        prompt = annotate(chat, part, focused=True)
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



def scope_sources(delta, units, readable, ref_map, ref_sources, ref_days, ref_versions):
    """Give the checker/owner resolver only the unit's own text plus structural context.
    Original sources stay available for conversational context and legacy answers.
    """
    from dataclasses import replace
    valid = {u.ref: u for u in units}
    for u in units:
        parent = u.ref.rsplit('u', 1)[0]
        if parent not in readable or parent not in ref_sources:
            continue
        text = '\n'.join(x for x in (u.context, u.text) if x)
        readable[u.ref] = replace(readable[parent], content=text, attachments=[])
        ref_map[u.ref] = ref_map[parent]
        # Tags from other bullets cannot authorize an owner in this unit.
        from open_webui.tracker.assign import tagged_ids
        ref_sources[u.ref] = replace(ref_sources[parent], text=text, tagged=tagged_ids(text))
        ref_days[u.ref] = ref_days[parent]
        if parent in ref_versions:
            ref_versions[u.ref] = ref_versions[parent]
    for entry in _entries(delta):
        aliases = [r for r in entry.unit_refs if r in valid and r in readable and r.rsplit('u', 1)[0] in entry.nguon]
        parents = {r.rsplit('u', 1)[0] for r in aliases}
        if aliases:
            entry.nguon = list(dict.fromkeys([*aliases, *(r for r in entry.nguon if r not in parents)]))



def finalize(delta, units, day, pending, journal, counts, journal_start):
    """Audit after the reducer, not just after a proposal appeared in JSON."""
    applied = {key for event in journal[journal_start:] if event.get('outcome') == 'applied'
               for key in event.get('unit_ids', [])}
    dispositions_now = dispositions(delta, units)
    for unit in units:
        if unit.key in applied:
            outcome = 'applied'
        elif dispositions_now.get(unit.ref) == 'no_task':
            outcome = 'no_task'
        else:
            outcome = 'review'
            pending.append(PendingItem(id=new_item_id(), ten=f'Đơn vị cần xác minh [{unit.key[:10]}]: {unit.text[:100]}',
                chua_giao=True,tao_luc=day,cap_nhat_luc=day,tin_lien_quan=[unit.source],
                ly_do='Chưa có sự kiện được áp dụng cho đơn vị này',chi_tiet=[unit.context[:300],unit.text[:300]]).model_dump())
        journal.append({'unit_id':unit.key,'source':unit.source,'outcome':outcome,
                        'reason':delta.unit_no_task.get(unit.ref) if outcome=='no_task' else None})
        counts['unit_'+outcome]=counts.get('unit_'+outcome,0)+1
