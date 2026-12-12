import asyncio
import json
import logging
import os
import re
import time
from collections import deque
from contextvars import ContextVar
from dataclasses import dataclass
from typing import Optional

import aiohttp
from pydantic import ValidationError

from open_webui.models.config import Config
from open_webui.monitoring import recorder as perf
from open_webui.tracker.config import (
    TRACKER_DISABLE_THINKING,
    TRACKER_THINKING_PURPOSES,
    TRACKER_GUIDED_JSON,
    TRACKER_LLM_API_KEY,
    TRACKER_LLM_BASE_URL,
    TRACKER_LLM_ADAPTIVE,
    TRACKER_LLM_CHAT_HEADROOM,
    TRACKER_LLM_COOLDOWN,
    TRACKER_LLM_MAX_PARALLEL,
    TRACKER_LLM_METRICS_URL,
    TRACKER_LLM_TOTAL_SLOTS,
    TRACKER_LLM_TIMEOUT,
    TRACKER_MAX_TOKENS,
    TRACKER_THINKING_TOKENS,
)
from open_webui.tracker.config import runtime as tracker_runtime
from open_webui.tracker.schema import StateDelta
from open_webui.utils.json_codec import JSONCodec

log = logging.getLogger(__name__)

_THINK_RE = re.compile(r'<think>.*?</think>', re.DOTALL)

# Flipped off for the process lifetime once the server rejects response_format.
_guided_json_supported = TRACKER_GUIDED_JSON
# Same for a JSON schema in response_format (generate_text(json_schema=...)).
_json_schema_supported = TRACKER_GUIDED_JSON


class TrackerLLMError(Exception):
    pass


class TrackerOutputError(TrackerLLMError):
    """The model answered, but not with a usable state: cut at the token limit or invalid twice. Fewer messages
    per call fixes it, unlike a connection failure."""


# Model list per endpoint, refreshed periodically so a pod or model swap is picked up without a restart.
_MODEL_CACHE_SECONDS = 300
_FAILED_LIST_SECONDS = 20
_model_cache: dict[str, tuple[Optional[list[str]], float]] = {}
# Endpoints that failed recently are tried last until this time (monotonic seconds).
_down_until: dict[str, float] = {}
# Model ids that cannot answer a chat completion; skipped when picking "the first model" of an endpoint.
_NON_CHAT = re.compile(
    r'embed|whisper|tts|dall-e|image|moderation|audio|realtime|transcri|search|rerank|davinci|babbage', re.I
)
# Failures worth trying another endpoint for: auth, missing model or route, rate limit, server errors.
_FAILOVER_STATUSES = {401, 402, 403, 404, 408, 409, 429}
# Answers of a proxy that passes after a few seconds, and the waits before asking the same endpoint again.
_TRANSIENT_STATUSES = {0, 405, 429, 500, 502, 503, 504}
_TRANSIENT_WAITS = (3, 10)


@dataclass
class Endpoint:
    url: str
    key: str
    name: str  # for logs: "TRACKER_LLM_BASE_URL" or "connection #2"


async def _endpoints() -> list[Endpoint]:
    """TRACKER_LLM_BASE_URL (if set) first, then the enabled admin OpenAI connections in their order."""
    endpoints = []
    if TRACKER_LLM_BASE_URL:
        endpoints.append(Endpoint(TRACKER_LLM_BASE_URL, TRACKER_LLM_API_KEY, 'TRACKER_LLM_BASE_URL'))
        if not (await tracker_runtime())['failover']:
            return endpoints

    values = await Config.get_many('openai.enable', 'openai.api_base_urls', 'openai.api_keys', 'openai.api_configs')
    if values.get('openai.enable') is not False:
        urls = values.get('openai.api_base_urls') or []
        keys = values.get('openai.api_keys') or []
        configs = values.get('openai.api_configs') or {}
        for idx, url in enumerate(urls):
            if not url or not configs.get(str(idx), configs.get(url, {})).get('enable', True):
                continue
            url = url.rstrip('/')
            if all(e.url != url for e in endpoints):
                endpoints.append(Endpoint(url, keys[idx] if idx < len(keys) else '', f'connection #{idx + 1}'))
    if not endpoints:
        raise TrackerLLMError('No enabled OpenAI connection in admin settings and TRACKER_LLM_BASE_URL is not set')
    return endpoints


async def _list_models(session: aiohttp.ClientSession, endpoint: Endpoint) -> Optional[list[str]]:
    """Model ids the endpoint serves, or None when the list is unavailable (cached either way)."""
    cached = _model_cache.get(endpoint.url)
    if cached and cached[1] > time.monotonic():
        return cached[0]
    headers = {'Authorization': f'Bearer {endpoint.key}'} if endpoint.key else {}
    try:
        async with session.get(
            f'{endpoint.url}/models', headers=headers, timeout=aiohttp.ClientTimeout(total=15)
        ) as response:
            if response.status != 200:
                raise TrackerLLMError(f'GET /models failed ({response.status})')
            body = await response.json(content_type=None)
        data = body.get('data', []) if isinstance(body, dict) else []
        models: Optional[list[str]] = [item['id'] for item in data if isinstance(item, dict) and item.get('id')]
    except Exception as e:
        log.warning('Tracker could not list models of %s (%s): %s', endpoint.name, endpoint.url, e)
        models = None
    # A failed listing is asked again soon: a network blip (the app starting, a pod restarting) must not leave the
    # tracker without a model for the whole cache time, in every worker.
    _model_cache[endpoint.url] = (models, time.monotonic() + (_MODEL_CACHE_SECONDS if models is not None else _FAILED_LIST_SECONDS))
    return models


async def _candidates(session: aiohttp.ClientSession, model: Optional[str] = None) -> list[tuple[Endpoint, str]]:
    """(endpoint, model) pairs in the order to try.

    Endpoints serving a TRACKER_MODEL come first (in the order the models are listed in TRACKER_MODEL), then
    the others with their first chat model. Endpoints that failed recently go last. Without failover only
    the best pair is returned.
    """
    settings = await tracker_runtime()
    preferred = [m.strip() for m in (model or settings['model']).split(',') if m.strip()]
    ranked: list[tuple[tuple, Endpoint, str]] = []
    now = time.monotonic()
    for order, endpoint in enumerate(await _endpoints()):
        models = await _list_models(session, endpoint)
        down = _down_until.get(endpoint.url, 0) > now
        if models is None:
            # The list is unavailable: the endpoint may still answer for a configured model name.
            if preferred:
                ranked.append(((down, 1, 0, order), endpoint, preferred[0]))
            continue
        served = [m for m in preferred if m in models]
        if served:
            ranked.append(((down, 0, preferred.index(served[0]), order), endpoint, served[0]))
            continue
        chat = [m for m in models if not _NON_CHAT.search(m)]
        if chat:
            ranked.append(((down, 2, 0, order), endpoint, chat[0]))
    ranked.sort(key=lambda entry: entry[0])
    pairs = [(endpoint, model) for _, endpoint, model in ranked]
    if not pairs:
        raise TrackerLLMError('No connection serves a usable model (check TRACKER_MODEL and the admin connections)')
    return pairs if settings['failover'] else pairs[:1]


_last_used: Optional[tuple[str, str]] = None


_TITLE_RE = re.compile(r'<title>(.*?)</title>', re.IGNORECASE | re.DOTALL)


def _short(text: str) -> str:
    """Readable error text: the <title> of an HTML error page (nginx, Cloudflare), else the first 200 chars."""
    match = _TITLE_RE.search(text or '')
    if match:
        return ' '.join(match.group(1).split())[:200]
    return ' '.join((text or '').split())[:200]


async def _read_stream(response) -> str:
    """Collect a streamed (SSE) completion into the JSON body a non-streamed call returns.

    Streaming keeps bytes flowing, so proxies that cut a request after ~100 s without a response byte
    (RunPod, Cloudflare 524) do not cut long summaries.
    """
    parts, usage, finish = [], None, None
    async for raw in response.content:
        line = raw.decode('utf-8', 'replace').strip()
        if not line.startswith('data:'):
            continue
        data = line[5:].strip()
        if data == '[DONE]':
            break
        try:
            chunk = JSONCodec.loads(data)
        except Exception:
            continue
        usage = chunk.get('usage') or usage
        for choice in chunk.get('choices') or []:
            content = (choice.get('delta') or {}).get('content')
            if content:
                parts.append(content)
            finish = choice.get('finish_reason') or finish
    return JSONCodec.dumps(
        {'choices': [{'message': {'content': ''.join(parts)}, 'finish_reason': finish}], 'usage': usage or {}}
    )


LOAD_SECONDS = 5  # the model server's load is read at most this often
LOAD_TIMEOUT = 2


def _metric(text: str, name: str) -> Optional[float]:
    """The sum of a Prometheus gauge over its labels (vLLM: one line per model), None when absent."""
    total, found = 0.0, False
    for line in text.splitlines():
        if line.startswith(name) and (len(line) == len(name) or line[len(name)] in ' {'):
            try:
                total += float(line.rsplit(' ', 1)[1])
                found = True
            except (IndexError, ValueError):
                continue
    return total if found else None


class _Limiter:
    """At most TRACKER_LLM_MAX_PARALLEL model calls at once across all channels and steps (file reading, row choice,
    updates). A free slot goes to a waiting live update before a waiting rebuild (background).

    With TRACKER_LLM_ADAPTIVE the cap follows the model server's load (its /metrics, read every LOAD_SECONDS): the
    chat users' running requests (the server's minus the tracker's own) and TRACKER_LLM_CHAT_HEADROOM are kept free of
    TRACKER_LLM_TOTAL_SLOTS, between 1 and TRACKER_LLM_MAX_PARALLEL; requests queued at the server leave the tracker
    one. Without the metrics the cap stays TRACKER_LLM_MAX_PARALLEL."""

    def __init__(self) -> None:
        self.busy = 0
        self.waiting: dict[bool, deque] = {False: deque(), True: deque()}
        self.cap = max(TRACKER_LLM_MAX_PARALLEL, 1)
        self.read_at = 0.0

    def limit(self) -> int:
        return max(1, min(self.cap, max(TRACKER_LLM_MAX_PARALLEL, 1)))

    def set_cap(self, cap: int) -> None:
        """A new cap; waiting calls start when it leaves room for them."""
        self.cap = max(1, cap)
        while self.busy < self.limit() and (self.waiting[False] or self.waiting[True]):
            queue = self.waiting[False] if self.waiting[False] else self.waiting[True]
            future = queue.popleft()
            if not future.done():
                self.busy += 1
                future.set_result(None)

    async def refresh(self) -> None:
        if not TRACKER_LLM_ADAPTIVE or time.monotonic() - self.read_at < LOAD_SECONDS:
            return
        self.read_at = time.monotonic()
        try:
            load = await _server_load()
        except Exception as error:
            log.debug('Tracker: model server load not read (%s)', error)
            load = None
        if load is None:  # no metrics (a proxy in front of the server): the fixed cap, asked again in a minute
            self.read_at = time.monotonic() + 60 - LOAD_SECONDS
            self.set_cap(TRACKER_LLM_MAX_PARALLEL)
            return
        running, waiting = load
        chat = max(0.0, running - self.busy)
        cap = 1 if waiting > 0 else int(TRACKER_LLM_TOTAL_SLOTS - chat - TRACKER_LLM_CHAT_HEADROOM)
        if cap != self.cap:
            log.info('Tracker: %d model calls at once (server running %d, queued %d, tracker %d)',
                     max(1, min(cap, TRACKER_LLM_MAX_PARALLEL)), running, waiting, self.busy)
        self.set_cap(cap)

    async def acquire(self, background_call: bool) -> None:
        await self.refresh()
        if self.busy < self.limit() and not self.waiting[False] and not (
            background_call and self.waiting[True]
        ):
            self.busy += 1
            return
        future = asyncio.get_running_loop().create_future()
        self.waiting[background_call].append(future)
        try:
            await future
        except asyncio.CancelledError:
            if future.done() and not future.cancelled():
                self.release()  # the slot was handed over just as the call was given up
            else:
                try:
                    self.waiting[background_call].remove(future)
                except ValueError:
                    pass
            raise

    def release(self) -> None:
        if self.busy <= self.limit():  # over the cap (it went down): the slot is not passed on
            for queue in (self.waiting[False], self.waiting[True]):
                while queue:
                    future = queue.popleft()
                    if not future.done():
                        future.set_result(None)  # the slot passes on: busy stays the same
                        return
        self.busy -= 1


async def _server_load() -> Optional[tuple[float, float]]:
    """(requests running, requests queued) at the model server, from its Prometheus metrics; None when unreadable."""
    if TRACKER_LLM_METRICS_URL:
        url, key = TRACKER_LLM_METRICS_URL, ''
    else:
        endpoint = (await _endpoints())[0]
        base = endpoint.url[:-3] if endpoint.url.endswith('/v1') else endpoint.url
        url, key = f'{base}/metrics', endpoint.key
    headers = {'Authorization': f'Bearer {key}'} if key else {}
    async with aiohttp.ClientSession(trust_env=True) as session:
        async with session.get(url, headers=headers, timeout=aiohttp.ClientTimeout(total=LOAD_TIMEOUT)) as response:
            if response.status != 200:
                return None
            text = await response.text()
    running = _metric(text, 'vllm:num_requests_running')
    waiting = _metric(text, 'vllm:num_requests_waiting')
    return None if running is None else (running, waiting or 0.0)


_limiter = _Limiter()
# Set by the tracker for the run: a rebuild's calls wait behind live updates; timings collects seconds per step.
background: ContextVar[bool] = ContextVar('tracker_background', default=False)
timings: ContextVar[Optional[dict]] = ContextVar('tracker_timings', default=None)


def note_time(step: str, seconds: float, calls: int = 1) -> None:
    """Add to the current run's time of one step (service puts them in the batch record)."""
    spent = timings.get()
    if spent is not None:
        entry = spent.setdefault(step, {'calls': 0, 'seconds': 0.0})
        entry['calls'] += calls
        entry['seconds'] = round(entry['seconds'] + seconds, 2)


async def _post(
    session: aiohttp.ClientSession,
    payload: dict,
    model: Optional[str] = None,
    purpose: Optional[str] = None,
    meta: Optional[dict] = None,
) -> tuple[int, dict | str]:
    queued = time.monotonic()
    await _limiter.acquire(background.get())
    started = time.monotonic()
    result = None
    try:
        result = await _post_now(session, payload, model, purpose, meta)
        return result
    finally:
        _limiter.release()
        note_time('cho_luot_model', started - queued, 0)
        note_time(f'model:{purpose or "tracker_update"}', time.monotonic() - started)
        if CALL_LOG:
            _log_call(purpose, payload, result, time.monotonic() - started)


# Dry runs only (night/run1.sh sets it): every call's messages and answer, one JSON object per line, so a run can be
# traced step by step (what each model was shown and what it answered). Unset in production: nothing is written.
CALL_LOG = os.environ.get('TRACKER_CALL_LOG') or ''


def _log_call(purpose: Optional[str], payload: dict, result, seconds: float) -> None:
    try:
        status, body = result if result else (0, None)
        usage = body.get('usage') or {} if isinstance(body, dict) else {}
        try:
            reply = _raw_content(status, body)
        except Exception:
            reply = f'(không đọc được: {status} {str(body)[:300]})'
        line = {'ts': time.time(), 'purpose': purpose or 'tracker_update', 'seconds': round(seconds, 2),
                'in_tokens': usage.get('prompt_tokens'), 'out_tokens': usage.get('completion_tokens'),
                'messages': payload.get('messages'), 'json_schema': bool(payload.get('response_format')),
                # The rest of the request as sent (model, sampling, the JSON schema the answer is held to).
                'params': {k: v for k, v in payload.items() if k != 'messages'},
                'reply': reply}
        with open(CALL_LOG, 'a', encoding='utf-8') as out:
            out.write(json.dumps(line, ensure_ascii=False, default=str) + chr(10))
    except Exception:
        log.debug('Tracker call log failed', exc_info=True)


async def _post_now(
    session: aiohttp.ClientSession,
    payload: dict,
    model: Optional[str] = None,
    purpose: Optional[str] = None,
    meta: Optional[dict] = None,
) -> tuple[int, dict | str]:
    """POST /chat/completions, moving to the next endpoint when one is down, refuses or lacks the model.

    A 400 is returned to the caller (it may be about response_format) and never fails over.
    """
    global _last_used
    errors = []
    pairs = await _candidates(session, model)
    for index, (endpoint, pair_model) in enumerate(pairs):
        model = pair_model
        headers = {'Content-Type': 'application/json'}
        if endpoint.key:
            headers['Authorization'] = f'Bearer {endpoint.key}'
        timer = perf.Timer()
        # A proxy in front of the model (RunPod) answers 405 / 502 / 504 for a few seconds now and then: the same
        # endpoint is asked again before the call fails or moves on.
        for attempt in range(len(_TRANSIENT_WAITS) + 1):
            try:
                async with session.post(
                    f'{endpoint.url}/chat/completions',
                    data=JSONCodec.dumps({**payload, 'model': model}),
                    headers=headers,
                ) as response:
                    status = response.status
                    text = await _read_stream(response) if payload.get('stream') and status == 200 else await response.text()
            except (aiohttp.ClientError, asyncio.TimeoutError) as e:
                status, text = 0, f'{type(e).__name__}: {e}'
            if status not in _TRANSIENT_STATUSES or attempt == len(_TRANSIENT_WAITS):
                break
            log.warning('Tracker LLM %s answered %s; asking again in %ss', endpoint.name, status or 'nothing', _TRANSIENT_WAITS[attempt])
            await asyncio.sleep(_TRANSIENT_WAITS[attempt])
        timer.stop()
        failed = status == 0 or status in _FAILOVER_STATUSES or status >= 500
        _record(endpoint, model, timer, status, text, failover=index > 0, failed=failed, purpose=purpose, meta=meta)
        if failed:
            errors.append(f'{endpoint.name} ({model}): {status or "no response"} {_short(text)}')
            _down_until[endpoint.url] = time.monotonic() + TRACKER_LLM_COOLDOWN
            _model_cache.pop(endpoint.url, None)  # it may come back with another model list
            if index + 1 < len(pairs):
                log.warning(
                    'Tracker LLM %s failed (%s); trying %s',
                    endpoint.name,
                    status or _short(text),
                    pairs[index + 1][0].name,
                )
                continue
            raise TrackerLLMError('All LLM connections failed: ' + ' | '.join(errors))
        _down_until.pop(endpoint.url, None)
        if _last_used != (endpoint.url, model):
            log.info('Tracker using model %r from %s (%s)', model, endpoint.name, endpoint.url)
            _last_used = (endpoint.url, model)
        try:
            return status, JSONCodec.loads(text)
        except Exception:
            return status, text
    raise TrackerLLMError('No LLM connection to try')


def _record(
    endpoint: Endpoint,
    model: str,
    timer,
    status: int,
    text: str,
    failover: bool,
    failed: bool,
    purpose: Optional[str] = None,
    meta: Optional[dict] = None,
) -> None:
    """One tracker LLM call for the monitor: endpoint, model, duration, tokens, failover.

    Calls made for another purpose (file OCR repair, file summaries) are recorded as kind 'file_llm'.
    """
    usage, cut = {}, False
    if not failed:
        try:
            body = JSONCodec.loads(text) or {}
            usage = body.get('usage') or {}
            cut = _finish_reason(body) == 'length'
        except Exception:
            usage = {}
    perf.record(
        'file_llm' if purpose else 'tracker',
        ts=timer.ts,
        source='file' if purpose else 'tracker',
        model_id=model,
        name=endpoint.name,
        status='error' if failed or status >= 400 else 'ok',
        duration_ms=timer.ms,
        input_tokens=usage.get('prompt_tokens'),
        output_tokens=usage.get('completion_tokens'),
        meta={'url': endpoint.url, 'http_status': status, 'failover': failover}
        | ({'purpose': purpose} if purpose else {})
        | ({'finish_reason': 'length'} if cut else {})
        | (meta or {})
        | ({'error': text[:300]} if failed else {}),
    )


def extract_json(text: str) -> dict:
    text = _THINK_RE.sub('', text or '').strip()
    if text.startswith('```'):
        text = re.sub(r'^```(?:json)?\s*|\s*```$', '', text)
    start, end = text.find('{'), text.rfind('}')
    if start == -1 or end <= start:
        raise ValueError('No JSON object in model output')
    return JSONCodec.loads(text[start : end + 1])


def _payload(messages: list[dict], max_tokens: Optional[int], disable_thinking: Optional[bool] = None) -> dict:
    # max_tokens None: not sent, the server lets the model write up to the end of its context window.
    payload = {
        'messages': messages,
        # Greedy and seeded: the same messages give the same reading every time (a rebuild, a re-run to compare a fix).
        'temperature': 0,
        'seed': 7,
        'stream': False,
    }
    off = TRACKER_DISABLE_THINKING if disable_thinking is None else disable_thinking
    if max_tokens:
        # The reasoning counts toward max_tokens: room for it on top of the answer the caller sized.
        payload['max_tokens'] = max_tokens + (0 if off else TRACKER_THINKING_TOKENS)
    payload['chat_template_kwargs'] = {'enable_thinking': not off}
    return payload


def thinking_room(disable_thinking: Optional[bool] = None) -> int:
    """Tokens a call adds for the model's reasoning (0 when thinking is off)."""
    off = TRACKER_DISABLE_THINKING if disable_thinking is None else disable_thinking
    return 0 if off else TRACKER_THINKING_TOKENS


def _content(status: int, body) -> str:
    if status != 200 or not isinstance(body, dict):
        raise TrackerLLMError(f'LLM request failed ({status}): {str(body)[:500]}')
    try:
        return _THINK_RE.sub('', body['choices'][0]['message'].get('content') or '').strip()
    except (KeyError, IndexError, TypeError):
        raise TrackerLLMError(f'Unexpected LLM response: {str(body)[:500]}')


CONTINUE_PROMPT = 'Viết tiếp đúng từ chỗ đang dừng ở trên, không lặp lại phần đã viết.'
MAX_CONTINUATIONS = 3
# Off for the process lifetime once a server refused continue_final_message and the plain way worked instead.
_continue_supported = True


def _raw_content(status: int, body) -> str:
    """The answer text as written (not stripped), so a continuation joins it exactly."""
    _content(status, body)  # raises on a failed or malformed answer
    return _THINK_RE.sub('', body['choices'][0]['message'].get('content') or '')


class CutText(str):
    """Text kept as it was when the model reached the output ceiling (continue_cut=False): a str like any other,
    with .cut set, so a caller that keeps results (summary parts) does not keep this one as complete."""

    cut = True


async def generate_text(
    messages: list[dict],
    max_tokens: Optional[int] = 1024,
    model: Optional[str] = None,
    purpose: Optional[str] = None,
    disable_thinking: Optional[bool] = None,
    continue_cut: bool = True,
    json_schema: Optional[dict] = None,
) -> str:
    """Plain completion, used for file and image summaries.

    continue_cut=False: max_tokens is a ceiling against a model running on (repeating itself); an answer that
    reaches it is kept as it is, not continued, and returned as a CutText (its .cut tells the caller).

    model overrides TRACKER_MODEL (comma-separated ids, first served wins); purpose labels the call for the monitor.
    max_tokens None: no output limit of ours (up to the end of the model's context).
    json_schema: the answer must be a JSON object of this schema (the server's guided decoding), so its keys are
    exactly the ones asked; a server that rejects it is asked again without it.

    An answer cut at the output limit (finish_reason "length") is continued from where it stopped instead of
    being kept cut: the same messages plus what was written, with vLLM's continue_final_message (the model goes on
    inside its own answer); a server without it gets the text back as an assistant turn and is asked to go on.
    Only the missing end is written again. An answer that still cannot be finished (the context is full) raises
    TrackerOutputError rather than passing a cut text as complete.
    """
    if disable_thinking is None and not TRACKER_DISABLE_THINKING:
        # Only the calls that weigh the whole list think (config.TRACKER_THINKING_PURPOSES); reading a file is not.
        disable_thinking = purpose not in TRACKER_THINKING_PURPOSES
    if purpose:
        # Streamed: file summaries and OCR repairs run for minutes. A total limit cut them while the model was still
        # writing; only a stream silent for TRACKER_LLM_TIMEOUT (queued too long, or hung) is given up.
        timeout = aiohttp.ClientTimeout(total=None, sock_connect=20, sock_read=TRACKER_LLM_TIMEOUT)
    else:
        timeout = aiohttp.ClientTimeout(total=TRACKER_LLM_TIMEOUT, sock_connect=20)
    global _continue_supported, _json_schema_supported
    written = ''
    async with aiohttp.ClientSession(timeout=timeout, trust_env=True) as session:
        for round_ in range(MAX_CONTINUATIONS + 1):
            if not written:
                attempts = [(messages, {})]
            else:
                attempts = [
                    ([*messages, {'role': 'assistant', 'content': written}, {'role': 'user', 'content': CONTINUE_PROMPT}], {}),
                ]
                if _continue_supported:
                    attempts.insert(0, (
                        [*messages, {'role': 'assistant', 'content': written}],
                        {'continue_final_message': True, 'add_generation_prompt': False},
                    ))
            for index, (conversation, extra) in enumerate(attempts):
                payload = _payload(conversation, max_tokens, disable_thinking) | extra
                if purpose:
                    payload.update(stream=True, stream_options={'include_usage': True})
                guided = bool(json_schema and _json_schema_supported and not written)
                if guided:
                    payload['response_format'] = {
                        'type': 'json_schema', 'json_schema': {'name': 'answer', 'schema': json_schema, 'strict': True},
                    }
                status, body = await _post(
                    session, payload, model=model, purpose=purpose, meta={'continuation': round_} if round_ else None
                )
                if guided and status == 400:
                    log.warning('LLM server rejected a JSON schema in response_format; asking without it: %s',
                                str(body)[:300])
                    _json_schema_supported = False
                    payload.pop('response_format', None)
                    status, body = await _post(session, payload, model=model, purpose=purpose)
                if not (status == 400 and written):  # a 400 on a continuation: try the next way to ask
                    if index and status == 200:
                        log.info('LLM server does not take continue_final_message; continuing with a follow-up turn')
                        _continue_supported = False
                    break
            if status == 400 and written:
                raise TrackerOutputError(
                    f'Answer cut at the output limit and cannot be continued ({len(written)} characters written): '
                    f'{str(body)[:300]}'
                )
            answer = _raw_content(status, body)
            if (_finish_reason(body) == 'length' and not written and not answer.strip()
                    and not (disable_thinking if disable_thinking is not None else TRACKER_DISABLE_THINKING)):
                # All the room went to thinking and no answer was begun: continuing would only think again (bd2:
                # the whole-list review thought 24k tokens four times, 17 minutes, then failed). Asked once more
                # without thinking.
                log.warning('LLM answer (%s) used all %s tokens thinking; asking again without thinking',
                            purpose or 'text', max_tokens)
                disable_thinking = True
                continue
            written += answer
            if _finish_reason(body) != 'length':
                return written.strip()
            if not continue_cut:
                log.warning('LLM answer (%s) reached its ceiling of %s tokens; kept as it is', purpose or 'text', max_tokens)
                return CutText(written.strip())
            log.warning('LLM answer (%s) cut at the output limit after %s characters; continuing', purpose or 'text', len(written))
    raise TrackerOutputError(f'Answer still cut after {MAX_CONTINUATIONS} continuations ({len(written)} characters)')


async def generate_state_update(
    messages: list[dict],
    max_tokens: Optional[int] = None,
    refs: Optional[list[str]] = None,
    item_ids: Optional[list[str]] = None,
) -> StateDelta:
    """One chat completion returning a validated StateDelta; retries once with the validation error.
    refs, item_ids: the batch's message refs and the ids of the items shown. Not enforced on the answer: a source
    that names no message falls back to the batch's messages, an unknown "viec_cu" is ignored (apply_delta)."""
    global _guided_json_supported
    max_tokens = max_tokens or TRACKER_MAX_TOKENS

    # Streamed: only a stream silent for TRACKER_LLM_TIMEOUT is given up (thinking on a big channel takes minutes).
    timeout = aiohttp.ClientTimeout(total=None, sock_connect=20, sock_read=TRACKER_LLM_TIMEOUT)
    conversation = list(messages)
    last_error = ''

    async with aiohttp.ClientSession(timeout=timeout, trust_env=True) as session:
        for attempt in range(2):
            from open_webui.tracker.token_budget import fits

            if not fits(conversation, max_tokens + thinking_room()):
                raise TrackerOutputError(f'Update call does not fit the context with {max_tokens} tokens to answer')
            payload = _payload(conversation, max_tokens)
            # Streamed so a proxy waiting for the first byte (nginx 504 after ~60 s) does not cut a long update.
            payload.update(stream=True, stream_options={'include_usage': True})
            if _guided_json_supported:
                # Any valid JSON object, fields in any order. A JSON schema here made the server write fields in
                # the schema's order with no way back: an update written first (the batch's first message changed
                # an old item) left no place for the new item of the next message, and it was lost. The fields and
                # values are described in the prompt (answer_shape) and read leniently by StateDelta.
                payload['response_format'] = {'type': 'json_object'}

            status, body = await _post(session, payload)
            if status == 400 and _guided_json_supported:
                log.warning('Tracker LLM rejected response_format, falling back to plain JSON: %s', body)
                _guided_json_supported = False
                payload.pop('response_format', None)
                status, body = await _post(session, payload)

            content = _content(status, body)
            if _finish_reason(body) == 'length':
                # Cut at the token limit: asking again for the same messages is cut again. The start and the end
                # of what was written show whether the update was long or the model went in circles.
                log.warning(
                    'Tracker state update cut at %s tokens (%s characters). Start: %s ... End: %s',
                    max_tokens, len(content), content[:600].replace('\n', ' '), content[-600:].replace('\n', ' '),
                )
                raise TrackerOutputError(f'State update cut at {max_tokens} tokens ({len(content)} characters)')
            try:
                return StateDelta.model_validate(extract_json(content))
            except (ValueError, ValidationError) as e:
                last_error = str(e)[:1000]
                log.warning('Tracker LLM returned invalid state (attempt %s): %s', attempt + 1, last_error)
                conversation = [
                    *messages,
                    {'role': 'assistant', 'content': content[:4000]},
                    {
                        'role': 'user',
                        'content': f'JSON không hợp lệ: {last_error}\nHãy trả về lại đúng một đối tượng JSON.',
                    },
                ]

    raise TrackerOutputError(f'Invalid state after retry: {last_error}')


def _finish_reason(body) -> Optional[str]:
    try:
        return body['choices'][0].get('finish_reason')
    except (KeyError, IndexError, TypeError, AttributeError):
        return None
