"""Scheduled reminders: when they go out, who receives them, what each person gets (no database)."""

import asyncio
import datetime as dt
from types import SimpleNamespace

import pytest

from open_webui.remind import schedule, service
from open_webui.reports.schedule import TZ


def _at(text: str) -> dt.datetime:
    return dt.datetime.fromisoformat(text).replace(tzinfo=TZ)


def _when(ns: int) -> str:
    return dt.datetime.fromtimestamp(ns / 1e9, TZ).strftime('%Y-%m-%d %H:%M')


def test_weekly_reminder_goes_out_on_the_chosen_days_and_times():
    timing = schedule.normalize_timing({'frequency': 'weekly', 'weekdays': [4], 'times': ['15:00']})
    # Friday 27/11/2026 14:00 -> the same day 15:00; after it -> the next Friday
    assert _when(schedule.next_run(timing, [], _at('2026-11-27T14:00'))) == '2026-11-27 15:00'
    assert _when(schedule.next_run(timing, [], _at('2026-11-27T15:00'))) == '2026-12-04 15:00'


def test_public_holidays_are_skipped_when_asked():
    timing = schedule.normalize_timing({'frequency': 'daily', 'times': ['08:00'], 'skip_holidays': True})
    assert _when(schedule.next_run(timing, ['04-30', '05-01'], _at('2026-04-29T09:00'))) == '2026-05-02 08:00'
    timing['skip_holidays'] = False
    assert _when(schedule.next_run(timing, ['04-30', '05-01'], _at('2026-04-29T09:00'))) == '2026-04-30 08:00'
    assert schedule.is_holiday(dt.date(2027, 2, 6), ['2027-02-06'])


def test_a_one_time_reminder_has_no_next_time_once_past():
    timing = schedule.normalize_timing({'frequency': 'once', 'date': '2026-12-05', 'times': ['09:00']})
    assert _when(schedule.next_run(timing, [], _at('2026-12-01T10:00'))) == '2026-12-05 09:00'
    assert schedule.next_run(timing, [], _at('2026-12-05T09:00')) is None


def test_last_day_of_the_month():
    timing = schedule.normalize_timing({'frequency': 'monthly', 'month_day': -1, 'times': ['10:00']})
    assert _when(schedule.next_run(timing, [], _at('2027-02-01T00:00'))) == '2027-02-28 10:00'


def test_wrong_timing_is_refused_in_words():
    for raw in ({'frequency': 'weekly', 'weekdays': [], 'times': ['08:00']}, {'frequency': 'daily', 'times': ['25:00']},
                {'frequency': 'daily', 'times': []}, {'frequency': 'once', 'date': 'mai', 'times': ['08:00']}):
        with pytest.raises(ValueError):
            schedule.normalize_timing(raw)


def _member(id, admin=False):
    return {'id': id, 'name': id.upper(), 'email': f'{id}@x.vn', 'is_admin': admin, 'is_owner': False,
            'is_manager': False, 'left': False}


@pytest.fixture
def two_channels(monkeypatch):
    from open_webui.models.channels import Channels
    from open_webui.models.users import Users
    from open_webui.tracker import team

    teams = {
        'c1': {'members': [_member('maker'), _member('huong'), _member('nam'), _member('son', admin=True)],
               'roles': [{'key': 'am', 'ten': 'AM', 'ids': ['huong', 'son']}]},
        'c2': {'members': [_member('huong'), _member('uyen')], 'roles': []},
    }

    async def get_channel(channel_id):
        return SimpleNamespace(id=channel_id, name=f'kenh-{channel_id}')

    async def get_team(channel):
        return teams[channel.id]

    async def users_by_ids(ids):
        return [SimpleNamespace(id=i, role='user') for i in ids]

    monkeypatch.setattr(Channels, 'get_channel_by_id', get_channel)
    monkeypatch.setattr(team, 'team', get_team)
    monkeypatch.setattr(Users, 'get_users_by_user_ids', users_by_ids)


def _resolve(config):
    base = {'targets': [], 'people': [], 'groups': [], 'include_admins': False, 'copy_me': False}
    return asyncio.run(service.resolve('maker', {**base, **config}))


def test_whole_channel_leaves_out_admins_and_the_maker(two_channels):
    got = _resolve({'targets': [{'channel_id': 'c1', 'mode': 'all', 'user_ids': [], 'roles': []}]})
    assert sorted(got) == ['huong', 'nam']
    got = _resolve({'targets': [{'channel_id': 'c1', 'mode': 'all', 'user_ids': [], 'roles': []}], 'include_admins': True, 'copy_me': True})
    assert sorted(got) == ['huong', 'maker', 'nam', 'son']


def test_a_person_in_two_channels_gets_one_message_naming_both(two_channels):
    got = _resolve({'targets': [{'channel_id': 'c1', 'mode': 'all', 'user_ids': [], 'roles': []},
                                {'channel_id': 'c2', 'mode': 'all', 'user_ids': [], 'roles': []}]})
    assert got['huong'] == ['c1', 'c2'] and got['uyen'] == ['c2']
    message = service.compose({'title': 'Nộp báo cáo tuần', 'body': 'Cập nhật trước 17:00', 'with_due': False},
                              {'c1': 'kenh-c1', 'c2': 'kenh-c2'}, got['huong'], [], 'Hương', several=True)
    assert message['title'] == 'Nộp báo cáo tuần · 2 kênh'
    assert 'Cập nhật trước 17:00' in message['text'] and '#kenh-c1, #kenh-c2' in message['text']


def test_picked_people_and_roles_only_count_members_of_the_channel(two_channels):
    got = _resolve({'targets': [{'channel_id': 'c1', 'mode': 'pick', 'user_ids': ['nam', 'uyen'], 'roles': []}]})
    assert sorted(got) == ['nam']  # uyen is not in c1
    got = _resolve({'targets': [{'channel_id': 'c1', 'mode': 'roles', 'user_ids': [], 'roles': ['am']}]})
    assert sorted(got) == ['huong']  # son is an admin


def test_each_person_sees_their_own_due_items():
    item = SimpleNamespace(channel_name='kenh-c1', ten='Khảo sát CB10021', han='2026-12-02', bucket='week')
    message = service.compose({'title': 'Nhắc', 'body': 'Nội dung', 'with_due': True}, {'c1': 'kenh-c1'}, ['c1'], [item],
                              'Hương', several=False)
    assert message['title'] == 'Nhắc'
    assert 'Khảo sát CB10021 – hạn 02/12' in message['text'] and 'Khảo sát CB10021' in message['telegram']
