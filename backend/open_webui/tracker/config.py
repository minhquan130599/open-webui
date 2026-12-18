import os
from datetime import datetime


def _bool_env(name: str, default: bool) -> bool:
    return os.getenv(name, str(default)).strip().lower() == 'true'


def _int_env(name: str, default: int, minimum: int = 1) -> int:
    try:
        return max(int(os.getenv(name) or default), minimum)
    except (ValueError, TypeError):
        return default


ENABLE_PROJECT_TRACKER = _bool_env('ENABLE_PROJECT_TRACKER', False)
# The assistant changing work items from a private chat (or the Telegram bot): one item (update_project_work) or a
# list the user sent (update_project_work_batch). Every row must name its channel; the user's own rights apply.
# Read-only project tools and edits made through the channel UI are independent of this switch.
TRACKER_ENABLE_CHAT_EDITS = _bool_env('TRACKER_ENABLE_CHAT_EDITS', True)
# The assistant changing work items when asked inside the channel (tracker.tools.update_project_work): the asking
# message is tagged with what was saved, so the tracker reading it does not write the same change again.
TRACKER_ENABLE_CHANNEL_EDITS = _bool_env('TRACKER_ENABLE_CHANNEL_EDITS', True)
# From when the messages the AI assistant answers (calling it or replying to it) are left to it (tracker.service.left_to_ai): when it got the edit tool in
# the channels (S1: 15/12/2026 13:45). Older messages are read as before.
TRACKER_AI_LEFT_SINCE = os.environ.get('TRACKER_AI_LEFT_SINCE', '2026-12-15T13:45:00+07:00')
try:
    TRACKER_AI_LEFT_SINCE_NS = int(datetime.fromisoformat(TRACKER_AI_LEFT_SINCE).timestamp() * 1_000_000_000)
except ValueError:
    TRACKER_AI_LEFT_SINCE_NS = 0
# Who may change a channel's progress when the channel did not choose (tracker.edits.can_edit): 'admin' admins only,
# 'quan_ly' admins + the channel's owner and managers, 'thanh_vien' also every member for the work given to them,
# 'moi_nguoi' every member, everything a manager may. Below 'moi_nguoi' the same level applies to what messages
# change: a change read from the message of someone who may not make it waits for a manager (tracker.permits).
EDIT_LEVELS = ('admin', 'quan_ly', 'thanh_vien', 'moi_nguoi')
TRACKER_EDIT_LEVEL = os.getenv('TRACKER_EDIT_LEVEL', 'moi_nguoi').strip().lower()
if TRACKER_EDIT_LEVEL not in EDIT_LEVELS:
    TRACKER_EDIT_LEVEL = 'moi_nguoi'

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

# Reconcile mode: each group of messages (and each file) is ONE model call that sees every open item of the channel,
# with thinking on (the model compares before it answers); what it decides is applied after code-only checks (ids
# exist, numbers and names are written in the messages). The older pipeline (an item list cut by meaning, then a
# yes/no check of every field, second looks, re-reads of rejected proposals, pairs asked for twins) asked the model
# many small questions, each seeing a slice; their answers overturned right ones (S1 audit, 12/12/2026).
TRACKER_RECONCILE = _bool_env('TRACKER_RECONCILE', True)

# A call with thinking writes for minutes on a big channel: streamed, so only a silent stream this long is given up.
TRACKER_LLM_TIMEOUT = _int_env('TRACKER_LLM_TIMEOUT', 900 if TRACKER_RECONCILE else 300)
# The longest answer of one update call (the JSON, thinking not counted: see TRACKER_THINKING_TOKENS): a cap, not a
# cost (the model stops when done). A cut answer is thrown away and the group read again in halves.
TRACKER_MAX_TOKENS = _int_env('TRACKER_MAX_TOKENS', 16_384 if TRACKER_RECONCILE else 8192)
# A single message whose answer was cut is read once more with twice the room, at most this (input + answer stay
# within the context).
TRACKER_RETRY_MAX_TOKENS = _int_env('TRACKER_RETRY_MAX_TOKENS', 32_768 if TRACKER_RECONCILE else 12_288)
# Asks the server for a JSON object (response_format json_object, fields in any order). Falls back to plain text if rejected.
TRACKER_GUIDED_JSON = _bool_env('TRACKER_GUIDED_JSON', True)
# Sends chat_template_kwargs.enable_thinking=false (Qwen3 templates); ignored by other templates. Thinking is on in
# reconcile mode: the server (vLLM with a reasoning parser) returns it apart from the answer, which stays plain JSON.
TRACKER_DISABLE_THINKING = _bool_env('TRACKER_DISABLE_THINKING', not TRACKER_RECONCILE)
# Tokens added to every call's answer limit while thinking is on: the reasoning counts toward max_tokens.
TRACKER_THINKING_TOKENS = _int_env('TRACKER_THINKING_TOKENS', 16_384, minimum=0)
# The calls that think (by purpose; the update call always does when thinking is on). Reading a file, choosing its
# rows and the other mechanical calls answer without it: on bd2-report-proj-26 thinking was ~60% of 1.5M tokens
# written to read 29 spreadsheets, three hours for one channel.
TRACKER_FILES_AT_ONCE = _int_env('TRACKER_FILES_AT_ONCE', 4, minimum=1)  # files of a batch read side by side
TRACKER_THINKING_PURPOSES = frozenset(
    # The whole-list review for twins thinks: without it, it merged different steps and different projects of the same
    # customer (bd2-report-proj-26, bd2-si-ent&sme). An answer lost in thinking is asked again without it (llm).
    p.strip() for p in os.environ.get('TRACKER_THINKING_PURPOSES', 'tracker_dedupe').split(',') if p.strip()
)

# The embedding server used to choose what the model is shown (relevance.py), when the tracker does not run inside
# Open WebUI (a worker on its own, a dry run) or should not use Knowledge's settings: an OpenAI-compatible /embeddings
# endpoint (vLLM, TEI, Infinity). Unset: the app's embedding function, else Knowledge's settings (openai / ollama).
TRACKER_EMBEDDING_BASE_URL = (os.getenv('TRACKER_EMBEDDING_BASE_URL') or '').rstrip('/')
TRACKER_EMBEDDING_API_KEY = os.getenv('TRACKER_EMBEDDING_API_KEY') or ''
TRACKER_EMBEDDING_MODEL = os.getenv('TRACKER_EMBEDDING_MODEL', 'bge-m3')

# The model server's load, read from its Prometheus /metrics (vLLM: requests running and waiting), so the tracker
# leaves the model to the chat users when they need it: of TRACKER_LLM_TOTAL_SLOTS requests the server runs at once,
# the tracker takes what the chat leaves free (keeping TRACKER_LLM_CHAT_HEADROOM for new chat requests), between 1
# and TRACKER_LLM_MAX_PARALLEL; requests queued at the server leave it one. Empty URL: read from the model's base URL.
TRACKER_LLM_ADAPTIVE = _bool_env('TRACKER_LLM_ADAPTIVE', True)
TRACKER_LLM_METRICS_URL = (os.getenv('TRACKER_LLM_METRICS_URL') or '').rstrip('/')
TRACKER_LLM_TOTAL_SLOTS = _int_env('TRACKER_LLM_TOTAL_SLOTS', 16)
TRACKER_LLM_CHAT_HEADROOM = _int_env('TRACKER_LLM_CHAT_HEADROOM', 2, minimum=0)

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

# Sizes of one update call, for the model's context (TRACKER_CONTEXT_TOKENS, 64k). Measured on the tracker's call
# logs: ~3.1 characters per token for messages, ~2.6 for file text; the model writes ~35 tokens a second, so the
# time of a call is mostly its answer, not what it reads. One update call at most:
#   rules (system prompt)                    ~3k tokens
#   items shown   TRACKER_STATE_PROMPT_CHARS 48k chars  ~17k tokens
#   closed / waiting items, replied messages             ~3k tokens
#   messages      TRACKER_GROUP_MAX_CHARS    36k chars  ~13k tokens
#   answer        TRACKER_MAX_TOKENS                     ~8k tokens (12k on a retry of one message)
#   = ~44k tokens; ~53k if the text tokenizes like file text: room left in 64k.
# Reconcile mode (a 256k model, Knight): every open item is shown, so the sizes grow:
#   rules ~4k + items TRACKER_STATE_PROMPT_CHARS 300k chars (~100k tokens, only a channel of ~1500 items fills it)
#   + messages TRACKER_GROUP_MAX_CHARS 90k chars (~30k) + answer 16k + thinking 16k = ~170k tokens of 262k.
TRACKER_CONTEXT_TOKENS = _int_env('TRACKER_CONTEXT_TOKENS', 262_144 if TRACKER_RECONCILE else 65_536)

# A channel is processed once it has this many pending messages, or after it has been idle this long.
TRACKER_BATCH_SIZE = _int_env('TRACKER_BATCH_SIZE', 30)
TRACKER_IDLE_SECONDS = _int_env('TRACKER_IDLE_SECONDS', 90)
TRACKER_BATCH_MAX_MESSAGES = _int_env('TRACKER_BATCH_MAX_MESSAGES', 200 if TRACKER_RECONCILE else 120)
# Messages taken in one run (then read in groups, below): about two full groups.
TRACKER_BATCH_MAX_CHARS = _int_env('TRACKER_BATCH_MAX_CHARS', 180_000 if TRACKER_RECONCILE else 72_000)
# Messages read in one call to the update model, by their length: each message weighs its length / 1500 characters
# (at least 1), a group holds up to TRACKER_GROUP_MAX_MESSAGES of weight and TRACKER_GROUP_MAX_CHARS of text: about 30
# short messages, 20 of ~2000 characters, or a few long plans. What a call writes grows with what its messages report,
# not with their number; the weight keeps long reports and plans to fewer per call so the answer fits. Each call costs
# a model answer and a check of what it proposes, so a few big calls are much faster than many small ones. A message no
# change was recorded for is asked about again (service._cover_messages). Messages of different days share a call:
# each is shown with its time, and relative dates are read from the day of the message that writes them.
# 30 in reconcile mode too: a call over 59 messages (with ~60k tokens of items) recorded one change (bd2, 12/12).
TRACKER_GROUP_MAX_MESSAGES = _int_env('TRACKER_GROUP_MAX_MESSAGES', 30)
TRACKER_GROUP_MAX_CHARS = _int_env('TRACKER_GROUP_MAX_CHARS', 90_000 if TRACKER_RECONCILE else 36_000)
TRACKER_GROUP_WEIGHT_CHARS = _int_env('TRACKER_GROUP_WEIGHT_CHARS', 1_500)
# A longer message is not cut: it is read in parts of this size over consecutive updates.
TRACKER_MESSAGE_MAX_CHARS = _int_env('TRACKER_MESSAGE_MAX_CHARS', 40_000 if TRACKER_RECONCILE else 12_000)
TRACKER_STATE_MAX_CHARS = _int_env('TRACKER_STATE_MAX_CHARS', 12_000)
# Work items shown to the update model with each call: a plan of hundreds of rows is cut to the items the new
# messages are about (by meaning: the embedding model, relevance.py), so the call fits the context (see above).
# Reconcile mode shows every open item up to this size: an item the model does not see is written again as new work.
TRACKER_STATE_PROMPT_CHARS = _int_env('TRACKER_STATE_PROMPT_CHARS', 300_000 if TRACKER_RECONCILE else 48_000)
# Reconcile mode, a list longer than this: two tiers, every item in a short line (id, name, owners, status, deadline,
# source row) and this many in full (details, blocker, progress): those closest to the new messages and the most
# recently changed. 0: every item in full.
TRACKER_PROMPT_DETAIL_ITEMS = _int_env('TRACKER_PROMPT_DETAIL_ITEMS', 60, minimum=0)

# File reading (extract.py, fastrows.py) and row choice (filerows.py), sized for the model's context: bigger parts
# mean fewer calls, and the row choice sees every open item (a row matched only against a few neighbours by meaning
# was taken for new work when its item was not among them).
TRACKER_DOC_SEGMENT_CHARS = _int_env('TRACKER_DOC_SEGMENT_CHARS', 40_000 if TRACKER_RECONCILE else 12_000)
TRACKER_TABLE_SEGMENT_CHARS = _int_env('TRACKER_TABLE_SEGMENT_CHARS', 40_000 if TRACKER_RECONCILE else 12_000)
TRACKER_TABLE_SEGMENT_ROWS = _int_env('TRACKER_TABLE_SEGMENT_ROWS', 80 if TRACKER_RECONCILE else 20)
TRACKER_TABLE_ANSWER_TOKENS = _int_env('TRACKER_TABLE_ANSWER_TOKENS', 32_000 if TRACKER_RECONCILE else 12_000)
TRACKER_FAST_ROWS_PER_CALL = _int_env('TRACKER_FAST_ROWS_PER_CALL', 200 if TRACKER_RECONCILE else 60)
TRACKER_FILE_ROWS_PER_CALL = _int_env('TRACKER_FILE_ROWS_PER_CALL', 150 if TRACKER_RECONCILE else 30)
# Items shown in full next to a file's rows (the closest to them), then (reconcile) every other one in a short line.
TRACKER_FILE_ITEMS_CHARS = _int_env('TRACKER_FILE_ITEMS_CHARS', 30_000 if TRACKER_RECONCILE else 12_000)
TRACKER_FILE_INDEX_CHARS = _int_env('TRACKER_FILE_INDEX_CHARS', 60_000)
TRACKER_FILE_CLOSED_CHARS = _int_env('TRACKER_FILE_CLOSED_CHARS', 30_000 if TRACKER_RECONCILE else 4_000)
# Once a day per active channel, the open items closest to each other are asked about in pairs and the ones the model
# says are one piece of work are merged (dedupe.py).
TRACKER_DEDUPE_DAILY = _bool_env('TRACKER_DEDUPE_DAILY', True)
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
# Spreadsheets read from their cells (fastrows.py): the model says what the columns and rows are, code copies the cells,
# instead of the model writing every row again as a task. False: every sheet read the full way (extract_table).
TRACKER_FAST_TABLES = _bool_env('TRACKER_FAST_TABLES', True)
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
    # Who may change a channel's progress by hand when the channel did not choose (tracker.edits.can_edit).
    'tracker.edit_level': ('edit_level', str),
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
        'edit_level': TRACKER_EDIT_LEVEL,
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
            elif name == 'edit_level':
                if str(value) in EDIT_LEVELS:
                    values[name] = str(value)
            else:
                values[name] = str(value)
    except Exception:
        pass  # database unavailable: keep the environment defaults
    _runtime_cache = (time.monotonic(), values)
    return values


def reset_runtime_cache() -> None:
    global _runtime_cache
    _runtime_cache = (0.0, {})
