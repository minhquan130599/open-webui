"""Once a day, the open items of a channel are looked over for the same work written twice.

The same work can come in as two items over days (open, or done in the last week): a plan sent again in other words, a daily report and the monthly
plan naming one task differently, a message and a file row read in different runs. Each update only sees the items
close to its own messages; this pass looks at the whole list. Closeness (the embedding model, else shared words) only
picks the pairs worth asking; the model says, pair by pair, whether the two are one piece of work, with what each item
is and the messages that wrote it. Code merges the pairs the model confirms: the item recorded first stays, with the
other's sources and details, and each value from whichever item got it on the later day (WorkItem.moc).
"""

import logging
from typing import Optional

from open_webui.tracker import llm
from open_webui.tracker.schema import VALUE_FIELDS, _add_sources, _has_value, item_text

log = logging.getLogger(__name__)

PAIRS_MAX = 24  # pairs asked per day and channel
PAIRS_PER_CALL = 4  # 8 at once: the last call of hcm-bd4-report-khcv said "cùng KH, cùng nội dung" to 4 pairs of 8,
# PC06 Tây Ninh with PC06 An Giang among them (the same lesson as check.CHECK_BATCH)
MIN_MEANING = 0.80  # bge-m3 cosine of two items worth asking about
MIN_WORDS = 0.6  # without embeddings: share of the shorter item's words the other has
DETAILS_KEPT = 8

PROMPT = """Kênh dự án "{channel}". Danh sách việc đang theo dõi có thể ghi một việc hai lần (kế hoạch gửi lại bằng cách
viết khác, báo cáo ngày và kế hoạch tháng gọi một việc bằng hai tên, một tin nhắn và một dòng tệp).
<du_lieu>
{blocks}
</du_lieu>
Với từng cặp Q: hai việc A và B có phải CÙNG MỘT việc không: cùng việc của cùng đối tượng (khách hàng, mã, dự án, tỉnh,
đợt), cùng một lần làm, dù tên viết khác hay người được ghi khác nhau? Cùng loại việc nhưng khác đối tượng, một
lần khác (lần trước đã xong rồi mới giao lại), một bước khác hay một phần của việc kia (hai dòng khác nhau của một bảng
gửi cùng ngày là hai việc người lập bảng ghi riêng), hay chỉ cùng dự án, cùng người thì không. Không chắc thì false. Xét riêng từng cặp.
Trả về đúng một JSON có đủ các mục {labels}, trong mỗi mục viết lý do trước: {shape}"""


def _identity(item) -> str:
    lines = [item.ten]
    lines += [f'  · {d}' for d in item.chi_tiet[:4]]
    if item.vuong_mac:
        lines.append(f'  · vướng mắc: {item.vuong_mac}')
    if item.phu_trach:
        lines.append(f'  · phụ trách: {", ".join(item.phu_trach)}')
    if item.han:  # the steps of one plan are told apart by their dates and their rows
        lines.append(f'  · hạn: {item.han}')
    rows = _rows(item)
    origin = ('dòng ' + ', '.join(rows)) if rows else 'tin nhắn'
    lines.append(f'  · ghi từ {origin}' + (f', từ ngày {item.tao_luc}' if item.tao_luc else ''))
    return '\n'.join(lines)


def _rows(item) -> list[str]:
    """The table rows the item was read from, as its source keys say ("table:<sheet>:<row or code>#n")."""
    rows = []
    for source in item.nguon:
        if not source.startswith('table:'):
            continue
        sheet, _, place = source[len('table:'):].split('#')[0].rpartition(':')
        text = f'{place} của bảng "{sheet}"' if place.isdigit() else f'mã {place} của bảng "{sheet}"'
        if text not in rows:
            rows.append(text)
    return rows


async def candidate_pairs(items: list) -> list[tuple]:
    """The pairs of open items closest to each other, closest first: each item with its nearest other item."""
    from open_webui.tracker import relevance
    from open_webui.tracker.schema import _words

    if len(items) < 2:
        return []
    texts = [item_text(i) for i in items]
    scores = await relevance._matrix(texts, texts)
    pairs: dict[tuple, float] = {}
    if scores is not None:
        for a in range(len(items)):
            row = [(float(scores[a, b]), b) for b in range(len(items)) if b != a]
            score, b = max(row)
            if score >= MIN_MEANING:
                pairs[tuple(sorted((a, b)))] = score
    else:
        words = [_words(t) for t in texts]
        for a in range(len(items)):
            for b in range(a + 1, len(items)):
                shorter = min(len(words[a]), len(words[b])) or 1
                share = len(words[a] & words[b]) / shorter
                if share >= MIN_WORDS:
                    pairs[(a, b)] = share
    ranked = sorted(pairs, key=pairs.get, reverse=True)[:PAIRS_MAX]
    return [(items[a], items[b]) for a, b in ranked]


async def _ask(channel: str, pairs: list[tuple], per_call: int = PAIRS_PER_CALL) -> list[Optional[dict]]:
    import asyncio

    answers: list[Optional[dict]] = [None] * len(pairs)

    async def run(start: int) -> None:
        chunk = pairs[start : start + per_call]
        blocks = '\n'.join(f'=== Q{k} ===\nViệc A: {_identity(a)}\nViệc B: {_identity(b)}' for k, (a, b) in enumerate(chunk, 1))
        shape = '{' + ', '.join(f'"Q{k}": {{"ly_do": "dưới 15 từ", "cung_viec": true|false}}' for k in range(1, len(chunk) + 1)) + '}'
        one = {'type': 'object', 'properties': {'ly_do': {'type': 'string'}, 'cung_viec': {'type': 'boolean'}},
               'required': ['ly_do', 'cung_viec'], 'additionalProperties': False}
        labels = [f'Q{k}' for k in range(1, len(chunk) + 1)]
        schema = {'type': 'object', 'properties': {q: one for q in labels}, 'required': labels, 'additionalProperties': False}
        prompt = PROMPT.format(channel=channel, blocks=blocks, labels=', '.join(labels), shape=shape)
        try:
            reply = await llm.generate_text([{'role': 'user', 'content': prompt}], max_tokens=150 * len(chunk) + 200,
                                            purpose='tracker_dedupe', json_schema=schema)
            answer = llm.extract_json(reply)
        except Exception as error:
            log.info('Tracker dedupe: answer not read (%s)', error)
            return
        for k in range(len(chunk)):
            given = answer.get(f'Q{k + 1}') if isinstance(answer, dict) else None
            answers[start + k] = given if isinstance(given, dict) else None

    await asyncio.gather(*(run(s) for s in range(0, len(pairs), per_call)))
    return answers


def _same(answer: Optional[dict]) -> bool:
    return bool(answer) and (answer.get('cung_viec') is True or str(answer.get('cung_viec')).lower() == 'true')


def merge(keep, drop) -> None:
    """drop's work into keep: sources, details, and each value from the item that got it on the later day."""
    keep.nguon = _add_sources(keep.nguon, drop.nguon)
    for detail in drop.chi_tiet:
        if detail not in keep.chi_tiet:
            keep.chi_tiet = [*keep.chi_tiet, detail][-DETAILS_KEPT:]
    for field in VALUE_FIELDS:
        if _has_value(drop, field) and (not _has_value(keep, field) or (drop.moc.get(field) or '') > (keep.moc.get(field) or '')):
            setattr(keep, field, getattr(drop, field))
            if drop.moc.get(field):
                keep.moc[field] = drop.moc[field]
            if field == 'phu_trach':
                keep.phu_trach_links = {**keep.phu_trach_links, **drop.phu_trach_links}
                keep.chua_giao = False
            if field == 'trang_thai':
                keep.hoan_thanh_luc = drop.hoan_thanh_luc
            if field == 'han':
                keep.han_gio = drop.han_gio
    keep.cap_nhat_luc = max(keep.cap_nhat_luc or '', drop.cap_nhat_luc or '') or None


DONE_DAYS = 7  # work done within this many days is looked over too: the same work recorded twice is often closed twice


def _recent(item, today: Optional[str]) -> bool:
    import datetime

    if item.trang_thai != 'hoan_thanh':
        return True
    if not today or not item.hoan_thanh_luc:
        return False
    try:
        done = datetime.date.fromisoformat(item.hoan_thanh_luc[:10])
        return (datetime.date.fromisoformat(today[:10]) - done).days <= DONE_DAYS
    except ValueError:
        return False


async def review(channel: str, state, counts: dict, answers: list, today: Optional[str] = None) -> set[str]:
    """Merge the items the model says are one piece of work (open ones, and work done in the last DONE_DAYS days);
    returns the ids merged away."""
    items = [i for i in state.hang_muc if _recent(i, today)]
    pairs = await candidate_pairs(items)
    if not pairs:
        return set()
    replies = await _ask(channel, pairs)
    # A merge drops an item: each pair said to be one work is asked once more alone, the two items the other way
    # round, and merged only when that answer agrees (a batched "same" alone merged two provinces' work, khcv).
    said_same = [k for k, answer in enumerate(replies) if _same(answer)]
    again = await _ask(channel, [(pairs[k][1], pairs[k][0]) for k in said_same], per_call=1) if said_same else []
    confirmed = {k: answer for k, answer in zip(said_same, again)}
    merged: dict[str, str] = {}
    record = []
    for k, ((a, b), answer) in enumerate(zip(pairs, replies)):
        record.append({'a': a.id, 'b': b.id, 'tra_loi': answer, **({'hoi_lai': confirmed[k]} if k in confirmed else {})})
        if not _same(answer):
            continue
        if not _same(confirmed.get(k)):
            counts['ra_trung_bac'] = counts.get('ra_trung_bac', 0) + 1
            continue
        if a.id in merged or b.id in merged:  # each item merged once a day: A like B and B like C is not A like C
            continue
        keep, drop = sorted((a, b), key=lambda i: (i.tao_luc or '9999', -len(i.nguon)))
        merge(keep, drop)
        merged[drop.id] = keep.id
    state.hang_muc = [i for i in state.hang_muc if i.id not in merged]
    counts['ra_trung_cap'] = counts.get('ra_trung_cap', 0) + len(pairs)
    if merged:
        counts['ra_trung_gop'] = counts.get('ra_trung_gop', 0) + len(merged)
    answers.append({'ra_trung': record, 'gop': merged})
    return set(merged)
