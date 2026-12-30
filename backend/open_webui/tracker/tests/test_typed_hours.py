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
    said = {'lines': {}, 'seen': [], 'update': [], 'choose': lambda prompt: {}}

    async def answer(messages, **kwargs):
        prompt = messages[-1]['content']
        said['seen'].append(prompt)
        if 'Mỗi mục giờ thuộc về việc nào?' in prompt:
            return json.dumps({'viec': said['choose'](prompt)})
        if 'Người ta báo giờ làm ngay trong tin' not in prompt:
            return '{}'
        if 'VIỆC ĐANG GHI' in prompt:  # messages put aside, looked at again (recheck.left_out)
            return {}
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


def _number(prompt, name, letter='v'):
    """The number the prompt gives this work, or this line told before."""
    return next(line.split(' | ')[0] for line in prompt.splitlines() if line.startswith(letter) and name in line)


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

    def choose(prompt):
        assert 't1 | "30 phút" | Viết báo cáo | mở đầu' in prompt  # the project's code is no work's code
        return {'t1': _number(prompt, 'Viết báo cáo')}

    model['choose'] = choose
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


@pytest.mark.parametrize('reason', ['mã lạ', 'khong_noi_da_lam_bao_lau', 'da_dinh_chinh', 'gio_trong_ngay'])  # no reason, or one its own words deny
async def test_a_message_the_answer_leaves_out_is_asked_about_again(monkeypatch, reason):
    from open_webui.tracker.prompts import PromptMessage

    calls = []

    async def ask(prompt, max_tokens):
        if 'Người ta báo giờ làm' not in prompt:
            return {'co': {}}
        calls.append(prompt)
        line = {'tin': 'm1', 'gio': 1, 'gio_goc': '1h', 'ten_viec': 'x', 'ngay_goc': '29/12', 'ngay': '2026-12-29'}
        return ({'dong': [line], 'khong_gio': {'m2': ['khong_noi_da_lam_bao_lau', None], 'm3': [reason, '1h']}} if len(calls) == 1 else
                {'dong': [line, {**line, 'gio': None, 'gio_goc': None}, {**line, 'tin': 'c1'}], 'khong_gio': {}})  # on its own now: m1

    monkeypatch.setattr(extract, '_ask_json', ask)
    messages = [PromptMessage(id=str(n), created_at=0, user_name='An', content=c) for n, c in enumerate(('chiều nay x 1h', 'cảm ơn', 'y 1h'))]
    found = await timelog.read_messages('k', messages, {m.id: '2026-12-29' for m in messages}, [])
    assert set(found) == {'0', '2'} and len(calls) == 2 and len(found['0']['dong']) == len(found['2']['dong']) == 1
    others, asked = calls[1].split('TIN KHÁC (đã')[1].split('TIN NHẮN:\n')
    assert 'chiều nay x' in others and 'cảm ơn' in others and 'y 1h' in asked and 'x 1h' not in asked
    assert found['0']['dong'][0]['ngay'] == '2026-12-29'  # "chiều nay", which the model gave as a date


async def _read_two(monkeypatch, answers):
    """An reports 2h, then "báo nhầm, 1h": what each says, given these answers of the model."""
    from open_webui.tracker.prompts import PromptMessage

    calls = []

    async def ask(prompt, max_tokens):
        calls.append(prompt)
        return answers[len(calls) - 1]

    monkeypatch.setattr(extract, '_ask_json', ask)
    messages = [PromptMessage(id='a', created_at=1, user_name='An', content='003 2h'),
                PromptMessage(id='b', created_at=2, user_name='An', content='báo nhầm, 003 1h')]
    found = await timelog.read_messages('k', messages, {'a': '2026-12-29', 'b': '2026-12-29'}, [])
    return {i: [(d['phut'], d.get('thay_tin')) for d in f['dong']] for i, f in found.items()}, calls


async def test_the_later_message_corrects_whichever_line_has_the_link(monkeypatch):
    first, second = {'tin': 'm1', 'gio': 2, 'gio_goc': '2h', 'thay_vi': None}, {'tin': 'm2', 'gio': 1, 'gio_goc': '1h', 'thay_vi': 'báo nhầm'}
    right = {'a': [(120, None)], 'b': [(60, 'a')]}
    for one, two in (({'thay': None}, {'thay': 'm1'}), ({'thay': 'm2'}, {'thay': None}), ({'thay': None}, {'thay': 'm1', 'thay_vi': 'nhầm 1h'}),
                     ({'thay': 'm2', 'thay_vi': 'báo nhầm'}, {'thay': None, 'thay_vi': None})):  # link and words both on the first
        found, calls = await _read_two(monkeypatch, [{'dong': [{**first, **one}, {**second, **two}], 'khong_gio': {}}])
        assert (found, len(calls)) == (right, 1)
    # No link at all: asked which one, on its own (m1), with the other message around it (c1).
    found, calls = await _read_two(monkeypatch, [{'dong': [{**first, 'thay': None}, {**second, 'thay': None}], 'khong_gio': {}},
                                                 {'dong': [{**second, 'tin': 'm1', 'thay': 'c1'}], 'khong_gio': {}}])
    assert (found, len(calls)) == (right, 2)
    found, calls = await _read_two(monkeypatch, [{'dong': [{**first, 'thay': 'g1'}, {**second, 'thay': 'g1'}], 'khong_gio': {}},  # none such
                                                 {'dong': [{**second, 'tin': 'm1', 'thay': 'c1'}], 'khong_gio': {}}])
    assert (found, len(calls)) == (right, 2)
    # A link without words that say so is none.
    found, _ = await _read_two(monkeypatch, [{'dong': [{**first, 'thay': None}, {**second, 'thay': 'm1', 'thay_vi': None}], 'khong_gio': {}}])
    assert found == {'a': [(120, None)], 'b': [(60, None)]}


async def test_a_line_that_differs_only_in_hours_is_asked_about(monkeypatch):
    """The same line sent again, or a second time that day: the model says which."""
    from open_webui.tracker.prompts import PromptMessage

    calls = []
    line = {'tin': 'm1', 'gio_goc': '3 giờ', 'gio': 3, 'nguoi': 'nguoi_gui', 'viec': ['vA', 'K_003'], 'noi_dung': 'viết mục cài đặt', 'thay': None, 'thay_vi': None}
    again = {**line, 'thay': 'g1', 'thay_vi': 'gui_lai_dong_cu'}

    async def ask(prompt, max_tokens):
        calls.append(prompt)
        return {'dong': [line if len(calls) == 1 else second], 'khong_gio': {}}

    monkeypatch.setattr(extract, '_ask_json', ask)
    works = [{'id': 'i', 'ma': 'K_003', 'ma_cu': [], 'ten': 'Tài liệu', 'phu_trach': [], 'chi_tiet': []}]
    told = {'msg': 'old', 'file_id': None, 'boi': 'u', 'user_id': 'u', 'nguoi': 'An', 'ngay': '2026-12-29', 'phut': 120, 'viec': 'i', 'ma': 'K_003',
            'ten': 'Tài liệu', 'noi': 'soạn thảo', 'luc': 0, 'loi': 'chào\n29/12_003_Viết mục cài đặt_2 giờ'}
    message = PromptMessage(id='a', created_at=1, user_name='An', content='29/12_003_Viết mục cài đặt_3 giờ')
    other = 'sáng nay 003 viết mục cài đặt 2 giờ'  # other words: another time, and "sent again" does not hold
    for second, words, thay, asked in ((again, told['loi'], True, 2), (line, told['loi'], False, 2), (line, other, False, 1)):
        calls.clear()
        found = await timelog.read_messages('k', [message], {'a': '2026-12-29'}, works, recorded=[{**told, 'loi': words}], senders={'a': 'u'})
        only, = found['a']['dong']
        assert (only['phut'], bool(only.get('thay')), len(calls), only['nguoi_gui']) == (180, thay, asked, True)
    line, second = {**line, 'thay': 'g1'}, again  # the line, but not why: asked too
    calls.clear()
    found = await timelog.read_messages('k', [message], {'a': '2026-12-29'}, works, recorded=[told], senders={'a': 'u'})
    assert found['a']['dong'][0].get('thay') and len(calls) == 2
    line = again
    calls.clear()
    found = await timelog.read_messages('k', [message], {'a': '2026-12-29'}, works, recorded=[{**told, 'loi': other}], senders={'a': 'u'})
    assert not found['a']['dong'][0].get('thay')


async def test_hours_that_are_none_when_looked_at_again_go(monkeypatch):
    first = {'tin': 'm1', 'gio': 2, 'gio_goc': '2h', 'da_lam': True}
    found, calls = await _read_two(monkeypatch, [
        {'dong': [first, {'tin': 'm2', 'gio': 1, 'gio_goc': '1h', 'da_lam': False}], 'khong_gio': {}}, {},  # what the time is: no answer
        {'dong': [], 'khong_gio': {'m1': ['du_kien', '1h']}}])
    assert len(calls) == 3 and found == {'a': [(120, None)]}
    # Still "says no time" about words of a time: for people to see, not lost.
    found, calls = await _read_two(monkeypatch, [{'dong': [first], 'khong_gio': {'m2': ['khong_noi_da_lam_bao_lau', '1h']}}, {'k1': True},
                                                 {'dong': [], 'khong_gio': {'m1': ['khong_noi_da_lam_bao_lau', '1h']}}, {'k1': True}])
    assert found == {'a': [(120, None)], 'b': [(None, None)]}


async def test_a_weekday_is_checked_and_a_message_said_to_tell_no_time_is_looked_at(monkeypatch):
    first = {'tin': 'm1', 'gio': 2, 'gio_goc': '2h', 'ngay_goc': 'T2', 'thu': 'thứ Hai'}
    none = {**first, 'gio': 0, 'gio_goc': None}  # "005 không làm"
    found, calls = await _read_two(monkeypatch, [
        {'dong': [{**first, 'ngay': '2026-12-23'}, none], 'khong_gio': {'m2': ['khong_noi_da_lam_bao_lau', None]}}, {'co': {'m2': '1h', 'm1': 'x'}},
        {'dong': [{**first, 'ngay': '2026-12-28'}, {'tin': 'm2', 'gio': 1, 'gio_goc': '1h'}], 'khong_gio': {}}])
    assert len(calls) == 3 and found == {'a': [(120, None)], 'b': [(60, None)]}
    assert '2026-12-23 là thứ Tư' in calls[2] and 'có "1h"' in calls[2]
    # "Thứ 2" read as the Monday of the week before: asked about, the message may say so.
    _, calls = await _read_two(monkeypatch, [{'dong': [{**first, 'ngay': '2026-12-21'}, {'tin': 'm2', 'gio': 1, 'gio_goc': '1h'}], 'khong_gio': {}},
                                             {'dong': [{**first, 'ngay': '2026-12-28'}], 'khong_gio': {}}])
    assert len(calls) == 2 and 'gần nhất trước khi gửi là 2026-12-28' in calls[1]


async def test_a_person_the_message_does_not_name_is_asked_about(monkeypatch):
    line = {'tin': 'm1', 'gio': 2, 'gio_goc': '2h'}
    other = {'tin': 'm2', 'gio': 1, 'gio_goc': '1h'}
    found, calls = await _read_two(monkeypatch, [{'dong': [{**line, 'nguoi': 'Trần Minh Chi'}, other], 'khong_gio': {}},
                                                 {'dong': [{**line, 'nguoi': 'người gửi'}], 'khong_gio': {}}])
    assert len(calls) == 2 and 'tin không ghi tên đó' in calls[1] and found == {'a': [(120, None)], 'b': [(60, None)]}


async def test_a_message_that_corrects_a_code_keeps_the_right_one(monkeypatch):
    from open_webui.tracker.prompts import PromptMessage

    async def ask(prompt, max_tokens):
        assert 'Mã các việc của một dự án' not in prompt  # the work was told: not asked what "K_050" is
        return {'dong': [{'tin': 'm1', 'gio': 1, 'gio_goc': '1h', 'viec': ['vA', 'K_005'], 'ma_viec': 'K_050'}], 'khong_gio': {}}

    monkeypatch.setattr(extract, '_ask_json', ask)
    works = [{'id': 'w', 'ma': 'K_005', 'ma_cu': [], 'ten': 'Soạn tài liệu', 'phu_trach': [], 'chi_tiet': []}]
    message = PromptMessage(id='a', created_at=1, user_name='An', content='K_050 là gõ nhầm, đúng ra là K_005, 1h')
    found = await timelog.read_messages('k', [message], {'a': '2026-12-29'}, works)
    assert [d['ma'] for d in found['a']['dong']] == ['K_005']


async def test_a_mistyped_code_read_as_two_works_is_of_neither(monkeypatch):
    by_code = {timelog.code_key(c): {'id': c, 'ma': c} for c in ('K_002', 'K-CV002', 'K_003')}
    answers = iter([{'K_02': {'ma': 'K_002'}, 'K_03': {'ma': 'K_003'}}, {'K_02': {'ma': 'K-CV002'}, 'K_03': {'ma': None}}])

    async def ask(prompt, max_tokens):
        return next(answers)

    monkeypatch.setattr(extract, '_ask_json', ask)
    meant = await timelog._codes_meant({'K_02', 'K_03'}, by_code)
    assert meant['K_02'] is None and meant['K_03']['ma'] == 'K_003'


async def test_an_unusable_answer_is_asked_in_halves(monkeypatch):
    from open_webui.tracker.prompts import PromptMessage

    calls = []

    async def ask(prompt, max_tokens):
        if 'VIỆC ĐANG GHI' in prompt:  # messages put aside, looked at again (recheck.left_out)
            return {}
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


async def _waiting(channel):
    from open_webui.tracker.models import Trackers

    return (await Trackers.get_state(channel.id)).state['cho_xac_nhan']


async def _delete(channel, message, monkeypatch):
    from open_webui.models.messages import Messages
    from open_webui.tracker import hooks

    await Messages.delete_message_by_id(message.id)
    await hooks.on_message_deleted(message)
    await _run(channel, {}, monkeypatch)


async def test_a_correction_takes_the_place_of_the_hours_told_before(owner, monkeypatch, model, day):
    an = await _user('Trần An')
    channel, code = await _pm_list(owner, monkeypatch, an)
    model['lines'] = {'phần đề xuất': [_line('2h15', 2.25, None, None, f'{code}_004', None, 'viết đề xuất')]}
    first = await _post(channel.id, an.id, f'{code}_004 xong phần đề xuất, hết 2h15')
    await _run(channel, {}, monkeypatch)

    async def say(user, text, spent, gio):
        model['lines'] = {text: [{**_line(spent, gio, noi_dung='đính chính'), 'thay': 'g1'}]}
        message = await _post(channel.id, user.id, text)
        await _run(channel, {}, monkeypatch)
        return message

    second = await say(an, 'nhầm, 3h15 chứ không phải 2h15', '3h15', 3.25)
    assert 'g1 | Trần An | 2026-12-29 | 2,25 giờ' in next(p for p in model['seen'] if 'nhầm, 3h15' in p and 'VIỆC ĐANG GHI' not in p)
    assert [e[:4] for e in await _entries(channel)] == [(f'{code}_004', an.id, '2026-12-29', 195)]
    # A rebuild reads both again: the same.
    from open_webui.tracker import files_admin

    model['lines']['phần đề xuất'] = [_line('2h15', 2.25, None, None, f'{code}_004', None, 'viết đề xuất')]
    monkeypatch.setattr(timelog, 'told_before', _told([{'msg': first.id, 'file_id': None, 'user_id': an.id, 'nguoi': 'Trần An', 'ngay': '2026-12-29',
                                                       'phut': 135, 'viec': 'x', 'ma': f'{code}_004', 'ten': '', 'noi': ''}]))
    await files_admin.rebuild_channel(channel.id)
    for _ in range(3):
        await _run(channel, {'hang_muc_moi': [{'ten': 'Cấu hình cảnh báo tấn công', 'ma': f'{code}_004', 'nguon': ['m1']}]}, monkeypatch)
    assert [e[3] for e in await _entries(channel)] == [195]
    monkeypatch.undo()
    monkeypatch.setattr(edits, 'today', lambda: '2026-12-29')
    # The correction deleted: what was told first counts again.
    await _delete(channel, second, monkeypatch)
    assert [e[3] for e in await _entries(channel)] == [135]


def _told(lines):
    async def told(*args):
        return lines
    return told


async def test_a_correction_leaves_hours_changed_by_hand_and_may_only_remove(owner, monkeypatch, model, day):
    an = await _user('Trần An')
    channel, code = await _pm_list(owner, monkeypatch, an)
    model['lines'] = {'luật một': [_line('2h', 2, None, None, f'{code}_004', None, 'luật một')],
                      'luật hai': [_line('1h', 1, None, None, f'{code}_005', None, 'luật hai')]}
    await _post(channel.id, an.id, f'{code}_004 luật một 2h')
    await _post(channel.id, an.id, f'{code}_005 luật hai 1h')
    await _run(channel, {}, monkeypatch)
    entry = next(e for e in await timesheet.listed('2026-01-01', '2027-12-31', channel_id=channel.id) if e['phut'] == 120)
    await timesheet.change(entry['id'], {'phut': 90}, by=owner.id)
    model['lines'] = {'thực ra': [{**_line('3h', 3), 'thay': 'g1'}, {**_line(None, 0), 'thay': 'g2'}]}
    await _post(channel.id, an.id, 'thực ra luật một 3h, còn luật hai em chưa làm')
    await _run(channel, {}, monkeypatch)
    assert [e[3] for e in await _entries(channel)] == [90] and await _waiting(channel) == []


async def test_a_correction_read_together_with_what_it_corrects(owner, monkeypatch, model, day):
    an, binh = await _user('Trần An'), await _user('Lê Bình')
    channel, code = await _pm_list(owner, monkeypatch, an, binh)

    async def answer(prompt, max_tokens):
        if 'VIỆC ĐANG GHI' in prompt:  # messages put aside, looked at again (recheck.left_out)
            return {}
        shown = prompt.split('TIN NHẮN:\n')[1].split('</du_lieu>')[0]
        ref = {w: next(p.split(']')[0] for p in shown.split('[')[1:] if w in p) for w in ('lần một', 'lần hai', 'chen vào')}
        return {'khong_gio': {}, 'dong': [
            {'tin': ref['lần một'], **_line('1h', 1, 'hôm qua', '2026-12-28', f'{code}_004'), 'thay': ref['lần hai']},  # both ways
            {'tin': ref['lần một'], **_line('5h', 5, ma=f'{code}_005')},
            {'tin': ref['lần hai'], **_line('2h', 2, ma=f'{code}_004'), 'thay': ref['lần một']},
            {'tin': ref['chen vào'], **_line('3h', 3, ma=f'{code}_005'), 'thay': ref['lần một']}]}  # not Bình's to correct

    monkeypatch.setattr(extract, '_ask_json', answer)
    await _post(channel.id, an.id, f'lần một {code}_004 hôm qua 1h, {code}_005 5h')
    await _post(channel.id, an.id, f'nhầm, lần hai {code}_004 2h')
    await _post(channel.id, binh.id, f'chen vào {code}_005 3h')
    await _run(channel, {}, monkeypatch)
    assert sorted(e[:4] for e in await _entries(channel)) == sorted([
        (f'{code}_004', an.id, '2026-12-28', 120), (f'{code}_005', an.id, '2026-12-29', 300), (f'{code}_005', binh.id, '2026-12-29', 180)])


async def test_the_same_time_told_in_two_messages_without_a_note_is_two(owner, monkeypatch, model, day):
    an = await _user('Trần An')
    channel, code = await _pm_list(owner, monkeypatch, an)
    for text, note in (('sáng nay', ''), ('chiều nay', ''), ('tối nay', 'viết thêm')):
        model['lines'] = {text: [_line('1h', 1, None, None, f'{code}_004', None, note)]}
        await _post(channel.id, an.id, f'{text} {code}_004 1h')
        await _run(channel, {}, monkeypatch)
    assert [e[3] for e in await _entries(channel)] == [60, 60, 60]


async def test_two_messages_with_the_same_note_and_other_hours_are_both_kept(owner, monkeypatch, model, day):
    an = await _user('Trần An')
    channel, code = await _pm_list(owner, monkeypatch, an)
    for text, hours in (('sáng họp khách', 1), ('chiều lại họp khách', 2)):
        model['lines'] = {text: [_line(f'{hours}h', hours, None, None, f'{code}_004', None, 'họp khách')]}
        await _post(channel.id, an.id, f'{text} {code}_004 {hours}h')
        await _run(channel, {}, monkeypatch)
    assert sorted(e[3] for e in await _entries(channel)) == [60, 120]


async def test_an_edited_message_does_not_replace_hours_told_after_it(owner, monkeypatch, model, day):
    from open_webui.models.messages import MessageForm, Messages
    from open_webui.tracker.models import Trackers

    an = await _user('Trần An')
    channel, code = await _pm_list(owner, monkeypatch, an)
    model['lines'] = {'lúc đầu': [_line('1h', 1, None, None, f'{code}_004')], 'thêm': [_line('2h', 2, None, None, f'{code}_004')]}
    first = await _post(channel.id, an.id, f'lúc đầu {code}_004 1h')
    await _post(channel.id, an.id, f'thêm {code}_004 2h')
    await _run(channel, {}, monkeypatch)
    model['lines'] = {'lúc đầu': [{**_line('3h', 3, None, None, f'{code}_004'), 'thay': 'g1'}]}
    await Messages.update_message_by_id(first.id, MessageForm(content=f'lúc đầu {code}_004 3h'))
    await Trackers.mark_dirty(channel.id)
    await _run(channel, {}, monkeypatch)
    assert sorted(e[3] for e in await _entries(channel)) == [120, 180]


async def test_a_rebuild_reads_an_edited_message_once_and_knows_the_work_in_use(owner, monkeypatch, model, day):
    from open_webui.models.messages import MessageForm, Messages
    from open_webui.tracker import files_admin
    from open_webui.tracker.models import Trackers

    an = await _user('Trần An')
    channel, code = await _pm_list(owner, monkeypatch, an)
    model['lines'] = {'đã sửa': [_line('1h', 1, None, None, f'{code}_004')]}
    first = await _post(channel.id, an.id, f'chưa sửa {code}_004')
    await _run(channel, {}, monkeypatch)
    await Messages.update_message_by_id(first.id, MessageForm(content=f'đã sửa {code}_004 1h'))
    await Trackers.mark_dirty(channel.id)
    await _post(channel.id, an.id, 'cảm ơn')
    await _run(channel, {}, monkeypatch)
    model['seen'].clear()
    await files_admin.rebuild_channel(channel.id)
    for _ in range(3):
        await _run(channel, {'hang_muc_moi': [{'ten': 'Cấu hình cảnh báo tấn công', 'ma': f'{code}_004', 'nguon': ['m1']},
                                              {'ten': 'Viết báo cáo', 'ma': f'{code}_005', 'nguon': ['m1']}]}, monkeypatch)
    read = [p for p in model['seen'] if 'Người ta báo giờ làm ngay trong tin' in p]
    assert len(read) == 1 and _number(read[0], 'Viết báo cáo')
    assert [e[:4] for e in await _entries(channel)] == [(f'{code}_004', an.id, '2026-12-29', 60)]


async def test_a_mistyped_code_is_read_by_itself_not_by_what_was_done(owner, monkeypatch, model, day):
    an = await _user('Trần An')
    channel, code = await _pm_list(owner, monkeypatch, an)
    said, asked = {f'{code}_05': f'{code}_005', f'{code}_050': None}, []
    real = extract._ask_json

    async def ask(prompt, max_tokens):
        if 'Mã các việc của một dự án' in prompt:
            asked.append(prompt)
            return {k: {'ma': v} for k, v in said.items() if f'"{k}"' in prompt}
        answer = await real(prompt, max_tokens)
        for line in answer.get('dong') or []:  # it sounds like the other work
            line['viec'] = [_number(prompt, 'Cấu hình'), f'{code}_004']
        return answer

    monkeypatch.setattr(extract, '_ask_json', ask)
    model['choose'] = lambda prompt: {'t1': [_number(prompt, 'Cấu hình'), f'{code}_004']}
    model['lines'] = {f'{c} cảnh báo': [_line('1h', 1, None, None, c, None, 'cảnh báo')] for c in said}
    for c in said:
        await _post(channel.id, an.id, f'{c} cảnh báo 1h')
    await _run(channel, {}, monkeypatch)
    assert asked and [e[0] for e in await _entries(channel)] == [f'{code}_005'] and len(await _waiting(channel)) == 1


async def test_a_number_and_a_code_of_two_works_are_asked_about_again(owner, monkeypatch, model, day):
    an = await _user('Trần An')
    channel, code = await _pm_list(owner, monkeypatch, an)
    asked = []

    def choose(prompt):
        asked.append(prompt)
        right, wrong = _number(prompt, 'Viết báo cáo'), _number(prompt, 'Cấu hình')
        return {'t1': [wrong if len(asked) == 1 else right, f'{code}_005']}

    model['choose'], model['lines'] = choose, {'mở đầu': [_line('1h', 1, None, None, None, None, 'viết mở đầu')]}
    await _post(channel.id, an.id, 'viết mở đầu 1h')
    await _run(channel, {}, monkeypatch)
    assert len(asked) == 2 and [e[0] for e in await _entries(channel)] == [f'{code}_005']


async def test_a_rebuild_that_reads_only_the_correction_takes_the_wrong_hours_away(owner, monkeypatch, model, day):
    from open_webui.tracker import files_admin

    an = await _user('Trần An')
    channel, code = await _pm_list(owner, monkeypatch, an)
    model['lines'] = {'từ 14h': [_line('từ 14h đến 16h', 2, None, None, f'{code}_005')]}
    await _post(channel.id, an.id, f'{code}_005 từ 14h đến 16h')
    await _run(channel, {}, monkeypatch)
    model['lines'] = {'tới 17h': [{**_line('3 tiếng', 3, None, None, f'{code}_005'), 'thay': 'g1'}]}
    await _post(channel.id, an.id, f'{code}_005 thực ra tới 17h, tức 3 tiếng')
    await _run(channel, {}, monkeypatch)
    assert [e[3] for e in await _entries(channel)] == [180]

    async def answer(prompt, max_tokens):
        if 'TIN NHẮN:\n' not in prompt:
            return {}
        if 'VIỆC ĐANG GHI' in prompt:  # messages put aside, looked at again (recheck.left_out)
            return {}
        shown = prompt.split('TIN NHẮN:\n')[1].split('</du_lieu>')[0]
        ref = {w: next(p.split(']')[0] for p in shown.split('[')[1:] if w in p) for w in ('từ 14h', 'tới 17h')}
        return {'khong_gio': {ref['từ 14h']: ['da_dinh_chinh', 'từ 14h đến 16h']},
                'dong': [{'tin': ref['tới 17h'], **_line('3 tiếng', 3, None, None, f'{code}_005'), 'thay': ref['từ 14h']}]}

    monkeypatch.setattr(extract, '_ask_json', answer)
    await files_admin.rebuild_channel(channel.id)
    for _ in range(3):
        await _run(channel, {'hang_muc_moi': [{'ten': 'Cấu hình cảnh báo tấn công', 'ma': f'{code}_004', 'nguon': ['m1']},
                                              {'ten': 'Viết báo cáo', 'ma': f'{code}_005', 'nguon': ['m1']}]}, monkeypatch)
    assert [e[3] for e in await _entries(channel)] == [180]


async def test_a_manager_corrects_a_members_hours_in_one_read_without_the_name(owner, monkeypatch, model, day):
    an, binh = await _user('Trần An'), await _user('Lê Bình')
    channel, code = await _pm_list(owner, monkeypatch, an, binh)

    async def answer(prompt, max_tokens):
        if 'VIỆC ĐANG GHI' in prompt:  # messages put aside, looked at again (recheck.left_out)
            return {}
        shown = prompt.split('TIN NHẮN:\n')[1].split('</du_lieu>')[0]
        ref = {w: next(p.split(']')[0] for p in shown.split('[')[1:] if w in p) for w in ('ghi giờ', 'chỉ 1h', 'của em')}
        work = {'ma': f'{code}_004'}
        return {'dong': [{'tin': ref['ghi giờ'], **_line('2h', 2, nguoi='Bình', **work)}, {'tin': ref['ghi giờ'], **_line('3h', 3, nguoi='An', ma=f'{code}_005')},
                         {'tin': ref['chỉ 1h'], **_line('1h', 1, **work), 'thay': ref['ghi giờ']},
                         {'tin': ref['của em'], **_line('4h', 4, nguoi='An', ma=f'{code}_005'), 'thay': ref['ghi giờ']}]}

    monkeypatch.setattr(extract, '_ask_json', answer)
    for text in (f'ghi giờ: Bình {code}_004 2h, An {code}_005 3h', f'{code}_004 chỉ 1h thôi, mình ghi nhầm', f'của em An {code}_005 là 4h'):
        await _post(channel.id, owner.id, text)
    await _run(channel, {}, monkeypatch)
    assert sorted(e[:4] for e in await _entries(channel)) == sorted([
        (f'{code}_004', binh.id, '2026-12-29', 60), (f'{code}_005', an.id, '2026-12-29', 240)])


async def test_only_who_told_the_hours_or_a_manager_corrects_them(owner, monkeypatch, model, day):
    an, binh = await _user('Trần An'), await _user('Lê Bình')
    channel, code = await _pm_list(owner, monkeypatch, an, binh)
    model['lines'] = {'luật': [_line('2h', 2, None, None, f'{code}_004', None, 'luật')]}
    first = await _post(channel.id, an.id, f'{code}_004 luật 2h')
    await _run(channel, {}, monkeypatch)
    wrong = [{**_line('1h', 1), 'thay': 'g1'}]
    monkeypatch.setattr(timelog, 'told_before', _told([{'msg': first.id, 'file_id': None, 'user_id': an.id, 'boi': an.id, 'nguoi': 'Trần An',
                                                       'ngay': '2026-12-29', 'phut': 120, 'viec': 'x', 'ma': f'{code}_004', 'ten': '', 'noi': ''}]))
    model['lines'] = {'An chỉ làm': wrong}
    await _post(channel.id, binh.id, 'An chỉ làm 1h thôi')
    await _run(channel, {}, monkeypatch)
    assert [e[1:4] for e in await _entries(channel)] == [(an.id, '2026-12-29', 120)]
    assert 'sửa giờ người khác đã báo' in (await _waiting(channel))[0]['ly_do']
    model['lines'] = {'mình ghi nhầm': wrong}
    await _post(channel.id, owner.id, 'mình ghi nhầm, An 1h thôi')
    await _run(channel, {}, monkeypatch)
    assert [e[1:4] for e in await _entries(channel)] == [(an.id, '2026-12-29', 60)]


async def test_a_total_waits_and_waiting_hours_go_with_their_message(owner, monkeypatch, model, day):
    an = await _user('Trần An')
    channel, code = await _pm_list(owner, monkeypatch, an)
    model['lines'] = {'tổng cộng': [{**_line('12 giờ', 12, None, None, f'{code}_004'), 'tong': True}]}
    text = f'{code}_004 xong hết, tổng cộng hết 12 giờ'
    await _post(channel.id, an.id, text)
    await _run(channel, {}, monkeypatch)
    only, = await _waiting(channel)
    assert await _entries(channel) == [] and 'tổng thời gian của cả việc' in only['ly_do']
    again = await _post(channel.id, an.id, text)  # sent twice: asked about once
    await _run(channel, {}, monkeypatch)
    assert len(await _waiting(channel)) == 1
    await _delete(channel, again, monkeypatch)
    assert await _waiting(channel) == []


async def test_short_codes_short_names_and_replies(owner, monkeypatch, model, day):
    an, binh = await _user('Phạm Thị An'), await _user('Lê Văn Bình')
    channel, code = await _pm_list(owner, monkeypatch, an, binh)
    works = {}

    async def answer(prompt, max_tokens):
        works.update({k: _number(prompt, f'{code}_{k}') for k in ('004', '005')})
        if 'Mỗi mục giờ' in prompt:
            assert 'TIN ĐƯỢC TRẢ LỜI:\nViệc báo cáo' in prompt
            return {'viec': {'t1': works['005']}}
        if 'VIỆC ĐANG GHI' in prompt:  # messages put aside, looked at again (recheck.left_out)
            return {}
        shown = prompt.split('TIN NHẮN:\n')[1].split('</du_lieu>')[0]
        if 'làm thêm' in shown:
            return {'dong': [{'tin': shown.split('làm thêm')[0].rsplit('[', 1)[1].split(']')[0], **_line('2 giờ', 2)}]}
        return {'dong': [{'tin': 'm1', **_line('3 giờ', 3, nguoi='Phạm Thị An', ma=f'{code}_004'), 'viec': works['004']},
                         {'tin': 'm1', **_line('1,5 giờ', 1.5, nguoi='Bình', ma=f'{code}_005'), 'viec': works['005']}]}

    monkeypatch.setattr(extract, '_ask_json', answer)
    await _post(channel.id, owner.id, 'An làm 004 3 giờ, Bình làm 005 1,5 giờ')
    await _run(channel, {}, monkeypatch)
    assert sorted(e[:4] for e in await _entries(channel)) == sorted([
        (f'{code}_004', an.id, '2026-12-29', 180), (f'{code}_005', binh.id, '2026-12-29', 90)])
    from open_webui.models.messages import MessageForm, Messages
    from open_webui.tracker.models import Trackers

    parent = await _post(channel.id, owner.id, 'Việc báo cáo giao An')
    await Messages.insert_new_message(MessageForm(content='Em làm thêm việc này 2 giờ', parent_id=parent.id), channel.id, an.id)
    await Trackers.mark_dirty(channel.id)
    await _run(channel, {}, monkeypatch)
    assert (f'{code}_005', an.id, '2026-12-29', 120, '') in [(*e[:4], e[4] or '') for e in await _entries(channel)]
    assert len(await _items(channel.id)) == 2 and not [w for w in await _waiting(channel) if w['gio_cho']]


async def test_a_rebuild_reads_the_wrong_hours_and_their_correction_together(owner, monkeypatch, model, day):
    """Corrected in two runs, then read in one: the wrong line does not come back, also when the short code of a message
    is known only once the list it was sent with is read."""
    from open_webui.tracker import files_admin

    an = await _user('Trần An')
    channel, code = await _pm_list(owner, monkeypatch, an)
    together = []

    async def answer(prompt, max_tokens):
        if 'Mỗi mục giờ' in prompt:
            asked = prompt.split('TIN CỦA')[1]
            return {'viec': {'t1': _number(prompt, 'Cấu hình'), 't2': _number(prompt, 'Viết báo cáo')} if 'cả hai' in asked else
                    {'t1': _number(prompt, 'Cấu hình')}}
        if 'VIỆC ĐANG GHI' in prompt:  # messages put aside, looked at again (recheck.left_out)
            return {}
        shown = prompt.split('TIN NHẮN:\n')[1].split('</du_lieu>')[0]
        ref = {w: next((p.split(']')[0] for p in shown.split('[')[1:] if w in p), None) for w in ('cả hai', 'nhầm')}
        out = [{'tin': ref['cả hai'], **_line('2h', 2)}, {'tin': ref['cả hai'], **_line('1h30', 1.5)}] if ref['cả hai'] else []
        if ref['nhầm']:
            together.append(bool(ref['cả hai']))
            out.append({'tin': ref['nhầm'], **_line('1h', 1), 'thay': ref['cả hai'] or _number(prompt, '| 2 giờ |', 'g')})
        return {'dong': out}

    monkeypatch.setattr(extract, '_ask_json', answer)
    await _post(channel.id, an.id, 'cả hai: 004 2h, 005 1h30')
    await _run(channel, {}, monkeypatch)
    await _post(channel.id, an.id, 'nhầm, 004 có 1h thôi')
    await _run(channel, {}, monkeypatch)
    expected = [(f'{code}_004', an.id, '2026-12-29', 60), (f'{code}_005', an.id, '2026-12-29', 90)]
    assert [e[:4] for e in await _entries(channel)] == expected
    await files_admin.rebuild_channel(channel.id)
    for _ in range(3):
        await _run(channel, {'hang_muc_moi': [{'ten': 'Cấu hình cảnh báo tấn công', 'ma': f'{code}_004', 'nguon': ['m1']},
                                              {'ten': 'Viết báo cáo', 'ma': f'{code}_005', 'nguon': ['m1']}]}, monkeypatch)
    assert together == [False, True] and [e[:4] for e in await _entries(channel)] == expected


async def test_hours_find_work_a_rebuild_named_again(monkeypatch):
    """Read with the summary in use, "soạn slide" was on "Tạo mã công việc" (KTTS01-CV008, given by the register); the
    rebuild names that work "Đào tạo người dùng", without a code until it is stored."""
    from types import SimpleNamespace

    from open_webui.tracker.schema import ProjectState, WorkItem

    state = ProjectState(hang_muc=[WorkItem(id='new', ten='Đào tạo người dùng')])

    async def ask(prompt, tokens):
        return {'viec': {'t1': [_number(prompt, 'Đào tạo người dùng'), '-']}}

    async def no_codes(typed, by_code):
        assert not typed  # nobody typed the register's code
        return {}

    monkeypatch.setattr(extract, '_ask_json', ask)
    monkeypatch.setattr(timelog, '_codes_meant', no_codes)
    message = SimpleNamespace(content='Đào tạo người dùng: em bắt đầu soạn slide rồi, 29/12 2h', user_name='Chi')
    line = {'viec_id': 'old', 'ma': 'KTTS01-CV008', 'ten': 'Tạo mã công việc', 'mo_ta': 'soạn slide', 'noi': '"2h"'}
    found = await timelog._find_works(SimpleNamespace(name='c'), message, [line], state, [], [], '')
    assert (found[0]['viec_id'], found[0]['ten']) == ('new', 'Đào tạo người dùng')


async def test_a_percentage_quoted_as_a_time_is_no_hours(monkeypatch):
    first = {'tin': 'm1', 'gio': 2, 'gio_goc': '2h', 'da_lam': True}
    found, calls = await _read_two(monkeypatch, [{'dong': [first], 'khong_gio': {'m2': ['khong_noi_da_lam_bao_lau', '50%']}}, {'k1': False}, {'co': {}}])
    assert '"50%"' in calls[1] and len(calls) == 3 and found == {'a': [(120, None)]}
    # Quoted again when it is read once more on its own.
    found, calls = await _read_two(monkeypatch, [{'dong': [first], 'khong_gio': {}}, {'dong': [], 'khong_gio': {
        'm1': ['khong_noi_da_lam_bao_lau', '50%']}}, {'k1': False}])
    assert found == {'a': [(120, None)]}
