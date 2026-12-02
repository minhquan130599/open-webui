"""A second, narrow look at what the update model proposes from messages, before anything is applied.

The update call reads many messages and the whole list of items at once; a wrong owner, deadline, status or a
change made to the wrong item is costly. Each proposed work item (new, or a change to a listed item) is asked about
alone: the source messages, the item it would change, and the values proposed, one by one. The model says for each
value whether the message states exactly that. Code applies only what is confirmed:

- a value not confirmed (owner, deadline, status, progress, new name) is not applied (left empty / unchanged);
- a change the model cannot confirm is about that item is not applied to it: with a name it becomes new work, without
  one it waits for a manager (the waiting list), so an item is never overwritten by a message about something else;
- new work the model says the messages do not give waits for a manager instead of entering the progress.

What a message means stays the model's call; code only reads the yes / no answers. Nothing is matched by words.
"""

import asyncio
import datetime
import logging
from typing import Optional

from open_webui.tracker import llm
from open_webui.tracker.schema import STATUSES, NewItem, PendingItem, new_item_id

log = logging.getLogger(__name__)

CHECK_PARALLEL = 4
CHECK_MAX = 30  # per update call; more than this is left as proposed (logged)
MESSAGE_CHARS = 2500
DETAIL_LINES = 4  # of the item a change is written on, so the model sees what the item covers, not only its name

STATUS_WORDS = {
    'chua_bat_dau': 'chưa bắt đầu', 'dang_lam': 'đang làm', 'bi_chan': 'bị chặn', 'tam_dung': 'tạm dừng',
    'hoan_thanh': 'hoàn thành', 'cancelled': 'hủy', 'canceled': 'hủy', 'huy': 'hủy',
}

CHECK_PROMPT = """Tin nhắn trong kênh dự án "{channel}":
<du_lieu>
{messages}
</du_lieu>
{target}Một trợ lý đã đọc tin trên và đề xuất:
{proposal}
Đối chiếu từng mục với nghĩa của tin, không đòi trùng chữ ("Đang vướng" là bị chặn, "đã xong" là hoàn thành). Ghi true
khi tin nói như vậy hoặc người đọc bình thường hiểu ngay ra như vậy; chỉ ghi false khi tin không nhắc gì tới điều đó
hoặc nói khác hẳn. Không đòi tin nói đủ từng chi tiết.
- Việc: người dùng thường nhờ trợ lý AI (Knight) ghi việc vào kế hoạch ("Knight tạo task…", "bổ sung đầu việc…", "cập
  nhật việc X đã hoàn thành"): đó vẫn là việc của người, như khi họ tự viết ra. Chỉ không phải việc khi tin nhờ trợ lý
  AI tự làm một việc của nó (liệt kê, thống kê, đọc / xóa tệp, giải thích) hoặc sửa dữ liệu chung (đổi hạn hàng loạt,
  đổi tên khách hàng trong các việc), không có việc nào của người.
- Đổi tên chỉ đúng khi tin nói rõ vẫn là việc đó được gọi tên khác; bước tiếp theo hay một việc khác của cùng dự
  án là việc mới (cung_viec false), không phải đổi tên.
- Cùng việc: cùng một việc của cùng đối tượng, dù tin viết tên khác (viết gọn, gọi theo nội dung, theo mã của chính
  việc đó hay một phần của nó); so cả với chi tiết và vướng mắc của việc đang có (tin báo điều vướng mắc đang chờ đã xảy ra là tin về việc đó). Cùng loại việc nhưng khác đối tượng (khách hàng,
  mã, dự án, tỉnh, đợt khác: "phỏng vấn PH01" và "phỏng vấn PH02") là hai việc khác nhau. Một việc chỉ được nhắc trong
  tên việc đang có ("cài đặt phần mềm X" với việc "kiểm tra hiệu năng sau khi cài X"), hay bước trước / tiền đề của
  nó, là việc khác.
- Người phụ trách là người được giao làm chính việc này (hoặc người gửi tự nhận / tự báo việc của mình); người được
  hỏi ý kiến, được báo cáo, người liên hệ phía khách hàng, khách hàng hay bên ngoài mà việc đang chờ ("chờ VTB lên
  lịch"), trợ lý AI không phải người phụ trách. Tin nêu tên người kèm nhóm ("PIC: Nam team SOC") thì người phụ
  trách là người đó; ghi cả nhóm là sai. Người và hạn phải gắn với chính việc
  này trong câu, không phải của một việc khác được nhắc trong cùng tin.
- Hạn là lúc việc phải xong, không phải ngày gửi tin hay ngày bắt đầu. Việc diễn ra vào một lúc định sẵn (phỏng vấn,
  họp, gặp khách, dự đào tạo) thì lúc đó là hạn. Khi phần còn lại của việc được dời sang ngày mới, ngày mới là hạn.
  Tin là danh sách việc của một ngày ("To do list 30/11", "việc hôm nay") thì hạn là ngày đó.
- Vướng mắc chỉ đúng khi tin nói việc bị chặn hoặc phải chờ điều đó; lời nhắc hay đề nghị ai đó xem lại, cập nhật,
  bổ sung là việc phải làm, không phải vướng mắc.
- Trạng thái và tiến độ chỉ đúng khi tin báo như vậy. Việc vừa được giao hay đề nghị mà tin không nói đã bắt đầu là
  "chưa bắt đầu", không phải "đang làm". Bước trong kế hoạch mà ngày làm còn sau ngày gửi tin là
  "chưa bắt đầu". Tin ghi trạng thái và % mâu thuẫn nhau ("Chưa bắt đầu - 100%") thì theo con số: 100% là hoàn
  thành, 0% là chưa bắt đầu, ở giữa là đang làm.
Trả về đúng một JSON chỉ với các mục có trong đề xuất, viết lý do trước rồi mới trả lời từng mục đúng theo lý do đó:
{{"ly_do": "một câu", {keys}}}"""

KEY_HELP = {
    'la_viec': '"la_viec": true|false (tin giao hoặc ghi nhận việc này cho người, kể cả qua trợ lý AI)',
    'cung_viec': '"cung_viec": true|false (tin nói về chính việc đang có ở trên)',
    'ten_moi': '"ten_moi": "tên việc riêng chép đúng như trong tin, bỏ phần báo trạng thái (Đã hoàn thành…)" hoặc null',
    'trang_thai_dung': '"trang_thai_dung": "chua_bat_dau|dang_lam|bi_chan|tam_dung|hoan_thanh" hoặc null (trạng thái tin nói về việc này)',
    'ten': '"ten": true|false',
    'nguoi': '"nguoi": true|false',
    'han': '"han": true|false',
    'trang_thai': '"trang_thai": true|false',
    'tien_do': '"tien_do": true|false',
    'go_vuong': '"go_vuong": true|false',
    'vuong_mac': '"vuong_mac": true|false',
    'nguoi_ten': '"nguoi_ten": ["tên người làm chép đúng như trong tin"] hoặc []',
}


def _owner_text(assignment, sender: str) -> Optional[str]:
    if assignment is None:
        return None
    kind = assignment.kieu
    if kind == 'tu_nhan':
        return f'{sender} (người gửi tự nhận / tự báo việc của mình)'
    if kind == 'ca_nhom':
        return 'cả nhóm trong kênh'
    if kind == 'chuc_vu' and assignment.chuc_vu:
        return f'nhóm / chức vụ {assignment.chuc_vu}'
    if kind == 'ten' and (assignment.ten or assignment.ben_ngoai):
        return ', '.join([*assignment.ten, *assignment.ben_ngoai])
    return None


def _due_text(han: Optional[str], han_gio: Optional[str]) -> Optional[str]:
    if not han:
        return None
    try:
        day = datetime.date.fromisoformat(han).strftime('%d/%m/%Y')
    except ValueError:
        day = han
    return day + (f' {han_gio}' if han_gio else '')


def _message_block(refs: list[str], readable: dict) -> str:
    from open_webui.tracker.config import TRACKER_TIMEZONE
    from open_webui.tracker.prompts import format_time, get_tz

    tz = get_tz(TRACKER_TIMEZONE)
    lines = []
    for ref in refs:
        m = readable[ref]
        text = '\n'.join([m.content or '', *m.attachments])
        text = text[:MESSAGE_CHARS] + ('…' if len(text) > MESSAGE_CHARS else '')
        lines.append(f'[{ref}] {format_time(m.created_at, tz)} {m.user_name}: {text}')
    return '\n'.join(lines)


def _confirmed(answer: dict, key: str) -> bool:
    value = answer.get(key)
    return value is True or str(value).strip().lower() == 'true'


def _denied(answer: dict, key: str) -> bool:
    value = answer.get(key)
    return value is False or str(value).strip().lower() == 'false'


def _answer_schema(keys: list[str]) -> dict:
    """The answer as a JSON schema: ly_do, then exactly the keys asked. Without it the model once wrote
    "trang_thati" for "trang_thai", and a cancelling it had confirmed was dropped as not confirmed. The reason comes
    first: written after the answers, it once said "two different pieces of work" next to cung_viec true
    (vncert26105 M6)."""
    kinds = {'ten_moi': {'type': ['string', 'null']}, 'nguoi_ten': {'type': 'array', 'items': {'type': 'string'}},
             'trang_thai_dung': {'anyOf': [{'type': 'string', 'enum': list(STATUSES)}, {'type': 'null'}]}}
    fields = {'ly_do': {'type': 'string'}}
    fields.update({k: kinds.get(k, {'type': 'boolean'}) for k in keys})
    return {'type': 'object', 'properties': fields, 'required': list(fields), 'additionalProperties': False}


async def _ask(prompt: str, keys: list[str]) -> Optional[dict]:
    messages = [{'role': 'user', 'content': prompt}]
    try:
        reply = await llm.generate_text(messages, max_tokens=400, purpose='tracker_check',
                                        json_schema=_answer_schema(keys))
        answer = llm.extract_json(reply)
        return answer if isinstance(answer, dict) else None
    except Exception as error:
        log.info('Tracker check failed: %s', error)
        return None


def _questions(entry, item, sender: str, siblings: tuple = ()) -> tuple[list[str], list[str]]:
    """The proposal lines and the answer keys for one proposed new item (item None) or change. siblings: the names
    of the new work proposed from the same messages (a change about other work is not that work again)."""
    lines, keys = [], []
    if item is None:
        lines.append(f'- Việc: {entry.ten}  → la_viec')
        keys.append('la_viec')
    else:
        lines.append('- Tin này cập nhật việc đang có ở trên  → cung_viec')
        keys.append('cung_viec')
        if entry.ten and entry.ten.strip() != item.ten.strip():
            lines.append(f'- Việc đó đổi tên thành: {entry.ten}  → ten')
            keys.append('ten')
        else:
            # Without a name of its own, a change about other work could only wait; the message may name that work
            # (a row of a plan table): the model copies the name, code checks it is written there.
            # vncert26105 M8: the new work was proposed, and the same sentence came back here as more new work.
            already = ('; tin này đã được ghi cho các việc: ' + '; '.join(f'"{n}"' for n in siblings)
                       + ' (không chép lại các việc đó, ghi null)') if siblings else ''
            lines.append('- Nếu tin không nói về việc đang có mà nêu một việc riêng (ví dụ một dòng trong bảng kế '
                         f'hoạch): tên việc đó, chép đúng như trong tin{already}  → ten_moi')
            keys.append('ten_moi')
    owners = _owner_text(entry.giao_cho, sender)
    if owners:
        replace = item is not None and entry.giao_cho is not None and entry.giao_cho.thay_the
        lines.append(f'- Người phụ trách{" (thay người cũ)" if replace else ""}: {owners}  → nguoi')
        keys.append('nguoi')
        if entry.giao_cho.kieu in ('chuc_vu', 'ca_nhom'):
            # vncert26105 M4 "PIC: Quyết team EDR" given to the team "EDR": the model names the person, code checks
            # the name is written in the message.
            lines.append('- Tên người làm việc này nếu tin có nêu: tên riêng ở nhãn PIC / người phụ trách, hay tên riêng '
                         'đứng trước nhóm của họ ("PIC: Long team SOC" là Long), [] khi tin chỉ nêu nhóm  → nguoi_ten')
            keys.append('nguoi_ten')
    due = _due_text(entry.han, entry.han_gio)
    if due:
        lines.append(f'- Hạn: {due}  → han')
        keys.append('han')
    if entry.trang_thai:
        lines.append(f'- Trạng thái: {STATUS_WORDS.get(entry.trang_thai, entry.trang_thai)}  → trang_thai')
        keys.append('trang_thai')
    if entry.trang_thai or item is None:
        # cahn26124 M7: "Đã hoàn thành chia 160 nhóm" proposed as "đang làm"; the check said no, and the item was
        # left not started. The status the message gives is asked for, and applied when it differs.
        lines.append('- Trạng thái tin nói về việc này (khi khác đề xuất hoặc đề xuất không ghi), null nếu tin không '
                     'nói  → trang_thai_dung')
        keys.append('trang_thai_dung')
    if entry.tien_do is not None:
        lines.append(f'- Tiến độ: {entry.tien_do}%  → tien_do')
        keys.append('tien_do')
    if entry.vuong_mac:
        lines.append(f'- Vướng mắc: {entry.vuong_mac}  → vuong_mac')
        keys.append('vuong_mac')
    # A blocker cleared is not asked about on its own: once the change is confirmed to be about this item, the update
    # model's reading stands (a stale blocker left forever does more harm than one cleared a little early).
    return lines, keys


def _named_in(name, refs: list[str], readable: dict) -> Optional[str]:
    """The name the model copied for other work, kept only when it is written in the source messages (accents, case
    and punctuation aside)."""
    from open_webui.tracker.schema import normalize_key

    name = ' '.join(str(name or '').split())
    if not name or name.lower() in ('null', 'none'):
        return None
    folded = ' ' + ' '.join(normalize_key('\n'.join([readable[r].content or '', *readable[r].attachments])) for r in refs) + ' '
    key = normalize_key(name)
    return name[:200] if key and f' {key} ' in folded else None


def _named_people(entry, answer: dict, keys: list[str], refs: list[str], readable: dict, counts: dict) -> None:
    """Work given to a team or everyone while the message names who does it: those people (each name must be
    written in the source messages), the team kept as the group they were named in."""
    if 'nguoi_ten' not in keys or entry.giao_cho is None:
        return
    names = answer.get('nguoi_ten')
    names = [n for n in (_named_in(n, refs, readable) for n in (names if isinstance(names, list) else [])) if n]
    if names:
        role = entry.giao_cho.chuc_vu if entry.giao_cho.kieu == 'chuc_vu' else None
        entry.giao_cho = entry.giao_cho.model_copy(update={'kieu': 'ten', 'ten': names, 'chuc_vu': role})
        answer['nguoi'] = True  # the people the message names: the owner is confirmed as them
        counts['kiem_tra_nguoi_cu_the'] = counts.get('kiem_tra_nguoi_cu_the', 0) + 1


def _drop_unconfirmed(entry, answer: dict, keys: list[str], counts: dict) -> None:
    dropped = []
    if 'nguoi' in keys and not _confirmed(answer, 'nguoi'):
        entry.giao_cho = None
        if isinstance(entry, NewItem):
            entry.phu_trach = []
        dropped.append('nguoi')
    if 'han' in keys and not _confirmed(answer, 'han'):
        entry.han, entry.han_gio = None, None
        dropped.append('han')
    if 'trang_thai' in keys and not _confirmed(answer, 'trang_thai'):
        entry.trang_thai = None
        dropped.append('trang_thai')
    stated = answer.get('trang_thai_dung') if 'trang_thai_dung' in keys else None
    if stated in STATUSES and entry.trang_thai is None:
        # Applied only where no proposed status stands (not proposed, or not confirmed): a confirmed one (a
        # cancelling included) is never replaced.
        entry.trang_thai = stated
        counts['kiem_tra_sua_trang_thai'] = counts.get('kiem_tra_sua_trang_thai', 0) + 1
    if 'tien_do' in keys and not _confirmed(answer, 'tien_do'):
        entry.tien_do = None
        dropped.append('tien_do')
    if 'go_vuong' in keys and not _confirmed(answer, 'go_vuong'):
        entry.go_vuong_mac = False
        dropped.append('go_vuong')
    if 'vuong_mac' in keys and not _confirmed(answer, 'vuong_mac'):
        entry.vuong_mac = None
        dropped.append('vuong_mac')
    if 'ten' in keys and not _confirmed(answer, 'ten'):
        entry.ten = None
        dropped.append('ten')
    for key in dropped:
        counts[f'kiem_tra_bo_{key}'] = counts.get(f'kiem_tra_bo_{key}', 0) + 1


def _waiting(title: str, refs: list[str], ref_map: dict, day: str, reason: str, owners: list[str],
             due: Optional[str] = None, details: Optional[list[str]] = None) -> dict:
    return PendingItem(
        id=new_item_id(), ten=title[:200], chua_giao=True, tao_luc=day, cap_nhat_luc=day, han=due, chi_tiet=details or [],
        tin_lien_quan=[ref_map[r] for r in refs if r in ref_map], phu_trach_doc_duoc=owners, ly_do=reason[:300],
    ).model_dump()


async def check_delta(
    channel: str, delta, readable: dict, ref_map: dict, items_by_id: dict, day: str, counts: dict, answers: list,
) -> list[dict]:
    """Ask about each proposed new item and change (see the module doc) and keep only what is confirmed.
    readable: ref -> PromptMessage of the messages read in this call. Returns waiting-list entries."""
    todo = []
    for new in delta.hang_muc_moi:
        if new.viec_cu:  # a closed item done again / reopened: apply_delta decides from the relation
            continue
        todo.append((new, None))
    kept_changes = []
    for change in delta.cap_nhat:
        item = items_by_id.get(change.id)
        if item is None:
            kept_changes.append(change)
            continue
        refs = [r for r in change.nguon if r in readable] or list(readable)
        renamed = change.ten and change.ten.strip() != item.ten.strip()
        if renamed and _named_in(change.ten, refs, readable) and not _named_in(item.ten, refs, readable):
            # The message names other work and never the item's own name: a task of its own (cat-lạng-sơn: "Hoàn
            # thiện BCNCKT…, hạn 4/12" written as a rename of "Phối hợp PA05 rà soát…" made that item disappear).
            # Checked below as new work; a duplicate is less harm than another item's deadline overwritten.
            new = NewItem(
                ten=change.ten, han=change.han, han_gio=change.han_gio, trang_thai=change.trang_thai,
                tien_do=change.tien_do, vuong_mac=change.vuong_mac, nguon=list(change.nguon), giao_cho=change.giao_cho,
            )
            delta.hang_muc_moi.append(new)
            todo.append((new, None))
            counts['doi_ten_thanh_viec_moi'] = counts.get('doi_ten_thanh_viec_moi', 0) + 1
            continue
        kept_changes.append(change)
        todo.append((change, item))
    delta.cap_nhat = kept_changes
    if len(todo) > CHECK_MAX:
        log.warning('Tracker check: %d proposals in %s, only %d checked', len(todo), channel, CHECK_MAX)
        counts['kiem_tra_bo_qua'] = counts.get('kiem_tra_bo_qua', 0) + len(todo) - CHECK_MAX
        todo = todo[:CHECK_MAX]
    if not todo:
        return []
    semaphore = asyncio.Semaphore(CHECK_PARALLEL)
    record: list[dict] = []

    async def one(entry, item):
        refs = [r for r in entry.nguon if r in readable] or list(readable)
        sender = readable[refs[0]].user_name if refs else ''
        # What else the same message records: its new work and the other items it changes (cahn26124 M7: the item
        # "Hoàn thành chia 160 nhóm" was updated, and the same sentence came back as new work from another change).
        siblings = () if item is None else tuple(dict.fromkeys(
            [n.ten for n in delta.hang_muc_moi if set(n.nguon) & set(refs)]
            + [items_by_id[c.id].ten for c in delta.cap_nhat
               if c is not entry and c.id != item.id and c.id in items_by_id and set(c.nguon) & set(refs)]))
        lines, keys = _questions(entry, item, sender, siblings)
        target = ''
        if item is not None:
            details = ''.join(f'\n  · {d}' for d in (item.chi_tiet or [])[:DETAIL_LINES])
            target = (f'Việc đang có: {item.ten} | phụ trách: {", ".join(item.phu_trach) or "-"} | hạn: '
                      f'{_due_text(item.han, item.han_gio) or "-"} | trạng thái: {STATUS_WORDS.get(item.trang_thai, item.trang_thai)}'
                      f' | tiến độ: {item.tien_do if item.tien_do is not None else "-"}'
                      f'{" | vướng mắc: " + item.vuong_mac if item.vuong_mac else ""}'
                      f'{" | chi tiết:" + details if details else ""}\n')
        prompt = CHECK_PROMPT.format(channel=channel, messages=_message_block(refs, readable), target=target,
                                     proposal='\n'.join(lines), keys=', '.join(KEY_HELP[k] for k in keys))
        async with semaphore:
            answer = await _ask(prompt, keys)
        return entry, item, refs, keys, answer

    def note(entry, item, refs, answer) -> bool:
        """Count the check and keep it in the record; False when its answer could not be read."""
        counts['kiem_tra'] = counts.get('kiem_tra', 0) + 1
        if answer is None:
            # The check could not be read: the proposal stays as the update model gave it (counted, shown in the
            # record), so a model outage does not stop the channel.
            counts['kiem_tra_loi'] = counts.get('kiem_tra_loi', 0) + 1
            record.append({'de_xuat': entry.ten or (item.ten if item else ''), 'loi': 'không đọc được câu trả lời'})
            return False
        record.append({'viec': item.id if item else None, 'de_xuat': entry.ten, 'nguon': refs, 'tra_loi': answer})
        return True

    pending: list[dict] = []
    drop_new, drop_changes, become_new = set(), set(), []
    recorded: set = set()  # messages with a confirmed change
    unclear: dict[tuple, list] = {}  # source messages -> the items they might change (one waiting entry per message)

    def settle_new(entry, refs, keys, answer) -> None:
        if _denied(answer, 'la_viec'):
            drop_new.add(id(entry))
            owners = list(entry.giao_cho.ten) if entry.giao_cho else []
            why = str(answer.get('ly_do') or '')[:200]
            pending.append(_waiting(entry.ten, refs, ref_map, day, f'Kiểm tra lại: tin không giao việc này ({why})', owners))
            counts['kiem_tra_khong_phai_viec'] = counts.get('kiem_tra_khong_phai_viec', 0) + 1
            return
        _named_people(entry, answer, keys, refs, readable, counts)
        _drop_unconfirmed(entry, answer, keys, counts)

    for entry, item, refs, keys, answer in await asyncio.gather(*(one(entry, item) for entry, item in todo)):
        if not note(entry, item, refs, answer):
            continue
        if item is None:
            settle_new(entry, refs, keys, answer)
            continue
        if not _confirmed(answer, 'cung_viec'):
            drop_changes.add(id(entry))
            title = entry.ten if entry.ten and entry.ten.strip() != item.ten.strip() else None
            if not title and _denied(answer, 'cung_viec'):
                title = _named_in(answer.get('ten_moi'), refs, readable)
                from open_webui.tracker.schema import normalize_key

                if title and normalize_key(title) in {normalize_key(n.ten) for n in delta.hang_muc_moi}:
                    title = None  # the same work is already proposed as new
            if title and _denied(answer, 'cung_viec'):
                # Other work than the item it was written on: new work. Its values were judged against the wrong
                # item, so it is checked again below as the new work it is.
                become_new.append(NewItem(
                    ten=title, han=entry.han, han_gio=entry.han_gio, trang_thai=entry.trang_thai, tien_do=entry.tien_do,
                    vuong_mac=entry.vuong_mac, nguon=list(entry.nguon), giao_cho=entry.giao_cho,
                    ket_qua=entry.ket_qua, tiep_theo=entry.tiep_theo, dau_ra=entry.dau_ra, phoi_hop=list(entry.phoi_hop),
                ))
                counts['kiem_tra_tach_viec_moi'] = counts.get('kiem_tra_tach_viec_moi', 0) + 1
            else:
                owners = list(entry.giao_cho.ten) if entry.giao_cho else []
                unclear.setdefault(tuple(refs), []).append((item.ten, str(answer.get('ly_do') or '')[:160], owners,
                                                             _denied(answer, 'cung_viec')))
                counts['kiem_tra_khong_ro_viec'] = counts.get('kiem_tra_khong_ro_viec', 0) + 1
            continue
        _named_people(entry, answer, keys, refs, readable, counts)
        _drop_unconfirmed(entry, answer, keys, counts)
        recorded.update(refs)

    # Work split off a wrong item, asked about as new work.
    for entry, item, refs, keys, answer in await asyncio.gather(*(one(new, None) for new in become_new)):
        if note(entry, item, refs, answer):
            settle_new(entry, refs, keys, answer)

    # Changes not surely about their item: one waiting entry per message, naming the items it might change.
    kept_new = [n for n in [*delta.hang_muc_moi, *become_new] if id(n) not in drop_new]
    recorded.update(r for n in kept_new for r in n.nguon)
    for refs, guesses in unclear.items():
        if refs and set(refs) <= recorded and all(denied for *_, denied in guesses):
            # The check says the message is not about these items, and what the message does say is recorded
            # (vncert26105 M8: its new work was kept; "may update the perf check" only made a waiting entry nobody
            # could act on).
            counts['kiem_tra_bo_khong_ro'] = counts.get('kiem_tra_bo_khong_ro', 0) + 1
            continue
        text = ' '.join((readable[refs[0]].content or '').split())[:300] if refs else ''
        names = '; '.join(f'"{name}"' for name, *_ in guesses)
        reasons = ' | '.join(why for _, why, *_ in guesses if why)
        owners = list(dict.fromkeys(o for _, _, people, _ in guesses for o in people))
        # Named after the items; the message itself goes in the details.
        pending.append(_waiting(f'Có thể cập nhật {names}', list(refs), ref_map, day,
                                f'Kiểm tra lại: chưa chắc tin nói về việc này ({reasons})', owners,
                                details=[f'Tin: {text}'] if text else None))

    delta.hang_muc_moi = [n for n in [*delta.hang_muc_moi, *become_new] if id(n) not in drop_new]
    delta.cap_nhat = [c for c in delta.cap_nhat if id(c) not in drop_changes]
    answers.append({'kiem_tra': record})
    return pending
