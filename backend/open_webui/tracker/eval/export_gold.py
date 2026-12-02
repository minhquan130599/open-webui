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


def _key(text: str) -> str:
    import re, unicodedata
    text = unicodedata.normalize('NFD', (text or '').lower()).replace('đ', 'd')
    text = ''.join(c for c in text if unicodedata.category(c) != 'Mn')
    return re.sub(r'[^a-z0-9]+', ' ', text).strip()


def _words(text: str) -> set:
    return {w for w in _key(text).split() if len(w) > 1}


def _like(a: str, b: str) -> float:
    x, y = _words(a), _words(b)
    return len(x & y) / max(1, min(len(x), len(y)))


async def file_sources(file_ids: set) -> dict:
    """file id -> {'name', 'lines': the file's text lines, 'quotes': [{ten, trich_dan, trang, dong, khoa}] from the
    newest cached reading of the file}."""
    from open_webui.models.files import Files
    out = {}
    async with get_async_db_context() as db:
        for fid in file_ids:
            rows = (await db.execute(text("SELECT id, data::text FROM tracker_item WHERE source_type = 'file_tasks' "
                                          "AND id LIKE 'tasks:%' AND source_ids::text LIKE :f"), {'f': f'%{fid}%'})).all()
            quotes = []
            if rows:
                newest = max(rows, key=lambda r: int(r[0].split(':')[1][1:]) if r[0].split(':')[1][1:].isdigit() else 0)
                data = json.loads(newest[1] or '{}')
                quotes = [{k: i.get(k) for k in ('ten', 'trich_dan', 'trang', 'dong', 'khoa', 'sheet')} for i in data.get('items') or []]
            out[fid] = {'quotes': quotes, 'lines': []}
    for fid in file_ids:
        try:
            f = await Files.get_file_by_id(fid)
            content = ((f.data or {}).get('content') or '') if f else ''
            out[fid]['lines'] = [l.strip() for l in content.split('\n') if l.strip()]
        except Exception as error:
            print('content', fid, error, file=sys.stderr)
    return out


def quotes_for(entry: dict, fids: list, sources: dict, fname: dict) -> list:
    """Where in the file the item comes from: the quote the reading kept (matched by the item's table key, else by
    name) with the lines around it in the file's text; without a quote, the file lines closest to the item."""
    out = []
    for fid in fids:
        src = sources.get(fid) or {}
        keys = {s.split('#')[0] for s in entry.get('nguon') or entry.get('tin_lien_quan') or [] if s.startswith('table:')}
        best, score = None, 0.0
        for q in src.get('quotes') or []:
            if q.get('khoa') and q['khoa'].split('#')[0] in keys:
                best, score = q, 9
                break
            s = _like(entry.get('ten') or '', q.get('ten') or '')
            if s > score:
                best, score = q, s
        lines = src.get('lines') or []
        quote = best.get('trich_dan') if best and score >= 0.5 else ''
        at = None
        if quote:
            # The quote's own words, found on one line (a table cell may be split over lines: the line that holds
            # most of the quote, when it holds nearly all of a long enough part of it).
            qk = _key(quote)
            at = next((n for n, l in enumerate(lines) if qk and qk in _key(l)), None)
            if at is None:
                ranked = sorted(((len(_words(l) & _words(quote)) / max(1, len(_words(l))), n) for n, l in enumerate(lines)
                                 if len(_words(l)) >= 4), reverse=True)
                at = ranked[0][1] if ranked and ranked[0][0] >= 0.8 else None
        else:
            want = ' '.join([entry.get('ten') or '', *(entry.get('chi_tiet') or [])[:2]])
            ranked = sorted(((_like(want, l), n) for n, l in enumerate(lines) if len(_words(l)) >= 4), reverse=True)
            at = ranked[0][1] if ranked and ranked[0][0] >= 0.6 else None
        context = lines[max(0, at - 1): at + 3] if at is not None else []
        where = ''
        if best and score >= 0.5:
            where = (f'trang {best["trang"]}' if best.get('trang') else '') or (f'dòng {best["dong"]}' if best.get('dong') else '')
        if quote or context:
            out.append({'file': fname.get(fid, '?'), 'where': where, 'quote': quote or '', 'context': [c[:400] for c in context]})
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
    fsrc = await file_sources(file_ids)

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
                   files=[fname.get(f, '?') for f in fids], rows=rows, ly_do=e.get('ly_do'),
                   quotes=[] if rows else quotes_for(e, fids, fsrc, fname))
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
