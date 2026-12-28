"""SLA of overdue work: emails on working days 1, 3 and 5 after the deadline, "Không đạt SLA" once day 5 is over, the
exemption, and the deadline of overdue work that only a manager moves. Uses the test database (never W's)."""
import datetime as dt
import uuid

import pytest
import pytest_asyncio
from fastapi import HTTPException

from open_webui.tracker import edits, mailer, mywork, permits, router, sla
from open_webui.tracker.schema import ProjectState, WorkItem
from open_webui.tracker.tests.test_edits import _channel, _items, _post, _run

pytestmark = pytest.mark.asyncio(loop_scope='module')
HOLIDAYS = ['01-01']
D = dt.date.fromisoformat


async def _user(name: str, role: str = 'user', email: str = ''):
    from open_webui.models.users import Users

    return await Users.insert_new_user(str(uuid.uuid4()), name, email or f'{uuid.uuid4().hex}@test.local', role=role)


@pytest_asyncio.fixture(loop_scope='module')
async def owner():
    return await _user('Lan')


@pytest_asyncio.fixture(loop_scope='module', autouse=True)
async def switched_on():
    from open_webui.models.config import Config

    await Config.upsert({sla.ENABLE_KEY: True, sla.START_KEY: '2026-12-21', 'remind.holidays': HOLIDAYS})
    yield
    await Config.upsert({sla.ENABLE_KEY: False})


@pytest.fixture
def clock(monkeypatch):
    """Sets the day the tracker believes it is."""

    def at(day: str):
        monkeypatch.setattr(mywork, 'today', lambda: day)
        monkeypatch.setattr(edits, 'today', lambda: day)

    at('2026-12-21')
    return at


@pytest.fixture
def mails(monkeypatch):
    sent = []

    async def send(to, subject, body, *args, **kwargs):
        if mails_down:
            raise mailer.MailError('máy chủ thư không trả lời')
        sent.append((to, subject, body))
        return []

    mails_down: list = []
    send.down = mails_down
    monkeypatch.setattr(mailer, 'send', send)
    sent_box = type('Box', (), {'sent': sent, 'down': mails_down})()
    return sent_box


async def _work(owner, worker, monkeypatch, han='2026-12-25', ten='Đề xuất gói sản phẩm'):
    from open_webui.models.channels import Channels

    channel = await _channel(owner)
    await Channels.join_channel(channel.id, worker.id)
    await _post(channel.id, owner.id, f'{ten} hạn {han}')
    await _run(channel.id, {'hang_muc_moi': [{'ten': ten, 'han': han, 'nguon': ['m1']}]}, monkeypatch)
    item = (await _items(channel.id))[ten]
    await edits.edit_item(channel.id, item['id'], await edits.owner_fields(channel.id, [worker.id]), user=owner, notify=False)
    return channel, item


async def _day(day, clock):
    clock(day)
    return await sla.run(D(day))


def _to(box, user):
    return [m for m in box.sent if m[0] == user.email]


async def _lines(user, month, key='khong_dat', channel=None):
    return [r for r in (await sla.view(user, month))[key] if not channel or r['channel_id'] == channel.id]


async def test_working_days_leave_out_weekends_and_holidays():
    due = D('2026-12-25')  # a Friday
    counts = {d: sla.working_days_after(due, D(d), HOLIDAYS) for d in
              ('2026-12-26', '2026-12-27', '2026-12-28', '2026-12-30', '2026-12-31', '2027-01-01', '2027-01-04', '2027-01-05')}
    assert list(counts.values()) == [0, 0, 1, 3, 4, 4, 5, 6]
    assert sla.last_day(due, HOLIDAYS) == D('2027-01-04') and sla.last_day(D('2026-12-21'), []) == D('2026-12-28')
    assert not sla.is_working_day(D('2027-01-01'), HOLIDAYS) and not sla.is_working_day(D('2026-12-26'), [])


async def test_emails_on_days_1_3_5_then_the_sla_is_missed(owner, monkeypatch, clock, mails):
    an = await _user('An')
    channel, item = await _work(owner, an, monkeypatch)
    for n in range(12):  # 25/12 .. 05/01, run twice each day
        day = (D('2026-12-25') + dt.timedelta(days=n)).isoformat()
        before = len(_to(mails, an))
        await _day(day, clock)
        await _day(day, clock)
        assert len(_to(mails, an)) - before == (1 if day in ('2026-12-28', '2026-12-30', '2027-01-04') else 0), day
        missed = await _lines(an, '2027-01', channel=channel) if day >= '2027-01-01' else []
        assert bool(missed) == (day == '2027-01-05')
    assert '04/01/2027' in _to(mails, an)[0][1] and 'nhắc lần 3/3' in _to(mails, an)[2][2]
    line = missed[0]
    assert (line['vi_pham_ngay'], line['han_cuoi'], line['tinh_trang']) == ('2027-01-05', '2027-01-04', 'chua_hoan_thanh')
    assert [m['moc'] for m in line['email']] == [1, 3, 5] and not line['thieu_email']

    # Not a status: the work is updated as before; done late, the missed SLA stays.
    await edits.edit_item(channel.id, item['id'], {'tien_do': 80}, user=an, notify=False)
    clock('2027-01-07')
    await edits.edit_item(channel.id, item['id'], {'trang_thai': 'hoan_thanh'}, user=an, notify=False)
    line = (await _lines(an, '2027-01', channel=channel))[0]
    assert (line['tinh_trang'], line['hoan_thanh_luc'], line['xong_truoc']) == ('hoan_thanh', '2027-01-07', False)
    before = len(mails.sent)
    await _day('2027-01-08', clock)
    assert len(await _lines(an, '2027-01', channel=channel)) == 1 and not [m for m in mails.sent[before:] if m[0] == an.email]


async def test_work_done_in_time_or_updated_only(owner, monkeypatch, clock, mails):
    an, binh = await _user('An'), await _user('Bình')
    done, item = await _work(owner, an, monkeypatch)
    noted, other = await _work(owner, binh, monkeypatch)
    await _day('2026-12-28', clock)
    clock('2026-12-31')
    await edits.edit_item(done.id, item['id'], {'trang_thai': 'hoan_thanh'}, user=an, notify=False)
    await edits.edit_item(noted.id, other['id'], {'tien_do': 90, 'vuong_mac': 'chờ khách'}, user=binh, notify=False)
    for day in ('2027-01-04', '2027-01-05'):
        await _day(day, clock)
    assert len(_to(mails, an)) == 1 and not await _lines(an, '2027-01', channel=done)
    assert len(await _lines(binh, '2027-01', channel=noted)) == 1  # an update is not enough


async def test_a_deadline_moved_by_a_manager_starts_again(owner, monkeypatch, clock, mails):
    an = await _user('An')
    channel, item = await _work(owner, an, monkeypatch)
    await _day('2026-12-28', clock)
    await edits.edit_item(channel.id, item['id'], {'han': '2027-01-08'}, user=owner, notify=False)
    await _day('2027-01-05', clock)
    assert len(_to(mails, an)) == 1 and not await _lines(an, '2027-01', channel=channel)
    await _day('2027-01-11', clock)
    assert len(_to(mails, an)) == 2 and 'nhắc lần 1/3' in _to(mails, an)[1][2]


async def test_a_member_moving_an_overdue_deadline_waits_for_the_manager(owner, monkeypatch, clock, mails):
    from open_webui.tracker.models import Trackers

    an = await _user('An')
    channel, item = await _work(owner, an, monkeypatch)

    async def now():
        state = (await Trackers.get_state(channel.id)).state
        return next(i for i in state['hang_muc'] if i['id'] == item['id']), state['cho_xac_nhan']

    # Not overdue yet: moved at once, as always.
    clock('2026-12-24')
    assert not (await router._edit(channel.id, item['id'], {'han': '2026-12-28'}, an))['cho_duyet']
    clock('2026-12-29')
    answer = await router._edit(channel.id, item['id'], {'han': '2027-01-20', 'tien_do': 40}, an)
    work, waiting = await now()
    assert answer['cho_duyet'] and (work['han'], work['tien_do']) == ('2026-12-28', 40) and len(waiting) == 1
    await router._edit(channel.id, item['id'], {'han': '2027-01-20'}, an)
    assert len((await now())[1]) == 1  # asked twice, waiting once
    with pytest.raises(edits.EditError):
        await edits.resolve_pending(channel.id, waiting[0]['id'], True, user=an, notify=False)
    # Applied again after a rebuild, once.
    state = (await Trackers.get_state(channel.id)).state
    again = await edits.replay(channel.id, {**state, 'cho_xac_nhan': []}, None)
    assert [p['ten'] for p in again['cho_xac_nhan']] == [waiting[0]['ten']]
    await edits.resolve_pending(channel.id, waiting[0]['id'], True, user=owner, notify=False)
    work, waiting = await now()
    assert work['han'] == '2027-01-20' and not waiting


async def test_a_message_moving_an_overdue_deadline_waits_too(clock):
    old = WorkItem(id='a', ten='Khảo sát', han='2026-12-25', trang_thai='dang_lam')

    def gate(day, sender, due_from='2026-12-21'):
        new = old.model_copy(deep=True)
        new.han, new.tien_do, new.nguon, new.bang_chung = '2027-01-20', 60, ['msg:1'], {'han': ['msg:1'], 'tien_do': ['msg:1']}
        people = permits.Senders(level='moi_nguoi', by_source={'msg:1': sender}, names={'an': 'An'},
                                 rights={'an': (False, False), 'pm': (False, True)}, due_from=due_from)
        state = ProjectState(hang_muc=[new])
        return permits.gate(state, {'a': old.model_copy(deep=True)}, people, day), state.hang_muc[0]

    waiting, item = gate('2026-12-29', 'an')
    assert len(waiting) == 1 and (item.han, item.tien_do) == ('2026-12-25', 60)
    for args in (('2026-12-24', 'an'), ('2026-12-29', 'pm'), ('2026-12-29', 'an', None), ('2026-12-29', 'an', '2027-01-01')):
        waiting, item = gate(*args)
        assert not waiting and item.han == '2027-01-20', args


async def test_failed_emails_are_tried_again_and_flagged(owner, monkeypatch, clock, mails):
    an = await _user('An')
    channel, _ = await _work(owner, an, monkeypatch)
    mails.down.append(1)
    assert (await _day('2026-12-28', clock))['failed']
    assert (await _lines(an, '2026-12', 'dang_nhac', channel))[0]['loi']['ly_do'] == 'máy chủ thư không trả lời'
    mails.down.clear()
    await _day('2026-12-28', clock)
    assert len(_to(mails, an)) == 1
    mails.down.append(1)
    await _day('2026-12-30', clock)  # the second email never goes out
    mails.down.clear()
    await _day('2026-12-31', clock)
    assert len(_to(mails, an)) == 1  # day 4 does not make up for day 3
    await _day('2027-01-04', clock)
    await _day('2027-01-05', clock)
    line = (await _lines(an, '2027-01', channel=channel))[0]
    assert line['thieu_email'] and [m['moc'] for m in line['email']] == [1, 5]


async def test_who_sees_and_who_exempts(owner, monkeypatch, clock, mails):
    from open_webui.models.groups import GroupForm, Groups

    an, binh, hr = await _user('An'), await _user('Bình'), await _user('HR')
    channel, _ = await _work(owner, an, monkeypatch)
    await _day('2027-01-05', clock)
    group = await Groups.insert_new_group(owner.id, GroupForm(name=uuid.uuid4().hex, description='',
                                                              permissions={'features': {'timesheet_all': True}}))
    await Groups.add_users_to_group(group.id, [hr.id])
    seen = {u.name: len(await _lines(u, '2027-01', channel=channel)) for u in (owner, an, binh, hr)}
    assert seen == {'Lan': 1, 'An': 1, 'Bình': 0, 'HR': 1}
    line = (await _lines(owner, '2027-01', channel=channel))[0]
    assert line['can_exempt'] and not (await _lines(hr, '2027-01', channel=channel))[0]['can_exempt']
    for user in (an, hr):
        with pytest.raises(HTTPException) as error:
            await router.exempt_sla(line['id'], router.SlaExemptForm(ly_do='chờ khách'), user=user)
        assert error.value.status_code == 403
    await router.exempt_sla(line['id'], router.SlaExemptForm(ly_do='chờ khách hàng'), user=owner)
    view = await sla.view(an, '2027-01')
    assert view['khong_dat'][0]['mien_tru']['ly_do'] == 'chờ khách hàng'
    assert (view['theo_nguoi'][0]['khong_dat'], view['theo_nguoi'][0]['mien_tru']) == (0, 1)
    await router.exempt_sla(line['id'], router.SlaExemptForm(), user=owner)
    assert (await sla.view(an, '2027-01'))['theo_nguoi'][0]['khong_dat'] == 1
    with pytest.raises(HTTPException):
        await router.get_sla('2027-13', user=an)


async def test_off_before_the_start_day_and_once_a_day(owner, monkeypatch, clock, mails):
    from open_webui.models.config import Config
    from open_webui.tracker.service import TZ

    an = await _user('An')
    old, _ = await _work(owner, an, monkeypatch, han='2026-12-18')  # due before the start day
    await _day('2027-01-05', clock)
    assert not _to(mails, an) and not await _lines(an, '2027-01', channel=old)

    calls = []

    async def run(day, keep=None):
        calls.append(day)
        return {'sent': 0, 'failed': len(calls) == 1, 'skipped': 0, 'missed': 0}

    monkeypatch.setattr(sla, 'run', run)
    await Config.upsert({sla.TIME_KEY: '08:30', sla.LAST_RUN_KEY: None, sla.RETRY_KEY: 0})
    at = lambda text: dt.datetime.fromisoformat(text).replace(tzinfo=TZ)
    counts = []
    for text in ('2027-01-05T08:29', '2027-01-05T08:30', '2027-01-05T08:40', '2027-01-05T08:46', '2027-01-05T10:00', '2027-01-09T09:00'):
        await sla.run_if_due(at(text))
        counts.append(len(calls))
    assert counts == [0, 1, 1, 2, 2, 2]  # not yet, failed, wait 15 min, again, done for today, a Saturday
    await Config.upsert({sla.ENABLE_KEY: False})
    assert await sla.lock_start('any') is None and await sla.run_if_due(at('2027-01-06T09:00')) is None
    await Config.upsert({sla.ENABLE_KEY: True})
