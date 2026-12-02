import os


def _bool_env(name: str, default: bool) -> bool:
    return os.getenv(name, str(default)).strip().lower() == 'true'


def _int_env(name: str, default: int, minimum: int = 1) -> int:
    try:
        return max(int(os.getenv(name) or default), minimum)
    except (ValueError, TypeError):
        return default


ENABLE_PROJECT_TRACKER = _bool_env('ENABLE_PROJECT_TRACKER', False)

# 'app' runs the worker loop inside every Open WebUI process; 'external' expects
# `python -m open_webui.tracker.worker` to run in its own container.
TRACKER_WORKER_MODE = os.getenv('TRACKER_WORKER_MODE', 'app').strip().lower()

# OpenAI-compatible endpoint (vLLM) used for state updates. When unset, the tracker uses the first enabled
# OpenAI connection from Admin > Settings > Connections, read on every call so edits there apply without
# a restart (OPENAI_API_BASE_URL only seeds that setting on first start).
TRACKER_LLM_BASE_URL = (os.getenv('TRACKER_LLM_BASE_URL') or '').rstrip('/')
TRACKER_LLM_API_KEY = os.getenv('TRACKER_LLM_API_KEY') or ''
TRACKER_MODEL = os.getenv('TRACKER_MODEL', '')
# On a failed call (no response, 401/403/404/429/5xx...) try the next connection: those serving TRACKER_MODEL
# first (TRACKER_MODEL may list several, e.g. "nai,gpt-4o-mini"), then the others with their first chat model.
TRACKER_LLM_FAILOVER = _bool_env('TRACKER_LLM_FAILOVER', True)
# A connection that failed is tried last for this many seconds.
TRACKER_LLM_COOLDOWN = _int_env('TRACKER_LLM_COOLDOWN', 300)
TRACKER_LLM_TIMEOUT = _int_env('TRACKER_LLM_TIMEOUT', 300)
TRACKER_MAX_TOKENS = _int_env('TRACKER_MAX_TOKENS', 4096)
# Asks the server for a JSON object (response_format json_object, fields in any order). Falls back to plain text if rejected.
TRACKER_GUIDED_JSON = _bool_env('TRACKER_GUIDED_JSON', True)
# Sends chat_template_kwargs.enable_thinking=false (Qwen3 templates); ignored by other templates.
TRACKER_DISABLE_THINKING = _bool_env('TRACKER_DISABLE_THINKING', True)

# Cluster-wide cap on concurrent tracker LLM calls (counted via active leases).
TRACKER_MAX_CONCURRENCY = _int_env('TRACKER_MAX_CONCURRENCY', 2)
# Of those, how many may be channel rebuilds ("Tổng hợp lại"). One slot always stays for new messages (when
# TRACKER_MAX_CONCURRENCY is 1 a rebuild may still take it, or rebuilds would never run).
TRACKER_MAX_REBUILDS = _int_env('TRACKER_MAX_REBUILDS', 1)
# Model calls at once in this process, all channels and steps together (file reading, row choice, updates); a free
# slot goes to a live update before a rebuild (llm._Limiter).
TRACKER_LLM_MAX_PARALLEL = _int_env('TRACKER_LLM_MAX_PARALLEL', 8)
TRACKER_POLL_INTERVAL = _int_env('TRACKER_POLL_INTERVAL', 5)
# A running channel renews its lease every minute (worker.py), so the lease only needs to outlast a few missed
# renewals: after a restart, a channel the stopped process was working on is picked up again within this time.
TRACKER_LEASE_SECONDS = _int_env('TRACKER_LEASE_SECONDS', 180)

# A channel is processed once it has this many pending messages, or after it has been idle this long.
TRACKER_BATCH_SIZE = _int_env('TRACKER_BATCH_SIZE', 30)
TRACKER_IDLE_SECONDS = _int_env('TRACKER_IDLE_SECONDS', 90)
TRACKER_BATCH_MAX_MESSAGES = _int_env('TRACKER_BATCH_MAX_MESSAGES', 80)
# Sized for a 32k-token context: state (~4k tokens) + batch (~10k tokens) + output (4k tokens).
TRACKER_BATCH_MAX_CHARS = _int_env('TRACKER_BATCH_MAX_CHARS', 24_000)
# Messages read in one call to the update model. Catching up (a rebuild, a busy channel) reads them a few at a time,
# in order, each call seeing what the previous ones changed, as when they arrived one by one: one call over a
# few dozen messages wrote the summary of a completion report but left the items' status unchanged.
TRACKER_GROUP_MAX_MESSAGES = _int_env('TRACKER_GROUP_MAX_MESSAGES', 8)
# A message sent this long after the one before starts a new call: live, messages are read about a minute and a half
# after the channel goes quiet, so messages hours or days apart were never read together; a rebuild keeps that, each
# call seeing what the earlier ones changed (a report sent days after the task was given updates the listed item).
TRACKER_GROUP_GAP_SECONDS = _int_env('TRACKER_GROUP_GAP_SECONDS', 900)
# A longer message is not cut: it is read in parts of this size over consecutive updates.
TRACKER_MESSAGE_MAX_CHARS = _int_env('TRACKER_MESSAGE_MAX_CHARS', 12_000)
TRACKER_STATE_MAX_CHARS = _int_env('TRACKER_STATE_MAX_CHARS', 12_000)
# Work items shown to the update model with each batch: a plan of hundreds of rows is cut to the items the new
# messages are about, so state + messages + answer stay within a 32k-token context.
TRACKER_STATE_PROMPT_CHARS = _int_env('TRACKER_STATE_PROMPT_CHARS', 24_000)
# The room is what the new messages need, not the whole cap: this much for a short message, plus as much again as
# the messages are long (a long message or a batch that mentions many things gets more items), up to the cap.
# A long list in the prompt also tempts the model to rewrite items the messages did not touch.
TRACKER_STATE_PROMPT_MIN_CHARS = _int_env('TRACKER_STATE_PROMPT_MIN_CHARS', 7_000)

# Unprocessed messages injected verbatim when answering, so answers include the latest activity.
TRACKER_TAIL_LIMIT = _int_env('TRACKER_TAIL_LIMIT', 50)
TRACKER_TAIL_MAX_CHARS = _int_env('TRACKER_TAIL_MAX_CHARS', 8_000)

TRACKER_TIMEZONE = os.getenv('TRACKER_TIMEZONE', 'Asia/Ho_Chi_Minh')
# The organization the users work for: tells the file reader who is inside (teams, roles) and who is outside
# (customers, investors, agencies) among the owners a file names.
TRACKER_COMPANY_NAME = os.getenv(
    'TRACKER_COMPANY_NAME', 'NCS (Công ty cổ phần Công nghệ An ninh mạng Quốc gia Việt Nam)'
)

# Attachments (P2). Files use the text Open WebUI already extracted; images go to the same model as vision input.
TRACKER_ENABLE_FILES = _bool_env('TRACKER_ENABLE_FILES', True)
TRACKER_ENABLE_IMAGES = _bool_env('TRACKER_ENABLE_IMAGES', True)
TRACKER_FILE_CHUNK_CHARS = _int_env('TRACKER_FILE_CHUNK_CHARS', 12_000)
# Every chunk of a document is read up to this many (480k chars at the default chunk size); beyond that the
# chunks are evenly spaced and the summary says how much was read.
TRACKER_FILE_MAX_CHUNKS = _int_env('TRACKER_FILE_MAX_CHUNKS', 40)
# Room for a document that lists many work items; longer summaries are reduced again, not cut.
TRACKER_ATTACHMENT_SUMMARY_MAX_CHARS = _int_env('TRACKER_ATTACHMENT_SUMMARY_MAX_CHARS', 6_000)
# A message waits this long for Open WebUI to finish extracting its files before it is processed without them.
TRACKER_FILE_WAIT_SECONDS = _int_env('TRACKER_FILE_WAIT_SECONDS', 600)
TRACKER_IMAGE_MAX_SIDE = _int_env('TRACKER_IMAGE_MAX_SIDE', 1024)
TRACKER_MAX_ATTACHMENTS_PER_MESSAGE = _int_env('TRACKER_MAX_ATTACHMENTS_PER_MESSAGE', 6)


# ---------------------------------------------------------------------------------------------------------
# Settings that can be changed while running (monitor page). The database value wins; the environment
# variable above is only the default. Every worker re-reads them at most every RUNTIME_CACHE_SECONDS.
# ---------------------------------------------------------------------------------------------------------
RUNTIME_KEYS = {
    'tracker.model': ('model', str),
    'tracker.llm_failover': ('failover', bool),
    'tracker.max_concurrency': ('max_concurrency', int),
    'tracker.max_rebuilds': ('max_rebuilds', int),
    'tracker.idle_seconds': ('idle_seconds', int),
    'tracker.batch_size': ('batch_size', int),
}
RUNTIME_CACHE_SECONDS = 10
_runtime_cache: tuple[float, dict] = (0.0, {})


def runtime_defaults() -> dict:
    return {
        'model': TRACKER_MODEL,
        'failover': TRACKER_LLM_FAILOVER,
        'max_concurrency': TRACKER_MAX_CONCURRENCY,
        'max_rebuilds': TRACKER_MAX_REBUILDS,
        'idle_seconds': TRACKER_IDLE_SECONDS,
        'batch_size': TRACKER_BATCH_SIZE,
    }


async def runtime() -> dict:
    """Current tracker settings: database values over environment defaults (cached briefly)."""
    import time

    global _runtime_cache
    cached_at, values = _runtime_cache
    if values and time.monotonic() - cached_at < RUNTIME_CACHE_SECONDS:
        return values
    values = runtime_defaults()
    try:
        from open_webui.models.config import Config

        stored = await Config.get_many(*RUNTIME_KEYS)
        for key, (name, kind) in RUNTIME_KEYS.items():
            value = stored.get(key)
            if value is None or value == '':
                continue
            if kind is bool:
                values[name] = value if isinstance(value, bool) else str(value).lower() == 'true'
            elif kind is int:
                values[name] = max(int(value), 1)
            else:
                values[name] = str(value)
    except Exception:
        pass  # database unavailable: keep the environment defaults
    _runtime_cache = (time.monotonic(), values)
    return values


def reset_runtime_cache() -> None:
    global _runtime_cache
    _runtime_cache = (0.0, {})
