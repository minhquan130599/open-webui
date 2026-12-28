"""Builtin tools exposing tracker state. Access is limited to channels the user can read.

When the model runs inside a channel (chat id "channel:<id>"), the tools only see that channel: the
answer is visible to every channel member, so it must not reveal other projects of the asking user.
"""

import logging
import time
from typing import Optional

from fastapi import Request

from open_webui.models.channels import Channels
from open_webui.tracker.models import Trackers
from open_webui.tracker.prompts import format_time
from open_webui.tracker.schema import WorkItem, code_key, load_state, normalize_key
from open_webui.tracker.service import TZ, build_channel_context, left_to_ai
from open_webui.utils.chat_id import CHANNEL_CHAT_ID_PREFIX
from open_webui.utils.json_codec import JSONCodec
from open_webui.utils.search_words import matches_all, nothing_found, query_words

log = logging.getLogger(__name__)


def _described(channel, code: Optional[str] = None) -> str:
    """The project's code, and the channel description (customer, place…) when it has one, next to the project name."""
    description = (getattr(channel, 'description', None) or '').strip()
    return (f' | mã dự án: {code}' if code else '') + (f' | mô tả kênh: {description}' if description else '')


def project_matches(words: list[str], channel, state, code: Optional[str] = None) -> tuple[bool, list[str]]:
    """Whether one of the project's texts (name, code, description, overview, a work item) has every query word, and the
    work items that have every word in their name, details or blocker (at most 30). Words must be in the same text,
    so "Cần Thơ" does not match a project with "cần" in one item and "thơ" in another."""
    if not words:
        return False, []
    from open_webui.tracker.report import item_search_text

    items = [item for item in state.hang_muc if item.ten and matches_all(words, item_search_text(item.model_dump()))]
    texts = [channel.name or '', code or '', getattr(channel, 'description', None) or '', state.tong_quan or '']
    return bool(items) or any(matches_all(words, text) for text in texts), items[:30]


async def _accessible_channels(user_id: str, chat_id: Optional[str] = None) -> list:
    if isinstance(chat_id, str) and chat_id.startswith(CHANNEL_CHAT_ID_PREFIX):
        # The channel chat id is only accepted after the chat completion membership/write gate.
        channel = await Channels.get_channel_by_id(chat_id.removeprefix(CHANNEL_CHAT_ID_PREFIX))
        return [channel] if channel else []
    return [c for c in await Channels.get_channels_by_user_id(user_id) if c.type != 'dm']


async def freshness_note(channel_ids: list[str]) -> str:
    """Which files this data does not include yet, and where file contents are read instead."""
    from open_webui.tracker.service import unprocessed_files

    pending = []
    for channel_id in channel_ids:
        pending += await unprocessed_files(channel_id)
    note = (
        'Gợi ý: dữ liệu này là danh sách việc và tiến độ đã tổng hợp từ tin nhắn và file của kênh (mỗi hạng mục có '
        'nguồn). Nội dung chi tiết của một file (điều khoản, đoạn văn, các cột khác của bảng) không có ở đây: đọc '
        'file bằng view_file / query_chat_files, hoặc query_table với bảng tính.'
    )
    if pending:
        note = (
            'CHƯA có trong dữ liệu này (gửi sau lần tổng hợp gần nhất): '
            + '; '.join(pending[:10])
            + '. Câu hỏi liên quan các file này phải đọc file trực tiếp.\n'
            + note
        )
    return note


async def get_project_status(
    project: str,
    due_from: Optional[str] = None,
    due_to: Optional[str] = None,
    query: Optional[str] = None,
    __request__: Request = None,
    __user__: dict = None,
    __chat_id__: str = None,
) -> str:
    """
    Get the current status of a project (one channel = one project): summary, work items with owner,
    progress, due date and blockers, decisions, risks, next steps, plus messages not yet summarized.
    With due_from / due_to, only the work items due in that range are listed (e.g. "việc hạn tháng 12":
    due_from="12/2026", due_to="12/2026"). For a question about one customer, place or product pass query; when
    list_my_projects(query=...) already returned the matching work items with their status, answer from them
    instead of reading whole projects again.

    :param project: Channel ID, project code or channel name of the project
    :param due_from: Optional first due date to include: YYYY-MM-DD, DD/MM/YYYY or MM/YYYY (start of that month)
    :param due_to: Optional last due date to include: YYYY-MM-DD, DD/MM/YYYY or MM/YYYY (end of that month)
    :param query: Optional words to list only the work items about them (customer, place, product, code): an item is
        kept when its name, details or blocker has every word
    :return: The project status as text
    """
    if not __user__:
        return JSONCodec.dumps({'error': 'User context not available'})

    try:
        match, error = await _resolve_project(project, __user__.get('id'), __chat_id__)
        if error:
            return error
        from open_webui.tracker import projects

        code = (await projects.codes_of([match.id])).get(match.id)
        if (due_from or '').strip() or (due_to or '').strip() or (query or '').strip():
            import uuid

            from open_webui.tracker import report as reports

            data = await reports.build_report(
                [match],
                'all',
                False,
                None,
                uuid.uuid4().hex[:10],
                reports.due_bound(due_from),
                reports.due_bound(due_to, end=True),
                (query or '').strip() or None,
            )
            text = '\n\n'.join(part for part, _ in reports.render_parts(data))
            return (
                f'Dự án: {match.name} (id: {match.id}){_described(match, code)} | {data.period_label}\n\n{text}\n\n'
                + await freshness_note([match.id])
            )
        return (
            f'Dự án: {match.name} (id: {match.id}){_described(match, code)}\n\n'
            + await build_channel_context(match.id)
            + '\n\n'
            + await freshness_note([match.id])
        )
    except Exception as e:
        log.exception(f'get_project_status error: {e}')
        return JSONCodec.dumps({'error': str(e)})


async def describe_channels(channels: list, item: str = '') -> list[dict]:
    """What tells channels of the same name apart, for the user to choose: id, description, owner, how many open
    items, and (item given) whether it has an item of that exact name."""
    from open_webui.models.users import Users

    from open_webui.tracker import projects

    owners = {u.id: u.name for u in await Users.get_users_by_user_ids(list({c.user_id for c in channels if c.user_id}))}
    project_codes = await projects.codes_of([c.id for c in channels])
    out = []
    for channel in channels:
        row = await Trackers.get_state(channel.id)
        items = load_state(row.state if row else None).hang_muc
        entry = {'id': channel.id, 'name': channel.name, 'so_viec': len(items)}
        if channel.id in project_codes:
            entry['ma_du_an'] = project_codes[channel.id]
        if (getattr(channel, 'description', None) or '').strip():
            entry['mo_ta'] = channel.description.strip()[:200]
        if owners.get(channel.user_id):
            entry['chu_kenh'] = owners[channel.user_id]
        if item.strip():
            entry['co_viec'] = any(normalize_key(i.ten) == normalize_key(item) or i.id == item.strip() for i in items)
        out.append(entry)
    return out


async def _resolve_project(project: str, user_id: str, chat_id: Optional[str] = None, item: str = '',
                           channels: Optional[list] = None):
    """Find an accessible channel by id, project code or name. Returns (channel, None) or (None, error JSON). Several channels of
    that exact name: none is chosen (the first one in the database was, silently); the user picks one by its id.
    channels: search these instead of the ones the person is in."""
    if channels is None:
        channels = await _accessible_channels(user_id, chat_id)
    if len(channels) == 1 and chat_id and chat_id.startswith(CHANNEL_CHAT_ID_PREFIX):
        return channels[0], None  # inside a channel, "the project" is always this channel
    key = normalize_key(project)
    by_id = next((c for c in channels if c.id == str(project or '').strip()), None)
    if by_id:
        return by_id, None
    from open_webui.tracker import projects

    project_codes = await projects.codes_of([c.id for c in channels])
    by_code = next((c for c in channels if key and code_key(project_codes.get(c.id)) == code_key(project)), None)
    if by_code:
        return by_code, None
    named = [c for c in channels if key and normalize_key(c.name) == key]
    if len(named) == 1:
        return named[0], None
    if len(named) > 1:
        return None, JSONCodec.dumps(
            {
                'error': 'Ambiguous project',
                'code': 'same_name_channels',
                'message': (
                    f'Có {len(named)} kênh cùng tên "{named[0].name}". Chưa làm gì. Hỏi người dùng kênh nào (bằng '
                    'ask_user, mỗi kênh một lựa chọn kèm chủ kênh / mô tả / số việc, hoặc trong câu trả lời), rồi '
                    'gọi lại với project = id của kênh đã chọn; không tự chọn.'
                ),
                'candidates': await describe_channels(named[:10], item),
            },
            ensure_ascii=False,
        )
    candidates = [c for c in channels if key and key in normalize_key(c.name)]
    if len(candidates) == 1:
        return candidates[0], None
    if candidates:
        return None, JSONCodec.dumps(
            {'error': 'Ambiguous project', 'candidates': await describe_channels(candidates[:10], item)},
            ensure_ascii=False,
        )
    return None, JSONCodec.dumps(
        {
            'error': 'Project not found',
            'message': (
                f'Không có dự án tên hay mã "{project}" trong các kênh người dùng này được xem. Có thể tìm bằng từ khóa '
                '(khách hàng, địa điểm, sản phẩm) với list_my_projects(query=...) hoặc search_channel_messages. '
                'Vẫn không có thì trả lời là không tìm thấy (người dùng có thể chưa được thêm vào kênh); '
                'không thay bằng một dự án khác.'
            ),
        },
        ensure_ascii=False,
    )


async def get_project_timeline(
    project: str,
    days: int = 7,
    __request__: Request = None,
    __user__: dict = None,
    __chat_id__: str = None,
) -> str:
    """
    Get what happened in a project over the last N days, as a chronological list of update summaries.
    Use it for questions like "what was done last week".

    :param project: Channel ID, project code or channel name of the project
    :param days: Number of past days to cover (default: 7, max: 90)
    :return: JSON list of {time, summary, message_ids}
    """
    if not __user__:
        return JSONCodec.dumps({'error': 'User context not available'})

    try:
        match, error = await _resolve_project(project, __user__.get('id'), __chat_id__)
        if error:
            return error
        days = min(max(int(days or 7), 1), 90)
        now = time.time_ns()
        items = await Trackers.get_items(match.id, now - days * 86_400 * 1_000_000_000, now, limit=200)
        return JSONCodec.dumps(
            {
                'project': match.name,
                'days': days,
                'updates': [
                    {
                        'time': format_time(i.period_end, TZ),
                        'summary': i.summary,
                        'sources': [f'msg:{s}' for s in i.source_ids[:10]],
                    }
                    for i in items
                    if i.summary
                ],
            },
            ensure_ascii=False,
        )
    except Exception as e:
        log.exception(f'get_project_timeline error: {e}')
        return JSONCodec.dumps({'error': str(e)})


def _duration(minutes: int) -> str:
    """95 -> "1h35", 60 -> "1h", 45 -> "45p", as the timesheet page writes it."""
    hours, rest = divmod(minutes, 60)
    return f'{hours}h{rest:02d}' if hours and rest else f'{hours}h' if hours else f'{rest}p'


def _totals(lines: list[dict], key: str, *shown: str) -> list[dict]:
    """Minutes added up by `key` (a value that tells two people or two works of one name apart), most first."""
    sums: dict = {}
    for line in lines:
        entry = sums.setdefault(line[key], {**{k: line[k] for k in shown}, 'minutes': 0})
        entry['minutes'] += line['minutes']
    return [{**e, 'time': _duration(e['minutes'])} for e in sorted(sums.values(), key=lambda e: -e['minutes'])]


async def get_project_timesheet(
    project: Optional[str] = None,
    date_from: Optional[str] = None,
    date_to: Optional[str] = None,
    everyone: bool = False,
    person: Optional[str] = None,
    __request__: Request = None,
    __user__: dict = None,
    __chat_id__: str = None,
) -> str:
    """
    Get the working time (timesheet, "bảng giờ", "giờ công", "chấm công", "ai làm bao nhiêu tiếng") people recorded on
    the work items: totals by person (with each day's hours), by work item and by day, and the lines with their notes.
    A manager of the project sees every member; a member sees their own time. System admins and the people allowed to
    read all timesheets see everyone's in every project, in its channel or not. Time spent is only here: the other
    project tools do not have it. For a month: date_from="12/2026", date_to="12/2026".
    One person's time ("thời gian làm việc của Lan"): person="Lan", with project empty unless the user named a project
    (never guess one): it is looked up in every project the asker may see, also for people outside the channels.

    :param project: Channel ID, project code or channel name of the project, as the user gave it; empty for all projects
    :param date_from: First day: YYYY-MM-DD, DD/MM/YYYY or MM/YYYY. Default: Monday of this week; with person and no
        dates, all the time that person ever recorded
    :param date_to: Last day: YYYY-MM-DD, DD/MM/YYYY or MM/YYYY (end of that month). Default: the Sunday after date_from
    :param everyone: Only when project is empty: true for the time of all people in all projects (monthly timekeeping,
        "chấm công tháng 12"), false for the asker's own time
    :param person: Name or email of the person whose time is asked for; empty for the asker or everyone
    :return: JSON with the period, whose time is shown, the totals and the lines
    """
    if not __user__:
        return JSONCodec.dumps({'error': 'User context not available'})
    try:
        import datetime as dt

        from open_webui.models.users import Users
        from open_webui.tracker import codes, mywork, team, timesheet
        from open_webui.tracker.report import due_bound

        user = await Users.get_user_by_id(__user__.get('id'))
        if not user:
            return JSONCodec.dumps({'error': 'User not found'})
        in_channel = isinstance(__chat_id__, str) and __chat_id__.startswith(CHANNEL_CHAT_ID_PREFIX)
        sees_all = await timesheet.sees_everyone(user)
        person = (person or '').strip()
        channels = ([c for c in await Channels.get_channels() if c.type != 'dm'] if sees_all and not in_channel
                    else await _accessible_channels(user.id, __chat_id__))
        match, themselves = None, False
        if (project or '').strip() or in_channel:
            match, error = await _resolve_project(project or '', user.id, __chat_id__, channels=channels)
            if error:
                return error
            channels = [match]
        elif person:
            themselves = not sees_all and bool(await _people_named(person, {user.id: user.name or ''}))
            if not sees_all and not themselves:  # the projects where they see everyone's time
                channels = [c for c in channels if await team.can_manage(c, user)]
        elif everyone and not sees_all:
            return JSONCodec.dumps({
                'error': 'Not allowed',
                'message': 'Người hỏi không có quyền xem giờ của mọi người ở mọi dự án. Quản trị viên cấp quyền "Bảng giờ '
                           'mọi dự án" cho nhóm người dùng trong Quản trị > Người dùng > Nhóm. Quản lý kênh vẫn xem được '
                           'từng dự án mình quản lý (truyền project).',
            }, ensure_ascii=False)

        today = dt.date.fromisoformat(mywork.today())
        start, end = due_bound(date_from), due_bound(date_to, end=True)
        first = dt.date.fromisoformat(start) if start else None
        last = dt.date.fromisoformat(end) if end else None
        if first is None:
            anchor = last or today
            first = anchor - dt.timedelta(days=anchor.weekday())
        last = last or first + dt.timedelta(days=6)
        if last < first:
            return JSONCodec.dumps({'error': 'date_to is before date_from'})
        first, last = first.isoformat(), last.isoformat()
        ever = bool(person) and not start and not end
        if ever:
            first, last = '0001-01-01', '9999-12-31'

        whole_team = bool(match) and (sees_all or await team.can_manage(match, user))
        # An answer in a channel is read by all its members, who only see their own time on the timesheet page.
        all_people = not in_channel and (whole_team if match else bool(channels) and not themselves if person else everyone)
        by_id = {c.id: c for c in channels}
        entries = await timesheet.listed(first, last, channel_id=match.id if match else None,
                                         user_id=None if all_people else user.id)
        if match or not all_people or person and not sees_all:
            entries = [e for e in entries if e['channel_id'] in by_id]
        names = await team.distinct_names([user.id, *(e['user_id'] for e in entries)], match.id if match else None)
        asked_for = None
        if person and all_people:
            asked_for = await _people_named(person, names)
            others = [names[i] for i in dict.fromkeys(e['user_id'] for e in entries) if i in names]
            entries = [e for e in entries if e['user_id'] in asked_for]
        if ever:
            days = [e['ngay'] for e in entries] or [today.isoformat()]
            first, last = min(days), max(days)
        works: dict = {}
        for channel_id in {e['channel_id'] for e in entries}:
            listed, roots = await codes.register(channel_id)
            known = {c['id']: c for c in listed}
            works.update({(channel_id, i): known[r] for i, r in roots.items() if r in known})
        rows = []
        for e in entries:
            code = works.get((e['channel_id'], e['code_id'])) or {}
            channel = by_id.get(e['channel_id'])  # none: deleted since, the time still counts
            rows.append({
                'user_id': e['user_id'], 'work_id': code.get('id') or e['code_id'], 'channel_id': e['channel_id'],
                'date': e['ngay'], 'person': names.get(e['user_id']) or '?',
                'project': channel.name if channel else '(kênh đã xóa)',
                'work': f'{code.get("ma") or "?"} {code.get("ten") or ""}'.strip(), 'minutes': e['phut'],
                'time': _duration(e['phut']), 'note': e['ghi_chu'],
            })
        people = []
        for user_id in dict.fromkeys(r['user_id'] for r in rows):
            own = [r for r in rows if r['user_id'] == user_id]
            days = {d['date']: d['time'] for d in sorted(_totals(own, 'date', 'date'), key=lambda d: d['date'])}
            people.append({**_totals(own, 'user_id', 'person')[0], 'days_recorded': len(days), 'days': days})
        people.sort(key=lambda p: -p['minutes'])
        total = sum(r['minutes'] for r in rows)
        out = {
            'project': match.name if match else 'all projects', 'from': first, 'to': last, 'today': today.isoformat(),
            'whose': 'everyone' if all_people else f'only {user.name}',
            'total': _duration(total), 'total_minutes': total, 'by_person': people,
        }
        if not match:
            out['by_project'] = _totals(rows, 'channel_id', 'project')
        works_shown = _totals(rows, 'work_id', 'project', 'work')
        out['by_work'] = works_shown[:100]
        out['by_day'] = sorted(_totals(rows, 'date', 'date'), key=lambda d: d['date'])
        if asked_for is not None:
            out['whose'] = f'{person} (every person of that name is a line of by_person)'
        elif all_people:
            recorded = {e['user_id'] for e in entries}
            out['people_without_time'] = [n for i, n in (await _expected_people(channels)).items() if i not in recorded]
        out['lines'] = [{k: r[k] for k in ('date', 'person', 'project', 'work', 'time', 'note')} for r in rows[-200:]]
        notes = ['Giờ do từng người tự ghi (nút Ghi giờ trên việc, hoặc tab "Bảng giờ" trong Tiến độ công việc); hệ thống '
                 'không tự suy ra giờ. Dùng đúng các tổng đã tính sẵn, không tự cộng lại. Ngày không có trong days là ngày '
                 'chưa ghi giờ, không có nghĩa là nghỉ.']
        if len(rows) > 200:
            notes.append(f'lines chỉ có 200 dòng cuối trong {len(rows)} dòng; các tổng tính đủ.')
        if len(works_shown) > 100:
            notes.append(f'by_work chỉ có 100 việc nhiều giờ nhất trong {len(works_shown)} việc; các tổng khác tính đủ.')
        if asked_for is not None and not rows:
            out['people_with_time'] = others[:100]
            notes.append(f'Không có giờ nào của "{person}" ' + ('trong' if ever else f'từ {first} đến {last} ở') + ' các dự án người '
                         'hỏi được xem; people_with_time là những người có giờ. ' + ('' if ever else 'Bỏ trống ngày để xem mọi thời gian.'))
            waiting = await _hours_waiting(person, channels)
            if waiting:
                out['waiting_for_approval'] = waiting
                notes.append('Có giờ chờ duyệt (waiting_for_approval): chưa tính là đã ghi, quản lý kênh duyệt ở thẻ "Chờ duyệt".')
        elif not rows:
            notes.append('Chưa ai ghi giờ trong khoảng này.' if all_people else
                         'Người hỏi chưa ghi giờ trong khoảng này; đừng kết luận gì về giờ của người khác.')
        if in_channel and whole_team:
            notes.append('Mọi thành viên đọc được câu trả lời trong kênh nên ở đây chỉ có giờ của người hỏi. Giờ của cả '
                         'nhóm: hỏi trong chat riêng, hoặc xem tab "Bảng giờ".')
        elif match and not whole_team or person and not all_people and not themselves:
            notes.append('Người hỏi không phải quản lý kênh nên chỉ xem được giờ của mình.')
        out['notes'] = notes
        return JSONCodec.dumps(out, ensure_ascii=False)
    except ValueError as e:
        return JSONCodec.dumps({'error': str(e)}, ensure_ascii=False)
    except Exception as e:
        log.exception(f'get_project_timesheet error: {e}')
        return JSONCodec.dumps({'error': str(e)})


async def _people_named(person: str, names: dict[str, str]) -> set[str]:
    """The people among {account or outside key: name} the asker means: by email, else by all the words of the name given."""
    from open_webui.models.users import Users
    from open_webui.tracker import timesheet
    from open_webui.tracker.schema import normalize_key

    account = await Users.get_user_by_email(person.lower()) if '@' in person else None
    keys = {account.id if account else None, timesheet.outside_id('', person) if '@' in person else None}
    words = set(normalize_key(person).split())
    return {i for i, name in names.items() if i in keys or words and words <= set(normalize_key(name).split())}


async def _hours_waiting(person: str, channels: list) -> list[dict]:
    """Hours of this person read from a file, not recorded until a manager approves them (PendingItem.gio_cho)."""
    from open_webui.tracker.schema import load_state

    out = []
    for channel in channels:
        row = await Trackers.get_state(channel.id)
        for entry in load_state(row.state if row else None).cho_xac_nhan:
            lines = entry.gio_cho.get('dong') or []
            meant = await _people_named(person, {line['user_id']: line['nguoi'] for line in lines}) if lines else set()
            own = [line for line in lines if line['user_id'] in meant]
            if own:
                out.append({'project': channel.name, 'person': own[0]['nguoi'], 'lines': len(own),
                            'time': _duration(sum(line['phut'] for line in own)), 'waiting_entry': entry.ten})
    return out


async def _expected_people(channels: list) -> dict[str, str]:
    """{account: name} of the people now in these channels, without the accounts that left."""
    from open_webui.tracker import team

    ids = [i for channel in channels for i in await team.workers(channel)]
    return await team.distinct_names(ids, channels[0].id if len(channels) == 1 else None)


async def search_project_evidence(
    project: str,
    query: str,
    count: int = 10,
    __request__: Request = None,
    __user__: dict = None,
    __chat_id__: str = None,
) -> str:
    """
    Search a project's history (update summaries, including file and image summaries) for a topic.
    Matching ignores Vietnamese accents. Returns the best matching updates with their source message ids,
    which can be opened with view_channel_message.

    :param project: Channel ID, project code or channel name of the project
    :param query: Words to look for, e.g. "thanh toán" or "server lỗi"
    :param count: Maximum number of results (default: 10)
    :return: JSON list of matching updates with time, summary and sources
    """
    if not __user__:
        return JSONCodec.dumps({'error': 'User context not available'})

    try:
        match, error = await _resolve_project(project, __user__.get('id'), __chat_id__)
        if error:
            return error
        terms = [t for t in normalize_key(query).split() if len(t) > 1]
        if not terms:
            return JSONCodec.dumps({'error': 'Query is empty'})

        scored = []
        for item in await Trackers.search_items(match.id):
            attachments = (item.data or {}).get('attachments') or []
            text = normalize_key(' '.join([item.summary or '', *attachments]))
            score = sum(text.count(term) for term in terms) + (5 if normalize_key(query) in text else 0)
            if score:
                scored.append((score, item))
        scored.sort(key=lambda pair: (pair[0], pair[1].period_end), reverse=True)

        return JSONCodec.dumps(
            [
                {
                    'time': format_time(item.period_end, TZ),
                    'summary': item.summary,
                    'attachments': ((item.data or {}).get('attachments') or [])[:5],
                    'sources': [f'msg:{s}' for s in item.source_ids[:10]],
                }
                for _, item in scored[: min(max(int(count or 10), 1), 30)]
            ],
            ensure_ascii=False,
        )
    except Exception as e:
        log.exception(f'search_project_evidence error: {e}')
        return JSONCodec.dumps({'error': str(e)})


async def list_my_projects(
    query: Optional[str] = None,
    only_with_issues: bool = False,
    __request__: Request = None,
    __user__: dict = None,
    __chat_id__: str = None,
) -> str:
    """
    List projects (channels) the user can access with a short status: overview, number of work items,
    blocked items, overdue items and risks. Without a query it gives totals only, not who is in charge: never conclude
    from it that a project names nobody. Work per person over all projects: build_project_report with project empty. SLA
    (who missed it, pass rate): get_sla_report. Use it for questions spanning several projects, and with query to find a
    project the user names (by customer, place, product or a short name) that is not found by its name.
    A project is the one asked about only when the result shows it (a short name or another spelling included); unsure:
    say what was found, by its real name, and ask; nothing: say it was not found among the user's channels. Never give a
    customer, place or name the user said to another project. When filtering work by customer, place or product, keep
    only items whose name or details name it; items that may be about another one are reported apart as unclear.

    :param query: Optional words to find (customer, place, product, project code…). A project matches when its
        name, project code, description, overview or one work item contains every word, in any order (words typed without
        accents match any accents). With a query, each project lists only its matching work items with their
        owners, status, progress, due date and blocker, not the status of the whole project.
    :param only_with_issues: If true, only return projects with blocked/overdue items or high risks
    :return: JSON list of projects with their short status
    """
    if not __user__:
        return JSONCodec.dumps({'error': 'User context not available'})

    try:
        from open_webui.tracker import projects

        channels = await _accessible_channels(__user__.get('id'), __chat_id__)
        states = {s.channel_id: s for s in await Trackers.get_states([c.id for c in channels])}
        loaded = [(c, load_state(states[c.id].state if c.id in states else None)) for c in channels]
        project_codes = await projects.codes_of([c.id for c in channels])
        words = query_words(query or '')
        matching = {}
        if query:
            found = []
            for channel, state in loaded:
                hit, items = project_matches(words, channel, state, project_codes.get(channel.id))
                if hit:
                    found.append((channel, state))
                    matching[channel.id] = items
            loaded = found

        today = format_time(time.time_ns(), TZ)[:10]

        if query:
            # The work about the words asked, each item with its status; the rest of each project (its overview,
            # overdue and blocked work, risks) is not about the question and is left out.
            from open_webui.tracker.report import STATUS_LABELS

            found_projects = []
            for channel, state in loaded:
                entry = {'id': channel.id, 'project_code': project_codes.get(channel.id), 'name': channel.name}
                if getattr(channel, 'description', None):
                    entry['description'] = channel.description
                items = matching.get(channel.id) or []
                if items:
                    entry['matching_items'] = [
                        {
                            'name': item.ten, 'owners': list(item.phu_trach),
                            'status': STATUS_LABELS.get(item.trang_thai, item.trang_thai), 'progress': item.tien_do,
                            'start': item.bat_dau, 'due': item.han, 'blocker': item.vuong_mac, 'details': list(item.chi_tiet)[:4],
                        }
                        for item in items
                    ]
                else:
                    entry['matched_in'] = 'tên, mã dự án, mô tả hoặc tổng quan của dự án (không có việc nào chứa các từ này)'
                found_projects.append(entry)
            if not found_projects:
                return JSONCodec.dumps({'projects': [], 'message': nothing_found('dự án', query)}, ensure_ascii=False)
            return JSONCodec.dumps(found_projects[:100], ensure_ascii=False)

        projects = []
        for channel, state in loaded:
            row = states.get(channel.id)
            blocked = [i.ten for i in state.hang_muc if i.trang_thai == 'bi_chan']
            overdue = [i.ten for i in state.hang_muc if i.han and i.han < today and i.trang_thai != 'hoan_thanh']
            high_risks = [r.noi_dung for r in state.rui_ro if r.muc_do == 'cao']
            if only_with_issues and not (blocked or overdue or high_risks):
                continue
            projects.append(
                {
                    'id': channel.id,
                    'project_code': project_codes.get(channel.id),
                    'name': channel.name,
                    **({'description': channel.description} if getattr(channel, 'description', None) else {}),
                    'overview': state.tong_quan,
                    'work_items': len(state.hang_muc),
                    'done': sum(1 for i in state.hang_muc if i.trang_thai == 'hoan_thanh'),
                    'blocked': blocked,
                    'overdue': overdue,
                    'high_risks': high_risks,
                    'updated_at': format_time(row.processed_at, TZ) if row and row.processed_at else None,
                    'pending_messages': row.pending_count if row else 0,
                }
            )
        return JSONCodec.dumps(projects[:100], ensure_ascii=False)
    except Exception as e:
        log.exception(f'list_my_projects error: {e}')
        return JSONCodec.dumps({'error': str(e)})


async def list_my_work(
    __request__: Request = None,
    __user__: dict = None,
) -> str:
    """
    List the open work items assigned to the user who is asking, in every project they are in, the same as the
    "My work" page: name, project, deadline, status, progress, blocker and whether it is overdue or due soon. Use it
    for "my tasks", "việc của tôi", "tôi có việc nào quá hạn" and similar questions about the asker's own work.

    :return: JSON with today's date and the user's open work items
    """
    if not __user__:
        return JSONCodec.dumps({'error': 'User context not available'})
    try:
        from open_webui.models.users import Users
        from open_webui.tracker import mywork

        user = await Users.get_user_by_id(__user__.get('id'))
        if not user:
            return JSONCodec.dumps({'error': 'User not found'})
        entries = await mywork.work_of(user, user.id) or []
        items = [
            {
                'project': e.channel_name,
                'name': e.ten,
                'owners': e.phu_trach,
                'due': e.han,
                'status': e.trang_thai,
                'progress': e.tien_do,
                'blocker': e.vuong_mac,
                'bucket': e.bucket,
                'days_left': e.days_left,
            }
            for e in entries
        ]
        return JSONCodec.dumps({'user': user.name, 'today': mywork.today(), 'items': items[:200]}, ensure_ascii=False)
    except Exception as e:
        log.exception(f'list_my_work error: {e}')
        return JSONCodec.dumps({'error': str(e)})


REPORT_GUIDE = """HƯỚNG DẪN VIẾT (không hiển thị phần này cho người dùng):
- Viết theo đúng yêu cầu của người dùng, tự chọn bố cục, giọng văn và mức chi tiết. Mặc định ngắn gọn: nêu điều cần chú ý trước (quá hạn, bị chặn, sắp đến hạn, rủi ro), việc bình thường thì gộp gọn.
- Bắt buộc nhắc tới MỌI hạng mục trong dữ liệu ít nhất một lần, dùng đúng tên hạng mục. Được gộp nhiều việc vào một dòng, ví dụ "Đúng tiến độ (5 việc): A, B, C, D, E". Không cần ghi mã R1, R2.
- Chỉ dùng số liệu có trong dữ liệu. Có thể gọi search_project_evidence hoặc view_channel_message để xem chi tiết hoặc trích nguồn.
- Đánh giá, nhận xét, so sánh, xếp hạng... (ví dụ hiệu suất từng người) là phần bạn tự phân tích từ dữ liệu và thống kê theo người; nêu rõ căn cứ.
- Người dùng muốn file (PDF, Word, Excel) hoặc báo cáo chi tiết dài: viết phần nhận xét rồi gọi export_project_report với report_id này; bảng đầy đủ mọi hạng mục được tự thêm vào file, nên câu trả lời trong chat chỉ cần tóm tắt và báo đã gửi file."""


ANALYSIS_GUIDE = """HƯỚNG DẪN VIẾT (không hiển thị phần này cho người dùng):
- Trả lời đúng câu hỏi: chỉ nêu các hạng mục liên quan tới điều người dùng hỏi, không liệt kê các việc khác của dự án.
- Một hạng mục chỉ liên quan khi tên hoặc chi tiết của nó cho thấy đúng đối tượng được hỏi (khách hàng, địa điểm, sản phẩm,
  người); hạng mục ghi chung chung, có thể là đối tượng khác, thì nêu riêng là chưa rõ, không gộp vào.
- Chỉ dùng số liệu có trong dữ liệu. Có thể gọi search_project_evidence hoặc view_channel_message để xem chi tiết hoặc trích nguồn.
- Đánh giá, nhận xét, so sánh, xếp hạng là phần bạn tự phân tích từ dữ liệu; nêu rõ căn cứ."""


async def build_project_report(
    project: str = '',
    period: str = 'week',
    person: str = '',
    due_from: str = '',
    due_to: str = '',
    include_closed: bool = False,
    purpose: str = 'report',
    query: str = '',
    part: int = 1,
    report_id: str = '',
    __request__: Request = None,
    __user__: dict = None,
    __chat_id__: str = None,
    __message_id__: str = None,
) -> str:
    """
    Get the complete data for a project report (one channel = one project) or a cross-project report:
    every open work item with owner, status, progress, due date, blocker and dates, the day-by-day activity
    of the period, decisions, risks, next steps and per-person statistics. Use it for any work report or
    progress summary (daily, weekly, monthly, overall, per person, several projects), and for analysis such
    as evaluating each member's performance. Then write the answer yourself following the guide it returns.
    Closed and cancelled items are left out unless include_closed is true.
    With a list of matching items (status, due date), answer from that list and mention every item in it; when you keep
    only a part (one unit, one contract), say what was left out. Asked why something is missing: read the result you
    got again before explaining, do not guess.

    :param project: Channel ID or name of the project; empty for every project the user can access
    :param period: day, week, month, quarter, all, or a number of days, for the activity timeline
    :param person: Optional owner name, only when the user asks about one person's work (never to narrow a question
        about a customer, place or product: that work may have other owners)
    :param due_from: Optional first due date to include (YYYY-MM-DD, DD/MM/YYYY or MM/YYYY); only items due in range
    :param due_to: Optional last due date to include (YYYY-MM-DD, DD/MM/YYYY or MM/YYYY = end of that month)
    :param include_closed: Also include closed/cancelled items (use for performance evaluation and history)
    :param purpose: "report" only when the user asks for a report of the whole project or period (every work item is
        then mentioned); "analysis" for a question about one customer, place, product, person or a few items (only
        the items it is about are mentioned), and for evaluations or statistics
    :param query: Optional words for a question about one customer, place, product or code: only the work items
        whose name, details or blocker have every word, in every project the user can access when project is
        empty. Use it with purpose="analysis" instead of reading whole projects.
    :param part: Part number of a report delivered in several parts, always with the report_id of that report
    :param report_id: The report_id of an earlier call, to get its next part (a part without it starts a new report)
    :return: The report data as text, with a writing guide
    """
    if not __user__:
        return JSONCodec.dumps({'error': 'User context not available'})
    try:
        import uuid

        from open_webui.tracker import report as reports

        existing = reports.get_report(report_id) if report_id else None
        if existing:
            data = existing
        else:
            if project and project.strip().lower() not in ('all', '*', 'tat ca', 'tất cả'):
                match, error = await _resolve_project(project, __user__.get('id'), __chat_id__)
                if error:
                    return error
                channels = [match]
            else:
                channels = await _accessible_channels(__user__.get('id'), __chat_id__)
            if not channels:
                return JSONCodec.dumps({'error': 'No accessible projects'})
            data = await reports.build_report(
                channels,
                period,
                bool(include_closed),
                (person or '').strip() or None,
                uuid.uuid4().hex[:10],
                reports.due_bound(due_from),
                reports.due_bound(due_to, end=True),
                (query or '').strip() or None,
            )

        parts = reports.render_parts(data)
        index = min(max(int(part or 1), 1), len(parts))
        text, items = parts[index - 1]
        if purpose != 'analysis':
            reports.expect_coverage(__message_id__, items)

        header = f'report_id: {data.id} | phần {index}/{len(parts)} | phạm vi: {data.period_label}'
        if data.person:
            header += f' | người: {data.person}'
        guide = REPORT_GUIDE if purpose != 'analysis' else ANALYSIS_GUIDE
        if len(parts) > 1 and purpose == 'analysis':
            guide += (f'\n- Dữ liệu được chia làm {len(parts)} phần; đây là phần {index}. Cần tìm thêm việc liên quan tới câu '
                      f'hỏi thì gọi lại build_project_report với report_id="{data.id}" và part tiếp theo trước khi trả lời; '
                      'không bắt người dùng gõ "tiếp".')
        elif len(parts) > 1:
            guide += f'\n- Dữ liệu lớn nên được chia làm {len(parts)} phần; đây là phần {index}. Chỉ viết phần này'
            if index < len(parts):
                guide += (
                    f', và cuối câu trả lời mời người dùng gõ "tiếp" để xem phần {index + 1}/{len(parts)} '
                    f'(khi đó gọi lại build_project_report với report_id="{data.id}", part={index + 1}). '
                    'Nếu người dùng muốn nhận cả báo cáo một lần, dùng export_project_report.'
                )
            else:
                guide += ' (phần cuối).'
        return f'{header}\n\n{text}\n\n{guide}\n\n' + await freshness_note([p.id for p in data.projects])
    except Exception as e:
        log.exception(f'build_project_report error: {e}')
        return JSONCodec.dumps({'error': str(e)})


async def export_project_report(
    report_id: str,
    content: str,
    format: str = 'pdf',
    __request__: Request = None,
    __user__: dict = None,
    __event_emitter__: callable = None,
    __chat_id__: str = None,
    __message_id__: str = None,
) -> str:
    """
    Deliver a report built with build_project_report as a downloadable file attached to your reply. A complete
    appendix (every work item and per-person statistics) is added automatically after your text, so the file
    is complete even when your text is a summary. The file is stored in NCS AI and shown to the user under your
    reply as soon as this returns success; it is not in the terminal. Call once per file you want to deliver.

    :param report_id: The report_id returned by build_project_report
    :param content: The report text you wrote, in Markdown (headings, bullet lists, tables, **bold**)
    :param format: pdf, docx (Word), xlsx (Excel) or md
    :return: JSON with the attached file name, or an error
    """
    if __request__ is None or not __user__:
        return JSONCodec.dumps({'error': 'Request context not available'})
    try:
        from open_webui.models.users import UserModel
        from open_webui.tools.builtin import attach_to_reply
        from open_webui.tracker import report as reports
        from open_webui.tracker.export import build_file

        data = reports.get_report(report_id)
        if not data:
            return JSONCodec.dumps({'error': 'Report expired or unknown; call build_project_report again'})
        note = ''
        try:
            name, payload, content_type = build_file(data, content or '', format)
        except Exception as e:
            if (format or '').lower() != 'pdf':
                raise
            log.warning('PDF export failed, sending Word instead: %s', e)
            name, payload, content_type = build_file(data, content or '', 'docx')
            note = ' PDF could not be created on this server, so a Word file was sent instead; tell the user.'
        entry = await attach_to_reply(
            __request__,
            UserModel(**__user__),
            __chat_id__,
            __message_id__,
            __event_emitter__,
            name,
            payload,
            content_type,
        )
        reports.waive_coverage(__message_id__)
        # Said plainly where the file is: models used to look for it in the terminal (display_file, list_files),
        # not find it there, take the export for failed and export the same report again.
        return JSONCodec.dumps(
            {
                'status': 'success',
                'file': {k: entry[k] for k in ('id', 'name', 'size') if k in entry},
                'message': f'Done: {name} is saved in NCS AI with the full appendix and is already shown to the user '
                'under your reply. It is not in the terminal, so display_file, list_files and attach_terminal_file '
                'cannot see it: do not look for it, open it or export it again. Finish with a brief summary; do not '
                'paste the whole report or a link.' + note,
            },
            ensure_ascii=False,
        )
    except Exception as e:
        log.exception(f'export_project_report error: {e}')
        return JSONCodec.dumps({'error': str(e)})


WRITE_ACTIONS = {'update': 'sua', 'add': 'them', 'close': 'dong', 'cancel': 'huy', 'delete': 'xoa', 'reopen': 'mo_lai'}
STATUS_IN = {'todo': 'chua_bat_dau', 'doing': 'dang_lam', 'blocked': 'bi_chan', 'paused': 'tam_dung', 'done': 'hoan_thanh'}


def _find_items(item: str, entries: list[dict]) -> list[dict]:
    """The entries an item reference names: its id, else its exact name, else every entry whose name has all the
    words given."""
    item = (item or '').strip().lstrip('#')
    exact = [e for e in entries if e.get('id') == item]
    if exact:
        return exact
    # The exact name first: "Việc quá hạn 1" is not also "Việc quá hạn 12" (short words are not compared below).
    named = [e for e in entries if normalize_key(e.get('ten') or '') == normalize_key(item)]
    if named:
        return named
    words = query_words(item)
    return [e for e in entries if words and matches_all(words, e.get('ten') or '')]


def _answer(**data) -> str:
    return JSONCodec.dumps(data, ensure_ascii=False)


def _origin(in_channel: bool, chat_id: Optional[str], files: Optional[list]) -> dict:
    """Where the user asked the assistant for a change (edits.ORIGIN): in the channel or a private chat, from which files."""
    names = []
    for entry in files or []:
        if isinstance(entry, dict):
            name = entry.get('name') or (entry.get('file') or {}).get('filename') or entry.get('filename')
            if name and name not in names:
                names.append(str(name))
    return {'kenh': in_channel, 'tep': names[:10], 'chat_id': chat_id}


def _message_text(content) -> str:
    if isinstance(content, str):
        return content
    if isinstance(content, list):
        return ' '.join(str(part.get('text') or '') for part in content if isinstance(part, dict))
    return ''


# What the user answered in the assistant's question box (tools.builtin.ask_user), by chat: (time, text). The answer
# comes from the browser, not from a message, and the write tool runs in the same request right after it.
ANSWER_SECONDS = 1800
_answers: dict[str, list[tuple[float, str]]] = {}


def _flatten(answers) -> list[str]:
    """The user's own part of question-box answers: the label of the option they chose, or the text they typed (the
    option's description was written by the model, it is not what the user said)."""
    out = []
    for answer in (answers.values() if isinstance(answers, dict) else answers or []):
        if isinstance(answer, str):
            out.append(answer)
        elif isinstance(answer, dict):
            out += [str(answer.get(k)) for k in ('label', 'text') if isinstance(answer.get(k), str)]
        elif isinstance(answer, list):
            out += _flatten(answer)
    return out


def note_user_answers(chat_id: Optional[str], answers) -> None:
    """Keep what the user chose or typed in the question box of this chat, for user_evidence."""
    if not chat_id:
        return
    now = time.time()
    kept = [(t, s) for t, s in _answers.get(chat_id, []) if now - t < ANSWER_SECONDS]
    _answers[chat_id] = [*kept, *[(now, s) for s in _flatten(answers) if s.strip()]][-50:]
    for key in [k for k, v in _answers.items() if not v or now - v[-1][0] >= ANSWER_SECONDS]:
        _answers.pop(key, None)


def _box_answers(messages: list) -> list[str]:
    """Answers to the question box kept in the conversation: the outputs of the assistant's ask_user calls."""
    asked = set()
    for m in messages:
        if isinstance(m, dict) and m.get('role') == 'assistant':
            for call in m.get('tool_calls') or []:
                if isinstance(call, dict) and (call.get('function') or {}).get('name') == 'ask_user':
                    asked.add(call.get('id'))
    texts = []
    for m in messages:
        if isinstance(m, dict) and m.get('role') == 'tool' and m.get('tool_call_id') in asked:
            content = _message_text(m.get('content'))
            try:
                texts += _flatten(JSONCodec.loads(content).get('answers'))
            except Exception:
                continue
    return texts


IMAGES_READ = 5
_image_texts: dict[str, str] = {}


async def _image_text(key: str, load) -> str:
    """The text in an image the user sent (the vision model copies it, extract.IMAGE_TEXT_PROMPT), kept per process.
    load: returns the image as a data URI."""
    if key in _image_texts:
        return _image_texts[key]
    from open_webui.tracker import extract, llm

    try:
        text = await llm.generate_text(
            [{'role': 'user', 'content': [{'type': 'text', 'text': extract.IMAGE_TEXT_PROMPT},
                                          {'type': 'image_url', 'image_url': {'url': await load()}}]}],
            max_tokens=3000, purpose='tracker_extract')
    except Exception as error:
        log.warning('Tracker: no text read from an image of the chat (%s)', error)
        return ''
    text = '' if '(không có chữ)' in (text or '')[:30] else (text or '')
    if len(_image_texts) > 200:
        _image_texts.clear()
    _image_texts[key] = text
    return text


async def _file_image(file_id: str) -> str:
    import asyncio

    from open_webui.models.files import Files
    from open_webui.tracker import media

    row = await Files.get_file_by_id(file_id)
    data = await asyncio.to_thread(media._read_file_bytes, row.path)
    return await asyncio.to_thread(media.downscale_image, data, 1600)


def _uri_image(uri: str):
    async def load() -> str:
        import asyncio
        import base64

        from open_webui.tracker import media

        data = base64.b64decode(uri.split(',', 1)[1])
        return await asyncio.to_thread(media.downscale_image, data, 1600)

    return load


def _file_id_of(url: str) -> Optional[str]:
    marker = '/api/v1/files/'
    if marker not in (url or ''):
        return None
    return url.split(marker, 1)[1].split('/', 1)[0].split('?', 1)[0] or None


async def user_evidence(messages: Optional[list], files: Optional[list] = None,
                        chat_id: Optional[str] = None) -> Optional[str]:
    """What the user wrote in this chat (their messages, their answers in the question box) and the text of the files
    they attached, normalized; None when the conversation is not known (then nothing can be checked against it)."""
    if messages is None:
        return None
    texts = [_message_text(m.get('content')) for m in messages if isinstance(m, dict) and m.get('role') == 'user']
    texts += _box_answers(messages)
    now = time.time()
    texts += [s for t, s in _answers.get(chat_id or '', []) if now - t < ANSWER_SECONDS]
    # Files the user attached: the text read from them (Excel, Word, PDF...); an image's text is copied by the vision
    # model. Images sent inside the user's messages too.
    from open_webui.models.files import Files

    images = 0
    seen: set[str] = set()
    for entry in files or []:
        try:
            file_id = ((entry.get('file') or {}).get('id') or entry.get('id') or _file_id_of(entry.get('url') or '')
                       if isinstance(entry, dict) else None)
            if not file_id or file_id in seen:
                continue
            seen.add(file_id)
            row = await Files.get_file_by_id(file_id)
            if row is None:
                continue
            content = str((row.data or {}).get('content') or '')
            texts += [content, row.filename or '']
            kind = str((row.meta or {}).get('content_type') or '')
            if not content.strip() and kind.startswith('image/') and images < IMAGES_READ:
                images += 1
                texts.append(await _image_text(f'file:{file_id}', lambda fid=file_id: _file_image(fid)))
        except Exception:
            log.debug('Tracker: could not read attached file for the channel check', exc_info=True)
    for m in messages:
        if not (isinstance(m, dict) and m.get('role') == 'user' and isinstance(m.get('content'), list)):
            continue
        for part in m['content']:
            url = ((part.get('image_url') or {}).get('url') or '') if isinstance(part, dict) else ''
            if not url or images >= IMAGES_READ:
                continue
            try:
                file_id = _file_id_of(url)
                if file_id and file_id not in seen:
                    seen.add(file_id)
                    images += 1
                    texts.append(await _image_text(f'file:{file_id}', lambda fid=file_id: _file_image(fid)))
                elif url.startswith('data:image/'):
                    import hashlib

                    images += 1
                    key = 'uri:' + hashlib.sha1(url.encode()).hexdigest()
                    texts.append(await _image_text(key, _uri_image(url)))
            except Exception:
                log.debug('Tracker: could not read an image of the chat for the channel check', exc_info=True)
    raw = '\n'.join(texts)
    return f' {normalize_key(raw)} ' + raw


def named_by_user(channel, evidence: Optional[str], code: Optional[str] = None) -> bool:
    """The user (or a file they sent) gave this channel: its name or project code (accents, case, dashes aside) or its id. Checked
    by code, because the model picked a channel itself when the user named none (dự-án-1, 14/12/2026)."""
    if evidence is None:
        return True
    names = [normalize_key(n) for n in (getattr(channel, 'name', None), code) if n]
    return any(n and f' {n} ' in evidence for n in names) or bool(channel.id and channel.id in evidence)


async def _channels_with_item(ref: str, user_id: str, chat_id: Optional[str]) -> list[str]:
    """Channels the user can see that have an open item named like this (suggestions when no channel was named)."""
    if not ref.strip():
        return []
    found = []
    for channel in await _accessible_channels(user_id, chat_id):
        row = await Trackers.get_state(channel.id)
        items = [{'id': i.id, 'ten': i.ten} for i in load_state(row.state if row else None).hang_muc]
        if _find_items(ref, items):
            found.append(channel.name)
        if len(found) >= 5:
            break
    return found


MANY_ITEMS = 50
MANY_WORDS = {'dong': 'đóng (coi như hoàn thành)', 'huy': 'hủy', 'xoa': 'xóa (không phải việc thật, bỏ khỏi báo cáo)'}


async def _archive_many(match, state, user, kind: str, refs: list[str], confirm: bool, tag, chat_id) -> str:
    """Close, cancel or delete several items in one change: each reference must name exactly one open item the user
    may change, else nothing is saved and the user is asked. One preview, one confirmation, one notice."""
    from open_webui.tracker import edits

    refs = [str(r).strip() for r in refs or [] if str(r or '').strip()]
    if len(refs) > MANY_ITEMS:
        return _answer(error=f'Tối đa {MANY_ITEMS} việc mỗi lần; chia làm nhiều lần.')
    from open_webui.tracker import batch_edits

    chosen, missing, unclear = {}, [], []
    for ref in refs:
        found = batch_edits.exact_items(ref, state.hang_muc)
        if len(found) == 1:
            chosen[found[0].id] = {'id': found[0].id, 'ten': found[0].ten}
            continue
        near = found or await batch_edits.similar_items(ref, state.hang_muc)
        if near:
            unclear.append({'tham_chieu': ref, 'ung_vien': [batch_edits._brief(i) for i in near[:batch_edits.CANDIDATES]]})
        else:
            missing.append(ref)
    if missing or unclear:
        return _answer(error='Chưa lưu gì. Có việc không tên đúng như vậy trong dự án ' + match.name
                       + ': hỏi người dùng chọn trong ung_vien (hoặc bỏ việc không tìm thấy) rồi gọi lại với id.',
                       not_found=missing, ambiguous=unclear)
    if not chosen:
        return _answer(error='Không có việc nào để làm.')
    by_id = {i.id: i for i in state.hang_muc}
    refused = [e['ten'] for e in chosen.values() if not await edits.can_edit(match, user, kind, by_id.get(e['id']))]
    if refused:
        return _answer(error='Chưa lưu gì. Người dùng không có quyền ' + MANY_WORDS[kind].split(' ')[0]
                       + ' các việc: ' + '; '.join(refused))
    ids = sorted(chosen)
    key = f'{kind}:' + ','.join(ids)
    names = [chosen[i]['ten'] for i in ids]
    listed = '; '.join(f'«{n}»' for n in names)
    if not confirm:
        await tag(key, 'cho_xac_nhan', f'{MANY_WORDS[kind]} {len(ids)} việc: {listed}')
        return _answer(needs_confirmation=True,
                       preview=f'Sẽ {MANY_WORDS[kind]} {len(ids)} việc trong dự án {match.name}: ' + listed + '.',
                       note='Hỏi người dùng xác nhận một lần cho cả danh sách; chỉ khi họ đồng ý mới gọi lại với đúng '
                            'các items này và confirm=true.')
    done = await edits.archive(match.id, ids, kind, user=user, via='chat', chat_id=chat_id)
    if not done:
        return _answer(error='Không làm được (các việc có thể vừa được người khác thay đổi).')
    await tag(key, 'da_luu', f'{edits.ACTION_WORDS[kind]} {len(done)} việc: '
              + '; '.join(f'«{(e.get("item_ref") or {}).get("ten") or ""}»' for e in done))
    skipped = [chosen[i]['ten'] for i in ids if i not in {e.get('item_id') for e in done}]
    return _answer(ok=True, project=match.name, done=[edits.describe(e) for e in done],
                   **({'not_done': skipped} if skipped else {}), note='Đã lưu và thông báo trong kênh (một tin).')


async def update_project_work(
    project: str,
    action: str,
    item: Optional[str] = None,
    items: Optional[list[str]] = None,
    title: Optional[str] = None,
    due: Optional[str] = None,
    due_time: Optional[str] = None,
    status: Optional[str] = None,
    progress: Optional[int] = None,
    blocker: Optional[str] = None,
    owners: Optional[list[str]] = None,
    confirm: bool = False,
    force_new: bool = False,
    all_members: bool = False,
    start: Optional[str] = None,
    __request__: Request = None,
    __user__: dict = None,
    __chat_id__: str = None,
    __message_id__: str = None,
    __messages__: list = None,
    __files__: list = None,
) -> str:
    """
    Change a project's work items when the user asks to (one channel = one project): update an item's due date,
    status, progress, blocker, owners or title, add a work item, or close / cancel / delete / reopen one. The change is
    saved in the project's progress under the user's name, kept when the tracker reads the channel again, and
    announced in the channel; nothing has to be posted in the channel. Only call it when the user asks for a change,
    never to answer a question. Work read from a file (a plan, a list): update_project_work_batch with all its rows
    and the file's name, never one add per row. In a channel, the tracker skips a message this saved from: save every piece of work
    that message gives, not only one; never save work from other messages of the channel (the tracker records them). The user's own permission applies.

    The project must be the one the user named in this chat (code checks the user wrote the channel's name; a call
    with a channel the user did not write saves nothing). When the user did not say which project (a customer or product name
    can fit several channels), ask them first, listing the matching projects from list_my_projects; never choose one
    yourself. Find the item with get_project_status and pass its exact name (or id) as item.

    One item (update, add, close, cancel, delete, reopen) has no confirmation step: once the user has named the
    project (in a message or a question-box answer), call it at once with the item's exact name or id and report what
    was saved; never ask "xác nhận nhé?" yourself first, the user's request is the confirmation. Code changes the item
    only when it is named exactly; otherwise nothing is saved and the answer lists candidates (the closest items of
    that project): ask the user which one (ask_user with them as options) and call again with its id. add creates the
    item and says it is new; when the project already has an item of that name, ask whether to update it or to add
    anyway (force_new=true). When it has close items (candidates), compare by meaning: the same work (the system may
    already have written it from a message) is updated, clearly other work is added with force_new=true. Closed, cancelled or deleted by mistake: reopen.
    To close, cancel or delete several items at once ("hủy 10 việc quá hạn"), pass them all in items (exact names or
    ids from get_project_status) in one call: one preview, one confirmation, one change; call again with the same
    items and confirm=true. When a value
    cannot be applied (an owner not found among the channel's members, an item not found), nothing is saved: tell the
    user and ask, never save the rest without it. Never guess a value the user did not give.

    :param project: Channel ID, project code or channel name of the project
    :param action: update | add | close | cancel | delete | reopen (delete: the item is not real work)
    :param item: The work item's exact name or id (not for add)
    :param items: Several items' exact names or ids, for close / cancel / delete of all of them at once (at most 50)
    :param title: New name (update), or the name of the new item (add)
    :param due: Due date YYYY-MM-DD (empty string clears it)
    :param due_time: Due time HH:MM
    :param start: Start date YYYY-MM-DD, only when the user states it (empty string clears it)
    :param status: todo | doing | blocked | paused | done
    :param progress: Progress 0-100
    :param blocker: What the work waits on (empty string clears it)
    :param owners: Names of the channel members who do it (replaces the owners)
    :param all_members: true when the user gives the work to everyone in the channel ("tất cả thành viên", "cả nhóm",
        "mọi người"): the owners are worked out the way the tracker does (the members but the user who asks, the
        channel owner, managers and system admins; every member when that leaves nobody). Do not list names for it.
    :param confirm: true only after the user agreed to the preview of several items (items)
    :param force_new: add even though the project has an item of that name or a close one (the user said it is new,
        or the close items are clearly other work)
    :return: What was changed, or what is still needed
    """
    from open_webui.tracker.config import TRACKER_ENABLE_CHANNEL_EDITS, TRACKER_ENABLE_CHAT_EDITS

    in_channel = str(__chat_id__ or '').startswith(CHANNEL_CHAT_ID_PREFIX)
    if in_channel and not TRACKER_ENABLE_CHANNEL_EDITS:
        return _answer(error='Trong kênh không dùng tool này: hệ thống tự ghi việc từ tin nhắn. Chỉ xác nhận ngắn sẽ ghi gì.')
    if not in_channel and not TRACKER_ENABLE_CHAT_EDITS:
        return _answer(
            error='Tạm tắt tạo, sửa, đóng, hủy, xóa và mở lại đầu việc từ chat ngoài vào kênh. '
                  'Chưa lưu thay đổi nào. Hãy thao tác trực tiếp trong kênh hoặc trang tiến độ dự án.',
            code='project_chat_edits_disabled',
        )

    from open_webui.models.users import Users
    from open_webui.tracker import edits
    from open_webui.tracker.people import channel_people, match_person

    if not __user__:
        return _answer(error='User context not available')

    async def tag(key: str, status: str, text: str) -> None:
        # In a channel the asking message is tagged with what was saved or is still waiting (tracker.chat_edits);
        # the tracker skips a tagged message, so the change is never written twice.
        if in_channel:
            from open_webui.tracker import chat_edits

            await chat_edits.note(match.id, __message_id__, __user__.get('id'), key, status, text)

    async def ask_back(what: str, **answer) -> str:
        # Nothing saved because the user is asked first (which item, who, new or not): the asking message is tagged
        # as waiting, so the tracker does not write it meanwhile (it did, and changed the item the user was still
        # choosing about: "123", 18/12/2026). The answer, when the user gives it, is saved by this tool.
        await tag(f'hoi:{kind}:{normalize_key(item or title or "")}', 'cho_xac_nhan', what)
        return _answer(**answer)

    kind = WRITE_ACTIONS.get(str(action or '').strip().lower())
    if kind is None:
        return _answer(error='action must be one of: ' + ', '.join(WRITE_ACTIONS))
    origin = edits.ORIGIN.set(_origin(in_channel, __chat_id__, __files__))
    try:
        match, error = await _resolve_project(project, __user__.get('id'), __chat_id__, item or title or '')
        if error:
            return error
        from open_webui.tracker import projects

        if not in_channel and not named_by_user(match, await user_evidence(__messages__, __files__, __chat_id__),
                                                (await projects.codes_of([match.id])).get(match.id)):
            return _answer(error='Chưa lưu gì: người dùng chưa nêu kênh (dự án). Bắt buộc người dùng tự nêu tên kênh hoặc mã dự án; '
                                 'không tự chọn kênh. Hỏi lại việc này thuộc kênh nào (bằng ask_user với các kênh gợi '
                                 'ý làm lựa chọn, hoặc hỏi trong câu trả lời), rồi gọi lại khi người dùng đã chọn hay '
                                 'viết tên kênh.',
                           code='project_not_named',
                           channels_with_item=await _channels_with_item(item or title or '', __user__.get('id'), __chat_id__))
        user = await Users.get_user_by_id(__user__.get('id'))
        row = await Trackers.get_state(match.id)
        state = load_state(row.state if row else None)

        given = {'ten': title, 'bat_dau': start, 'han': due, 'han_gio': due_time, 'trang_thai': STATUS_IN.get(str(status or '').lower(), status),
                 'tien_do': progress, 'vuong_mac': blocker}
        fields = edits.clean_fields({k: v for k, v in given.items() if v is not None and not (k == 'trang_thai' and v == '')})
        if all_members:
            from open_webui.tracker import assign

            everyone = assign.everyone(await assign.build_context(match), {__user__.get('id')})
            if not everyone:
                return await ask_back('hỏi người phụ trách', error='Chưa lưu gì: kênh ' + match.name + ' không có danh sách thành viên để giao cho tất '
                                     'cả. Hỏi người dùng tên người phụ trách.')
            fields.update(await edits.owner_fields(match.id, list(everyone.values())))
        elif owners is not None:
            people = await channel_people(match)
            ids, unknown = [], []
            for name in owners:
                person = match_person(name, people)
                if person:
                    ids.append(person)
                else:
                    unknown.append(name)
            if unknown:
                return await ask_back('hỏi người phụ trách: ' + ', '.join(unknown), error='Chưa lưu gì. Không tìm thấy trong thành viên kênh ' + match.name
                               + ' (hoặc nhiều người trùng tên): ' + ', '.join(unknown)
                               + '. Hỏi lại người dùng: đúng dự án chưa, và người phụ trách là ai trong các thành viên.',
                               members=[p.name for p in people][:40])
            fields.update(await edits.owner_fields(match.id, ids))

        from open_webui.tracker import batch_edits

        if kind == 'them':
            if not fields.get('ten'):
                return _answer(error='Cần tên việc (title) để thêm.')
            if not await edits.can_edit(match, user, 'them', None, fields):
                return _answer(error='Người dùng không có quyền thêm việc trong kênh này.')
            same = batch_edits.exact_items(fields['ten'], state.hang_muc)
            if same and not force_new:
                # Same rule as a list: a "new" item that already exists is asked about, never added twice.
                return await ask_back(f'hỏi thêm mới hay cập nhật «{fields["ten"]}»', needs_choice=True, project=match.name,
                               error=f'Chưa lưu gì: kênh {match.name} đã có việc cùng tên. Hỏi người dùng: cập nhật việc '
                                     'đó (gọi lại action update với item = id) hay vẫn tạo việc mới (force_new=true).',
                               candidates=[batch_edits._brief(i) for i in same[:batch_edits.CANDIDATES]])
            near = [] if force_new else await batch_edits.similar_items(fields['ten'], state.hang_muc)
            if near:
                # The same work may already be there under other words (written by the tracker from a message, or
                # added before): the assistant judges by meaning, code only shows the closest items.
                return await ask_back(f'so với việc gần giống «{fields["ten"]}»', needs_choice=True, project=match.name,
                               error=f'Chưa lưu gì: kênh {match.name} có việc gần giống trong candidates. Cùng một việc '
                                     '(kể cả việc hệ thống đã ghi từ tin nhắn) thì cập nhật việc đó (action update, '
                                     'item = id) với những gì người dùng vừa nêu; rõ là việc khác (khác nội dung, khác '
                                     'mốc, khác người) thì gọi lại add với force_new=true; không rõ thì hỏi người dùng.',
                               candidates=[batch_edits._brief(i) for i in near[:batch_edits.CANDIDATES]])
            key = f'them:{normalize_key(fields["ten"])}'
            edit = await edits.add_item(match.id, fields, user=user, via='chat', chat_id=__chat_id__,
                                        confirmed_new=bool(force_new))
            await tag(key, 'da_luu', edits.describe(edit))
            return _answer(ok=True, project=match.name, done='tạo mới: ' + edits.describe(edit), item_id=edit['item_id'],
                           note='Đã tạo việc mới và thông báo trong kênh.')

        if items and kind in ('dong', 'huy', 'xoa'):
            return await _archive_many(match, state, user, kind, items, confirm, tag, __chat_id__)

        if kind == 'mo_lai':
            pool = [WorkItem.model_validate({**e, 'ten': e.get('ten') or '?'}) for e in (row.archive if row else None) or []
                    if e.get('id')]
        else:
            pool = state.hang_muc
        # Same rule as a list: the item named exactly (its id, its exact name) is changed at once; otherwise nothing
        # is saved and the user chooses among the closest items of this channel.
        exact = batch_edits.exact_items(item or '', pool)
        if len(exact) != 1:
            near = exact or await batch_edits.similar_items(item or '', pool)
            where = 'các việc đã đóng' if kind == 'mo_lai' else 'tiến độ'
            return await ask_back(f'hỏi chọn việc «{item or ""}»', needs_choice=True, project=match.name,
                           error=(f'Chưa lưu gì: {"nhiều việc cùng tên" if exact else "không có việc tên đúng như vậy"} '
                                  f'trong {where} của dự án {match.name}. Hỏi người dùng chọn việc nào trong candidates '
                                  '(bằng ask_user hoặc trong câu trả lời) rồi gọi lại với item = id đã chọn'
                                  + ('' if kind == 'mo_lai' else '; hoặc đó là việc mới (action add)') + '.'),
                           candidates=[batch_edits._brief(i) for i in near[:batch_edits.CANDIDATES]])
        target = {'id': exact[0].id, 'ten': exact[0].ten}
        target_item = next((i for i in state.hang_muc if i.id == target['id']), None)
        if not await edits.can_edit(match, user, kind, target_item, fields if kind == 'sua' else None):
            return _answer(error='Người dùng không có quyền làm thay đổi này trong kênh này.')

        if kind == 'sua':
            if not fields:
                return _answer(error='Không có giá trị nào để sửa.')
            edit = await edits.edit_item(match.id, target['id'], fields, user=user, via='chat', chat_id=__chat_id__)
            if edit is None:
                return _answer(ok=True, note='Việc đã có đúng các giá trị này, không cần sửa.')
            await tag(f'sua:{target["id"]}', 'da_luu', edits.describe(edit))
            note = ('Hạn mới CHƯA áp dụng: việc đã quá hạn nên chờ quản lý kênh duyệt ở mục chờ duyệt; nói rõ điều này với '
                    'người dùng.' if edit.get('cho_duyet') else 'Đã lưu và thông báo trong kênh.')
            return _answer(ok=True, project=match.name, done=edits.describe(edit), note=note)
        key = f'{kind}:{target["id"]}'
        if kind == 'mo_lai':
            edit = await edits.reopen(match.id, target['id'], user=user, via='chat', chat_id=__chat_id__)
            done = [edit] if edit else []
        else:
            done = await edits.archive(match.id, [target['id']], kind, user=user, via='chat', chat_id=__chat_id__)
        if not done:
            return _answer(error='Không làm được (việc có thể vừa được người khác thay đổi).')
        await tag(key, 'da_luu', edits.describe(done[0]))
        return _answer(ok=True, project=match.name, done=edits.describe(done[0]),
                       note='Đã lưu và thông báo trong kênh; mở lại được từ các việc đã đóng nếu nhầm.')
    except edits.EditError as e:
        return _answer(error=str(e))
    except Exception as e:
        log.exception(f'update_project_work error: {e}')
        return _answer(error=str(e))
    finally:
        edits.ORIGIN.reset(origin)


async def update_project_work_batch(
    changes: list[dict],
    confirm: bool = False,
    file: str = '',
    __request__: Request = None,
    __user__: dict = None,
    __chat_id__: str = None,
    __message_id__: str = None,
    __messages__: list = None,
    __files__: list = None,
) -> str:
    """
    Apply many work item changes at once, when the user sends a list of updates (an Excel or CSV file, a Word or PDF
    document, a photo or screenshot of a list, a pasted table) or asks for several changes together. Read every row and pass them all in ONE call (at most 200 rows);
    never call update_project_work once per row.

    Each change is an object:
      project  channel name or id of the project, as the user's file or message writes it: REQUIRED. Never fill
               it in yourself; rows whose channel the user did not give are not saved. In a channel chat it is
               that channel (leave empty or give its name).
      item     exact name or id of the existing work item to change (from the file, or get_project_status)
      new      true when the row is a new work item (then title is its name)
      action   update (default) | add | close | cancel | delete
      title    new name (update with item), or the name of a new item; without item, it names the item to update
      start    YYYY-MM-DD the work starts, only when stated ("" clears it)
      due      YYYY-MM-DD ("" clears it); due_time HH:MM; status todo|doing|blocked|paused|done; progress 0-100;
      blocker  ("" clears it); owners  [names of channel members] (replaces the owners)
      all_members  true when the row gives the work to everyone in the channel (owners worked out like the tracker)
      row      the row's number or label in the file, to report back
      force_new  true when the user said a "new" row that has the same name as an existing item is new anyway

    Two steps. 1) confirm=false: nothing is saved; the answer is the plan, one entry per row: "cap_nhat" (the item was
    found exactly: it will be changed, nothing to ask), "tao_moi" (a new item: it will be created; say so; with viec_gan_giong, the project has close items:
    when one is the same work, the system may already have written it from a message, show it and make that row an
    update of it, item = id),
    "can_chon" (not found exactly, or a new item whose name already exists: similar items of that project are listed
    in ung_vien; ask the user which one, or whether it is new; or several channels share the name given: they are in
    kenh_ung_vien, ask which one and set project to its id), "bo_qua" (not saved, with the reason: no project,
    project not found, no right, bad value...). Show the whole plan in one message, grouped, and ask ONE
    confirmation. 2) After the user agrees: call again with the same rows and confirm=true, setting item to the chosen
    id (or new=true / force_new=true) on the rows the user settled. Every cap_nhat and tao_moi row is saved in one go
    and announced once per channel; rows still can_chon or bo_qua are not saved, report them. Never guess an item or
    a project the user did not give.

    In a channel, when the rows were read from a file posted in the channel, give that file's name in file (as the
    list of the channel's files writes it). The system may have read the file already: its rows that it wrote as
    work items come back as can_chon with those items (also in viec_tu_tep); make each such row an update of its
    item, so nothing is written twice. A file the system has not read yet is then left to these rows only.

    :param changes: The rows, as described above
    :param confirm: false for the plan, true to save after the user confirmed the plan
    :param file: In a channel: the name of the channel file the rows were read from ("" when they were not)
    :return: The plan, or what was saved
    """
    from open_webui.tracker import batch_edits, chat_edits
    from open_webui.tracker.config import TRACKER_ENABLE_CHANNEL_EDITS, TRACKER_ENABLE_CHAT_EDITS

    in_channel = str(__chat_id__ or '').startswith(CHANNEL_CHAT_ID_PREFIX)
    if not (TRACKER_ENABLE_CHANNEL_EDITS if in_channel else TRACKER_ENABLE_CHAT_EDITS):
        return _answer(error='Tạm tắt cập nhật đầu việc từ chat. Chưa lưu thay đổi nào.', code='project_chat_edits_disabled')
    if not __user__:
        return _answer(error='User context not available')
    rows = [r for r in (changes or []) if isinstance(r, dict)]
    if not rows:
        return _answer(error='Không có dòng nào để cập nhật.')
    if len(rows) > batch_edits.MAX_ROWS:
        return _answer(error=f'Tối đa {batch_edits.MAX_ROWS} dòng mỗi lần; chia file làm nhiều lần.')
    from open_webui.tracker import edits

    origin = edits.ORIGIN.set(_origin(in_channel, __chat_id__, __files__))
    try:
        from open_webui.models.users import Users

        user = await Users.get_user_by_id(__user__.get('id'))
        evidence = None if in_channel else await user_evidence(__messages__, __files__, __chat_id__)
        # The file the rows come from, when it was posted in this channel: the tracker reads it too. Already read into
        # items: the rows are matched to those items, never added again. Not read yet: its messages are tagged, so the
        # tracker leaves the file to these rows. Being read right now: nothing is saved until that run ends.
        file_msgs, from_file = [], None
        if in_channel and str(file or '').strip():
            channel = (await _accessible_channels(__user__.get('id'), __chat_id__))[0]
            file_msgs = await chat_edits.file_messages(channel.id, file)
            if not file_msgs:
                return _answer(error=f'Chưa lưu gì: không thấy tệp «{file}» trong kênh. Ghi đúng tên tệp như danh sách '
                                     'tệp của kênh; danh sách không lấy từ tệp của kênh thì để trống file.')
            track = await Trackers.get_state(channel.id)
            watermark = track.watermark if track else 0
            from open_webui.tracker import claims

            held = await claims.of(channel.id, [m.id for m in file_msgs])
            now_ns = time.time_ns()
            unread = [m for m in file_msgs
                      if not left_to_ai(m, held.get(m.id), now_ns) and (m.created_at or 0) > watermark]
            if unread and track and track.lease_until and track.lease_until > time.time_ns():
                return _answer(error='Chưa lưu gì: hệ thống đang đọc kênh, có cả tệp này. Thử lại sau 1-2 phút để '
                                     'không ghi trùng những việc hệ thống vừa đọc từ tệp.')
            from open_webui.tracker import media

            sources = {f'msg:{m.id}' for m in file_msgs} | {
                f'file:{media._file_id(f)}' for m in file_msgs for f in ((m.data or {}).get('files') or [])
                if isinstance(f, dict) and chat_edits._same_file(f, file) and media._file_id(f)
            }
            from_file = [i for i in load_state(track.state if track else None).hang_muc if set(i.nguon or []) & sources]
        planned = await batch_edits.plan(rows, user, __user__.get('id'), __chat_id__, evidence, from_file)
        file_key = f'tep:{normalize_key(file)}'
        file_left = bool(file_msgs) and not from_file  # the tracker has not written this file: it is left to the rows
        counts: dict[str, int] = {}
        for entry in planned:
            counts[entry['ket_qua']] = counts.get(entry['ket_qua'], 0) + 1
        key = batch_edits.key_of(rows)
        here = next((e['_channel'] for e in planned if e.get('_channel')), None)
        if not confirm:
            if in_channel and here is not None:
                await chat_edits.note(here.id, __message_id__, __user__.get('id'), key, chat_edits.WAITING,
                                      f'cập nhật theo danh sách {len(rows)} dòng')
            if file_left:
                await chat_edits.note_messages([m.id for m in file_msgs], file_key, chat_edits.WAITING,
                                               f'trợ lý AI đang tạo việc từ tệp «{file}»')
            return _answer(needs_confirmation=bool(counts.get('cap_nhat') or counts.get('tao_moi')), counts=counts,
                           plan=batch_edits.shown(planned),
                           **({'viec_tu_tep': [batch_edits._brief(i) for i in from_file[:50]]} if from_file else {}),
                           note='Trình bày kế hoạch theo nhóm (cập nhật / tạo mới / cần chọn / bỏ qua) và hỏi người dùng '
                                'xác nhận một lần; với dòng cần chọn, hỏi chọn việc nào trong ung_vien hoặc tạo mới. '
                                'Chỉ khi họ đồng ý mới gọi lại với confirm=true.')
        results = await batch_edits.apply(planned, user, __chat_id__)
        saved = [r['da_lam'] for r in results if 'da_lam' in r]
        if in_channel and here is not None and saved:
            await chat_edits.note(here.id, __message_id__, __user__.get('id'), key, chat_edits.SAVED,
                                  f'cập nhật theo danh sách {len(saved)} việc: ' + '; '.join(saved))
        if file_left and saved:
            await chat_edits.note_messages([m.id for m in file_msgs], file_key, chat_edits.SAVED,
                                           f'trợ lý AI đã tạo việc từ tệp «{file}»: {len(saved)} việc')
        return _answer(ok=True, saved=results, counts=counts,
                       not_saved=[e for e in batch_edits.shown(planned) if e['ket_qua'] in ('can_chon', 'bo_qua')],
                       note='Đã lưu các dòng cập nhật / tạo mới và thông báo một lần mỗi kênh. Báo lại các dòng chưa lưu.')
    except Exception as e:
        log.exception(f'update_project_work_batch error: {e}')
        return _answer(error=str(e))
    finally:
        edits.ORIGIN.reset(origin)
