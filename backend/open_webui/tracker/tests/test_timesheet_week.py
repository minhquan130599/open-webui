"""The hours a week asks for and the weekly email to people who are short of them. Uses the test database (never W's)."""
import datetime as dt

import pytest
import pytest_asyncio
from fastapi import HTTPException

from open_webui.tracker import mailer, router, timesheet, timesheet_week as weekly
from open_webui.tracker.service import TZ
from open_webui.tracker.tests.test_sla import _to, _user, clock, mails  # noqa: F401

pytestmark = pytest.mark.asyncio(loop_scope='module')
D = dt.date.fromisoformat
MONDAY = '2027-03-01'  # a week without holidays
WEEK = [f'2027-03-0{n}' for n in range(1, 8)]


@pytest_asyncio.fixture(loop_scope='module', autouse=True)
async def switched_on(clock):  # noqa: F811
    from open_webui.models.config import Config

    await Config.upsert({'remind.holidays': ['01-01', '2027-03-19'], weekly.DONE_KEY: {}, weekly.RETRY_KEY: 0, weekly.WHEN_KEY: 'fri',
                         weekly.ENABLE_KEY: True, weekly.HOURS_KEY: 40, weekly.TIME_KEY: '16:00', weekly.CHANNELS_KEY: []})
    clock('2027-03-05')
    yield
    await Config.upsert({weekly.ENABLE_KEY: False})


async def _team(*names):
    """A project with these people, the only one time is asked for."""
    from open_webui.models.channels import Channels, CreateChannelForm
    from open_webui.models.config import Config

    owner = await _user('Lan', role='admin')
    members = [await _user(name) for name in names]
    channel = await Channels.insert_new_channel(
        CreateChannelForm(name='tuan', type='group', user_ids=[m.id for m in members]), owner.id)
    for member in members:
        member.created_at = 1_700_000_000
        await _age(member)
    await Config.upsert({weekly.CHANNELS_KEY: [channel.id]})
    return channel, owner, members


async def _age(user):
    """Their account is older than the week."""
    from sqlalchemy import update

    from open_webui.internal.db import get_async_db_context
    from open_webui.models.users import User

    async with get_async_db_context() as db:
        await db.execute(update(User).where(User.id == user.id).values(created_at=1_700_000_000))
        await db.commit()


async def _log(channel, user, *hours, week=WEEK):
    for day, count in zip(week, hours):
        if count:
            await timesheet.add(channel.id, 'code', user.id, day, int(count * 60), '', by=user.id)


def _at(text):
    return dt.datetime.fromisoformat(text).replace(tzinfo=TZ)


def _sum(hours, today='2027-03-05', since=None, holidays=()):
    minutes = {day: int(h * 60) for day, h in zip(WEEK, hours)}
    got = weekly.summary(D(MONDAY), D(today), 40, minutes, list(holidays), since)
    return got['can'] / 60, got['thieu'] / 60, [d['ngay'][8:] for d in got['ngay'] if d['thieu']]


async def test_the_total_of_the_week_decides():
    assert _sum([8, 8, 8, 8, 8]) == (40, 0, [])
    assert _sum([10, 6, 8, 8, 8]) == (40, 0, [])  # a long day makes up for a short one
    assert _sum([8, 8, 4, 0, 8]) == (40, 12, ['03', '04'])
    assert _sum([8, 8, 8, 8, 0, 8]) == (40, 0, [])  # Saturday counts
    assert _sum([8, 0], today='2027-03-02') == (40, 8, ['02'])  # days to come are not missing yet


async def test_holidays_and_the_days_before_the_account_are_taken_off():
    assert _sum([8, 8, 8, 0, 8], holidays=['03-04']) == (32, 0, [])
    assert _sum([0, 0, 8, 8, 8], since=D(WEEK[2])) == (24, 0, [])


async def test_only_people_who_are_short_are_emailed_once(mails):  # noqa: F811
    channel, owner, (an, binh, chi, dung) = await _team('An', 'Bình', 'Chi', 'Dũng')
    await _log(channel, an, 8, 8, 8, 8, 8)
    await _log(channel, binh, 8, 8, 4, 0, 8)
    await _log(channel, chi, 9, 9, 9, 9, 4)
    assert await weekly.run_if_due(_at('2027-03-04T17:00')) is None  # not the day
    assert await weekly.run_if_due(_at('2027-03-05T15:59')) is None  # not the hour yet
    assert [(p['ten'], p['thieu']) for p in (await weekly.preview())['thieu']] == [('Bình', 720), ('Dũng', 2400)]
    assert not mails.sent  # looking sends nothing
    result = await weekly.run_if_due(_at('2027-03-05T16:00'))
    assert (result['sent'], result['full']) == (2, 2)
    assert not _to(mails, an) and not _to(mails, chi) and not _to(mails, owner)
    ((_, subject, body),) = _to(mails, binh)
    assert 'thiếu 12 giờ' in subject and 'Thứ Tư, 03/03' in body and 'Thiếu 4 giờ' in body and 'Thiếu 8 giờ' in body
    assert await weekly.run_if_due(_at('2027-03-05T16:01')) is None and len(mails.sent) == 2


async def test_a_failed_email_is_tried_again_without_repeating_the_others(mails, monkeypatch):  # noqa: F811
    channel, _, (an, binh) = await _team('An', 'Bình')
    send = mailer.send

    async def flaky(to, *args, **kwargs):
        if to == an.email:
            raise mailer.MailError('hỏng')
        return await send(to, *args, **kwargs)

    monkeypatch.setattr(mailer, 'send', flaky)
    assert (await weekly.run_if_due(_at('2027-03-05T16:00')))['failed'] == 1
    assert await weekly.run_if_due(_at('2027-03-05T16:05')) is None
    monkeypatch.setattr(mailer, 'send', send)
    assert (await weekly.run_if_due(_at('2027-03-05T16:16')))['sent'] == 1
    assert len(_to(mails, an)) == len(_to(mails, binh)) == 1


async def test_opted_out_people_and_monday(mails, clock):  # noqa: F811
    from open_webui.models.config import Config
    from open_webui.models.users import Users

    channel, _, (an, binh) = await _team('An', 'Bình')
    await Users.update_user_settings_by_id(an.id, {'ui': {mailer.USER_OPT_OUT: False}})
    await Config.upsert({weekly.WHEN_KEY: 'mon'})
    clock('2027-03-08')
    assert await weekly.run_if_due(_at('2027-03-05T16:00')) is None
    await weekly.run_if_due(_at('2027-03-08T16:00'))
    assert not _to(mails, an) and '01/03' in _to(mails, binh)[0][1]


async def test_a_holiday_moves_the_email_to_the_next_working_day():
    holidays = ['2027-03-19']
    assert weekly.send_day(D('2027-03-15'), 'fri', holidays) == D('2027-03-22')
    assert weekly.send_day(D('2027-03-08'), 'fri', holidays) == D('2027-03-12')


async def test_the_holidays_known_from_the_start():
    from open_webui.remind.settings import DEFAULT_HOLIDAYS as days, _coerce

    assert sorted(days) == _coerce('remind.holidays', days)  # every entry is a date the settings page takes
    tet = weekly.summary(D('2027-02-01'), D('2027-02-05'), 40, {}, days)
    assert (tet['can'], [d['ngay'] for d in tet['ngay'] if d['le']]) == (3 * 480, ['2027-02-04', '2027-02-05'])
    assert weekly.send_day(D('2027-02-01'), 'fri', days) == D('2027-02-11')


async def test_the_page_shows_the_week_and_the_settings_are_checked(mails):  # noqa: F811
    channel, owner, (an,) = await _team('An')
    outsider = await _user('Ngoài')
    await _log(channel, an, 8, 2)
    week = (await router.get_my_timesheet(MONDAY, WEEK[6], an))['week']
    assert (week['can'], week['da'], week['thieu']) == (2400, 600, 1800)
    assert (await router.get_my_timesheet(MONDAY, WEEK[6], owner))['week'] is None
    assert (await router.get_my_timesheet(MONDAY, WEEK[6], outsider))['week'] is None
    form = dict(enable=True, hours=40, when='fri', time='16:00', channels=[])
    for wrong in ({'hours': 0}, {'time': '25:00'}, {'channels': ['gone']}):
        with pytest.raises(HTTPException):
            await router.update_timesheet_week_settings(router.TimesheetWeekForm(**{**form, **wrong}), owner)
    assert (await router.update_timesheet_week_settings(router.TimesheetWeekForm(**{**form, 'hours': 44}), owner))['hours'] == 44
    await router.test_timesheet_week(owner)
    assert _to(mails, owner)[0][1].startswith('[Thử]')
