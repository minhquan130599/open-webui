"""Tasks of a spreadsheet read from its cells, the model deciding what the columns and rows are.

The model used to write every row again as a task (name, details, owners, deadline, status, progress): thousands of
output tokens per sheet, minutes per file, since the time of a call is its answer. Here the model answers short
questions and code copies the cells:

1. structure: one call per sheet: where the data starts, what each column holds (task name, owner, deadline, status,
   progress, notes...), and, when no overview of the file was asked, whether the sheet is a task list at all.
2. rows: the rows a few dozen at a time; the model lists only the exceptions: rows that give no work (headings,
   totals), the group headings that apply to the rows below, rows giving parts to different people or deadlines (read
   again by the model as before), a short name for rows whose name cell is long, the blockers notes describe, and
   requests no row answers.
3. values: the distinct values of the owner, status, progress and deadline cells, read once each (a status written
   "Done" in 200 rows is asked once): names as the cell writes them, the status, the percent, the date.

Code checks what the model gives against the cells (names and dates written there) like the full reading does, and
makes the tasks in the shape extract_table builds (extract._checked_task). A sheet without a task-name column, or one
the model's answers do not cover, is read the full way.
"""

import collections
import logging
from typing import Awaitable, Callable, Optional

from open_webui.tracker.config import TRACKER_FAST_ROWS_PER_CALL
from open_webui.tracker.schema import clean_code, normalize_key

log = logging.getLogger(__name__)

ROWS_PER_CALL = TRACKER_FAST_ROWS_PER_CALL
BLOCKER_RULE = """- "vuong_mac": dòng có ô nói việc đang bị cản trở (thiếu nguồn lực, chờ bên khác, lỗi chưa có cách xử lý): chép ngắn
  điều cản trở. Việc phải làm trước theo kế hoạch không phải vướng mắc.
"""
OBJECT_CHARS = 80
ROW_CELL_CHARS = 300
HEAD_ROWS = 25
SAMPLE_ROWS = 12
SHAPE_ROWS = 8  # the first rows that identify a sheet's structure across versions (title, headers)
VALUES_MAX = 80  # distinct values of one column asked in one call
LONG_NAME = 120  # a name cell longer than this (or on several lines) gets a short name from the model
STATUSES = ('chua_bat_dau', 'dang_lam', 'bi_chan', 'tam_dung', 'hoan_thanh')

STRUCTURE_PROMPT = """File bảng tính "{name}", sheet "{sheet}".
Các dòng đầu của sheet (số dòng, các ô theo chữ cái cột):
<dau_trang>
{head}
</dau_trang>
Một số dòng phía sau:
<dong>
{rows}
</dong>
{doc_question}- "dong_du_lieu_dau": dòng dữ liệu đầu tiên (dòng sau tiêu đề; các dòng phía trên là tiêu đề và thông tin đầu trang).
- "cot": mỗi cột (theo chữ cái) chứa gì? Chọn một: ten_viec (nội dung việc phải làm hay đang làm, nêu hành động),
  doi_tuong (dự án, khách hàng, gói thầu, đơn vị, tỉnh, sản phẩm mà việc của dòng thuộc về; cột chỉ ghi tên dự án hay
  khách hàng là doi_tuong, không phải ten_viec), vuong_mac (khó khăn, vướng mắc, rủi ro của việc), phu_trach (người hoặc nhóm trong
  công ty được giao làm), phoi_hop (người / đơn vị phối hợp, hỗ trợ), lien_he (người liên hệ, đầu mối phía khách hàng /
  đối tác, thường đi kèm số điện thoại, email, Zalo), duyet (người duyệt, người yêu cầu, người giao), han (hạn phải
  xong), bat_dau (ngày việc bắt đầu), ngay_khac (ngày gửi, ngày cập nhật, ngày làm, ngày sinh), trang_thai (trạng thái), tien_do (phần trăm /
  mức hoàn thành của chính việc), ghi_chu (ghi chú, tình trạng, bước tiếp theo, kết quả, mô tả chi tiết), ma_viec (mã riêng của
  từng việc, mỗi việc một mã; không phải STT, mã dự án, mã khách hàng hay mã cơ hội), ma (mã khác, STT),
  khac (cột khác hoặc không chắc). Bảng có thể không có dòng tiêu đề: xét cả nội dung các ô. Không chắc thì ghi khac.
Trả về đúng một JSON: {{{doc_key}"dong_du_lieu_dau": 2, "cot": {{"A": "ma", "B": "ten_viec"}}, "ly_do": "một câu"}}"""

DOC_QUESTION = """- "doc": sheet có phải DANH SÁCH VIỆC không: mỗi dòng (hoặc nhóm dòng) là một việc, nhiệm vụ, hạng mục, chỉ
  tiêu hay phản hồi cần xử lý mà người ta giao và theo dõi (kế hoạch, tiến độ, phân công, KPI, việc cần làm). Bảng dữ
  liệu (danh sách thiết bị, tài khoản, khách hàng, nhân sự, log, số liệu, bảng giá, tra cứu, tổng hợp, hướng dẫn) thì
  không; nhưng danh sách khách hàng / cơ hội mà mỗi dòng ghi việc sẽ làm với khách hàng đó (bước tiếp theo, hẹn gặp,
  follow, việc cần làm, kế hoạch tiếp cận) là danh sách việc, và sheet mà tên hay tiêu đề nói là danh sách khách hàng /
  công ty cần follow, chăm sóc, phát triển cũng vậy; danh mục dự án / cơ hội mà mỗi dòng có người phụ trách cùng hạn,
  giai đoạn hay trạng thái (việc của dòng là theo dự án đó) cũng là danh sách việc. Khi không chắc thì true.
"""

ROWS_PROMPT = """File bảng tính "{name}", sheet "{sheet}". Hôm nay là {today}.
Vai trò các cột: {roles}
{head}<tai_lieu>
{rows}
</tai_lieu>
Mặc định mỗi dòng trên là MỘT việc. Chỉ liệt kê các ngoại lệ:
- "khong_phai_viec": dòng không giao việc: tiêu đề, tiêu đề phụ, tiêu đề nhóm / mục, dòng tổng, chữ ký / người duyệt,
  ghi chú chung, phản hồi chỉ khen hoặc nhận xét không đòi hỏi gì, dòng không có nội dung việc.
- "nhom": trong các dòng không phải việc, dòng là tiêu đề nhóm / mục (dự án, giai đoạn, khách hàng, hạng mục) mà các
  dòng việc bên dưới thuộc về.
- "tach": dòng giao các phần việc cho NGƯỜI KHÁC NHAU hoặc ghi HẠN KHÁC NHAU (sẽ được đọc lại kỹ, mỗi phần một việc).
- "ten": BẮT BUỘC cho MỌI dòng đánh dấu (*) là việc (ô tên việc dài, ô tên là danh sách nhiều bước / gạch đầu dòng,
  hoặc nhiều dòng cùng một ô tên như tên dự án lặp lại mỗi tuần): tên việc RIÊNG của dòng, lấy việc cụ thể ghi ở các ô
  khác của chính dòng đó (việc của tuần, nội dung, ghi chú) khi ô tên chỉ là tên dự án / khách hàng; ô tên là danh sách
  các bước của cùng một việc ("- Ký hợp đồng với X trước 10/12 - Giao hàng trước 15/12 - Thu tạm ứng") thì tên nêu việc
  chung của các bước ("Ký hợp đồng, giao hàng và thu tạm ứng với X"), không chép gạch đầu dòng hay ngày (các bước vẫn
  được giữ trong chi tiết của việc). Tên ngắn tối đa 15 từ, bắt đầu bằng động từ, có tên ngắn của đối tượng của dòng
  (khách hàng, dự án, tỉnh, sản phẩm) khi dòng ghi đối tượng, viết cùng ngôn ngữ với dòng; không thêm thông tin không
  có trong dòng. Ô trống ở cột mã, người, hạn không phải là việc cần làm: dòng "| Đào tạo người dùng | …" chưa có mã việc vẫn là việc
  "Đào tạo người dùng", không phải "Tạo mã công việc". Dòng không đánh dấu mà ô tên không nêu rõ việc (một ghi chú như
  "- Tuần sau ký HĐ", một bước bắt đầu bằng gạch đầu dòng, chỉ tên dự án / khách hàng) cũng ghi "ten" như vậy; ô tên đã nêu rõ việc thì không ghi.
- "cung_viec": các nhóm dòng ghi CÙNG MỘT việc, mỗi dòng chỉ khác người làm / người phối hợp (bảng ghi mỗi người một
  dòng, cùng tên việc, cùng hạn): [[12, 13, 14]]. Dòng của dự án, khách hàng, địa bàn, tuần, đợt khác nhau là các việc
  khác nhau, không ghép; không chắc thì không ghép.
{blocker_rule}- "de_xuat": dòng có yêu cầu / phản hồi của người khác (khách hàng, người dùng, đơn vị) mà việc của dòng KHÔNG đáp
  ứng: "ten" là việc cần làm (bắt đầu bằng động từ), "yeu_cau" chép đúng câu yêu cầu trong dòng; tối đa 3 mỗi dòng.
Chỉ ghi số dòng, không chép lại nội dung các dòng. Trả về đúng một JSON:
{{"khong_phai_viec": [12, 13], "nhom": [12], "tach": [], "cung_viec": [], "ten": {{"19": "..."}}, "vuong_mac": {{"21": "..."}},
 "de_xuat": [{{"dong": 19, "ten": "...", "yeu_cau": "..."}}]}}"""

VALUES_PROMPT = """File bảng tính "{name}", sheet "{sheet}". Hôm nay là {today}. Các giá trị khác nhau trong các cột
của sheet, đánh số:
{blocks}
Đọc từng giá trị:
- "phu_trach": tên người hoặc team ĐƯỢC GIAO làm, chép đúng như trong ô, bỏ danh xưng và mô tả kèm theo ("anh Việt
  system onsite thực hiện" -> "Việt"; "Long (BE)" -> "Long"); ô nhiều tên ("BA / FE Lead", "Hà, Nam") tách từng tên;
  ô không chỉ ai -> [].
- "trang_thai": chua_bat_dau | dang_lam | bi_chan | tam_dung | hoan_thanh, hoặc null khi ô không nói trạng thái.
- "tien_do": số phần trăm 0-100 của chính việc (ô 0.6 trong cột % là 60), hoặc null.
- "han": ngày dạng YYYY-MM-DD; ô không phải một ngày ("Hàng tháng", "Khi đóng dự án") -> null; ô là một khoảng ngày
  thì lấy ngày cuối. Ngày viết kiểu Việt Nam là ngày/tháng ("06/12" là 6 tháng 12). Excel để định dạng Mỹ có thể đã
  đổi ngày gõ "06/12" thành ô 2026-06-12 (12 tháng 6): đọc theo bối cảnh của sheet (tên sheet, tháng của kế hoạch, hôm
  nay); một kế hoạch tháng 12 ghi 2026-06-12, 2026-10-12, 2026-11-12 là các ngày 06/12, 10/12, 12/11 hay 11/12 hợp lý
  với kế hoạch đó, không phải tháng 6, tháng 10. Giá trị hạn có kèm "ngày khác ghi cùng dòng" (ngày bắt đầu, ngày gửi):
  hạn không trước ngày bắt đầu của chính việc; ô 2026-08-12 trên dòng bắt đầu 04/12/2026 là ngày 08/12/2026. Chỉ đọc
  ngày của ô hạn, không lấy ngày khác thay cho hạn.
- "bat_dau": ngày việc bắt đầu, dạng YYYY-MM-DD, đọc theo cùng cách như "han"; ô là một khoảng ngày thì lấy ngày đầu.
- "tu_ngay": chỉ cho các giá trị của nhóm "han" là một khoảng ngày ("01/12 - 19/12"): ngày đầu của khoảng, với số của giá
  trị đó trong nhóm "han"; không có khoảng nào thì bỏ mục này.
Chỉ trả về các nhóm có ở trên, mỗi giá trị với đúng số của nó trong danh sách. Trả về đúng một JSON:
{{"phu_trach": {{"1": ["..."]}}, "trang_thai": {{"4": "dang_lam"}}, "tien_do": {{"7": 60}}, "han": {{"9": "2026-12-05"}},
 "bat_dau": {{"12": "2026-12-01"}}, "tu_ngay": {{"9": "2026-12-01"}}}}"""


ONE_COLUMN_PROMPT = """File bảng tính "{name}", sheet "{sheet}"; mỗi dòng dữ liệu là một việc. Các cột sau đều được
đọc là cột ghi {what} của việc (tiêu đề cột và vài giá trị):
{columns}
Cột nào ghi {what} của chính việc trên dòng? Chọn đúng một cột; không cột nào ghi điều đó thì để rỗng.
Trả về đúng một JSON: {{"ly_do": "một câu", "cot": "chữ cái của cột hoặc rỗng"}}"""
ONE_COLUMN_ROLES = {  # roles a row has one value of: with several columns, the first filled cell used to win
    'trang_thai': 'trạng thái thực hiện', 'han': 'hạn phải xong', 'bat_dau': 'ngày bắt đầu theo kế hoạch',
    'tien_do': 'mức hoàn thành',
    # The object a row's work is for, added to the task's name: with the opportunity, the customer and the solution all
    # read as objects, every name of bd2's OPP sheet carried all three ("– Mua sắm phần mềm EDR / Khách hàng: … / …").
    'doi_tuong': 'đối tượng chính (khách hàng, dự án, tỉnh, đơn vị) mà việc thuộc về, ghi ngắn gọn nhất',
}
# The columns of a role not chosen: an object column left out still says something about the work (kept as details).
ONE_COLUMN_OTHERS = {'doi_tuong': 'ghi_chu'}
FIT_PROMPT = """File bảng tính "{name}", sheet "{sheet}". Vai trò các cột: {roles}
Mỗi dòng sau giao một việc; dưới dòng là tên việc ghi trong ô và một tên đặt lại:
<tai_lieu>
{rows}
</tai_lieu>
Với TỪNG dòng, tên đặt lại nói:
- "cung_viec": vẫn việc của dòng, chỉ viết lại đủ chữ, viết tắt thành chữ đầy đủ, từ đồng nghĩa hay tiếng Anh sang tiếng Việt, thêm khách
  hàng ("- Tuần sau ký HĐ" -> "Ký hợp đồng với HCTech"; "Fix bug" -> "Sửa lỗi").
- "viec_khac": một việc khác mà dòng không giao, như điền ô còn trống của bảng (mã, người làm, người duyệt, hạn: "Ký hợp đồng" chưa có mã -> "Tạo mã công việc").
Trả về đúng một JSON, mỗi dòng một mục: {{"12": "cung_viec", "15": "viec_khac"}}"""

NAMES_PROMPT = """File bảng tính "{name}", sheet "{sheet}". Vai trò các cột: {roles}
<tai_lieu>
{rows}
</tai_lieu>
Ô tên việc của các dòng trên dài, là danh sách nhiều bước, hoặc lặp lại ở nhiều dòng. Đặt cho MỖI dòng tên việc riêng:
tối đa 15 từ, bắt đầu bằng động từ, nêu việc chung của các bước (không chép gạch đầu dòng hay ngày), lấy việc cụ thể ở
các ô khác của dòng khi ô tên chỉ là tên dự án / khách hàng, có tên ngắn của đối tượng (khách hàng, dự án, tỉnh, sản
phẩm) khi dòng ghi đối tượng, viết cùng ngôn ngữ với dòng; không thêm thông tin không có trong dòng.
Trả về đúng một JSON: {{"ten": {{"<số dòng>": "..."}}}}"""
ONE_COLUMN_SAMPLES = 4
OWNER_COLUMNS_PROMPT = """File bảng tính "{name}", sheet "{sheet}"; mỗi dòng dữ liệu là một việc. Các cột sau đều được
đọc là cột ghi người phụ trách (tiêu đề cột và vài giá trị):
{columns}
Cột nào ghi người hoặc nhóm TRONG CÔNG TY được giao làm việc của dòng (có thể nhiều cột)? Cột ghi đơn vị chủ trì, phối
hợp, chủ đầu tư, khách hàng, đối tác, nhà thầu thì không.
Trả về đúng một JSON: {{"ly_do": "một câu", "cot": ["chữ cái của cột"]}}"""


Ask = Callable[[str, int], Awaitable[dict]]


# What was learnt about a sheet, kept by its structure (a version of a plan keeps the sheet's head and columns): the
# structure of a sheet whose first rows are the same, and, row by row (by the row's cells, wherever the row now is), what
# the model said of it; and what each owner / status / percent / deadline value reads as. A newer version of a plan
# then asks only about the rows and values it adds or changes (bd2-report-proj-26: v1.1, v1.2 and v1.3 of a 14-sheet
# plan sent the same day, each read whole). In this process, and in the database (tracker_item "rows:…"/"shape:…").
_memory: dict[str, dict] = {}
MEMORY_KEPT = 500
MEMORY_ROWS = 5000  # rows remembered per sheet structure, the latest


def _prompts_digest() -> str:
    """What was learnt holds for the questions as they were asked: a change of a prompt (how dates are read: bd3's
    December plan kept "06/12" read as 12 June from a reading made before the fix) makes it be asked again."""
    return _digest(STRUCTURE_PROMPT, DOC_QUESTION, ROWS_PROMPT, FIT_PROMPT, VALUES_PROMPT, ONE_COLUMN_PROMPT, OWNER_COLUMNS_PROMPT,
                   BLOCKER_RULE, NAMES_PROMPT, sorted(ONE_COLUMN_ROLES.items()))


def _digest(*parts) -> str:
    import hashlib

    return hashlib.sha256('\x1e'.join(str(p) for p in parts).encode()).hexdigest()[:40]


_PROMPTS = _prompts_digest()


def _row_key(row: list[str]) -> str:
    return _digest(*(' '.join((v or '').split()) for v in row))


async def _recall(kind: str, key: str) -> dict:
    from open_webui.tracker import extract
    from open_webui.tracker.models import Trackers

    stored_id = f'{kind}:v{extract.EXTRACT_VERSION}:{key}'
    if stored_id in _memory:
        return _memory[stored_id]
    doc: dict = {}
    if extract.STORE_TABLE_ANSWERS:
        try:
            stored = await Trackers.get_cached_item(stored_id)
            doc = stored.data if stored is not None and isinstance(stored.data, dict) else {}
        except Exception as error:
            log.debug('Tracker: %s not read (%s)', stored_id, error)
    _memory[stored_id] = doc
    while len(_memory) > MEMORY_KEPT:
        _memory.pop(next(iter(_memory)))
    return doc


async def _keep(kind: str, key: str, doc: dict) -> None:
    from open_webui.tracker import extract
    from open_webui.tracker.models import Trackers

    stored_id = f'{kind}:v{extract.EXTRACT_VERSION}:{key}'
    _memory[stored_id] = doc
    if extract.STORE_TABLE_ANSWERS:
        try:
            await Trackers.replace_cached_item(stored_id, extract.READ_CHANNEL.get() or '-', 'table_memory', doc)
        except Exception as error:
            log.debug('Tracker: %s not stored (%s)', stored_id, error)


def _render(number: int, row: list[str], limit: int = ROW_CELL_CHARS) -> str:
    from open_webui.file_pipeline.tables import column_letter

    cells = []
    for i, value in enumerate(row):
        text = ' '.join((value or '').split())
        if text:
            cells.append(f'{column_letter(i)}: {text[:limit]}{"…" if len(text) > limit else ""}')
    return f'dòng {number}: ' + ' | '.join(cells)


def _cells(row: list[str], roles: dict, kind: str) -> list[str]:
    from open_webui.file_pipeline.tables import column_letter

    return [(row[i] or '').strip() for i in range(len(row)) if roles.get(column_letter(i)) == kind and (row[i] or '').strip()]


def _numbers(values, low: int, high: int) -> list[int]:
    out = []
    for value in values or []:
        if str(value).strip().isdigit() and low <= int(str(value).strip()) <= high:
            out.append(int(str(value).strip()))
    return out


async def structure(name: str, sheet: str, rows: list[tuple[int, list[str]]], first_data: Optional[int], ask: Ask,
                    need_doc: bool) -> dict:
    """{'doc': bool|None, 'first': int|None, 'roles': {letter: role}, 'why': str} for one sheet."""
    async with _lock('shape', sheet):
        return await _structure(name, sheet, rows, first_data, ask, need_doc)


async def _structure(name: str, sheet: str, rows: list[tuple[int, list[str]]], first_data: Optional[int], ask: Ask,
                     need_doc: bool) -> dict:
    from open_webui.tracker.extract import ROLES

    # A sheet whose first rows are those of a sheet read before (the same plan, a newer version) has its structure.
    shape_key = _digest(_PROMPTS, sheet, first_data, need_doc, *(_render(n, r, 200) for n, r in rows[:SHAPE_ROWS]))
    known = await _recall('shape', shape_key)
    if known.get('roles') is not None:
        return {'doc': known.get('doc'), 'first': known.get('first'), 'roles': dict(known['roles']),
                'why': known.get('why') or ''}
    head = rows[:HEAD_ROWS]
    rest = rows[HEAD_ROWS:]
    step = max(1, len(rest) // SAMPLE_ROWS)
    sample = rest[::step][:SAMPLE_ROWS]
    answer = await ask(STRUCTURE_PROMPT.format(
        name=name, sheet=sheet, head='\n'.join(_render(n, r, 200) for n, r in head)[:9000] or '(không có)',
        rows='\n'.join(_render(n, r, 200) for n, r in sample)[:9000] or '(không có)',
        doc_question=DOC_QUESTION if need_doc else '', doc_key='"doc": true, ' if need_doc else '',
    ), 800)
    roles = {str(k).strip().upper(): str(v).strip().lower() for k, v in (answer.get('cot') or {}).items()
             if str(v).strip().lower() in ROLES}
    first = first_data
    if not first and str(answer.get('dong_du_lieu_dau') or '').strip().isdigit():
        first = int(str(answer['dong_du_lieu_dau']).strip())
    await _one_column_each(name, sheet, rows, first, roles, ask)
    doc = answer.get('doc') if need_doc else None
    shape = {'doc': doc if isinstance(doc, bool) else None, 'first': first, 'roles': roles,
             'why': str(answer.get('ly_do') or '')[:200]}
    if answer.get('cot'):  # an unread answer is asked again next time
        await _keep('shape', shape_key, {**shape, 'roles': dict(roles)})
    return shape


def _column_blocks(rows: list[tuple[int, list[str]]], start: int, letters: list[str]) -> str:
    """Each column: its header (the rows above the data) and its first distinct values."""
    from open_webui.file_pipeline.tables import column_letter

    blocks = []
    for letter in letters:
        header = [' '.join((r[i] or '').split()) for n, r in rows if n < start
                  for i in range(len(r)) if column_letter(i) == letter and (r[i] or '').strip()][-2:]
        values: list[str] = []
        for n, r in rows:
            for i in range(len(r)):
                text = ' '.join((r[i] or '').split())[:80]
                if n >= start and column_letter(i) == letter and text and text not in values:
                    values.append(text)
        blocks.append(f'- cột {letter}: tiêu đề "{" / ".join(header) or "(không có)"}"; giá trị: '
                      + ', '.join(f'"{v}"' for v in values[:ONE_COLUMN_SAMPLES]))
    return '\n'.join(blocks)


async def _one_column_each(name: str, sheet: str, rows: list[tuple[int, list[str]]], first: Optional[int], roles: dict,
                           ask: Ask) -> None:
    """A row has one status, one deadline, one percent. When the structure gives a role to several columns (bd2-sibca:
    "Stage hiện tại" = "Opp", "Trạng thái", "Cảnh báo tiến độ" all trang_thai, and "Opp" read as under way won on
    every row), the model is shown those columns (header and a few values) and says which one holds it; the others
    are left out (khac). An answer naming none of them leaves the roles as they were."""
    start = first or 1
    for kind, what in ONE_COLUMN_ROLES.items():
        letters = sorted((k for k, v in roles.items() if v == kind), key=lambda k: (len(k), k))
        if len(letters) < 2:
            continue
        answer = await ask(ONE_COLUMN_PROMPT.format(name=name, sheet=sheet, what=what,
                                                    columns=_column_blocks(rows, start, letters)), 300)
        chosen = str((answer or {}).get('cot') or '').strip().upper()
        if chosen in letters:
            for letter in letters:
                if letter != chosen:
                    roles[letter] = ONE_COLUMN_OTHERS.get(kind, 'khac')
    # Owners can be in several columns (AM and presale), but a column of the units leading or helping (bd2-sibca J
    # "Đơn vị chủ trì/phối hợp": "Chủ đầu tư; tư vấn thiết kế") made outsiders owners of every row: with several owner
    # columns, the model says which hold the people given the work; the others are read as helpers.
    letters = sorted((k for k, v in roles.items() if v == 'phu_trach'), key=lambda k: (len(k), k))
    if len(letters) >= 2:
        answer = await ask(OWNER_COLUMNS_PROMPT.format(name=name, sheet=sheet, columns=_column_blocks(rows, start, letters)),
                           300)
        given = (answer or {}).get('cot')
        chosen = {str(c).strip().upper() for c in (given if isinstance(given, list) else [given]) if c}
        if chosen & set(letters):
            for letter in letters:
                if letter not in chosen:
                    roles[letter] = 'phoi_hop'


_locks: dict[tuple, 'asyncio.Lock'] = {}


def _lock(*key) -> 'asyncio.Lock':
    """One reading at a time of sheets of the same structure: the files of a batch are read side by side, and v1.2 and
    v1.3 of a plan read at once would both ask about every row; one after the other, the second asks only its changes."""
    import asyncio

    full = (id(asyncio.get_running_loop()), *key)
    if full not in _locks:
        if len(_locks) > MEMORY_KEPT:
            _locks.clear()
        _locks[full] = asyncio.Lock()
    return _locks[full]


JOINED_DETAILS = 12


def _join_rows(tasks: list[dict], joined: dict, body: list, roles: dict, named: dict, report: dict) -> list[dict]:
    """Rows the model said are one work written once per person (org_sys's plan: "Triển khai FW giai đoạn 2 tại 29 xã
    phường" on eight rows, one per engineer, read as eight items of the same name) become one task with all the owners.
    Kept apart unless the rows write the same task name, deadline and object: the model's word joins rows, the cells
    check it."""
    cells = {n: r for n, r in body}

    def same_work(n: int) -> tuple:
        row = cells.get(n) or []
        return (normalize_key(named.get(n) or ''),
                *(tuple(normalize_key(c) for c in _cells(row, roles, kind)) for kind in ('han', 'doi_tuong', 'ma', 'ma_viec')))

    by_row = {t['dong']: t for t in tasks}
    groups: dict[str, list[int]] = {}
    for number in sorted(by_row):
        if number in joined:
            groups.setdefault(joined[number], []).append(number)
    dropped = set()
    for numbers in groups.values():
        if len(numbers) < 2 or not same_work(numbers[0])[0] or len({same_work(n) for n in numbers}) > 1:
            if len(numbers) > 1:
                report['fast_join_rejected'] = report.get('fast_join_rejected', 0) + 1
            continue
        first = by_row[numbers[0]]
        for number in numbers[1:]:
            other = by_row[number]
            first['cac_dong'] = [*first['cac_dong'], number]
            first['phu_trach'] = list(dict.fromkeys([*first['phu_trach'], *other['phu_trach']]))
            first['chi_tiet'] = list(dict.fromkeys([*first['chi_tiet'], *other['chi_tiet']]))[:JOINED_DETAILS]
            for field in ('bat_dau', 'han', 'tien_do', 'vuong_mac', 'ma', 'ma_viec'):
                if first.get(field) in (None, '') and other.get(field) not in (None, ''):
                    first[field] = other[field]
            dropped.add(number)
        report['fast_rows_joined'] = report.get('fast_rows_joined', 0) + len(numbers) - 1
    return [t for t in tasks if t['dong'] not in dropped]


async def read_sheet(
    name: str, sheet: str, rows: list[tuple[int, list[str]]], first: Optional[int], roles: dict, ask: Ask,
    today: str, report: dict,
) -> Optional[dict]:
    """{'tasks', 'gaps', 'not_tasks', 'split'} read from the cells of one sheet, or None when the sheet has no
    task-name column (the full reading is used)."""
    async with _lock('rows', sheet, first, tuple(sorted(roles.items()))):
        return await _read_sheet(name, sheet, rows, first, roles, ask, today, report)


async def _read_sheet(
    name: str, sheet: str, rows: list[tuple[int, list[str]]], first: Optional[int], roles: dict, ask: Ask,
    today: str, report: dict,
) -> Optional[dict]:
    import asyncio

    from open_webui.tracker.extract import QUOTE_CHARS, _checked_date, _title, _written_in, clip, support_of
    if 'ten_viec' not in roles.values():
        return None
    start = first or 1
    head = [(n, r) for n, r in rows if n < start][-HEAD_ROWS:]
    body = [(n, r) for n, r in rows if n >= start]
    if not body:
        return {'tasks': [], 'gaps': [], 'not_tasks': set(), 'split': set()}
    named = {n: ' '.join(' '.join(_cells(r, roles, 'ten_viec')).split()) for n, r in body}
    long_rows = {n for n, r in body if len(named[n]) > LONG_NAME or any('\n' in c for c in _cells(r, roles, 'ten_viec'))}
    # A name cell several rows share (bd2's December plan: one row per project per week, the project in the name column,
    # the week's work in another): each row gets its own name from its own cells, or the weeks of one project show as
    # five items of the same name.
    shared = collections.Counter(normalize_key(named[n]) for n, _ in body if named[n])
    long_rows |= {n for n, _ in body if named[n] and shared[normalize_key(named[n])] > 1}
    roles_line = ', '.join(f'{k}: {v}' for k, v in sorted(roles.items()) if v != 'khac')
    head_text = ('Các dòng đầu của sheet (tiêu đề, thông tin đầu trang) để hiểu cột, KHÔNG lập việc từ chúng:\n'
                 + '\n'.join(_render(n, r, 200) for n, r in head) + '\n') if head else ''
    # Rows read before under the same structure (the same plan, an older version): what the model said of each is
    # known by the row's cells; only the other rows are asked.
    memory_key = _digest(_PROMPTS, sheet, roles_line, head_text)
    memory = await _recall('rows', memory_key)
    learnt = {k: v for k, v in (memory.get('rows') or {}).items()}
    known_values = {k: dict(v) for k, v in (memory.get('values') or {}).items()}
    row_keys = {n: _row_key(r) for n, r in body}
    unknown = [(n, r) for n, r in body if row_keys[n] not in learnt]
    report['fast_rows_known'] = report.get('fast_rows_known', 0) + len(body) - len(unknown)
    chunks = [unknown[i : i + ROWS_PER_CALL] for i in range(0, len(unknown), ROWS_PER_CALL)]

    async def rows_call(chunk):
        lines = [_render(n, r) + (' (*)' if n in long_rows else '') for n, r in chunk]
        # A blocker column is copied by code; the model is asked for blockers written elsewhere only without one.
        rule = '' if 'vuong_mac' in roles.values() else BLOCKER_RULE
        return await ask(ROWS_PROMPT.format(name=name, sheet=sheet, today=today, roles=roles_line, head=head_text,
                                            rows='\n'.join(lines), blocker_rule=rule), 3000)

    offsets: dict = {}  # kind -> the number before its first value in the values call

    async def values_call():
        columns = {kind: [] for kind in ('phu_trach', 'trang_thai', 'tien_do', 'han', 'bat_dau')}
        # The other dates written on the rows of a deadline (start, sent, updated): a deadline Excel turned from the
        # typed "08/12" into 2026-08-12, on a row starting 04/12/2026, was read alone as 12 August (epj: 123 days late).
        beside: dict[tuple[str, str], list[str]] = {}
        for _, r in body:
            dates = {k: [' '.join(c.split())[:40] for c in _cells(r, roles, k)] for k in ('bat_dau', 'ngay_khac', 'han')}
            near = {'han': [*dates['bat_dau'], *dates['ngay_khac']], 'bat_dau': dates['han']}
            for kind in columns:
                for value in _cells(r, roles, kind):
                    value = ' '.join(value.split())[:200]
                    if (value not in columns[kind] and value not in known_values.get(kind, {})
                            and len(columns[kind]) < VALUES_MAX):
                        columns[kind].append(value)
                    if near.get(kind):
                        kept = beside.setdefault((kind, value), [])
                        kept += [o for o in near[kind] if o not in kept and o != value][: max(0, 3 - len(kept))]
        if not any(columns.values()):
            return columns, {}

        def shown(kind: str, value: str) -> str:
            near = beside.get((kind, value))
            return f'{value} (ngày khác ghi cùng dòng: {", ".join(near)})' if near else value

        # One numbering over all the groups: numbered 1… in each group, the model once answered the statuses with the
        # owners' numbers 1-8 for 5 statuses and "5. Chưa thực hiện" became under way (khcv). A group answered with
        # numbers that are not its own is not used (read(): numbers outside the group).
        blocks, number = [], 0
        for kind, values in columns.items():
            if values:
                blocks.append(f'"{kind}":\n' + '\n'.join(f'  {number + i}. {shown(kind, v)}' for i, v in enumerate(values, 1)))
                offsets[kind] = number
                number += len(values)
        answer = await ask(VALUES_PROMPT.format(name=name, sheet=sheet, today=today, blocks='\n'.join(blocks)), 3000)
        return columns, answer

    results = await asyncio.gather(*(rows_call(c) for c in chunks), values_call())
    (columns, values) = results[-1]
    answers = results[:-1]

    def read(kind: str, group: str = '') -> dict:
        # group: the group whose values it is said of, when it is not one of its own (the first day of a deadline's span)
        group = group or kind
        given = values.get(kind) if isinstance(values, dict) else None
        low, count = offsets.get(group, 0), len(columns[group])
        pairs = [(str(key).strip(), value) for key, value in (given.items() if isinstance(given, dict) else [])]
        known = dict(known_values.get(kind) or {})
        if any(not key.isdigit() or not low < int(key) <= low + count for key, value in pairs if value is not None):
            report['fast_values_misnumbered'] = report.get('fast_values_misnumbered', 0) + 1
            return known  # answered with another group's numbers: none of it can be tied to a value
        fresh = {columns[group][int(key) - low - 1]: value for key, value in pairs if key.isdigit() and low < int(key) <= low + count}
        if fresh:
            known_values.setdefault(kind, {}).update(fresh)
        return {**known, **fresh}

    owners_of, status_of, percent_of, due_of = read('phu_trach'), read('trang_thai'), read('tien_do'), read('han')
    start_of, span_of = read('bat_dau'), read('tu_ngay', 'han')
    numbers = {n for n, _ in body}
    not_tasks, groups, split = set(), set(), set()
    titles, blockers, gaps = {}, {}, []
    joined: dict[int, str] = {}  # row -> the key of the first row of the same work written once per person
    # The rows known from before, as the model read them then.
    for number, _ in body:
        seen = learnt.get(row_keys[number])
        if not isinstance(seen, dict):
            continue
        if seen.get('x'):
            not_tasks.add(number)
        if seen.get('g'):
            groups.add(number)
        if seen.get('s'):
            split.add(number)
        if seen.get('t'):
            titles[number] = seen['t']
        if seen.get('b'):
            blockers[number] = seen['b']
        if seen.get('j'):
            joined[number] = seen['j']
        for gap in seen.get('d') or []:
            gaps.append({'sheet': sheet, 'dong': number, 'ten': gap.get('ten', ''), 'yeu_cau': gap.get('yeu_cau', '')})
    first_new_gap = len(gaps)
    answered: set[int] = set()
    doubted: list[tuple] = []
    for chunk, answer in zip(chunks, answers):
        mine = {n for n, _ in chunk}
        if not answer:  # unread part: read the full way
            split |= mine
            report['fast_unread_rows'] = report.get('fast_unread_rows', 0) + len(mine)
            continue
        answered |= mine
        not_tasks |= set(_numbers(answer.get('khong_phai_viec'), 1, 10**7)) & mine
        groups |= set(_numbers(answer.get('nhom'), 1, 10**7)) & mine
        split |= set(_numbers(answer.get('tach'), 1, 10**7)) & mine
        for group in answer.get('cung_viec') or []:
            same = sorted(set(_numbers(group, 1, 10**7)) & mine) if isinstance(group, list) else []
            if len(same) > 1:
                for number in same:
                    joined.setdefault(number, row_keys[same[0]])
        for key, value in (answer.get('ten') or {}).items() if isinstance(answer.get('ten'), dict) else []:
            if str(key).strip().isdigit() and int(key) in mine and str(value).strip():
                titles[int(key)] = _title(' '.join(str(value).split()))
        for number, row in chunk:
            words = normalize_key(titles.get(number) or '').split()
            there = set(normalize_key(' '.join(str(v or '') for v in row)).split())
            if named[number] and sum(w not in there for w in words) * 2 > len(words):
                doubted.append((number, row))
        for key, value in (answer.get('vuong_mac') or {}).items() if isinstance(answer.get('vuong_mac'), dict) else []:
            if str(key).strip().isdigit() and int(key) in mine and str(value).strip():
                blockers[int(key)] = ' '.join(str(value).split())[:300]
        for raw in answer.get('de_xuat') or []:
            if not isinstance(raw, dict) or not str(raw.get('dong') or '').strip().isdigit():
                continue
            number = int(str(raw['dong']).strip())
            request = ' '.join(str(raw.get('yeu_cau') or '').split())
            title = _title(str(raw.get('ten') or '').strip())
            if number in mine and request and title:
                gaps.append({'sheet': sheet, 'dong': number, 'ten': title, 'yeu_cau': request})
    # A name mostly of words its row does not have is asked about: "Ký hợp đồng với HCTech" for "- Tuần sau ký HĐ" is the
    # work, "Tạo mã công việc" for "Nghiệm thu dự án", whose code cell is empty, is not. The cell's own name stands then.
    for i in range(0, len(doubted), ROWS_PER_CALL):
        part = doubted[i : i + ROWS_PER_CALL]
        said = await ask(FIT_PROMPT.format(name=name, sheet=sheet, roles=roles_line, rows='\n'.join(
            f'{_render(n, r)}\n  tên trong ô: "{str(named[n])[:200]}"; tên đặt lại: "{titles[n]}"' for n, r in part)), 1000)
        for number, _ in part:
            if (said or {}).get(str(number)) == 'viec_khac':
                del titles[number]
    # Every row marked for a name of its own gets one: the model sometimes answered "ten": {} for a whole part (bd2's OPP
    # sheet: cells listing a deal's steps "- Ký hợp đồng … - Đốc thúc giao hàng …" became the names as written). The
    # rows still without a name are asked once more, alone; code only checks which rows got one.
    unnamed = [(n, r) for n, r in body if n in answered and n in long_rows and not titles.get(n)
               and n not in not_tasks and n not in split]
    for i in range(0, len(unnamed), ROWS_PER_CALL):
        part = unnamed[i : i + ROWS_PER_CALL]
        again = await ask(NAMES_PROMPT.format(name=name, sheet=sheet, roles=roles_line,
                                              rows='\n'.join(_render(n, r) for n, r in part)), 3000)
        given = (again or {}).get('ten')
        mine = {n for n, _ in part}
        for key, value in (given.items() if isinstance(given, dict) else []):
            if str(key).strip().isdigit() and int(key) in mine and str(value).strip():
                titles[int(key)] = _title(' '.join(str(value).split()))
        report['fast_names_asked_again'] = report.get('fast_names_asked_again', 0) + len(part)
    if answered or any(known_values.get(k) != (memory.get('values') or {}).get(k) for k in known_values):
        # What this reading learnt, for the next version of the sheet (only rows the model answered for).
        new_gaps: dict[int, list] = {}
        for gap in gaps[first_new_gap:]:
            new_gaps.setdefault(gap['dong'], []).append({'ten': gap['ten'], 'yeu_cau': gap['yeu_cau']})
        for number in answered:
            learnt[row_keys[number]] = {k: v for k, v in {
                'x': number in not_tasks, 'g': number in groups, 's': number in split, 't': titles.get(number),
                'b': blockers.get(number), 'd': new_gaps.get(number), 'j': joined.get(number)}.items() if v}
        if len(learnt) > MEMORY_ROWS:
            learnt = dict(list(learnt.items())[-MEMORY_ROWS:])
        await _keep('rows', memory_key, {'rows': learnt, 'values': known_values})
    groups &= not_tasks
    tasks = []
    group_of = None
    for number, row in body:
        if number in groups:
            group_of = named[number] or ' '.join(' '.join(v for v in row if v).split())[:120]
            continue
        if number in not_tasks or number in split or number not in numbers:
            continue
        if not named[number] and not titles.get(number):
            not_tasks.add(number)  # no name in the task column, none given by the model: nothing to follow
            continue
        source = '\n'.join(v for v in row if v)
        folded = f' {normalize_key(source)} '
        # A row the model named although its task cell is empty (bd2-si-ent&sme "Công ty follow": one customer to follow
        # per row, the next-step column empty; the model named them "Follow …" and said each is work).
        name_cell = named[number] or titles[number]
        # A name the model gave: asked for the rows marked (long, listing steps, repeated) and for the others whose
        # name cell does not tell the work ("- Tuần sau ký HĐ").
        title = titles.get(number)
        named_by_model = bool(title)
        if number in long_rows and not title:
            title = _title(name_cell)
        title = title or name_cell
        # The object the row's work is for (project, customer, province) when the task column does not name it: two
        # rows "Theo dõi phương án xử lý" of two provinces are two pieces of work. A name the model gave has the
        # object's short name already (asked so): the object cell goes to the details instead of making it longer.
        objects = [clip(' '.join(c.split()), OBJECT_CHARS) for c in _cells(row, roles, 'doi_tuong')]
        objects = [o for o in dict.fromkeys(objects) if o and normalize_key(o) not in normalize_key(title)]
        details = []
        if objects and named_by_model:
            details.append(f'Đối tượng: {" / ".join(objects)}')
        elif objects:
            title = f'{title} – {" / ".join(objects)}'
        if (named_by_model or number in long_rows) and normalize_key(name_cell) not in normalize_key(title):
            details.append(clip(name_cell, 300))  # the cell as written (long, or the project the row's own name left out)
        details += [clip(' '.join(c.split()), 300) for c in _cells(row, roles, 'ghi_chu')]
        if group_of:
            details.append(f'Thuộc: {clip(group_of, 120)}')
        owners = []
        for cell in _cells(row, roles, 'phu_trach'):
            key = ' '.join(cell.split())[:200]
            names = owners_of.get(key)
            names = [' '.join(str(o).split()) for o in names] if isinstance(names, list) else [key]
            for owner in names:
                if owner and owner not in owners and _written_in(owner, folded):
                    owners.append(owner)
                elif owner and owner not in owners:
                    report['owners_rejected'] = report.get('owners_rejected', 0) + 1
        helpers = [h for c in _cells(row, roles, 'phoi_hop') for h in [' '.join(c.split())] if h]
        if helpers:
            details.append(support_of({'phoi_hop': helpers}))
        due, due_cell = None, None
        for cell in _cells(row, roles, 'han'):
            key = ' '.join(cell.split())[:200]
            due, _ = _checked_date(due_of.get(key) or None, cell, f' {normalize_key(cell)} ')
            if due:
                due_cell = cell
                break
        start = None
        # Its own column, else the first day of a deadline the model read as a span (one day alone is not a span).
        for cell in _cells(row, roles, 'bat_dau'):
            start, _ = _checked_date(start_of.get(' '.join(cell.split())[:200]) or None, cell, f' {normalize_key(cell)} ')
            if start:
                break
        spans = [due_cell] if due_cell and not start and span_of.get(' '.join(due_cell.split())[:200]) else []
        for cell in spans:
            start, _ = _checked_date(span_of[' '.join(cell.split())[:200]], cell, f' {normalize_key(cell)} ')
            start = start if start != due else None
        progress = None
        for cell in _cells(row, roles, 'tien_do'):
            value = percent_of.get(' '.join(cell.split())[:200])
            try:
                value = int(round(float(value))) if value is not None else None
            except (TypeError, ValueError):
                value = None
            if value is not None and 0 <= value <= 100:
                progress = value
                break
        status = None
        for cell in _cells(row, roles, 'trang_thai'):
            value = str(status_of.get(' '.join(cell.split())[:200]) or '').strip()
            if value in STATUSES:
                status = value
                break
        # A status the sheet writes, in a status cell or as a progress number; otherwise "not started" stands in for
        # a new item only, and is never shown or applied as what the file says (khcv BC Ngày has no status column:
        # every row shown "trạng thái: chua_bat_dau", and the Vietbank renewal under way was read as a planned step).
        written = bool(status) or progress is not None
        if not status:
            status = (('hoan_thanh' if progress >= 100 else 'dang_lam' if progress > 0 else 'chua_bat_dau')
                      if progress is not None else 'chua_bat_dau')
        own_codes = _cells(row, roles, 'ma_viec')
        codes = own_codes or _cells(row, roles, 'ma')
        tasks.append({
            'sheet': sheet, 'dong': number, 'cac_dong': [], 'ma': ' '.join(codes[0].split())[:80] if codes else None,
            'ma_viec': clean_code(own_codes[0]) if own_codes else None,
            'ten': title, 'chi_tiet': [d for d in details if d][:8],
            'phu_trach': owners, 'doi_nhom': [], 'chua_khop': [], 'bat_dau': start, 'han': due,
            'trang_thai': status, 'tien_do': progress,
            'trang_thai_tu_tep': written,
            'hoan_thanh_luc': None,
            'vuong_mac': clip(' | '.join(_cells(row, roles, 'vuong_mac')), 300) or blockers.get(number),
            'trich_dan': clip(source.replace('\n', ' | '), QUOTE_CHARS),
            'han_goc': due_cell, 'tien_do_goc': None, 'nhanh': True,
        })
    tasks = _join_rows(tasks, joined, body, roles, named, report)
    report['fast_tasks'] = report.get('fast_tasks', 0) + len(tasks)
    return {'tasks': tasks, 'gaps': gaps, 'not_tasks': {(sheet, n) for n in not_tasks}, 'split': split}
