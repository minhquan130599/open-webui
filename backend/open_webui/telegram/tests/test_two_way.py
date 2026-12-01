"""Two-way chat: calling Knight from Telegram and what a channel sends back, by the admin's mode (no database)."""

from open_webui.telegram import ask, relay

MODELS = [{'id': 'Knight', 'name': 'Knight'}, {'id': 'qwen-27b', 'name': 'Qwen 27B'}]


def _mention(text: str, word: str) -> dict:
    # Telegram counts offsets in UTF-16 code units.
    before = text[: text.index(word)]
    return {'type': 'mention', 'offset': len(before.encode('utf-16-le')) // 2, 'length': len(word)}


def test_a_message_without_a_call_stays_ordinary_chat():
    text = 'Anh Hoàng ơi, mai họp lúc 9h nhé'
    assert ask.mention_models(text, [], MODELS) == (text, 0)


def test_knight_typed_in_telegram_calls_the_model_like_on_the_web():
    text = '@Knight tiến độ dự án thế nào?'
    content, called = ask.mention_models(text, [_mention(text, '@Knight')], MODELS)
    assert content == '<@M:Knight|Knight> tiến độ dự án thế nào?' and called == 1


def test_the_call_is_found_after_emoji_and_in_any_case():
    text = '👋 chào @knight, tóm tắt giúp'
    content, called = ask.mention_models(text, [_mention(text, '@knight')], MODELS)
    assert content == '👋 chào <@M:Knight|Knight>, tóm tắt giúp' and called == 1


def test_a_mention_that_is_not_a_model_is_left_as_it_is():
    text = '@hoangnh xem giúp em'
    assert ask.mention_models(text, [_mention(text, '@hoangnh')], MODELS) == (text, 0)


def test_by_default_only_answers_of_knight_go_back():
    # 'knight': the asking flow sends the answer; the relay sends nothing else.
    assert relay.recipients('knight', 'a', {'b'}, {'c'}, is_answer=False) == set()
    assert relay.recipients('off', 'a', {'b'}, {'c'}, is_answer=False) == set()


def test_mentions_mode_sends_messages_that_mention_the_user():
    assert relay.recipients('mentions', 'a', {'b'}, {'c'}, is_answer=False) == {'b'}
    assert relay.recipients('mentions', 'a', set(), {'c'}, is_answer=True) == set()


def test_all_mode_sends_every_message_to_those_watching_but_not_to_the_author():
    assert relay.recipients('all', 'a', {'b'}, {'a', 'c'}, is_answer=False) == {'b', 'c'}
    assert relay.recipients('all', 'a', set(), {'a', 'c'}, is_answer=True) == {'c'}
