"""Unit tests for context trimming, VLM message formatting, and OpenAI SSE parsing."""

import os

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from stealthapp.ai.base import trim_messages_to_budget
from stealthapp.ai.openai_compat_client import parse_sse_line


def test_trim_messages_keeps_system_prompt_pinned_and_drops_oldest_pairs():
    history = [
        {"role": "user", "content": "u1" * 20},
        {"role": "assistant", "content": "a1" * 20},
        {"role": "user", "content": "u2" * 20},
        {"role": "assistant", "content": "a2" * 20},
        {"role": "user", "content": "latest question"},
    ]
    sys_prompt = "System instructions"
    # System (19) + latest (15) = 34; budget 120 keeps system + pair2 + latest
    messages = trim_messages_to_budget(sys_prompt, history, max_chars=120)

    assert messages[0] == {"role": "system", "content": sys_prompt}
    contents = [m["content"] for m in messages[1:]]
    assert "u1" * 20 not in contents
    assert "a1" * 20 not in contents
    assert contents[-1] == "latest question"


def test_parse_sse_line_handles_tokens_and_done():
    done, tok = parse_sse_line('data: {"choices": [{"delta": {"content": "Hello"}}]}')
    assert done is False
    assert tok == "Hello"

    done, tok = parse_sse_line("data: [DONE]")
    assert done is True
    assert tok == ""

    done, tok = parse_sse_line(": keepalive")
    assert done is False
    assert tok == ""
