"""Token budgeting for local models. No network tokenizer downloads."""
import json
import math
from functools import lru_cache
from open_webui.tracker.config import TRACKER_CONTEXT_TOKENS, TRACKER_TOKENIZER_PATH


@lru_cache(maxsize=1)
def _tokenizer():
    if TRACKER_TOKENIZER_PATH:
        try:
            from transformers import AutoTokenizer
            return AutoTokenizer.from_pretrained(TRACKER_TOKENIZER_PATH, local_files_only=True, trust_remote_code=False)
        except Exception:
            pass
    return None


def estimate(messages):
    tokenizer = _tokenizer()
    if tokenizer is not None:
        try:
            return len(tokenizer.apply_chat_template(messages, tokenize=True, add_generation_prompt=True))
        except Exception:
            pass
    text = json.dumps(messages, ensure_ascii=False)
    # Conservative estimate for multilingual input, not an exact count for Qwen.
    return math.ceil(len(text.encode('utf-8')) / 2.5) + len(messages) * 16


def fits(messages, output_tokens, context=TRACKER_CONTEXT_TOKENS):
    return estimate(messages) + (output_tokens or 1024) + 512 <= context
