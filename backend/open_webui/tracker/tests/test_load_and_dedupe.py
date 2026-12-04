"""The tracker leaves the model to the chat users when they need it (the server's load), and the daily look over the
open items for the same work written twice (no database; the model and the server are faked)."""

import asyncio
import json

from open_webui.tracker import dedupe, llm
from open_webui.tracker.schema import ProjectState, WorkItem


def test_the_metrics_of_the_model_server_are_read_over_its_models():
    text = '\n'.join([
        '# HELP vllm:num_requests_running Number of requests in model execution batches.',
        'vllm:num_requests_running{model_name="knight"} 9.0',
        'vllm:num_requests_running{model_name="other"} 2.0',
        'vllm:num_requests_waiting{model_name="knight"} 0.0',
        'vllm:num_requests_running_total 99',
    ])
    assert llm._metric(text, 'vllm:num_requests_running') == 11.0
    assert llm._metric(text, 'vllm:num_requests_waiting') == 0.0
    assert llm._metric(text, 'vllm:gpu_cache_usage_perc') is None


def test_the_tracker_takes_what_the_chat_leaves_free(monkeypatch):
    monkeypatch.setattr(llm, 'TRACKER_LLM_ADAPTIVE', True)
    monkeypatch.setattr(llm, 'TRACKER_LLM_MAX_PARALLEL', 4)
    monkeypatch.setattr(llm, 'TRACKER_LLM_TOTAL_SLOTS', 16)
    monkeypatch.setattr(llm, 'TRACKER_LLM_CHAT_HEADROOM', 2)
    limiter = llm._Limiter()

    def cap_with(load):
        async def server_load():
            return load
        monkeypatch.setattr(llm, '_server_load', server_load)
        limiter.read_at = 0.0
        asyncio.run(limiter.refresh())
        return limiter.limit()

    assert cap_with((4.0, 0.0)) == 4  # chat uses 4 of 16: the tracker's full share
    assert cap_with((13.0, 0.0)) == 1  # 13 chat requests: one for the tracker
    limiter.busy = 2
    assert cap_with((12.0, 0.0)) == 4  # 2 of the 12 running are the tracker's own
    assert cap_with((8.0, 3.0)) == 1  # requests queued at the server
    assert cap_with(None) == 4  # no metrics: the fixed cap


def test_a_higher_cap_starts_the_calls_waiting():
    async def scenario():
        limiter = llm._Limiter()
        limiter.cap, limiter.busy = 1, 1
        loop = asyncio.get_running_loop()
        waiting = [loop.create_future() for _ in range(3)]
        limiter.waiting[False].extend(waiting)
        limiter.set_cap(3)
        return [f.done() for f in waiting], limiter.busy

    started, busy = asyncio.run(scenario())
    assert started == [True, True, False] and busy == 3


def test_a_lower_cap_does_not_pass_a_freed_slot_on():
    async def scenario():
        limiter = llm._Limiter()
        limiter.busy = 3
        limiter.cap = 1
        future = asyncio.get_running_loop().create_future()
        limiter.waiting[False].append(future)
        limiter.release()
        return future.done(), limiter.busy

    assert asyncio.run(scenario()) == (False, 2)


def test_items_the_model_says_are_one_piece_of_work_are_merged(monkeypatch):
    a = WorkItem(id='a', ten='Triển khai SIEM cho PH01', tao_luc='2026-11-20', nguon=['msg:1'], chi_tiet=['cài 3 máy'],
                 trang_thai='dang_lam', moc={'trang_thai': '2026-11-20'})
    b = WorkItem(id='b', ten='Cài SIEM PH01', tao_luc='2026-12-01', nguon=['file:f', 'table:KH:4#1'], han='2026-12-10',
                 trang_thai='bi_chan', vuong_mac='chờ license', moc={'trang_thai': '2026-12-01', 'han': '2026-12-01'})
    c = WorkItem(id='c', ten='Triển khai SIEM cho PH02', tao_luc='2026-11-21', nguon=['msg:2'])
    state = ProjectState(hang_muc=[a, b, c])

    async def pairs(items):
        return [(a, b), (a, c)]

    seen = []

    async def fake(messages, **kwargs):
        prompt = messages[-1]['content']
        seen.append(prompt)
        return json.dumps({'Q1': {'ly_do': 'cùng việc PH01', 'cung_viec': True},
                           'Q2': {'ly_do': 'khác tỉnh', 'cung_viec': False}})

    monkeypatch.setattr(dedupe, 'candidate_pairs', pairs)
    monkeypatch.setattr(llm, 'generate_text', fake)
    counts, answers = {}, []
    merged = asyncio.run(dedupe.review('vn', state, counts, answers))
    assert merged == {'b'} and [i.id for i in state.hang_muc] == ['a', 'c']
    assert '=== Q2 ===' in seen[0]  # the pairs asked in one call
    assert len(seen) == 2 and '=== Q2 ===' not in seen[1] and seen[1].index('Cài SIEM') < seen[1].index('Triển khai SIEM')
    kept = state.hang_muc[0]
    assert kept.nguon == ['msg:1', 'file:f', 'table:KH:4#1'] and kept.chi_tiet == ['cài 3 máy']
    assert (kept.trang_thai, kept.han, kept.vuong_mac) == ('bi_chan', '2026-12-10', 'chờ license')  # the later values
    assert counts == {'ra_trung_cap': 2, 'ra_trung_gop': 1} and answers[0]['gop'] == {'b': 'a'}


def test_a_pair_said_to_be_one_work_is_merged_only_when_asked_alone_it_is_again(monkeypatch):
    # hcm-bd4-report-khcv: a batch of 8 pairs said "PC06 Tây Ninh" and "PC06 An Giang" were one work.
    a = WorkItem(id='a', ten='Liên hệ KH chuyển sang license NCS EDR – PC06 Tây Ninh', tao_luc='2026-11-20')
    b = WorkItem(id='b', ten='Liên hệ KH chuyển sang license NCS EDR – PC06 An Giang', tao_luc='2026-11-20')
    state = ProjectState(hang_muc=[a, b])

    async def pairs(items):
        return [(a, b)]

    async def fake(messages, **kwargs):
        alone = 'Việc A: Liên hệ KH chuyển sang license NCS EDR – PC06 An Giang' in messages[-1]['content']
        return json.dumps({'Q1': {'ly_do': 'khác tỉnh' if alone else 'cùng KH', 'cung_viec': not alone}})

    monkeypatch.setattr(dedupe, 'candidate_pairs', pairs)
    monkeypatch.setattr(llm, 'generate_text', fake)
    counts, answers = {}, []
    assert asyncio.run(dedupe.review('vn', state, counts, answers)) == set()
    assert [i.id for i in state.hang_muc] == ['a', 'b'] and counts['ra_trung_bac'] == 1
    assert answers[0]['ra_trung'][0]['hoi_lai']['cung_viec'] is False


def test_without_embeddings_pairs_come_from_shared_words(monkeypatch):
    from open_webui.tracker import relevance

    async def no_embeddings(texts, queries):
        return None

    monkeypatch.setattr(relevance, '_matrix', no_embeddings)
    items = [WorkItem(id='a', ten='Khảo sát hạ tầng mạng PH01'), WorkItem(id='b', ten='Khảo sát hạ tầng mạng cho PH01'),
             WorkItem(id='c', ten='Báo giá license')]
    pairs = asyncio.run(dedupe.candidate_pairs(items))
    assert [(x.id, y.id) for x, y in pairs] == [('a', 'b')]


def test_work_done_in_the_last_week_is_looked_over_too():
    open_item = WorkItem(id='a', ten='Gửi công văn', trang_thai='dang_lam')
    recent = WorkItem(id='b', ten='Phát hành công văn', trang_thai='hoan_thanh', hoan_thanh_luc='2026-12-01')
    old = WorkItem(id='c', ten='Phát hành công văn đợt 1', trang_thai='hoan_thanh', hoan_thanh_luc='2026-11-01')
    assert [dedupe._recent(i, '2026-12-04') for i in (open_item, recent, old)] == [True, True, False]


def test_the_pair_shows_each_item_s_rows_and_deadline():
    # Two steps of one plan read the same to the model when it sees only "a row of a file" (cahn_ttanm, khcv)
    step = WorkItem(id='a', ten='Báo cáo kết quả khảo sát', han='2026-12-10',
                    nguon=['table:Masterplan khao sat:8#1', 'table:Masterplan khao sat:8#2', 'table:KHCV:PX-01#1', 'msg:1'])
    text = dedupe._identity(step)
    assert 'hạn: 2026-12-10' in text
    assert 'ghi từ mục 8 của bảng "Masterplan khao sat", mục PX-01 của bảng "KHCV"' in text
    assert 'ghi từ tin nhắn' in dedupe._identity(WorkItem(id='b', ten='Gửi công văn', nguon=['msg:2']))
