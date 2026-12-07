"""Pure row outcome validation, shared with the runtime and standalone tests."""
def _ref(value) -> str:
    return str(value or '').strip()


def _id(value) -> str:
    return str(value or '').strip().lstrip('#')


def check_answer(answer: dict, refs: dict, item_ids: set[str], closed_ids: set[str]) -> tuple[dict, dict]:
    """Every row's one outcome as the model gave it, and the rows whose answer does not hold together.

    decided: {ref: ('new', label) | ('existing', id) | ('closed', id) | ('reopen', id) | ('skip', '')}; a row the
    model wrote nowhere is unresolved until a targeted retry or review.
    problems: {ref: what is wrong}: put in two places, an id that is not listed. A ref written twice in the same place
    counts once. Only the structure of the answer is checked; what a row is stays the model's call."""
    found: dict[str, set] = {}
    problems: dict[str, str] = {}

    def put(ref, outcome) -> None:
        ref = _ref(ref)
        if ref in refs:
            found.setdefault(ref, set()).add(outcome)

    for grouped in ('new', 'planned'):
        groups = answer.get(grouped) or {}
        if isinstance(groups, list):
            groups = {'': groups}
        for label, chosen in (groups.items() if isinstance(groups, dict) else []):
            for ref in chosen if isinstance(chosen, list) else []:
                put(ref, (grouped, _ref(label)))
    for kind, known in (('existing', item_ids), ('closed', closed_ids), ('reopen', closed_ids)):
        pairs = answer.get(kind) or {}
        for ref, item_id in (pairs.items() if isinstance(pairs, dict) else []):
            if _ref(ref) in refs and _id(item_id) not in known:
                problems[_ref(ref)] = f'id "{_id(item_id)}" không có trong danh sách'
            put(ref, (kind, _id(item_id)))
    skipped = answer.get('skip') or []
    for ref in (skipped if isinstance(skipped, list) else list(skipped) if isinstance(skipped, dict) else []):
        put(ref, ('skip', ''))
    decided = {}
    for ref in refs:
        outcomes = found.get(ref) or set()
        if ref in problems:
            continue
        if not outcomes:
            problems[ref] = 'Dòng chưa có kết quả; phải phân loại rõ hoặc ghi skip'
        elif len(outcomes) > 1:
            problems[ref] = 'được xếp vào nhiều mục: ' + ', '.join(sorted(f'{k} {v}'.strip() for k, v in outcomes))
        else:
            decided[ref] = next(iter(outcomes))
    return decided, problems


