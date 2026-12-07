"""Rule results are evidence signals, never a negative semantic verdict."""
from dataclasses import dataclass
from enum import Enum
import re
from open_webui.tracker.evidence import contains_phrase, fold


class EvidenceStatus(str, Enum):
    VERIFIED = 'verified'
    UNKNOWN = 'unknown'
    CONFLICT = 'conflict'
    REJECTED = 'rejected'


@dataclass(frozen=True)
class Decision:
    status: EvidenceStatus
    value: int | None = None


def progress_decision(proposed, answer, texts):
    """Validator must confirm actual task scope. Unknown formats need a grounded quote."""
    if proposed is None:
        return Decision(EvidenceStatus.UNKNOWN)
    quote = str(answer.get('cau_tien_do') or '').strip()
    grounded = bool(len(fold(quote).split()) >= 2 and any(contains_phrase(t, quote) for t in texts))
    raw = str(answer.get('tien_do_tin') or '').strip()
    corrected = int(raw) if raw.isdigit() and 0 <= int(raw) <= 100 else None
    confirmed = answer.get('tien_do') is True
    exact = any(re.search(r'(?<![\d.,])' + str(proposed) + r'(?:[.,]0+)?\s*(?:%|phan\s+tram)', 
                          t.lower().replace('phần trăm', 'phan tram'), re.I) for t in texts)
    if grounded and corrected is not None:
        if confirmed and corrected != proposed:
            return Decision(EvidenceStatus.CONFLICT)
        return Decision(EvidenceStatus.VERIFIED, corrected)
    if confirmed and exact:
        return Decision(EvidenceStatus.VERIFIED, proposed)
    return Decision(EvidenceStatus.UNKNOWN if confirmed or grounded else EvidenceStatus.REJECTED)
