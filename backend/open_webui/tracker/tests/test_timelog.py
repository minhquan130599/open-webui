"""Time sheets sent as a picture or a spreadsheet: every line is recorded once, for the right person, on its work."""
import asyncio
import json
import uuid
from types import SimpleNamespace

import pytest
import pytest_asyncio

from open_webui.tracker import channel_config, codes, edits, extract, filerows, llm, media, router, team, timelog, timesheet
from open_webui.tracker.tests.test_edits import _channel, _items, _post, _run
from open_webui.tracker.tests.test_timesheet import _user

pytestmark = pytest.mark.asyncio(loop_scope='module')

HEAD = ['Mã dự án', 'Parent Issue', 'Issue: Key and Summary', 'Time entry: User', 'Email', 'Description', 'Working date', 'Effort', 'OT']
WORK, OTHER = 'BHXH24015-359: Bổ sung và tinh chỉnh rules', 'BHXH24015-360: Họp khách hàng'
SHAPE = {'ghi_gio': True, 'dong_du_lieu_dau': 2, 'don_vi': 'gio', 'ma_va_ten': {'cot': 'C', 'ngan_cach': ': '},
         'cot': {'nguoi': 'D', 'email': 'E', 'ngay': 'G', 'gio': 'H', 'ten_viec': 'C', 'noi_dung': 'F', 'ot': 'I'}}


def _row(user, day, effort, note, work=WORK, ot='FALSE'):
    return ['BHXH24015', 'BHXH24015-58: Cập nhật rules', work, f'{user.name} (NCS.HN.PURPLE)', user.email, note, day, effort, ot]


@pytest_asyncio.fixture(loop_scope='module')
async def owner():
    return await _user('Lan', 'admin')


@pytest.fixture
def model(monkeypatch):
    """The model's answers by what is asked; the prompts seen."""
    said = {'khong_ghi': False, 'seen': []}

    async def answer(messages, **kwargs):
        prompt = messages[-1]['content']
        said['seen'].append(prompt)
        if '"khong_ghi"' in prompt:
            return json.dumps({'khong_ghi': said['khong_ghi']})
        if 'File bảng tính' in prompt and '"ma_va_ten"' in prompt:
            return json.dumps(said.get('shape', SHAPE))
        if 'Các ô của cột' in prompt:
            return json.dumps({'khac': said['khac']})
        if 'Các ô của một bảng ghi giờ' in prompt:
            return json.dumps({'n1': '2026-11-27', 'g1': 7.5})
        return '{}'

    monkeypatch.setattr(llm, 'generate_text', answer)
    monkeypatch.setattr(extract, 'STORE_TABLE_ANSWERS', False)
    extract._table_answers.clear()
    return said


async def _join(channel, *users):
    from open_webui.models.access_grants import AccessGrants

    await AccessGrants.set_access_grants('channel', channel.id, [
        {'principal_type': 'user', 'principal_id': u.id, 'permission': 'read'} for u in users])


async def _send(channel, user, rows, monkeypatch, text='log work tháng 11', name='log.xlsx'):
    """A message with a file whose sheet has these rows, and the tracker's run over it. Returns the message id."""
    from open_webui.models.files import FileForm, Files
    from open_webui.models.messages import MessageForm, Messages
    from open_webui.tracker.models import Trackers

    file_id = str(uuid.uuid4())
    await Files.insert_new_file(user.id, FileForm(id=file_id, filename=name, path='', data={}, meta={}))
    sheets = [{'name': 'T11', 'rows': [HEAD, *rows]}]

    readings[file_id] = sheets
    message = await Messages.insert_new_message(MessageForm(
        content=text, data={'files': [{'id': file_id, 'type': 'file', 'name': name}]}), channel.id, user.id)
    await Trackers.mark_dirty(channel.id)
    await _run(channel.id, {}, monkeypatch)
    return message.id


readings: dict = {}
real_attachments = media.summarize_attachments


@pytest.fixture(autouse=True)
def files(monkeypatch):
    async def attachments(channel_id, message, skip=frozenset()):
        found = [f['id'] for f in (message.data or {}).get('files') or []]
        out = []
        for file_id in found:
            hours, columns, logs = await timelog.read_sheets('log.xlsx', readings[file_id], '2026-12-01')
            result = {'kind': 'table', 'items': [], 'report': {}, 'gio': hours, 'file_id': file_id, 'name': 'log.xlsx',
                      'cache_id': f'tasks:{file_id}'}
            out.append(result)
        return media.AttachmentResult(lines=['Bảng ghi giờ'], pending=False, extractions=out)

    monkeypatch.setattr(media, 'summarize_attachments', attachments)


async def _entries(channel) -> list[tuple]:
    known = {c['id']: c['ma'] for c in (await codes.register(channel.id))[0]}
    return sorted((known.get(e['code_id']), e['user_id'], e['ngay'], e['phut'], e['ghi_chu'])
                  for e in await timesheet.listed('2026-01-01', '2027-12-31', channel_id=channel.id))


async def test_a_time_sheet_is_recorded_once_on_its_work(owner, monkeypatch, model):
    from open_webui.tracker import files_admin

    channel, nhat = await _channel(owner), await _user('Nguyễn Minh Nhật')
    await _join(channel, nhat)
    rows = [_row(nhat, '2026-11-27', '8', 'review lại cpm'), _row(nhat, '2026-11-30', '6', 'làm lab'),
            _row(nhat, '2026-11-30', '2', 'họp', OTHER, 'TRUE'), ['Tổng', '', '', '', '', '', '', '16', '']]
    first = await _send(channel, owner, rows, monkeypatch)
    items = await _items(channel.id)
    assert {i['ma_viec']: (i['ten'], i['trang_thai'], i['phu_trach']) for i in items.values()} == {
        'BHXH24015-359': ('Bổ sung và tinh chỉnh rules', 'dang_lam', ['Nguyễn Minh Nhật']),
        'BHXH24015-360': ('Họp khách hàng', 'dang_lam', ['Nguyễn Minh Nhật'])}
    expected = [('BHXH24015-359', nhat.id, '2026-11-27', 480, 'review lại cpm'), ('BHXH24015-359', nhat.id, '2026-11-30', 360, 'làm lab'),
                ('BHXH24015-360', nhat.id, '2026-11-30', 120, 'họp (OT)')]
    assert await _entries(channel) == expected

    # Sent again, or the channel read again from its first message: nothing twice, on the same work.
    second = await _send(channel, owner, rows, monkeypatch)
    assert await _entries(channel) == expected and len(await _items(channel.id)) == 2
    await files_admin.rebuild_channel(channel.id)
    for _ in range(3):
        await _run(channel.id, {}, monkeypatch)
    assert await _entries(channel) == expected
    assert {i['ma_viec'] for i in (await _items(channel.id)).values()} == {'BHXH24015-359', 'BHXH24015-360'}

    # A corrected sheet changes its line; a line changed or deleted by hand is left as people put it.
    entries = {e['ghi_chu']: e for e in await timesheet.listed('2026-01-01', '2027-12-31', channel_id=channel.id)}
    await timesheet.change(entries['làm lab']['id'], {'phut': 300}, by=owner.id)
    await timesheet.remove(entries['họp (OT)']['id'], by=owner.id)
    await files_admin.rebuild_channel(channel.id)
    for _ in range(3):
        await _run(channel.id, {}, monkeypatch)
    assert [e[3] for e in await _entries(channel)] == [480, 300]
    third = await _send(channel, owner, [_row(nhat, '2026-11-27', '7', 'review lại cpm'), rows[1]], monkeypatch)
    assert [e[3] for e in await _entries(channel)] == [420, 300]

    # The messages deleted: what was only read from them goes, what people changed stays.
    from open_webui.models.messages import Messages
    from open_webui.tracker import hooks

    for message_id in (first, second, third):
        message = await Messages.get_message_by_id(message_id)
        await Messages.delete_message_by_id(message_id)
        await hooks.on_message_deleted(message)
    await _run(channel.id, {}, monkeypatch)
    assert [e[3] for e in await _entries(channel)] == [300]


async def test_hours_go_to_the_work_there_is_and_change_nothing_else(owner, monkeypatch, model):
    channel, nhat = await _channel(owner), await _user('Nhật Nam')
    await _join(channel, nhat)
    await _post(channel.id, owner.id, 'BHXH24015-359 bổ sung rules, xong 40%; viết tài liệu')
    await _run(channel.id, {'hang_muc_moi': [
        {'ten': 'Bổ sung rules', 'ma': 'BHXH24015-359', 'tien_do': 40, 'trang_thai': 'dang_lam', 'nguon': ['m1']},
        {'ten': 'Viết tài liệu', 'nguon': ['m1']}]}, monkeypatch)
    before = await _items(channel.id)

    async def choose(channel_name, name, kind, rows, items, *args):
        assert [r['ten'] for r in rows] == ['Soạn tài liệu']  # the one with a known code is not asked about
        return [{'refs': {'f1': rows[0]}, 'answer': {}, 'decided': {'f1': ('existing', before['Viết tài liệu']['id'])}}]

    monkeypatch.setattr(filerows, 'choose_rows', choose)
    await _send(channel, owner, [_row(nhat, '2026-11-27', '8', 'a'), _row(nhat, 'Nov 27, 2026', '7:30', 'b', 'Soạn tài liệu')], monkeypatch)
    after = await _items(channel.id)
    assert {k: (v['trang_thai'], v['tien_do'], v['phu_trach']) for k, v in after.items()} == {
        k: (v['trang_thai'], v['tien_do'], v['phu_trach']) for k, v in before.items()}
    assert {(e[0], e[3]) for e in await _entries(channel)} == {('BHXH24015-359', 480), (before['Viết tài liệu']['ma_viec'], 450)}


async def test_lines_that_cannot_be_recorded_are_told(owner, monkeypatch, model):
    from open_webui.tracker.models import Trackers

    channel, nhat, hoa, stranger = await _channel(owner), await _user('Trần Nhật'), await _user('Hoa'), await _user('Người Lạ')
    await _join(channel, nhat, hoa)
    # A member records their own hours, not another's; the work of the other lines is still followed.
    await _send(channel, nhat, [
        _row(nhat, '2026-11-27', '8', 'a'), _row(hoa, '2026-11-27', '8', 'b', OTHER), _row(stranger, '2026-11-27', '8', 'c', OTHER),
        _row(nhat, '', '8', 'd'), _row(nhat, '2099-01-01', '8', 'e')], monkeypatch)
    assert [e[1:4] for e in await _entries(channel)] == [(nhat.id, '2026-11-27', 480)]
    assert {i['ma_viec'] for i in (await _items(channel.id)).values()} == {'BHXH24015-359', 'BHXH24015-360'}
    waiting = (await Trackers.get_state(channel.id)).state['cho_xac_nhan']
    told = waiting[0]['ly_do']
    assert len(waiting) == 1 and all(w in told for w in ('không có quyền', 'Người Lạ', 'không đọc được ngày', 'ngày chưa tới'))

    # Said to be an example: nothing is recorded.
    model['khong_ghi'] = True
    await _send(channel, nhat, [_row(nhat, '2026-11-28', '8', 'mẫu')], monkeypatch, 'bảng mẫu thôi nhé')
    assert len(await _entries(channel)) == 1


async def test_the_lines_of_a_picture_are_checked_against_its_text(monkeypatch):
    text = ('Mã dự án | Issue | User | Working date | Effort\n'
            'BHXH24015 | BHXH24015-359: Bổ sung rules | Nguyễn Minh Nhật | Nov 27, 2026 | 8\n'
            'BHXH24015 | BHXH24015-359: Bổ sung rules | Nguyễn Minh Nhật | | 6')
    line = {'nguoi': 'Nguyễn Minh Nhật', 'ngay_goc': 'Nov 27, 2026', 'ngay': '2026-11-27', 'gio_goc': '8', 'gio': 8,
            'ma_viec': 'BHXH24015-359', 'ten_viec': 'Bổ sung rules', 'noi_dung': 'review'}

    async def answer(messages, **kwargs):
        if 'Chép lại MỌI dòng' in messages[-1]['content']:
            return json.dumps({'dong': [line, {**line, 'ngay_goc': 'Nov 28, 2026', 'ngay': '2026-11-28', 'gio': 6, 'gio_goc': '6'},
                                        {**line, 'nguoi': 'Ai Đó', 'gio_goc': '9', 'gio': 9, 'ma_viec': 'X-1'}]})
        return json.dumps({'ghi_gio': 'Working date' in messages[-1]['content']})

    monkeypatch.setattr(llm, 'generate_text', answer)
    found = await timelog.read_text('anh.png', text, '2026-12-01')
    assert [(d['nguoi'], d['ngay'], d['phut'], d['ma']) for d in found['dong']] == [
        ('Nguyễn Minh Nhật', '2026-11-27', 480, 'BHXH24015-359'), ('Nguyễn Minh Nhật', None, 360, 'BHXH24015-359'),
        ('', '2026-11-27', None, None)]
    assert found['viec'][0] == {'khoa': 'ma:bhxh24015-359', 'ma': 'BHXH24015-359', 'ten': 'Bổ sung rules'}
    assert await timelog.read_text('bien ban.docx', 'Biên bản họp', '2026-12-01') is None


async def test_the_code_written_with_the_name_in_a_list_of_work(model, monkeypatch):
    model['shape'] = {'ghi_gio': False, 'cot': {}, 'ma_va_ten': {'cot': 'B', 'ngan_cach': ': ', 'dong_khac': [4]}}
    meeting = 'Họp khách hàng: chốt phạm vi'
    sheets = [{'name': 'KH', 'rows': [['STT', 'Việc'], ['1', 'AB-12: Khảo sát'], ['2', 'Nghiệm thu'], ['3', meeting]]}]
    hours, columns, logs = await timelog.read_sheets('kh.xlsx', sheets, '2026-12-01')
    assert (hours['dong'], columns, logs) == ([], {'KH': ('B', ': ', {meeting})}, {})
    assert len(model['seen']) == 1  # the whole sheet, in one question
    result = {'items': [{'ten': 'AB-12: Khảo sát', 'khoa': 'table:KH:2#1', 'dong': 2}, {'ten': 'Nghiệm thu', 'khoa': 'table:KH:3#1', 'dong': 3},
                        {'ten': meeting, 'khoa': 'table:KH:4#1', 'dong': 4}]}
    timelog.put_codes(result, sheets, columns)
    assert [(i['ten'], i.get('ma_viec')) for i in result['items']] == [('Khảo sát', 'AB-12'), ('Nghiệm thu', None), (meeting, None)]

    # Too long to be shown whole: the cells of that column are asked about, each different one once.
    monkeypatch.setattr(timelog, 'SHEET_CHARS', 60)
    extract._table_answers.clear()
    model['khac'] = [2]
    _, columns, _ = await timelog.read_sheets('kh.xlsx', sheets, '2026-12-01')
    assert columns['KH'][2] == {meeting} and len(model['seen']) == 3


async def test_hours_already_there_and_two_lines_of_one_day(owner, monkeypatch, model):
    """What the person had recorded by hand is the sheet's line; a work done twice a day keeps both lines."""
    from open_webui.models.messages import Messages

    channel, nhat = await _channel(owner), await _user('Nhật Hạ')
    await _join(channel, nhat)
    await _post(channel.id, owner.id, 'BHXH24015-359 bổ sung rules')
    await _run(channel.id, {'hang_muc_moi': [{'ten': 'Bổ sung rules', 'ma': 'BHXH24015-359', 'nguon': ['m1']}]}, monkeypatch)
    code = (await codes.register(channel.id))[0][0]['id']
    await timesheet.add(channel.id, code, nhat.id, '2026-11-27', 240, 'ghi tay', by=nhat.id)
    await timesheet.add(channel.id, code, nhat.id, '2026-11-28', 60, 'review', by=nhat.id)
    rows = [_row(nhat, '2026-11-27', '4', 'sáng'), _row(nhat, '2026-11-27', '4', 'chiều'), _row(nhat, '2026-11-28', '3', 'review'),
            _row(nhat, '2026-11-29', '20', 'x'), _row(nhat, '2026-11-29', '6', 'y')]
    await _send(channel, owner, rows, monkeypatch)
    assert [(e[2], e[3], e[4]) for e in await _entries(channel)] == [
        ('2026-11-27', 240, 'chiều'), ('2026-11-27', 240, 'ghi tay'), ('2026-11-28', 60, 'review'), ('2026-11-29', 1200, 'x')]
    told = [m.content for m in await Messages.get_messages_by_channel_id(channel.id, 0, 20) if '⏱️' in (m.content or '')]
    assert len(told) == 1 and all(w in told[0] for w in ('ghi 2 dòng, 24 giờ', '1 dòng đã có sẵn', '1 dòng khác', 'quá 24 giờ')), told


async def test_hours_follow_work_merged_during_a_rebuild(owner, monkeypatch, model):
    from open_webui.tracker import files_admin

    channel, nhat = await _channel(owner), await _user('Nhật Thu')
    await _join(channel, nhat)
    await _send(channel, owner, [_row(nhat, '2026-11-27', '8', 'a', 'Soạn báo cáo')], monkeypatch)
    old = (await _items(channel.id))['Soạn báo cáo']
    await _post(channel.id, owner.id, 'làm báo cáo tháng, trùng việc soạn báo cáo')
    await _run(channel.id, {'hang_muc_moi': [{'ten': 'Báo cáo tháng', 'nguon': ['m1']}]}, monkeypatch)
    kept = (await _items(channel.id))['Báo cáo tháng']
    await _post(channel.id, owner.id, 'gộp hai việc báo cáo')
    await _run(channel.id, {'gop': [{'vao': kept['id'], 'tu': [old['id']], 'nguon': ['m1']}]}, monkeypatch)
    assert [e[3] for e in await _entries(channel)] == [480] and list(await _items(channel.id)) == ['Báo cáo tháng']
    await files_admin.rebuild_channel(channel.id)
    for _ in range(3):
        await _run(channel.id, {}, monkeypatch)
    assert [e[3] for e in await _entries(channel)] == [480]


async def test_a_real_spreadsheet_and_a_picture_reach_the_hours(owner, monkeypatch, model, tmp_path):
    import datetime as dt

    import openpyxl
    from PIL import Image

    nhat = SimpleNamespace(name='Nguyễn Minh Nhật', email='nhat@test.local')
    book = openpyxl.Workbook()
    book.active.title = 'T11'
    for row in (HEAD, _row(nhat, dt.datetime(2026, 11, 27), 8, 'a', ot=False), _row(nhat, dt.datetime(2026, 11, 30), 6.5, 'b', ot=True)):
        book.active.append(row)
    path = tmp_path / 'log.xlsx'
    book.save(path)
    result = await media._extract(SimpleNamespace(path=str(path), filename='log.xlsx', meta={}, data={}), 'log.xlsx')
    assert [(d['email'], d['ngay'], d['phut'], d['ma'], d['ot']) for d in result['gio']['dong']] == [
        ('nhat@test.local', '2026-11-27', 480, 'BHXH24015-359', False), ('nhat@test.local', '2026-11-30', 390, 'BHXH24015-359', True)]
    assert result['items'] == [] and '2 dòng' in media._extraction_line('log.xlsx', result)

    text = 'Issue | User | Working date | Effort\nBHXH24015-359: Bổ sung rules | Nguyễn Minh Nhật | Nov 27, 2026 | 8'

    async def answer(messages, **kwargs):
        asked = messages[-1]['content']
        if isinstance(asked, list):
            return text
        if 'Chép lại MỌI dòng' in asked:
            return json.dumps({'dong': [{'nguoi': 'Nguyễn Minh Nhật', 'ngay_goc': 'Nov 27, 2026', 'ngay': '2026-11-27', 'gio_goc': '8',
                                         'gio': 8, 'ma_viec': 'BHXH24015-359', 'ten_viec': 'Bổ sung rules'}]})
        return json.dumps({'ghi_gio': True})

    monkeypatch.setattr(llm, 'generate_text', answer)
    picture = tmp_path / 'anh.png'
    Image.new('RGB', (40, 40)).save(picture)
    read = await media._image_extraction('-', SimpleNamespace(id=str(uuid.uuid4()), path=str(picture)), 'anh.png', uuid.uuid4().hex)
    assert [(d['ngay'], d['phut'], d['ma']) for d in read['gio']['dong']] == [('2026-11-27', 480, 'BHXH24015-359')]


async def test_a_picture_of_hours_of_someone_outside_the_channel_still_gives_its_work(owner, monkeypatch, model, tmp_path):
    """test123: a picture of 14 lines of one person who is not in the channel gave nothing at all."""
    from PIL import Image

    from open_webui.models.files import FileForm, Files
    from open_webui.models.messages import MessageForm, Messages
    from open_webui.tracker.models import Trackers

    channel = await _channel(owner)
    text = ('Issue | User | Email | Working date | Effort\nBHXH24015-359: Bổ sung rules | Nguyễn Minh Nhật (PURPLE) | nhat@x.vn | Nov 27, 2026 | 8'
            '\nBHXH24015-359: Bổ sung rules | Nguyễn Minh Nhật | nhat@x.vn | Nov 28, 2026 | 8')

    async def answer(messages, **kwargs):
        asked = messages[-1]['content']
        if isinstance(asked, list):
            return text
        if 'Chép lại MỌI dòng' in asked:
            return json.dumps({'dong': [
                {'nguoi': name, 'email': 'nhat@x.vn', 'ngay_goc': f'Nov {day}, 2026', 'ngay': f'2026-11-{day}', 'gio_goc': '8', 'gio': 8,
                 'ma_viec': 'BHXH24015-359', 'ten_viec': 'Bổ sung rules'}
                for name, day in (('Nguyễn Minh Nhật (PURPLE)', 27), ('Nguyễn Minh Nhật', 28))]})
        return json.dumps({'ghi_gio': True, 'khong_ghi': False})

    monkeypatch.setattr(llm, 'generate_text', answer)
    monkeypatch.setattr(media, 'summarize_attachments', real_attachments)
    picture, file_id = tmp_path / 'anh.png', str(uuid.uuid4())
    Image.new('RGB', (40, 41)).save(picture)
    await Files.insert_new_file(owner.id, FileForm(
        id=file_id, filename='anh.png', path=str(picture), data={}, meta={'content_type': 'image/png', 'file_hash': file_id}))
    await Messages.insert_new_message(MessageForm(content='danh sách việc dự án', data={
        'files': [{'id': file_id, 'type': 'file', 'name': 'anh.png', 'content_type': 'image/png'}]}), channel.id, owner.id)
    await Trackers.mark_dirty(channel.id)
    await _run(channel.id, {}, monkeypatch)
    items = list((await _items(channel.id)).values())
    assert [(i['ma_viec'], i['ten'], i['trang_thai']) for i in items] == [('BHXH24015-359', 'Bổ sung rules', 'dang_lam')]
    assert items[0]['phu_trach'] == ['Nguyễn Minh Nhật (PURPLE)']  # one e-mail: one person, not two
    waiting = (await Trackers.get_state(channel.id)).state['cho_xac_nhan']
    assert len(waiting) == 1 and 'không phải thành viên kênh' in waiting[0]['ly_do'] and await _entries(channel) == []
    assert waiting[0]['ten'].startswith('Ghi giờ từ tệp anh.png') and '2 dòng, 16 giờ' in waiting[0]['ten']

    # Approved: the hours are recorded for that person, who has no account and joins nothing; no work is added.
    assert await edits.resolve_pending(channel.id, waiting[0]['id'], True, user=owner) == ''
    who = 'ngoai:nhat@x.vn'
    expected = [('BHXH24015-359', who, '2026-11-27', 480, ''), ('BHXH24015-359', who, '2026-11-28', 480, '')]
    assert await _entries(channel) == expected and len(await _items(channel.id)) == 1
    assert (await Trackers.get_state(channel.id)).state['cho_xac_nhan'] == []
    assert await team.distinct_names([who], channel.id) == {who: 'Nguyễn Minh Nhật'}
    told = [m.content for m in await Messages.get_messages_by_channel_id(channel.id, 0, 20) if '⏱️' in (m.content or '')]
    assert len(told) == 1 and 'Nguyễn Minh Nhật («anh.png»): ghi 2 dòng, 16 giờ' in told[0]


async def test_hours_waiting_are_recorded_when_approved(owner, monkeypatch, model):
    from open_webui.tracker import files_admin
    from open_webui.tracker.models import Trackers

    channel, nhat, stranger = await _channel(owner), await _user('Trần Bình'), await _user('Người Ngoài')
    outsider = SimpleNamespace(name='Chưa Có Tài Khoản', email=f'{uuid.uuid4().hex}@x.vn')
    await _join(channel, nhat)
    rows = [_row(stranger, '2026-11-27', '8', 'a'), _row(outsider, '2026-11-27', '7', 'b'), _row(outsider, '', '8', 'c')]

    async def waiting():
        return (await Trackers.get_state(channel.id)).state['cho_xac_nhan']

    async def again():
        await files_admin.rebuild_channel(channel.id)
        for _ in range(3):
            await _run(channel.id, {}, monkeypatch)

    await _send(channel, nhat, rows, monkeypatch)
    entry = (await waiting())[0]
    assert len(entry['gio_cho']['dong']) == 2 and 'không đọc được ngày' in entry['ly_do']
    await again()
    entry, = await waiting()  # still asked, once

    from open_webui.tracker import tools

    async def ask(user, person, **kw):
        return json.loads(await tools.get_project_timesheet(person=person, __user__={'id': user.id}, **kw))

    told = await ask(owner, outsider.email, project=channel.id)
    assert told['total_minutes'] == 0 and [w['time'] for w in told['waiting_for_approval']] == ['7h']
    with pytest.raises(edits.EditError):
        await edits.resolve_pending(channel.id, entry['id'], True, user=nhat)
    assert len(await waiting()) == 1 and await _entries(channel) == []

    results = await asyncio.gather(*(edits.resolve_pending(channel.id, entry['id'], True, user=owner) for _ in range(2)))
    assert sorted(results, key=str) == ['', None]
    outside = timesheet.outside_id(outsider.name, outsider.email)
    expected = {(stranger.id, 480), (outside, 420)}
    assert {(e[1], e[3]) for e in await _entries(channel)} == expected and len(await _entries(channel)) == 2
    # Asked by name alone: found in every project the asker may see, whatever the week; not by a plain member.
    for person in ('chưa có tài khoản', outsider.email):
        told = await ask(owner, person)
        assert ({p['person'] for p in told['by_person']}, told['from']) == ({outsider.name}, '2026-11-27'), told
        assert channel.name in {p['project'] for p in told['by_project']}
    assert (await ask(owner, 'chưa có tài khoản', project=channel.id, date_from='10/2026', date_to='10/2026'))['total_minutes'] == 0
    told = await ask(nhat, 'chưa có tài khoản')
    assert told['by_person'] == [] and 'chỉ xem được giờ của mình' in ' '.join(told['notes'])
    works = set(await _items(channel.id))
    await again()  # neither asked nor recorded again
    assert await waiting() == [] and set(await _items(channel.id)) == works
    assert {(e[1], e[3]) for e in await _entries(channel)} == expected and len(await _entries(channel)) == 2

    # The person gets an account in the channel: the same lines sent again are theirs, not doubled.
    member = await _user(outsider.name)
    await _join(channel, nhat, member)
    row = _row(outsider, '2026-11-27', '7', 'b')
    row[4] = member.email
    monkeypatch.setattr(timesheet, 'outside_id', lambda name, email: outside)
    await _send(channel, owner, [row], monkeypatch)
    assert {(e[1], e[3]) for e in await _entries(channel)} == {(stranger.id, 480), (member.id, 420)}

    # Left out: nothing recorded, not asked again.
    await _send(channel, nhat, [_row(stranger, '2026-11-28', '8', 'd')], monkeypatch)
    entry, = await waiting()
    assert await edits.resolve_pending(channel.id, entry['id'], False, user=owner) == ''
    await again()
    assert await waiting() == [] and len(await _entries(channel)) == 2
