"""Hours typed in a message: in the timesheet, on the work the message names, not among the work's details."""
import json
import uuid

import pytest
import pytest_asyncio

from open_webui.tracker import channel_config, edits, extract, filerows, llm, projects, timelog, timesheet
from open_webui.tracker.schema import StateDelta
from open_webui.tracker.tests.test_edits import _channel, _items, _post
from open_webui.tracker.tests.test_edits import _run as _run_channel
from open_webui.tracker.tests.test_timelog import _entries, _join
from open_webui.tracker.tests.test_timesheet import _user

pytestmark = [pytest.mark.asyncio(loop_scope='module'), pytest.mark.hours_in_messages]


@pytest_asyncio.fixture(loop_scope='module')
async def owner():
    return await _user('Lan', 'admin')


@pytest.fixture
def model(monkeypatch):
    """The reader's answer: {words of a message: its lines}; the prompts seen, also those of the update."""
    said = {'lines': {}, 'seen': [], 'update': []}

    async def answer(messages, **kwargs):
        prompt = messages[-1]['content']
        said['seen'].append(prompt)
        if 'Người ta báo giờ làm ngay trong tin' not in prompt:
            return '{}'
        shown = prompt.split('TIN NHẮN:\n')[1].split('</du_lieu>')[0]
        out = []
        for part in shown.split('\n[m')[0:] if shown.startswith('[m') else []:
            ref = 'm' + part.removeprefix('[m').split(']')[0]
            for words, lines in said['lines'].items():
                if words in part:
                    out += [{'tin': ref, **line} for line in lines]
        return json.dumps({'dong': out})

    monkeypatch.setattr(llm, 'generate_text', answer)
    return said


def _line(gio_goc, gio, ngay_goc=None, ngay=None, ma=None, ten=None, noi_dung='', nguoi=None):
    return {'nguoi': nguoi, 'ngay_goc': ngay_goc, 'ngay': ngay, 'gio_goc': gio_goc, 'gio': gio, 'ma_viec': ma, 'ten_viec': ten,
            'noi_dung': noi_dung, 'ot': False}


@pytest.fixture
def day(monkeypatch):
    """Messages are sent on 29/12/2026, whatever the day of the test."""
    from open_webui.tracker import service

    real = service.format_time
    monkeypatch.setattr(service, 'format_time', lambda ns, tz: '2026-12-29 09:00' + real(ns, tz)[16:])
    monkeypatch.setattr(edits, 'today', lambda: '2026-12-29')


async def _run(channel, delta, monkeypatch, model=None):
    await _run_channel(channel.id, delta, monkeypatch)


async def _pm_list(owner, monkeypatch, *people):
    channel = await _channel(owner)
    await _join(channel, *people)
    code = f'KT{uuid.uuid4().hex[:4].upper()}'
    await projects.set_code(channel.id, code)
    await _post(channel.id, owner.id, f'{code}_004 Cấu hình cảnh báo tấn công; {code}_005 Viết báo cáo')
    await _run(channel, {'hang_muc_moi': [
        {'ten': 'Cấu hình cảnh báo tấn công', 'ma': f'{code}_004', 'nguon': ['m1']},
        {'ten': 'Viết báo cáo', 'ma': f'{code}_005', 'nguon': ['m1']}]}, monkeypatch)
    return channel, code


async def test_typed_hours_are_recorded_for_the_person_named(owner, monkeypatch, model, day):
    binh = await _user('Lê Văn Bình')
    channel, code = await _pm_list(owner, monkeypatch, binh)
    text = f'ngày 29/12 cập nhật đầu việc {code}_004 Cấu hình cảnh báo tấn công\nLê văn bình: viết 5 rule thời gian 1 giờ'
    model['lines'] = {'viết 5 rule': [_line('1 giờ', 1, '29/12', '2026-12-29', f'{code}_004', 'Cấu hình cảnh báo tấn công',
                                           'viết 5 rule', 'Lê văn bình')]}
    seen = []

    async def update(messages, **kwargs):
        seen.append(messages[-1]['content'])
        return StateDelta()

    await _post(channel.id, owner.id, text)
    from open_webui.tracker import service

    real = service.build_update_messages
    monkeypatch.setattr(service, 'build_update_messages', lambda *a, **k: seen.append(str(real(*a, **k)[0])) or real(*a, **k))
    await _run(channel, {}, monkeypatch)
    assert await _entries(channel) == [(f'{code}_004', binh.id, '2026-12-29', 60, 'viết 5 rule')]
    assert len(await _items(channel.id)) == 2 and f'{code}_004 | Cấu hình cảnh báo tấn công' in model['seen'][-1]
    assert 'giờ làm báo trong tin này (1 giờ ngày 29/12) được ghi riêng' in seen[0]
    from open_webui.tracker.models import Trackers

    assert (await Trackers.get_state(channel.id)).state['cho_xac_nhan'] == []  # its lines are its outcome


async def test_one_message_of_several_lines_edited_then_deleted(owner, monkeypatch, model, day):
    from open_webui.models.messages import MessageForm, Messages
    from open_webui.tracker import hooks
    from open_webui.tracker.models import Trackers

    an = await _user('Trần An')
    channel, code = await _pm_list(owner, monkeypatch, an)
    model['lines'] = {'lần một': [_line('2h', 2, '28/12', '2026-12-28', f'{code}_004', None, 'viết luật'),
                                  _line('30 phút', 0.5, '29/12', '2026-12-29', f'{code}_004', None, 'thử luật'),
                                  _line('30 phút', 0.5, '29/12', '2026-12-29', code, 'Viết báo cáo', 'mở đầu')]}
    model['lines']['báo thêm'] = [_line('30 phút', 0.5, None, None, f'{code}_004', None, 'sửa luật')]

    async def choose(channel_name, name, kind, rows, items, *args):
        assert [(r['ten'], r['ma']) for r in rows] == [('Viết báo cáo', None)]  # the project's code is no work's code
        found = next(i.id for i in items if i.ten == 'Viết báo cáo')
        return [{'refs': {'f1': rows[0]}, 'answer': {}, 'decided': {'f1': ('existing', found)}}]

    monkeypatch.setattr(filerows, 'choose_rows', choose)
    message = await _post(channel.id, an.id, f'lần một 28/12_{code}_004_viết luật_2h\n29/12_{code}_004_thử luật_30 phút\n'
                                             f'29/12_{code}_005_mở đầu_30 phút')
    await _post(channel.id, an.id, f'báo thêm {code}_004 sửa luật 30 phút')
    await _run(channel, {}, monkeypatch)
    # The same work, day and minutes in two messages are two pieces of work.
    assert await _entries(channel) == [
        (f'{code}_004', an.id, '2026-12-28', 120, 'viết luật'), (f'{code}_004', an.id, '2026-12-29', 30, 'sửa luật'),
        (f'{code}_004', an.id, '2026-12-29', 30, 'thử luật'), (f'{code}_005', an.id, '2026-12-29', 30, 'mở đầu')]
    assert [i['ma'] for i in (await _items(channel.id)).values()] == [f'{code}_004', f'{code}_005']

    async def edit(content, lines):
        model['lines'] = {'lần': lines}
        await Messages.update_message_by_id(message.id, MessageForm(content=content))
        await Trackers.mark_dirty(channel.id)
        await _run(channel, {}, monkeypatch)
        return [e for e in await _entries(channel) if e[4] != 'sửa luật']

    three = _line('3h', 3, '28/12', '2026-12-28', f'{code}_004', None, 'viết luật')
    assert await edit(f'lần hai 28/12_{code}_004_viết luật_3h', [three]) == [(f'{code}_004', an.id, '2026-12-28', 180, 'viết luật')]
    assert await edit('lần ba, chưa làm gì', []) == []
    assert len(await edit(f'lần bốn 28/12_{code}_004_viết luật_3h', [three])) == 1

    await Messages.delete_message_by_id(message.id)
    await hooks.on_message_deleted(message)
    await _run(channel, {}, monkeypatch)
    assert [e[4] for e in await _entries(channel)] == ['sửa luật']


async def test_hours_on_work_the_same_message_gives(owner, monkeypatch, model, day):
    """The work a message makes is there when its hours are placed: not made twice."""
    channel = await _channel(owner)
    model['lines'] = {'khảo sát': [_line('4 tiếng', 4, 'hôm nay', '2026-12-29', 'KS-1', 'Khảo sát', 'đi khảo sát')]}
    await _post(channel.id, owner.id, 'thêm việc KS-1 khảo sát, hôm nay đã làm 4 tiếng')
    await _run(channel, {'hang_muc_moi': [{'ten': 'Khảo sát kho', 'ma': 'KS-1', 'nguon': ['m1']}]}, monkeypatch)
    assert list(await _items(channel.id)) == ['Khảo sát kho']
    assert [e[:4] for e in await _entries(channel)] == [('KS-1', owner.id, '2026-12-29', 240)]


async def test_what_cannot_be_recorded_waits(owner, monkeypatch, model, day):
    from open_webui.tracker.models import Trackers

    an, binh = await _user('Trần An'), await _user('Lê Bình')
    channel, code = await _pm_list(owner, monkeypatch, an, binh)
    model['lines'] = {
        'giúp Bình': [_line('2 giờ', 2, None, None, f'{code}_004', None, 'a', 'Lê Bình')],
        'cả tuần': [_line('20 giờ', 20, 'cả tuần', None, f'{code}_004', None, 'b')],
        'không rõ': [_line('5 giờ', 5, None, None, None, None, 'c')],
        'bịa': [_line('7 giờ', 7, None, None, f'{code}_004', None, 'd')]}  # hours the message does not write
    for text in (f'ghi giúp Bình: Lê Bình {code}_004 2 giờ', f'{code}_004 cả tuần làm 20 giờ', 'không rõ, làm 5 giờ', f'bịa {code}_004'):
        await _post(channel.id, an.id, text)
    await _run(channel, {}, monkeypatch)
    assert await _entries(channel) == []
    waiting = (await Trackers.get_state(channel.id)).state['cho_xac_nhan']
    told = ' '.join(w['ly_do'] for w in waiting)
    assert len(waiting) == 4 and all(w in told for w in (
        'không có quyền ghi giờ cho Lê Bình', 'không đọc được ngày', 'không đọc được việc nào', 'không đọc được số giờ')), told
    asked = next(w for w in waiting if w['gio_cho'] and w['gio_cho']['dong'])
    await edits.resolve_pending(channel.id, asked['id'], True, user=owner)
    assert [e[1:4] for e in await _entries(channel)] == [(binh.id, '2026-12-29', 120)]


async def test_hours_on_work_waiting_for_approval_wait_with_it(owner, monkeypatch, model, day):
    from open_webui.tracker.models import Trackers

    an = await _user('Trần An')
    channel, code = await _pm_list(owner, monkeypatch, an)
    await channel_config.update(channel.id, lambda c: {**c, 'muc_sua': 'quan_ly'})
    monkeypatch.setattr(edits, 'edit_level', _level)
    model['lines'] = {'việc mới': [_line('3 giờ', 3, None, None, 'M-1', 'Việc mới', 'làm')]}
    await _post(channel.id, an.id, 'việc mới M-1, làm 3 giờ')
    await _run(channel, {'hang_muc_moi': [{'ten': 'Việc mới', 'ma': 'M-1', 'nguon': ['m1']}]}, monkeypatch)
    waiting = (await Trackers.get_state(channel.id)).state['cho_xac_nhan']
    work, = [w for w in waiting if not w['gio_cho']]
    time_, = [w for w in waiting if w['gio_cho']]
    assert await _entries(channel) == [] and len(await _items(channel.id)) == 2
    with pytest.raises(edits.EditError):  # its work first
        await edits.resolve_pending(channel.id, time_['id'], True, user=owner)
    await edits.resolve_pending(channel.id, work['id'], True, user=owner)
    await edits.resolve_pending(channel.id, time_['id'], True, user=owner)
    assert [e[:4] for e in await _entries(channel)] == [('M-1', an.id, '2026-12-29', 180)]


async def _level(*args, **kwargs):
    return 'quan_ly'


async def test_a_members_document_without_names_is_theirs(owner, monkeypatch, model):
    from types import SimpleNamespace

    from open_webui.models.channels import Channels
    from open_webui.tracker import assign
    from open_webui.tracker.prompts import PromptMessage
    from open_webui.tracker.schema import load_state

    an = await _user('Trần An')
    channel, code = await _pm_list(owner, monkeypatch, an)
    channel = await Channels.get_channel_by_id(channel.id)
    ctx = await assign.build_context(channel)
    from open_webui.tracker.models import Trackers

    lines = [{'nguoi': '', 'email': '', 'ngay': '2026-12-28', 'phut': 60, 'ma': f'{code}_004', 'ten': '', 'mo_ta': 'x', 'ot': False,
              'noi': 'dòng 1'}]
    for sender, recorded in ((an, 1), (owner, 0)):  # a manager's may be anyone's
        hours, review = [], []
        state = load_state((await Trackers.get_state(channel.id)).state)
        message = PromptMessage(id=str(uuid.uuid4()), created_at=1, user_name=sender.name, content='')
        await timelog.apply(channel, message, {'name': 'gio.txt', 'kind': 'document', 'file_id': 'f', 'gio': timelog._kept([dict(d) for d in lines])},
                            state, ctx, sender.id, '2026-12-28', [], review, hours)
        assert (sum(len(h['dong']) for h in hours), len(review)) == (recorded, 1 - recorded)


async def test_an_unusable_answer_is_asked_in_halves(monkeypatch):
    from open_webui.tracker.prompts import PromptMessage

    calls = []

    async def ask(prompt, max_tokens):
        shown = prompt.split('TIN NHẮN:\n')[1].split('</du_lieu>')[0]
        calls.append(shown.count('gửi thứ Ba 2026-12-29'))
        return {} if calls[-1] > 1 else {'dong': [{'tin': 'm1', 'gio_goc': '1h', 'gio': 1, 'ten_viec': 'x'}]}

    monkeypatch.setattr(extract, '_ask_json', ask)
    messages = [PromptMessage(id=f'{n}', created_at=0, user_name='An', content=f'việc {n} 1h') for n in range(3)]
    found = await timelog.read_messages('k', messages, {m.id: '2026-12-29' for m in messages}, [])
    assert set(found) == {'0', '1', '2'} and calls == [3, 1, 2, 1, 1]
    assert [d['phut'] for d in found['1']['dong']] == [60] and found['1']['dong'][0]['nguoi_gui']
    long = PromptMessage(id='l', created_at=0, user_name='An', content='dòng dài 1h\n' * 1500)
    calls.clear()
    assert len((await timelog.read_messages('k', [long], {'l': '2026-12-29'}, []))['l']['dong']) == len(calls) > 1


FILES = {
    'binh': 'Bảng ghi giờ làm - Người thực hiện: Lê Văn Bình\n28/12_{c}_004_Cài hệ điều hành_6 giờ\n29/12_{c}_004_Đọc yêu cầu_45 phút',
    'khong_ten': '[Ngày/tháng]_[Mã công việc]_[Nội dung]_[Số giờ/phút]\n28/12_{c}_005_Viết chương 1 tài liệu_5 giờ\n'
                 '29/12_{c}_005_Viết chương 2 tài liệu_2 giờ',
    'chi': 'Bảng ghi giờ làm - Người thực hiện: Trần Minh Chi\n28/12_{c}_005_Kiểm tra lại máy ảo_1 giờ\n'
           '29/12_{c}_099_Hỗ trợ khách hàng cài VPN_1 giờ\n31/12_{c}_005_Viết chương 3 tài liệu_4 giờ'}


async def _send_file(channel, user, text):
    from open_webui.models.files import FileForm, Files
    from open_webui.models.messages import MessageForm, Messages
    from open_webui.tracker.models import Trackers

    file_id = str(uuid.uuid4())
    await Files.insert_new_file(user.id, FileForm(
        id=file_id, filename='gio_lam.txt', path='', data={'content': text, 'status': 'completed'}, meta={'content_type': 'text/plain'}))
    await Messages.insert_new_message(MessageForm(content='Mình gửi cập nhật giờ làm.', data={'files': [
        {'id': file_id, 'type': 'file', 'name': 'gio_lam.txt'}]}), channel.id, user.id)
    await Trackers.mark_dirty(channel.id)


@pytest.mark.parametrize('misread', [False, True])
async def test_the_files_of_the_test_channel(owner, monkeypatch, model, day, misread):
    """The three text files sent on W on 29/12: names in the heading, none at all, a work not in the list and a day to
    come. misread: the model gives the project's code for the work's, as it did there."""
    from open_webui.tracker.models import Trackers

    binh, chi = await _user('Lê Văn Bình'), await _user('Trần Minh Chi')
    channel, code = await _pm_list(owner, monkeypatch, binh, chi)
    asked = []

    async def answer(messages, **kwargs):
        prompt = messages[-1]['content']
        if '"ghi_gio": true hoặc false' in prompt:
            return json.dumps({'ghi_gio': '_giờ' in prompt or ' giờ' in prompt})
        if 'Chép lại MỌI dòng' in prompt:
            asked.append(prompt)
            text = prompt.split('<tai_lieu>\n')[1].split('</tai_lieu>')[0]
            who = next((n for n in ('Lê Văn Bình', 'Trần Minh Chi') if n in text), None)
            out = []
            for row in text.splitlines():
                parts = row.split('_')
                if len(parts) == 5 and parts[0][0].isdigit():
                    spent = float(parts[4].split()[0]) / (60 if 'phút' in parts[4] else 1)
                    out.append({'nguoi': who, 'ngay_goc': parts[0], 'ngay': f'2026-12-{parts[0][:2]}', 'gio_goc': parts[4], 'gio': spent,
                                'ma_viec': parts[1] if misread else f'{parts[1]}_{parts[2]}',
                                'ten_viec': None, 'noi_dung': parts[3]})
            return json.dumps({'dong': out})
        return '{"dong": []}' if 'TIN NHẮN:' in prompt else '{}'

    async def choose(channel_name, name, kind, rows, items, *args):
        assert [r['ma'] for r in rows] == [f'{code}_099']
        return [{'refs': {'f1': rows[0]}, 'answer': {}, 'decided': {'f1': ('new', '')}}]

    monkeypatch.setattr(llm, 'generate_text', answer)
    monkeypatch.setattr(filerows, 'choose_rows', choose)
    for user, name in ((binh, 'binh'), (chi, 'khong_ten'), (chi, 'chi')):
        await _send_file(channel, user, FILES[name].format(c=code))
    await _run(channel, {}, monkeypatch)
    waiting = [w['ly_do'] for w in (await Trackers.get_state(channel.id)).state['cho_xac_nhan']]
    assert len(asked) == 3 and all(f'{code}_005 | Viết báo cáo' in p for p in asked)
    if misread:  # nothing is recorded on a wrong work, and none is made out of the project's code
        assert await _entries(channel) == [] and len(await _items(channel.id)) == 2
        assert len(waiting) == 3 and all('không đọc được việc nào' in w for w in waiting)
        return
    assert [e[:4] for e in await _entries(channel)] == sorted([
        (f'{code}_004', binh.id, '2026-12-28', 360), (f'{code}_004', binh.id, '2026-12-29', 45),
        (f'{code}_005', chi.id, '2026-12-28', 60), (f'{code}_005', chi.id, '2026-12-28', 300),
        (f'{code}_005', chi.id, '2026-12-29', 120), (f'{code}_099', chi.id, '2026-12-29', 60)])
    assert 'Hỗ trợ khách hàng cài VPN' in await _items(channel.id)
    only, = waiting
    assert 'ngày chưa tới' in only and 'Viết chương 3' in only


async def test_a_list_and_the_hours_on_it_read_together_and_again(owner, monkeypatch, model, day):
    """A rebuild reads the manager's list and the reports on it in one call: the hours find the work, nothing is doubled,
    and a line a person changed stays as they put it."""
    from open_webui.tracker import files_admin

    an = await _user('Trần An')
    channel, code = await _pm_list(owner, monkeypatch, an)
    model['lines'] = {'viết luật': [_line('2h', 2, None, None, f'{code}_004', None, 'viết luật')],
                      'viết mở đầu': [_line('1h', 1, 'hôm qua', '2026-12-28', f'{code}_005', None, 'viết mở đầu')]}
    await _post(channel.id, an.id, f'{code}_004 viết luật 2h, từ thứ 2')
    await _post(channel.id, an.id, f'{code}_005 hôm qua viết mở đầu 1h')
    await _run(channel, {}, monkeypatch)
    expected = [(f'{code}_004', an.id, '2026-12-29', 120, 'viết luật'), (f'{code}_005', an.id, '2026-12-28', 60, 'viết mở đầu')]
    assert await _entries(channel) == expected
    entry = next(e for e in await timesheet.listed('2026-01-01', '2027-12-31', channel_id=channel.id) if e['phut'] == 60)
    await timesheet.change(entry['id'], {'phut': 90}, by=owner.id)
    first = {'hang_muc_moi': [
        {'ten': 'Cấu hình cảnh báo tấn công', 'ma': f'{code}_004', 'nguon': ['m1']},
        {'ten': 'Viết báo cáo', 'ma': f'{code}_005', 'nguon': ['m1']}]}
    await files_admin.rebuild_channel(channel.id)
    for _ in range(3):
        await _run(channel, first, monkeypatch)
    assert [e[3] for e in await _entries(channel)] == [120, 90] and len(await _items(channel.id)) == 2

    # Read otherwise this time (another day): it moves there, instead of being there twice.
    model['lines']['viết luật'] = [_line('2h', 2, 'thứ 2', '2026-12-28', f'{code}_004', None, 'viết luật')]
    await files_admin.rebuild_channel(channel.id)
    for _ in range(3):
        await _run(channel, first, monkeypatch)
    assert [e[2:4] for e in await _entries(channel)] == [('2026-12-28', 120), ('2026-12-28', 90)]


async def test_the_days_words_name_are_of_the_year_the_message_was_sent(monkeypatch):
    """On W the model counted "hôm qua" on the calendar of 2025: it is shown the days, and the year is the sent one's."""
    from open_webui.tracker.prompts import PromptMessage

    seen = []

    async def ask(prompt, max_tokens):
        seen.append(prompt)
        line = {'gio_goc': '1h', 'gio': 1, 'ten_viec': 'x'}
        return {'dong': [{**line, 'tin': 'm1', 'ngay_goc': 'hôm qua', 'ngay': '2025-12-28'},
                         {**line, 'tin': 'm1', 'ngay_goc': '28/12/2025', 'ngay': '2025-12-28'},
                         {**line, 'tin': 'm2', 'ngay_goc': 'hôm qua', 'ngay': '2025-12-31'}]}

    monkeypatch.setattr(extract, '_ask_json', ask)
    messages = [PromptMessage(id='a', created_at=0, user_name='An', content='hôm qua 1h; 28/12/2025 1h'),
                PromptMessage(id='b', created_at=0, user_name='An', content='hôm qua 1h')]
    found = await timelog.read_messages('k', messages, {'a': '2026-12-29', 'b': '2026-01-01'}, [])
    assert [d['ngay'] for d in found['a']['dong']] == ['2026-12-28', '2025-12-28'] and found['b']['dong'][0]['ngay'] == '2025-12-31'
    assert 'thứ Hai (hôm qua) = 2026-12-28' in seen[0] and 'tin gửi 2026-01-01: thứ Năm (hôm nay) = 2026-01-01' in seen[0]


async def test_a_message_without_hours_changes_nothing(owner, monkeypatch, model, day):
    channel, code = await _pm_list(owner, monkeypatch)
    await _post(channel.id, owner.id, f'{code}_004 họp lúc 9h, gửi trước 17h')
    await _run(channel, {'cap_nhat': []}, monkeypatch)
    assert await _entries(channel) == [] and len(await _items(channel.id)) == 2


async def test_the_same_message_sent_twice_counts_once(owner, monkeypatch, model, day):
    """The model words the note otherwise the second time; the line goes only when both messages are gone."""
    from open_webui.models.messages import MessageForm, Messages
    from open_webui.tracker import hooks
    from open_webui.tracker.models import Trackers

    an, binh = await _user('Trần An'), await _user('Lê Bình')
    channel, code = await _pm_list(owner, monkeypatch, an, binh)
    text = f'{code}_004 họp với khách 30 phút'
    line = _line('30 phút', 0.5, None, None, f'{code}_004', None, 'họp với khách')
    notes = []

    async def send(user, note, said=text):
        model['lines'] = {'họp với khách': [{**line, 'noi_dung': note}]}
        message = await _post(channel.id, user.id, said)
        await _run(channel, {}, monkeypatch)
        return message

    monkeypatch.setattr(edits, 'post_notice', lambda *a, **k: _noted(notes, a[1]))
    first = await send(an, 'họp với khách')
    second = await send(an, 'họp cùng khách hàng')
    assert [e[1:4] for e in await _entries(channel)] == [(an.id, '2026-12-29', 30)]
    assert 'giống hệt tin đã gửi' in notes[-1] and len(notes) == 2
    # Somebody else's, and other words, are other work.
    await send(binh, 'họp khách')
    await send(an, 'họp với khách lần hai', text + ', buổi chiều')
    assert len(await _entries(channel)) == 3

    async def delete(message):
        await Messages.delete_message_by_id(message.id)
        await hooks.on_message_deleted(message)
        await _run(channel, {}, monkeypatch)
        return len([e for e in await _entries(channel) if e[1] == an.id and 'lần hai' not in e[4]])

    assert await delete(second) == 1  # the first one says it still
    third = await send(an, 'họp khách hàng')
    model['lines'] = {}
    await Messages.update_message_by_id(third.id, MessageForm(content='nhầm, bỏ qua'))
    await Trackers.mark_dirty(channel.id)
    await _run(channel, {}, monkeypatch)
    assert len([e for e in await _entries(channel) if e[1] == an.id]) == 2
    assert await delete(first) == 0


async def _noted(notes, text):
    notes.append(text)


async def test_a_code_is_given_back_only_when_the_message_says_so(owner, monkeypatch, model, day):
    channel, code = await _pm_list(owner, monkeypatch)
    item = (await _items(channel.id))['Viết báo cáo']

    async def change(**fields):
        await _post(channel.id, owner.id, f'{code}_005 / {code}_050')
        await _run(channel, {'tasks': [{'id': item['id'], 'source': ['m1'], **fields}]}, monkeypatch)
        now = (await _items(channel.id))['Viết báo cáo']
        return now['ma_viec'].removeprefix(code), [c.removeprefix(code) for c in now['ma_cu']]

    assert await change(code=f'{code}_050') == ('_050', ['_005'])
    assert await change(code=f'{code}_005') == ('_050', ['_005'])  # only called by its old code
    assert await change(code=f'{code}_005', code_changed=True) == ('_005', ['_050'])
    assert await change(code=f'{code}_050', code_changed=True) == ('_050', ['_005'])
    # By hand too.
    await edits.edit_item(channel.id, item['id'], {'ma': f'{code}_005'}, user=owner)
    assert (await _items(channel.id))['Viết báo cáo']['ma_viec'] == f'{code}_005'
