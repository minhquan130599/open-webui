"""Lossless structural splitting. Unit IDs refer to a source revision, never an LLM task number."""
import hashlib
import re
from dataclasses import dataclass


@dataclass(frozen=True)
class Unit:
    ref: str
    key: str
    source: str
    text: str
    context: str = ''
    sender: str = ''
    sent_ns: int = 0


_ROW = re.compile(r'^\s*\|.*\|\s*$')
_SEPARATOR = re.compile(r'^\s*\|[\s|:-]+\|\s*$')
_BULLET = re.compile(r'^\s*(?:[-*•]|\d+[.)])\s+\S')
_FIELD = re.compile(r'^\s*(?:[-*]\s*)?(?:\*{0,2})(?:phụ trách|người phụ trách|pic|deadline|hạn(?: hoàn thành| bàn giao)?|trạng thái|tiến độ|vướng mắc|kết quả|nội dung|bắt đầu|phối hợp|tiếp theo)\s*[:：]', re.I)


def blocks(text):
    """Preserve label/value blocks, Markdown table rows and bullet boundaries.
    Keep headings/table headers as context rather than independent tasks.
    """
    result, current, context, table_header = [], [], '', ''
    def flush():
        if current:
            result.append(('\n'.join(current), context))
            current.clear()
    lines = (text or '').splitlines()
    for i, line in enumerate(lines):
        if not line.strip():
            flush()
            continue
        if _ROW.match(line):
            flush()
            if i + 1 < len(lines) and _SEPARATOR.match(lines[i+1]):
                table_header = line
            elif not _SEPARATOR.match(line):
                result.append((line, '\n'.join(x for x in (context, table_header) if x)))
            continue
        if line.lstrip().startswith('#') or (line.strip().startswith('**') and line.strip().endswith('**') and ':' not in line):
            flush()
            context = line
            table_header = ''
            continue
        if _BULLET.match(line) and not _FIELD.match(line.replace('**', '')):
            flush()
        current.append(line)
    flush()
    if not result and (text or '').strip():
        result.append((text, ''))
    # Free prose: split only obvious sentence/semicolon boundaries; retain original message for context.
    if len(result) == 1 and not result[0][1] and not _ROW.match(result[0][0]) and '\n' not in result[0][0]:
        parts = re.split(r'(?<=[;!?])\s+|(?<=\.)\s+(?=[A-ZÀ-Ỹ])', result[0][0])
        if len(parts)>1 and all(len(p.split())>=3 for p in parts):
            return [(p, '') for p in parts]
    return result


def source_units(readable):
    result = []
    for ref, msg in readable.items():
        pieces = blocks(msg.content)
        # A single block follows the existing message-level coverage path.
        if len(pieces) < 2:
            continue
        revision = getattr(msg, 'edited_at', None) or msg.created_at
        part = getattr(msg, 'part', None) or ''
        for i, (text, context) in enumerate(pieces, 1):
            digest = hashlib.sha256(f'{msg.id}|{revision}|{part}|{i}|{context}|{text}'.encode()).hexdigest()[:24]
            result.append(Unit(f'{ref}u{i}', digest, f'msg:{msg.id}', text, context,
                               getattr(msg, 'user_name', ''), msg.created_at))
    return result


def split_text(text, limit):
    """Prefer newline boundaries and preserve all original characters."""
    if limit < 1:
        raise ValueError('limit must be positive')
    chunks = []
    while len(text) > limit:
        cut = text.rfind('\n', 0, limit + 1)
        cut = cut + 1 if cut >= limit // 2 and cut < limit else limit
        chunks.append(text[:cut])
        text = text[cut:]
    if text:
        chunks.append(text)
    return chunks
