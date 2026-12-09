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
