"""The status and deadline a later message gives for the work, copied by the check: kept only when the sentence is in
a message sent after the proposal's own, which then becomes a source (cahn26124: công văn moved to 05/12 by M15)."""
from open_webui.tracker import check
from open_webui.tracker.prompts import PromptMessage
from open_webui.tracker.schema import NewItem

DAY = 86_400 * 10**9


def _readable():
    texts = {
        'm6': '23/11/2026: PH04 phát hành công văn gửi 160 đơn vị để cài đặt',
        'm15': '05/12/2026: Khách hàng hành công văn gửi 160 đơn vị để cài đặt. Người phụ trách: Khách hàng',
        'm1': 'Cũ hơn: phát hành công văn ngày 20/11',
    }
    when = {'m1': 0, 'm6': 1, 'm15': 15}
    return {r: PromptMessage(id=r, created_at=1_795_000_000 * 10**9 + when[r] * DAY, user_name='Anh', content=t)
            for r, t in texts.items()}


def _new():
    return NewItem(ten='PH04 phát hành công văn', han='2026-11-23', trang_thai='chua_bat_dau', nguon=['m6'])


def test_a_later_deadline_with_its_sentence_is_kept_and_its_message_joins():
    entry, counts = _new(), {}
    answer = {'han': True, 'han_tin': '2026-12-05',
              'cau_han': '05/12/2026: Khách hàng hành công văn gửi 160 đơn vị để cài đặt'}
    check._drop_unconfirmed(entry, answer, ['han', 'han_tin', 'cau_han'], counts, ['m6'], _readable())
    assert (entry.han, entry.nguon) == ('2026-12-05', ['m6', 'm15'])
    assert counts == {'kiem_tra_tin_sau_han': 1}


def test_a_sentence_not_in_the_messages_or_from_before_changes_nothing():
    for quote in ('hạn mới là 05/12', 'Cũ hơn: phát hành công văn ngày 20/11'):
        entry, counts = _new(), {}
        answer = {'han': True, 'han_tin': '2026-12-05', 'cau_han': quote}
        check._drop_unconfirmed(entry, answer, ['han', 'han_tin', 'cau_han'], counts, ['m6'], _readable())
        assert (entry.han, entry.nguon, counts) == ('2026-11-23', ['m6'], {})


def test_a_later_status_with_its_sentence_is_kept():
    entry, counts = _new(), {}
    answer = {'trang_thai': False, 'trang_thai_tin': 'dang_lam',
              'cau_trang_thai': 'Khách hàng hành công văn gửi 160 đơn vị để cài đặt'}
    check._drop_unconfirmed(entry, answer, ['trang_thai', 'trang_thai_tin', 'cau_trang_thai'], counts, ['m6'], _readable())
    assert (entry.trang_thai, entry.nguon) == ('dang_lam', ['m6', 'm15'])
