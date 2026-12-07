"""How close each work item is to the new messages, by meaning, with the embedding model of Knowledge (bge-m3).

Used to choose the items shown to the update model when the list does not fit (schema._items_for_prompt): a
message that says "PA05 HN" or "báo cáo T11" finds the item it is about even when it shares no exact word with it
(abbreviations, synonyms, another word order). Item vectors are cached by their text, so only new or changed items
are embedded. Outside the app the embedding server is called directly (_embedding_function). When no embedding model
is available (none configured, the server failing), None is returned and the shared-word count is used instead.
"""

import hashlib
import logging
import sys
from collections import OrderedDict
from typing import Optional

log = logging.getLogger(__name__)

CACHE_SIZE = 20_000
MESSAGE_CHARS = 2_000  # of each message embedded; the start says what it is about
MAX_MESSAGES = 40

_cache: 'OrderedDict[str, list[float]]' = OrderedDict()


EMBED_BATCH = 64
EMBED_TIMEOUT = 60
_remote: dict = {}  # (engine, url, model, key) -> function, built once per setting


async def _embedding_function():
    """The embedding function: the app's own when the tracker runs inside Open WebUI (TRACKER_WORKER_MODE=app), else
    the embedding server called directly (TRACKER_EMBEDDING_BASE_URL, or the Knowledge settings when they point to an
    OpenAI-compatible or Ollama server): a worker run on its own, and a dry run, choose by meaning like the app does.
    None without either (a local sentence-transformers model is only loaded by the app)."""
    main = sys.modules.get('open_webui.main')
    app = getattr(main, 'app', None)
    function = getattr(getattr(app, 'state', None), 'EMBEDDING_FUNCTION', None)
    if function is not None:
        return function
    try:
        return await _remote_function()
    except Exception as error:
        log.warning('Tracker: no embedding server (%s)', error)
        return None


async def _remote_function():
    from open_webui.tracker.config import (
        TRACKER_EMBEDDING_API_KEY,
        TRACKER_EMBEDDING_BASE_URL,
        TRACKER_EMBEDDING_MODEL,
    )

    if TRACKER_EMBEDDING_BASE_URL:
        engine, url, key, model = 'openai', TRACKER_EMBEDDING_BASE_URL, TRACKER_EMBEDDING_API_KEY, TRACKER_EMBEDDING_MODEL
    else:
        from open_webui.models.config import Config

        values = await Config.get_many(
            'rag.embedding_engine', 'rag.embedding_model', 'rag.openai.api_base_url', 'rag.openai.api_key',
            'rag.ollama.base_url', 'rag.ollama.api_key',
        )
        engine = str(values.get('rag.embedding_engine') or '').strip().lower()
        if engine not in ('openai', 'ollama'):
            return None
        url = values.get(f'rag.{engine}.api_base_url' if engine == 'openai' else 'rag.ollama.base_url') or ''
        key = values.get(f'rag.{engine}.api_key') or ''
        model = values.get('rag.embedding_model') or TRACKER_EMBEDDING_MODEL
    url = str(url or '').rstrip('/')
    if not url or not model:
        return None
    signature = (engine, url, model, key)
    if signature not in _remote:
        _remote.clear()
        _remote[signature] = _make_remote(engine, url, str(key or ''), str(model))
    return _remote[signature]


def _make_remote(engine: str, url: str, key: str, model: str):
    import aiohttp

    async def embed(texts, prefix=None, user=None):
        texts = [texts] if isinstance(texts, str) else list(texts)
        if prefix:
            texts = [f'{prefix}{t}' for t in texts]
        headers = {'Content-Type': 'application/json', **({'Authorization': f'Bearer {key}'} if key else {})}
        vectors: list = []
        timeout = aiohttp.ClientTimeout(total=EMBED_TIMEOUT)
        async with aiohttp.ClientSession(timeout=timeout, trust_env=True) as session:
            for start in range(0, len(texts), EMBED_BATCH):
                chunk = texts[start : start + EMBED_BATCH]
                if engine == 'ollama':
                    async with session.post(f'{url}/api/embed', json={'model': model, 'input': chunk}, headers=headers) as r:
                        r.raise_for_status()
                        vectors += (await r.json())['embeddings']
                else:
                    async with session.post(f'{url}/embeddings', json={'model': model, 'input': chunk}, headers=headers) as r:
                        r.raise_for_status()
                        data = sorted((await r.json())['data'], key=lambda d: d.get('index', 0))
                        vectors += [d['embedding'] for d in data]
        return vectors

    return embed


def _normalized(vectors):
    import numpy as np

    array = np.asarray(vectors, dtype=np.float32)
    if array.ndim != 2 or not array.size or not np.isfinite(array).all():
        raise ValueError('invalid embedding vectors')
    norms = np.linalg.norm(array, axis=1, keepdims=True)
    norms[norms == 0] = 1.0
    return array / norms


async def closest(queries: list[str], candidates: list[str]) -> Optional[list[tuple[int, float]]]:
    """For each query, the candidate closest in meaning and how close (cosine), or None without embeddings."""
    if not queries or not candidates:
        return None
    scores = await _matrix(candidates, queries)
    if scores is None:
        return None
    best = scores.argmax(axis=0)
    return [(int(best[q]), float(scores[best[q], q])) for q in range(len(queries))]


_cache_function = None


async def _vectors(function, texts: list[str], prefix, kind: str) -> list[list[float]]:
    """Embeddings of these texts, the ones seen before from the cache (items and messages alike: the same messages
    are asked about by several calls of a run). The cache is emptied when the embedding function changes."""
    global _cache_function
    if function is not _cache_function:
        _cache.clear()
        _cache_function = function
    keys = [hashlib.sha256(f'{kind}|{prefix}\n{text}'.encode()).hexdigest() for text in texts]
    found = {key: _cache[key] for key in keys if key in _cache}  # taken before the await: another call may evict them
    missing = {key: text for key, text in zip(keys, texts) if key not in found}
    if missing:
        vectors = await function(list(missing.values()), prefix=prefix)
        if len(vectors) != len(missing):
            raise ValueError('embedding count does not match')
        found.update({key: list(vector) for key, vector in zip(missing, vectors)})
    for key in keys:
        _cache[key] = found[key]
        _cache.move_to_end(key)
    while len(_cache) > CACHE_SIZE:
        _cache.popitem(last=False)
    return [found[key] for key in keys]


async def _matrix(item_texts: list[str], message_texts: list[str]):
    """items x messages cosine matrix (numpy), or None."""
    function = await _embedding_function()
    messages = [text[:MESSAGE_CHARS] for text in message_texts]
    if function is None or not item_texts or not messages:
        return None
    try:
        from open_webui.models.config import Config

        prefixes = await Config.get_many('rag.embedding_query_prefix', 'rag.embedding_content_prefix')
        query_prefix = prefixes.get('rag.embedding_query_prefix')
        content_prefix = prefixes.get('rag.embedding_content_prefix')
        asked = _normalized(await _vectors(function, messages, query_prefix, 'query'))
        items = _normalized(await _vectors(function, item_texts, content_prefix, 'document'))
        if items.shape[1] != asked.shape[1]:
            raise ValueError('embedding sizes differ (model changed)')
        return items @ asked.T
    except Exception as e:
        log.warning('Tracker: embedding failed, matching by shared words instead: %s', e)
        return None


async def nearest(queries: list[str], candidates: list[str], k: int) -> Optional[list[list[int]]]:
    """For each query, the k candidates closest in meaning (best first), or None without embeddings."""
    if not queries or not candidates:
        return None
    scores = await _matrix(candidates, queries)
    if scores is None:
        return None
    from open_webui.tracker.identity import fuse

    return [fuse(query, candidates, list(scores[:, q].argsort()[::-1][:max(k * 3, 12)]), k)
            for q, query in enumerate(queries)]


async def item_scores(item_texts: list[str], message_texts: list[str]) -> Optional[list[float]]:
    """For each item, its highest similarity to any of the messages (a batch can be about several things)."""
    messages = [text for text in message_texts if text and text.strip()][-MAX_MESSAGES:]
    scores = await _matrix(item_texts, messages)
    return None if scores is None else scores.max(axis=1).tolist()
