"""The assistant changing work items when asked inside a channel, and the tracker reading the same message.

In a channel the tracker reads every message, the requests to the assistant too ("@Knight hủy việc X"). When the
assistant also saves the change with its edit tool (tracker.tools.update_project_work), the asking message would be
written twice: a work item added twice, or the tracker reading the request differently from what was saved. So the
tool tags the asking message (Message.meta['tracker_ai'], meta only: the message does not count as edited) with what
it did, and the tracker does not read a tagged message (service.saved_by_ai; it waits for the assistant's answer to be
done first, service.awaiting_ai):

    {'khoa': action + item, 'trang_thai': 'cho_xac_nhan' | 'da_luu', 'noi_dung': 'hủy «X»'}

- 'cho_xac_nhan': the tool showed what it would do and waits for the sender to agree; the change is not saved, so the
  tracker does not make it from this message either (the assistant saves it when the sender agrees);
- 'da_luu': saved in the progress as the sender's change by hand (logged, announced in the channel).

When the sender agrees in a later message, that message is tagged 'da_luu' and so is the request it agreed to (the
tag with the same key on the sender's recent messages in the channel). A message the assistant answered without its
tool (a question, a report it left to the tracker, a failed answer) has no tag and is read as usual.
"""

import logging
import time
from typing import Optional

from sqlalchemy import select, update

from open_webui.internal.db import get_async_db_context
from open_webui.models.messages import Message

log = logging.getLogger(__name__)

META_KEY = 'tracker_ai'
WAITING, SAVED = 'cho_xac_nhan', 'da_luu'
WORDS = {WAITING: 'chờ người gửi xác nhận, chưa lưu', SAVED: 'đã lưu vào tiến độ'}
# How far back the request a confirmation agrees to is looked for, among the sender's messages in the channel.
LOOK_BACK_NS = 24 * 3600 * 1_000_000_000
LOOK_BACK_MESSAGES = 30


def tags(meta: Optional[dict]) -> list[str]:
    """The tags shown to the update model for a message: "đã lưu vào tiến độ: hủy «X»"."""
    out = []
    for entry in (meta or {}).get(META_KEY) or []:
        if isinstance(entry, dict) and entry.get('trang_thai') in WORDS and entry.get('noi_dung'):
            out.append(f'{WORDS[entry["trang_thai"]]}: {entry["noi_dung"]}')
    return out


def _with(entries: list, entry: dict) -> list:
    """The entries with this one, replacing the one with the same key."""
    kept = [e for e in entries or [] if isinstance(e, dict) and e.get('khoa') != entry['khoa']]
    return [*kept, entry][-10:]


async def _write(db, message: Message, entry: dict) -> None:
    meta = dict(message.meta or {})
    meta[META_KEY] = _with(meta.get(META_KEY) or [], entry)
    # Only the meta: updated_at stays, so the message is not read as edited (service: edited messages).
    await db.execute(update(Message).where(Message.id == message.id).values(meta=meta))


async def note(channel_id: str, reply_id: Optional[str], user_id: str, key: str, status: str, text: str) -> Optional[str]:
    """Tag the message the assistant's reply `reply_id` answers with what the tool did; with 'da_luu', also the
    sender's earlier message waiting for this same change. Returns the id of the message tagged, None when it is not
    found (the change itself is saved either way)."""
    entry = {'khoa': key, 'trang_thai': status, 'noi_dung': text[:300]}
    try:
        async with get_async_db_context() as db:
            reply = await db.get(Message, reply_id) if reply_id else None
            asked_id = ((reply.meta or {}).get('asked_by') if reply is not None else None)
            asked = await db.get(Message, asked_id) if asked_id else None
            if asked is None:
                # A reply made before replies named their message: the sender's latest message in the channel.
                before = reply.created_at if reply is not None else time.time_ns()
                asked = (await db.execute(
                    select(Message)
                    .where(Message.channel_id == channel_id, Message.user_id == user_id, Message.created_at <= before)
                    .order_by(Message.created_at.desc())
                    .limit(5)
                )).scalars().first()
                if asked is not None and (asked.meta or {}).get('model_id'):
                    asked = None
            if asked is None or asked.channel_id != channel_id:
                return None
            await _write(db, asked, entry)
            if status == SAVED:
                earlier = (await db.execute(
                    select(Message)
                    .where(Message.channel_id == channel_id, Message.user_id == user_id,
                           Message.created_at < asked.created_at, Message.created_at >= asked.created_at - LOOK_BACK_NS)
                    .order_by(Message.created_at.desc())
                    .limit(LOOK_BACK_MESSAGES)
                )).scalars().all()
                for message in earlier:
                    waiting = [e for e in (message.meta or {}).get(META_KEY) or []
                               if isinstance(e, dict) and e.get('khoa') == key and e.get('trang_thai') == WAITING]
                    if waiting:
                        await _write(db, message, entry)
                        break
            await db.commit()
            return asked.id
    except Exception:
        log.exception('Tracker: could not tag the message asking the assistant for "%s"', key)
        return None
