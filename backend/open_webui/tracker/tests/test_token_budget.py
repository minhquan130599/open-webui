from open_webui.tracker.token_budget import fits, estimate


def test_budget_reserves_output():
    messages = [{'role': 'user', 'content': 'Báo cáo tiến độ' * 100}]
    n = estimate(messages)
    assert fits(messages, 100, context=n+612)
    assert not fits(messages, 100, context=n+611)
