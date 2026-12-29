import pytest


@pytest.fixture(autouse=True)
def _no_stored_reading():
    """Answers about spreadsheets and file readings are kept in memory and in the database (extract._ask_table,
    fastrows row memory): every test starts without them and never stores any."""
    from open_webui.tracker import extract, fastrows

    extract.STORE_TABLE_ANSWERS = False
    extract._table_answers.clear()
    fastrows._memory.clear()
    yield
    extract._table_answers.clear()
    fastrows._memory.clear()


@pytest.fixture(autouse=True)
def _no_hours_in_messages(request, monkeypatch):
    """No model is asked which messages report time spent, but in the tests about it (marked hours_in_messages)."""
    if request.node.get_closest_marker('hours_in_messages'):
        return
    from open_webui.tracker import timelog

    async def none(*args, **kwargs):
        return {}

    monkeypatch.setattr(timelog, 'read_messages', none)


def pytest_configure(config):
    config.addinivalue_line('markers', 'hours_in_messages: the hours typed in messages are read (timelog.read_messages)')
