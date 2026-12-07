"""Will an update call fit the model's context (TRACKER_CONTEXT_TOKENS)? Checked before the call, so a batch too big is
split by the caller (service: TrackerOutputError -> two halves) instead of the server cutting what it reads."""
import json
import math

from open_webui.tracker.config import TRACKER_CONTEXT_TOKENS

# The tracker's call logs measure ~3.1 characters a token for messages and ~2.6 for file text (config.py); counted
# on UTF-8 bytes (Vietnamese letters are 2-3 bytes) at 2.5 bytes a token, the estimate stays above both.
BYTES_PER_TOKEN = 2.5
MARGIN = 512  # the chat template's own tokens


def estimate(messages: list[dict]) -> int:
    text = json.dumps(messages, ensure_ascii=False)
    return math.ceil(len(text.encode('utf-8')) / BYTES_PER_TOKEN) + 16 * len(messages)


def fits(messages: list[dict], output_tokens: int, context: int = TRACKER_CONTEXT_TOKENS) -> bool:
    return estimate(messages) + output_tokens + MARGIN <= context
