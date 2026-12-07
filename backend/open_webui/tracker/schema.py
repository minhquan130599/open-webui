"""Project state schema and the deterministic merge around the LLM update.

Every work item has a stable id assigned here, never by the LLM. For each batch the LLM returns only what
changed (`StateDelta`: new items, updates and merges by id), and `apply_delta` folds it into the state, so
the output stays small however many items a project has, and an item the LLM does not mention is kept as is.
The LLM cites new evidence with short refs (m1, m2...) that are mapped back to message ids here, so source
lists never depend on the model copying long ids correctly.

Items closed or cancelled by a channel owner live in the archive (`tracker_state.archive`), outside the
state the LLM sees; `reconcile` keeps them out and keeps every open item at commit time.
"""

import datetime
import re
import unicodedata
import uuid
from typing import Literal, Optional

from pydantic import BaseModel, Field, field_validator, model_validator

SCHEMA_VERSION = 2

# Open work items are never cut; the archive holds closed/cancelled ones outside the LLM's view.
MAX_LIST_ENTRIES = 20
MAX_DECISIONS = 40
MAX_SOURCES = 5

STATUSES = ('chua_bat_dau', 'dang_lam', 'bi_chan', 'tam_dung', 'hoan_thanh')
STATUS_LABELS = {
    'chua_bat_dau': 'Chưa bắt đầu',
    'dang_lam': 'Đang làm',
    'bi_chan': 'Bị chặn',
    'tam_dung': 'Tạm dừng',
    'hoan_thanh': 'Hoàn thành',
}
RISK_LEVELS = ('thap', 'trung_binh', 'cao')
RISK_LABELS = {'thap': 'Thấp', 'trung_binh': 'Trung bình', 'cao': 'Cao'}

CANCELLED = ('cancelled', 'canceled', 'huy')
_STATUS_ALIASES = {
    'todo': 'chua_bat_dau',
    'not_started': 'chua_bat_dau',
    'in_progress': 'dang_lam',
    'doing': 'dang_lam',
    'blocked': 'bi_chan',
    'paused': 'tam_dung',
    'on_hold': 'tam_dung',
    'done': 'hoan_thanh',
    'completed': 'hoan_thanh',
}
_RISK_ALIASES = {'low': 'thap', 'medium': 'trung_binh', 'high': 'cao'}
_DATE_RE = re.compile(r'^\d{4}-\d{2}-\d{2}$')


def _clean_text(value) -> Optional[str]:
    if value is None:
        return None
    text = str(value).strip()
    return text or None


def _clean_list(value) -> list[str]:
    if value is None:
        return []
    if isinstance(value, str):
        value = [value]
    return [text for text in (_clean_text(v) for v in value) if text]


def _clean_date(value) -> Optional[str]:
    text = _clean_text(value)
    if text and _DATE_RE.match(text[:10]):
        return text[:10]
    return None


_DUE_WITH_YEAR = ('%Y-%m-%d', '%d/%m/%Y', '%d-%m-%Y', '%d.%m.%Y', '%d/%m/%y')
_DUE_NO_YEAR = ('%d/%m', '%d-%m', '%d.%m')


def due_date(value, today: str) -> Optional[str]:
    """A deadline the model wrote, as YYYY-MM-DD. The model is asked for that form but sometimes writes the date as
    the message did ("23/11", "24/12/2026"): read as a date, a day without a year falls in the year of `today` (the
    day the message was sent), or the next one when that would be more than half a year back."""
    text = (_clean_text(value) or '')[:10].strip()
    if not text:
        return None
    try:
        base = datetime.date.fromisoformat(today)
    except ValueError:
        base = None
    for fmt in _DUE_WITH_YEAR:
        try:
            due = datetime.datetime.strptime(text, fmt).date()
        except ValueError:
            continue
        # A year before the message's and over half a year back: the model filled in a wrong year for a date written
        # without one (a 2026 table in an image read as 16/11/2025); nobody gives work due a year ago.
        if base and due.year != base.year and (base - due).days > 183:
            try:
                fixed = due.replace(year=base.year)
                due = fixed if (base - fixed).days <= 183 else due.replace(year=base.year + 1)
            except ValueError:
                pass
        return due.isoformat()
    if base is None:
        return None
    for fmt in _DUE_NO_YEAR:
        separator = fmt[2]
        try:
            # A leap year, so 29/02 reads; the year is set below.
            parsed = datetime.datetime.strptime(f'{text}{separator}2000', f'{fmt}{separator}%Y')
        except ValueError:
            continue
        try:
            due = datetime.date(base.year, parsed.month, parsed.day)
            if (base - due).days > 183:
                due = datetime.date(base.year + 1, parsed.month, parsed.day)
        except ValueError:
            return None
        return due.isoformat()
    return None


class _Entry(BaseModel):
    nguon: list[str] = Field(default_factory=list)

    @field_validator('noi_dung', mode='before', check_fields=False)
    @classmethod
    def _content(cls, value):
        return _clean_text(value) or ''

    @field_validator('nguon', mode='before')
    @classmethod
    def _sources(cls, value):
        return _clean_list(value)


MAX_DETAILS = 8


def clean_time(value) -> Optional[str]:
    """'17:00', '9h', '9:5' -> 'HH:MM'; anything that is not a time of day -> None (a format check of the value)."""
    text = (_clean_text(value) or '').lower().replace('h', ':').replace('g', ':').rstrip(':')
    hour, _, minute = text.partition(':')
    if not hour.isdigit() or (minute and not minute.isdigit()):
        return None
    h, m = int(hour), int(minute or 0)
    return f'{h:02d}:{m:02d}' if 0 <= h <= 23 and 0 <= m <= 59 else None


# What a report states, written into the item's details by apply_delta under these labels; a newer report replaces the
# line with the same label (the label is written by code, so it is found again by its exact start).
RESULT_LABEL, OUTPUT_LABEL, NEXT_LABEL, HELPERS_LABEL = 'Kết quả báo cáo', 'Đầu ra:', 'Tiếp theo:', 'Phối hợp:'


def report_details(details: list[str], day: str, result=None, next_step=None, helpers=None, output=None) -> list[str]:
    """The item's details with what a report states: the latest result (dated), output, next step and the people
    helping, each replacing the line it had before; the other details are kept after them."""
    stamp = f' {day[8:10]}/{day[5:7]}' if day and len(day) >= 10 else ''
    names = ', '.join(n for n in helpers or [] if str(n).strip())
    fresh = [
        (RESULT_LABEL, f'{RESULT_LABEL}{stamp}: {result}' if result else ''),
        (OUTPUT_LABEL, f'{OUTPUT_LABEL} {output}' if output else ''),
        (NEXT_LABEL, f'{NEXT_LABEL} {next_step}' if next_step else ''),
        (HELPERS_LABEL, f'{HELPERS_LABEL} {names}' if names else ''),
    ]
    written = [(label, line[:300]) for label, line in fresh if line]
    if not written:
        return details
    labels = {label for label, _ in written}
    kept = [d for d in details if not any(d.startswith(label) for label in labels)]
    return [*(line for _, line in written), *kept][:MAX_DETAILS]


class WorkItem(_Entry):
    # Assigned by apply_delta / ensure_item_ids, never trusted from the LLM for new items.
    id: Optional[str] = None
    ten: str = Field(min_length=1)
    phu_trach: list[str] = Field(default_factory=list)
    # User ids resolved from phu_trach against the channel's people; [] when unknown or ambiguous.
    phu_trach_ids: list[str] = Field(default_factory=list)
    # Owner name -> account, fixed when the account is known for sure (an @tag, a hand assignment, a role): never
    # matched again by name, so two people with the same name are never mixed up.
    phu_trach_links: dict[str, str] = Field(default_factory=dict)
    trang_thai: Literal['chua_bat_dau', 'dang_lam', 'bi_chan', 'tam_dung', 'hoan_thanh'] = 'dang_lam'
    tien_do: Optional[int] = None
    han: Optional[str] = None
    # Time of the deadline when the message gives one ("05/12/2026, 17:00" -> "17:00"); the day stays in han.
    han_gio: Optional[str] = None
    vuong_mac: Optional[str] = None
    # Short points that do not fit the name (from imported files), and the latest result, next step and the people
    # helping as the reports state them ("Kết quả 03/12: …", "Tiếp theo: …", "Phối hợp: …"); nothing is lost.
    chi_tiet: list[str] = Field(default_factory=list)
    # Asked for (by a customer, in a file) but nobody has taken it on yet: no owner, no due date until assigned.
    chua_giao: bool = False
    # The role or team the work was given to ("AM", "Cả nhóm"), when it was not given to named people.
    nhom: Optional[str] = None
    # Owners outside the company (a customer, a partner "PH04"): shown as such, never linked to an account.
    ben_ngoai: list[str] = Field(default_factory=list)
    # Owners that are a team or role ("AM", "SOC") nobody is declared for yet in the channel; they are replaced by its
    # people once the channel declares them.
    doi_nhom: list[str] = Field(default_factory=list)
    # YYYY-MM-DD in the tracker timezone: first seen, last changed, and when it reached hoan_thanh.
    tao_luc: Optional[str] = None
    cap_nhat_luc: Optional[str] = None
    hoan_thanh_luc: Optional[str] = None
    # The day each value holds for (YYYY-MM-DD), field -> day: the day of the message that said it, or the day a file
    # reports on. A file read later that reports on an earlier day does not overwrite a newer value (filerows).
    moc: dict[str, str] = Field(default_factory=dict)
    bang_chung: dict[str, list[str]] = Field(default_factory=dict)
    ngay_bat_dau: Optional[str] = None
    moc_ban_giao: list[dict] = Field(default_factory=list)
    ket_qua_ca_nhan: dict[str, dict] = Field(default_factory=dict)
    event_ids: list[str] = Field(default_factory=list)
    han_dieu_kien: Optional[str] = None
    tien_do_pham_vi: Optional[str] = None
    tien_do_do_chinh_xac: Optional[str] = None

    @field_validator('moc', mode='before')
    @classmethod
    def _value_days(cls, value):
        return {str(k): str(v)[:26] for k, v in (value or {}).items() if k and v} if isinstance(value, dict) else {}

    @field_validator('phu_trach_ids', mode='before')
    @classmethod
    def _owner_ids(cls, value):
        return _clean_list(value)

    @field_validator('phu_trach_links', mode='before')
    @classmethod
    def _owner_links(cls, value):
        return {str(k): str(v) for k, v in (value or {}).items() if k and v} if isinstance(value, dict) else {}

    @field_validator('chi_tiet', mode='before')
    @classmethod
    def _details(cls, value):
        return [text[:300] for text in _clean_list(value)][:MAX_DETAILS]

    @field_validator('han_gio', mode='before')
    @classmethod
    def _due_time(cls, value):
        return clean_time(value)

    @field_validator('chua_giao', mode='before')
    @classmethod
    def _unassigned(cls, value):
        return bool(value)

    @field_validator('ben_ngoai', 'doi_nhom', mode='before')
    @classmethod
    def _outside(cls, value):
        return _clean_list(value)

    @field_validator('nhom', mode='before')
    @classmethod
    def _group(cls, value):
        return _clean_text(value)

    @field_validator('tao_luc', 'cap_nhat_luc', 'hoan_thanh_luc', mode='before')
    @classmethod
    def _dates(cls, value):
        return _clean_date(value)

    @field_validator('ten', mode='before')
    @classmethod
    def _name(cls, value):
        return _clean_text(value) or ''

    @field_validator('phu_trach', mode='before')
    @classmethod
    def _owners(cls, value):
        return _clean_list(value)

    @field_validator('trang_thai', mode='before')
    @classmethod
    def _status(cls, value):
        text = (_clean_text(value) or 'dang_lam').lower().replace(' ', '_').replace('-', '_')
        text = _STATUS_ALIASES.get(text, text)
        return text if text in STATUSES else 'dang_lam'

    @field_validator('tien_do', mode='before')
    @classmethod
    def _progress(cls, value):
        if value is None or value == '':
            return None
        match = re.search(r'\d+', str(value))
        return min(max(int(match.group()), 0), 100) if match else None

    @field_validator('han', mode='before')
    @classmethod
    def _due(cls, value):
        return _clean_date(value)

    @field_validator('vuong_mac', mode='before')
    @classmethod
    def _blocker(cls, value):
        return _clean_text(value)


class Decision(_Entry):
    noi_dung: str = Field(min_length=1)
    ngay: Optional[str] = None

    @field_validator('ngay', mode='before')
    @classmethod
    def _date(cls, value):
        return _clean_date(value)


class Risk(_Entry):
    noi_dung: str = Field(min_length=1)
    muc_do: Literal['thap', 'trung_binh', 'cao'] = 'trung_binh'

    @field_validator('muc_do', mode='before')
    @classmethod
    def _level(cls, value):
        text = (_clean_text(value) or 'trung_binh').lower().replace(' ', '_')
        text = _RISK_ALIASES.get(text, text)
        return text if text in RISK_LEVELS else 'trung_binh'


class NextStep(_Entry):
    noi_dung: str = Field(min_length=1)
    phu_trach: list[str] = Field(default_factory=list)
    han: Optional[str] = None

    @field_validator('phu_trach', mode='before')
    @classmethod
    def _owners(cls, value):
        return _clean_list(value)

    @field_validator('han', mode='before')
    @classmethod
    def _due(cls, value):
        return _clean_date(value)


class PendingItem(WorkItem):
    """Work kept out of the progress (reports, reminders, totals) until a channel manager adds it or deletes it, or
    a message gives it an owner or a due date (the model sees the closest ones): a new item read without a message
    it could name as the source, the steps of a file not deployed yet, and every item code would otherwise remove
    (withdrawn by an edit, source deleted, file said to be reference). Nothing is removed without a person seeing it."""

    # Its sources: the messages read in that call ("msg:<id>"), or the item's own sources (files, table rows).
    tin_lien_quan: list[str] = Field(default_factory=list)
    # Owners as the model read them; nobody is assigned until the manager confirms and assigns.
    phu_trach_doc_duoc: list[str] = Field(default_factory=list)
    # Why it waits, shown to the manager ("Bước dự kiến trong tệp X, chưa triển khai").
    ly_do: str = ''
    # A message asked to cancel this item: the grounds it gave. The manager confirms the cancelling (the item goes to
    # the archive as cancelled, like cancelling by hand) or adds it back to the progress.
    de_nghi_huy: str = ''


# Fields of a waiting entry that are not part of the work item it becomes.
PENDING_ONLY = frozenset({'tin_lien_quan', 'phu_trach_doc_duoc', 'ly_do', 'de_nghi_huy'})


def to_review(item: 'WorkItem', reason: str, cancel_reason: str = '') -> dict:
    """An item taken out of the progress, as a waiting entry with its reason: its owners, due date and sources are
    kept, so adding it back restores it as it was. cancel_reason: a message asked to cancel it, on these grounds."""
    data = item.model_dump()
    return PendingItem(
        **{
            **data,
            'tin_lien_quan': list(item.nguon),
            'phu_trach_doc_duoc': list(item.phu_trach),
            'ly_do': reason,
            'de_nghi_huy': cancel_reason,
        }
    ).model_dump()


class ProjectState(BaseModel):
    tong_quan: str = ''
    hang_muc: list[WorkItem] = Field(default_factory=list)
    # Waiting for a channel manager (see PendingItem); not part of the progress.
    cho_xac_nhan: list[PendingItem] = Field(default_factory=list)
    quyet_dinh: list[Decision] = Field(default_factory=list)
    rui_ro: list[Risk] = Field(default_factory=list)
    viec_tiep_theo: list[NextStep] = Field(default_factory=list)
    # The day (YYYY-MM-DD) the open items were last looked over for the same work written twice (dedupe.py).
    ra_trung_luc: Optional[str] = None

    @field_validator('tong_quan', mode='before')
    @classmethod
    def _summary(cls, value):
        return _clean_text(value) or ''

    @field_validator('hang_muc', 'cho_xac_nhan', 'quyet_dinh', 'rui_ro', 'viec_tiep_theo', mode='before')
    @classmethod
    def _drop_unnamed(cls, value):
        # An entry without a name/content is noise; drop it instead of rejecting the whole update.
        if not isinstance(value, list):
            return []
        return [v for v in value if not isinstance(v, dict) or _clean_text(v.get('ten', v.get('noi_dung')))]


class Assignment(BaseModel):
    """How the work was given, read by the model; assign.py works out who that is."""

    kieu: str = 'ten'  # ten | chuc_vu | ca_nhom | tu_nhan | khong_ro
    ten: list[str] = Field(default_factory=list)
    chuc_vu: Optional[str] = None
    ben_ngoai: list[str] = Field(default_factory=list)
    thay_the: bool = False
    # The message calls everyone with an explicit @ ("@all", "@mọi người"): admins and the owner are included.
    goi_tat_ca: bool = False
    bo_nguoi: list[str] = Field(default_factory=list)

    @field_validator('kieu', mode='before')
    @classmethod
    def _kind(cls, value):
        return (_clean_text(value) or 'ten').lower()

    @field_validator('ten', 'ben_ngoai', 'bo_nguoi', mode='before')
    @classmethod
    def _names(cls, value):
        return _clean_list(value)

    @field_validator('chuc_vu', mode='before')
    @classmethod
    def _role(cls, value):
        return _clean_text(value)

    @field_validator('thay_the', 'goi_tat_ca', mode='before')
    @classmethod
    def _replace(cls, value):
        return bool(value)


class NewItem(WorkItem):
    """A new item in the model's answer: an item plus how it was given (not stored)."""

    giao_cho: Optional[Assignment] = Field(default=None, exclude=True)
    # The model's own reading of how this work relates to an item it was shown (open or closed): the same work
    # ("cung_viec"), the closed one done again ("lap_lai", a recurring meeting, a second interview), or the closed one
    # opened again because it is not finished ("mo_lai"). None: new work. Matching by name alone cannot tell these
    # apart, nor see that "PV khách CG10173" is "Phỏng vấn khách hàng CG10173".
    viec_cu: Optional[str] = Field(default=None, exclude=True)
    quan_he: Optional[Literal['cung_viec', 'lap_lai', 'mo_lai']] = Field(default=None, exclude=True)
    ket_qua: Optional[str] = Field(default=None, exclude=True)
    tiep_theo: Optional[str] = Field(default=None, exclude=True)
    dau_ra: Optional[str] = Field(default=None, exclude=True)
    phoi_hop: list[str] = Field(default_factory=list, exclude=True)
    # A later message of the same answer asks to cancel this new work, on these grounds (None: no such request).
    de_nghi_huy: Optional[str] = Field(default=None, exclude=True)
    event_key: Optional[str] = Field(default=None, exclude=True)
    event_target: Optional[str] = Field(default=None, exclude=True)
    unit_refs: list[str] = Field(default_factory=list, exclude=True)
    partial_self: bool = Field(default=False, exclude=True)
    bao_cao_boi: Optional[str] = Field(default=None, exclude=True)
    go_vuong_mac: bool = Field(default=False, exclude=True)
    owner_remove: list[str] = Field(default_factory=list, exclude=True)

    @field_validator('ket_qua', 'tiep_theo', 'dau_ra', mode='before')
    @classmethod
    def _report(cls, value):
        return (_clean_text(value) or '')[:300] or None

    @field_validator('phoi_hop', mode='before')
    @classmethod
    def _helpers(cls, value):
        return _clean_list(value)[:8]

    @field_validator('han', mode='before')
    @classmethod
    def _due(cls, value):
        # Kept as written; apply_delta reads it with the day the message was sent (due_date).
        return _clean_text(value)

    # Only what the message says: None when it gives no status (or the check did not confirm it). A new item without
    # one starts as not started, and an item it is matched to keeps its own (apply_delta); a request read as "đang
    # làm" because that used to be the default (hcm-bd4-prj-nonbca-26 M7 "Đề nghị… bổ sung ngày kí dự kiến").
    trang_thai: Optional[str] = None

    @field_validator('trang_thai', mode='before')
    @classmethod
    def _status(cls, value):
        return WorkItem._status(value) if _clean_text(value) else None

    @field_validator('viec_cu', mode='before')
    @classmethod
    def _old(cls, value):
        return (_clean_text(value) or '').lstrip('#') or None

    @field_validator('quan_he', mode='before')
    @classmethod
    def _relation(cls, value):
        text = (_clean_text(value) or '').lower()
        return text if text in ('cung_viec', 'lap_lai', 'mo_lai') else None


class RoleUpdate(BaseModel):
    """A role or team the messages assign people to ("AM: @Tuấn Anh, @Nghĩa"), kept in the channel's role table."""

    ten: str = ''
    nguoi: list[str] = Field(default_factory=list)
    thay_the: bool = False
    nguon: list[str] = Field(default_factory=list)

    @field_validator('ten', mode='before')
    @classmethod
    def _name(cls, value):
        return _clean_text(value) or ''

    @field_validator('nguoi', 'nguon', mode='before')
    @classmethod
    def _list(cls, value):
        return _clean_list(value)


class ItemChange(BaseModel):
    """Changes to an existing item, by id. Omitted fields stay unchanged."""

    id: str
    ten: Optional[str] = None
    phu_trach: Optional[list[str]] = None
    trang_thai: Optional[str] = None
    tien_do: Optional[int] = None
    han: Optional[str] = None
    vuong_mac: Optional[str] = None
    # The message says the blocker is gone (approved, answered, no longer waiting): the item's blocker is cleared.
    go_vuong_mac: bool = False
    nguon: list[str] = Field(default_factory=list)
    giao_cho: Optional[Assignment] = None
    # For a closed item the model was shown: the same work again ("cung_viec"), done again ("lap_lai"), not finished
    # after all ("mo_lai"). The service turns such a change into the matching new item.
    quan_he: Optional[str] = None
    han_gio: Optional[str] = None
    ket_qua: Optional[str] = None
    tiep_theo: Optional[str] = None
    dau_ra: Optional[str] = None
    phoi_hop: list[str] = Field(default_factory=list)
    ly_do_huy: Optional[str] = None
    ngay_bat_dau: Optional[str] = None
    moc_ban_giao: list[dict] = Field(default_factory=list)
    partial_self: bool = False
    bao_cao_boi: Optional[str] = None
    unit_refs: list[str] = Field(default_factory=list)
    han_dieu_kien: Optional[str] = None
    tien_do_pham_vi: Optional[str] = None
    tien_do_do_chinh_xac: Optional[str] = None
    owner_remove: list[str] = Field(default_factory=list)

    @field_validator('han_gio', mode='before')
    @classmethod
    def _due_time(cls, value):
        return clean_time(value)

    @field_validator('ket_qua', 'tiep_theo', 'dau_ra', 'ly_do_huy', mode='before')
    @classmethod
    def _report(cls, value):
        return (_clean_text(value) or '')[:300] or None

    @field_validator('phoi_hop', mode='before')
    @classmethod
    def _helpers(cls, value):
        return _clean_list(value)[:8]

    @field_validator('id', mode='before')
    @classmethod
    def _id(cls, value):
        return (_clean_text(value) or '').lstrip('#')

    @field_validator('ten', 'vuong_mac', 'trang_thai', 'han', mode='before')
    @classmethod
    def _text(cls, value):
        return _clean_text(value)

    @field_validator('tien_do', mode='before')
    @classmethod
    def _progress(cls, value):
        return WorkItem._progress(value)

    @field_validator('phu_trach', mode='before')
    @classmethod
    def _owners(cls, value):
        return None if value is None else _clean_list(value)

    @field_validator('nguon', mode='before')
    @classmethod
    def _sources(cls, value):
        return _clean_list(value)


class ItemWithdraw(BaseModel):
    """An item an edited message no longer states (`nguon`: that message's ref). Code checks the message was edited
    and is a source of the item before removing anything (service._withdraw)."""

    id: str
    nguon: list[str] = Field(default_factory=list)

    @field_validator('id', mode='before')
    @classmethod
    def _item(cls, value):
        return (_clean_text(value) or '').lstrip('#')

    @field_validator('nguon', mode='before')
    @classmethod
    def _refs(cls, value):
        return [value] if isinstance(value, str) else _clean_list(value)


class ItemMerge(BaseModel):
    """Duplicate items `tu` folded into item `vao`."""

    vao: str
    tu: list[str] = Field(default_factory=list)

    @field_validator('vao', mode='before')
    @classmethod
    def _into(cls, value):
        return (_clean_text(value) or '').lstrip('#')

    @field_validator('tu', mode='before')
    @classmethod
    def _from(cls, value):
        return [v.lstrip('#') for v in _clean_list(value)]


_OWNER_TYPES = {'none': 'khong_ro', 'named': 'ten', 'role': 'chuc_vu', 'everyone': 'ca_nhom', 'self': 'tu_nhan'}
_RELATIONS = {'same': 'cung_viec', 'repeat': 'lap_lai', 'reopen': 'mo_lai'}
_ANSWER_KEYS = ('tasks', 'merge', 'withdraw', 'decisions', 'risks', 'next_steps', 'roles', 'ignore_files', 'no_task', 'unclear', 'summary',
                'overview', 'unit_no_task')


def _present(entry: dict) -> dict:
    return {k: v for k, v in entry.items() if v is not None}


def _owner(value) -> Optional[dict]:
    if not isinstance(value, dict):
        return None
    kind = str(value.get('type') or '').strip().lower()
    return _present({
        'kieu': _OWNER_TYPES.get(kind, kind or 'khong_ro'), 'ten': value.get('names'), 'chuc_vu': value.get('role'),
        'ben_ngoai': value.get('outside'), 'thay_the': value.get('replace'), 'bo_nguoi': value.get('remove'),
    })


def _fold_into(new: dict, change: dict) -> None:
    """A later change of a new task of the same answer, applied to it: its values win, sources and helpers add up."""
    for key, value in change.items():
        if key == 'go_vuong_mac':
            new.pop('vuong_mac', None)
        elif key in ('nguon', 'phoi_hop'):
            listed = value if isinstance(value, list) else [value]
            new[key] = list(dict.fromkeys([*(new.get(key) or []), *listed]))
        elif key == 'giao_cho' and isinstance(value, dict) and isinstance(new.get(key), dict):
            before = new[key]
            if value.get('kieu') == before.get('kieu') == 'ten' and not value.get('thay_the'):
                new[key] = {**before, 'ten': list(dict.fromkeys([*(before.get('ten') or []), *(value.get('ten') or [])]))}
            elif value.get('kieu') != 'khong_ro':
                new[key] = value
        else:
            new[key] = value


def from_answer(data, *, atomic: bool = False):
    """The answer in the English shape the prompt asks for (ANSWER_SHAPE), as the internal delta. One list of tasks:
    with an id it changes that item, without one it is new. Fields the model left out stay out (unchanged)."""
    if not isinstance(data, dict) or not any(key in data for key in _ANSWER_KEYS):
        return data
    # from_answer is called explicitly in the atomic parser and again by the Pydantic validator.
    # Never interpret the already-normalized internal shape as another English response.
    if any(key in data for key in ('hang_muc_moi', 'cap_nhat', 'khong_viec', 'chua_ro', 'tom_tat_lo')):
        return data
    new, changes = [], []
    by_key: dict[str, dict] = {}  # new tasks of this answer by the key the model gave them ("n1")
    for task in data.get('tasks') or []:
        if not isinstance(task, dict):
            continue
        entry = _present({
            'ten': task.get('title'), 'han': task.get('due'), 'trang_thai': task.get('status'),
            'tien_do': task.get('progress'), 'vuong_mac': task.get('blocker'), 'nguon': task.get('source'),
            'giao_cho': _owner(task.get('owner')), 'han_gio': task.get('due_time'), 'ket_qua': task.get('result'),
            'tiep_theo': task.get('next'), 'dau_ra': task.get('output'), 'phoi_hop': task.get('helpers'),
            'ngay_bat_dau': task.get('start'), 'moc_ban_giao': task.get('milestones'),
            'unit_refs': task.get('units'), 'han_dieu_kien': task.get('due_condition'),
            'tien_do_pham_vi': task.get('progress_scope'), 'tien_do_do_chinh_xac': task.get('progress_precision'),
        })
        if task.get('blocker_cleared') in (True, 'true', 'True') and not entry.get('vuong_mac'):
            entry['go_vuong_mac'] = True
        task_id = str(task.get('id') or '').strip().lstrip('#')
        if task_id[:1] == 'n' and task_id[1:].isdigit() and task_id not in by_key and task.get('title'):
            # A key-shaped reference ("n1", the form the prompt gives keys) to new work of this answer that was given no
            # "key" (test-k9-meo: "id": "n1" with the very title
            # of a new task above): the key is that task when the title is the same, word for word; later changes
            # with that id then go into it too, as with a key.
            same = [e for e in new if not e.get('event_target') and normalize_key(e.get('ten') or '') == normalize_key(str(task.get('title') or ''))]
            if len(same) == 1:
                by_key[task_id] = same[0]
        if task_id and task_id in by_key:
            # A later message of the batch changes work a message before it gave (both in this answer): the change
            # goes into that new task, later values over earlier ones, every source kept.
            if str(entry.get('trang_thai') or '').strip().lower() in CANCELLED:
                # Work given and asked to be cancelled within the same answer (test-k9-meo M6, then M11 "Trạng thái:
                # Hủy"): a cancel request, as for an item already in the progress (apply_delta -> delta.huy), not a
                # status ("cancelled" is not one and was read as open). The new work keeps its own status.
                entry.pop('trang_thai')
                entry['de_nghi_huy'] = str(task.get('cancel_reason') or '').strip()
            if atomic:
                anchor = by_key[task_id]
                entry['ten'] = entry.get('ten') or anchor.get('ten')
                entry['event_target'] = anchor['event_key']
                entry['event_key'] = f'e{len(new)}'
                new.append(entry)
            else:
                _fold_into(by_key[task_id], entry)
            continue
        if task_id:
            changes.append({**entry, 'id': task_id, 'quan_he': _RELATIONS.get(str(task.get('relation') or '').lower()),
                            **_present({'ly_do_huy': task.get('cancel_reason')})})
        elif str(task.get('status') or '').strip().lower() != 'cancelled':  # a new task cancelled at once: nothing to track
            entry.pop('go_vuong_mac', None)  # new work: a blocker cleared in the same answer is simply not written
            if atomic:
                entry['event_key'] = f'e{len(new)}'
            new.append(entry)
            key = str(task.get('key') or '').strip().lstrip('#')
            if key:
                by_key[key] = entry

    def listed(key: str, build) -> list:
        return [build(e) for e in data.get(key) or [] if isinstance(e, dict)]

    return _present({
        'hang_muc_moi': new,
        'cap_nhat': changes,
        'gop': listed('merge', lambda m: {'vao': m.get('keep'), 'tu': m.get('drop') or []}),
        'rut': listed('withdraw', lambda w: {'id': w.get('id'), 'nguon': w.get('source') or []}),
        'quyet_dinh_moi': listed('decisions', lambda d: _present({'noi_dung': d.get('text'), 'ngay': d.get('date'), 'nguon': d.get('source')})),
        'rui_ro': listed('risks', lambda r: _present({'noi_dung': r.get('text'), 'muc_do': r.get('level'), 'nguon': r.get('source')}))
        if 'risks' in data else None,
        'viec_tiep_theo': listed('next_steps', lambda s: _present({
            'noi_dung': s.get('text'), 'phu_trach': s.get('owners'), 'han': s.get('due'), 'nguon': s.get('source')}))
        if 'next_steps' in data else None,
        'vai_tro_moi': listed('roles', lambda r: _present({
            'ten': r.get('role'), 'nguoi': r.get('people'), 'thay_the': r.get('replace'), 'nguon': r.get('source')})),
        'bo_tep': [str(f.get('file') or '') if isinstance(f, dict) else str(f) for f in data.get('ignore_files') or []],
        'bo_tep_trich': [str(f.get('quote') or '') if isinstance(f, dict) else '' for f in data.get('ignore_files') or []],
        'khong_viec': {str(k).strip(): str(v or '') for k, v in data['no_task'].items()}
        if isinstance(data.get('no_task'), dict) else None,
        'chua_ro': {str(k).strip(): {'ly_do': str((v or {}).get('why') or '') if isinstance(v, dict) else str(v or ''),
                                     'ids': [str(i) for i in ((v or {}).get('tasks') or [])] if isinstance(v, dict) else []}
                    for k, v in data['unclear'].items()}
        if isinstance(data.get('unclear'), dict) else None,
        'unit_no_task': data.get('unit_no_task') if isinstance(data.get('unit_no_task'), dict) else {},
        'tom_tat_lo': data.get('summary') or '',
        'tong_quan': data.get('overview'),
    })


# The answer the update model writes: English keys it reads without guessing, a note next to every field, one list of
# tasks (an id changes that item, none makes a new one). Values are written in Vietnamese. Read by from_answer.
ANSWER_SHAPE = """{"tasks": [{"id": "id of a listed task (open or closed), or the key of a new task written above in this answer; omit for a new task",
  "key": "n1, n2… only on a new task that a later message of this batch changes (that later task uses this as its id)",
  "relation": "only with the id of a closed task: same|repeat|reopen",
  "title": "tên việc (new task; for a listed task only to rename it)",
  "due": "YYYY-MM-DD, only when the message states a deadline",
  "due_time": "HH:MM, only when the deadline has a time",
  "due_condition": "verbatim deadline dependent on event or ambiguous time range; omit due when no exact date",
  "start": "YYYY-MM-DD only for an explicit start date",
  "milestones": [{"title": "tên mốc", "date": "YYYY-MM-DD"}],
  "status": "todo|doing|blocked|paused|done|cancelled, only when the message says so",
  "cancel_reason": "căn cứ / lý do hủy, with status cancelled",
  "progress": "number 0-100, only actual progress explicitly stated, including equivalent words",
  "progress_scope": "task|personal|subtask|target, only if progress stated",
  "progress_precision": "exact|approximate",
  "blocker": "vướng mắc, only when stated",
  "blocker_cleared": "true when the message says the task's blocker is resolved / no longer applies (approved, answered); omit otherwise",
  "result": "kết quả đã đạt trong tin, only when stated",
  "output": "kết quả đầu ra / sản phẩm bàn giao, only when stated",
  "next": "kế hoạch / bước tiếp theo, only when stated",
  "helpers": ["người / đơn vị phối hợp (not owners), only when stated"],
  "owner": {"type": "none|named|role|everyone|self", "names": ["tên như trong tin"], "role": "AM", "replace": true, "remove": ["tên người được nói rõ không còn phụ trách"]},
  "source": ["m1"]}],
 "merge": [{"keep": "id", "drop": ["id"]}],
 "withdraw": [{"id": "id of a task marked 'từ mX'", "source": "mX, an edited message that no longer states this task"}],
 "decisions": [{"text": "...", "date": "YYYY-MM-DD", "source": ["m1"]}],
 "risks": [{"text": "...", "level": "low|medium|high", "source": ["m1"]}],
 "roles": [{"role": "AM", "people": ["tên"], "replace": true, "source": ["m1"]}],
 "ignore_files": [{"file": "tên tệp", "quote": "câu nguyên văn trong tin nói tệp này không phải đầu việc / không cần theo dõi"}],
 "no_task": {"m2": "vì sao tin này không tạo hay đổi việc nào (chào hỏi, hỏi đáp, đã ghi ở tin khác...)"},
 "unclear": {"m3": {"why": "tin báo thay đổi (tiến độ, trạng thái, hạn…) cho một việc đang có nhưng không rõ là việc nào", "tasks": ["id các việc có thể"]}},
 "summary": "1-3 câu về các tin mới",
 "overview": "1-3 câu, only when the overall situation changed"}"""


class StateDelta(BaseModel):
    """What the LLM returns for one batch: only what changed (internal names; the answer itself uses ANSWER_SHAPE,
    read by from_answer)."""

    @model_validator(mode='before')
    @classmethod
    def _english(cls, value):
        return from_answer(value)

    tong_quan: Optional[str] = None
    hang_muc_moi: list[NewItem] = Field(default_factory=list)
    cap_nhat: list[ItemChange] = Field(default_factory=list)
    gop: list[ItemMerge] = Field(default_factory=list)
    # Items an edited message no longer states (checked and applied by code: service._withdraw).
    rut: list[ItemWithdraw] = Field(default_factory=list)
    quyet_dinh_moi: list[Decision] = Field(default_factory=list)
    # None = unchanged; a list replaces the current one (both stay short).
    rui_ro: Optional[list[Risk]] = None
    viec_tiep_theo: Optional[list[NextStep]] = None
    vai_tro_moi: list[RoleUpdate] = Field(default_factory=list)
    # Names of attached files the channel says are reference material, not tasks: their items are removed by code.
    bo_tep: list[str] = Field(default_factory=list)
    # The sentence of the message that says so, one per file: a file's items are removed only when it is really there.
    bo_tep_trich: list[str] = Field(default_factory=list)
    # Messages the model says create or change no work, with why (service._cover_messages: every message has an
    # outcome, a message with none is asked about again).
    khong_viec: dict[str, str] = Field(default_factory=dict)
    unit_no_task: dict[str, str] = Field(default_factory=dict)
    # Messages that change some listed work without saying which ({ref: {'ly_do', 'ids'}}): they wait for a manager
    # with the possible items (check_delta), instead of being dropped as "no task".
    chua_ro: dict[str, dict] = Field(default_factory=dict)
    # Filled by apply_delta: items a message asked to cancel ({'id', 'ly_do', 'nguon'}); the service moves them to the
    # waiting list for a manager to confirm (deleting them there) or to add back.
    huy: list[dict] = Field(default_factory=list)
    tom_tat_lo: str = ''

    @field_validator('tong_quan', mode='before')
    @classmethod
    def _summary(cls, value):
        return _clean_text(value)

    @field_validator('bo_tep', mode='before')
    @classmethod
    def _files(cls, value):
        return _clean_list(value)

    @field_validator('tom_tat_lo', mode='before')
    @classmethod
    def _batch_summary(cls, value):
        return _clean_text(value) or ''

    @field_validator('hang_muc_moi', 'quyet_dinh_moi', 'rui_ro', 'viec_tiep_theo', mode='before')
    @classmethod
    def _drop_unnamed(cls, value):
        if value is None:
            return None
        if not isinstance(value, list):
            return []
        return [v for v in value if not isinstance(v, dict) or _clean_text(v.get('ten', v.get('noi_dung')))]

    @field_validator('cap_nhat', 'gop', 'rut', mode='before')
    @classmethod
    def _drop_invalid(cls, value):
        if not isinstance(value, list):
            return []
        return [v for v in value if (isinstance(v, (ItemChange, ItemMerge, ItemWithdraw))
                                     or (isinstance(v, dict) and _clean_text(v.get('id', v.get('vao')))))]


# What the update model writes and the order the example in the prompt lists it in (answer_shape, generated from
# update_json_schema). The answer itself is free JSON, read leniently by StateDelta: the server no longer enforces a
# schema, whose fixed field order (skip but never go back) lost deadlines and whole new items. Fields the system
# sets itself (ids, dates, linked accounts) are left out.
ANSWER_FIELDS: dict[str, list[str]] = {
    'StateDelta': ['tong_quan', 'hang_muc_moi', 'cap_nhat', 'vai_tro_moi', 'gop', 'quyet_dinh_moi', 'rui_ro',
                   'viec_tiep_theo', 'bo_tep', 'tom_tat_lo'],
    'NewItem': ['ten', 'viec_cu', 'quan_he', 'han', 'trang_thai', 'tien_do', 'vuong_mac', 'giao_cho', 'nguon'],
    'ItemChange': ['id', 'ten', 'han', 'trang_thai', 'tien_do', 'vuong_mac', 'giao_cho', 'nguon'],
    'Assignment': ['kieu', 'ten', 'chuc_vu', 'ben_ngoai', 'thay_the', 'goi_tat_ca'],
    'RoleUpdate': ['ten', 'nguoi', 'thay_the', 'nguon'],
    'ItemMerge': ['vao', 'tu'],
    'Decision': ['noi_dung', 'ngay', 'nguon'],
    'Risk': ['noi_dung', 'muc_do', 'nguon'],
    'NextStep': ['noi_dung', 'phu_trach', 'han', 'nguon'],
}
# Fixed choices, shown to the model and enforced by the schema.
_ANSWER_CHOICES = {
    'trang_thai': list(STATUSES),
    'kieu': ['ten', 'chuc_vu', 'ca_nhom', 'tu_nhan', 'khong_ro'],
    'quan_he': ['cung_viec', 'lap_lai', 'mo_lai'],
    'muc_do': ['thap', 'trung_binh', 'cao'],
}
# Free values the example shows by what they hold instead of their type.
_ANSWER_NOTES = {
    'han': 'YYYY-MM-DD',
    'ngay': 'YYYY-MM-DD',
    'tien_do': '0-100',
    'id': 'id',
    'viec_cu': 'id',
    'vao': 'id',
    'tu': '"id", …',
    'ben_ngoai': '"tên bên ngoài công ty PHẢI LÀM việc này"',
    'nguon': '"m1", "m2", …',
}


def _ordered(definition: dict, fields: list[str], name: str) -> None:
    properties = definition.get('properties') or {}
    missing = [f for f in fields if f not in properties]
    if missing:
        raise KeyError(f'{name} has no field {missing}: ANSWER_FIELDS and the models disagree')
    ordered = {}
    for field in fields:
        prop = properties[field]
        if field in _ANSWER_CHOICES:
            choice = {'type': 'string', 'enum': list(_ANSWER_CHOICES[field])}
            prop = choice if field in (definition.get('required') or []) else {'anyOf': [choice, {'type': 'null'}]}
        if field in _ANSWER_NOTES:
            prop = {**prop, 'description': _ANSWER_NOTES[field]}
        ordered[field] = prop
    definition['properties'] = ordered
    definition['required'] = [f for f in fields if f in (definition.get('required') or [])]
    definition['additionalProperties'] = False


def update_json_schema(refs: Optional[list[str]] = None, item_ids: Optional[list[str]] = None) -> dict:
    """The answer's JSON schema, its fields and their order from ANSWER_FIELDS (shown to the model as answer_shape). With the batch's message refs (m1,
    m2, ...), every "nguon" can only name one of them and a new item must have one: a source written any other way
    ("[m3]", "tin 3", a message id) made the new item unusable. With the ids of the items shown (open and closed),
    "viec_cu" can only name one of them; without, the relation fields are left out."""
    schema = StateDelta.model_json_schema()
    defs = schema.get('$defs') or {}
    for name, fields in ANSWER_FIELDS.items():
        definition = schema if name == 'StateDelta' else defs.get(name)
        if definition is None:
            raise KeyError(f'{name} is not part of the answer schema')
        if name == 'NewItem' and not item_ids:
            fields = [f for f in fields if f not in ('viec_cu', 'quan_he')]
        _ordered(definition, fields, name)
    for name, definition in defs.items():
        properties = definition.get('properties') or {}
        if refs and 'nguon' in properties:
            properties['nguon'] = {
                'type': 'array', 'items': {'type': 'string', 'enum': list(refs)}, 'description': _ANSWER_NOTES['nguon']
            }
            if name == 'NewItem' and 'nguon' not in definition['required']:
                definition['required'].append('nguon')
        if name == 'NewItem' and item_ids and 'viec_cu' in properties:
            properties['viec_cu'] = {
                'anyOf': [{'type': 'string', 'enum': list(item_ids)}, {'type': 'null'}], 'description': _ANSWER_NOTES['viec_cu']
            }
    return schema


def _shape(node: dict, defs: dict) -> str:
    """One schema node as the compact example the prompt shows: {"field": value}, [item], "a|b" for fixed choices,
    the note for a value with one (dates, progress, sources), else its type. Null is left out: absent fields are."""
    if '$ref' in node:
        node = defs[node['$ref'].split('/')[-1]]
    options = [o for o in node.get('anyOf') or [] if o.get('type') != 'null']
    if options:
        inner = options[0]
        if node.get('description') and not inner.get('description'):
            inner = {**inner, 'description': node['description']}
        return _shape(inner, defs)
    kind = node.get('type')
    if kind == 'object' or 'properties' in node:
        return '{' + ', '.join(f'"{k}": {_shape(v, defs)}' for k, v in (node.get('properties') or {}).items()) + '}'
    note = node.get('description')
    if kind == 'array':
        return f'[{note}]' if note else '[' + _shape(node.get('items') or {}, defs) + ']'
    if 'enum' in node and not note:
        return '"' + '|'.join(str(v) for v in node['enum']) + '"'
    if note:
        return f'"{note}"' if kind == 'string' else note
    return {'string': 'str', 'integer': 'int', 'number': 'số', 'boolean': 'true|false'}.get(kind, 'str')


def answer_shape() -> str:
    """The example answer in the prompt (English keys, a note next to every field)."""
    return ANSWER_SHAPE


def drop_marked_files(state: 'ProjectState', marks: dict, removed_items: Optional[list] = None) -> list[str]:
    """Remove the items that came only from files marked as reference material (marks: {file_id: {'msg': ...}}).
    An item other messages also back keeps them and only loses the marked file: the only message an item may cite
    and still go is the one each of its marked files was attached to. Returns the removed item names."""
    gone = {f'file:{file_id}' for file_id in marks}
    msg_of = {f'file:{file_id}': f'msg:{m["msg"]}' for file_id, m in marks.items() if m.get('msg')}
    removed, kept = [], []
    for item in state.hang_muc:
        files = {s for s in item.nguon if s.startswith('file:')}
        messages = {s for s in item.nguon if s.startswith('msg:')}
        if files and files <= gone and messages <= {msg_of[f] for f in files if f in msg_of}:
            removed.append(item.ten)
            if removed_items is not None:
                removed_items.append(item.model_copy(deep=True))
            continue
        item.nguon = [s for s in item.nguon if s not in gone]
        kept.append(item)
    state.hang_muc = kept
    return removed


def normalize_key(text: str) -> str:
    text = unicodedata.normalize('NFD', text or '').lower().replace('đ', 'd')
    text = ''.join(ch for ch in text if unicodedata.category(ch) != 'Mn')
    return re.sub(r'[^a-z0-9]+', ' ', text).strip()


def new_item_id() -> str:
    return uuid.uuid4().hex[:8]


def ensure_item_ids(state: 'ProjectState') -> bool:
    """Give legacy items (stored before ids existed) an id. Returns True if any was added."""
    changed = False
    for item in state.hang_muc:
        if not item.id:
            item.id = new_item_id()
            changed = True
    return changed


def _map_refs(refs: list[str], ref_map: dict[str, str]) -> list[str]:
    # Refs not in this batch are dropped as hallucinated.
    return [ref_map[ref] for ref in refs if ref in ref_map]


def table_places(item: WorkItem) -> list[str]:
    """The table entries the item was read from, as its source keys say ("table:<sheet>:<row or code>#n"):
    'mục 3 của bảng "Masterplan"' — shown to the model so it can see two items are two entries of one table, or an
    item and a row are the same entry of a newer version."""
    places = []
    for source in item.nguon:
        if not source.startswith('table:'):
            continue
        sheet, _, place = source[len('table:'):].split('#')[0].rpartition(':')
        text = f'mục {place} của bảng "{sheet}"'
        if text not in places:
            places.append(text)
    return places


def _add_sources(existing: list[str], new: list[str]) -> list[str]:
    return list(dict.fromkeys(existing + new))[-MAX_SOURCES:]


VALUE_FIELDS = ('phu_trach', 'han', 'trang_thai', 'tien_do', 'vuong_mac')


def _has_value(item: WorkItem, field: str) -> bool:
    value = getattr(item, field, None)
    return value not in (None, '', []) and not (field == 'trang_thai' and value == 'chua_bat_dau')


def _mark(item: WorkItem, day: Optional[str], *fields: str) -> None:
    """The day these values of the item hold for (WorkItem.moc); never moved back to an earlier day."""
    if not day:
        return
    for field in fields:
        if not newer_than(item, field, day):
            item.moc[field] = day[:26]


def newer_than(item: WorkItem, field: str, day: Optional[str]) -> bool:
    """The item's value of this field was said on a later day than `day` (a file reporting on an earlier day)."""
    return bool(day) and (item.moc.get(field) or '') > day[:26]


def _set_status(item: WorkItem, status: Optional[str], today: str) -> None:
    if not status:
        return
    new = WorkItem._status(status)
    if new == 'hoan_thanh' and item.trang_thai != 'hoan_thanh':
        item.hoan_thanh_luc = today
    elif new != 'hoan_thanh':
        item.hoan_thanh_luc = None
    item.trang_thai = new


def _merge_entries(new_entries: list, old_entries: list, ref_map: dict[str, str], limit: int) -> list:
    old_sources = {normalize_key(e.noi_dung): e.nguon for e in old_entries}
    return [
        entry.model_copy(
            update={
                'nguon': _add_sources(
                    old_sources.get(normalize_key(entry.noi_dung), []), _map_refs(entry.nguon, ref_map)
                )
            }
        )
        for entry in new_entries[:limit]
    ]


def apply_delta(
    old_state: 'ProjectState',
    delta: StateDelta,
    ref_map: dict[str, str],
    today: str,
    archived_keys: frozenset[str] = frozenset(),
    archived: Optional[dict[str, dict]] = None,
    sent_ns: Optional[int] = None,
    reopened: Optional[set[str]] = None,
    ref_days: Optional[dict[str, str]] = None,
    review: Optional[list[dict]] = None,
    ref_versions: Optional[dict[str, str]] = None,
    journal: Optional[list[dict]] = None,
    unit_keys: Optional[dict[str, str]] = None,
) -> tuple['ProjectState', set[str]]:
    """Fold one batch's changes into the state. Returns (new state, ids merged away).

    Items the delta does not mention are kept unchanged. A "new" item is matched first by the item the model
    related it to (viec_cu / quan_he: the same open item, a closed one done again or reopened), then by name with an
    open item. archived: the closed and cancelled items by id; sent_ns: when the messages were sent, so a message
    from before an item was closed never brings it back; reopened receives the ids taken out of the archive.
    ref_days: the day each ref's message was sent, so an item is dated by the message it comes from (relative dates
    such as "thứ 6 tuần này" read from that day too), not by the latest message of the call; `today` otherwise.
    """
    state = old_state.model_copy(deep=True)
    ensure_item_ids(state)
    by_id = {item.id: item for item in state.hang_muc}
    by_key = {normalize_key(item.ten): item for item in state.hang_muc}

    def day_of(refs: list[str]) -> str:
        days = [ref_days[r] for r in refs if ref_days and r in ref_days]
        return max(days) if days else today

    from open_webui.tracker.reducer import apply_patch, merge_items
    from open_webui.tracker.event_log import event_id

    def version_of(refs: list[str]) -> str:
        versions = [ref_versions[r] for r in refs if ref_versions and r in ref_versions]
        return max(versions) if versions else day_of(refs)

    def record(entry, item, outcome):
        if journal is not None:
            journal.append({
                'event_id': event_id(entry, _map_refs(entry.nguon, ref_map), version_of(entry.nguon)),
                'target': item.id if item else None, 'outcome': outcome,
                'sources': _map_refs(entry.nguon, ref_map),
                'version': version_of(entry.nguon),
                'unit_ids': [(unit_keys or {})[r] for r in entry.unit_refs if r in (unit_keys or {})],
                'proposal': entry.model_dump(mode='json', exclude_defaults=True),
            })

    for change in sorted(delta.cap_nhat, key=lambda c: version_of(c.nguon)):
        item = by_id.get(change.id)
        if not item:
            record(change, None, 'unresolved')
            continue
        day = day_of(change.nguon)
        version = version_of(change.nguon)
        old_key = normalize_key(item.ten)
        from open_webui.tracker.identity import incompatible
        if change.ten and incompatible(change.ten, item.ten):
            if review is not None:
                review.append(PendingItem(id=new_item_id(), ten=f'Mã OPP cần xác minh: {change.ten}'[:200], tin_lien_quan=_map_refs(change.nguon,ref_map), ly_do='Cập nhật có mã OPP mâu thuẫn; không áp dụng').model_dump())
            record(change, None, 'review')
            continue
        if change.ten and not newer_than(item, 'ten', version):
            item.ten = change.ten
            _mark(item, version, 'ten')
            by_key.pop(old_key, None)
            by_key[normalize_key(item.ten)] = item
        if (change.trang_thai or '').lower() in CANCELLED:
            if not newer_than(item, 'trang_thai', version):
                delta.huy.append({'id': item.id, 'ly_do': change.ly_do_huy or '', 'nguon': list(change.nguon)})
        elif change.trang_thai and not newer_than(item, 'trang_thai', version):
            delta.huy[:] = [h for h in delta.huy if h['id'] != item.id]
        apply_patch(item, change, day, version, _map_refs(change.nguon, ref_map), owner_mode='replace')
        record(change, item, 'applied')

    merged_away: set[str] = set()
    for merge in delta.gop:
        target = by_id.get(merge.vao)
        if not target:
            continue
        for source_id in merge.tu:
            source = by_id.get(source_id)
            if not source or source is target:
                continue
            from open_webui.tracker.identity import incompatible
            if incompatible(target.ten, source.ten):
                continue
            merge_items(target, source)
            merged_away.add(source_id)
            by_id.pop(source_id, None)
            key = normalize_key(source.ten)
            if by_key.get(key) is source:
                by_key.pop(key, None)
            by_key[normalize_key(target.ten)] = target

    archive = archived or {}
    archived_by_name = {normalize_key(e.get('ten') or ''): e for e in archive.values()}

    def update(existing: WorkItem, new: 'NewItem', sources: list[str]) -> None:
        replace_owner = bool(new.giao_cho and new.giao_cho.thay_the)
        apply_patch(existing, new, day_of(new.nguon), version_of(new.nguon), sources,
                    owner_mode='replace' if replace_owner else 'add')

    def create(new: 'NewItem', sources: list[str], note: Optional[str] = None) -> WorkItem:
        day = day_of(new.nguon)
        item = WorkItem.model_validate(new.model_dump()).model_copy(
            update={
                'id': new_item_id(),
                'phu_trach_ids': [],
                'han': due_date(new.han, day),
                'trang_thai': new.trang_thai or 'chua_bat_dau',
                'chi_tiet': report_details([*new.chi_tiet, note] if note else list(new.chi_tiet), day, new.ket_qua,
                                           new.tiep_theo, new.phoi_hop, new.dau_ra),
                'nguon': sources[-MAX_SOURCES:],
                'tao_luc': day,
                'cap_nhat_luc': day,
                'hoan_thanh_luc': day if new.trang_thai == 'hoan_thanh' else None,
            }
        )
        _mark(item, version_of(new.nguon), *(f for f in VALUE_FIELDS if _has_value(item, f)))
        apply_patch(item, new, day, version_of(new.nguon), sources, owner_mode='replace')
        state.hang_muc.append(item)
        by_id[item.id] = item
        by_key[normalize_key(item.ten)] = item
        return item

    def closed_note(entry: dict, how: str) -> str:
        when = entry.get('archived_at')
        day = datetime.datetime.fromtimestamp(when / 1e9).strftime('%d/%m/%Y') if when else '?'
        kind = 'hủy' if entry.get('archive_kind') == 'huy' else 'đóng'
        return f'{how} việc đã {kind} ngày {day}: {entry.get("ten")}'

    def after_closing(entry: dict) -> bool:
        # Messages read again (a rebuild, an edited old message) never bring back what was closed after them.
        return sent_ns is None or sent_ns > (entry.get('archived_at') or 0)

    def place(new: 'NewItem') -> Optional[WorkItem]:
        """The item this new work became or went into (None: the closed work itself, nothing changes)."""
        key = normalize_key(new.ten)
        sources = _map_refs(new.nguon, ref_map)
        # 1. The item the model says this work is (it saw the open items and the closed ones close to the messages).
        if new.viec_cu and new.viec_cu in by_id:
            from open_webui.tracker.identity import incompatible
            if incompatible(new.ten, by_id[new.viec_cu].ten):
                if review is not None:
                    review.append(to_review(new, 'Mâu thuẫn mã OPP với việc được liên kết'))
                return None
            update(by_id[new.viec_cu], new, sources)
            return by_id[new.viec_cu]
        if new.viec_cu and new.viec_cu in archive:
            entry = archive[new.viec_cu]
            # Work closed in the channel stays closed: a message after the closing that says it is not finished
            # ("mo_lai") or asks for it again ("lap_lai") makes a new item, noted with the closed one; the closed item
            # keeps its history in the archive. A message from before the closing changes nothing.
            if new.quan_he == 'mo_lai' and after_closing(entry):
                if reopened is not None and new.viec_cu not in by_id:
                    restored = WorkItem.model_validate({**entry, **(entry.get('closed_from') or {})})
                    restored.chi_tiet = list(dict.fromkeys([*restored.chi_tiet, closed_note(entry, 'Mở lại')]))[-MAX_DETAILS:]
                    restored.trang_thai = 'dang_lam'
                    restored.hoan_thanh_luc = None
                    state.hang_muc.append(restored)
                    by_id[restored.id] = restored
                    by_key[normalize_key(restored.ten)] = restored
                    reopened.add(restored.id)
                    update(restored, new, sources)
                    return restored
                return create(new.model_copy(update={'ten': new.ten or entry.get('ten') or ''}), sources,
                              closed_note(entry, 'Mở lại'))
            if new.quan_he == 'lap_lai' and after_closing(entry):
                return create(new, sources, closed_note(entry, 'Lặp lại'))
            return None  # the closed work itself, or a message from before it was closed
        # 2. Same name as an open item.
        if key in by_key:
            matches = [i for i in by_id.values() if normalize_key(i.ten) == key]
            if len(matches) != 1:
                if review is not None:
                    review.append(PendingItem(ten=f'Cập nhật cần xác minh: {new.ten}'[:200], id=new_item_id(),
                                              tin_lien_quan=sources, ly_do='Nhiều việc cùng tên', chua_giao=True).model_dump())
                return None
            existing = matches[0]
            update(existing, new, sources)
            return existing
        # 3. Same name as a closed item the model did not relate it to: new work when asked after the closing,
        #    noted so the managers see it; the closed work itself when read again from before.
        entry = archived_by_name.get(key)
        if entry is not None or key in archived_keys:
            if entry is not None and after_closing(entry) and sent_ns is not None:
                return create(new, sources, closed_note(entry, 'Trùng tên'))
            return None
        return create(new, sources)

    targets: dict[str, WorkItem] = {}
    for new in sorted(delta.hang_muc_moi, key=lambda n: (version_of(n.nguon), bool(n.event_target))):
        if new.event_target:
            item = targets.get(new.event_target)
            if item is None:
                if review is not None:
                    review.append(PendingItem(
                        id=new_item_id(), ten=f'Cập nhật cần xác minh: {new.ten}'[:200],
                        tao_luc=today, cap_nhat_luc=today, chua_giao=True,
                        tin_lien_quan=_map_refs(new.nguon, ref_map),
                        ly_do='Không còn đầu việc gốc đã xác minh',
                        chi_tiet=[new.model_dump_json(exclude_none=True)[:300]],
                    ).model_dump())
                record(new, None, 'review')
                continue
            update(item, new, _map_refs(new.nguon, ref_map))
        else:
            item = place(new)
        record(new, item, 'applied' if item is not None else 'not_materialized')
        if item is not None and new.event_key:
            targets[new.event_key] = item
        if item is not None and new.trang_thai and new.de_nghi_huy is None and not newer_than(item, 'trang_thai', version_of(new.nguon)):
            delta.huy[:] = [h for h in delta.huy if h['id'] != item.id]
        if item is not None and new.de_nghi_huy is not None:
            # Asked to be cancelled by a later message of the batch: waits for a manager like any cancel (service).
            delta.huy.append({'id': item.id, 'ly_do': new.de_nghi_huy, 'nguon': list(new.nguon)})

    state.hang_muc = [item for item in state.hang_muc if item.id not in merged_away]
    if delta.tong_quan:
        state.tong_quan = delta.tong_quan

    decisions = list(state.quyet_dinh)
    seen = {normalize_key(d.noi_dung) for d in decisions}
    for decision in _merge_entries(delta.quyet_dinh_moi, [], ref_map, MAX_DECISIONS):
        if normalize_key(decision.noi_dung) not in seen:
            decisions.append(decision)
            seen.add(normalize_key(decision.noi_dung))
    state.quyet_dinh = decisions[-MAX_DECISIONS:]
    if delta.rui_ro is not None:
        state.rui_ro = _merge_entries(delta.rui_ro, state.rui_ro, ref_map, MAX_LIST_ENTRIES)
    if delta.viec_tiep_theo is not None:
        state.viec_tiep_theo = _merge_entries(delta.viec_tiep_theo, state.viec_tiep_theo, ref_map, MAX_LIST_ENTRIES)
    return state, merged_away


def reconcile(new_state: dict, current_state: Optional[dict], archive: Optional[list], merged_away: set[str]) -> dict:
    """Commit-time guard against concurrent changes (runs under the state row lock).

    The worker computed `new_state` from an older snapshot. Drop items archived meanwhile, and put back any
    open item present now but missing from the result (reopened meanwhile, or dropped by mistake), unless it
    was merged away in this batch.
    """
    archived_ids = {entry.get('id') for entry in archive or [] if entry.get('id')}
    items = [item for item in new_state.get('hang_muc') or [] if item.get('id') not in archived_ids]
    present = {item.get('id') for item in items}
    for item in (current_state or {}).get('hang_muc') or []:
        item_id = item.get('id')
        if item_id and item_id not in present and item_id not in archived_ids and item_id not in merged_away:
            items.append(item)
            present.add(item_id)
    return {**new_state, 'hang_muc': items}


def merge_pending(
    current: Optional[dict], merged: dict, archive: Optional[list], new: list[dict], promoted: Optional[set] = None
) -> list[dict]:
    """The waiting list at commit time: what is stored now (a manager may have confirmed or deleted items while the
    run was going) plus this run's items, without one that is already open, waiting or closed under the same name.
    promoted: entries a message of this run gave an owner or a due date to (now open items). Never cut to a size:
    an entry leaves only when a person adds or deletes it, or it became an open item."""
    open_names = {normalize_key(item.get('ten') or '') for item in merged.get('hang_muc') or []}
    waiting = [
        entry for entry in (current or {}).get('cho_xac_nhan') or []
        if entry.get('id') not in (promoted or set()) and (entry.get('ly_do') or normalize_key(entry.get('ten') or '') not in open_names)
    ]
    def review_key(entry):
        return (normalize_key(entry.get('ten') or ''), tuple(sorted(entry.get('tin_lien_quan') or [])), entry.get('ly_do') or '')
    seen = {review_key(entry) for entry in waiting}
    closed = {normalize_key(entry.get('ten') or '') for entry in archive or []}
    for entry in new:
        name = normalize_key(entry.get('ten') or '')
        # A new item read without a source that is closed work is not asked about again; an item taken out of the
        # progress (it has a reason) always waits, whatever was closed under its name.
        key = review_key(entry)
        if name and key not in seen and (entry.get('ly_do') or (name not in closed and name not in open_names)):
            waiting.append(entry)
            seen.add(key)
    return waiting


def load_state(data: Optional[dict]) -> ProjectState:
    try:
        return ProjectState.model_validate(data or {})
    except Exception:
        return ProjectState()


def _words(text: str) -> set[str]:
    return {w for w in normalize_key(text).split() if len(w) >= 3 or w.isdigit()}


def _prompt_size(item: WorkItem) -> int:
    return len(item.ten) + sum(len(d) for d in item.chi_tiet[:3]) + 60


def items_prompt_chars(items: list) -> int:
    """About how much room the whole list takes in the update prompt."""
    return sum(_prompt_size(item) for item in items)


def item_text(item: WorkItem) -> str:
    """What an item is about, for matching it with new messages: name, details, owners, blocker."""
    return ' '.join([item.ten, *item.chi_tiet[:3], *item.phu_trach, item.vuong_mac or ''])


# Share of the room kept for the most recently changed items, whatever the new messages say: work under way stays in
# view, so a short "xong rồi" in a thread can still close it.
RECENT_SHARE = 0.2


def _items_for_prompt(
    items: list, focus: str, max_chars: Optional[int], scores: Optional[list[float]] = None,
    pinned: Optional[set] = None,
) -> tuple[list, int]:
    """The items to show and how many are left out. When the list does not fit the room, the items the new
    messages are about come first (pinned: the items of an edited message or of the thread a message replies to;
    then scores: how close each item is to the messages in meaning, from the embedding model; without them, the
    words they share), then the most recently changed; the order of the list is kept."""
    if not max_chars:
        return items, 0
    sizes = [_prompt_size(item) for item in items]
    if sum(sizes) <= max_chars:
        return items, 0
    if scores is None or len(scores) != len(items):
        asked = _words(focus)
        scores = [float(len(_words(item_text(item)) & asked)) for item in items]
    if pinned:
        top = max(scores or [0.0]) + 1.0
        scores = [top if item.id in pinned else score for item, score in zip(items, scores)]

    def from_message(index: int) -> bool:
        return not any(n.startswith('table:') for n in items[index].nguon)

    relevant = sorted(
        range(len(items)),
        key=lambda i: (scores[i], from_message(i), items[i].cap_nhat_luc or '', -i),
        reverse=True,
    )
    recent = sorted(range(len(items)), key=lambda i: (items[i].cap_nhat_luc or '', -i), reverse=True)
    chosen, used = set(), 0

    def take(order: list[int], limit: int) -> None:
        nonlocal used
        for index in order:
            if index not in chosen and used + sizes[index] <= limit:
                chosen.add(index)
                used += sizes[index]

    take(relevant, int(max_chars * (1 - RECENT_SHARE)))
    take(recent, max_chars)
    take(relevant, max_chars)  # room the recent items did not use
    return [item for index, item in enumerate(items) if index in chosen], len(items) - len(chosen)


def state_for_prompt(
    state: ProjectState,
    focus: str = '',
    max_chars: Optional[int] = None,
    scores: Optional[list[float]] = None,
    closed: Optional[list[dict]] = None,
    shown_ids: Optional[list[str]] = None,
    marks: Optional[dict[str, str]] = None,
    pinned: Optional[set[str]] = None,
    origins: Optional[dict[str, str]] = None,
) -> str:
    """The previous state as the LLM sees it: one compact line per item with its id, no sources or bookkeeping.
    With max_chars, a long list keeps the items the focus text (the new messages) is about (scores: see
    _items_for_prompt). closed: archived items close to the new messages (chosen by the caller), shown apart so the
    model can tell work done again or reopened from new work. shown_ids receives the ids listed. marks: a note
    after some items ("từ m2": made from that message of the batch), always shown; pinned: other items always shown.
    origins: where an item shown comes from when it is a message of this batch ("từ m2"), not making it shown; the
    other items show the day they were made, so the model can tell work made after a message from work it is about."""
    marks, origins = marks or {}, origins or {}
    lines = [f'tong_quan: {state.tong_quan}'] if state.tong_quan else []
    if state.hang_muc:
        shown, hidden = _items_for_prompt(state.hang_muc, focus, max_chars, scores, set(marks) | set(pinned or ()))
        if shown_ids is not None:
            shown_ids.extend(item.id for item in shown if item.id)
        lines.append('hang_muc (id | ten | phu_trach | trang_thai | tien_do | han | vuong_mac | nguồn):')
        if hidden:
            lines.append(
                f'(chỉ liệt kê {len(shown)}/{len(state.hang_muc)} việc liên quan tới tin mới; {hidden} việc khác vẫn giữ '
                'nguyên, không cần nhắc lại và không tạo lại)'
            )
        for item in shown:
            fields = [
                f'#{item.id}',
                item.ten + (f' ({"; ".join(item.chi_tiet)[:200]})' if item.chi_tiet else ''),
                (f'[{item.nhom}] ' if item.nhom else '') + (', '.join(item.phu_trach) or ('CHƯA GIAO' if item.chua_giao else '-')),
                item.trang_thai,
                f'{item.tien_do}%' if item.tien_do is not None else '-',
                item.han or '-',
                item.vuong_mac or '-',
                origins.get(item.id) or (f'tạo {item.tao_luc}' if item.tao_luc else '-'),
            ]
            lines.append('- ' + ' | '.join(fields) + (f' ← {marks[item.id]}' if item.id in marks else ''))
    if closed:
        lines.append('viec_da_dong (đã đóng hoặc hủy, không còn trong danh sách; id | ten | phu_trach | dong/huy ngày):')
        for entry in closed:
            if shown_ids is not None and entry.get('id'):
                shown_ids.append(entry['id'])
            when = entry.get('archived_at')
            day = datetime.datetime.fromtimestamp(when / 1e9).strftime('%Y-%m-%d') if when else '-'
            lines.append(
                f'- #{entry.get("id")} | {entry.get("ten")} | {", ".join(entry.get("phu_trach") or []) or "-"} | '
                f'{"hủy" if entry.get("archive_kind") == "huy" else "đóng"} {day}'
                + (f' | {origins[entry["id"]]}' if entry.get('id') in origins else '')
            )
    for title, entries, fmt in (
        ('quyet_dinh', state.quyet_dinh, lambda e: e.noi_dung + (f' ({e.ngay})' if e.ngay else '')),
        ('rui_ro', state.rui_ro, lambda e: f'[{e.muc_do}] {e.noi_dung}'),
        (
            'viec_tiep_theo',
            state.viec_tiep_theo,
            lambda e: (
                e.noi_dung
                + (f' (phụ trách: {", ".join(e.phu_trach)})' if e.phu_trach else '')
                + (f' (hạn: {e.han})' if e.han else '')
            ),
        ),
    ):
        if entries:
            lines.append(f'{title}:')
            lines.extend(f'- {fmt(entry)}' for entry in entries)
    return '\n'.join(lines)


def _format_work_item(item: WorkItem) -> str:
    parts = [STATUS_LABELS.get(item.trang_thai, item.trang_thai)]
    if item.tien_do is not None:
        parts.append(f'{item.tien_do}%')
    if item.phu_trach:
        parts.append('phụ trách: ' + ', '.join(item.phu_trach))
    elif item.chua_giao:
        parts.append('chưa giao cho ai')
    if item.han:
        parts.append(f'hạn: {item.han}')
    line = f'- {item.ten} ({"; ".join(parts)})'
    if item.vuong_mac:
        line += f' — vướng mắc: {item.vuong_mac}'
    line += ''.join(f'\n    · {point}' for point in item.chi_tiet)
    return line


def _format_next_step(step: NextStep) -> str:
    line = f'- {step.noi_dung}'
    if step.phu_trach:
        line += f' (phụ trách: {", ".join(step.phu_trach)})'
    if step.han:
        line += f' (hạn: {step.han})'
    return line


def render_state_markdown(state: ProjectState, max_chars: Optional[int] = None) -> str:
    """Compact human/LLM-readable rendering used in answers and tools."""
    lines = [f'Tổng quan: {state.tong_quan}'] if state.tong_quan else []
    sections = (
        ('Hạng mục:', state.hang_muc, _format_work_item),
        ('Quyết định:', state.quyet_dinh, lambda e: f'- {e.noi_dung}' + (f' ({e.ngay})' if e.ngay else '')),
        ('Rủi ro:', state.rui_ro, lambda e: f'- [{RISK_LABELS.get(e.muc_do, e.muc_do)}] {e.noi_dung}'),
        ('Việc tiếp theo:', state.viec_tiep_theo, _format_next_step),
    )
    for title, entries, fmt in sections:
        if entries:
            lines.append(title)
            for entry in entries:
                sources = f' [nguồn: {", ".join(entry.nguon)}]' if entry.nguon else ''
                lines.append(fmt(entry) + sources)

    text = '\n'.join(lines)
    if max_chars and len(text) > max_chars:
        text = text[:max_chars].rsplit('\n', 1)[0] + '\n…(đã rút gọn)'
    return text
