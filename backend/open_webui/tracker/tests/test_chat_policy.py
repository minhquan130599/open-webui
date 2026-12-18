"""Chat context must be supplied even when there is no write tool to invoke."""

import pytest

from open_webui.tracker.chat_policy import project_work_chat_policy


@pytest.mark.parametrize('chat_id', [None, '', 'private-chat', 'temporary:session', 'telegram:private', 'channel:'])
def test_outside_chat_with_writes_disabled_gets_explicit_refusal_policy(chat_id):
    policy = project_work_chat_policy(chat_id, tracker_enabled=True, chat_edits_enabled=False)
    assert 'CHAT NGOÀI KÊNH' in policy and 'đang TẮT' in policy
    assert 'KHÔNG được tracker' in policy and 'phải báo rõ không thể' in policy
    assert 'Vẫn được trả lời câu hỏi' in policy and 'bản nháp' in policy


def test_current_channel_can_acknowledge_messages_but_must_not_claim_a_completed_write():
    policy = project_work_chat_policy('channel:project', tracker_enabled=True, chat_edits_enabled=False)
    assert 'TRONG KÊNH' in policy and 'bất đồng bộ' in policy
    assert 'không khẳng định đã lưu' in policy and 'đang TẮT' not in policy


def test_enabled_private_chat_still_requires_an_actual_successful_tool_result():
    policy = project_work_chat_policy('private', tracker_enabled=True, chat_edits_enabled=True)
    assert 'không tự đi vào tracker' in policy and 'trả kết quả thành công' in policy


def test_disabled_tracker_does_not_inject_channel_processing_instructions():
    assert project_work_chat_policy('channel:project', tracker_enabled=False, chat_edits_enabled=False) == ''


def test_channel_with_edits_tells_the_assistant_to_record_what_is_said_to_it():
    # The tracker leaves messages said to the assistant to it, so "it records itself" would lose the work.
    policy = project_work_chat_policy('channel:project', tracker_enabled=True, chat_edits_enabled=False,
                                      channel_edits_enabled=True)
    assert 'KHÔNG đọc tin trợ lý đang trả lời' in policy and 'tự ghi bằng update_project_work' in policy
    assert 'không cần gọi' not in policy


def test_channel_answer_facts_follow_the_channel_edit_switch(monkeypatch):
    from open_webui.routers import channels
    from open_webui.tracker import config

    monkeypatch.setattr(config, 'TRACKER_ENABLE_CHANNEL_EDITS', True)
    on = channels.tracker_facts()
    assert 'update_project_work' in on and 'You have no tool' not in on
    monkeypatch.setattr(config, 'TRACKER_ENABLE_CHANNEL_EDITS', False)
    off = channels.tracker_facts()
    assert 'You have no tool' in off and 'open_in_terminal' in off
