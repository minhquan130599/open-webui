"""One gate for new work items, whoever wrote them.

An item new to a channel's list (written this run by the tracker from a message or a file, added by the AI assistant
or by hand, a waiting entry approved) is set against the items already there before it stays:

1. the items closest to it in meaning (bge-m3, dedupe.MIN_MEANING) are the candidates; two items of different
   opportunity codes or two rows of one file are never candidates (dedupe's own rules);
2. the model is asked whether each pair is one work, then asked again the other way round (dedupe.review's check);
3. both answers "one work": the new item is merged into the one already there, and the merge is logged
   (edits.log_merges) so a rebuild makes it again;
4. the two answers disagree: the model is not sure. An item the tracker wrote goes to the waiting list with the
   item it may repeat, for a manager to add or delete; an item a person or the assistant added stays (a person
   chose to add it), the daily look over the whole list sees it again;
5. an item the user said is new after seeing the close items (edits.add_item confirmed_new) is not set against them.

Code never decides that two items are one work: it picks the pairs, and acts only on the model's two answers.
"""

import logging
from typing import Optional

from open_webui.tracker import dedupe

log = logging.getLogger(__name__)

PAIRS_MAX = 24  # pairs asked per run


async def _pairs(new: list, others: list) -> list[tuple]:
    """(item already there, new item) for each new item and the item closest to it, closest first; a new item may also
    repeat a new item written before it in the same run."""
    from open_webui.tracker import relevance
    from open_webui.tracker.identity import incompatible
    from open_webui.tracker.schema import _words, item_text

    pool = [*others, *new]
    texts = {i.id: item_text(i) for i in pool}
    scores = await relevance._matrix([texts[i.id] for i in new], [texts[i.id] for i in pool])
    order = {i.id: k for k, i in enumerate(new)}
    found: list[tuple[float, object, object]] = []
    for a, item in enumerate(new):
        best, partner = 0.0, None
        for b, other in enumerate(pool):
            if other.id == item.id or order.get(other.id, -1) >= a:
                continue  # itself, or a new item written after it (that one is paired with this one instead)
            if incompatible(texts[item.id], texts[other.id]) or dedupe._rows_of_one_file([item, other]):
                continue
            if scores is not None:
                score = float(scores[a, b])
            else:
                words, theirs = _words(texts[item.id]), _words(texts[other.id])
                score = len(words & theirs) / (min(len(words), len(theirs)) or 1)
            if score > best:
                best, partner = score, other
        floor = dedupe.MIN_MEANING if scores is not None else dedupe.MIN_WORDS
        if partner is not None and best >= floor:
            found.append((best, partner, item))
    found.sort(key=lambda f: f[0], reverse=True)
    return [(other, item) for _, other, item in found[:PAIRS_MAX]]


async def check_new(channel: str, state, new_ids: set[str], counts: dict, answers: list, today: Optional[str] = None,
                    written_by_hand: Optional[set[str]] = None, confirmed_new: Optional[set[str]] = None,
                    guard=None) -> tuple[dict[str, str], list[dict]]:
    """Set the new items (new_ids) against the list. Returns ({merged away: kept}, waiting-list entries for the items
    the model is not sure about); the state is changed in place (merged and set-aside items leave hang_muc).
    written_by_hand: new items a person or the assistant added (they stay when unsure); confirmed_new: not checked.
    guard(kept, item): at a channel level that checks who may change what (tracker.permits.merge_guard), None when
    the item's senders may bring its values to the kept item, else the waiting entry for them (then only the sources
    and details are merged)."""
    from open_webui.tracker.schema import to_review

    written_by_hand = written_by_hand or set()
    confirmed_new = confirmed_new or set()
    new = [i for i in state.hang_muc if i.id in new_ids and i.id not in confirmed_new]
    others = [i for i in state.hang_muc if i.id not in new_ids and dedupe._recent(i, today)]
    if not new or not (others or len(new) > 1):
        return {}, []
    pairs = await _pairs(new, others)
    if not pairs:
        return {}, []
    replies = await dedupe._ask(channel, pairs)
    said = [k for k, answer in enumerate(replies) if dedupe._same(answer)]
    again = await dedupe._ask(channel, [(pairs[k][1], pairs[k][0]) for k in said], per_call=1) if said else []
    merged: dict[str, str] = {}
    proposals: list[dict] = []
    unsure: list[tuple] = []
    record = []
    for k, answer in zip(said, again):
        kept, item = pairs[k]
        record.append({'giu': kept.id, 'moi': item.id, 'tra_loi': replies[k], 'hoi_lai': answer})
        if kept.id in merged or item.id in merged:
            continue
        if dedupe._same(answer):
            proposal = guard(kept, item) if guard else None
            dedupe.merge(kept, item, values=proposal is None)
            if proposal is not None:
                proposals.append(proposal)
            merged[item.id] = kept.id
            log.info('Tracker gate: %s: new "%s" is "%s" (#%s), merged', channel, item.ten[:80], kept.ten[:80], kept.id)
        elif item.id not in written_by_hand:
            unsure.append((item, kept))
    aside = {item.id for item, _ in unsure}
    state.hang_muc = [i for i in state.hang_muc if i.id not in merged and i.id not in aside]
    waiting = [
        to_review(item, f'Có thể trùng với việc «{kept.ten}» (#{kept.id}): hệ thống chưa chắc là cùng một việc. '
                        'Thêm vào tiến độ nếu là việc khác, xóa nếu trùng.')
        for item, kept in unsure
    ]
    counts['cong_cap'] = counts.get('cong_cap', 0) + len(pairs)
    if merged:
        counts['cong_gop'] = counts.get('cong_gop', 0) + len(merged)
    if waiting:
        counts['cong_cho_duyet'] = counts.get('cong_cho_duyet', 0) + len(waiting)
    answers.append({'cong_tao_viec': record, 'gop': merged, 'cho_duyet': sorted(aside)})
    return merged, waiting + proposals
