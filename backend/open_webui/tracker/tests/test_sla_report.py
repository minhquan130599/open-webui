"""The SLA report: work met, missed and exempted per person, its Excel file, Knight's tools, and sending it on the days asked for."""
import datetime as dt
import io
import json
import types

import pytest

from open_webui.tracker import edits, router, sla, sla_report, sla_send, sla_tools
from open_webui.tracker.tests.test_sla import (  # noqa: F401
    _day, _to, _user, _work, clock, mails, owner, switched_on,
)

pytestmark = pytest.mark.asyncio(loop_scope='module')


def _at(text):
    from open_webui.tracker.service import TZ

    return dt.datetime.fromisoformat(text).replace(tzinfo=TZ)


async def _done(channel, item, user, day, clock):
    clock(day)
    await edits.edit_item(channel.id, item['id'], {'trang_thai': 'hoan_thanh'}, user=user, notify=False)


async def _report(user, *channels, month='2027-01', **kw):
    return await sla_report.figures(user, month, channel_ids=[c.id for c in channels], **kw)


def _of(data, user):
    p = next(p for p in data['nguoi'] if p['user_id'] == user.id)
    return p['tinh_sla'], p['dat'], p['khong_dat'], p['mien_tru'], p['xem_lai']


async def test_met_missed_and_exempted_are_counted(owner, monkeypatch, clock, mails):
    an, binh = await _user('An'), await _user('Bình')
    missed, _ = await _work(owner, an, monkeypatch)  # due 25/12, last day 04/01
    late, late_item = await _work(owner, an, monkeypatch, ten='Khảo sát')
    early, early_item = await _work(owner, an, monkeypatch, han='2027-01-15', ten='Lập danh mục')
    exempt, _ = await _work(owner, binh, monkeypatch, ten='Chốt sơ đồ')
    december, december_item = await _work(owner, binh, monkeypatch, ten='Cấu hình')
    channels = (missed, late, early, exempt, december)
    await _day('2026-12-28', clock)
    await _done(december, december_item, binh, '2026-12-31', clock)
    await _done(late, late_item, an, '2027-01-04', clock)
    await _day('2027-01-05', clock)
    await _done(early, early_item, an, '2027-01-06', clock)
    line = next(x for x in (await sla.view(owner, '2027-01'))['khong_dat'] if x['channel_id'] == exempt.id)
    await sla.exempt(line['id'], 'chờ khách hàng', owner)

    data = await _report(owner, *channels)
    assert _of(data, an) == (3, 2, 1, 0, 0) and _of(data, binh) == (1, 0, 0, 1, 0)
    assert data['tong']['ty_le_dat'] == pytest.approx(2 / 3) and data['nguoi'][0]['user_id'] == an.id
    assert next(p for p in data['nguoi'] if p['user_id'] == binh.id)['ty_le_dat'] is None
    notes = {x['ten']: (x['ket_qua'], x['tinh_trang'], x['email']) for x in data['viec']}
    assert notes['Khảo sát'] == ('Đạt', 'Trễ 5 ngày làm việc, còn trong thời gian SLA', 1)
    assert notes['Lập danh mục'][:2] == ('Đạt', 'Xong trước hạn') and notes['Đề xuất gói sản phẩm'][0] == 'Không đạt'
    # The one done in December is in December's report only.
    assert _of(await _report(owner, *channels, month='2026-12'), binh) == (1, 1, 0, 0, 0)
    # Closed instead of ticked done: met all the same. Done late after a miss: still one missed line.
    from open_webui.tracker.models import Trackers

    await _done(missed, (await _state(missed))[0], an, '2027-01-07', clock)
    await Trackers.archive_items(early.id, [early_item['id']], 'dong', owner.id)
    data = await _report(owner, *channels)
    assert _of(data, an) == (3, 2, 1, 0, 0)
    assert next(x for x in data['viec'] if x['ket_qua'] == 'Không đạt')['tinh_trang'] == 'Hoàn thành muộn'


async def _state(channel):
    from open_webui.tracker.models import Trackers

    return (await Trackers.get_state(channel.id)).state['hang_muc']


async def test_done_too_late_without_a_record_is_not_counted_as_met(owner, monkeypatch, clock, mails):
    an, binh = await _user('An'), await _user('Bình')
    unseen, item = await _work(owner, an, monkeypatch)
    weekend, other = await _work(owner, binh, monkeypatch, han='2027-01-08')  # last day Friday 15/01
    await _done(unseen, item, an, '2027-01-12', clock)  # the SLA run never saw it
    await _done(weekend, other, binh, '2027-01-16', clock)
    clock('2027-02-01')
    data = await _report(owner, unseen, weekend)
    assert _of(data, an) == (0, 0, 0, 0, 1) and _of(data, binh) == (1, 1, 0, 0, 0) and data['du_thang']


async def test_who_sees_what(owner, monkeypatch, clock, mails):
    an, binh, admin = await _user('An'), await _user('Bình'), await _user('Quản trị', role='admin')
    channel, _ = await _work(owner, an, monkeypatch)
    await _day('2027-01-05', clock)
    assert [len((await _report(u, channel))['viec']) for u in (owner, an, binh, admin)] == [1, 1, 0, 1]
    assert not (await _report(owner, channel, own_only=True))['viec']

    async def ask(user, **kw):
        return json.loads(await sla_tools.get_sla_report(month='01/2027', __user__={'id': user.id}, **kw))

    assert (await ask(owner, project=channel.id))['totals']['khong_dat'] == 1
    assert (await ask(owner, project=channel.id, person='An'))['lines'][0]['ket_qua'] == 'Không đạt'
    assert not (await ask(owner, project=channel.id, person='Không Ai'))['lines']
    assert (await ask(owner, __chat_id__=f'channel:{channel.id}'))['totals']['khong_dat'] == 0  # read by all its members
    assert (await ask(binh))['totals']['tinh_sla'] == 0 and 'error' in await ask(binh, project=channel.id)
    assert 'error' in json.loads(await sla_tools.get_sla_report(month='13/2027', __user__={'id': owner.id}))


async def test_only_the_chosen_channels(owner, monkeypatch, clock, mails):
    from open_webui.models.config import Config

    an, admin = await _user('An'), await _user('Quản trị', role='admin')
    chosen, item = await _work(owner, an, monkeypatch)
    other, _ = await _work(owner, an, monkeypatch, ten='Khảo sát')
    form = dict(enable=True, start='2026-12-21', time='08:30')
    try:
        saved = await router.update_sla_settings(router.SlaSettingsForm(**form, channels=[chosen.id, 'x']), user=admin)
        assert saved['channels'] == [chosen.id] and {c['id'] for c in saved['known']} >= {chosen.id, other.id}
        await _day('2026-12-28', clock)
        await _day('2027-01-05', clock)
        assert 'Khảo sát' not in _to(mails, an)[0][2] and len((await _report(owner, chosen, other))['viec']) == 1
        assert await sla.lock_start(chosen.id) == '2026-12-21' and await sla.lock_start(other.id) is None
        with pytest.raises(sla.SlaError):  # an empty list would mean every project
            await sla.save_settings(True, '2026-12-21', '08:30', ['gone'])
    finally:
        await Config.upsert({sla.CHANNELS_KEY: []})


async def test_the_workbook_agrees_with_the_figures(owner, monkeypatch, clock, mails):
    from openpyxl import load_workbook

    an = await _user('=1+1')
    channel, _ = await _work(owner, an, monkeypatch, ten='+Việc "lạ"')
    done, item = await _work(owner, an, monkeypatch, ten='Khảo sát')
    await _done(done, item, an, '2027-01-04', clock)
    await _day('2027-01-05', clock)
    book = load_workbook(io.BytesIO(sla_report.to_xlsx(await _report(owner, channel, done))))
    assert book.sheetnames == ['Cần chú ý', 'Theo nhân viên', 'Theo dự án', 'Chi tiết', 'Bảng giờ', 'Cách tính']
    for name, first in (('Theo nhân viên', 3), ('Theo dự án', 4)):
        rows = list(book[name].iter_rows(min_row=5, values_only=True))
        assert rows[-1][0] == 'Tổng'
        for n in (*range(first - 1, first + 5), first + 6):  # every count, then the minutes
            assert sum(r[n] for r in rows[:-1]) == rows[-1][n]
        assert rows[-1][first - 1] == len(list(book['Chi tiết'].iter_rows(min_row=5))) == 2
        assert rows[-1][first + 5] == 0.5
    assert book['Theo nhân viên']['A5'].value.startswith('=1+1') and book['Theo nhân viên']['A5'].data_type == 's'
    assert load_workbook(io.BytesIO(sla_report.to_xlsx(await _report(owner)))).sheetnames  # nothing to report
    answer = await router.get_sla_file('2027-01', user=owner)
    assert answer.body[:2] == b'PK' and 'bao-cao-sla-2027-01.xlsx' in answer.headers['content-disposition']


@pytest.fixture
def boxes(monkeypatch):
    from open_webui.tracker import mailer

    got, down = [], set()

    async def send(to, subject, body, *args, attachments=None, **kw):
        if to in down:
            raise mailer.MailError('máy chủ thư không trả lời')
        got.append((to, subject, attachments))
        return []

    async def settings():
        return {'sender': 'k9@congty.vn', 'method': 'smtp', 'smtp_host': 'x'}

    monkeypatch.setattr(mailer, 'send', send)
    monkeypatch.setattr(mailer, 'settings', settings)
    return types.SimpleNamespace(got=got, down=down)


async def test_sent_once_on_the_day_asked_for(owner, clock, boxes):
    lan = await _user('Lan')
    config = await sla_send.checked(lan, repeat='once', date='2027-02-05', at='9:00', to=['hr@congty.vn', lan.email],
                                    now=_at('2027-02-01T10:00'))
    first = await sla_send.add(lan, config, now=_at('2027-02-01T10:00'))
    assert (await sla_send.add(lan, config, now=_at('2027-02-01T10:00')))['id'] == first['id']  # asked twice
    boxes.down.add('hr@congty.vn')
    for text in ('2027-02-05T08:59', '2027-02-05T09:00', '2027-02-05T09:10'):
        await sla_send.send_due(_at(text))
    assert [g[0] for g in boxes.got] == [lan.email] and '01/2027' in boxes.got[0][1]
    name, data, _ = boxes.got[0][2][0]
    assert name == 'bao-cao-sla-2027-01.xlsx' and data[:2] == b'PK'
    boxes.down.clear()
    for text in ('2027-02-05T09:15', '2027-02-05T09:45', '2027-02-06T09:00'):
        await sla_send.send_due(_at(text))
    assert [g[0] for g in boxes.got] == [lan.email, 'hr@congty.vn'] and not await sla_send.listed(lan)


async def test_repeating_giving_up_and_cancelling(owner, clock, boxes):
    lan, binh = await _user('Lan'), await _user('Bình')
    config = await sla_send.checked(lan, repeat='monthly', month_day=-1, at='23:50', month='current', now=_at('2027-01-10T10:00'))
    row = await sla_send.add(lan, config, now=_at('2027-01-10T10:00'))
    boxes.down.add(lan.email)
    await sla_send.send_due(_at('2027-01-31T23:50'))
    boxes.down.clear()
    await sla_send.send_due(_at('2027-02-01T00:05'))  # tried again after midnight: still January's report
    assert '01/2027' in boxes.got[0][1]
    await sla_send.send_due(_at('2027-02-28T23:50'))
    assert len(boxes.got) == 2 and '02/2027' in boxes.got[1][1]
    boxes.down.add(lan.email)
    for text in ('2027-03-31T23:50', '2027-04-01T00:05', '2027-04-01T00:20', '2027-04-01T00:35', '2027-04-01T00:50'):
        await sla_send.send_due(_at(text))
    (told,) = await sla_send.listed(lan)
    assert told['dang_bat'] and 'không trả lời' in told['loi'] and told['lan_toi'] == int(_at('2027-04-30T23:50').timestamp() * 1e9)
    assert not await sla_send.cancel(binh, row['id']) and await sla_send.cancel(lan, row['id']) and not await sla_send.listed(lan)


async def test_asking_knight_to_send_it(owner, clock, boxes):
    lan = await _user('Lan')

    async def ask(action='create', **kw):
        return json.loads(await sla_tools.schedule_sla_report(action, __user__={'id': lan.id}, **kw))

    assert 'đã qua' in (await ask(date='2020-01-01'))['error']
    assert 'người có tài khoản' in (await ask(date='2099-01-05', to=['ai@ngoai.com']))['error']
    asked = dict(date='2099-01-05', to=['hr@congty.vn'])
    assert (await ask(**asked))['status'] == 'needs_confirmation' and not (await ask('list'))['schedules']
    assert (await ask(**asked, confirm=True))['status'] == 'saved'
    assert (await ask(repeat='weekly', weekday=4))['status'] == 'saved'  # to themselves: at once
    assert 'error' in await ask(repeat='monthly', month_day=31) and 'error' in await ask(repeat='weekly', weekday=1, month='2027-01')
    planned = (await ask('list'))['schedules']
    assert len(planned) == 2 and (await ask('cancel', schedule_id=planned[0]['id']))['status'] == 'cancelled'
    assert len((await ask('list'))['schedules']) == 1


async def test_attachments_reach_both_kinds_of_mail_server(monkeypatch):
    import smtplib

    from open_webui.tracker import mailer

    kept = []

    class Server:
        def __init__(self, *a, **k): pass
        def __enter__(self): return self
        def __exit__(self, *a): pass
        def ehlo(self): pass
        def send_message(self, message, to_addrs): kept.append(message)

    monkeypatch.setattr(smtplib, 'SMTP', Server)
    s = {'method': 'smtp', 'sender': 'k9@congty.vn', 'smtp_host': 'x', 'smtp_port': 25, 'smtp_security': 'none'}
    await mailer.send('a@congty.vn', 'Báo cáo', '<p>x</p>', s, attachments=[('a.xlsx', b'PK1', sla_report.XLSX)])
    (part,) = kept[0].iter_attachments()
    assert part.get_filename() == 'a.xlsx' and part.get_content() == b'PK1' and part.get_content_type() == sla_report.XLSX
    with pytest.raises(mailer.MailError):
        await mailer.send('a@congty.vn', 'x', 'x', s, attachments=[('a', b'0' * 3_000_000, 'a/b')])

    sent = []

    class Answer:
        status = 202
        async def __aenter__(self): return self
        async def __aexit__(self, *a): pass

    class Session(Answer):
        def __init__(self, *a, **k): pass
        def post(self, url, json, headers):
            sent.append(json)
            return Answer()

    async def token(s):
        return 't'

    monkeypatch.setattr(mailer.aiohttp, 'ClientSession', Session)
    monkeypatch.setattr(mailer, '_access_token', token)
    graph = {'method': 'graph', 'sender': 'k9@congty.vn', 'tenant_id': 't', 'client_id': 'c', 'client_secret': 's'}
    await mailer.send('a@congty.vn', 'x', 'x', graph, attachments=[('a.xlsx', b'PK1', sla_report.XLSX)])
    assert sent[0]['message']['attachments'][0]['contentBytes'] == 'UEsx'
