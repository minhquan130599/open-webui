"""A second, narrow look at what the update model proposes from messages, before anything is applied.

The update call reads many messages and the whole list of items at once; a wrong owner, deadline, status or a
change made to the wrong item is costly. Each proposed work item (new, or a change to a listed item) is asked about
alone: the source messages, the item it would change, and the values proposed, one by one. The model says for each
value whether the message states exactly that. Code applies only what is confirmed:

- a value not confirmed (owner, deadline, status, progress, new name) is not applied (left empty / unchanged);
- a change the model cannot confirm is about that item is not applied to it, so an item is never overwritten by a
  message about something else. The check only verifies: it never makes new work out of a rejected change by copying
  words of the message (that work was nearly always recorded elsewhere by the same answer and came back as a
  duplicate). A source message left with no confirmed outcome at all is read again by the update model, told that
  reading was wrong (service._reread_rejected); still without one, it waits for a manager (one entry per message,
  named after the items). A change the update model gave a name of its own (other work written on a listed item) is
  checked as new work;
- new work the model says the messages do not give waits for a manager instead of entering the progress.

One value is given back, not only confirmed: the status. When the proposed status is wrong, the check says which one
the messages report for that work, with the sentence that says it; code keeps it only when that sentence is in the
messages (a rejected "done" otherwise left work half done as "not started"). A "done" is kept only with such a
sentence too.

What a message means stays the model's call; code only reads the answers and checks the sentences are written.
"""

import asyncio
import datetime
import logging
from dataclasses import dataclass, field
from typing import Optional

from open_webui.tracker import llm
from open_webui.tracker.schema import NewItem, PendingItem, WorkItem, new_item_id

log = logging.getLogger(__name__)

CHECK_PARALLEL = 4
CHECK_MAX = 80  # legacy compatibility mode only; production checks all proposals
MESSAGE_CHARS = 2500
DETAIL_LINES = 4  # of the item a change is written on, so the model sees what the item covers, not only its name
ITEM_SOURCES = 3  # messages that wrote the item, shown when asking whether a message is about it
SOURCE_CHARS = 600
CONTEXT_BEFORE = 2  # earlier messages of the same sender in the call, shown with the message asked about

STATUS_WORDS = {
    'chua_bat_dau': 'chưa bắt đầu', 'dang_lam': 'đang làm', 'bi_chan': 'bị chặn', 'tam_dung': 'tạm dừng',
    'hoan_thanh': 'hoàn thành', 'cancelled': 'hủy', 'canceled': 'hủy', 'huy': 'hủy',
}

CHECK_RULES = """Đối chiếu từng mục với nghĩa của tin, không đòi trùng chữ ("Đang vướng" là bị chặn, "đã xong" là hoàn thành). Ghi true
khi tin nói như vậy hoặc người đọc bình thường hiểu ngay ra như vậy; chỉ ghi false khi tin không nhắc gì tới điều đó
hoặc nói khác hẳn. Không đòi tin nói đủ từng chi tiết.
- Việc: đúng khi tin giao, báo cáo hay nêu việc này cho người (việc phải làm, đang làm, đã làm, hay việc người gửi
  phải theo dõi), dù người viết thẳng hay nhờ trợ lý AI (Knight) ghi giúp. Một bước hay mốc trong kế hoạch, lịch của
  người hoặc nhóm (có ngày dự kiến) cũng là việc cần theo dõi, kể cả khi tin nhờ trợ lý ghi kế hoạch đó. Sai khi tin
  chỉ nhờ trợ lý AI tự làm một việc của nó (liệt kê, thống kê, nhắc, đọc / xóa tệp, giải thích) hoặc sửa dữ liệu
  chung, không có việc nào của người.
- Đổi tên chỉ đúng khi tin nói rõ vẫn là việc đó được gọi tên khác; bước tiếp theo hay một việc khác của cùng dự
  án là việc mới (cung_viec false), không phải đổi tên.
- Cùng việc: cùng một việc của cùng đối tượng, dù tin viết tên khác (viết gọn, gọi theo nội dung, theo mã của chính
  việc đó hay một phần của nó); so cả với chi tiết và vướng mắc của việc đang có (tin báo điều vướng mắc đang chờ đã xảy ra là tin về việc đó). Cùng loại việc nhưng khác đối tượng (khách hàng,
  mã, dự án, tỉnh, đợt khác: "phỏng vấn PH01" và "phỏng vấn PH02") là hai việc khác nhau. Một yêu cầu mới giao cùng
  loại việc cho một lần khác (các tin đã ghi việc đang có cho thấy lần đó đã xong hay đã qua, hoặc tin giao lại từ
  đầu với người, yêu cầu riêng) là việc mới; chỉ khi tin nói thêm, sửa hay dời hạn cho chính lần đó mới là cùng việc.
  Tin báo tiến độ, trạng thái hay hạn mới của việc thì khác điều đã ghi trước đó; điều này không làm nó thành việc khác.
- Người phụ trách là người được giao làm chính việc này, người gửi tự nhận, hay người tin báo đang / đã làm việc đó; người được
  hỏi ý kiến, được báo cáo, người liên hệ phía khách hàng, khách hàng hay bên ngoài mà việc đang chờ ("chờ VTB lên
  lịch"), trợ lý AI không phải người phụ trách. Người và hạn phải gắn với chính việc
  này trong câu, không phải của một việc khác được nhắc trong cùng tin.
- Hạn là lúc việc phải xong, không phải ngày gửi tin hay ngày bắt đầu. Việc diễn ra vào một lúc định sẵn (phỏng vấn,
  họp, gặp khách, dự đào tạo) thì lúc đó là hạn. Khi phần còn lại của việc được dời sang ngày mới, ngày mới là hạn.
  Tin là danh sách việc của một ngày ("To do list 30/11", "việc hôm nay") thì hạn là ngày đó.
- Vướng mắc chỉ đúng khi tin nói việc bị chặn hoặc phải chờ điều đó; lời nhắc hay đề nghị ai đó xem lại, cập nhật,
  bổ sung là việc phải làm, không phải vướng mắc.
- Trạng thái và tiến độ chỉ đúng khi tin báo như vậy. Việc vừa được giao hay đề nghị mà tin không nói đã bắt đầu là
  "chưa bắt đầu", không phải "đang làm". Trạng thái là theo tin mới nhất nói về việc: bước trong kế hoạch mà ngày làm
  còn sau ngày gửi tin đó là "chưa bắt đầu". Trạng thái và % là hai thuộc tính độc lập; nếu mâu thuẫn ("Chưa bắt đầu - 100%") không xác nhận cả hai. Không suy hoàn thành chỉ từ 100%. Trạng thái, tiến độ tin báo cho một phần của việc (một bước, một
  hạng mục con tin gọi tên riêng, hoặc phần của một người trong nhóm) không phải trạng thái, tiến độ của cả việc.
- Hoàn thành chỉ đúng khi trong các tin nguồn có câu báo chính việc này đã xong (hoặc báo một kết quả chỉ có khi việc
  đã xong). Câu kế hoạch, câu nói việc đã chuẩn bị, đã ký hay sẽ làm vào ngày sau, câu báo một việc khác hay bước khác
  xong, không làm việc này hoàn thành. Việc theo dõi, hỗ trợ kéo dài chỉ hoàn thành khi tin nói việc đó đã kết thúc;
  tin báo vẫn còn lỗi, còn vướng thì việc chưa xong.
- Trùng việc (trung_voi): việc mới đề xuất chính là một việc đang có được liệt kê (cùng việc theo quy tắc trên, chỉ khác
  cách gọi hay có thêm hạn, trạng thái mới) thì ghi mã việc đó; cùng loại nhưng khác đối tượng, một lần khác, hay chỉ
  cùng dự án, cùng người thì để rỗng."""

CHECK_PROMPT = """Tin nhắn trong kênh dự án "{channel}":
<du_lieu>
{messages}
</du_lieu>
{target}Một trợ lý đã đọc tin trên và đề xuất:
{proposal}
""" + CHECK_RULES + """
Trả về đúng một JSON chỉ với các mục có trong đề xuất, viết lý do trước rồi mới trả lời từng mục đúng theo lý do đó:
{{"ly_do": "một câu ngắn, dưới 15 từ", {keys}}}"""

# Several proposals of one update call asked in one call (CHECK_BATCH at a time): the messages once, then each
# proposal with its own source messages and, for a change, the item it would change. The time of a check is its
# answer; one call answering eight proposals costs one model slot instead of eight to sixteen.
BATCH_PROMPT = """Tin nhắn trong kênh dự án "{channel}":
<du_lieu>
{messages}
</du_lieu>
Một trợ lý đã đọc các tin trên và đề xuất {count} mục dưới đây. Xét riêng từng đề xuất, theo tin nguồn ghi ở đề xuất
đó (các tin khác chỉ để hiểu ngữ cảnh), không lấy thông tin của đề xuất này cho đề xuất khác.
{proposals}
""" + CHECK_RULES + """
Trả về đúng một JSON có đủ các mục {labels}; trong mỗi mục viết lý do trước rồi mới trả lời từng ý đúng theo lý do đó:
{shape}"""

KEY_HELP = {
    'la_viec': '"la_viec": true|false (tin giao, báo cáo hay nêu việc này cho người)',
    'cung_viec': '"cung_viec": true|false (tin nói về chính việc đang có ở trên)',
    'ten': '"ten": true|false',
    'nguoi': '"nguoi": true|false',
    'han': '"han": true|false',
    'han_tin': '"han_tin": "YYYY-MM-DD hoặc rỗng"',
    'han_gio_tin': '"han_gio_tin": "HH:MM hoặc rỗng"',
    'cau_han': '"cau_han": "câu nguyên văn chứa hạn đúng của việc hoặc rỗng"',
    'trang_thai': '"trang_thai": true|false',
    'tien_do': '"tien_do": true|false',
    'cau_tien_do': '"cau_tien_do": "câu nguyên văn chứa tiến độ thực tế của chính việc hoặc rỗng"',
    'tien_do_tin': '"tien_do_tin": "0-100 hoặc rỗng; không suy đoán"',
    'go_vuong': '"go_vuong": true|false',
    'ngay_bat_dau': '"ngay_bat_dau": true|false',
    'moc_ban_giao': '"moc_ban_giao": true|false',
    'han_dieu_kien': '"han_dieu_kien": true|false (hạn chưa có ngày chính xác, câu nguồn đúng)',
    'bo_nguoi': '"bo_nguoi": true|false (tin nói rõ các người này không còn phụ trách)',
    'xung_dot': '"xung_dot": true|false (cùng một việc, cùng phạm vi và thời điểm, trạng thái thực tế mâu thuẫn với tiến độ thực tế)',
    'vuong_mac': '"vuong_mac": true|false',
    'trung_voi': '"trung_voi": "mã việc đang có mà việc mới chính là, hoặc rỗng"',
    'trang_thai_tin': '"trang_thai_tin": "chua_bat_dau|dang_lam|bi_chan|tam_dung|hoan_thanh hoặc rỗng"',
    'cau_trang_thai': '"cau_trang_thai": "câu chép nguyên văn hoặc rỗng"',
}


IDENTITY_KEYS = ('cung_viec', 'ten', 'trung_voi')  # asked with the item's stored details; the values with the message alone
STRING_KEYS = ('trung_voi', 'trang_thai_tin', 'cau_trang_thai', 'han_tin', 'han_gio_tin', 'cau_han', 'cau_tien_do', 'tien_do_tin')  # answered with text, not true / false
OPTIONAL_KEYS = ('trang_thai_tin', 'cau_trang_thai', 'han_tin', 'han_gio_tin', 'cau_han', 'cau_tien_do', 'tien_do_tin')  # a batched answer without them is not asked again
REPORTED_STATUSES = ('chua_bat_dau', 'dang_lam', 'bi_chan', 'tam_dung', 'hoan_thanh')
CHECK_BATCH = 4  # proposals asked in one call (8 at once confirmed nearly everything: cahn26124 "theo dõi" done)
NEIGHBOURS = 3  # open items closest to a new item, shown to ask whether it is one of them
NEW_NEIGHBOURS = 2  # other new items of the same answer closest to a new item, shown when written from earlier messages
NEW_OFFSET = 100_000  # question numbers of the values of new work, asked beside round 1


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
    if assignment.ten or assignment.ben_ngoai:
        # Named people, outside the company included, and any kind the model wrote that is not listed: asked about
        # like names (an "outside" owner once skipped the question and a customer became the owner, cahn26124 M7).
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


def _day_text(day: Optional[str]) -> str:
    try:
        return datetime.date.fromisoformat(day).strftime('%d/%m/%Y')
    except (TypeError, ValueError):
        return str(day or '')


def _line(m, tz, limit: int) -> str:
    from open_webui.tracker.prompts import format_time

    text = '\n'.join([m.content or '', *m.attachments])
    text = text[:limit] + ('…' if len(text) > limit else '')
    return f'{format_time(m.created_at, tz)} {m.user_name}: {text}'


def _item_identity(item, sources: list, shown: set) -> str:
    """The item as asked about in "is this message about it": what the work is and the messages that wrote it."""
    from open_webui.tracker.config import TRACKER_TIMEZONE
    from open_webui.tracker.prompts import get_tz

    tz = get_tz(TRACKER_TIMEZONE)
    lines = [f'Việc đang có: {item.ten}']
    lines += [f'  · {d}' for d in (item.chi_tiet or [])[:DETAIL_LINES]]
    if item.vuong_mac:
        lines.append(f'  · vướng mắc: {item.vuong_mac}')
    if any(s.startswith('table:') for s in item.nguon):
        lines.append('  · ghi từ một dòng của tệp')
    if item.tao_luc:  # when the work was first recorded: a new round of the same kind of work comes after it
        lines.append(f'  · ghi nhận từ ngày {_day_text(item.tao_luc)}')
    earlier = [m for m in sources if m.id not in shown]
    if earlier:
        if len(earlier) > ITEM_SOURCES:
            earlier = [earlier[0], *earlier[-(ITEM_SOURCES - 1):]]
        lines.append('  Các tin đã ghi việc này (cũ trước):')
        lines += [f'  - {_line(m, tz, SOURCE_CHARS)}' for m in earlier]
    return '\n'.join(lines) + '\n'


def _context_block(refs: list[str], readable: dict) -> str:
    """Earlier messages of the same sender in this call (and the message replied to), to read the asked one in."""
    from open_webui.tracker.config import TRACKER_TIMEZONE
    from open_webui.tracker.prompts import get_tz

    if not refs:
        return ''
    tz = get_tz(TRACKER_TIMEZONE)
    first = min((readable[r] for r in refs), key=lambda m: m.created_at)
    asked = {readable[r].id for r in refs}
    parent = [m for m in readable.values() if m.id == first.parent_id and m.id not in asked]
    same_sender = sorted((m for m in readable.values() if m.id not in asked and m.user_name == first.user_name
                          and m.created_at < first.created_at and m not in parent), key=lambda m: m.created_at)
    before = sorted([*parent, *same_sender[-CONTEXT_BEFORE:]], key=lambda m: m.created_at)
    if not before:
        return ''
    return ('(Tin trước đó, chỉ để hiểu ngữ cảnh:)\n' + '\n'.join(f'  {_line(m, tz, SOURCE_CHARS)}' for m in before)
            + '\n(Tin được hỏi:)\n')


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
    fields = {'ly_do': {'type': 'string'}}
    fields.update({k: {'type': 'string' if k in STRING_KEYS else 'boolean'} for k in keys})
    if 'trang_thai_tin' in fields:
        fields['trang_thai_tin'] = {'type': 'string', 'enum': ['', *REPORTED_STATUSES]}
    return {'type': 'object', 'properties': fields, 'required': list(fields), 'additionalProperties': False}


async def _ask(prompt: str, keys: list[str]) -> Optional[dict]:
    return await _ask_json(prompt, _answer_schema(keys), 400)


async def _ask_json(prompt: str, schema: dict, max_tokens: int) -> Optional[dict]:
    messages = [{'role': 'user', 'content': prompt}]
    try:
        reply = await llm.generate_text(messages, max_tokens=max_tokens, purpose='tracker_check', json_schema=schema)
        answer = llm.extract_json(reply)
        return answer if isinstance(answer, dict) else None
    except Exception as error:
        log.info('Tracker check failed: %s', error)
        return None


@dataclass
class _Question:
    """One proposal to ask about: its source messages, what is shown before its lines (the item it would change), the
    proposal lines and the answer keys. context: the sender's earlier messages are shown with it."""

    n: int
    refs: list
    target: str
    lines: list
    keys: list
    context: bool = False
    shown: list = field(default_factory=list)  # other messages shown with the asked ones (the twins' messages)


def _context_refs(refs: list[str], readable: dict) -> list[str]:
    """The refs of the messages _context_block shows before the asked ones."""
    if not refs:
        return []
    first = min((readable[r] for r in refs), key=lambda m: m.created_at)
    asked = {readable[r].id for r in refs}
    parent = [r for r, m in readable.items() if m.id == first.parent_id and m.id not in asked]
    same_sender = sorted((r for r, m in readable.items() if m.id not in asked and m.user_name == first.user_name
                          and m.created_at < first.created_at and r not in parent), key=lambda r: readable[r].created_at)
    return [*parent, *same_sender[-CONTEXT_BEFORE:]]


def _single_prompt(channel: str, question: _Question, readable: dict) -> str:
    before = _context_block(question.refs, readable) if question.context else ''
    refs = sorted(set(question.refs) | set(question.shown), key=lambda r: (readable[r].created_at, r))
    return CHECK_PROMPT.format(channel=channel, messages=before + _message_block(refs, readable),
                               target=question.target, proposal='\n'.join(question.lines),
                               keys=', '.join(KEY_HELP[k] for k in question.keys))


def _batch_prompt(channel: str, chunk: list[_Question], readable: dict) -> tuple[str, dict]:
    """The prompt and the answer schema for several proposals: {"P1": {...}, "P2": {...}}."""
    shown: set = set()
    for question in chunk:
        shown |= set(question.refs) | set(question.shown)
        if question.context:
            shown |= set(_context_refs(question.refs, readable))
    order = sorted(shown, key=lambda r: (readable[r].created_at, r))
    blocks, shapes = [], []
    for i, question in enumerate(chunk, 1):
        blocks.append(f'=== P{i} (tin nguồn: {", ".join(question.refs)}) ===\n{question.target}' + '\n'.join(question.lines))
        shapes.append(f'"P{i}": {{"ly_do": "dưới 15 từ", ' + ', '.join(KEY_HELP[k] for k in question.keys) + '}')
    prompt = BATCH_PROMPT.format(
        channel=channel, messages=_message_block(order, readable), count=len(chunk), proposals='\n\n'.join(blocks),
        labels=', '.join(f'P{i}' for i in range(1, len(chunk) + 1)), shape='{' + ', '.join(shapes) + '}',
    )
    labels = {f'P{i}': _answer_schema(q.keys) for i, q in enumerate(chunk, 1)}
    schema = {'type': 'object', 'properties': labels, 'required': list(labels), 'additionalProperties': False}
    return prompt, schema


async def _ask_questions(channel: str, questions: list[_Question], readable: dict) -> dict[int, Optional[dict]]:
    """The answer to each question (by its n), CHECK_BATCH questions per call, CHECK_PARALLEL calls at once. A question
    the batched answer leaves out is asked alone; a single question is asked as before (CHECK_PROMPT)."""
    out: dict[int, Optional[dict]] = {}
    if not questions:
        return out
    semaphore = asyncio.Semaphore(CHECK_PARALLEL)

    async def alone(question: _Question) -> None:
        async with semaphore:
            out[question.n] = await _ask(_single_prompt(channel, question, readable), question.keys)

    async def run(chunk: list[_Question]) -> None:
        if len(chunk) == 1:
            await alone(chunk[0])
            return
        prompt, schema = _batch_prompt(channel, chunk, readable)
        async with semaphore:
            answer = await _ask_json(prompt, schema, 200 * len(chunk) + 200)
        missing = []
        for i, question in enumerate(chunk, 1):
            given = (answer or {}).get(f'P{i}')
            if isinstance(given, dict) and all(k in given for k in question.keys if k not in OPTIONAL_KEYS):
                out[question.n] = given
            else:
                missing.append(question)
        if missing:
            log.info('Tracker check: %d of %d proposals not answered together, asked alone', len(missing), len(chunk))
        await asyncio.gather(*(alone(q) for q in missing))

    await asyncio.gather(*(run(questions[i : i + CHECK_BATCH]) for i in range(0, len(questions), CHECK_BATCH)))
    return out


def _questions(entry, item, sender: str, semantic=False) -> tuple[list[str], list[str]]:
    """The proposal lines and the answer keys for one proposed new item (item None) or change."""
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
    owners = _owner_text(entry.giao_cho, sender)
    if owners:
        # Asked as "who does it, by the message": "(thay người cũ)" was read as "does the message say the owner
        # changes?" and a request naming the people (bd2-sibca M10) was rejected. Replacing stays the update's call.
        lines.append(f'- Người làm việc này theo tin: {owners}  → nguoi')
        keys.append('nguoi')
    due = _due_text(entry.han, entry.han_gio)
    if semantic and getattr(entry, 'han_dieu_kien', None):
        lines.append(f'- Hạn phụ thuộc/không xác định ngày: {entry.han_dieu_kien} → han_dieu_kien')
        keys.append('han_dieu_kien')
    if semantic and entry.giao_cho and entry.giao_cho.bo_nguoi:
        lines.append(f'- Người không còn phụ trách: {entry.giao_cho.bo_nguoi} → bo_nguoi')
        keys.append('bo_nguoi')
    if due:
        lines.append(f'- Hạn: {due}  → han')
        keys.append('han')
        lines.append('- Nếu hạn sai, hạn đúng theo tin nguồn mới nhất của chính việc này (YYYY-MM-DD hoặc rỗng) → han_tin')
        lines.append('- Giờ hạn đúng nếu tin ghi rõ (HH:MM hoặc rỗng) → han_gio_tin')
        lines.append('- Câu nguyên văn chứa hạn đúng (không phải ngày bắt đầu, báo cáo, hay việc khác) → cau_han')
        keys += ['han_tin', 'han_gio_tin', 'cau_han']
    from open_webui.tracker.schema import CANCELLED

    # A request to cancel is not a status to judge: it never cancels by itself, the item waits for a manager (apply_delta,
    # service). Asked as a status, the check's list has no "cancelled" and the reported "tạm dừng" replaced the request
    # (test-k9-meo M11 "Trạng thái: Hủy").
    cancel = str(entry.trang_thai or '').lower() in CANCELLED
    if entry.trang_thai and not cancel:
        lines.append(f'- Trạng thái: {STATUS_WORDS.get(entry.trang_thai, entry.trang_thai)}  → trang_thai')
        keys.append('trang_thai')
    if not cancel and (entry.trang_thai or item is None or entry.tien_do is not None):
        # The status the messages do report for this work, with the sentence that says it, copied: used when the
        # proposed one is wrong (cahn26124: "done" rejected left a test install half done "not started"); code checks
        # the sentence is in the messages (_done_written). A "done" is kept only with such a sentence too. Asked too
        # when no status is proposed for new work or a change of progress: "đang thực hiện 50%" written as progress
        # alone left the work "not started" at 50% (pentest M9).
        lines.append('- Trạng thái của chính việc này theo tin nguồn mới nhất nói về nó (chua_bat_dau / dang_lam / bi_chan / tam_dung / '
                     'hoan_thanh; rỗng nếu tin không nói)  → trang_thai_tin')
        lines.append('- Câu trong tin nguồn báo trạng thái đó của chính việc này, chép nguyên văn (rỗng nếu không có)  '
                     '→ cau_trang_thai')
        keys += ['trang_thai_tin', 'cau_trang_thai']
    if entry.tien_do is not None:
        lines.append(f'- Tiến độ: {entry.tien_do}%  → tien_do')
        keys.append('tien_do')
        if semantic:
            lines += ['- Chép nguyên văn bằng chứng tiến độ thực tế, kể cả chữ, viết tắt, phân số có cùng trọng số; không lấy mục tiêu hoặc phần cá nhân làm tiến độ cả việc → cau_tien_do',
                      '- Tiến độ đúng theo câu đó, số 0-100 hoặc rỗng nếu không đủ căn cứ → tien_do_tin']
            keys += ['cau_tien_do', 'tien_do_tin']
    if entry.vuong_mac:
        lines.append(f'- Vướng mắc: {entry.vuong_mac}  → vuong_mac')
        keys.append('vuong_mac')
    if getattr(entry, 'go_vuong_mac', False):
        lines.append('- Tin xác nhận chính vướng mắc của việc này đã được giải quyết → go_vuong')
        keys.append('go_vuong')
    if getattr(entry, 'ngay_bat_dau', None):
        lines.append(f'- Ngày bắt đầu (không phải hạn): {entry.ngay_bat_dau} → ngay_bat_dau')
        keys.append('ngay_bat_dau')
    if getattr(entry, 'moc_ban_giao', None):
        lines.append(f'- Các mốc bàn giao của cùng việc: {entry.moc_ban_giao} → moc_ban_giao')
        keys.append('moc_ban_giao')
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


def _progress_written(entry, readable: dict, counts: dict) -> None:
    """A percentage is kept only when that number is written in the source messages: code checks the value, as it
    checks owners' names (cahn26124: "10%" given to a test install no message put a number on, and confirmed)."""
    if entry.tien_do is None:
        return
    import re
    refs = [r for r in entry.nguon if r in readable]
    text = '\n'.join('\n'.join([readable[r].content or '', *readable[r].attachments]) for r in refs)
    if not re.search(r'(?<![\d.,])' + str(int(entry.tien_do)) + r'\s*(?:%|phần\s+trăm)', text, re.I):
        entry.tien_do = None
        counts['tien_do_khong_co_trong_tin'] = counts.get('tien_do_khong_co_trong_tin', 0) + 1


def _done_written(quote, refs: list[str], readable: dict) -> bool:
    """The sentence the check copied as saying the work is done is in the source messages (accents, case and punctuation
    aside): a "done" no message states is not kept, as a percentage no message writes is not (_progress_written)."""
    from open_webui.tracker.schema import normalize_key

    key = normalize_key(str(quote or ''))
    if len(key.split()) < 2:
        return False
    folded = ' ' + ' '.join(normalize_key('\n'.join([readable[r].content or '', *readable[r].attachments]))
                            for r in refs if r in readable) + ' '
    return f' {key} ' in folded


def _drop_unconfirmed(entry, answer: dict, keys: list[str], counts: dict, refs=None, readable=None, semantic=False) -> None:
    dropped = []
    if 'trang_thai_tin' in keys and readable is not None:
        quoted = _done_written(answer.get('cau_trang_thai'), refs or [], readable)
        if _confirmed(answer, 'trang_thai') and entry.trang_thai == 'hoan_thanh' and not quoted:
            answer['trang_thai'] = False  # "done" without a sentence of the messages saying so
            counts['kiem_tra_xong_khong_co_cau'] = counts.get('kiem_tra_xong_khong_co_cau', 0) + 1
        said = str(answer.get('trang_thai_tin') or '').strip().lower()
        if said and said != 'hoan_thanh' and not quoted:
            # A status short of done may be quoted from another message the check was shown (cahn26124 "Theo dõi các
            # máy được cài": "Đã cài đặt thử nghiệm tại PH04 1 máy và đang theo dõi" is in M8, which the update model
            # had not tied to the item). "Done" still needs a sentence of the item's own messages.
            quoted = _done_written(answer.get('cau_trang_thai'), list(readable), readable)
        if not _confirmed(answer, 'trang_thai') and said in REPORTED_STATUSES and quoted:
            # The status the messages report, with the sentence saying it: kept instead of the wrong one, and kept when
            # it is the proposed one (an answer saying "false" while quoting the sentence that reports exactly that
            # status contradicts itself; a "done" kept this way is still asked alone, _confirm_done).
            if said != entry.trang_thai:
                answer['trang_thai_de_xuat'] = entry.trang_thai
                entry.trang_thai = said
                counts['kiem_tra_sua_trang_thai'] = counts.get('kiem_tra_sua_trang_thai', 0) + 1
                if said == 'bi_chan' and not entry.vuong_mac and 'vuong_mac' not in keys:
                    # Blocked, by the sentence the check copied (code found it in the messages): the item shows what it
                    # waits on, not "blocked" with nothing (cahn26124 V4 "EDR của NCS đang không chạy real-time").
                    entry.vuong_mac = ' '.join(str(answer.get('cau_trang_thai') or '').split())[:300]
            answer['trang_thai'] = True
    if 'nguoi' in keys and not _confirmed(answer, 'nguoi'):
        entry.giao_cho = None
        entry.phu_trach = [] if isinstance(entry, NewItem) else None
        dropped.append('nguoi')
    if 'han' in keys and not _confirmed(answer, 'han'):
        from open_webui.tracker.evidence import explicit_date, explicit_time

        corrected = str(answer.get('han_tin') or '').strip()
        quote = str(answer.get('cau_han') or '').strip()
        from open_webui.tracker.temporal import resolve_date
        from open_webui.tracker.prompts import format_time, get_tz
        from open_webui.tracker.config import TRACKER_TIMEZONE
        tz = get_tz(TRACKER_TIMEZONE)
        relative = semantic and any(_done_written(quote, [r], readable) and resolve_date(quote, format_time(readable[r].created_at, tz)[:10]).date == corrected for r in refs or [] if readable and r in readable)
        if readable and _done_written(quote, refs or [], readable) and (explicit_date(quote, corrected) or relative):
            hour = str(answer.get('han_gio_tin') or '').strip()
            entry.han = corrected
            entry.han_gio = hour if explicit_time(quote, hour) else None
            counts['kiem_tra_sua_han'] = counts.get('kiem_tra_sua_han', 0) + 1
        else:
            entry.han, entry.han_gio = None, None
            dropped.append('han')
    if 'trang_thai' in keys and not _confirmed(answer, 'trang_thai'):
        entry.trang_thai = None
        dropped.append('trang_thai')
    if 'han_dieu_kien' in keys and (not _confirmed(answer, 'han_dieu_kien') or not _done_written(entry.han_dieu_kien, refs or [], readable or {})):
        entry.han_dieu_kien = None
        dropped.append('han_dieu_kien')
    if 'bo_nguoi' in keys and entry.giao_cho and not _confirmed(answer, 'bo_nguoi'):
        entry.giao_cho.bo_nguoi = []
    if 'tien_do' in keys and semantic:
        from open_webui.tracker.semantic_evidence import progress_decision
        decision = progress_decision(entry.tien_do, answer, [readable[r].content or '' for r in refs or [] if readable and r in readable])
        if decision.value is not None and getattr(entry, 'tien_do_pham_vi', None) not in ('target', 'subtask'):
            entry.tien_do = decision.value
        else:
            entry.tien_do = None
            dropped.append('tien_do')
        counts['progress_' + decision.status.value] = counts.get('progress_' + decision.status.value, 0) + 1
    elif 'tien_do' in keys and not _confirmed(answer, 'tien_do'):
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
    for field in ('ngay_bat_dau', 'moc_ban_giao'):
        if field in keys and not _confirmed(answer, field):
            setattr(entry, field, [] if field == 'moc_ban_giao' else None)
            dropped.append(field)
    for key in dropped:
        counts[f'kiem_tra_bo_{key}'] = counts.get(f'kiem_tra_bo_{key}', 0) + 1


DONE_PROMPT = """Kênh dự án "{channel}". Mỗi mục dưới đây là một việc, một câu trong tin nhắn được cho là báo việc đó
đã xong, và tin chứa câu đó.
<du_lieu>
{blocks}
</du_lieu>
Với từng mục, xét riêng: câu đó có báo CHÍNH việc này đã xong (hoặc là một kết quả chỉ có khi việc
đã xong) không? Câu kế hoạch, câu nói việc đã chuẩn bị, đã có một
bước trước, hay sẽ làm vào ngày sau, câu báo một việc khác xong thì không. "con_lai": câu trong tin nói một phần của
chính việc này còn chưa làm hay sẽ làm sau, chép nguyên văn; rỗng nếu không có. Nếu chưa xong, "trang_thai" là trạng
thái tin báo cho việc này (chua_bat_dau / dang_lam / bi_chan / tam_dung), rỗng nếu tin không nói.
Trả về đúng một JSON có đủ các mục {labels}, viết lý do trước: {shape}"""
DONE_PER_CALL = 6


async def _confirm_done(channel: str, claims: list, readable: dict, counts: dict, record: list, strict=False) -> None:
    """Each "done" the check kept, asked once more alone with the sentence it quoted: in a batch of proposals the
    check took "Khách hàng đã được ký công văn…; ngày 04/12 công văn sẽ được gửi" as the công văn sent (cahn26124).
    Not confirmed: the status the answer gives instead (not done), else none (the item keeps its own / not started).
    An answer that cannot be read leaves the done as it was."""
    from open_webui.tracker.config import TRACKER_TIMEZONE
    from open_webui.tracker.prompts import get_tz

    tz = get_tz(TRACKER_TIMEZONE)
    for start in range(0, len(claims), DONE_PER_CALL):
        chunk = claims[start : start + DONE_PER_CALL]
        blocks, labels = [], [f'D{k}' for k in range(1, len(chunk) + 1)]
        for label, (entry, name, refs, sentence) in zip(labels, chunk):
            message = next((readable[r] for r in refs if r in readable and sentence
                            and ' '.join(sentence.split())[:40] in ' '.join((readable[r].content or '').split())),
                           readable[refs[0]] if refs and refs[0] in readable else None)
            blocks.append(f'=== {label} ===\nViệc: {name}\nCâu: «{sentence}»'
                          + (f'\nTin: {_line(message, tz, SOURCE_CHARS)}' if message is not None else ''))
        one = {'type': 'object', 'properties': {
            'ly_do': {'type': 'string'}, 'xong': {'type': 'boolean'}, 'con_lai': {'type': 'string'},
            'trang_thai': {'type': 'string', 'enum': ['', 'chua_bat_dau', 'dang_lam', 'bi_chan', 'tam_dung']}},
            'required': ['ly_do', 'xong', 'con_lai', 'trang_thai'], 'additionalProperties': False}
        schema = {'type': 'object', 'properties': {l: one for l in labels}, 'required': labels, 'additionalProperties': False}
        shape = '{' + ', '.join(f'"{l}": {{"ly_do": "dưới 15 từ", "xong": true|false, "con_lai": "câu chép nguyên văn hoặc '
                                f'rỗng", "trang_thai": "... hoặc rỗng"}}' for l in labels) + '}'
        answer = await _ask_json(DONE_PROMPT.format(channel=channel, blocks='\n'.join(blocks), labels=', '.join(labels),
                                                    shape=shape), schema, 120 * len(chunk) + 100)
        for label, (entry, name, refs, sentence) in zip(labels, chunk):
            given = (answer or {}).get(label)
            if not isinstance(given, dict):
                if strict:
                    entry.trang_thai = None
                    counts['kiem_tra_xong_loi'] = counts.get('kiem_tra_xong_loi', 0) + 1
                continue
            # A part of the work the message leaves for later, copied from it (cahn26124 M17: signed, "Ngày 04/12 công
            # văn sẽ được gửi"): the work is under way, not done. Kept only when that sentence is in the messages.
            left = _done_written(given.get('con_lai'), refs, readable)
            if not _denied(given, 'xong') and not left:
                continue
            said = str(given.get('trang_thai') or '').strip().lower()
            entry.trang_thai = (said if said in REPORTED_STATUSES and said != 'hoan_thanh'
                                else 'dang_lam' if left else None)
            counts['kiem_tra_bac_xong'] = counts.get('kiem_tra_bac_xong', 0) + 1
            record.append({'de_xuat': name, 'nguon': refs, 'xong': given})


def _first_time(entry, readable: dict):
    """When the first message that wrote this new work was sent (None when none was read in this call)."""
    times = [readable[r].created_at for r in entry.nguon if r in readable]
    return min(times) if times else None


JOINED_VALUES = ('han', 'han_gio', 'trang_thai', 'tien_do', 'vuong_mac', 'giao_cho', 'ket_qua', 'tiep_theo', 'dau_ra')


def _join_same_new(news: list, same_new: dict, dropped: set, readable: dict) -> set:
    """Join each new item into the new item of an earlier message the check said it is: sources and details add up,
    and each value the later one kept after its check wins (it is the later message's). The earlier item keeps its
    name. Returns the ids of the items joined away. An item the check sent to the waiting list is not joined."""
    joined: dict = {}  # id(item joined away) -> the item it went into

    def root(item):
        while id(item) in joined:
            item = joined[id(item)]
        return item

    order = sorted((n for n in news if id(n) in same_new), key=lambda n: _first_time(n, readable) or 0)
    for later in order:
        into = root(same_new[id(later)])
        if into is later or id(later) in dropped or id(into) in dropped:
            continue
        into.nguon = list(dict.fromkeys([*into.nguon, *later.nguon]))
        into.chi_tiet = list(dict.fromkeys([*into.chi_tiet, *later.chi_tiet]))
        into.phoi_hop = list(dict.fromkeys([*into.phoi_hop, *later.phoi_hop]))
        senders = list(dict.fromkeys(readable[r].user_name for r in later.nguon if r in readable and readable[r].user_name))
        if later.giao_cho is not None and str(later.giao_cho.kieu or '').lower() == 'tu_nhan' and len(senders) == 1:
            # "The sender does it" is the later message's sender: once joined, the item's first message has another
            # sender (hcm-bd4-prj-nonbca-26: Nhân's own report joined into Dương's request made Dương the owner).
            later.giao_cho = later.giao_cho.model_copy(update={'kieu': 'ten', 'ten': senders})
        from open_webui.tracker.evidence import partial_self_report

        before_names = into.giao_cho.ten if into.giao_cho else into.phu_trach
        text = '\n'.join(readable[r].content or '' for r in later.nguon if r in readable)
        partial = len(before_names) > 1 and later.trang_thai == 'hoan_thanh' and partial_self_report(text)
        if partial:
            later.ket_qua = later.ket_qua or text[:300]
        if later.de_nghi_huy is not None:
            into.de_nghi_huy = later.de_nghi_huy
        for field in JOINED_VALUES:
            if partial and field in ('trang_thai', 'tien_do'):
                continue
            if field != 'giao_cho' and getattr(later, field) is not None:
                setattr(into, field, getattr(later, field))
        given, before = later.giao_cho, into.giao_cho
        if given is not None and not given.thay_the and before is not None and before.kieu == given.kieu == 'ten':
            # The later message names people without saying they replace anyone ("replace" not written): they are
            # added, as for a listed item. One owner's own report ("mình đã hoàn thành CRM của mình", Thủy) joined into
            # the request to Long, Thủy and Tuấn left Thủy alone in charge (bd2-si-ent&sme, ERR 040 #3).
            into.giao_cho = before.model_copy(update={'ten': list(dict.fromkeys([*before.ten, *given.ten]))})
            into.phu_trach = list(dict.fromkeys([*into.phu_trach, *later.phu_trach]))
        elif given is not None:
            into.giao_cho = given
            if later.phu_trach:
                into.phu_trach = list(later.phu_trach)
        joined[id(later)] = into
    return set(joined)


def _senders_open_items(sender: str, items_by_id: dict) -> list:
    """The open items the sender is in charge of: the possible items a manager is shown for a message that changes
    some listed work without saying which (the sender reports on their own work)."""
    from open_webui.tracker.schema import normalize_key

    key = normalize_key(sender)
    return [item for item in items_by_id.values() if key and item.trang_thai != 'hoan_thanh'
            and any(normalize_key(owner) == key for owner in item.phu_trach)]


def _written(entry, item_name: str = '') -> str:
    """What the update wrote with a change, in a few words, for reading its message again (service._reread_rejected)."""
    parts = []
    if getattr(entry, 'ten', None) and entry.ten.strip() != item_name.strip():
        parts.append(f'tên "{entry.ten}"')
    if getattr(entry, 'giao_cho', None) is not None and entry.giao_cho.ten:
        parts.append('người ' + ', '.join(entry.giao_cho.ten))
    due = _due_text(entry.han, entry.han_gio) if getattr(entry, 'han', None) else ''
    if due:
        parts.append(f'hạn {due}')
    if getattr(entry, 'trang_thai', None):
        parts.append(f'trạng thái {STATUS_WORDS.get(entry.trang_thai, entry.trang_thai)}')
    if getattr(entry, 'tien_do', None) is not None:
        parts.append(f'tiến độ {entry.tien_do}%')
    return ('; đã ghi: ' + ', '.join(parts)) if parts else ''


def _waiting(title: str, refs: list[str], ref_map: dict, day: str, reason: str, owners: list[str],
             due: Optional[str] = None, details: Optional[list[str]] = None) -> dict:
    return PendingItem(
        id=new_item_id(), ten=title[:200], chua_giao=True, tao_luc=day, cap_nhat_luc=day, han=due, chi_tiet=details or [],
        tin_lien_quan=[ref_map[r] for r in refs if r in ref_map], phu_trach_doc_duoc=owners, ly_do=reason[:300],
    ).model_dump()


async def check_delta(
    channel: str, delta, readable: dict, ref_map: dict, items_by_id: dict, day: str, counts: dict, answers: list,
    reread: Optional[dict] = None, recorded_out: Optional[set] = None, item_sources=None, neighbours=None,
    closed: Optional[dict] = None,
    preserve_events: bool = False,
) -> list[dict]:
    """Ask about each proposed new item and change (see the module doc) and keep only what is confirmed.
    readable: ref -> PromptMessage of the messages read in this call. Returns waiting-list entries.
    neighbours: async (new items) -> {id(new item): [open items closest to it]}; the check asks whether the new item is
    one of them (trung_voi), and a new item that is becomes a change of that item (apply_delta: viec_cu).
    item_sources: async (item ids) -> {item id: [PromptMessage]}, the messages that wrote each item, shown when asking
    whether a message is about that item.

    reread: when given, a message whose only outcome was a change judged not about its item is not put on the waiting
    list here but returned in it ({refs: [(item name, why, owners, item id)]}), for the update model to read it again
    knowing that reading was wrong (service._reread_rejected). recorded_out receives the messages with a confirmed
    outcome. closed: the closed items shown to the update model, id -> name: a change written on one of them is asked
    whether the message is about that work (a message from before the closing then changes nothing)."""
    from open_webui.tracker.evidence import conflicting_progress, partial_self_report

    conflicts = []
    for entry in [*delta.hang_muc_moi, *delta.cap_nhat]:
        refs = [r for r in entry.nguon if r in readable]
        text = '\n'.join(readable[r].content or '' for r in refs)
        if conflicting_progress(text, entry.tien_do):
            conflicts.append((entry, refs, entry.tien_do))
            if not preserve_events:
                entry.trang_thai, entry.tien_do = None, None
        if not preserve_events:
            _progress_written(entry, readable, counts)
    todo = []
    on_closed = []  # (new, closed item) the update model says are the closed work itself
    for new in delta.hang_muc_moi:
        if new.viec_cu:  # a closed item done again / reopened: apply_delta decides from the relation
            if closed and new.viec_cu in closed and (new.quan_he or 'cung_viec') == 'cung_viec':
                on_closed.append((new, WorkItem(id=new.viec_cu, ten=closed[new.viec_cu] or new.ten, trang_thai='hoan_thanh')))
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
    # Production uses bounded parallel calls, not a cap that silently accepts unchecked proposals.
    if not preserve_events and len(todo) > CHECK_MAX:
        todo = todo[:CHECK_MAX]
    fast = []
    if preserve_events:
        from open_webui.tracker.fast_validation import direct_fields
        fast = [(e, i) for e, i in todo if direct_fields(e, i, readable, items_by_id)]
        fast_ids = {id(e) for e, _ in fast}
        todo = [(e, i) for e, i in todo if id(e) not in fast_ids]
        counts['fast_validated'] = counts.get('fast_validated', 0) + len(fast)
    if not todo and not fast and not on_closed and not conflicts and not getattr(delta, 'chua_ro', None):
        return []
    record: list[dict] = []
    changed_ids = {item.id for _, item in todo if item is not None}
    sources_by_item: dict = {}
    if changed_ids and item_sources is not None:
        try:
            sources_by_item = await item_sources(changed_ids) or {}
        except Exception:
            log.warning('Tracker check: sources of items not read', exc_info=True)

    same_new: dict = {}  # id(new item) -> the new item of an earlier message the check says it is

    async def ask_all(pairs: list, look_for_twins: bool = False, values: bool = True) -> list[tuple]:
        """(entry, item, refs, keys, answer) for each proposal, asked in two rounds of batched calls.

        A change is asked in two steps. Which item the message is about is judged with what the item is (name,
        details, blocker) and the messages that wrote it, not its status, progress, deadline or owners: those are what
        a new message changes, and shown them the check called a report of the item done "another work" because the
        item was still "chưa bắt đầu" (cahn26124 M3), or a step of it "new work" because the deadline differed
        (hcm-bd4-report-khcv). The values (owner, deadline, status, progress, blocker) are judged on the message alone:
        shown the item's old results, the check judged a new "done 100%" wrong because the details said "12/40 máy chủ"
        (test-k9-meo M11). Round 1 asks which item (and whether a new item is one of the open items closest to it), and
        the values of new work beside it; round 2 the values of the changes round 1 tied to their item."""
        specs = []
        for entry, item in pairs:
            refs = [r for r in entry.nguon if r in readable] or list(readable)
            sender = readable[refs[0]].user_name if refs else ''
            lines, keys = _questions(entry, item, sender, semantic=preserve_events)
            if preserve_events and any(entry is e for e, _, _ in conflicts):
                lines.append('- Hai dấu hiệu mâu thuẫn có thực sự cùng việc/phạm vi/thời điểm, không phải hai việc hay kế hoạch vs thực tế? → xung_dot')
                keys.append('xung_dot')
            specs.append({'entry': entry, 'item': item, 'refs': refs, 'lines': lines, 'keys': keys})
        news = [s['entry'] for s in specs if s['item'] is None]
        twins = await neighbours(news) if look_for_twins and neighbours else {}
        label_of = {id(e): f'moi{k}' for k, e in enumerate(news, 1)}  # new work has no id yet
        first = []
        for n, spec in enumerate(specs):
            entry, item = spec['entry'], spec['item']
            if item is not None:
                target = _item_identity(item, sources_by_item.get(item.id) or [], {readable[r].id for r in spec['refs']})
                lines = [l for l, k in zip(spec['lines'], spec['keys']) if k in IDENTITY_KEYS]
                first.append(_Question(n, spec['refs'], target, lines, [k for k in spec['keys'] if k in IDENTITY_KEYS],
                                       context=True))
                continue
            shown = [i for i in twins.get(id(entry)) or [] if id(i) not in label_of]
            # New work of this answer written from earlier messages, shown with those messages: a plan sent again
            # writes its steps beside the first plan's (only the earlier one is offered, so a pair is asked once).
            started = _first_time(entry, readable)
            earlier = [i for i in twins.get(id(entry)) or [] if id(i) in label_of and i is not entry
                       and started is not None and (_first_time(i, readable) or started) < started]
            if shown or earlier:
                spec['twins'] = {i.id for i in shown}
                spec['new_twins'] = {label_of[id(i)]: i for i in earlier}
                # Named with the messages that wrote them (shown once above, not copied under each one: a long plan
                # copied twice under one proposal of four, the model answered about another proposal, cahn26124).
                their_refs = [[r for r in i.nguon if r in readable] for i in earlier]
                target = 'Các việc đang có gần giống việc mới (mã trong ngoặc vuông):\n' + ''.join(
                    _item_identity(i, [], set()).replace('Việc đang có:', f'[{i.id}]', 1) for i in shown) + ''.join(
                    _item_identity(i, [], set()).replace('Việc đang có:', f'[{label_of[id(i)]}]', 1)
                    + f'  · ghi từ tin {", ".join(refs)}\n' for i, refs in zip(earlier, their_refs))
                spec['shown'] = sorted({r for refs in their_refs for r in refs} - set(spec['refs']))
                first.append(_Question(n, spec['refs'], target, [f'- Việc mới: {entry.ten}  → trung_voi'], ['trung_voi'],
                                       context=True, shown=spec.get('shown') or []))
        # The values of new work do not wait for round 1: asked in the same calls (no item is shown with them).
        new_values = [_Question(NEW_OFFSET + n, s['refs'], '', s['lines'], s['keys'])
                      for n, s in enumerate(specs) if s['item'] is None]
        answered = await _ask_questions(channel, [*first, *new_values], readable)
        identity = {n: a for n, a in answered.items() if n < NEW_OFFSET}
        if len(first) + len(new_values) > 1:
            # "Is this new work one of these?" joins two pieces of work into one: asked once more alone, kept only when
            # both answers name the same one, as the daily merge is (dedupe). In a batch of four, "Theo dõi tiến độ và
            # cập nhật hàng ngày" (m13) was said to be "Theo dõi các máy được cài" and gave it its plan values (cahn26124).
            def named(answer) -> str:
                return str((answer or {}).get('trung_voi') or '').strip().lstrip('#')

            twins_said = [q for q in first if q.keys == ['trung_voi'] and named(identity.get(q.n))]
            seconds = await asyncio.gather(*(_ask(_single_prompt(channel, q, readable), q.keys) for q in twins_said))
            for question, second in zip(twins_said, seconds):
                if named(second) != named(identity[question.n]):
                    identity[question.n] = {**identity[question.n], 'trung_voi': '', 'hoi_lai_rieng': second}
                    counts['kiem_tra_trung_hoi_lai_bo'] = counts.get('kiem_tra_trung_hoi_lai_bo', 0) + 1
        found_new = {n - NEW_OFFSET: a for n, a in answered.items() if n >= NEW_OFFSET}
        second = []
        for n, spec in enumerate(specs):
            entry, item = spec['entry'], spec['item']
            if item is None:
                answer = identity.get(n)
                twin = str((answer or {}).get('trung_voi') or '').strip().lstrip('#')
                if answer is not None:
                    spec['twin_answer'] = answer
                if twin and twin in spec.get('twins', ()):
                    entry.viec_cu, entry.quan_he = twin, 'cung_viec'
                    counts['kiem_tra_trung_viec'] = counts.get('kiem_tra_trung_viec', 0) + 1
                elif twin and twin in spec.get('new_twins', {}):
                    same_new[id(entry)] = spec['new_twins'][twin]
                continue
            wanted = [k for k in spec['keys'] if k not in IDENTITY_KEYS] if values else []
            answer = identity.get(n)
            if answer is None or not wanted or not _confirmed(answer, 'cung_viec'):
                continue
            target = (f'Tin này cập nhật việc đang có: {item.ten}. Chỉ đối chiếu các mục dưới đây với nội dung tin, '
                      'không với thông tin cũ của việc.\n')
            second.append(_Question(n, spec['refs'], target,
                                    [l for l, k in zip(spec['lines'], spec['keys']) if k not in IDENTITY_KEYS], wanted))
        found_all = {**found_new, **await _ask_questions(channel, second, readable)}
        out = []
        for n, spec in enumerate(specs):
            entry, item, refs, keys = spec['entry'], spec['item'], spec['refs'], spec['keys']
            if item is None:
                answer = found_all.get(n)
                if answer is not None and spec.get('twin_answer'):
                    answer = {**answer, 'trung_voi': spec['twin_answer'].get('trung_voi'),
                              'ly_do': ' | '.join(str(a.get('ly_do') or '') for a in (spec['twin_answer'], answer) if a.get('ly_do'))}
                out.append((entry, item, refs, keys, answer))
                continue
            answer = identity.get(n)
            wanted = [k for k in keys if k not in IDENTITY_KEYS] if values else []
            if answer is None or not wanted or not _confirmed(answer, 'cung_viec'):
                out.append((entry, item, refs, [k for k in keys if k in IDENTITY_KEYS], answer))
                continue
            found = found_all.get(n)
            if found is None:
                if preserve_events:
                    out.append((entry, item, refs, keys, None))
                    continue
                found = {k: True for k in wanted}
            merged = {**answer, **{k: found.get(k) for k in wanted},
                      'ly_do': ' | '.join(str(a.get('ly_do') or '') for a in (answer, found) if a.get('ly_do'))}
            out.append((entry, item, refs, keys, merged))
        if len(specs) > 1:
            await status_alone(specs, out)
        return out

    async def status_alone(specs: list, out: list) -> None:
        """A proposed status a batched answer rejected without copying any sentence of the messages is asked once more
        alone (pentest M12 "đã mở thầu từ 1/12": in a batch of four, "mở thầu" done was called a plan milestone, and the
        milestone fell back to not started). The second answer's status is used when it confirms the proposal or copies
        a sentence the code finds in the messages; otherwise the first stands."""
        asked = []
        for k, ((entry, item, refs, keys, answer), spec) in enumerate(zip(out, specs)):
            if (answer is None or 'trang_thai' not in keys or not entry.trang_thai or _confirmed(answer, 'trang_thai')
                    or _done_written(answer.get('cau_trang_thai'), list(readable), readable)):
                continue
            pairs = [(l, key) for l, key in zip(spec['lines'], spec['keys']) if item is None or key not in IDENTITY_KEYS]
            target = '' if item is None else (f'Tin này cập nhật việc đang có: {item.ten}. Chỉ đối chiếu các mục dưới '
                                               'đây với nội dung tin, không với thông tin cũ của việc.\n')
            asked.append((k, _Question(k, refs, target, [l for l, _ in pairs], [key for _, key in pairs])))
        seconds = await asyncio.gather(*(_ask(_single_prompt(channel, q, readable), q.keys) for _, q in asked))
        for (k, _), second in zip(asked, seconds):
            if second is None:
                continue
            if _confirmed(second, 'trang_thai') or _done_written(second.get('cau_trang_thai'), list(readable), readable):
                entry, item, refs, keys, answer = out[k]
                out[k] = (entry, item, refs, keys, {**answer, **{key: second.get(key) for key in
                                                                 ('trang_thai', 'trang_thai_tin', 'cau_trang_thai')}})
                counts['kiem_tra_trang_thai_hoi_lai_giu'] = counts.get('kiem_tra_trang_thai_hoi_lai_giu', 0) + 1

    def note(entry, item, refs, answer) -> bool:
        """Count the check and keep it in the record; False when its answer could not be read."""
        counts['kiem_tra'] = counts.get('kiem_tra', 0) + 1
        if answer is None:
            # The check could not be read: the proposal stays as the update model gave it (counted, shown in the
            # record), so a model outage does not stop the channel.
            counts['kiem_tra_loi'] = counts.get('kiem_tra_loi', 0) + 1
            record.append({'de_xuat': entry.ten or (item.ten if item else ''), 'loi': 'không đọc được câu trả lời'})
            if preserve_events:
                (drop_changes if entry in delta.cap_nhat else drop_new).add(id(entry))
                pending.append(_waiting('Cần kiểm chứng: ' + (entry.ten or (item.ten if item else 'Cập nhật')),
                                        refs, ref_map, day, 'Validator không có kết quả', [],
                                        details=[entry.model_dump_json(exclude_none=True)[:300]]))
            return False
        record.append({'viec': item.id if item else None, 'de_xuat': entry.ten, 'nguon': refs, 'tra_loi': answer})
        return True

    pending: list[dict] = []
    for entry, refs, progress in conflicts:
        if preserve_events:
            continue
        pending.append(_waiting(entry.ten or 'Cập nhật tiến độ mâu thuẫn', refs, ref_map, day,
                                f'Trạng thái và tiến độ {progress}% mâu thuẫn; cần xác minh.', [],
                                details=[(readable[r].content or '')[:300] for r in refs]))
        counts['xung_dot_trang_thai_tien_do'] = counts.get('xung_dot_trang_thai_tien_do', 0) + 1
    drop_new, drop_changes, become_new, split = set(), set(), [], []
    recorded: set = {r for e, _ in fast for r in e.nguon}
    record.extend({'viec': i.id, 'nguon': e.nguon, 'validator': 'exact_structured'} for e, i in fast)
    unclear: dict[tuple, list] = {}  # source messages -> the items they might change
    rejected: dict[tuple, list] = {}  # source messages -> the changes judged not about their item

    done_claims: list = []  # (entry, name, refs, sentence) of each "done" kept by the check

    def keep_done(entry, name, refs, answer) -> None:
        # 100% written in the message (code checked the number, the check confirmed it) is done by definition: the
        # focused re-ask read "Chưa bắt đầu - 100%" by the words (test-k9-meo M12), against the rule that the number wins.
        if entry.trang_thai == 'hoan_thanh' and 'trang_thai' in (answer or {}) and (preserve_events or entry.tien_do != 100):
            done_claims.append((entry, name, refs, str(answer.get('cau_trang_thai') or '')))

    scoped_conflicts = set()
    def validate_values(entry, answer, keys, refs):
        original = entry.model_dump(mode='json')
        if preserve_events and any(entry is e for e, _, _ in conflicts) and answer.get('xung_dot') is not False:
            scoped_conflicts.add(id(entry))
            pending.append(_waiting('Mâu thuẫn cần xác minh: ' + (entry.ten or str(getattr(entry,'id','')))[:130], refs, ref_map, day,
                                    'Chưa giải quyết mâu thuẫn trạng thái và tiến độ', [], details=[str(original)[:300]]))
            counts['xung_dot_trang_thai_tien_do'] = counts.get('xung_dot_trang_thai_tien_do', 0) + 1
        _drop_unconfirmed(entry, answer, keys, counts, refs, readable, semantic=preserve_events)
        if preserve_events:
            fields = ('tien_do', 'han', 'han_gio', 'han_dieu_kien', 'trang_thai', 'vuong_mac', 'ngay_bat_dau', 'moc_ban_giao', 'giao_cho')
            lost = {k: original.get(k) for k in fields if original.get(k) is not None and original.get(k) != [] and getattr(entry, k, None) in (None, [])}
            if lost:
                pending.append(_waiting('Thuộc tính cần xác minh: ' + (entry.ten or str(getattr(entry, 'id', '')))[:130], refs, ref_map, day,
                                        'Chưa đủ bằng chứng cho một số thuộc tính', [], details=[str(lost)[:300]]))
    denied: list = []  # (entry, refs, keys, answer) of new work judged not work, asked again alone

    def settle_new(entry, refs, keys, answer, again: bool = True) -> None:
        if _denied(answer, 'la_viec') and again:
            denied.append((entry, refs, keys, answer))
            return
        if _denied(answer, 'la_viec'):
            drop_new.add(id(entry))
            owners = list(entry.giao_cho.ten) if entry.giao_cho else []
            why = str(answer.get('ly_do') or '')[:200]
            pending.append(_waiting(entry.ten, refs, ref_map, day, f'Kiểm tra lại: tin không giao việc này ({why})', owners,
                                    due=entry.han))
            counts['kiem_tra_khong_phai_viec'] = counts.get('kiem_tra_khong_phai_viec', 0) + 1
            return
        validate_values(entry, answer, keys, refs)
        keep_done(entry, entry.ten, refs, answer)

    for entry, item, refs, keys, answer in await ask_all(todo, look_for_twins=True):
        if not note(entry, item, refs, answer):
            continue
        if item is None:
            settle_new(entry, refs, keys, answer)
            continue
        if not _confirmed(answer, 'cung_viec'):
            drop_changes.add(id(entry))
            if entry.ten and entry.ten.strip() != item.ten.strip() and _denied(answer, 'cung_viec'):
                # The update model named other work and wrote it on a listed item: asked once more alone (below)
                # before it becomes new work beside that item.
                split.append((entry, item))
            else:
                owners = list(entry.giao_cho.ten) if entry.giao_cho else []
                rejected.setdefault(tuple(refs), []).append((item.ten, str(answer.get('ly_do') or '')[:160] + _written(entry, item.ten), owners, item.id))
                counts['kiem_tra_khong_ro_viec'] = counts.get('kiem_tra_khong_ro_viec', 0) + 1
            continue
        validate_values(entry, answer, keys, refs)
        keep_done(entry, entry.ten or item.ten, refs, answer)
        recorded.update(refs)

    # A change written on a closed item: is the message about that work? (cat-lạng-sơn m2: "Phối hợp PA05 rà soát, hoàn
    # thiện Báo cáo NCKT, hạn 20/12" written on the closed "Hỗ trợ PA05 hoàn thiện hồ sơ gửi thẩm định"; m1 lists them as
    # two steps. Nothing asked, the message was from before the closing and the work was lost.) Not about it: the
    # message is read again knowing that reading was wrong, like a change on the wrong open item.
    # Each asked alone: in one call of two, the second was judged against the first one's closed item (pentest m2
    # "Trao đổi với khách hàng" called "not the renewal") and closed work was written again as new.
    alone = await asyncio.gather(*(ask_all([pair], values=False) for pair in on_closed))
    for entry, item, refs, keys, answer in [one for result in alone for one in result]:
        if not note(entry, item, refs, answer) or not _denied(answer, 'cung_viec'):
            continue
        drop_new.add(id(entry))
        owners = list(entry.giao_cho.ten) if entry.giao_cho else []
        rejected.setdefault(tuple(refs), []).append((item.ten, str(answer.get('ly_do') or '')[:160] + _written(entry, item.ten), owners, item.id))
        counts['kiem_tra_khong_phai_viec_da_dong'] = counts.get('kiem_tra_khong_phai_viec_da_dong', 0) + 1

    # "Another work" splits the change off its item as new work, beside it: asked once more alone first, as "not
    # work" is (hcm-bd4-report-khcv: the to-do lines of M5 written on their items, "Xin chủ trương của PA05 Cà Mau" on
    # "PC06 Cà Mau – EDR", judged other work in a batch of four, made ownerless twins of six items). Split only when
    # the second answer says so too; confirmed, the change is checked as any other.
    agains = await asyncio.gather(*(ask_all([(entry, item)]) for entry, item in split))
    for (entry, item), again in zip(split, agains):
        entry2, item2, refs, keys, answer = again[0]
        if answer is not None and _confirmed(answer, 'cung_viec'):
            note(entry2, item2, refs, answer)
            record[-1]['hoi_lai_cung_viec'] = True
            drop_changes.discard(id(entry))
            counts['kiem_tra_cung_viec_hoi_lai_giu'] = counts.get('kiem_tra_cung_viec_hoi_lai_giu', 0) + 1
            validate_values(entry, answer, keys, refs)
            keep_done(entry, entry.ten or item.ten, refs, answer)
            recorded.update(refs)
            continue
        if entry.giao_cho is None:
            # Written as a change, the work carries no owner of its own (the item's were meant): as new work it would
            # be nobody's (khcv M5 to-do lines under "2. Trinh.Nguyen" became ownerless twins). The message is read
            # again knowing that reading was wrong, so the work is written with what the message says of it.
            owners = list(item.phu_trach)
            rejected.setdefault(tuple(refs), []).append((item.ten, str((answer or {}).get('ly_do') or '')[:160] + _written(entry, item.ten), owners,
                                                         item.id))
            counts['kiem_tra_tach_viec_doc_lai'] = counts.get('kiem_tra_tach_viec_doc_lai', 0) + 1
            continue
        # The update model named other work and wrote it on a listed item: that work, asked about as new work (its
        # values were judged against the wrong item).
        become_new.append(NewItem(
            ten=entry.ten, han=entry.han, han_gio=entry.han_gio, trang_thai=entry.trang_thai, tien_do=entry.tien_do,
            vuong_mac=entry.vuong_mac, nguon=list(entry.nguon), giao_cho=entry.giao_cho,
            ket_qua=entry.ket_qua, tiep_theo=entry.tiep_theo, dau_ra=entry.dau_ra, phoi_hop=list(entry.phoi_hop),
        ))
        counts['kiem_tra_tach_viec_moi'] = counts.get('kiem_tra_tach_viec_moi', 0) + 1

    # Work named on a wrong item, asked about as new work.
    for entry, item, refs, keys, answer in await ask_all([(new, None) for new in become_new]):
        if note(entry, item, refs, answer):
            settle_new(entry, refs, keys, answer)

    # "Not work" takes work out of the progress: asked once more alone, with the sender's earlier messages (in a batch
    # of four, plan milestones of pentest M7 "dự kiến 20/12 mở thầu, giữa tháng 1 ký hợp đồng" were judged not work
    # against the rule). Kept out only when the second answer says so too.
    async def ask_again(entry, refs) -> Optional[dict]:
        sender = readable[refs[0]].user_name if refs else ''
        lines, keys = _questions(entry, None, sender, semantic=preserve_events)
        return await _ask(_single_prompt(channel, _Question(0, refs, '', lines, keys, context=True), readable), keys)

    seconds = await asyncio.gather(*(ask_again(entry, refs) for entry, refs, _, _ in denied))
    for (entry, refs, keys, answer), second in zip(denied, seconds):
        if second is not None and _confirmed(second, 'la_viec'):
            if not _done_written(second.get('cau_trang_thai'), refs, readable) and _done_written(
                answer.get('cau_trang_thai'), refs, readable
            ):
                # The status sentence the first answer copied from the messages (code found it there) is not lost
                # because the second answer, asked about the work, left it empty (pentest "đã mở thầu từ 1/12").
                second = {**second, 'trang_thai_tin': answer.get('trang_thai_tin'), 'cau_trang_thai': answer.get('cau_trang_thai')}
            record.append({'de_xuat': entry.ten, 'nguon': refs, 'hoi_lai_la_viec': second})
            counts['kiem_tra_viec_hoi_lai_giu'] = counts.get('kiem_tra_viec_hoi_lai_giu', 0) + 1
            settle_new(entry, refs, [k for k in keys if k in second or k not in OPTIONAL_KEYS], second, again=False)
        else:
            settle_new(entry, refs, keys, answer, again=False)

    # The validator must not reintroduce a contradictory status after the first check.
    for entry, _, _ in conflicts:
        if not preserve_events or id(entry) in scoped_conflicts:
            entry.trang_thai, entry.tien_do = None, None
    for entry in [*delta.cap_nhat, *delta.hang_muc_moi]:
        messages = [readable[r] for r in entry.nguon if r in readable]
        text = '\n'.join(m.content or '' for m in messages)
        if partial_self_report(text) or getattr(entry, 'tien_do_pham_vi', None) == 'personal':
            people = {m.user_name for m in messages if m.user_name}
            entry.partial_self = True
            entry.bao_cao_boi = next(iter(people)) if len(people) == 1 else None
            entry.ket_qua = entry.ket_qua or text[:300]
            counts['hoan_thanh_mot_nguoi'] = counts.get('hoan_thanh_mot_nguoi', 0) + 1
    await _confirm_done(channel, [c for c in done_claims if id(c[0]) not in drop_new and c[0].trang_thai == 'hoan_thanh'],
                        readable, counts, record, strict=preserve_events)

    # New work the check says is new work of an earlier message (a plan sent again): one item, its checked values.
    if preserve_events:
        from open_webui.tracker.events import bind_validated_events
        folded, waiting = bind_validated_events(delta.hang_muc_moi, same_new, drop_new, readable, ref_map, day)
        pending.extend(waiting)
    else:
        folded = _join_same_new(delta.hang_muc_moi, same_new, drop_new, readable)
    if folded:
        counts['kiem_tra_trung_viec_moi'] = counts.get('kiem_tra_trung_viec_moi', 0) + len(folded)
        drop_new |= folded

    # Changes not about their item are dropped. A message left with no confirmed outcome at all waits for a manager:
    # one entry per message, named after the items it might change, the message in the details.
    kept_new = [n for n in [*delta.hang_muc_moi, *become_new] if id(n) not in drop_new]
    recorded.update(r for n in kept_new for r in n.nguon)
    # Messages the update model says change some listed work without saying which: the possible items, for a manager.
    for ref, info in (getattr(delta, 'chua_ro', None) or {}).items():
        if ref not in readable:
            continue
        ids = [str(i).strip().lstrip('#') for i in info.get('ids') or []]
        items = [items_by_id[i] for i in dict.fromkeys(ids) if i in items_by_id]
        if not items:
            items = _senders_open_items(readable[ref].user_name, items_by_id)
        why = str(info.get('ly_do') or '')[:160]
        guesses = unclear.setdefault((ref,), [])
        for item in items or [None]:
            guesses.append((item.ten if item else 'một việc đang có', why, list(item.phu_trach) if item else [], None))
        counts['tin_khong_ro_viec'] = counts.get('tin_khong_ro_viec', 0) + 1
    for refs, guesses in rejected.items():
        if reread is not None:
            # Read again even when the message has another confirmed outcome: a message of several tasks lost the one
            # written on a wrong item (cat-lạng-sơn m2: one step done, the next step on a closed item). Without a second
            # reading, a message with another outcome needs no waiting entry (service._reread_rejected keeps that).
            reread.setdefault(refs, []).extend(guesses)
        elif refs and set(refs) <= recorded:
            counts['kiem_tra_bo_thay_doi'] = counts.get('kiem_tra_bo_thay_doi', 0) + 1
        else:
            unclear.setdefault(refs, []).extend(guesses)
    if recorded_out is not None:
        recorded_out.update(recorded)
    pending += unclear_entries(unclear, readable, ref_map, day, recorded, counts)

    delta.hang_muc_moi = [n for n in [*delta.hang_muc_moi, *become_new] if id(n) not in drop_new]
    delta.cap_nhat = [c for c in delta.cap_nhat if id(c) not in drop_changes]
    answers.append({'kiem_tra': record})
    return pending


def unclear_entries(unclear: dict, readable: dict, ref_map: dict, day: str, recorded: set, counts: dict) -> list[dict]:
    """One waiting entry per message left with no confirmed outcome, named after the items it might change."""
    pending = []
    for refs, guesses in unclear.items():
        if refs and set(refs) <= recorded:
            counts['kiem_tra_bo_thay_doi'] = counts.get('kiem_tra_bo_thay_doi', 0) + 1
            continue
        text = ' '.join((readable[refs[0]].content or '').split())[:300] if refs and refs[0] in readable else ''
        names = '; '.join(f'"{name}"' for name in dict.fromkeys(g[0] for g in guesses))
        reasons = ' | '.join(dict.fromkeys(why for _, why, *_ in guesses if why))
        owners = list(dict.fromkeys(o for _, _, people, *_ in guesses for o in people))
        pending.append(_waiting(f'Có thể cập nhật {names}', list(refs), ref_map, day,
                                f'Kiểm tra lại: chưa chắc tin nói về việc này ({reasons})', owners,
                                details=[f'Tin: {text}'] if text else None))
    return pending
