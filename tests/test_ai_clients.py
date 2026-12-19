"""Unit tests for context trimming, VLM message formatting, SSE parsing, and AI clients."""

import json
import os
from types import SimpleNamespace

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

import httpx
import pytest

from stealthapp.ai.base import (
    AIEngine,
    OCRScanner,
    Transcriber,
    estimate_message_chars,
    trim_messages_to_budget,
)
import stealthapp.ai.ollama_client as ollama_mod
from stealthapp.ai.ollama_client import OllamaClient
import stealthapp.ai.openai_compat_client as openai_mod
from stealthapp.ai.openai_compat_client import OpenAICompatClient, parse_sse_line
from stealthapp.core.config import Config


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


def test_estimate_message_chars_and_trim_edge_cases():
    assert estimate_message_chars({"content": "hello"}) == 5
    multimodal = {
        "role": "user",
        "content": [
            {"type": "text", "text": "describe"},
            {"type": "image_url", "image_url": {"url": "data:image/png;base64,AAA"}},
        ],
    }
    assert estimate_message_chars(multimodal) == len("describe") + 256
    assert estimate_message_chars({"content": 12345}) == 5

    # None/empty system prompt omits system message
    assert trim_messages_to_budget(None, [], max_chars=100) == []
    assert trim_messages_to_budget("", [{"role": "user", "content": "hi"}], max_chars=100) == [
        {"role": "user", "content": "hi"}
    ]

    # Single leading assistant message dropped alone; latest message preserved even over budget
    hist = [
        {"role": "assistant", "content": "orphan"},
        {"role": "user", "content": "very long latest message exceeding budget"},
    ]
    res = trim_messages_to_budget("sys", hist, max_chars=10)
    assert res == [
        {"role": "system", "content": "sys"},
        {"role": "user", "content": "very long latest message exceeding budget"},
    ]


def test_base_interfaces_enforce_contracts():
    ai = AIEngine()
    with pytest.raises(NotImplementedError):
        ai.send_message("hi")
    with pytest.raises(NotImplementedError):
        ai.clear_history()
    with pytest.raises(NotImplementedError):
        ai.set_model("m")
    with pytest.raises(NotImplementedError):
        ai.ping()

    tr = Transcriber()
    with pytest.raises(NotImplementedError):
        tr.load_model()
    with pytest.raises(NotImplementedError):
        tr.process_chunk(b"123", 16000)

    ocr = OCRScanner()
    with pytest.raises(NotImplementedError):
        ocr.scan(None)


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


def test_parse_sse_line_edge_cases():
    assert parse_sse_line("") == (False, "")
    assert parse_sse_line("event: ping") == (False, "")
    assert parse_sse_line("data: {broken json") == (False, "")
    assert parse_sse_line('data: {"choices": []}') == (False, "")
    assert parse_sse_line('data: {"choices": [{"delta": {}, "message": {"content": "fallback"}}]}') == (
        False,
        "fallback",
    )


def test_ollama_client_validates_httpx_streaming_cancel_and_errors(tmp_path, monkeypatch):
    cfg = Config(str(tmp_path / "cfg.json"))
    cfg.set_many({"ollama_temperature": 0.4, "ollama_model": "llama3"})
    client = OllamaClient(cfg)

    errors: list[str] = []
    tokens: list[str] = []
    done_msgs: list[str] = []
    statuses: list[str] = []
    client.error_occurred.connect(errors.append)
    client.token_received.connect(tokens.append)
    client.response_done.connect(done_msgs.append)
    client.status_changed.connect(statuses.append)

    # Missing httpx guard
    monkeypatch.setattr(ollama_mod, "_HAS_HTTPX", False)
    client.chat("hello")
    assert len(errors) == 1 and "httpx" in errors[0]
    assert client._history == []
    monkeypatch.setattr(ollama_mod, "_HAS_HTTPX", True)

    captured_requests = []

    class FakeResp:
        def __init__(self, lines, status_err=None):
            self._lines = lines
            self._status_err = status_err

        def __enter__(self):
            return self

        def __exit__(self, *args):
            return False

        def raise_for_status(self):
            if self._status_err:
                raise self._status_err

        def iter_lines(self):
            yield from self._lines

    class FakeHttpClient:
        def __init__(self, handler):
            self._handler = handler

        def __enter__(self):
            return self

        def __exit__(self, *args):
            return False

        def stream(self, method, url, json=None):
            captured_requests.append((method, url, json))
            return self._handler()

        def get(self, url):
            return self._handler(url)

        def close(self):
            pass

    # Successful stream ignoring blank and malformed JSON lines
    lines = [
        "",
        "not-json",
        json.dumps({"message": {"content": "Hi "}}),
        json.dumps({"message": {"content": "there"}, "done": True}),
    ]
    monkeypatch.setattr(ollama_mod.httpx, "Client", lambda **_kw: FakeHttpClient(lambda: FakeResp(lines)))
    client._history.append({"role": "user", "content": "hi", "images": ["b64img"]})
    client._stream_chat("hi", model="llama3.2-vision")

    assert tokens == ["Hi ", "there"]
    assert done_msgs == ["Hi there"]
    assert statuses == ["thinking", "ready"]
    assert client._history[-1] == {"role": "assistant", "content": "Hi there"}
    assert captured_requests[-1][2]["model"] == "llama3.2-vision"
    assert captured_requests[-1][2]["options"] == {"temperature": 0.4}
    assert client._active_client is None

    # Cancelled mid-stream skips response_done and does not append assistant message
    done_msgs.clear()
    statuses.clear()
    hist_len_before = len(client._history)

    def cancel_mid_stream():
        client.cancel()
        return FakeResp([json.dumps({"message": {"content": "partial"}})])

    monkeypatch.setattr(ollama_mod.httpx, "Client", lambda **_kw: FakeHttpClient(cancel_mid_stream))
    client._cancel_event.clear()
    client._stream_chat("cancelled")
    assert done_msgs == []
    assert len(client._history) == hist_len_before
    assert statuses[-1] == "ready"

    # ConnectError sets offline status
    errors.clear()
    statuses.clear()
    client._cancel_event.clear()

    def raise_connect():
        raise httpx.ConnectError("refused")

    monkeypatch.setattr(ollama_mod.httpx, "Client", lambda **_kw: FakeHttpClient(raise_connect))
    client._stream_chat("fail")
    assert len(errors) == 1 and "Cannot connect" in errors[0]
    assert statuses[-1] == "offline"

    # Ping validates 200 vs non-200 vs ConnectError
    statuses.clear()
    monkeypatch.setattr(
        ollama_mod.httpx,
        "Client",
        lambda **_kw: FakeHttpClient(lambda _u: SimpleNamespace(status_code=200)),
    )
    client._ping()
    monkeypatch.setattr(
        ollama_mod.httpx,
        "Client",
        lambda **_kw: FakeHttpClient(lambda _u: SimpleNamespace(status_code=503)),
    )
    client._ping()
    assert statuses == ["ready", "offline"]

    client.set_model("mistral")
    assert cfg.get("ollama_model") == "mistral"
    client.clear_history()
    assert client._history == []


def test_openai_compat_client_url_headers_vlm_and_errors(tmp_path, monkeypatch):
    cfg = Config(str(tmp_path / "cfg.json"))
    cfg.set_many({
        "ai_engine": "openai_compat",
        "openai_base_url": "http://localhost:1234/v1/",
        "openai_api_key": "  ",
        "openai_model": "gpt-4o-mini",
    })
    c = OpenAICompatClient(cfg)
    assert c._v1_url("/chat/completions") == "http://localhost:1234/v1/chat/completions"
    assert c._headers() == {"Content-Type": "application/json"}

    cfg.set_many({"openai_base_url": "http://localhost:1234", "openai_api_key": " key-123 "})
    c2 = OpenAICompatClient(cfg)
    assert c2._v1_url("/models") == "http://localhost:1234/v1/models"
    assert c2._headers()["Authorization"] == "Bearer key-123"

    # VLM multimodal formatting vs plain text
    monkeypatch.setattr(openai_mod.threading, "Thread", lambda **_kw: SimpleNamespace(start=lambda: None))
    c2.chat("look", images=["PNG_B64"])
    assert c2._history[-1] == {
        "role": "user",
        "content": [
            {"type": "text", "text": "look"},
            {"type": "image_url", "image_url": {"url": "data:image/png;base64,PNG_B64"}},
        ],
    }
    c2.chat("plain")
    assert c2._history[-1] == {"role": "user", "content": "plain"}

    # Missing httpx guard
    errors: list[str] = []
    c2.error_occurred.connect(errors.append)
    monkeypatch.setattr(openai_mod, "_HAS_HTTPX", False)
    c2.chat("blocked")
    assert len(errors) == 1 and "httpx" in errors[0]
    monkeypatch.setattr(openai_mod, "_HAS_HTTPX", True)

    # Stream SSE + ConnectError + Ping
    tokens: list[str] = []
    done_msgs: list[str] = []
    statuses: list[str] = []
    c2.token_received.connect(tokens.append)
    c2.response_done.connect(done_msgs.append)
    c2.status_changed.connect(statuses.append)

    class FakeResp:
        def __enter__(self):
            return self

        def __exit__(self, *args):
            return False

        def raise_for_status(self):
            pass

        def iter_lines(self):
            yield ": keepalive"
            yield 'data: {"choices":[{"delta":{"content":"A"}}]}'
            yield 'data: {"choices":[{"delta":{"content":"B"}}]}'
            yield "data: [DONE]"

    class FakeClient:
        def __enter__(self):
            return self

        def __exit__(self, *args):
            return False

        def stream(self, *_a, **_kw):
            return FakeResp()

        def get(self, *_a, **_kw):
            return SimpleNamespace(status_code=200)

        def close(self):
            pass

    monkeypatch.setattr(openai_mod.httpx, "Client", lambda **_kw: FakeClient())
    c2._stream_chat("plain")
    assert tokens == ["A", "B"]
    assert done_msgs == ["AB"]
    assert statuses == ["thinking", "ready"]

    c2._ping()
    assert statuses[-1] == "ready"

    c2.set_model("gpt-4o")
    assert cfg.get("openai_model") == "gpt-4o"
    c2.clear_history()
    assert c2._history == []
