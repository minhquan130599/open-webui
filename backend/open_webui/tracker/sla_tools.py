"""Knight's tools for the SLA report: reading it, its Excel file, and sending it on a day the user asks for."""

import datetime as dt
import logging
from typing import Optional

from fastapi import Request

from open_webui.tracker import sla, sla_report, sla_send
from open_webui.tracker.tools import _accessible_channels, _answer, _people_named, _resolve_project
from open_webui.utils.chat_id import CHANNEL_CHAT_ID_PREFIX

log = logging.getLogger(__name__)
MAX_LINES = 100


async def _asker(user: Optional[dict]):
    from open_webui.models.users import Users

    return await Users.get_user_by_id(user.get('id')) if user else None


async def _project(user, project: Optional[str], chat_id: Optional[str]):
    """([channel id] or None for every project, error)."""
    from open_webui.models.channels import Channels
    from open_webui.tracker import mywork, timesheet

    if not (project or '').strip():
        return None, None
    channels = (mywork.project_channels(await Channels.get_channels()) if await timesheet.sees_everyone(user)
                else await _accessible_channels(user.id, None))
    match, error = await _resolve_project(project, user.id, None, channels=channels)
    return ([match.id] if match else None), error


def _month(value: Optional[str]) -> Optional[str]:
    from open_webui.tracker.report import due_bound

    value = (value or '').strip()
    if not value or value in sla_send.WHICH:
        return value or None
    try:
        return (due_bound(value) or '')[:7] or None
    except ValueError:
        raise sla.SlaError('Tháng không hợp lệ (YYYY-MM)')


async def get_sla_report(
    month: Optional[str] = None,
    project: Optional[str] = None,
    person: Optional[str] = None,
    attach_file: bool = False,
    __request__: Request = None,
    __user__: dict = None,
    __event_emitter__: callable = None,
    __chat_id__: str = None,
    __message_id__: str = None,
) -> str:
    """
    Get the SLA report of a month ("báo cáo SLA", "ai không đạt SLA", "tỷ lệ đạt SLA"): work met, missed and exempted, pass
    rate and hours per person and per project, already counted by the system. The SLA here is the company's own rule
    for overdue work (done within 5 working days after the due date), not a customer contract's. Only this tool has it:
    never work the SLA out from due dates, progress reports or a file of your own; overdue is not the same as SLA missed.
    An admin or a person allowed to read all timesheets gets every project; a manager their channels; others their own work.

    The user wants a file ("xuất Excel", "gửi file"): attach_file=true attaches the system's finished workbook to your
    reply; do not make another one. The user gave a template of their own to fill: attach_file=true, then
    open_in_terminal for the file id returned here and for the template, and copy the values from this workbook's
    sheets into the template with code. A column of the template this data does not have stays empty and is named in your
    answer. Before delivering, check that the totals of the filled file equal the totals returned here; say so when not.

    :param month: YYYY-MM or MM/YYYY; empty for the present month
    :param project: Channel ID, project code or channel name; empty for every project
    :param person: Name or email, to get one person only; empty for everyone
    :param attach_file: true to attach the Excel file to the reply
    :return: JSON with the totals, by_person, by_project and the lines missed, exempted or to be looked at
    """
    try:
        user = await _asker(__user__)
        if user is None:
            return _answer(error='User context not available')
        # An answer in a channel is read by all its members, who only see their own SLA.
        in_channel = str(__chat_id__ or '').startswith(CHANNEL_CHAT_ID_PREFIX)
        channel_ids, error = await _project(user, project, __chat_id__)
        if error:
            return error
        named = (person or '').strip()

        async def pick(names: dict) -> set:
            return await _people_named(named, names)

        data = await sla_report.figures(user, _month(month), channel_ids=channel_ids, own_only=in_channel,
                                        pick_people=pick if named else None)
        shown = [x for x in data['viec'] if x['ket_qua'] != sla_report.DAT]
        notes = ['Dùng đúng các số đã tính sẵn, không tự cộng lại. ty_le_dat là tỷ lệ 0–1; null = không có việc tính SLA, không phải 0%.']
        if not data['enable']:
            notes.append('SLA đang tắt: hệ thống không nhắc và không ghi nhận việc không đạt. Quản trị viên bật ở Cài đặt quản trị → Cài đặt chung.')
        if data['start']:
            notes.append(f'Chỉ tính việc có hạn từ {data["start"]}. Tháng trước ngày đó không có số liệu SLA.')
        if not data['du_thang']:
            notes.append(f'Tháng chưa kết thúc: số liệu tính đến {data["den_ngay"]}.')
        if len(shown) > MAX_LINES:
            notes.append(f'lines chỉ có {MAX_LINES} trong {len(shown)} dòng; các tổng tính đủ, file Excel có đủ mọi dòng.')
        if in_channel:
            notes.append('Mọi thành viên đọc được câu trả lời trong kênh nên ở đây chỉ có SLA của người hỏi. SLA của cả nhóm: hỏi '
                         'trong chat riêng, hoặc xem Công việc của tôi → SLA.')
        elif data['pham_vi'] == 'own':
            notes.append('Người hỏi không quản lý kênh nào nên chỉ xem được SLA của mình.')
        if named and not data['nguoi']:
            notes.append(f'Không có việc có kết quả SLA hay giờ làm nào của "{named}" trong tháng này, trong phạm vi người hỏi được xem.')
        file = None
        if attach_file:
            if __request__ is None:
                return _answer(error='Request context not available')
            from open_webui.models.users import UserModel
            from open_webui.tools.builtin import attach_to_reply

            entry = await attach_to_reply(__request__, UserModel(**__user__), __chat_id__, __message_id__, __event_emitter__,
                                          sla_report.file_name(data), await sla_report.workbook(data), sla_report.XLSX)
            file = {k: entry[k] for k in ('id', 'name', 'size') if k in entry}
            notes.append('File đã gắn vào câu trả lời, không nằm trong terminal; không tạo lại, không dán link.')
        return _answer(
            month=data['thang'], scope=sla_report.scope_text(data), sla_enabled=data['enable'], totals=data['tong'],
            by_person=data['nguoi'][:200], by_project=data['du_an'][:200], lines=shown[:MAX_LINES],
            being_reminded=data['dang_nhac'], not_counted_no_owner=data['khong_tinh'],
            rules={name: text for name, text in sla_report.RULES}, **({'file': file} if file else {}), notes=notes)
    except sla.SlaError as error:
        return _answer(error=str(error))
    except Exception as error:
        log.exception('get_sla_report error')
        return _answer(error=str(error))


async def schedule_sla_report(
    action: str,
    repeat: str = 'once',
    date: Optional[str] = None,
    time: str = '08:30',
    weekday: Optional[int] = None,
    month_day: Optional[int] = None,
    month: str = 'previous',
    to: Optional[list[str]] = None,
    project: Optional[str] = None,
    confirm: bool = False,
    schedule_id: Optional[str] = None,
    __user__: dict = None,
    __chat_id__: str = None,
) -> str:
    """
    Email the SLA report (with its Excel file) by itself on a day the user asks for ("thứ 6 gửi lại báo cáo SLA cho tôi",
    "ngày 3 hằng tháng gửi báo cáo SLA cho chị Hoa"), list what is planned, or cancel it. Only when the user asked for a
    day: never offer to have created one, never create one for "gửi báo cáo cho tôi" now (that is get_sla_report with
    attach_file=true). The figures are counted when it is sent, with the user's own rights.

    To the user alone it is saved at once. To anybody else nothing is saved the first time: show the user the preview
    (recipients, day, month reported, projects) and, once they agree, call again with the same values and confirm=true.
    Never guess an email address: ask for it.

    :param action: create | list | cancel
    :param repeat: once | weekly | monthly; weekly and monthly only when the user asked for it to repeat
    :param date: For once: the day to send, YYYY-MM-DD
    :param time: HH:MM, Vietnam time
    :param weekday: For weekly: 0 Monday … 6 Sunday
    :param month_day: For monthly: 1 to 28, or -1 for the last day of the month
    :param month: The month reported: previous (the one before the day of sending), current, or a fixed YYYY-MM (once only)
    :param to: Email addresses; empty for the user themselves
    :param project: Channel ID, project code or channel name; empty for every project the user may see
    :param confirm: true only after the user agreed to the preview
    :param schedule_id: For cancel: the id from list
    :return: What is planned, the preview to confirm, or what is wrong
    """
    try:
        user = await _asker(__user__)
        if user is None:
            return _answer(error='User context not available')
        if action == 'list':
            return _answer(schedules=[_told(s) for s in await sla_send.listed(user)])
        if action == 'cancel':
            if await sla_send.cancel(user, schedule_id or ''):
                return _answer(status='cancelled')
            return _answer(error='Không có lịch gửi này', schedules=[_told(s) for s in await sla_send.listed(user)])
        if action != 'create':
            return _answer(error='action must be create, list or cancel')
        from open_webui.tracker import mailer

        channel_ids, error = await _project(user, project, __chat_id__)
        if error:
            return error
        config = await sla_send.checked(user, repeat=repeat, at=time, date=date, weekday=weekday, month_day=month_day,
                                        month=_month(month) or 'previous', to=to, channel_ids=channel_ids)
        lacking = mailer.missing(await mailer.settings())
        if lacking:
            return _answer(error='Chưa lưu gì: hệ thống chưa cấu hình hộp thư gửi (' + ', '.join(lacking) + '). Quản trị viên khai báo ở trang giám sát, nhóm Email.')
        planned = {'when': sla_send.describe(config), 'to': config['to'], 'month': config['month'],
                   'project': project or 'mọi dự án người hỏi được xem', 'today': dt.datetime.now(_tz()).strftime('%Y-%m-%d %H:%M')}
        others = [a for a in config['to'] if a != (user.email or '').lower()]
        if others and not confirm:
            return _answer(status='needs_confirmation', message='Chưa lưu gì. Cho người dùng xem lại rồi hỏi đồng ý; đồng ý thì gọi lại với '
                           'cùng giá trị và confirm=true.', preview=planned)
        saved = await sla_send.add(user, config)
        return _answer(status='saved', schedule=_told(saved), **({} if (await sla.get_settings())['enable'] else {
            'note': 'SLA đang tắt nên báo cáo có thể không có số liệu SLA; báo người dùng biết.'}))
    except sla.SlaError as error:
        return _answer(error=f'Chưa lưu gì: {error}')
    except Exception as error:
        log.exception('schedule_sla_report error')
        return _answer(error=str(error))


def _tz():
    from open_webui.tracker.service import TZ

    return TZ


def _told(s: dict) -> dict:
    at = dt.datetime.fromtimestamp(s['lan_toi'] / 1e9, _tz()).strftime('%Y-%m-%d %H:%M') if s['lan_toi'] else None
    return {'id': s['id'], 'when': s['lich'], 'next': at, 'month': s['thang'], 'to': s['den'], 'active': s['dang_bat'], 'last_error': s['loi']}
