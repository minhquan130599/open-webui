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
