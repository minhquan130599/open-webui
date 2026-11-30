"""Spreadsheets other than .xlsx are read too: .ods (odfpy) and .xlsb (pyxlsb) go through pandas with their engine."""

import importlib.util

import pytest

from open_webui.file_pipeline import tables
from open_webui.utils.file_structure import is_spreadsheet


def test_all_spreadsheet_kinds_are_recognized():
    for name in ('a.xlsx', 'a.xlsm', 'a.xls', 'a.xlsb', 'a.ods', 'a.csv', 'a.tsv'):
        assert is_spreadsheet(name)


@pytest.mark.skipif(importlib.util.find_spec('odf') is None, reason='odfpy not installed')
def test_an_ods_file_is_read(tmp_path):
    import pandas as pd

    path = tmp_path / 'ke_hoach.ods'
    pd.DataFrame([['Việc', 'Phụ trách', 'Hạn'], ['Khảo sát', 'Long', '30/11/2026']]).to_excel(
        path, engine='odf', header=False, index=False, sheet_name='KH'
    )
    sheets = tables.read_grid(str(path), 'ke_hoach.ods', True)
    assert sheets[0]['name'] == 'KH' and sheets[0]['rows'][1][:2] == ['Khảo sát', 'Long']


def test_xlsb_and_ods_ask_pandas_for_their_engine(monkeypatch):
    seen = []

    def fake_read_excel(path, **kwargs):
        seen.append(kwargs.get('engine'))
        return {}

    import pandas as pd

    monkeypatch.setattr(pd, 'read_excel', fake_read_excel)
    tables.read_grid('x.xlsb', 'x.xlsb', True)
    tables.read_grid('x.ods', 'x.ods', True)
    assert seen == ['pyxlsb', 'odf']
