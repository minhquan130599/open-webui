import asyncio
import logging
import re
import time
from dataclasses import replace
from typing import Optional

from open_webui.models.channels import Channels
from open_webui.models.messages import Message
from open_webui.models.users import Users
from open_webui.tracker import llm, media, relevance
from open_webui.tracker.config import (
    TRACKER_BATCH_MAX_CHARS,
    TRACKER_BATCH_MAX_MESSAGES,
    TRACKER_DEDUPE_DAILY,
    TRACKER_FILES_AT_ONCE,
    TRACKER_GROUP_MAX_CHARS,
    TRACKER_GROUP_MAX_MESSAGES,
    TRACKER_GROUP_WEIGHT_CHARS,
    TRACKER_MAX_TOKENS,
    TRACKER_RETRY_MAX_TOKENS,
    TRACKER_MESSAGE_MAX_CHARS,
    TRACKER_RECONCILE,
    TRACKER_STATE_MAX_CHARS,
    TRACKER_TAIL_LIMIT,
    TRACKER_TAIL_MAX_CHARS,
    TRACKER_TIMEZONE,
)
from open_webui.tracker.models import Trackers
from open_webui.tracker.prompts import (
    PromptMessage,
    build_update_messages,
    format_message_line,
    state_prompt_chars,
    format_time,
    get_tz,
    is_trivial,
    two_tier_items,
)
from open_webui.tracker import assign, channel_config, chat_edits, check, dedupe, recheck, timelog, worklog
from open_webui.tracker.people import link_owners
from open_webui.tracker.schema import (
    SCHEMA_VERSION,
    Assignment,
    NewItem,
    PendingItem,
    WorkItem,
    apply_delta,
    drop_marked_files,
    ensure_item_ids,
    item_text,
    items_prompt_chars,
    load_state,
    new_item_id,
    normalize_key,
    render_state_markdown,
    to_review,
)

log = logging.getLogger(__name__)

TZ = get_tz(TRACKER_TIMEZONE)
MAX_EDITED_PER_BATCH = 20
# How often a channel is retried while a posted file is still being extracted.
FILE_RETRY_NS = 20 * 1_000_000_000
# The AI assistant and the tracker never both write the same message (báo-cáo-1-2, 17/12/2026: one item twice):
# - a message the assistant's edit tool acted on carries its tag (Message.meta['tracker_ai'], tracker.chat_edits:
#   saved, or shown to the sender and waiting for their yes) and is not read: what was saved comes in as edits;
# - a message the assistant is still answering (it calls the assistant or replies to its message, and the reply is not
#   done) is read only when the reply is done, so its tag is there by then. A long answer (a big file, the terminal)
#   is waited for as long as its reply keeps changing; one that stopped changing for AI_REPLY_STALE_NS (the model
#   failed), has no reply AI_REPLY_START_NS after the message (the assistant was not started), or runs past
#   AI_REPLY_MAX_NS is read anyway.
# Every other message is read, those the assistant answered without saving anything too (a question, a failed reply,
# the files posted with it), so nothing is lost (tracker.claims). The same work written from two different
# messages goes through the gate for new items (tracker.gate).
AI_REPLY_START_NS = 60 * 1_000_000_000
AI_REPLY_STALE_NS = 5 * 60 * 1_000_000_000
AI_REPLY_MAX_NS = 30 * 60 * 1_000_000_000
AI_REPLY_RETRY_NS = 15 * 1_000_000_000


def is_tracked_message(message: Message) -> bool:
    """Model replies, automation prompts and the tracker's own notices of changes made by hand (tracker.edits) are not
    project evidence."""
    meta = message.meta or {}
    return not (meta.get('model_id') or meta.get('automation_id') or meta.get('tracker_edit'))


def _file_names(message: Message) -> list[str]:
    files = (message.data or {}).get('files') or []
    return [str(f.get('name') or f.get('filename') or 'tệp') for f in files if isinstance(f, dict)]


async def unprocessed_files(channel_id: str) -> list[str]:
    """Files posted after the last tracker update ("name (gửi HH:MM dd/mm)"): not in the project status yet."""
    row = await Trackers.get_state(channel_id)
    watermark = row.watermark if row else 0
    lines = []
    for message in await Trackers.get_tail_messages(channel_id, watermark, TRACKER_TAIL_LIMIT):
        if is_tracked_message(message):
            lines += [f'{name} (gửi {format_time(message.created_at, TZ)})' for name in _file_names(message)]
    return lines


_MODEL_MENTION_RE = re.compile(r'<@M:([^|>]+)(?:\|([^>]+))?>')
_OTHER_MENTION_RE = re.compile(r'<@[A-Z]:([^|>]+)(?:\|([^>]+))?>')


def ai_mentions(content: str) -> list[str]:
    """Names (label and id) of the AI models mentioned in a message."""
    names = []
    for model_id, label in _MODEL_MENTION_RE.findall(content or ''):
        names += [model_id] + ([label] if label else [])
    return names


def _readable(content: str) -> str:
    """Mentions as the reader sees them: an AI model as a request to the assistant, a person as @Name."""
    content = _MODEL_MENTION_RE.sub(lambda m: f'[gọi trợ lý AI "{m.group(2) or m.group(1)}"]', content or '')
    return _OTHER_MENTION_RE.sub(lambda m: '@' + (m.group(2) or m.group(1)), content)


async def _to_prompt_messages(messages: list[Message], edited_ids: set[str]) -> list[PromptMessage]:
    user_ids = list({m.user_id for m in messages if m.user_id})
    names = {u.id: u.name for u in await Users.get_users_by_user_ids(user_ids)} if user_ids else {}
    result = []
    for m in messages:
        meta = m.meta or {}
        if meta.get('webhook'):
            name = 'Webhook'
        elif m.app_id:
            name = 'Ứng dụng'
        else:
            name = names.get(m.user_id, 'Không rõ')
        result.append(
            PromptMessage(
                id=m.id,
                created_at=m.created_at,
                user_name=name,
                content=_readable(m.content or ''),
                parent_id=m.parent_id,
                edited=m.id in edited_ids,
                edited_at=(getattr(m, 'updated_at', None) or None) if m.id in edited_ids else None,
                files=_file_names(m),
                asks_ai=bool(ai_mentions(m.content or '')),
                ai_edits=chat_edits.tags(meta),
            )
        )
    return result


def _select_batch(messages: list[Message]) -> tuple[list[Message], int]:
    """Pick relevant messages within the char budget; returns them and the new watermark.

    The watermark only advances past messages that were either included or skipped as irrelevant,
    so nothing is lost when the budget cuts a batch short.
    """
    selected, used = [], 0
    watermark = None
    for m in messages:
        if not is_tracked_message(m) or is_trivial(m.content or '', _file_names(m)):
            watermark = m.created_at
            continue
        size = min(len(m.content or ''), TRACKER_MESSAGE_MAX_CHARS) + 80
        if selected and used + size > TRACKER_BATCH_MAX_CHARS:
            break
        selected.append(m)
        used += size
        watermark = m.created_at
    return selected, watermark


def saved_by_ai(message: Message) -> bool:
    """The assistant's edit tool saved this message's work (its tag, chat_edits). Used for messages with no claim
    (tagged before claims were kept); a tag that only waited for the sender does not keep the message from the
    tracker, so nothing is lost when nobody answered."""
    return any(isinstance(e, dict) and e.get('trang_thai') == chat_edits.SAVED
               for e in (message.meta or {}).get(chat_edits.META_KEY) or [])


def left_to_ai(message: Message, claim, now: int) -> bool:
    """The tracker does not read this message: the assistant holds it (claims.skips), or, with no claim, saved it."""
    from open_webui.tracker import claims

    return claims.skips(claim, now) if claim is not None else saved_by_ai(message)


def awaiting_ai(
    messages: list[Message], replies: dict[str, list[tuple[bool, int]]], asks: set[str], now: int
) -> Optional[Message]:
    """The first of messages the assistant is still answering: it asks the assistant (asks: calls it or replies to its
    message) and no reply exists yet, or a reply is not done and still changing (replies: (done, last update) each)."""
    for message in messages:
        age = now - (message.created_at or 0)
        if age >= AI_REPLY_MAX_NS:
            continue
        answers = replies.get(message.id)
        if answers is None:
            if message.id in asks and age < AI_REPLY_START_NS:
                return message
            continue
        if any(not done and now - updated < AI_REPLY_STALE_NS for done, updated in answers):
            return message
    return None


async def _awaiting_ai(channel_id: str, messages: list[Message]) -> Optional[Message]:
    from open_webui.tracker import config

    now = time.time_ns()
    recent = [m for m in messages if now - (m.created_at or 0) < AI_REPLY_MAX_NS]
    if not config.TRACKER_ENABLE_CHANNEL_EDITS or not recent:
        return None
    replies = await Trackers.get_ai_replies(channel_id, {m.id for m in recent})
    targets = {m.reply_to_id for m in recent if getattr(m, 'reply_to_id', None)}
    to_model = {
        t.id for t in (await Trackers.get_messages_by_ids(channel_id, targets) if targets else [])
        if (t.meta or {}).get('model_id')
    }
    asks = {m.id for m in recent if ai_mentions(m.content or '') or getattr(m, 'reply_to_id', None) in to_model}
    return awaiting_ai(messages, replies, asks, now)


async def _summarize_batch_attachments(
    channel_id: str, batch: list[Message], extractions: dict[str, list[dict]], skip: frozenset = frozenset()
) -> tuple[list[Message], dict[str, list[str]], Optional[Message], bool]:
    """Summarize attachments in message order.

    Returns (batch, summaries, stop, waiting). The batch is cut before `stop` when its files are still
    being extracted by Open WebUI (waiting=True), or when its summaries would push the batch well past the
    char budget (waiting=False, processed in the next run).
    """
    summaries: dict[str, list[str]] = {}
    used = 0
    # The files of the batch are read side by side first (a few at a time; the same content once, media._reading);
    # the loop below then takes each reading in message order. Read one after the other, the 29 spreadsheets of
    # bd2-report-proj-26 kept the model ~1.7 calls busy out of the 8 it serves at once.
    with_files = [m for m in batch if _file_names(m)]
    if len(with_files) > 1:
        gate = asyncio.Semaphore(TRACKER_FILES_AT_ONCE)

        async def ahead(message: Message) -> None:
            async with gate:
                try:
                    await media.summarize_attachments(channel_id, message, skip)
                except Exception as error:  # the loop below reads it again and handles the error
                    log.info('Tracker: reading ahead the files of %s failed (%s)', message.id, error)

        await asyncio.gather(*(ahead(m) for m in with_files))
    for index, message in enumerate(batch):
        used += min(len(message.content or ''), TRACKER_MESSAGE_MAX_CHARS) + 80
        if not _file_names(message):
            continue
        result = await media.summarize_attachments(channel_id, message, skip)
        if result.pending:
            return batch[:index], summaries, message, True
        used += sum(len(line) for line in result.lines)
        if index and used > TRACKER_BATCH_MAX_CHARS * 1.4:
            return batch[:index], summaries, message, False
        summaries[message.id] = result.lines
        if result.extractions:
            extractions[message.id] = result.extractions
    return batch, summaries, None, False


# Work rows read from a file go to the update model with their message, a few dozen per call: it decides which are
# items (new, or already listed, maybe from an older version of the file) and which are not work to follow.
CANDIDATES_PER_CALL = 25
CANDIDATE_CALL_CHARS = 9000


def _row_print(entry: dict, key: str) -> str:
    """What a file row says, wherever it is in the file (sheet, name, owners, deadline, status, progress, blocker,
    details, the row's text): equal for the same row in a newer version of the file that did not change it."""
    import hashlib

    sheet = key.split(':', 2)[1] if key.startswith('table:') and key.count(':') >= 2 else ''
    parts = [sheet, entry.get('ten'), sorted(entry.get('phu_trach') or []), entry.get('han'), entry.get('trang_thai'),
             entry.get('tien_do'), entry.get('vuong_mac'), entry.get('chi_tiet') or [], entry.get('trich_dan'),
             key.rsplit('#', 1)[-1] if '#' in key else '']
    return hashlib.sha256(repr(parts).encode()).hexdigest()[:32]


def _candidate(entry: dict, result: dict) -> dict:
    """A work row read from a file (extract.py), as shown to the update model: what was read, and where."""
    key = entry.get('khoa') or ''
    where = ''
    if key.startswith('table:') and key.count(':') >= 2:
        where = f'sheet "{key.split(":", 2)[1]}" dòng {entry.get("dong") or key.split(":", 2)[2].split("#")[0]}'
    elif entry.get('trang'):
        where = f'trang {entry["trang"]}'
    quote = str(entry.get('trich_dan') or '').strip()
    return {
        'print': _row_print(entry, key),
        'ten': str(entry.get('ten') or '').strip(),
        'phu_trach': [str(o) for o in entry.get('phu_trach') or [] if str(o).strip()],
        'ben_ngoai': [str(o) for o in entry.get('ben_ngoai') or [] if str(o).strip()],
        'bat_dau': entry.get('bat_dau'),
        'han': entry.get('han'),
        # A status the file does not write (fastrows: no status cell, no progress) is not the file's word.
        'trang_thai': entry.get('trang_thai') if entry.get('trang_thai_tu_tep', True) else None,
        'tien_do': entry.get('tien_do'),
        'vuong_mac': entry.get('vuong_mac'),
        'ma': entry.get('ma_viec'),
        'chi_tiet': [str(d) for d in entry.get('chi_tiet') or [] if str(d).strip()],
        'trich': quote if normalize_key(quote) != normalize_key(entry.get('ten') or '') else '',
        'verified': bool(entry.get('xac_minh', True)),
        'noi': where,
        'key': key,
        'file_id': result.get('file_id'),
        'file_name': result.get('name'),
    }


def _file_candidates(results: list[dict], archive: list, sent_ns: int, marked: frozenset) -> list[dict]:
    """The work rows of a message's files, for the model. Files marked as reference material are left out, and so
    are rows of an item closed or cancelled in the channel AFTER the file was sent (closed work stays closed when the
    file is read again). A file sent after the closing is new information: its rows are shown like any other.

    Only rows of the very file the closed item came from are left out here (same file, same row or same name): a row
    key ("Sheet1" row 5) or a name means nothing across files. A row of another file (a new version of the table) is
    shown to the model next to the closed items, which tells whether it is that closed work (filerows)."""
    closed_names: dict[tuple[str, str], int] = {}
    closed_rows: dict[tuple[str, str], int] = {}
    for entry in archive or []:
        when = entry.get('archived_at') or 0
        files = [s[5:] for s in entry.get('nguon') or [] if s.startswith('file:')]
        name = normalize_key(entry.get('ten') or '')
        for file_id in files:
            closed_names[(file_id, name)] = max(closed_names.get((file_id, name), 0), when)
            for source in entry.get('nguon') or []:
                if source.startswith('table:'):
                    closed_rows[(file_id, source)] = max(closed_rows.get((file_id, source), 0), when)
    rows = []
    for result in results or []:
        file_id = result.get('file_id') or ''
        if file_id in marked:
            continue
        for entry in result.get('items') or []:
            if not str(entry.get('ten') or '').strip():
                continue
            key = entry.get('khoa') or ''
            closed = max(
                closed_names.get((file_id, normalize_key(entry['ten'])), 0),
                *(closed_rows.get((file_id, k), 0) for k in {key, key.split('#')[0]} if k),
                0,
            )
            if closed and closed >= sent_ns:
                continue
            rows.append(_candidate(entry, result))
    return rows


def _split_long(messages: list[PromptMessage]) -> list[PromptMessage]:
    """Break a message longer than the per-message limit into parts that are all read, instead of cutting it."""
    limit = TRACKER_MESSAGE_MAX_CHARS
    result = []
    for message in messages:
        content = message.content or ''
        if len(content) <= limit:
            result.append(message)
            continue
        parts = [content[i : i + limit] for i in range(0, len(content), limit)]
        for index, part in enumerate(parts, 1):
            result.append(
                replace(
                    message,
                    content=part,
                    part=f'{index}/{len(parts)}',
                    attachments=message.attachments if index == 1 else [],
                )
            )
    return result


def _prompt_groups(messages: list[PromptMessage]) -> list[list[PromptMessage]]:
    """Consecutive groups, in order, that each fit one call: by length, each message weighing its length /
    TRACKER_GROUP_WEIGHT_CHARS (at least 1), up to TRACKER_GROUP_MAX_MESSAGES of weight and TRACKER_GROUP_MAX_CHARS of
    text (config). Two parts of one message never share a call (a call names each message once)."""
    groups, current, used, weight = [], [], 0, 0.0
    for message in messages:
        size = len(message.content or '') + sum(len(a) for a in message.attachments) + 80
        heavy = max(1.0, size / max(TRACKER_GROUP_WEIGHT_CHARS, 1))
        if current and (
            used + size > TRACKER_GROUP_MAX_CHARS
            or weight + heavy > TRACKER_GROUP_MAX_MESSAGES
            or any(m.id == message.id for m in current)
        ):
            groups.append(current)
            current, used, weight = [], 0, 0.0
        current.append(message)
        used += size
        weight += heavy
    if current:
        groups.append(current)
    return groups


def _watermark_before(messages: list[Message], stop: Message, fallback: int) -> int:
    earlier = [m.created_at for m in messages if m.created_at < stop.created_at]
    return max(earlier) if earlier else fallback


async def _ai_names(messages: list[Message]) -> set[str]:
    """Names an AI model goes by here: mentioned in the batch, or any model configured in Open WebUI."""
    names = {normalize_key(n) for m in messages for n in ai_mentions(m.content or '')}
    try:
        from open_webui.models.models import Models

        for model in await Models.get_all_models():
            names |= {normalize_key(model.id), normalize_key(model.name or '')}
    except Exception as error:
        log.warning('Tracker: model names unavailable (%s)', error)
    return {n for n in names if n} | {'tro ly ai'}


def _drop_ai_tasks(state, old_state, messages: list[Message], names: set[str], today: str) -> list[dict]:
    """Guard after the update LLM: an AI model is never an owner. A new item that only comes from requests to the
    assistant is dropped when the assistant was its only doer ("@Knight lọc các việc hạn tháng 11": a question, not
    project work). One with nobody to do it ("@Knight bổ sung đầu việc Y") may be real work added through the
    assistant: it is not dropped but returned for the waiting list a manager confirms. People named next to the
    assistant keep the item. Returns the waiting-list entries."""
    asks = {f'msg:{m.id}' for m in messages if ai_mentions(m.content or '') and not _file_names(m)}
    known = {item.id for item in old_state.hang_muc}
    kept, waiting = [], []
    for item in state.hang_muc:
        owners = [o for o in item.phu_trach if normalize_key(o) not in names]
        had_ai = len(owners) != len(item.phu_trach)
        item.phu_trach = owners
        # Given to a role or team ("các AM") through the assistant is real work, even with nobody resolved yet.
        if item.id not in known and item.nguon and set(item.nguon) <= asks and not owners and not item.nhom:
            if had_ai:
                log.info('Tracker: dropped "%s", work asked of the AI assistant', item.ten)
                continue
            log.info('Tracker: "%s" was added through the AI assistant with nobody to do it; waits for a manager', item.ten)
            data = item.model_dump(exclude={'nguon'})
            waiting.append(
                PendingItem(**{**data, 'chua_giao': True, 'cap_nhat_luc': today}, tin_lien_quan=list(item.nguon)).model_dump()
            )
            continue
        kept.append(item)
    state.hang_muc = kept
    for step in state.viec_tiep_theo:
        step.phu_trach = [o for o in step.phu_trach if normalize_key(o) not in names]
    return waiting


CLOSED_SHOWN = 5
CLOSED_OWN_SHOWN = 60  # in a rebuild: closed items made from the messages being read
CLOSED_MIN_SCORE = 0.55  # bge-m3 cosine; below it a closed item is not about these messages
CLOSED_MIN_WORDS = 2  # without embeddings: words shared with the messages


async def _closed_for_prompt(archive_by_id: dict[str, dict], texts: list[str], sent: frozenset = frozenset()) -> list[dict]:
    """The closed or cancelled items closest to these messages, shown to the model so it can tell work done again
    or reopened from new work (it never saw them before). Chosen by meaning (the embedding model), else by shared
    words; the decision itself is the model's.

    sent: in a rebuild, the ids of the messages read now. Every closed item made from one of them is shown first: the
    model is about to meet that work again, and one it is not shown comes back as open work."""
    own = [e for e in archive_by_id.values()
           if sent and any(str(s).startswith('msg:') and s[4:] in sent for s in e.get('nguon') or [])][-CLOSED_OWN_SHOWN:]
    own_ids = {e['id'] for e in own}
    entries = [e for e in archive_by_id.values() if e['id'] not in own_ids][-200:]
    if not entries:
        return own
    item_texts = [' '.join([e.get('ten') or '', *(e.get('chi_tiet') or [])[:3], *(e.get('phu_trach') or [])]) for e in entries]
    scores = await relevance.item_scores(item_texts, texts)
    if scores is None:
        from open_webui.tracker.schema import _words

        asked = _words(' '.join(texts))
        scores = [float(len(_words(t) & asked)) for t in item_texts]
        floor = CLOSED_MIN_WORDS
    else:
        floor = CLOSED_MIN_SCORE
    ranked = sorted(range(len(entries)), key=lambda i: scores[i], reverse=True)
    return own + [entries[i] for i in ranked[:CLOSED_SHOWN] if scores[i] >= floor]


def _group_time(group: list[PromptMessage]) -> int:
    """When the messages of a call were sent (the latest). An edit or a deletion happens now, whatever the date of
    the message it changes."""
    if any(m.deleted or (m.edited and not m.edited_at) for m in group):
        return time.time_ns()
    # An edit is dated when it was made (a run reading old edits, a rebuild, dates them as they happened: khcv's to-do
    # of 01/12 edited that day, read on 04/12, overwrote the 02/12 plan's deadlines as "news of 04/12").
    return min(max((m.edited_at if m.edited else m.created_at) or m.created_at for m in group), time.time_ns())


ANSWERS_MAX_CHARS = 20_000


def _clip_answers(answers: list[dict]) -> list[dict]:
    """The model's answers kept with a batch record, newest dropped first past ANSWERS_MAX_CHARS (a rebuild)."""
    import json

    kept, used = [], 0
    for answer in answers:
        size = len(json.dumps(answer, ensure_ascii=False))
        if kept and used + size > ANSWERS_MAX_CHARS:
            kept.append({'luoc_bo': len(answers) - len(kept)})
            break
        kept.append(answer)
        used += size
    return kept


def _answer_record(delta) -> dict:
    """The model's answer as it wrote it, for the batch record: how each new item was given (giao_cho) and what it
    was related to are kept too, although they are not stored on the item."""
    data = delta.model_dump(mode='json', exclude_defaults=True)
    for out, new in zip(data.get('hang_muc_moi') or [], delta.hang_muc_moi):
        if new.giao_cho is not None:
            out['giao_cho'] = new.giao_cho.model_dump(mode='json', exclude_defaults=True)
        if new.viec_cu:
            out['viec_cu'], out['quan_he'] = new.viec_cu, new.quan_he
    return data


def _quoted_drops(delta, texts: list[str], counts: dict) -> list[str]:
    """Files the model says the messages put aside, kept only when the sentence it quotes is in one of them: removing
    a file's items is never done on the model's word alone (it once dropped three trackers on "update thêm")."""
    said = ' '.join(f' {normalize_key(t)} ' for t in texts)
    kept = []
    for index, name in enumerate(delta.bo_tep):
        quote = delta.bo_tep_trich[index] if index < len(delta.bo_tep_trich) else ''
        if name and normalize_key(quote) and f' {normalize_key(quote)} ' in said:
            kept.append(name)
        else:
            counts['bo_tep_khong_bang_chung'] = counts.get('bo_tep_khong_bang_chung', 0) + 1
            log.info('Tracker: file "%s" not put aside: the quote "%s" is not in the messages', name, quote)
    return kept


COVER_NOTE = """

Câu trả lời trước của bạn chưa có kết quả cho các tin sau (các tin khác đã được ghi nhận, không ghi lại):
{missing}
Với từng tin này: ghi việc tin tạo ra hoặc thay đổi (task có source là mã tin đó), hoặc ghi mã tin vào "no_task" kèm lý do. Một tin không nói về việc được tạo từ tin gửi sau nó (cột "nguồn": "từ mX"). Chỉ trả về phần cho các tin này, cùng mẫu JSON."""


def _changes_before_their_items(delta, state, ref_map: dict[str, str], group: list, counts: dict) -> None:
    """A change written from a message for an item that was made from messages sent after it (a file of the same
    batch is read before the batch's messages): the message cannot be about that item, so the change is dropped and
    the message is asked about again (_cover_messages). Only the order of the messages is checked. An item keeps its latest sources
    only (MAX_SOURCES): one made on an earlier day (tao_luc) was there, whatever newer versions of its file left in its sources
    ("đã hoàn thành" of 09/12 was dropped from work of the 01/12 plan, org_sys_kehoachduan)."""
    sent = {f'msg:{m.id}': m.created_at for m in group}
    items = {item.id: item for item in state.hang_muc}
    kept = []
    for change in delta.cap_nhat:
        item = items.get(change.id)
        said = [sent[ref_map[r]] for r in change.nguon if ref_map.get(r) in sent]
        made = [s for s in (item.nguon if item else []) if s.startswith('msg:')]
        there = bool(said and item and item.tao_luc and item.tao_luc < format_time(max(said), TZ)[:10])
        if said and made and not there and all(s in sent for s in made) and max(said) < min(sent[s] for s in made):
            counts['cap_nhat_truoc_khi_co_viec'] = counts.get('cap_nhat_truoc_khi_co_viec', 0) + 1
            log.info('Tracker: change for "%s" dropped, its message was sent before the item was made', item.ten)
            continue
        kept.append(change)
    delta.cap_nhat = kept


def _covered_refs(delta, needed: list[str]) -> set[str]:
    """The messages the answer gives an outcome: a source of anything it wrote, or a message it says has no work.
    With one message, whatever the answer wrote is about it (its sources are filled in the same way later)."""
    covered = set(delta.khong_viec) | set(delta.chua_ro)
    entries = [*delta.hang_muc_moi, *delta.cap_nhat, *delta.rut, *delta.quyet_dinh_moi, *(delta.rui_ro or []),
               *(delta.viec_tiep_theo or []), *delta.vai_tro_moi]
    for entry in entries:
        covered |= set(getattr(entry, 'nguon', None) or [])
    if len(needed) == 1 and entries:
        covered |= set(needed)
    return covered


async def _cover_messages(
    chat_messages: list[dict], delta, needed: list[str], texts: dict[str, str], refs: list[str], item_ids: list[str],
    counts: dict, answers: list[dict], screen=None,
) -> list[str]:
    """Every message read gets an outcome, as every file row does: a message the answer says nothing about (neither a
    source of what it wrote nor in "no_task") is asked about once more, alone, with the same view. What the second
    answer writes for those messages is added to the first; code only checks which messages are covered, what a
    message means stays the model's call. screen(delta): the same structural checks as for the first answer, applied
    to the second before it is added. Returns the refs still without an outcome (shown to the managers)."""
    missing = [ref for ref in needed if ref not in _covered_refs(delta, needed)]
    if not missing:
        return []
    counts['tin_hoi_lai'] = counts.get('tin_hoi_lai', 0) + len(missing)
    note = COVER_NOTE.format(missing='\n'.join(f'- {ref}: «{_clip_text(texts.get(ref), 200)}»' for ref in missing))
    asked = [*chat_messages[:-1], {**chat_messages[-1], 'content': chat_messages[-1]['content'] + note}]
    try:
        again = await llm.generate_state_update(asked, refs=refs, item_ids=item_ids)
    except llm.TrackerOutputError as error:
        log.warning('Tracker: messages %s asked again could not be read: %s', missing, error)
        return missing
    if screen is not None:
        screen(again)
    wanted = set(missing)

    def about_missing(entry) -> bool:
        sources = set(getattr(entry, 'nguon', None) or [])
        return not sources or bool(sources & wanted)

    delta.hang_muc_moi += [n for n in again.hang_muc_moi if about_missing(n)]
    delta.cap_nhat += [c for c in again.cap_nhat if about_missing(c)]
    delta.quyet_dinh_moi += [d for d in again.quyet_dinh_moi if about_missing(d)]
    delta.vai_tro_moi += [r for r in again.vai_tro_moi if about_missing(r)]
    delta.khong_viec.update({ref: why for ref, why in again.khong_viec.items() if ref in wanted})
    delta.chua_ro.update({ref: info for ref, info in again.chua_ro.items() if ref in wanted})
    if len(missing) == 1:  # one message asked about: it is the source of what the second answer wrote
        for entry in [*delta.hang_muc_moi, *delta.cap_nhat]:
            if not entry.nguon:
                entry.nguon = list(missing)
    answers.append({'hoi_lai_tin': missing, 'thay_doi': _answer_record(again)})
    still = [ref for ref in missing if ref not in _covered_refs(delta, needed)]
    counts['tin_chua_ro'] = counts.get('tin_chua_ro', 0) + len(still)
    return still


REREAD_NOTE = """

Bước kiểm tra cho thấy cách đọc sau của bạn chưa đúng (tin không nói về việc đó):
{wrong}
Đọc lại riêng các tin này: phần tin bạn đã ghi vào việc nêu trên nói về việc nào? Một việc mới (ghi task mới với tên,
người, hạn như tin viết), một việc đang có khác, không phải việc ("no_task"), hoặc một việc đang có mà không rõ là việc
nào ("unclear"). Các phần khác của tin đã được ghi, không ghi lại; việc mới đã ghi trong lô này: {kept}. Chỉ trả về phần
cho các tin này, cùng mẫu JSON."""


TWIN_MIN_WORDS = 2  # without embeddings: words a new item shares with an open item for it to be shown


def _twins(state):
    """For the check: the open items closest in meaning to each proposed new item (relevance.nearest, else shared
    words), shown so the model can say a new item is one of them (check.trung_voi), and the other new items of the same
    answer closest to it: a plan sent again later in the same batch wrote its steps as new work beside the steps of the
    first plan, and with no listed item to match, nothing asked whether they were one work (cahn26124: "PH04 phát hành
    công văn…" of M6 and "Khách hàng hành công văn…" of M15, two items). Only chooses what is shown."""
    async def nearest(queries: list[str], texts: list[str], k: int) -> list[list[int]]:
        from open_webui.tracker.identity import incompatible
        from open_webui.tracker.schema import _words

        ranked = await relevance.nearest(queries, texts, k)
        if ranked is not None:
            return ranked
        words = [_words(t) for t in texts]
        ranked = []
        for query in queries:
            asked = _words(query)
            scored = sorted((i for i in range(len(texts)) if not incompatible(query, texts[i])),
                            key=lambda i: len(words[i] & asked), reverse=True)
            ranked.append([i for i in scored[:k] if len(words[i] & asked) >= TWIN_MIN_WORDS])
        return ranked

    async def twins(news: list) -> dict:
        if not news:
            return {}
        open_items = [i for i in state.hang_muc if i.trang_thai != 'hoan_thanh']
        queries = [' '.join([n.ten, *n.chi_tiet[:2]]) for n in news]
        found: dict = {id(n): [] for n in news}
        if open_items:
            ranked = await nearest(queries, [item_text(i) for i in open_items], check.NEIGHBOURS)
            for n, r in zip(news, ranked):
                found[id(n)] += [open_items[i] for i in r]
        if len(news) > 1:  # the closest other new items (the check keeps those from earlier messages)
            ranked = await nearest(queries, queries, check.NEW_NEIGHBOURS + 1)
            for a, r in zip(news, ranked):
                found[id(a)] += [news[i] for i in r if news[i] is not a][: check.NEW_NEIGHBOURS]
            # Written from a message they share: always shown together (pentest M14 "đây là 1 việc" is a source of
            # both "Hoàn thiện hồ sơ kỹ thuật" and "Bàn giao bản final hồ sơ thầu"; the closest by meaning were two
            # other "gói Pentest BTC" milestones, so the pair was never asked).
            for a in news:
                found[id(a)] += [b for b in news if b is not a and set(a.nguon) & set(b.nguon)
                                 and all(b is not x for x in found[id(a)])]
        return {k: v for k, v in found.items() if v}

    return twins


def _item_sources(channel_id: str, items_by_id: dict, readable: dict):
    """For the check: the messages that wrote each item (its "msg:" sources), the ones read in this call taken from
    it, the others from the database. Used to ask whether a new message is about that item."""

    async def sources(item_ids: set[str]) -> dict:
        in_call = {m.id: m for m in readable.values()}
        wanted = {
            item_id: [s[4:] for s in items_by_id[item_id].nguon if s.startswith('msg:')]
            for item_id in item_ids if item_id in items_by_id
        }
        missing = {i for ids in wanted.values() for i in ids if i not in in_call}
        found = {}
        if missing:
            rows = await Trackers.get_messages_by_ids(channel_id, missing)
            found = {p.id: p for p in await _to_prompt_messages(rows, set())}
        known = {**found, **in_call}
        return {
            item_id: sorted((known[i] for i in ids if i in known), key=lambda m: m.created_at)
            for item_id, ids in wanted.items()
        }

    return sources


async def _reread_rejected(
    chat_messages: list[dict], delta, rejected: dict, readable: dict, ref_map: dict, refs: list[str],
    item_ids: list[str], state, archive_by_id: dict, channel_name: str, day: str, counts: dict, answers: list[dict],
    screen=None, item_sources=None, recorded_before: frozenset = frozenset(),
) -> list[dict]:
    """Messages whose only outcome was a change the check judged not about its item are read once more by the update
    model, told which reading was wrong: the message may give other work (a new task, another listed item), no work,
    or a change it does not say the item of. The second answer goes through the same check; what it confirms is added
    to the first answer. A message still without a confirmed outcome waits for a manager with the items it might change
    (as before this second reading). The model decides what a message means; code only routes the answers.
    rejected: {message refs: [(item name, why, owners, item id)]} (check.check_delta reread). recorded_before: messages
    with a confirmed outcome in the first answer (read again too; they need no waiting entry). Returns waiting entries."""
    wanted = {ref for message_refs in rejected for ref in message_refs}
    wrong = chr(10).join(f'- {", ".join(message_refs)}: cập nhật cho việc #{item_id} "{name}" ({why})'
                       for message_refs, guesses in rejected.items() for name, why, _, item_id in guesses)
    kept = '; '.join(f'"{new.ten}"' for new in delta.hang_muc_moi) or '(không có)'
    note = REREAD_NOTE.format(wrong=wrong, kept=kept)
    asked = [*chat_messages[:-1], {**chat_messages[-1], 'content': chat_messages[-1]['content'] + note}]
    counts['doc_lai_tin_bi_bac'] = counts.get('doc_lai_tin_bi_bac', 0) + len(wanted)
    recorded: set = set()
    pending: list[dict] = []
    covered: set = set()
    try:
        again = await llm.generate_state_update(asked, refs=refs, item_ids=item_ids)
    except llm.TrackerOutputError as error:
        log.warning('Tracker: rejected messages %s read again could not be read: %s', sorted(wanted), error)
        again = None
    if again is not None:
        if screen is not None:
            screen(again)
        refused = {(ref, item_id) for message_refs, guesses in rejected.items() for ref in message_refs
                   for *_, item_id in guesses}

        def about_wanted(entry) -> bool:
            sources = set(getattr(entry, 'nguon', None) or [])
            if not sources and len(wanted) == 1:
                entry.nguon = list(wanted)
                return True
            return bool(sources) and sources <= wanted

        # Only what the second answer says about these messages, and never the same change on the same item again.
        again.hang_muc_moi = [n for n in again.hang_muc_moi if about_wanted(n)]
        again.cap_nhat = [c for c in again.cap_nhat if about_wanted(c)
                          and not any((ref, c.id) in refused for ref in c.nguon)]
        again.chua_ro = {ref: info for ref, info in (again.chua_ro or {}).items() if ref in wanted}
        answers.append({'doc_lai_tin_bi_bac': sorted(wanted), 'thay_doi': _answer_record(again)})
        _closed_as_relations(again, archive_by_id, state.hang_muc)
        _unknown_ids_as_new(again, {i.id for i in state.hang_muc}, counts)
        pending += await check.check_delta(
            channel_name, again, {r: readable[r] for r in wanted if r in readable}, ref_map,
            {i.id: i for i in state.hang_muc}, day, counts, answers, recorded_out=recorded, item_sources=item_sources,
            closed=_closed_names(archive_by_id),
        )
        covered = recorded | set(again.chua_ro)  # a message the second answer calls unclear has its waiting entry
        delta.hang_muc_moi += again.hang_muc_moi
        delta.cap_nhat += again.cap_nhat
    still = {message_refs: guesses for message_refs, guesses in rejected.items()
             if not set(message_refs) <= covered | set(recorded_before)}
    pending += check.unclear_entries(still, readable, ref_map, day, set(), counts)
    counts['doc_lai_tin_bi_bac_ghi_nhan'] = counts.get('doc_lai_tin_bi_bac_ghi_nhan', 0) + len(wanted & recorded)
    return pending


# A message the update put in "no_task" is asked about once more, alone (no item list): a short question is read more
# closely than one message among many. Only messages that tag a person (<@U:…> markup the interface writes) are
# asked, a markup check, not a reading of the words; what the message means stays the model's call. Work found this
# way is proposed as new work of that message and goes through the same check as the update's own new work (is it
# work, the owner and deadline the message gives, is it an open item already). It used to wait for a manager only:
# requests to people the update read as "no change of a listed item" ("đề nghị phòng 2 update CRM … trước 12g 27/11",
# bd2-si-ent&sme; "@Long @Thủy update báo cáo tuần", bd2-sibca) were found with their people and left unassigned.
SECOND_LOOK_PROMPT = """Tin nhắn {ref} trong kênh dự án "{channel}", gửi bởi {sender} ngày {day}:
<du_lieu>
{text}
</du_lieu>{after}
Tin {ref} có giao việc cho ai, hoặc báo một việc cụ thể đã làm / đang làm không? Phần nhờ trợ lý AI làm (tra cứu, tổng
hợp, soạn văn bản, nhắc, tạo file) không phải việc; việc giao cho người hay việc người gửi báo trong tin đó vẫn là việc.
Trả về đúng một JSON: {{"viec": [{{"ten": "tên việc ngắn, bắt đầu bằng động từ", "nguoi": ["tên như trong tin"],
"han": "YYYY-MM-DD hoặc null", "tin_bo_sung": [{after_ids}]}}], "ly_do": "một câu"}} ("viec" rỗng khi không có)."""
# The messages sent right after the one asked about, in the same batch: a request is often completed by the next
# message ("deadline: 12g ngày 27/11/2026", bd2-sibca M8/M9). Seeing the message alone, the second look could never
# give that work its deadline. The model names in "tin_bo_sung" the shown messages that add to the work; they become
# its sources, so the check reads them like the update's own sources. Which messages are shown is position only.
SECOND_LOOK_AFTER = """
Các tin gửi ngay sau tin {ref} (chỉ để biết người, hạn, chi tiết chúng nói thêm cho việc của tin {ref}; việc riêng của
chúng không ghi ở đây). "tin_bo_sung" là mã các tin này nói thêm người, hạn hay chi tiết cho việc đó, rỗng nếu không có:
<du_lieu>
{lines}
</du_lieu>"""
SECOND_LOOK_FOLLOWING = 3
SECOND_LOOK_PARALLEL = 4
SECOND_LOOK_MAX = 20  # per update call


def _worth_second_look(original, text: str = '') -> bool:
    from open_webui.utils.channels import extract_mentions

    return any(m['id_type'] == 'U' for m in extract_mentions(getattr(original, 'content', '') or ''))


async def _second_look(
    channel_name: str, delta, readable: dict, raw: dict, counts: dict, answers: list[dict], day: str,
) -> None:
    """Asks again about the messages the update said had no work (see SECOND_LOOK_PROMPT); the work found is added
    to delta.hang_muc_moi as new work of that message (second_look_items), and the message leaves "no_task"."""
    import asyncio

    asked = [ref for ref in delta.khong_viec if ref in readable
             and _worth_second_look(raw.get(readable[ref].id), readable[ref].content)][:SECOND_LOOK_MAX]
    if not asked:
        return
    semaphore = asyncio.Semaphore(SECOND_LOOK_PARALLEL)
    order = list(readable)

    async def one(ref: str) -> list:
        message = readable[ref]
        text = '\n'.join([message.content or '', *message.attachments])[:4000]
        following = order[order.index(ref) + 1:][:SECOND_LOOK_FOLLOWING]
        after = SECOND_LOOK_AFTER.format(ref=ref, lines='\n'.join(
            f'[{r}] {readable[r].user_name} lúc {format_time(readable[r].created_at, TZ)[:16]}: '
            f'{_clip_text(readable[r].content, 600)}' for r in following
        )) if following else ''
        prompt = SECOND_LOOK_PROMPT.format(channel=channel_name, sender=message.user_name, text=text, ref=ref,
                                           day=format_time(message.created_at, TZ)[:10], after=after,
                                           after_ids=', '.join(f'"{r}"' for r in following))
        async with semaphore:
            try:
                reply = await llm.generate_text(
                    [{'role': 'user', 'content': prompt}], max_tokens=600, purpose='tracker_second_look'
                )
                answer = llm.extract_json(reply)
            except Exception as error:
                log.info('Tracker: second look at %s failed: %s', ref, error)
                return []
        if not isinstance(answer, dict):
            return []
        answers.append({'xem_lai_tin': ref, 'tra_loi': answer})
        return second_look_items(answer, ref, following)

    found = {ref: items for ref, items in zip(asked, await asyncio.gather(*(one(ref) for ref in asked))) if items}
    for ref, items in found.items():
        delta.hang_muc_moi += items
        for source in {ref, *(s for item in items for s in item.nguon)}:
            delta.khong_viec.pop(source, None)
    counts['tin_xem_lai'] = counts.get('tin_xem_lai', 0) + len(asked)
    counts['viec_tu_xem_lai'] = counts.get('viec_tu_xem_lai', 0) + sum(len(items) for items in found.values())


def second_look_items(answer: dict, ref: str, following: Optional[list[str]] = None) -> list[NewItem]:
    """The work a second look found in message `ref`, as new work of that message for the check (check.check_delta):
    the people as the model wrote them (the check asks whether the message gives them; assign.py resolves them).
    The messages shown after it that the model says add to this work (only ids it was shown) are its sources too."""
    out = []
    for work in answer.get('viec') or []:
        if not isinstance(work, dict) or not str(work.get('ten') or '').strip():
            continue
        people = [str(n).strip() for n in work.get('nguoi') or [] if str(n).strip()]
        due = str(work.get('han') or '').strip()
        extra = [r for r in dict.fromkeys(str(x).strip() for x in work.get('tin_bo_sung') or [])
                 if r in (following or []) and r != ref]
        out.append(NewItem(
            ten=_clip_text(str(work['ten']), 160), nguon=[ref, *extra],
            han=due if len(due) == 10 and due[4] == '-' and due[7] == '-' else None,
            giao_cho=Assignment(kieu='ten', ten=people) if people else None,
        ))
    return out


def _clip_text(text: Optional[str], limit: int) -> str:
    text = ' '.join((text or '').split())
    return text if len(text) <= limit else text[:limit] + '…'


def _promote_waiting(state, delta) -> set[str]:
    """Waiting entries a message gave an owner, a due date or progress (the model wrote a task with the entry's id):
    they join the progress, with their sources, and the change is applied to them like to any item."""
    waiting = {entry.id: entry for entry in state.cho_xac_nhan if not (entry.de_nghi_sua or entry.gio_cho)}
    proposals = [entry for entry in state.cho_xac_nhan if entry.de_nghi_sua or entry.gio_cho]
    promoted = set()
    for change in delta.cap_nhat:
        entry = waiting.pop(change.id, None)
        if entry is None:
            continue
        data = entry.model_dump(exclude={'tin_lien_quan', 'phu_trach_doc_duoc', 'ly_do'})
        state.hang_muc.append(WorkItem.model_validate({**data, 'nguon': list(entry.tin_lien_quan)}))
        promoted.add(entry.id)
        log.info('Tracker: waiting item "%s" joins the progress, a message gave it its details', entry.ten)
    state.cho_xac_nhan = [*waiting.values(), *proposals]
    return promoted


WAITING_SHOWN = 8


async def _closest(entries: list, entry_texts: list[str], texts: list[str], shown: int, min_score: float) -> list:
    """The entries closest to these messages by meaning (the embedding model), else by shared words."""
    if not entries:
        return []
    scores = await relevance.item_scores(entry_texts, texts)
    floor = min_score
    if scores is None:
        from open_webui.tracker.schema import _words

        asked = _words(' '.join(texts))
        scores = [float(len(_words(t) & asked)) for t in entry_texts]
        floor = CLOSED_MIN_WORDS
    ranked = sorted(range(len(entries)), key=lambda i: scores[i], reverse=True)
    return [entries[i] for i in ranked[:shown] if scores[i] >= floor]


def _withdraw(
    state, delta, ref_map: dict[str, str], edited_ids: set[str], counts: dict, review: Optional[list] = None
) -> list[str]:
    """Items an edited message no longer states, as the model read the new text ("withdraw"). Applied only when the
    ref is an edited message of this call and that message is a source of the item; an item made from a file row is
    left to _retract (files removed from the message). The message stops being a source; an item no other message
    backs leaves the progress for the waiting list (`review`), where a manager deletes it or adds it back. Returns
    the names of the items taken out."""
    removed = []
    for entry in delta.rut:
        item = next((i for i in state.hang_muc if i.id == entry.id), None)
        sources = {ref_map.get(ref) for ref in entry.nguon} & {f'msg:{i}' for i in edited_ids}
        if item is None or not sources or not sources & set(item.nguon) or any(
            s.startswith(('file:', 'table:')) for s in item.nguon
        ):
            counts['rut_khong_hop_le'] = counts.get('rut_khong_hop_le', 0) + 1
            continue
        if any(s.startswith('msg:') for s in item.nguon if s not in sources):
            item.nguon = [s for s in item.nguon if s not in sources]  # other messages still back it
            continue
        state.hang_muc = [i for i in state.hang_muc if i.id != item.id]
        removed.append(item.ten)
        if review is not None:  # its sources stay, so the manager can open the edited message
            review.append(to_review(item, 'Tin nguồn đã được sửa và không còn nói tới việc này'))
        # A change written for it in the same answer is dropped with it (it would come back as a new item).
        delta.cap_nhat = [c for c in delta.cap_nhat if c.id != item.id]
    delta.rut = []
    return removed


def _closed_names(archive) -> dict:
    """The closed items by id -> name, for the check (archive: id -> archived entry, or a set of ids)."""
    if not isinstance(archive, dict):
        return {}
    return {i: str((e or {}).get('ten') or '') for i, e in archive.items()}


def _closed_as_relations(delta, archive, open_items=()) -> None:
    """A task the model wrote with the id of a closed item it was shown is the closed work itself, done again or
    reopened ("relation"): the new item that says so (apply_delta decides what that does to the closed one).
    archive: the closed items by id (a set of ids is enough when their names are not needed). open_items: the
    items in the progress now."""
    from open_webui.tracker.schema import NewItem, normalize_key

    names = {i: str((e or {}).get('ten') or '') for i, e in archive.items()} if isinstance(archive, dict) else {}
    kept = []
    for change in delta.cap_nhat:
        if change.id not in archive:
            kept.append(change)
            continue
        closed_name = names.get(change.id) or ''
        if str(change.trang_thai or '').lower() in ('cancelled', 'canceled', 'huy') and not change.quan_he:
            # Cancelling work that is already closed: nothing to do (it made a waiting entry named "việc đã đóng"
            # asking to cancel it again). When that work was opened again and is in the progress under the same
            # name, the cancelling is about the open one (test-k9-meo M13: "Chuẩn bị tài liệu họp… / Trạng thái:
            # Hủy" written on the item cancelled before, the reopened one stayed open); it is checked as usual.
            key = normalize_key(closed_name)
            same = [i for i in open_items if key and normalize_key(i.ten) == key]
            if len(same) == 1:
                kept.append(change.model_copy(update={'id': same[0].id}))
            continue
        delta.hang_muc_moi.append(NewItem(
            # Without a name of its own the work is the closed one's (test-k9-meo M12 became an item named "việc đã
            # đóng").
            ten=change.ten or closed_name or 'việc đã đóng', viec_cu=change.id, quan_he=change.quan_he or 'cung_viec',
            bat_dau=change.bat_dau, han=change.han, han_gio=change.han_gio, trang_thai=change.trang_thai,
            tien_do=change.tien_do,
            vuong_mac=change.vuong_mac, nguon=change.nguon, giao_cho=change.giao_cho, ma=change.ma,
        ))
    delta.cap_nhat = kept


FILE_CONTEXT_BEFORE = 6
FILE_CONTEXT_AFTER = 6
FILE_CONTEXT_MESSAGE_CHARS = 300


async def _file_context(channel_id: str, message: PromptMessage) -> str:
    """The conversation around a message with files, for the model that decides what the files are for and which
    rows are tasks: what was asked before ("gửi anh khung mẫu", "báo cáo tuần này") and said after ("file này chỉ để
    tham khảo", "@Thủy cập nhật giúp") often tells. Only the nearest messages are shown; the model judges which of
    them are about the file."""
    try:
        older, newer = await Trackers.get_messages_near(
            channel_id, message.id, message.created_at, message.parent_id, FILE_CONTEXT_BEFORE, FILE_CONTEXT_AFTER
        )
    except Exception as error:  # the files are still read without it
        log.warning('Tracker: no conversation around message %s: %s', message.id, error)
        return ''
    lines = []
    for label, messages in (('trước', older), ('sau', newer)):
        kept = [m for m in messages if is_tracked_message(m) and not is_trivial(m.content or '', _file_names(m))]
        for m in await _to_prompt_messages(kept, set()):
            text = ' '.join((m.content or '').split())
            if len(text) > FILE_CONTEXT_MESSAGE_CHARS:
                text = text[:FILE_CONTEXT_MESSAGE_CHARS] + '…'
            files = f' (đính kèm: {", ".join(m.files)})' if m.files else ''
            thread = ' (trả lời trong luồng của tin gửi tệp)' if m.parent_id == message.id else ''
            lines.append(f'[{label}] {format_time(m.created_at, TZ)} {m.user_name}{thread}: {text}{files}')
    return '\n'.join(lines)


async def _sheet_kind(
    channel_id: str, channel_name: str, label: str, rows: list[dict], message: PromptMessage, result: dict, context
) -> dict:
    """What a sheet is for (filerows.classify_file), kept with the file's reading: a rebuild does not ask again for
    the same sheet of the same message with the same conversation around it. The key holds the prompt, so changing
    it asks again; reading the file again drops it with the file's other cached results (source type file_tasks)."""
    import hashlib

    from open_webui.tracker import filerows

    key = hashlib.sha256('\n'.join([
        filerows.CLASSIFY_PROMPT, str(result.get('cache_id') or result.get('file_id') or ''), label, message.id,
        message.content or '', context or '', str(len(rows)),
    ]).encode()).hexdigest()[:40]
    cache_id = f'kind:{key}'
    try:
        cached = await Trackers.get_cached_item(cache_id)
        if cached and isinstance(cached.data, dict) and cached.data.get('type'):
            return cached.data
    except Exception:
        pass
    kind = await filerows.classify_file(
        channel_name, label, rows, message.user_name, message.content, result.get('report'), context
    )
    try:
        await Trackers.put_cached_item(
            cache_id, channel_id, 'file_tasks', [result.get('file_id') or ''], f'loại sheet {label}', kind
        )
    except Exception:
        log.debug('Tracker: sheet kind of %s not cached', label, exc_info=True)
    return kind


async def _source_file_names(state) -> dict[str, str]:
    """file id -> name, for the files the items were read from (shown next to each item when a file's rows are chosen:
    the model tells a newer version of the same plan by its name)."""
    from open_webui.models.files import Files

    ids = list({s[5:] for item in state.hang_muc for s in item.nguon if s.startswith('file:')})
    if not ids:
        return {}
    try:
        found = await Files.get_file_metadatas_by_ids(ids)
    except Exception:
        log.debug('Tracker: names of source files not read', exc_info=True)
        return {}
    return {f.id: str((f.meta or {}).get('name') or 'tệp') for f in found}


async def _file_rows(
    channel_name: str, message: PromptMessage, results: list[dict], state, ctx, sender_id: Optional[str],
    archive: list, marked: frozenset, channel_id: str = '', review: Optional[list] = None,
    seen_contents: Optional[dict] = None, hours: Optional[list] = None,
) -> tuple[list[str], list[dict]]:
    """The files of one message: what each is for, then which of its rows are tasks (filerows; the model decides,
    code makes the items from the file reading). Steps not deployed yet and unclear rows go to `review` (the
    waiting list). Returns the lines telling the update model what was done, and the records kept with the batch."""
    from open_webui.tracker import filerows

    import asyncio

    day = format_time(message.created_at, TZ)[:10] if not (message.edited or message.deleted) else format_time(time.time_ns(), TZ)[:10]
    lines, records = [], []
    context = None
    for result in results or []:
        content_id = result.get('cache_id')
        earlier = (seen_contents or {}).get(content_id) if content_id else None
        if earlier and result.get('file_id'):
            # The very same content sent again in this run (a file posted twice, a rebuild): its rows were matched
            # already; the items made from them now also come from this message and copy of the file. Nothing is
            # asked again (bd2-report-proj-26: 29 files sent, 21 contents).
            old_source, new_sources = f'file:{earlier[0]}', [f'msg:{message.id}', f'file:{result["file_id"]}']
            for item in state.hang_muc:
                if old_source in item.nguon:
                    item.nguon = list(dict.fromkeys([*item.nguon, *new_sources]))
            lines.append(f'{result.get("name") or "tệp"}: giống hệt tệp {earlier[1]} đã đọc ở trên, không có gì mới.')
            continue
        if content_id and seen_contents is not None and result.get('file_id'):
            seen_contents[content_id] = (result['file_id'], result.get('name') or 'tệp')
        if hours is not None and (result.get('gio') or {}).get('dong') and result.get('file_id') not in marked:
            context = await _file_context(channel_id, message) if channel_id and context is None else context
            lines.append(await timelog.apply(await Channels.get_channel_by_id(channel_id), message, result, state, ctx,
                                             sender_id, day, archive, review if review is not None else [], hours, context or ''))
        rows = _file_candidates([result], archive, message.created_at, marked)
        kept: set[str] = set()
        if TRACKER_RECONCILE and rows:
            rows, kept, closed_same = _unchanged_rows(rows, state, archive, message.id, review)
            if kept or closed_same:
                lines.append(f'{result.get("name") or "tệp"}: {len(kept)} việc có dòng giống hệt bản trước, giữ nguyên'
                             + (f'; {closed_same} dòng của việc đã đóng hoặc đang chờ duyệt, giữ như cũ'
                                if closed_same else '') + '.')
        if rows and context is None:
            context = await _file_context(channel_id, message) if channel_id else ''
        if not rows:
            continue
        name = result.get('name') or 'tệp'
        # A spreadsheet may mix a template sheet with real task lists: each sheet is judged on its own.
        sheets: dict[str, list[dict]] = {}
        for row in rows:
            sheets.setdefault(row['noi'].split(' dòng ')[0] if row.get('noi', '').startswith('sheet ') else '', []).append(row)
        kinds = await asyncio.gather(*(
            _sheet_kind(channel_id, channel_name, f'{name} / {sheet}' if sheet else name, part, message, result, context)
            for sheet, part in sheets.items()
        ))
        # Every closed item is shown with its closing day (the rows of the very file it came from, closed after this
        # file was sent, are already left out: _file_candidates); the model tells a row that is closed work from new
        # work, and a file sent before the closing never reopens it (apply_choices).
        closed = [e for e in archive if e.get('id')]
        file_names = await _source_file_names(state) if TRACKER_RECONCILE else None

        async def choose(sheet: str, part: list[dict], kind: dict) -> list[dict]:
            if kind['type'] not in ('task_list', 'template'):
                return []
            label = f'{name} / {sheet}' if sheet else name
            return await filerows.choose_rows(
                channel_name, label, kind, part, state.hang_muc, message.user_name, message.content, closed, context,
                format_time(message.created_at, TZ)[:10], file_names, kept,
            )

        # The sheets of one file are matched side by side against the same list (rows of two sheets naming one item
        # both go to it: apply_choices), then applied in order.
        chosen = await asyncio.gather(*(choose(s, p, k) for (s, p), k in zip(sheets.items(), kinds)))
        for (sheet, part), kind, choices in zip(sheets.items(), kinds, chosen):
            label = f'{name} / {sheet}' if sheet else name
            counts = {'new': 0, 'existing': 0, 'closed': 0, 'reopen': 0, 'planned': 0, 'skip': 0, 'unresolved': 0}
            if kind['type'] in ('task_list', 'template'):
                # The owner the model names for rows without one must be written in what it read: the message or
                # the file name, or (a member of the channel) the conversation around them.
                # The day the file reports on (never after the day it was sent): its values do not overwrite what
                # messages or a newer report said on a later day.
                sent_day = format_time(message.created_at, TZ)[:10]
                report_day = min(kind.get('ngay_bao_cao') or sent_day, sent_day)
                counts = filerows.apply_choices(
                    state, choices, message.id, day, ctx, sender_id, {e['id']: e for e in closed},
                    f'{message.content or ""}\n{name}', message.created_at, review, label, context or '',
                    report_day,
                )
            lines.append(filerows.summary_line(label, kind, counts, len(part)))
            records.append({
                'message_id': message.id, 'file_id': result.get('file_id'), 'name': label, 'cache_id': result.get('cache_id'),
                'rows': len(part), 'used': counts['new'] + counts['existing'] + counts['reopen'], 'context': context or '',
            **filerows.record(label, kind, choices, counts),
            })
    return lines, records


async def _read_typed_hours(channel, messages: list[PromptMessage], parents: dict, state, archive: list,
                            in_use: list = ()) -> dict[str, dict]:
    """The hours people report in their messages (timelog.read_messages), by message, and a line under each message telling
    the update model they are recorded apart. in_use: during a rebuild, the work of the summary in use: the new one has
    none yet when its first messages are read, and "003 hôm nay 2h" was not told whose code that is."""
    import datetime as dt

    from open_webui.tracker import projects

    said = [m for m in messages if not m.deleted and (m.content or '').strip()]
    if not said:
        return {}
    texts = {m.id: m.content or '' for m in [*parents.values(), *messages]}
    days = {m.id: format_time(m.created_at, TZ)[:10] for m in said}
    since = (dt.date.fromisoformat(min(days.values())) - dt.timedelta(days=timelog.RECORDED_DAYS)).isoformat()
    senders = await Trackers.get_authors(channel.id, set(days))
    recorded = await timelog.told_before(channel.id, [e for e in state.cho_xac_nhan if e.gio_cho], set(senders.values()), set(days), since)
    works = timelog.works_of(state.hang_muc, archive)
    there = {k for w in works for k in (w['ma'], normalize_key(w['ten'])) if k}
    works += [w for w in timelog.works_of(in_use, []) if w['ma'] not in there and normalize_key(w['ten']) not in there]
    found = await timelog.read_messages(
        channel.name, said, days, works, await projects.of(channel.id),
        {m.id: texts.get(m.parent_id, '') for m in said if m.parent_id}, recorded, senders,
    )
    for message in said:
        if message.id in found:
            message.attachments = [*message.attachments, timelog.told_to_model(found[message.id])]
    return found


async def _typed_hours(
    channel, messages: list[PromptMessage], typed: dict[str, dict], raw: dict, state, ctx, archive: list, pending: list,
    hours: list, level: Optional[str], rights_checked: bool, rebuilding: bool = False, parents: Optional[dict] = None,
) -> set[str]:
    """Put the hours typed in the messages on their work, once everything the messages say of the work is applied: the
    work a message (or one before it) made is there. New work their sender may not add waits, like any (permits), and its
    hours with it. Returns the waiting entries settled: of messages deleted, read again, sent again or corrected since."""
    from open_webui.tracker import permits
    from open_webui.tracker.schema import PendingItem

    texts = {m.id: m.content or '' for m in [*(parents or {}).values(), *messages]}
    open_waiting = [e for e in state.cho_xac_nhan if e.id and not (e.de_nghi_sua or e.gio_cho)]
    typed = await timelog.settle_works(channel, {m.id: m for m in messages}, typed, state, archive, open_waiting, texts)
    typed = timelog.corrected_now(typed, {i: m.user_id for i, m in raw.items()},
                                  {m.id: m.created_at for m in messages}, ctx)
    asked = {e.id: e.gio_cho for e in state.cho_xac_nhan if e.id and e.gio_cho.get('msg')}
    gone = await Trackers.missing_message_ids(channel.id, {h['msg'] for h in asked.values()})
    read = {m.id for m in messages if not m.deleted}
    settled = {i for i, h in asked.items() if h['msg'] in gone or h['msg'] in read and not h.get('file_id')}
    for message in {m.id: m for m in messages}.values():
        found, original = typed.get(message.id), raw.get(message.id)
        source = {'msg': message.id, 'luc': message.created_at, 'file_id': None, 'tep': timelog.TYPED}
        first = len(hours)
        if found and original is not None:
            day = format_time(message.created_at, TZ)[:10]
            before = {i.id: i.model_copy(deep=True) for i in state.hang_muc}
            # The very same words sent again that day are the same report, however the model words its note this time.
            again = [m.id for m in await Trackers.get_same_messages(channel.id, original.user_id, original.content)
                     if m.id != message.id and m.parent_id == original.parent_id and is_tracked_message(m)
                     and format_time(m.created_at, TZ)[:10] == day]
            waiting = [*state.cho_xac_nhan, *(PendingItem.model_validate(p) for p in pending)]
            waiting = [e for e in waiting if e.id and not (e.de_nghi_sua or e.gio_cho)]
            corrected = {d['thay']['cho'] for d in found['dong'] if (d.get('thay') or {}).get('cho')
                         and timelog.may_correct(d, original.user_id, ctx)}
            settled |= corrected | {i for i, h in asked.items() if h['msg'] in again and not h.get('file_id')}
            pending[:] = [p for p in pending if not ((p.get('gio_cho') or {}).get('msg') in again and not p['gio_cho'].get('file_id'))]
            await timelog.apply(channel, message, {'name': timelog.TYPED, 'gio': found}, state, ctx, original.user_id, day,
                                archive, pending, hours, texts.get(message.parent_id, ''), waiting)
            if rights_checked:
                pending += permits.gate(state, before, await permits.senders(channel, level, [original]), day)
            for entry in hours[first:] if again else []:
                entry['lap'] = again
            # Work that waits has no code to record on yet: its hours wait too.
            open_ids = {i.id for i in state.hang_muc} | {e.get('id') for e in archive}
            for entry in hours[first:]:
                held = [d for d in entry['dong'] if d['viec'] not in open_ids]
                if held:
                    entry['dong'] = [d for d in entry['dong'] if d['viec'] in open_ids]
                    names = ', '.join(dict.fromkeys(f'«{d["ten"] or d["ma"]}»' for d in held))
                    pending.append(PendingItem(
                        id=new_item_id(), ten=f'Ghi giờ của {message.user_name} cho việc đang chờ duyệt {names}: {_clip_text(message.content, 100)}',
                        chua_giao=True, tao_luc=day, cap_nhat_luc=day, tin_lien_quan=[f'msg:{message.id}'],
                        ly_do='Việc chưa được duyệt. Duyệt việc trước, rồi duyệt giờ này.',
                        gio_cho={**source, 'boi': original.user_id, 'dong': held},
                    ).model_dump())
        # An edited message says other hours, one read again (a rebuild) may be read otherwise: the new reading replaces
        # the lines read from it before.
        if message.edited and not message.deleted or rebuilding and found:
            if len(hours) == first:
                hours.append({**source, 'boi': original.user_id if original else None, 'dong': []})
            hours[-1]['sua'] = True
    return settled


def _unchanged_rows(
    rows: list[dict], state, archive: list, message_id: str, review: Optional[list] = None,
) -> tuple[list[dict], set[str], int]:
    """The rows of a newer version of a file that say exactly what a row an item was made or updated from said
    (_row_print): that item, unchanged; the row is added to its sources and not asked about. Rows of closed work
    unchanged stay closed, and rows already on the waiting list (a plan's steps not deployed yet, sent again in
    every version: 1,500 waiting entries on bd2-report-proj-26) stay there once. Returns the other rows (for the
    model), the ids of the items kept, and how many rows were closed or waiting. Only what the rows say is compared:
    what a changed or new row is stays the model's call."""
    from open_webui.tracker import filerows
    from open_webui.tracker.schema import _add_sources, _mark, set_code

    by_print: dict[str, object] = {}
    for item in state.hang_muc:
        for value in item.dong_tep:
            by_print.setdefault(value, item)
    settled = {value for entry in archive or [] for value in entry.get('dong_tep') or []}
    settled |= {value for entry in state.cho_xac_nhan for value in entry.dong_tep}
    settled |= {value for entry in review or [] if isinstance(entry, dict) for value in entry.get('dong_tep') or []}
    rest, kept, closed_same = [], set(), 0
    for row in rows:
        item = by_print.get(row.get('print') or '')
        if item is not None:
            set_code(item, row.get('ma'), item.cap_nhat_luc or '', filerows._sources(row, message_id))  # read since
            if row.get('bat_dau') and not item.bat_dau and 'bat_dau' not in item.moc:  # read since; not one taken off by hand
                item.bat_dau = row['bat_dau']
                _mark(item, item.cap_nhat_luc, 'bat_dau', sources=filerows._sources(row, message_id))
            item.nguon = _add_sources(item.nguon, filerows._sources(row, message_id))
            kept.add(item.id)
        elif row.get('print') and row['print'] in settled:
            closed_same += 1
        else:
            rest.append(row)
    return rest, kept, closed_same


def _unknown_ids_as_new(delta, known_ids: set[str], counts: dict, keep_unnamed: bool = False) -> None:
    """A change the model wrote for an id that is not listed is a new item when it names the work (the model took
    new work for an old one); otherwise it is dropped. Never silently lost: counted in the batch record.
    keep_unnamed: the changes without a name stay, for _resolve_unknown_ids to ask which item they are about."""
    from open_webui.tracker.schema import NewItem

    kept = []
    for change in delta.cap_nhat:
        if change.id in known_ids:
            kept.append(change)
            continue
        if change.ten:
            delta.hang_muc_moi.append(
                NewItem(
                    ten=change.ten, bat_dau=change.bat_dau, han=change.han, han_gio=change.han_gio,
                    trang_thai=change.trang_thai,
                    tien_do=change.tien_do,
                    vuong_mac=change.vuong_mac, nguon=change.nguon, giao_cho=change.giao_cho,
                    phu_trach=change.phu_trach or [], ma=change.ma,
                )
            )
            counts['id_la_viec_moi'] = counts.get('id_la_viec_moi', 0) + 1
            log.info('Tracker: change for unknown id %s read as the new item "%s"', change.id, change.ten)
        elif keep_unnamed:
            kept.append(change)
        else:
            counts['id_khong_ton_tai'] = counts.get('id_khong_ton_tai', 0) + 1
    delta.cap_nhat = kept


RESOLVE_PROMPT = """Kênh dự án "{channel}". Một trợ lý đọc các tin nhắn dưới đây và ghi được những cập nhật (tiến độ,
trạng thái, hạn, vướng mắc, hủy…), nhưng không ghi rõ mỗi cập nhật thuộc việc nào. Với từng cập nhật U, đọc tin nhắn
của nó và chọn trong danh sách việc đi kèm đúng việc mà tin nói tới: cùng việc, cùng đối tượng (khách hàng, hệ thống,
tài liệu). Tin gọi việc bằng tên đầy đủ hay rút gọn đều được. Không có việc nào đúng, hoặc tin có thể nói về nhiều việc
mà không rõ việc nào, thì để "".
<du_lieu>
{blocks}
</du_lieu>
Trả về JSON, không giải thích thêm: {shape}"""
RESOLVE_CANDIDATES = 8


def _change_summary(change) -> str:
    parts = []
    if change.trang_thai:
        parts.append(f'trạng thái {change.trang_thai}')
    if change.tien_do is not None:
        parts.append(f'tiến độ {change.tien_do}%')
    if change.bat_dau:
        parts.append(f'bắt đầu {change.bat_dau}')
    if change.han:
        parts.append(f'hạn {change.han}')
    if change.vuong_mac:
        parts.append(f'vướng mắc: {change.vuong_mac}')
    if change.go_vuong_mac:
        parts.append('hết vướng mắc')
    if change.ly_do_huy:
        parts.append(f'lý do hủy: {change.ly_do_huy}')
    if change.ket_qua:
        parts.append(f'kết quả: {change.ket_qua}')
    return '; '.join(parts) or '(không rõ giá trị)'


def _fold_change(new, change) -> None:
    """A change of a new item of the same answer (the model numbered the new item instead of giving it a key), applied
    to it as from_answer does for a keyed one: later values win, sources and helpers add up; a cancel waits for a
    manager (de_nghi_huy)."""
    from open_webui.tracker.schema import CANCELLED, WorkItem

    status = str(change.trang_thai or '').strip().lower()
    if status in CANCELLED:
        new.de_nghi_huy = change.ly_do_huy or ''
    elif change.trang_thai:
        new.trang_thai = WorkItem._status(change.trang_thai)
    for field in ('tien_do', 'bat_dau', 'han', 'han_gio', 'ket_qua', 'tiep_theo', 'dau_ra', 'ma'):
        if getattr(change, field) is not None:
            setattr(new, field, getattr(change, field))
    if change.vuong_mac:
        new.vuong_mac = change.vuong_mac
    elif change.go_vuong_mac:
        new.vuong_mac = None
    if change.giao_cho is not None:
        new.giao_cho = change.giao_cho
    if change.phu_trach:
        new.phu_trach = list(change.phu_trach)
    new.phoi_hop = list(dict.fromkeys([*new.phoi_hop, *change.phoi_hop]))
    new.nguon = list(dict.fromkeys([*new.nguon, *change.nguon]))


async def _resolve_unknown_ids(
    channel_name: str, delta, readable: dict, items: list, counts: dict, answers: Optional[list] = None,
) -> None:
    """Changes the model wrote for an id that is not listed and without a name ("id": "n1" for the first new item of
    its answer, a key it never gave): the model is asked, with the change's message, which of the work it could be
    about is meant (the items open now and the new items of this answer from that message or before, closest first).
    Code only keeps an answer naming one of the candidates shown; the change then goes to that item (an open one: its
    id, checked like any change; a new one: folded into it). Unanswered ones are dropped as before (counted).
    test-k9-meo: "n1" (50%, then blocked 70%), "n2" (100%), "n4" (cancelled) were all lost."""
    from open_webui.tracker.schema import item_text

    known = {i.id for i in items}

    def order(refs) -> int:
        numbers = [int(r[1:]) for r in refs if r[1:].isdigit()]
        return min(numbers) if numbers else 0

    orphans = [c for c in delta.cap_nhat if c.id not in known and not c.ten and any(r in readable for r in c.nguon)]
    if not orphans:
        return
    open_items = [i for i in items if i.trang_thai != 'hoan_thanh']
    asked = []
    for change in orphans:
        refs = [r for r in change.nguon if r in readable]
        when = order(refs)
        candidates = [('cu', i) for i in open_items] + [
            ('moi', n) for n in delta.hang_muc_moi if order([r for r in n.nguon if r in readable] or ['m0']) <= when
        ]
        if not candidates:
            continue
        text = '\n'.join(readable[r].content or '' for r in refs)
        texts = [item_text(c) if kind == 'cu' else ' '.join([c.ten, *c.chi_tiet[:2]]) for kind, c in candidates]
        ranked = await relevance.nearest([text], texts, RESOLVE_CANDIDATES)
        chosen = ranked[0] if ranked else list(range(len(candidates)))[:RESOLVE_CANDIDATES]
        asked.append((change, refs, text, [candidates[i] for i in chosen]))
    if not asked:
        return
    blocks = []
    for k, (change, refs, text, shown) in enumerate(asked, 1):
        message = readable[refs[-1]]
        lines = [f'=== U{k} ===', f'Tin {", ".join(refs)} ({message.user_name}): «{_clip_text(text, 1500)}»',
                 f'Cập nhật đã ghi: {_change_summary(change)}', 'Việc:']
        for j, (kind, c) in enumerate(shown):
            owners = ', '.join(c.phu_trach or (c.giao_cho.ten if getattr(c, 'giao_cho', None) else []) or []) or '-'
            lines.append(f'- {chr(65 + j)}: {c.ten} (phụ trách {owners}; hạn {c.han or "-"})')
        blocks.append('\n'.join(lines))
    shape = '{' + ', '.join(f'"U{k}": {{"ly_do": "dưới 15 từ", "viec": "A|B|…|"}}' for k in range(1, len(asked) + 1)) + '}'
    prompt = RESOLVE_PROMPT.format(channel=channel_name, blocks='\n'.join(blocks), shape=shape)
    try:
        reply = await llm.generate_text([{'role': 'user', 'content': prompt}], max_tokens=200 + 60 * len(asked),
                                        purpose='tracker_resolve')
        answer = llm.extract_json(reply)
    except Exception as error:
        log.warning('Tracker: could not ask which item %d changes are about: %s', len(asked), error)
        return
    if answers is not None:
        answers.append({'tim_lai_viec': [c.nguon for c, *_ in asked], 'tra_loi': answer})
    for k, (change, refs, text, shown) in enumerate(asked, 1):
        given = answer.get(f'U{k}') if isinstance(answer, dict) else None
        letter = str((given or {}).get('viec') or '').strip().upper()[:1] if isinstance(given, dict) else ''
        index = ord(letter) - 65 if letter else -1
        if not 0 <= index < len(shown):
            counts['id_khong_tim_lai'] = counts.get('id_khong_tim_lai', 0) + 1
            continue
        kind, target = shown[index]
        if kind == 'cu':
            change.id = target.id
        else:
            _fold_change(target, change)
            change.id = ''  # folded: dropped from the changes below
        counts['id_tim_lai'] = counts.get('id_tim_lai', 0) + 1
    delta.cap_nhat = [c for c in delta.cap_nhat if c.id]


def _pending_entry(new, group: list[PromptMessage], today: str) -> dict:
    """A waiting-list entry for a new item read without a source (schema.PendingItem)."""
    owners = list(new.phu_trach) or (list(new.giao_cho.ten) if new.giao_cho else [])
    entry = PendingItem(
        id=new_item_id(),
        ten=new.ten,
        chi_tiet=list(new.chi_tiet),
        trang_thai=new.trang_thai or 'chua_bat_dau',
        tien_do=new.tien_do,
        bat_dau=new.bat_dau,
        han=new.han,
        vuong_mac=new.vuong_mac,
        ma=new.ma,
        chua_giao=True,
        tao_luc=today,
        cap_nhat_luc=today,
        tin_lien_quan=list(dict.fromkeys(f'msg:{m.id}' for m in group))[:20],
        phu_trach_doc_duoc=owners,
    )
    return entry.model_dump()


def _owners_in_doubt(new, resolved, sources: list) -> bool:
    """For an item whose message is not known: the owners it was given cannot be checked against one message."""
    kind = str((new.giao_cho.kieu if new.giao_cho else '') or ('ten' if new.phu_trach else 'khong_ro')).lower()
    if kind == 'ten':
        # Names the model wrote, none of them found in any of the messages.
        return bool(resolved.rejected) and not resolved.names
    if kind == 'tu_nhan':
        # "I'll do it" from one of several senders: which one is not known.
        return len({s.sender_id for s in sources if s.sender_id}) > 1
    return False


def _assign_owners(delta, ref_sources: dict, ctx, counts: dict, state=None, unsourced: Optional[list] = None) -> dict:
    """Owners of the delta's new items and owner changes, worked out by code from how the model says the work was
    given (assign.py). Returns {item id: Resolved} for the changes, to set their group after the delta is applied.

    A new item whose source the model did not name is never dropped: the messages of this call (a few, in order) are
    its sources, and its owners are worked out from them. Only when that leaves its owners in doubt (names found in
    none of those messages, or "the sender takes it on" with several senders) does it go to `unsourced`, the waiting
    list a manager confirms, instead of being given to people the messages may not name."""
    kept = []
    for new in delta.hang_muc_moi:
        refs = [r for r in new.nguon if r in ref_sources]
        guessed = not refs
        if guessed:
            refs = list(ref_sources)
            counts['nguon_theo_luot'] = counts.get('nguon_theo_luot', 0) + 1
            log.info('Tracker: new item "%s" without its source message (nguon: %s); sources: this call\'s messages',
                     new.ten, new.nguon)
        if not refs:  # a call over deleted messages only
            if unsourced is not None:
                unsourced.append(new)
            continue
        resolved = assign.resolve(
            new.giao_cho.model_dump() if new.giao_cho else None, new.phu_trach, [ref_sources[r] for r in refs], ctx
        )
        if guessed and unsourced is not None and _owners_in_doubt(new, resolved, [ref_sources[r] for r in refs]):
            counts['cho_xac_nhan'] = counts.get('cho_xac_nhan', 0) + 1
            log.info('Tracker: new item "%s" waits for a manager: its owners are not in this call\'s messages', new.ten)
            unsourced.append(new)
            continue
        if guessed:
            new.nguon = refs
        counts['ten_bi_loai'] = counts.get('ten_bi_loai', 0) + resolved.rejected
        new.phu_trach, new.nhom, new.ben_ngoai = resolved.names, resolved.group, resolved.external
        new.doi_nhom = resolved.teams
        new.phu_trach_links = resolved.links
        new.chua_giao = resolved.unassigned
        kept.append(new)
    delta.hang_muc_moi = kept
    changes = {}
    current_owners = {item.id: list(item.phu_trach) for item in (state.hang_muc if state else [])}
    for change in delta.cap_nhat:
        if change.giao_cho is None and change.phu_trach is None:
            continue
        refs = [r for r in change.nguon if r in ref_sources] or list(ref_sources)
        resolved = assign.resolve(
            change.giao_cho.model_dump() if change.giao_cho else None,
            change.phu_trach or [],
            [ref_sources[r] for r in refs],
            ctx,
            current_owners.get(change.id),
        )
        counts['ten_bi_loai'] = counts.get('ten_bi_loai', 0) + resolved.rejected
        # Never replaced by nobody: when no name checks out, the item keeps its owners.
        if not resolved.names:
            change.phu_trach = None
            continue
        kind = change.giao_cho.kieu if change.giao_cho else 'ten'
        replace = kind in ('chuc_vu', 'ca_nhom', 'tu_nhan') or bool(change.giao_cho and change.giao_cho.thay_the)
        if not replace:
            # Adding people ("thêm @X hỗ trợ"), or a change the model did not mark as a handover: nobody is dropped.
            resolved.names = list(dict.fromkeys([*current_owners.get(change.id, []), *resolved.names]))
        change.phu_trach = resolved.names
        changes[change.id] = resolved
    return changes


def _attached_file_ids(message: Message) -> set[str]:
    ids = set()
    for item in (message.data or {}).get('files') or []:
        if isinstance(item, dict):
            file_id = media._file_id(item)
            if file_id:
                ids.add(file_id)
    return ids


def _retract(
    state, deleted: set[str], edited: list[Message], review: Optional[list] = None, attached: Optional[set[str]] = None
) -> list[str]:
    """Items that only came from a deleted message, or from a file or image removed from an edited message, leave
    the progress for the waiting list (`review`): a manager deletes them or adds them back, nothing is lost without
    a person seeing it. An item other messages also back keeps them and only loses the source that is gone. Returns
    the names of the items taken out.

    `attached`: the file sources still attached to a message of the channel. An item can cite an edited text message
    and a file sent with another message; such a file was never on the edited message, so it is not removed from it."""
    gone_files: dict[str, set[str]] = {}  # message source -> file sources no longer attached to it
    current = {f'msg:{m.id}': {f'file:{i}' for i in _attached_file_ids(m)} for m in edited}
    removed, kept = [], []
    for item in state.hang_muc:
        messages = [s for s in item.nguon if s.startswith('msg:')]
        files = [s for s in item.nguon if s.startswith('file:')]
        lost_files = {
            f for f in files for m in messages if m in current and f not in current[m] and f not in (attached or set())
        }
        if lost_files:
            gone_files.setdefault(item.id, set()).update(lost_files)
        # An item backed by a removed file and by no other message than the one the file was removed from.
        from_lost_file = bool(lost_files) and set(files) <= lost_files and all(m in current for m in messages)
        if messages and (set(messages) <= deleted or from_lost_file):
            removed.append(item.ten)
            if review is not None:
                # Without the sources that are gone: added back, it is not retracted again for them.
                reason = 'Tin nhắn nguồn đã bị xóa' if set(messages) <= deleted else 'Tệp nguồn đã bị gỡ khỏi tin nhắn'
                item.nguon = [s for s in item.nguon if s not in deleted and s not in lost_files]
                review.append(to_review(item, reason))
            continue
        if lost_files:
            item.nguon = [s for s in item.nguon if s not in lost_files]
        kept.append(item)
    state.hang_muc = kept
    return removed


def _file_summary(file_tasks: list[dict], retracted: list[str], marked_removed: list[str] = ()) -> list[str]:
    """The history line for the files read in a run: "File X: 12 dòng việc, ghi nhận 9."."""
    lines = []
    for entry in file_tasks or []:
        if entry.get('rows'):
            lines.append(
                f'File {entry.get("name") or "đính kèm"}: {entry["rows"]} dòng việc, ghi nhận {entry.get("used", 0)}.'
            )
    if retracted:
        lines.append(f'Gỡ {len(retracted)} đầu việc do tin nhắn / file nguồn đã bị xóa hoặc sửa.')
    if marked_removed:
        lines.append(f'Gỡ {len(marked_removed)} đầu việc lấy từ tệp đánh dấu không cần cập nhật đầu việc.')
    return lines


def _drop_sources(state: dict, source_ids: set[str]) -> dict:
    for key in ('hang_muc', 'quyet_dinh', 'rui_ro', 'viec_tiep_theo'):
        for entry in state.get(key) or []:
            entry['nguon'] = [s for s in entry.get('nguon') or [] if s not in source_ids]
    return state


_FILE_NAME_STOP = {'va', 'and', 'file', 'tep'}
FILE_SEARCH_LIMIT = 1000


def _name_words(text: str) -> set[str]:
    return set(normalize_key(text).split()) - _FILE_NAME_STOP


def _name_matches(words: set[str], said: str, file_words: set[str], file_name: str) -> bool:
    """Every word said is in the file name, or the name said is in it once spaces and punctuation are dropped
    ("kế hoạch T11" matches "KeHoach_T11.xlsx")."""
    if words <= file_words:
        return True
    compact = ''.join(w for w in normalize_key(said).split() if w not in _FILE_NAME_STOP)
    return len(compact) >= 4 and compact in normalize_key(file_name).replace(' ', '')


async def _marks_from_chat(channel_id: str, names: list[str], now: int) -> tuple[dict, list[str]]:
    """Files the channel named as reference material ("file X không phải đầu việc"), matched by name among the
    channel's recent files. A name matching no file or several files is not guessed at: it is returned unmatched."""
    files = []
    for message in await Trackers.get_file_messages(channel_id, FILE_SEARCH_LIMIT):
        for item in (message.data or {}).get('files') or []:
            file_id = media._file_id(item) if isinstance(item, dict) else None
            if file_id:
                name = str(item.get('name') or item.get('filename') or 'tệp')
                files.append((file_id, message.id, name, _name_words(name)))
    marks, unmatched = {}, []
    for name in names:
        words = _name_words(name)
        if not words:
            continue
        hits = {
            file_id: (message_id, file_name)
            for file_id, message_id, file_name, found in files
            if _name_matches(words, name, found, file_name)
        }
        if len(hits) != 1:
            unmatched.append(name)
            continue
        file_id, (message_id, file_name) = next(iter(hits.items()))
        marks[file_id] = {'msg': message_id, 'ten': file_name, 'boi': None, 'boi_ten': None, 'tu': 'chat', 'luc': now}
    return marks, unmatched


async def _added_outside(channel_id: str, since: int) -> tuple[set[str], set[str], dict[str, str]]:
    """Items added outside the messages after `since` (ns): by the AI assistant, by hand, or a waiting entry approved.
    Returns (their ids, those the user or a manager said are new: not set against the list again, who added each).
    The tracker may have written the same work from a message, so they go through the gate (tracker.gate)."""
    from open_webui.tracker import edits as edits_log
    from open_webui.tracker.config import TRACKER_NEW_ITEM_GATE

    if not TRACKER_NEW_ITEM_GATE:
        return set(), set(), {}
    ids, confirmed, by = set(), set(), {}
    for edit in await edits_log.history(channel_id, since=since, limit=2000):
        if edit.get('action') in ('them', 'duyet_cho') and edit.get('item_id'):
            ids.add(edit['item_id'])
            if edit.get('user_id'):
                by[edit['item_id']] = edit['user_id']
            if edit.get('action') == 'duyet_cho' or edit.get('moi_xac_nhan'):
                confirmed.add(edit['item_id'])
    return ids, confirmed, by


async def _gate(channel, state, new_ids: set[str], outside: tuple, counts: dict, answers: list, today: str,
                messages: Optional[list] = None) -> tuple[dict[str, str], list[dict], dict]:
    """The new items of this run (written from the messages) and those added outside them, set against the list.
    Returns ({merged away: kept}, waiting entries, the items as they were before, for the merge log). messages: this
    run's messages, whose senders' rights a merge must respect at a level that checks them (permits.merge_guard)."""
    from open_webui.tracker import edits as edits_rights
    from open_webui.tracker import gate, permits, sla
    from open_webui.tracker.config import TRACKER_NEW_ITEM_GATE

    added, confirmed, added_by = outside
    present = {i.id for i in state.hang_muc}
    checked = (new_ids | added) & present
    if not TRACKER_NEW_ITEM_GATE or not checked:
        return {}, [], {}
    guard = None
    level = await edits_rights.edit_level(channel.id)
    if permits.checked(level, await sla.lock_start(channel.id)):
        people = await permits.senders(channel, level, messages or [])
        await permits.add_users(channel, people, added_by.values())
        guard = permits.merge_guard(people, added_by, today)
    before = {i.id: i.model_copy(deep=True) for i in state.hang_muc}
    gating = time.monotonic()
    merged, waiting = await gate.check_new(channel.name, state, checked, counts, answers, today,
                                           written_by_hand=added & present, confirmed_new=confirmed, guard=guard)
    llm.note_time('cong_tao_viec', time.monotonic() - gating)
    return merged, waiting, before


def _merged_into(answers: list, merged: set[str], seen: set[str]) -> dict[str, str]:
    """{merged away: kept} of the last look over the whole list (dedupe records its merges in answers['gop'])."""
    for answer in reversed(answers):
        if isinstance(answer, dict) and isinstance(answer.get('gop'), dict) and set(answer['gop']) & merged:
            return {k: v for k, v in answer['gop'].items() if k in merged and k in seen}
    return {}


async def _gate_only(channel, row, loaded_at: int, outside: tuple) -> tuple[dict, dict[str, str], dict, list]:
    """A run with no new message after items were added outside the messages: only the gate for those items.
    Returns (state to store, {merged away: kept}, batch record, waiting entries)."""
    from open_webui.tracker import edits as edits_log

    state = load_state(row.state)
    ensure_item_ids(state)
    today = format_time(time.time_ns(), TZ)[:10]
    counts: dict = {}
    answers: list = []
    merged, waiting, before = await _gate(channel, state, set(), outside, counts, answers, today)
    state.ra_trung_den = loaded_at
    if TRACKER_DEDUPE_DAILY and len(state.hang_muc) > 1 and (state.ra_trung_luc or '') < today:
        # The day's look over the whole list, due and not done (no message today, or a rebuild just swapped in).
        before.update({i.id: i.model_copy(deep=True) for i in state.hang_muc if i.id not in before})
        seen = {i.id for i in state.hang_muc}
        review = dedupe.review_all if TRACKER_RECONCILE else dedupe.review
        daily = await review(channel.name, state, counts, answers, today)
        merged = {**merged, **_merged_into(answers, daily, seen)}
        state.ra_trung_luc = today
    await edits_log.log_merges(channel.id, merged, before)
    now = time.time_ns()
    record = {
        'source_type': 'message_batch',
        'source_ids': [],
        'period_start': now,
        'period_end': now,
        'summary': f'Rà trùng (việc thêm ngoài tin nhắn, rà hằng ngày): gộp {len(merged)} việc.' if merged else '',
        'data': {
            'cong_tao_viec': True,
            **({'giao_viec': counts} if counts else {}),
            **({'tra_loi_model': _clip_answers(answers)} if answers else {}),
        },
    }
    return {**state.model_dump(), 'schema_version': SCHEMA_VERSION}, merged, record, waiting


async def process_channel(channel_id: str, lease_id: str) -> None:
    try:
        loaded_at = time.time_ns()  # edits by hand after this are applied again to the result (Trackers.complete)
        row = await Trackers.get_state(channel_id)
        channel = await Channels.get_channel_by_id(channel_id)
        # Time per step of this run (llm.note_time), kept in the batch record; a rebuild's model calls wait behind
        # live updates (llm._Limiter).
        spent: dict = {}
        llm.timings.set(spent)
        rebuilding = row is not None and row.rebuild is not None
        llm.background.set(rebuilding)
        run_started = time.monotonic()
        in_use = (row.state or {}).get('hang_muc') or [] if rebuilding else []
        if row is not None and row.rebuild is not None:
            # A rebuild works on its own copy (Trackers.complete stores the result there); deletions recorded meanwhile
            # do not concern it, the deleted messages are simply not read again.
            row = row.model_copy(
                update={
                    'state': row.rebuild.get('state'),
                    'watermark': row.rebuild.get('watermark') or 0,
                    'edit_watermark': row.rebuild.get('edit_watermark') or 0,
                    'pending_deletions': None,
                }
            )
        if row and not channel:
            await Trackers.delete_channel(channel_id)  # the channel was deleted: nothing left to follow
            return
        if not row or not channel:
            await Trackers.complete(
                channel_id,
                lease_id,
                state=None,
                watermark=row.watermark if row else 0,
                edit_watermark=row.edit_watermark if row else 0,
            )
            return

        new_messages = await Trackers.get_new_messages(channel_id, row.watermark, TRACKER_BATCH_MAX_MESSAGES)
        batch, watermark = _select_batch(new_messages)
        watermark = watermark if watermark is not None else row.watermark
        # Stop before a message the AI assistant is still answering: it and what follows are read on a later run.
        held = await _awaiting_ai(channel_id, batch)
        if held:
            batch = batch[: batch.index(held)]
            watermark = _watermark_before(new_messages, held, row.watermark)
        # What the assistant saved, or is still asking its sender about, is not read (the watermark still moves past
        # it); a wait that ran out comes back below (claims.lapsed).
        from open_webui.tracker import claims as claims_log

        now_ns = time.time_ns()
        held_by = await claims_log.of(channel_id, [m.id for m in batch])
        batch = [m for m in batch if not left_to_ai(m, held_by.get(m.id), now_ns)]

        extractions: dict[str, list[dict]] = {}
        # Files marked as reference material are not read (nor their items extracted).
        marks = row.file_marks or {}
        skip_marks = dict(marks.get('skip') or {})
        reading = time.monotonic()
        batch, attachments, stop, waiting = await _summarize_batch_attachments(
            channel_id, batch, extractions, frozenset(skip_marks)
        )
        if stop:
            watermark = _watermark_before(new_messages, stop, row.watermark)
        retry_after_ns = FILE_RETRY_NS if waiting else AI_REPLY_RETRY_NS if held else 0

        # A rebuild reads an edit among the messages sent around it. Read after all of them, as every edit since the
        # channel began was, what an old one says undid what later messages said ("chưa test được" reopened work done).
        changed = await Trackers.get_edited_messages(
            channel_id, row.watermark, row.edit_watermark, MAX_EDITED_PER_BATCH, watermark if rebuilding else None
        )
        edited = [m for m in changed if is_tracked_message(m)]
        # Edited messages are read in the order they were edited. One whose files are still being read waits like a
        # new message does: it and the edits after it are left for a later run, and the edit mark stops before it.
        ready = []
        for message in sorted(edited, key=lambda m: m.updated_at):
            if _file_names(message):
                result = await media.summarize_attachments(channel_id, message, frozenset(skip_marks))
                if result.pending:
                    retry_after_ns = FILE_RETRY_NS
                    break
                attachments[message.id] = result.lines
                if result.extractions:
                    extractions[message.id] = result.extractions
            ready.append(message)
        all_ready = len(ready) == len(edited) and len(changed) < MAX_EDITED_PER_BATCH
        edited = ready
        edit_watermark = max([row.edit_watermark] + [m.updated_at for m in edited])
        if rebuilding and all_ready:  # the others edited before the last of these messages are read with them, as they are now
            edit_watermark = max(edit_watermark, watermark)
        held_by = await claims_log.of(channel_id, [m.id for m in edited])
        edited = [m for m in edited if not left_to_ai(m, held_by.get(m.id), now_ns)]
        # Messages the assistant held whose wait ran out (the sender never answered, or the reply never finished):
        # read now, after the watermark has passed them, so their work is not lost.
        late: list[Message] = []
        if not rebuilding:
            lapsed_ids = await claims_log.lapsed(channel_id, now_ns)
            known = {m.id for m in batch + edited}
            for message in await Trackers.get_messages_by_ids(channel_id, set(lapsed_ids) - known) if lapsed_ids else []:
                if message.created_at > watermark or not is_tracked_message(message):
                    continue  # still ahead of this run: read in order with the batch
                if _file_names(message):
                    result = await media.summarize_attachments(channel_id, message, frozenset(skip_marks))
                    if result.pending:
                        retry_after_ns = FILE_RETRY_NS
                        continue
                    attachments[message.id] = result.lines
                    if result.extractions:
                        extractions[message.id] = result.extractions
                late.append(message)

        # Files unmarked since they were last read are read again; a message already read in this run is not.
        reread = dict(marks.get('reread') or {})
        reread_done: set[str] = set()
        # Messages outside this run whose files are read again: shown to the model with their file rows.
        reread_messages: list[Message] = []
        if reread:
            rereads = {m.id: m for m in await Trackers.get_messages_by_ids(channel_id, set(reread.values()))}
            reread_claims = await claims_log.of(channel_id, list(rereads))
            for file_id, message_id in reread.items():
                message = rereads.get(message_id)
                if message is not None and left_to_ai(message, reread_claims.get(message.id), now_ns):
                    message = None  # the assistant wrote this file's work: not read again
                files = [f for f in ((message.data or {}).get('files') or []) if isinstance(f, dict)] if message else []
                if not any(media._file_id(f) == file_id for f in files) or message.id in extractions:
                    reread_done.add(file_id)
                    continue
                result = await media.summarize_attachments(channel_id, message)
                if result.pending:
                    retry_after_ns = FILE_RETRY_NS
                    continue
                if result.extractions:
                    extractions[message.id] = result.extractions
                    attachments[message.id] = result.lines
                    if message.id not in {m.id for m in batch + edited + reread_messages}:
                        reread_messages.append(message)
                reread_done.add(file_id)
        llm.note_time('doc_tep', time.monotonic() - reading)

        deletions = list(row.pending_deletions or [])
        # Items open when this run started: any of them missing from the result was removed on purpose by this run
        # (retracted, superseded by a new reading of its file, merged, an AI-owned task dropped), so the commit-time
        # guard must not put it back.
        started_ids = {e.get('id') for e in (row.state or {}).get('hang_muc') or [] if e.get('id')}
        # Sources whose message is gone without a recorded deletion (deleted while a run was reading it, a reply
        # removed with its thread): their items are retracted the same way.
        referenced = {
            source[4:] for entry in (row.state or {}).get('hang_muc') or [] for source in entry.get('nguon') or []
            if source.startswith('msg:')
        }
        vanished = {
            f'msg:{i}'
            for i in await Trackers.missing_message_ids(channel_id, referenced - {d.get('id') for d in deletions})
        }
        candidates = edited + reread_messages + late + batch
        if not candidates and not deletions and not vanished and not extractions:
            stored, merged, record, waiting = None, {}, None, []
            current = load_state(row.state) if row.state else None
            outside = await _added_outside(channel_id, current.ra_trung_den) if current else (set(), set(), {})
            today_now = format_time(time.time_ns(), TZ)[:10]
            daily_due = bool(current and TRACKER_DEDUPE_DAILY and len(current.hang_muc) > 1
                             and (current.ra_trung_luc or '') < today_now)
            if not rebuilding and (outside[0] or daily_due):
                stored, merged, record, waiting = await _gate_only(channel, row, loaded_at, outside)
            await Trackers.complete(
                channel_id,
                lease_id,
                state=stored,
                watermark=watermark,
                edit_watermark=edit_watermark,
                item=record if merged or waiting else None,
                retry_after_ns=retry_after_ns,
                reread_done=reread_done,
                merged_away=set(merged),
                merges=merged,
                pending=waiting or None,
                loaded_at=loaded_at if stored else None,
            )
            await timelog.record(channel)  # a rebuild may be swapped in here
            return

        old_state = load_state(row.state)
        prompt_messages = [
            PromptMessage(
                id=d.get('id', ''),
                created_at=d.get('created_at', 0),
                user_name=d.get('user_name', 'Không rõ'),
                content=d.get('content', ''),
                deleted=True,
            )
            for d in deletions
        ] + await _to_prompt_messages(candidates, {m.id for m in edited})
        for prompt_message in prompt_messages:
            prompt_message.attachments = attachments.get(prompt_message.id, [])
        # The messages replied to that this run does not read (read in an earlier batch): shown with their reply.
        parent_ids = {m.parent_id for m in prompt_messages if m.parent_id} - {m.id for m in prompt_messages}
        parents = (
            {p.id: p for p in await _to_prompt_messages(await Trackers.get_messages_by_ids(channel_id, parent_ids), set())}
            if parent_ids else {}
        )

        reading = time.monotonic()
        typed = await _read_typed_hours(channel, prompt_messages, parents, old_state, row.archive or [], in_use)
        llm.note_time('doc_gio', time.monotonic() - reading)

        archived_keys = frozenset(normalize_key(e.get('ten', '')) for e in row.archive or [])
        archive_by_id = {e['id']: e for e in row.archive or [] if e.get('id')}
        reopened: set[str] = set()
        today = format_time(time.time_ns(), TZ)[:10]
        started = time.monotonic()
        # Table rows of closed items (exact keys); an item archived with a whole-row key closes that row's tasks.
        archived_rows = frozenset(
            source
            for entry in row.archive or []
            for source in entry.get('nguon') or []
            if source.startswith('table:')
        )
        state = old_state.model_copy(deep=True)
        ensure_item_ids(state)
        # Files are handled at their message's place among the messages (filerows: what each file is for, which of its
        # rows are tasks), so a later message that reports one done finds it.
        files_done: set[str] = set()
        seen_contents: dict = {}  # file contents matched in this run: a copy sent again is not asked about again
        file_tasks: list[dict] = []
        hours: list[dict] = []  # time read from the files, recorded once the run is stored (timelog.record)
        merged_away, summaries = set(), []
        seen_sources: dict[str, list[str]] = {}  # every source each item had during the run (worklog.note)
        merged_into: dict[str, str] = {}  # item merged away -> item kept, for the work codes (tracker.codes)
        ctx = await assign.build_context(channel)
        people, config = ctx.people, ctx.config
        members = sorted({assign.display_name(p.name) for p in people if p.name})
        raw = {m.id: m for m in candidates}
        counts: dict = {}
        learned: list[dict] = []
        # Usually one call; a message longer than the per-message limit is read in parts over several calls.
        # When the model cannot give a whole valid answer for a group (cut at the token limit, invalid JSON),
        # the group is read again in two halves, down to one message.
        groups = _prompt_groups(_split_long(prompt_messages))
        # Who sent the messages the items came from: the open work the senders of a group reported before is always
        # shown to the model, so a new plan or report finds the items of the old one (by who sent it, not by words).
        author_of = await Trackers.get_authors(channel_id, {
            s[4:] for item in state.hang_muc for s in item.nguon if s.startswith('msg:')
        })
        author_of.update({m.id: m.user_id for m in candidates if m.user_id})
        file_drops: list[str] = []
        withdrawn: list[str] = []
        # The waiting list a manager checks (schema.PendingItem): nothing leaves the progress without landing here.
        pending: list[dict] = []
        promoted: set[str] = set()
        answers: list[dict] = []
        # Below the 'moi_nguoi' level, what a message changes without its sender's right waits for a manager.
        from open_webui.tracker import edits as edits_rights, permits, sla

        level = await edits_rights.edit_level(channel_id)
        rights_checked = permits.checked(level, await sla.lock_start(channel_id))
        while groups:
            group = groups.pop(0)
            # The day these messages were sent: "today" for the model (relative dates such as "thứ 6 tuần này") and
            # the date written on what they change (done on, updated on), so reading old messages again (a rebuild)
            # dates them as they happened, not on the day of the rebuild.
            group_ns = _group_time(group)
            day = format_time(group_ns, TZ)[:10]
            roles = [f'{r["ten"]}: {", ".join(r["nguoi"])}' for r in ctx.config['vai_tro'].values()]
            for message in group:
                if message.id in extractions and message.id not in files_done:
                    files_done.add(message.id)
                    original = raw.get(message.id)
                    choosing = time.monotonic()
                    lines, records = await _file_rows(
                        channel.name, message, extractions[message.id], state, ctx,
                        original.user_id if original else None, row.archive or [], frozenset(skip_marks), channel_id,
                        pending, seen_contents, hours,
                    )
                    llm.note_time('chon_dong_tep', time.monotonic() - choosing)
                    # What was done with the file, for the update model (the items themselves are in the list).
                    message.attachments = [*message.attachments, *lines]
                    file_tasks += records
                    worklog.note(seen_sources, state)
            texts = ['\n'.join([m.content or '', *m.attachments]) for m in group]
            matching = time.monotonic()
            # Only a list that does not fit is cut down, and only then is it worth matching items by meaning.
            # A two-tier list (reconcile mode) needs them too: which items are shown in full.
            tiers = two_tier_items()
            scores = (
                await relevance.item_scores([item_text(item) for item in state.hang_muc], texts)
                if items_prompt_chars(state.hang_muc) > state_prompt_chars('\n'.join(texts))
                or (tiers and len(state.hang_muc) > tiers)
                else None
            )
            closed = await _closed_for_prompt(
                archive_by_id, texts, frozenset(m.id for m in group) if rebuilding else frozenset())
            # A proposed change of an open item (tracker.permits), or hours to record, is not work a message could give
            # details to.
            askable = [e for e in state.cho_xac_nhan if not (e.de_nghi_sua or e.gio_cho)]
            waiting_shown = await _closest(askable, [item_text(e) for e in askable], texts, WAITING_SHOWN, CLOSED_MIN_SCORE)
            llm.note_time('embedding', time.monotonic() - matching)
            shown_ids: list[str] = []
            senders = {author_of.get(m.id) for m in group} - {None}
            pinned = {
                item.id for item in state.hang_muc
                if item.trang_thai != 'hoan_thanh'
                and any(author_of.get(s[4:]) in senders for s in item.nguon if s.startswith('msg:'))
            }
            chat_messages, ref_map = build_update_messages(
                channel.name, state, group, TZ, TRACKER_MESSAGE_MAX_CHARS, group_ns, members, roles, scores,
                closed, shown_ids, parents, pinned, waiting_shown, rebuilding,
            )
            refs = list(ref_map)
            try:
                delta = await llm.generate_state_update(chat_messages, refs=refs, item_ids=shown_ids)
            except llm.TrackerOutputError as e:
                if len(group) >= 2:
                    half = len(group) // 2
                    log.warning('Tracker: %s for %d messages in %s; reading them in two halves', e, len(group), channel_id)
                    groups[0:0] = [group[:half], group[half:]]
                    continue
                # One message whose update does not fit: once more with twice the room, then it is left out so the
                # messages after it are still read (otherwise the channel would stop updating for good).
                try:
                    delta = await llm.generate_state_update(
                        chat_messages, max_tokens=max(TRACKER_MAX_TOKENS, min(TRACKER_MAX_TOKENS * 2, TRACKER_RETRY_MAX_TOKENS)),
                        refs=refs, item_ids=shown_ids,
                    )
                except llm.TrackerOutputError as again:
                    log.error(
                        'Tracker: message %s in %s could not be read (%s); shown to the managers', group[0].id, channel_id, again
                    )
                    # Not dropped silently: the managers see the message in the waiting list and add its work by hand.
                    text = ' '.join((group[0].content or '').split())
                    pending.append(
                        PendingItem(
                            id=new_item_id(),
                            ten=f'Tin nhắn chưa đọc được: {text[:120]}{"…" if len(text) > 120 else ""}',
                            chi_tiet=[f'Gửi bởi {group[0].user_name}; AI không đọc được việc trong tin này, hãy xem tin và thêm việc bằng tay.'],
                            chua_giao=True,
                            tao_luc=day,
                            cap_nhat_luc=day,
                            tin_lien_quan=[f'msg:{group[0].id}'],
                        ).model_dump()
                    )
                    continue
            # A long list shows most items in one line; the model may ask to see some in full first (a lookup, like a
            # tool call): they are shown with the rest and the same messages asked once more.
            wanted = {i for i in delta.xem_them if i in {item.id for item in state.hang_muc}}
            if TRACKER_RECONCILE and wanted and not (delta.cap_nhat or delta.hang_muc_moi):
                first_answer = delta
                shown_ids = []
                chat_messages, ref_map = build_update_messages(
                    channel.name, state, group, TZ, TRACKER_MESSAGE_MAX_CHARS, group_ns, members, roles, scores,
                    closed, shown_ids, parents, pinned | wanted, waiting_shown, rebuilding,
                )
                refs = list(ref_map)
                try:
                    delta = await llm.generate_state_update(chat_messages, refs=refs, item_ids=shown_ids)
                except llm.TrackerOutputError as e:
                    log.warning('Tracker: answer after a lookup of %d items unreadable (%s); first answer kept', len(wanted), e)
                    delta = first_answer
                counts['xem_them'] = counts.get('xem_them', 0) + len(wanted)
            # What the model asked to change, as it wrote it (refs m1.. of this call), kept with the batch record:
            # without it, an update that was understood but not applied could only be guessed at afterwards.
            answers.append({
                'tin': [f'{ref}={source[4:]}' for ref, source in ref_map.items()],
                'thay_doi': _answer_record(delta),
            })
            by_message = {f'msg:{m.id}': m for m in group}
            # Every message read (not a deleted one) gets an outcome; one still without is shown to the managers.
            readable = {ref: by_message[source] for ref, source in ref_map.items()
                        if source in by_message and not by_message[source].deleted}
            # A message is never about an item made from a message sent after it (same batch): such a change is
            # dropped here, so the message is asked about again below.
            def screen(answer):
                _changes_before_their_items(answer, state, ref_map, group, counts)

            screen(delta)
            # Reconcile mode: the one call saw every open item and thought before answering; a message it recorded
            # nothing for is chat, not work left unread (no second call per message, no waiting entry for it).
            # Every message gets an outcome, in reconcile mode too: one call over 59 messages of bd2 wrote one change
            # and named two messages as chat; the manager's "làm lại báo cáo tiến độ" and the tasks other messages gave
            # were lost. The messages the answer says nothing about are asked about once more, together.
            unread = await _cover_messages(
                chat_messages, delta, list(readable), {r: m.content for r, m in readable.items()}, refs, shown_ids,
                counts, answers, screen,
            )
            if TRACKER_RECONCILE:
                await recheck.left_out(
                    channel.name, delta, readable, state,
                    [*(str(e.get('ten') or '') for e in archive_by_id.values()), *(e.ten for e in state.cho_xac_nhan),
                     *(str(p.get('ten') or '') for p in pending)],
                    day, {ref: format_time(m.created_at, TZ)[:10] for ref, m in readable.items()},
                    {ref for ref, m in readable.items() if m.id in typed}, unread, counts, answers)
                screen(delta)
                unread = [ref for ref in unread if ref not in _covered_refs(delta, list(readable))]
            for ref in unread:
                message = readable[ref]
                if message.id in typed or any(h['msg'] == message.id for h in [*hours, *(p['gio_cho'] for p in pending if p.get('gio_cho'))]):
                    continue  # a time sheet: its lines are its outcome
                pending.append(PendingItem(
                    id=new_item_id(), ten=f'Tin nhắn chưa được ghi nhận: {_clip_text(message.content, 120)}',
                    chi_tiet=[f'Gửi bởi {message.user_name}; AI chưa ghi nhận việc nào từ tin này, hãy xem tin và thêm việc bằng tay nếu có.'],
                    chua_giao=True, tao_luc=day, cap_nhat_luc=day, tin_lien_quan=[f'msg:{message.id}'],
                    ly_do='AI chưa ghi nhận kết quả cho tin này',
                ).model_dump())
            if not TRACKER_RECONCILE:
                looking = time.monotonic()
                await _second_look(channel.name, delta, readable, raw, counts, answers, day)
                llm.note_time('xem_lai_tin', time.monotonic() - looking)
            before_rights = {i.id: i.model_copy(deep=True) for i in state.hang_muc} if rights_checked else None
            promoted |= _promote_waiting(state, delta)
            ref_sources, ref_days, sender_of = {}, {}, {}
            for ref, source in ref_map.items():
                message = by_message.get(source)
                if message is None:
                    continue
                original = raw.get(message.id)
                sender_of[ref] = original.user_id if original else None
                # Each change is dated by the message it comes from (an edit: when it was made; a deletion: today).
                ref_days[ref] = (day if message.deleted or (message.edited and not message.edited_at)
                                 else format_time(message.edited_at if message.edited else message.created_at, TZ)[:10])
                ref_sources[ref] = assign.Source(
                    text='\n'.join([message.content or '', *message.attachments]),
                    sender_id=sender_of[ref],
                    tagged=assign.tagged_ids(original.content if original else ''),
                )
            if len(ref_sources) == 1:
                # One message in this call: it is the source of every new item, whatever the model wrote.
                only = next(iter(ref_sources))
                for new in delta.hang_muc_moi:
                    if not any(r in ref_sources for r in new.nguon):
                        new.nguon = [only]
            withdrawn += _withdraw(state, delta, ref_map, {m.id for m in group if m.edited}, counts, pending)
            _closed_as_relations(delta, archive_by_id, state.hang_muc)
            if TRACKER_RECONCILE:
                # The model saw every open item: an id it wrote that is not one of them is new work when it names
                # the work, else dropped (counted); nothing is asked again. Then code-only checks (check.verify_delta).
                _unknown_ids_as_new(delta, {i.id for i in state.hang_muc}, counts)
                check.verify_delta(delta, readable, counts)
                names = {i.id: ' '.join(p for p in (i.ma_viec or i.ma, i.ten) if p) for i in state.hang_muc}
                await recheck.full_but_open(channel.name, delta, readable, names, counts, answers,
                                            {i.id: i.trang_thai for i in state.hang_muc})
                await recheck.done_with_a_rest(channel.name, delta, readable, names, counts, answers)
                await recheck.keep_appointments(channel.name, delta, readable, state, day, counts, answers)
            else:
                _unknown_ids_as_new(delta, {i.id for i in state.hang_muc}, counts, keep_unnamed=True)
                await _resolve_unknown_ids(channel.name, delta, readable, state.hang_muc, counts, answers)
                _unknown_ids_as_new(delta, {i.id for i in state.hang_muc}, counts)
                # Every proposed item and change is looked at once more, alone, before anything is applied: only the
                # owner, deadline, status, progress and target item the model confirms are kept (check.py).
                checking = time.monotonic()
                rejected: dict = {}
                first_recorded: set = set()
                items_by_id = {i.id: i for i in state.hang_muc}
                sources = _item_sources(channel_id, items_by_id, readable)
                pending += await check.check_delta(
                    channel.name, delta, readable, ref_map, items_by_id, day, counts, answers,
                    reread=rejected, recorded_out=first_recorded, item_sources=sources, neighbours=_twins(state),
                    closed=_closed_names(archive_by_id),
                )
                if rejected:
                    pending += await _reread_rejected(
                        chat_messages, delta, rejected, readable, ref_map, refs, shown_ids, state, archive_by_id,
                        channel.name, day, counts, answers, screen, item_sources=sources,
                        recorded_before=frozenset(first_recorded),
                    )
                llm.note_time('kiem_tra', time.monotonic() - checking)
            roles_now = assign.learned_roles(delta.vai_tro_moi, ref_sources, ref_map, ctx)
            if roles_now:
                ctx.config = await channel_config.update(channel_id, lambda c: channel_config.learn_roles(c, roles_now))
                learned += roles_now
            unsourced: list = []
            changed_groups = _assign_owners(delta, ref_sources, ctx, counts, state, unsourced)
            pending += [_pending_entry(new, group, day) for new in unsourced]
            state, merged = apply_delta(
                state, delta, ref_map, day, archived_keys, archive_by_id, group_ns, reopened, ref_days
            )
            # A message asked to cancel an item ("Trạng thái: Hủy"): the item waits for a manager, who confirms by
            # deleting it there or adds it back; it is out of the progress and the reports meanwhile.
            for request in delta.huy:
                cancelled = next((i for i in state.hang_muc if i.id == request['id']), None)
                if cancelled is None:
                    continue
                state.hang_muc = [i for i in state.hang_muc if i is not cancelled]
                grounds = request['ly_do'] or 'không nêu lý do'
                pending.append(to_review(cancelled, f'Tin nhắn đề nghị hủy việc này: {grounds}', grounds))
                counts['de_nghi_huy'] = counts.get('de_nghi_huy', 0) + 1
            for item in state.hang_muc:
                if item.id in changed_groups:
                    item.nhom = changed_groups[item.id].group
                    item.ben_ngoai = changed_groups[item.id].external
                    item.doi_nhom = changed_groups[item.id].teams
                    kept = {n: i for n, i in item.phu_trach_links.items() if n in item.phu_trach}
                    item.phu_trach_links = {**kept, **changed_groups[item.id].links}
            if before_rights is not None:
                # Its own name: `people` (the channel's members) is used after the loop (link_owners), and a Senders
                # there failed every run of a channel whose level let a sender's change wait (cahn_ttanm, 18/12/2026).
                senders = await permits.senders(channel, level, [raw[m.id] for m in group if m.id in raw])
                refused = permits.gate(state, before_rights, senders, day)
                pending += refused
                if refused:
                    counts['cho_quyen'] = counts.get('cho_quyen', 0) + len(refused)
            worklog.note(seen_sources, state)
            merged_away |= merged
            merged_into.update({source: m.vao for m in delta.gop for source in m.tu if source in merged})
            file_drops += _quoted_drops(delta, [m.content or '' for m in group], counts)
            if delta.tom_tat_lo:
                summaries.append(delta.tom_tat_lo)

        placing = time.monotonic()
        promoted |= await _typed_hours(channel, prompt_messages, typed, raw, state, ctx, row.archive or [], pending, hours, level,
                                       rights_checked, rebuilding, parents)
        worklog.note(seen_sources, state)
        llm.note_time('dat_gio', time.monotonic() - placing)

        # The gate (tracker.gate): every item new to the list, written now from the messages or added outside them
        # (the assistant, by hand, a waiting entry approved) since the last gate, is set against the items there.
        new_ids = {i.id for i in state.hang_muc} - {i.id for i in old_state.hang_muc}
        # A rebuild reads the whole channel in many runs: the gate is left out there (the merges it made are in the log
        # and made again; the whole list is looked over once the rebuild is swapped in, Trackers.complete).
        if rebuilding:
            gate_merged, gate_waiting, gate_before = {}, [], {}
        else:
            outside = await _added_outside(channel_id, state.ra_trung_den)
            gate_merged, gate_waiting, gate_before = await _gate(channel, state, new_ids, outside, counts, answers, today,
                                                                 candidates)
        merged_away |= set(gate_merged)
        pending += gate_waiting
        merges_to_log = dict(gate_merged)
        items_before = dict(gate_before)
        if not rebuilding:
            state.ra_trung_den = loaded_at
        # Once a day the whole list is looked over too (dedupe.py), the safety net for what the gate let through;
        # reconcile mode also right after a run that added several items (a plan read in parts).
        added = len(new_ids)
        if TRACKER_DEDUPE_DAILY and len(state.hang_muc) > 1 and (
            (state.ra_trung_luc or '') < today or (TRACKER_RECONCILE and added >= dedupe.REVIEW_AFTER_NEW)
        ):
            deduping = time.monotonic()
            items_before.update({i.id: i.model_copy(deep=True) for i in state.hang_muc if i.id not in items_before})
            seen = {i.id for i in state.hang_muc}
            if TRACKER_RECONCILE:
                daily = await dedupe.review_all(channel.name, state, counts, answers, today)
            else:
                daily = await dedupe.review(channel.name, state, counts, answers, today)
            merged_away |= daily
            merges_to_log.update(_merged_into(answers, daily, seen))
            state.ra_trung_luc = today
            llm.note_time('ra_trung', time.monotonic() - deduping)
        # A member who goes by a model's name (an account called "Knight") is a person, not the assistant: their
        # items were dropped or lost their owner ("123", 18/12/2026).
        ai_names = await _ai_names(candidates) - {normalize_key(p.name or '') for p in ctx.people}
        pending += _drop_ai_tasks(state, old_state, candidates, ai_names, today)
        chat_marks, unmatched = await _marks_from_chat(channel_id, file_drops, time.time_ns()) if file_drops else ({}, [])
        for file_id, mark in chat_marks.items():
            await Trackers.set_file_mark(channel_id, file_id, mark, mark['msg'])
        # A file a manager marked as reference: its items go, by that person's hand. A file the messages call
        # reference (the model read it so): its items wait for a manager instead.
        marked_removed = drop_marked_files(state, skip_marks)
        put_aside: list = []
        drop_marked_files(state, chat_marks, put_aside)
        for removed in put_aside:
            name = next((m['ten'] for f, m in chat_marks.items() if f'file:{f}' in removed.nguon), 'tệp')
            pending.append(to_review(removed, f'Tin nhắn nói tệp "{name}" không cần theo dõi'))
        attached = (
            {f'file:{i}' for m in await Trackers.get_file_messages(channel_id, FILE_SEARCH_LIMIT) for i in _attached_file_ids(m)}
            if edited
            else set()
        )
        retracted = withdrawn + _retract(
            state, {f'msg:{d.get("id")}' for d in deletions} | vanished, edited, pending, attached
        )
        # Anything else that was open when the run started and is gone now, without being merged into another item
        # or removed by a manager's mark, waits for a manager too: code never drops work on its own.
        reviewed = {entry.get('id') for entry in pending}
        now_ids = {item.id for item in state.hang_muc}
        manager_marked = set(drop_marked_files(load_state(row.state), skip_marks)) if skip_marks else set()
        for item in old_state.hang_muc:
            if (item.id and item.id not in now_ids and item.id not in merged_away and item.id not in reviewed
                    and item.ten not in manager_marked):
                pending.append(to_review(item, 'Không còn trong danh sách sau lần cập nhật'))
                counts['giu_lai_cho_duyet'] = counts.get('giu_lai_cho_duyet', 0) + 1
        # Teams declared in the channel ("AM: @…", now or before) replace the team names that owned items.
        channel_config.apply_roles(state, ctx.config)
        link_owners(state, people, ctx.config.get('bi_danh'))
        last_part = not rebuilding or not await Trackers.get_new_messages(channel_id, watermark, 1)
        if last_part:  # of a rebuild: the parts before it are seen by nobody
            await recheck.overview(channel.name, state, None if rebuilding else old_state, today, len(row.archive or []))
        stored = {**state.model_dump(), 'schema_version': SCHEMA_VERSION}
        _drop_sources(stored, {f'msg:{d.get("id")}' for d in deletions} | vanished)
        sources = [m.id for m in candidates]
        changed_items = worklog.changes(old_state, load_state(stored), seen_sources, {**merged_into, **merges_to_log})
        item = {
            'source_type': 'message_batch',
            'source_ids': sources,
            'period_start': min([m.created_at for m in candidates] or [time.time_ns()]),
            'period_end': max([m.created_at for m in candidates] or [time.time_ns()]),
            'summary': ' '.join(
                [
                    *_file_summary(file_tasks, retracted, marked_removed),
                    *(f'Đánh dấu tệp "{m["ten"]}" không cần cập nhật đầu việc theo tin nhắn.' for m in chat_marks.values()),
                    *(f'Chưa rõ tệp nào khớp "{name}", chưa đánh dấu tệp nào.' for name in unmatched),
                    *summaries,
                ]
            ),
            'data': {
                'edited_ids': [m.id for m in edited],
                'deleted_ids': [d.get('id') for d in deletions] + sorted(v[4:] for v in vanished),
                'attachments': [line for lines in attachments.values() for line in lines],
                **({'file_tasks': file_tasks} if file_tasks else {}),
                **({timelog.HOURS_KEY: hours} if hours else {}),
                **({'giao_viec': counts} if counts else {}),
                **({'viec_bi_go': retracted} if retracted else {}),
                **({'tep_danh_dau': [m['ten'] for m in chat_marks.values()]} if chat_marks else {}),
                **({'viec_bo_theo_tep': marked_removed} if marked_removed else {}),
                **({'vai_tro_moi': learned} if learned else {}),
                **({'tra_loi_model': _clip_answers(answers)} if answers else {}),
                **({'cho_xac_nhan': [p['ten'] for p in pending]} if pending else {}),
                # What the run changed on each item, for the item's own history (tracker.worklog).
                **({worklog.RUN_KEY: changed_items} if changed_items else {}),
                # Seconds per step (model calls by purpose, waiting for a free model slot, file reading, row
                # choice, embeddings) and in all, to see where a run's time goes.
                'thoi_gian': {**spent, 'tong': round(time.monotonic() - run_started, 1)},
            },
        }
        # The last part of a rebuild: the edits made by hand are applied again when it is swapped in; those whose work
        # the sources and the name no longer find are looked for by the model first (outside the row lock).
        edits_found = codes_found = None
        if rebuilding and last_part:
            from open_webui.tracker import edits as edits_log

            try:
                edits_found = await edits_log.match_unmatched(channel.name, channel_id, stored, row.archive)
            except llm.TrackerLLMError as error:
                log.warning('Tracker: edits of %s not matched by the model: %s', channel_id, error)
            try:
                from open_webui.tracker import codes

                codes_found = await codes.match_lost(channel.name, channel_id, stored, row.archive)
            except Exception:  # those codes wait for a manager, with the minutes recorded on them
                log.exception('Tracker: work codes of %s not matched by the model', channel_id)
        stored_ok = await Trackers.complete(
            channel_id,
            lease_id,
            state=stored,
            watermark=watermark,
            edit_watermark=edit_watermark,
            item=item,
            deletions_done=len(deletions),
            retry_after_ns=retry_after_ns,
            merged_away=merged_away | (started_ids - {i.id for i in state.hang_muc}),
            reread_done=reread_done,
            pending=pending,
            reopened=reopened,
            promoted=promoted,
            loaded_at=loaded_at,
            edits_found=edits_found,
            merges={**merged_into, **merges_to_log},
            codes_found=codes_found,
        )
        if stored_ok:
            await claims_log.read_by_tracker([m.id for m in candidates])
        if stored_ok:
            await timelog.record(channel)
        if stored_ok and merges_to_log:
            from open_webui.tracker import edits as edits_log

            await edits_log.log_merges(channel_id, merges_to_log, items_before)
        log.info(
            'Tracker updated channel %s with %s messages, %s deletions in %.1fs',
            channel_id,
            len(candidates),
            len(deletions),
            time.monotonic() - started,
        )
    except Exception as e:
        log.exception('Tracker failed for channel %s', channel_id)
        await Trackers.fail(channel_id, lease_id, f'{type(e).__name__}: {e}')


async def build_channel_context(channel_id: str, exclude_message_ids: Optional[set[str]] = None) -> str:
    """Project state plus the unprocessed tail, for injection into a model prompt."""
    row = await Trackers.get_state(channel_id)
    watermark = row.watermark if row else 0
    state = load_state(row.state if row else None)

    parts = []
    if row and row.state:
        updated = format_time(row.processed_at, TZ) if row.processed_at else 'không rõ'
        parts.append(
            f'TRẠNG THÁI DỰ ÁN (tổng hợp tự động, cập nhật lúc {updated}):\n'
            + render_state_markdown(state, TRACKER_STATE_MAX_CHARS)
        )
    else:
        parts.append('TRẠNG THÁI DỰ ÁN: chưa có bản tổng hợp.')
    try:
        channel = await Channels.get_channel_by_id(channel_id)
        from open_webui.tracker import config as tracker_config

        can_edit = tracker_config.TRACKER_ENABLE_CHANNEL_EDITS or tracker_config.TRACKER_ENABLE_CHAT_EDITS
        members = assign.members_text(await assign.build_context(channel), can_edit) if channel else ''
        if members:
            parts.append(members)
    except Exception:
        log.exception('Tracker: could not list the members of channel %s', channel_id)

    exclude = exclude_message_ids or set()
    tail = [
        m
        for m in await Trackers.get_tail_messages(channel_id, watermark, TRACKER_TAIL_LIMIT)
        if is_tracked_message(m) and m.id not in exclude and (m.content or _file_names(m))
    ]
    if tail:
        prompt_messages = await _to_prompt_messages(tail, set())
        lines, used = [], 0
        for i, m in enumerate(reversed(prompt_messages)):
            line = format_message_line(f't{len(prompt_messages) - i}', m, TZ, None, 500)
            if used + len(line) > TRACKER_TAIL_MAX_CHARS:
                break
            lines.append(line)
            used += len(line)
        lines.reverse()
        omitted = len(prompt_messages) - len(lines)
        header = 'TIN NHẮN MỚI CHƯA ĐƯỢC TỔNG HỢP (mới hơn trạng thái trên, ưu tiên khi trả lời):'
        if omitted:
            header += f' ({omitted} tin cũ hơn đã lược bỏ)'
        parts.append(header + '\n<du_lieu>\n' + '\n'.join(lines) + '\n</du_lieu>')

    # No run is started from here: what the assistant reads may be newer than the summary (the messages above), and
    # the channel is run once it is quiet or someone presses refresh, never while the assistant answers.
    return '\n\n'.join(parts)
