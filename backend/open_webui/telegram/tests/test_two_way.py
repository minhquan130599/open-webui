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


def test_asking_directly_uses_the_chosen_model_then_the_users_default_then_knight():
    from types import SimpleNamespace

    user = SimpleNamespace(settings=SimpleNamespace(ui={'models': ['qwen-27b']}))
    assert ask.default_model_id(user, MODELS, 'Knight') == 'Knight'
    assert ask.default_model_id(user, MODELS) == 'qwen-27b'
    assert ask.default_model_id(SimpleNamespace(settings=None), MODELS) == 'Knight'
    assert ask.default_model_id(SimpleNamespace(settings=None), []) is None


def test_the_channel_buttons_call_knight_like_typing_at_knight():
    from open_webui.telegram import keyboards as kb

    assert ask.knight_call(MODELS) == '<@M:Knight|Knight>'
    assert ask.knight_call(MODELS[1:]) == '<@M:qwen-27b|Qwen 27B>'
    assert ask.knight_call([]) == ''
    rows = [b['text'] for row in kb.channel_keyboard('du-an')['keyboard'] for b in row]
    assert kb.EXPORT in rows and kb.CHAT in rows and all(p in rows for p in kb.PRESETS)
    assert [b['callback_data'] for b in kb.export_formats()['inline_keyboard'][0]] == ['exp:pdf', 'exp:docx', 'exp:xlsx']
    assert kb.CHAT in [b['text'] for row in kb.main_keyboard()['keyboard'] for b in row]


def test_asking_directly_carries_who_the_user_is_like_the_web():
    # "công việc của tôi" asked through /chat: Knight did not know which account "tôi" is.
    import datetime as dt
    from types import SimpleNamespace

    user = SimpleNamespace(name='Đỗ Văn A', email='a@ncs.vn',
                           settings=SimpleNamespace(ui={'system': 'Trả lời ngắn. Tôi là {{USER_NAME}}.',
                                                        'params': {'temperature': 0.2, 'seed': None}}))
    now = dt.datetime(2026, 12, 2, 9, 30, tzinfo=dt.timezone(dt.timedelta(hours=7)))
    context = ask.web_context(user, now)
    assert context['variables']['{{USER_NAME}}'] == 'Đỗ Văn A' and context['variables']['{{USER_EMAIL}}'] == 'a@ncs.vn'
    assert context['variables']['{{CURRENT_DATE}}'] == '2026-12-02'
    assert context['system'].startswith('Trả lời ngắn. Tôi là {{USER_NAME}}.') and '"Đỗ Văn A", email a@ncs.vn' in context['system']
    assert context['params'] == {'temperature': 0.2}
    bare = ask.web_context(SimpleNamespace(name='B', email='', settings=None), now)
    assert bare['system'].startswith('Người dùng đang hỏi') and bare['params'] == {}


def test_k9_command_and_at_k9_call_knight():
    # Telegram cannot suggest "@Knight" (not a Telegram account); "/" lists /k9. A bare /k9 opens a reply box.
    from open_webui.telegram import bot

    assert ask.k9_question('/k9 tiến độ dự án thế nào?') == 'tiến độ dự án thế nào?'
    assert ask.k9_question('/k9@ncs_bot  việc quá hạn ') == 'việc quá hạn'
    assert ask.k9_question('/knight việc quá hạn') == 'việc quá hạn'
    assert ask.k9_question('@K9 có gì mới') == 'có gì mới'
    assert ask.k9_question('/k9') == '' and ask.k9_question('cập nhật việc') is None
    assert 'k9' in [c for c, _ in bot.COMMANDS]
    call = '<@M:Knight|Knight>'
    assert ask.call_k9('nhờ @k9 tóm tắt, cả @K9.', call) == (f'nhờ {call} tóm tắt, cả {call}.', 2)
    assert ask.call_k9('email a@k9x.vn và @k99', call) == ('email a@k9x.vn và @k99', 0)


def test_a_file_read_but_not_indexed_is_reported_as_a_server_problem():
    # W 03/12: the embedding server answered 404, every file "could not be read" although its text was extracted.
    assert 'embedding' in ask.failed_file_message({'status': 'failed', 'content': 'Báo cáo tháng 11'})
    assert 'file hỏng' in ask.failed_file_message({'status': 'failed', 'content': ''})
