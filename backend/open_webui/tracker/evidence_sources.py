"""Lossless source packaging. No task detection, keyword rules or name matching lives here.

Workbook cells retain coordinates; chunk boundaries are transport limits only. The opening rows and merged
ranges are context, never a code-selected header. A changed opening invalidates all affected block digests.
"""

import csv
import datetime as dt
import hashlib
import json
from pathlib import Path

SOURCE_VERSION = 1
BLOCK_CHARS = 16_000
BLOCK_ROWS = 40


def dumps(value) -> str:
    return json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(',', ':'), default=str)


def digest(value) -> str:
    return hashlib.sha256(dumps(value).encode('utf-8')).hexdigest()


def cell_value(value):
    if isinstance(value, (dt.datetime, dt.date, dt.time)):
        return value.isoformat()
    return value


def read_workbook(path: str, filename: str) -> list[dict]:
    suffix = Path(filename).suffix.lower()
    if suffix in ('.xlsx', '.xlsm'):
        return _read_ooxml(path)
    if suffix in ('.csv', '.tsv'):
        raw = Path(path).read_bytes()
        try:
            text = raw.decode('utf-8-sig')
        except UnicodeDecodeError:
            text = raw.decode('utf-16')
        from io import StringIO

        delimiter = '\t' if suffix == '.tsv' else ','
        if suffix == '.csv':
            try:
                delimiter = csv.Sniffer().sniff(text[:8192]).delimiter
            except csv.Error:
                pass
        grid = list(csv.reader(StringIO(text), delimiter=delimiter))
        return from_grid([{'name': 'CSV', 'rows': grid}])
    import pandas as pd

    engine = {'.xlsb': 'pyxlsb', '.ods': 'odf'}.get(suffix)
    frames = pd.read_excel(path, sheet_name=None, header=None, dtype=object, engine=engine)
    return from_grid(
        [{'name': name, 'rows': frame.where(pd.notna(frame), None).values.tolist()} for name, frame in frames.items()]
    )


def _read_ooxml(path: str) -> list[dict]:
    import openpyxl

    # Preserve formula and cached value. Walk stored cells rather than the rectangle up to max_row/max_column:
    # formatting a distant empty cell must not make a 25 KB file iterate billions of empty coordinates.
    values = openpyxl.load_workbook(path, data_only=True)
    try:
        formulas = openpyxl.load_workbook(path, data_only=False)
        try:
            return [_ooxml_sheet(ws, formulas[ws.title]) for ws in values.worksheets]
        finally:
            formulas.close()
    finally:
        values.close()


def _ooxml_sheet(values, formulas) -> dict:
    rows = {}
    # openpyxl has no public sparse-cell iterator. This adapter is isolated and regression-tested against
    # styled empty cells, formulas and merges; no business meaning is inferred from cell positions.
    for row, column in sorted(formulas._cells):
        formula = formulas.cell(row, column)
        cell = values.cell(row, column)
        if cell.value is None and formula.value is None:
            continue
        entry = {'cell': cell.coordinate, 'value': cell_value(cell.value)}
        if formula.data_type == 'f':
            entry['formula'] = formula.value
        rows.setdefault(row, []).append(entry)
    return {
        'name': values.title,
        'rows': [{'row': r, 'cells': c} for r, c in rows.items()],
        'merged': [str(r) for r in formulas.merged_cells.ranges],
    }


def from_grid(sheets: list[dict]) -> list[dict]:
    """Adapter for grid fixtures and non-OOXML readers. No row is discarded based on its contents."""
    from openpyxl.utils import get_column_letter

    out = []
    for sheet in sheets:
        rows = []
        for number, values in enumerate(sheet.get('rows') or [], 1):
            entries = [
                {'cell': f'{get_column_letter(col)}{number}', 'value': cell_value(value)}
                for col, value in enumerate(values, 1)
                if value is not None and value != ''
            ]
            if entries:
                rows.append({'row': number, 'cells': entries})
        out.append({'name': sheet['name'], 'rows': rows, 'merged': sheet.get('merged') or []})
    return out


def workbook_blocks(sheets: list[dict]) -> list[dict]:
    blocks = []
    manifest = [{'name': s['name'], 'nonempty_rows': len(s['rows'])} for s in sheets]
    for sheet in sheets:
        base = {
            'sheet': sheet['name'],
            'opening_rows_context': sheet['rows'][:12],
            'merged': sheet.get('merged') or [],
            'workbook': manifest,
        }
        rows, size, preceding = [], 0, []
        for row in sheet['rows']:
            length = len(dumps(row))
            if rows and (len(rows) >= BLOCK_ROWS or size + length > BLOCK_CHARS):
                blocks.append(_block({**base, 'preceding_rows_context': preceding, 'rows': rows}))
                preceding = rows[-12:]
                rows, size = [], 0
            rows.append(row)
            size += length
        if rows:
            blocks.append(_block({**base, 'preceding_rows_context': preceding, 'rows': rows}))
    return blocks


def _block(data: dict) -> dict:
    return {'key': digest(data), 'data': data}


def document_blocks(text: str) -> list[dict]:
    # All characters survive, including a paragraph longer than the transport limit.
    return [
        _block({'text': text[start : start + BLOCK_CHARS], 'offset': start})
        for start in range(0, len(text), BLOCK_CHARS)
    ]


def package(blocks: list[dict]) -> dict:
    return {
        'kind': 'evidence',
        'items': [],
        'blocks': blocks,
        'quyet_dinh': [],
        'rui_ro': [],
        'report': {'pipeline': 'evidence', 'source_version': SOURCE_VERSION, 'blocks': len(blocks)},
    }
