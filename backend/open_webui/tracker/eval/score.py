"""Score one tracker run against the gold labels of the "Đáp án Tracker" page.

Gold per channel: proposals labeled Đúng (as proposed), Sửa / Nên vào tiến độ (as corrected), plus the missing work
added by hand. Proposals labeled Không phải việc / Trùng are not gold work.
A run's item is matched to a gold task by shared sources (message id or file row) and name likeness; one gold task
takes at most one item, the other items on it are duplicates.

Usage:
  python score.py channels.json labels_dir run.json [--self-test]
    labels_dir: ArtifactData list ... out_dir (holds labels/*.json, missing/*.json)
    run.json:   a dry run result {channel: {items, waiting, seconds, calls}} (dryrun2.py)
    --self-test: take every proposal as correct (checks the scorer: the proposal run must score 100%)
"""
import glob
import json
import os
import re
import sys
import unicodedata
from collections import defaultdict




def key(text: str) -> str:
    text = unicodedata.normalize('NFD', (text or '').lower()).replace('đ', 'd')
    text = ''.join(c for c in text if unicodedata.category(c) != 'Mn')
    return re.sub(r'[^a-z0-9]+', ' ', text).strip()


def words(text: str) -> set:
    return {w for w in key(text).split() if len(w) > 1}


def likeness(a: str, b: str) -> float:
    x, y = words(a), words(b)
    return len(x & y) / max(1, len(x | y))


def person(name: str) -> str:
    """Owner names compare without titles and the "(NCS.HN...)" tail: 'Chu Thị Thanh Thủy (NCS.HN.SALES-02)' = 'Chu Thị Thanh Thủy'."""
    base = re.sub(r'\(.*?\)', ' ', name or '')
    return key(base)


def owners(items) -> frozenset:
    return frozenset(p for p in (person(o) for o in items or []) if p)


def sources(entry) -> set:
    out = set()
    for s in entry.get('nguon') or entry.get('tin_lien_quan') or []:
        if s.startswith('msg:'):
            out.add(s)
        elif s.startswith('table:'):
            out.add(s.split('#')[0])
    return out


def load_docs(folder: str, collection: str) -> list:
    docs = []
    for path in glob.glob(os.path.join(folder, collection, '*.json')):
        raw = json.load(open(path, encoding='utf-8'))
        docs.append(raw.get('data', raw) if isinstance(raw, dict) else raw)
    return docs


def gold_of(channel: dict, labels: dict, missing: list) -> tuple[list, dict]:
    """Gold tasks [{ten, phu_trach, han, trang_thai, src, origin}] and label counts."""
    by_no = {m['no']: m['id'] for m in channel['messages']}
    gold, seen = [], defaultdict(int)
    for e in [*channel['items'], *channel['waiting']]:
        label = labels.get(e['key'])
        verdict = label.get('verdict') if label else None
        seen[verdict or 'chua_gan'] += 1
        if verdict in ('dung',):
            gold.append({**e, 'src': sources(e), 'origin': e['key']})
        elif verdict in ('sua', 'nen_vao'):
            gold.append({**e, **{k: label.get(k) for k in ('ten', 'phu_trach', 'han', 'han_gio', 'trang_thai', 'tien_do')},
                         'src': sources(e), 'origin': e['key']})
    for m in missing:
        refs = {f'msg:{by_no[n]}' for n in re.findall(r'M\d+', m.get('nguon') or '') if n in by_no}
        gold.append({**m, 'src': refs, 'origin': 'thieu'})
        seen['thieu'] += 1
    return gold, dict(seen)


def match(run_items: list, gold: list) -> tuple[dict, list]:
    """run index -> gold index; the run items left over (no gold, or a duplicate of one already taken)."""
    pairs = []
    for i, item in enumerate(run_items):
        src = sources(item)
        for g, task in enumerate(gold):
            shared = len(src & task['src'])
            like = likeness(item.get('ten'), task.get('ten'))
            if shared or like >= 0.5:
                pairs.append((shared > 0, like, i, g))
    pairs.sort(reverse=True)
    taken_i, taken_g, out = set(), set(), {}
    for has_src, like, i, g in pairs:
        if i in taken_i or g in taken_g:
            continue
        if not has_src and like < 0.5:
            continue
        out[i] = g
        taken_i.add(i)
        taken_g.add(g)
    rest = [i for i in range(len(run_items)) if i not in out]
    return out, rest


def duplicates(rest: list, run_items: list, gold: list) -> list:
    """Left-over items that are about a gold task already matched (same sources or same name): duplicates."""
    dup = []
    for i in rest:
        src = sources(run_items[i])
        if any(src & t['src'] or likeness(run_items[i].get('ten'), t.get('ten')) >= 0.6 for t in gold):
            dup.append(i)
    return dup


def score_channel(channel: dict, labels: dict, missing: list, run: dict) -> dict:
    gold, seen = gold_of(channel, labels, missing)
    items, waiting = run.get('items') or [], run.get('waiting') or []
    pairs, rest = match(items, gold)
    dups = duplicates(rest, items, gold)
    # Gold work the run left in the waiting list: found, but not in the progress.
    left = [t for g, t in enumerate(gold) if g not in pairs.values()]
    w_pairs, _ = match(waiting, left)
    fields = defaultdict(lambda: [0, 0])
    errors = []
    for i, g in pairs.items():
        item, task = items[i], gold[g]
        checks = {
            'người phụ trách': owners(item.get('phu_trach')) == owners(task.get('phu_trach')),
            'hạn': (item.get('han') or None) == (task.get('han') or None),
            'trạng thái': (item.get('trang_thai') or None) == (task.get('trang_thai') or None) if task.get('trang_thai') else True,
        }
        for name, ok in checks.items():
            fields[name][0] += ok
            fields[name][1] += 1
            if not ok:
                errors.append({'loai': f'sai {name}', 'viec': task.get('ten'), 'lan_chay': {
                    'người phụ trách': item.get('phu_trach'), 'hạn': item.get('han'), 'trạng thái': item.get('trang_thai')}[name],
                    'dap_an': {'người phụ trách': task.get('phu_trach'), 'hạn': task.get('han'), 'trạng thái': task.get('trang_thai')}[name]})
    for i in rest:
        errors.append({'loai': 'trùng' if i in dups else 'thừa', 'viec': items[i].get('ten'), 'phu_trach': items[i].get('phu_trach')})
    for g, task in enumerate(gold):
        if g not in pairs.values():
            where = 'nằm ở chờ duyệt' if any(left[x] is task for x in w_pairs.values()) else 'không có'
            errors.append({'loai': f'thiếu ({where})', 'viec': task.get('ten'), 'phu_trach': task.get('phu_trach')})
    tp = len(pairs)
    return {
        'gold': len(gold), 'items': len(items), 'waiting': len(waiting), 'dung_viec': tp,
        'precision': round(tp / len(items), 3) if items else None,
        'recall': round(tp / len(gold), 3) if gold else None,
        'recall_ke_ca_cho_duyet': round((tp + len(w_pairs)) / len(gold), 3) if gold else None,
        'trung': len(dups), 'thua': len(rest) - len(dups),
        'dung_truong': {k: f'{v[0]}/{v[1]}' for k, v in fields.items()},
        'nhan': seen, 'seconds': run.get('seconds'), 'calls': run.get('calls'), 'loi': errors,
    }


def main():
    channels = {c['name']: c for c in json.load(open(sys.argv[1], encoding='utf-8'))}
    folder, run_path = sys.argv[2], sys.argv[3]
    run = json.load(open(run_path, encoding='utf-8'))
    self_test = '--self-test' in sys.argv
    label_docs, missing_docs = load_docs(folder, 'labels'), load_docs(folder, 'missing')
    report, total = {}, defaultdict(int)
    for name, channel in channels.items():
        if name not in run:
            continue
        if self_test:
            labels = {e['key']: {'verdict': 'dung'} for e in channel['items']}
            missing = []
        else:
            labels = {d['key']: d for d in label_docs if d.get('ch') == channel['id']}
            missing = [d for d in missing_docs if d.get('ch') == channel['id']]
            if not labels and not missing:
                continue  # not labeled yet
        done = any(d.get('done') for d in load_docs(folder, 'channels') if d.get('name') == name)
        unlabeled = [e for e in [*channel['items'], *channel['waiting']] if e['key'] not in labels]
        if not self_test and unlabeled and not done:
            # Partly labeled: only the labeled work is scored (how much of it the run finds, with the right fields);
            # precision needs the whole channel labeled.
            channel = {**channel, 'items': [e for e in channel['items'] if e['key'] in labels],
                       'waiting': [e for e in channel['waiting'] if e['key'] in labels]}
            result = score_channel(channel, labels, missing, run[name])
            result.update(mot_phan=f'đã gán {len(labels)}/{len(labels) + len(unlabeled)}', precision=None, thua=None, trung=None,
                          loi=[e for e in result['loi'] if not e['loai'].startswith(('thừa', 'trùng'))])
            report[name] = result
            continue
        result = score_channel(channel, labels, missing, run[name])
        report[name] = result
        for k in ('gold', 'items', 'dung_viec', 'trung', 'thua'):
            total[k] += result[k]
    total['precision'] = round(total['dung_viec'] / total['items'], 3) if total['items'] else None
    total['recall'] = round(total['dung_viec'] / total['gold'], 3) if total['gold'] else None
    report['__tong__'] = dict(total)
    print(json.dumps(report, ensure_ascii=False, indent=1))


if __name__ == '__main__':
    main()
