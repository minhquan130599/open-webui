"""The SLA report of a month: per person, per project and per piece of work, with the hours recorded, and its Excel file.

Every figure is counted here from what is stored; no AI takes part. One line is one person's work with a result:

- "Không đạt" and "Miễn trừ": recorded by the daily run (tracker.sla), in the month they were recorded.
- "Đạt": done before the SLA could be missed, in the month it was done. Not stored: read from the work itself.
- "Cần xem lại": done after the last day, though no miss was recorded (the SLA was off, the deadline or the day it was
  done was written later). Shown to be looked at, left out of the pass rate.

Work still open within its 5 working days has no result yet and is not in the report. Work once recorded as missed
stays one missed line for that person, also when its deadline was moved and met afterwards.

Pass rate = met / (met + missed): exempted work is left out.
"""

import asyncio
import calendar
import datetime as dt
import io
from typing import Optional

from sqlalchemy import select

from open_webui.internal.db import get_async_db_context
from open_webui.tracker import sla

DAT, KHONG_DAT, MIEN_TRU, XEM_LAI = 'Đạt', 'Không đạt', 'Miễn trừ', 'Cần xem lại'
XLSX = 'application/vnd.openxmlformats-officedocument.spreadsheetml.sheet'
NO_CHANNEL = '(kênh đã xóa)'


def month_label(month: str) -> str:
    return f'{month[5:]}/{month[:4]}'


def _rate(met: int, missed: int) -> Optional[float]:
    return met / (met + missed) if met + missed else None


async def _met(channels: list, month: str, settings: dict, holidays: list[str], only: Optional[str], managed: set) -> list[dict]:
    """The work done in this month whose SLA was not recorded as missed, one line per person in charge. only: this
    person's lines, but in the channels of `managed`."""
    from open_webui.tracker import channel_config, codes, mywork
    from open_webui.tracker.models import Trackers
    from open_webui.tracker.people import channel_people

    today = mywork.today()
    by_id = {c.id: c for c in channels}
    found: list[tuple] = []
    for state in await Trackers.get_states(list(by_id)) if by_id and settings['start'] else []:
        items, seen = [], set()
        for item in [*((state.state or {}).get('hang_muc') or []), *(state.archive or [])]:
            if (not isinstance(item, dict) or item.get('id') in seen or item.get('trang_thai') != 'hoan_thanh'
                    or item.get('archive_kind') in ('huy', 'xoa')):
                continue
            due, done = sla._date(item.get('han')), sla._date(str(item.get('hoan_thanh_luc') or '')[:10])
            if due and done and done.isoformat()[:7] == month and done.isoformat() <= today and settings['start'] <= item['han']:
                seen.add(item.get('id'))
                items.append((item, due, done))
        if not items:
            continue
        channel = by_id[state.channel_id]
        people = await channel_people(channel)
        aliases = (await channel_config.get(channel.id)).get('bi_danh') or {}
        await codes.ensure(channel.id)
        listed, roots = await codes.register(channel.id)
        code_of = {c['item_id']: c for c in listed if c['item_id']}
        async with get_async_db_context() as db:
            rows = await sla._channel_rows(db, channel.id)
        missed = {(roots.get(r.code_id, r.code_id), r.user_id) for r in rows if r.vi_pham_ngay}
        mails = {(roots.get(r.code_id, r.code_id), r.user_id, r.han): len(r.email or []) for r in rows}
        for item, due, done in items:
            code = code_of.get(item.get('id')) or {}
            for user_id in dict.fromkeys(mywork.owners_of(item, people, aliases)[0]):
                if only and user_id != only and channel.id not in managed or (code.get('id'), user_id) in missed:
                    continue
                last = sla.last_day(due, holidays)
                recorded = last + dt.timedelta(days=1)  # the day a miss would have been recorded
                while not sla.is_working_day(recorded, holidays):
                    recorded += dt.timedelta(days=1)
                late = sla.working_days_after(due, done, holidays)
                note = ('Xong trước hạn' if done < due else 'Đúng hạn' if done == due else
                        f'Trễ {late} ngày làm việc, còn trong thời gian SLA' if late else 'Trễ hạn, xong trong ngày nghỉ')
                if done >= recorded:
                    note = 'Hoàn thành sau hạn chót nhưng chưa được ghi nhận'
                found.append({
                    'user_id': user_id, 'channel_id': channel.id, 'ma': code.get('ma'), 'ten': item.get('ten') or '',
                    'han': item['han'], 'han_cuoi': last.isoformat(), 'hoan_thanh': done.isoformat(),
                    'email': mails.get((code.get('id'), user_id, item['han']), 0),
                    'ket_qua': XEM_LAI if done >= recorded else DAT, 'ngay': done.isoformat(), 'tinh_trang': note,
                    'mien_tru_boi': '', 'ly_do': '',
                })
    return found


def _missed(line: dict) -> dict:
    exempt = line['mien_tru'] or {}
    return {
        'user_id': line['user_id'], 'channel_id': line['channel_id'], 'ma': line['ma'], 'ten': line['ten'], 'han': line['han'],
        'han_cuoi': line['han_cuoi'], 'hoan_thanh': line['hoan_thanh_luc'], 'email': len(line['email']),
        'ket_qua': MIEN_TRU if exempt else KHONG_DAT, 'ngay': line['vi_pham_ngay'],
        'tinh_trang': {'hoan_thanh': 'Hoàn thành muộn', 'da_huy': 'Đã hủy'}.get(line['tinh_trang'], 'Chưa hoàn thành'),
        'mien_tru_boi': exempt.get('ten') or '', 'ly_do': exempt.get('ly_do') or '',
    }


def _counts(lines: list[dict], hours: list[dict]) -> dict:
    of = {r: sum(x['ket_qua'] == r for x in lines) for r in (DAT, KHONG_DAT, MIEN_TRU, XEM_LAI)}
    return {
        'tinh_sla': of[DAT] + of[KHONG_DAT] + of[MIEN_TRU], 'dat': of[DAT], 'khong_dat': of[KHONG_DAT],
        'chua_hoan_thanh': sum(x['ket_qua'] == KHONG_DAT and x['tinh_trang'] == 'Chưa hoàn thành' for x in lines),
        'mien_tru': of[MIEN_TRU], 'xem_lai': of[XEM_LAI], 'ty_le_dat': _rate(of[DAT], of[KHONG_DAT]),
        'phut': sum(h['phut'] for h in hours),
    }


async def figures(user, month: Optional[str] = None, *, channel_ids: Optional[list[str]] = None, own_only: bool = False,
                  pick_people=None) -> dict:
    """The report as this person may see it, as on the SLA tab: every project (admins, who reads all timesheets), the
    channels they manage, else their own work. channel_ids: only these projects. own_only: only their own lines.
    pick_people: async (names {id: name}) -> ids, to keep only some people."""
    from open_webui.models.channels import Channels
    from open_webui.models.users import Users
    from open_webui.tracker import mywork, projects, team, timesheet

    month, today = sla._month(month), mywork.today()
    settings, holidays = await sla.get_settings(), await sla._holidays()
    channels = {c.id: c for c in mywork.project_channels(await Channels.get_channels())}
    sees_all = not own_only and await timesheet.sees_everyone(user)
    managed = set() if own_only else await mywork.managed_ids(user, list(channels.values()))
    readable = {c.id for c in await mywork.readable_channels(user)}
    scope = [c for c in channels.values() if sees_all or c.id in managed or c.id in readable]

    def wanted(channel_id: str) -> bool:
        return channel_ids is None or channel_id in channel_ids

    def seen(user_id: str, channel_id: str) -> bool:
        return wanted(channel_id) and (sees_all or user_id == user.id or channel_id in managed)

    seen_now = await sla.view(user, month)
    lines = [_missed(x) for x in seen_now['khong_dat'] if seen(x['user_id'], x['channel_id'])]
    lines += await _met([c for c in sla.covered(settings, scope) if wanted(c.id)], month, settings, holidays,
                        None if sees_all else user.id, managed)
    last = f'{month}-{calendar.monthrange(int(month[:4]), int(month[5:]))[1]:02d}'
    hours = [h for h in await timesheet.listed(f'{month}-01', last) if seen(h['user_id'], h['channel_id'])]

    ids = list(dict.fromkeys(x['user_id'] for x in [*lines, *hours]))
    names = await team.distinct_names(ids) if ids else {}
    if pick_people:
        kept = await pick_people(names)
        lines, hours = ([x for x in rows if x['user_id'] in kept] for rows in (lines, hours))
    emails = {u.id: u.email for u in await Users.get_users_by_user_ids(ids)} if ids else {}
    used = list(dict.fromkeys(x['channel_id'] for x in [*lines, *hours]))
    codes_of = await projects.codes_of(used)
    owners = {u.id: u.name for u in await Users.get_users_by_user_ids(
        list({channels[c].user_id for c in used if c in channels and channels[c].user_id}))} if used else {}
    for x in lines:
        x.update(nguoi=names.get(x['user_id']) or '(tài khoản đã xóa)', ma_du_an=codes_of.get(x['channel_id']) or '',
                 du_an=channels[x['channel_id']].name if x['channel_id'] in channels else NO_CHANNEL)
    order = {KHONG_DAT: 0, XEM_LAI: 1, MIEN_TRU: 2, DAT: 3}
    lines.sort(key=lambda x: (order[x['ket_qua']], x['nguoi'].lower(), x['han']))

    people = [{'user_id': i, 'nguoi': names.get(i) or '(tài khoản đã xóa)', 'email': emails.get(i) or '',
               **_counts([x for x in lines if x['user_id'] == i], [h for h in hours if h['user_id'] == i])}
              for i in ids if any(x['user_id'] == i for x in [*lines, *hours])]
    people.sort(key=lambda p: (-p['khong_dat'], not p['tinh_sla'], p['nguoi'].lower()))
    by_project = [{'channel_id': c, 'ma_du_an': codes_of.get(c) or '', 'du_an': channels[c].name if c in channels else NO_CHANNEL,
                   'quan_ly': owners.get(channels[c].user_id) or '' if c in channels else '',
                   **_counts([x for x in lines if x['channel_id'] == c], [h for h in hours if h['channel_id'] == c])}
                  for c in used if any(x['channel_id'] == c for x in [*lines, *hours])]
    by_project.sort(key=lambda p: (-p['khong_dat'], not p['tinh_sla'], p['du_an'].lower()))
    spent: dict[tuple, int] = {}
    for h in hours:
        spent[(h['user_id'], h['channel_id'])] = spent.get((h['user_id'], h['channel_id']), 0) + h['phut']
    timesheets = [{'nguoi': names.get(u) or '(tài khoản đã xóa)', 'email': emails.get(u) or '', 'ma_du_an': codes_of.get(c) or '',
                   'du_an': channels[c].name if c in channels else NO_CHANNEL, 'phut': minutes}
                  for (u, c), minutes in spent.items()]
    timesheets.sort(key=lambda t: (t['nguoi'].lower(), -t['phut']))
    return {
        'thang': month, 'den_ngay': min(today, last), 'du_thang': today > last, 'enable': settings['enable'], 'start': settings['start'],
        'pham_vi': ('all' if sees_all else 'managed' if managed else 'own') if channel_ids is None else 'picked',
        'tong': _counts(lines, hours), 'nguoi': people, 'du_an': by_project, 'viec': lines, 'gio': timesheets,
        'dang_nhac': sum(seen(x['user_id'], x['channel_id']) for x in seen_now['dang_nhac']),
        'khong_tinh': 0 if own_only else sum(wanted(x['channel_id']) for x in seen_now['khong_tinh']),
    }


RULES = (
    ('Đạt', 'Hoàn thành chậm nhất trong ngày làm việc thứ 5 sau hạn.'),
    ('Không đạt', 'Hết ngày làm việc thứ 5 sau hạn mà chưa hoàn thành. Hoàn thành sau đó, hoặc dời hạn sau khi đã bị ghi '
                  'nhận, vẫn là Không đạt.'),
    ('Miễn trừ', 'Quản lý kênh hoặc quản trị viên miễn trừ, có lý do. Không tính vào tỷ lệ đạt.'),
    ('Cần xem lại', 'Ngày hoàn thành sau hạn chót nhưng hệ thống chưa ghi nhận Không đạt. Không tính vào tỷ lệ đạt.'),
    ('Tỷ lệ đạt', 'Đạt / (Việc tính SLA − Miễn trừ).'),
    ('Ngày làm việc', 'Không tính thứ 7, Chủ nhật và ngày nghỉ đã khai báo.'),
    ('Việc thuộc tháng nào', 'Tháng có kết quả: việc đạt theo ngày hoàn thành, việc không đạt theo ngày bị ghi nhận. Việc '
                             'còn trong 5 ngày làm việc sau hạn thì chưa có kết quả nên chưa nằm trong báo cáo.'),
    ('Việc nhiều người phụ trách', 'Tính cho từng người, nên tổng có thể lớn hơn số việc thực tế.'),
    ('Không tính SLA', 'Việc không có hạn, việc bị hủy trước khi bị ghi nhận, việc chưa có người phụ trách có tài khoản, '
                       'việc ở kênh không áp dụng SLA, việc có hạn trước ngày bắt đầu áp dụng.'),
    ('Giờ làm', 'Giờ do từng người ghi trong bảng giờ của tháng, ở mọi dự án người xem được phép xem.'),
    ('Nguồn số liệu', 'Hệ thống tự cộng từ dữ liệu đã ghi, không do AI ước tính.'),
)
FILLS = {DAT: 'E7F6EC', KHONG_DAT: 'FDE7E7', MIEN_TRU: 'FFF4D6', XEM_LAI: 'E8EEFC'}


def file_name(data: dict) -> str:
    return f'bao-cao-sla-{data["thang"]}.xlsx'


def scope_text(data: dict) -> str:
    return {'all': 'Toàn bộ dự án', 'managed': 'Các kênh người lập báo cáo quản lý, và việc của chính họ',
            'own': 'Việc của người lập báo cáo'}.get(data['pham_vi'], 'Các dự án được chọn')


async def workbook(data: dict) -> bytes:
    """The Excel file, made off the event loop: a month of the whole company is a second or more of work."""
    return await asyncio.to_thread(to_xlsx, data)


def to_xlsx(data: dict) -> bytes:
    """The workbook. Totals are written as numbers, not formulas: previews and programs that do not calculate read them too."""
    from openpyxl import Workbook
    from openpyxl.cell.cell import ILLEGAL_CHARACTERS_RE
    from openpyxl.styles import Alignment, Border, Font, PatternFill, Side
    from openpyxl.utils import get_column_letter

    side = Side(style='thin', color='D0D5DD')
    border = Border(left=side, right=side, top=side, bottom=side)
    fonts = {bold: Font(name='Arial', size=10, bold=bold) for bold in (True, False)}
    places = {number: Alignment(vertical='center', wrap_text=True, horizontal='center' if number else None) for number in (True, False)}
    fills = {colour: PatternFill('solid', fgColor=colour) for colour in ('1F4E79', 'EAF1F8', *FILLS.values())}
    book = Workbook()
    book.remove(book.active)
    when = f'tháng {month_label(data["thang"])}' + ('' if data['du_thang'] else f' (tính đến {_vn(data["den_ngay"])})')

    def put(sheet, row: int, column: int, value, *, bold=False, fill=None, form=None):
        cell = sheet.cell(row, column)
        if isinstance(value, str):
            cell.value = ILLEGAL_CHARACTERS_RE.sub('', value)[:32_000] or None
            if cell.value:
                cell.data_type = 's'  # a name starting with "=" is text, never a formula
        else:
            cell.value = value
        number = isinstance(value, (int, float, dt.date))
        cell.font, cell.border, cell.alignment = fonts[bold], border, places[number]
        if form or isinstance(value, dt.date):
            cell.number_format = form or 'dd/mm/yyyy'
        if fill:
            cell.fill = fills[fill]

    def table(name: str, title: str, columns: list[tuple], rows: list[list], total: Optional[list] = None, note: str = ''):
        """columns: (heading, width, number format)."""
        sheet = book.create_sheet(name)
        sheet.sheet_view.showGridLines = False
        sheet['A1'], sheet['A2'] = title, note or f'Phạm vi: {scope_text(data)}.'
        sheet['A1'].font, sheet['A2'].font = Font(name='Arial', size=14, bold=True), Font(name='Arial', size=9, italic=True, color='667085')
        for n, (heading, width, _) in enumerate(columns, 1):
            put(sheet, 4, n, heading, bold=True, fill='1F4E79')
            sheet.cell(4, n).font = Font(name='Arial', size=10, bold=True, color='FFFFFF')
            sheet.cell(4, n).alignment = Alignment(horizontal='center', vertical='center', wrap_text=True)
            sheet.column_dimensions[get_column_letter(n)].width = width
        sheet.row_dimensions[4].height = 32
        for r, values in enumerate(rows, 5):
            for n, value in enumerate(values, 1):
                kind = FILLS.get(value) if columns[n - 1][0] == 'Kết quả' else None
                put(sheet, r, n, value, bold=bool(kind), fill=kind, form=columns[n - 1][2])
        if not rows:
            put(sheet, 5, 1, 'Không có dữ liệu')
        elif total:
            for n, value in enumerate(total, 1):
                put(sheet, len(rows) + 5, n, value, bold=True, fill='EAF1F8', form=columns[n - 1][2])
        sheet.freeze_panes = 'A5'
        sheet.auto_filter.ref = f'A4:{get_column_letter(len(columns))}{max(len(rows), 1) + 4}'
        sheet.page_setup.orientation, sheet.page_setup.paperSize = 'landscape', 9
        sheet.page_setup.fitToWidth, sheet.page_setup.fitToHeight = 1, 0
        sheet.sheet_properties.pageSetUpPr.fitToPage = True
        sheet.print_title_rows = '4:4'

    def day(value):
        return sla._date(value) or (value or '')

    def figures_of(p: dict) -> list:
        rate = '–' if p['ty_le_dat'] is None else p['ty_le_dat']
        return [p['tinh_sla'], p['dat'], p['khong_dat'], p['chua_hoan_thanh'], p['mien_tru'], p['xem_lai'], rate, p['phut']]

    counted = [('Việc tính SLA', 11, None), ('Đạt', 9, None), ('Không đạt', 11, None), ('Trong đó chưa hoàn thành', 14, None),
               ('Miễn trừ', 11, None), ('Cần xem lại', 11, None), ('Tỷ lệ đạt', 11, '0.0%'), ('Giờ làm (phút)', 13, '#,##0')]
    none = 'Không có việc tính SLA'
    table('Cần chú ý', f'Việc không đạt, cần xem lại và được miễn trừ, {when}',
          [('Kết quả', 13, None), ('Nhân viên', 24, None), ('Mã việc', 17, None), ('Tên việc', 40, None), ('Dự án', 28, None),
           ('Hạn', 12, None), ('Hạn chót SLA', 12, None), ('Ngày hoàn thành', 13, None), ('Email đã gửi (trên 3)', 12, None),
           ('Tình trạng', 24, None), ('Người miễn trừ', 20, None), ('Lý do miễn trừ', 32, None)],
          [[x['ket_qua'], x['nguoi'], x['ma'] or '', x['ten'], x['du_an'], day(x['han']), day(x['han_cuoi']), day(x['hoan_thanh']) or 'Chưa',
            x['email'], x['tinh_trang'], x['mien_tru_boi'], x['ly_do']] for x in data['viec'] if x['ket_qua'] != DAT])
    table('Theo nhân viên', f'SLA theo nhân viên, {when}',
          [('Nhân viên', 26, None), ('Email', 28, None), *counted, ('Ghi chú', 24, None)],
          [[p['nguoi'], p['email'], *figures_of(p), '' if p['tinh_sla'] else none] for p in data['nguoi']],
          ['Tổng', '', *figures_of(data['tong']), ''])
    table('Theo dự án', f'SLA theo dự án, {when}',
          [('Mã dự án', 15, None), ('Tên dự án', 32, None), ('Chủ kênh', 22, None), *counted, ('Ghi chú', 24, None)],
          [[p['ma_du_an'], p['du_an'], p['quan_ly'], *figures_of(p), '' if p['tinh_sla'] else none] for p in data['du_an']],
          ['Tổng', '', '', *figures_of(data['tong']), ''])
    table('Chi tiết', f'Chi tiết từng việc có kết quả SLA, {when}',
          [('Nhân viên', 24, None), ('Mã dự án', 14, None), ('Tên dự án', 28, None), ('Mã việc', 17, None), ('Tên việc', 40, None),
           ('Hạn', 12, None), ('Hạn chót SLA', 12, None), ('Ngày hoàn thành', 13, None), ('Email đã gửi (trên 3)', 12, None),
           ('Kết quả', 13, None), ('Ngày có kết quả', 13, None), ('Tình trạng', 30, None), ('Người miễn trừ', 20, None),
           ('Lý do miễn trừ', 32, None)],
          [[x['nguoi'], x['ma_du_an'], x['du_an'], x['ma'] or '', x['ten'], day(x['han']), day(x['han_cuoi']), day(x['hoan_thanh']) or 'Chưa',
            x['email'], x['ket_qua'], day(x['ngay']), x['tinh_trang'], x['mien_tru_boi'], x['ly_do']]
           for x in sorted(data['viec'], key=lambda x: (x['nguoi'].lower(), x['du_an'].lower(), x['han']))])
    table('Bảng giờ', f'Giờ làm theo nhân viên và dự án, {when}',
          [('Nhân viên', 26, None), ('Email', 28, None), ('Mã dự án', 14, None), ('Tên dự án', 32, None), ('Số phút', 12, '#,##0'),
           ('Số giờ', 12, '#,##0.0')],
          [[t['nguoi'], t['email'], t['ma_du_an'], t['du_an'], t['phut'], t['phut'] / 60] for t in data['gio']],
          ['Tổng', '', '', '', data['tong']['phut'], data['tong']['phut'] / 60])
    started = f'SLA tính việc có hạn từ {_vn(data["start"])}.' if data['start'] else 'SLA chưa được bật.'
    table('Cách tính', 'Cách tính số liệu trong file', [('Nội dung', 28, None), ('Quy tắc', 100, None)], [list(r) for r in RULES], note=started)
    out = io.BytesIO()
    book.save(out)
    return out.getvalue()


def _vn(value: Optional[str]) -> str:
    from open_webui.tracker.mailer import _date_vn

    return _date_vn(value)
