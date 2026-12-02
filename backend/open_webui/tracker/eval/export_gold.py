"""Read-only export for the gold-label page: per channel the messages (M1..), the items and waiting entries the
latest run proposed (a suggestion to label, not the answer), and the original text of the file rows they came from.
Usage (inside the container): python exp_gold.py  -> prints B64:<gzip json>"""
import asyncio, base64, gzip, io, json, os, sys
from sqlalchemy import text
from open_webui.internal.db import get_async_db_context

# channel -> where its proposal comes from (dry-run file, or 'state' = what W has now)
CHANNELS = {
    'bd2-si-ent&sme': '/tmp/dry_P.json',
    'cahn_ttanm': '/tmp/dry_V.json',
    'org-csc-cx-planning-q4.2026': '/tmp/dry_U.json',
    'da1426064_si-(caqn)': '/tmp/dry_U.json',
    'epj_da3826037_soc_si': '/tmp/dry_U.json',
    'cat-lạng-sơn': '/tmp/dry_U.json',
    'vietinbank-du-an-si': '/tmp/dry_U.json',
    'hcm-bd4-prj-nonbca-26': '/tmp/dry_U.json',
    'pentest-bộ-tài-chính': '/tmp/dry_U.json',
    'bd2-sibca': 'state',
    'org-cx-tổng-hợp-feedback': 'state',
    'test-k9-meo': 'state',
}
FIELDS = ('ten', 'phu_trach', 'han', 'han_gio', 'trang_thai', 'tien_do', 'vuong_mac', 'chi_tiet', 'nguon')


def fmt(ns):
    import datetime as dt
    return dt.datetime.fromtimestamp(ns / 1e9, dt.timezone(dt.timedelta(hours=7))).strftime('%Y-%m-%d %H:%M')


def readable(content: str) -> str:
    from open_webui.utils.channels import replace_mentions
    try:
        return replace_mentions(content or '')
    except Exception:
        return content or ''


async def row_texts(file_ids: set) -> dict:
    """'table:Sheet:N' of each file -> the row's cells, read from the stored workbook."""
    from open_webui.models.files import Files
    from open_webui.storage.provider import Storage
    out = {}
    for fid in file_ids:
        try:
            f = await Files.get_file_by_id(fid)
            if not f or not (f.filename or '').lower().endswith(('.xlsx', '.xlsm')):
                continue
            import openpyxl
            wb = openpyxl.load_workbook(Storage.get_file(f.path), data_only=True, read_only=True)
            for ws in wb.worksheets:
                for n, row in enumerate(ws.iter_rows(values_only=True), 1):
                    cells = [str(v).strip() for v in row if v not in (None, '')]
                    if cells:
                        out[(fid, ws.title, n)] = ' | '.join(cells)[:600]
        except Exception as error:
            print('file', fid, error, file=sys.stderr)
    return out


async def channel(name: str, source: str) -> dict:
    async with get_async_db_context() as db:
        cid = (await db.execute(text('SELECT id FROM channel WHERE name = :n'), {'n': name})).scalar()
        rows = (await db.execute(text('SELECT m.id, m.parent_id, m.created_at, u.name, m.meta::text, m.data::text, m.content '
                                      'FROM message m LEFT JOIN "user" u ON u.id = m.user_id WHERE m.channel_id = :c '
                                      'ORDER BY m.created_at'), {'c': cid})).all()
        state = (await db.execute(text('SELECT state::text FROM tracker_state WHERE channel_id = :c'), {'c': cid})).scalar()
    msgs, num, k = [], {}, 0
    for mid, parent, at, who, meta, data, content in rows:
        meta, data = json.loads(meta or 'null') or {}, json.loads(data or 'null') or {}
        if meta.get('model_id'):
            continue  # the assistant's answers are not sources of work
        k += 1
        num[mid] = f'M{k}'
        files = [{'id': (f.get('file') or {}).get('id') or f.get('id'), 'name': (f.get('file') or {}).get('filename') or f.get('name')}
                 for f in data.get('files') or [] if isinstance(f, dict)]
        msgs.append({'id': mid, 'no': f'M{k}', 'parent': parent, 't': fmt(at), 'who': who or '?', 'text': readable(content)[:4000], 'files': files})
    for m in msgs:
        m['parent'] = num.get(m['parent']) if m['parent'] else None
    if source == 'state':
        st = json.loads(state or '{}')
        items, waiting, label = st.get('hang_muc') or [], st.get('cho_xac_nhan') or [], 'đang có trên W'
    else:
        r = json.load(open(source))[name]
        items, waiting, label = r.get('items') or [], r.get('waiting') or [], 'lượt chạy thử mới nhất'
    fname = {f['id']: f['name'] for m in msgs for f in m['files']}
    file_ids = {s[5:] for e in [*items, *waiting] for s in (e.get('nguon') or e.get('tin_lien_quan') or []) if s.startswith('file:')}
    cells = await row_texts(file_ids)

    def entry(e, i, kind):
        src = e.get('nguon') or e.get('tin_lien_quan') or []
        fids = [s[5:] for s in src if s.startswith('file:')]
        rows = []
        for s in src:
            if s.startswith('table:'):
                sheet, _, rest = s[6:].rpartition(':')
                n = rest.split('#')[0]
                for fid in fids:
                    if n.isdigit() and (fid, sheet, int(n)) in cells:
                        rows.append({'file': fname.get(fid, ''), 'sheet': sheet, 'row': int(n), 'text': cells[(fid, sheet, int(n))]})
        out = {k: e.get(k) for k in FIELDS}
        out.update(key=f'{kind}{i}', kind=kind, nguon=src, msgs=[num[s[4:]] for s in src if s.startswith('msg:') and s[4:] in num],
                   files=[fname.get(f, '?') for f in fids], rows=rows, ly_do=e.get('ly_do'))
        return out
    return {'name': name, 'id': cid, 'proposal': label, 'messages': msgs,
            'items': [entry(e, i, 'V') for i, e in enumerate(items, 1)],
            'waiting': [entry(e, i, 'W') for i, e in enumerate(waiting, 1)]}


async def main():
    out = []
    for name, source in CHANNELS.items():
        if source != 'state' and not os.path.exists(source):
            source = 'state'
        try:
            out.append(await channel(name, source))
        except Exception as error:
            print('channel', name, error, file=sys.stderr)
    sys.stdout.write('B64:' + base64.b64encode(gzip.compress(json.dumps(out, ensure_ascii=False).encode())).decode() + '\n')

asyncio.run(main())
