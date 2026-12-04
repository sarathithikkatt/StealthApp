"""Unit tests for _transcription_process JSON-lines stdin/stdout protocol."""

import base64
import io
import json
import sys
from types import SimpleNamespace

import numpy as np

from stealthapp.ai import _transcription_process as tp


def test_transcription_protocol_load_fallback_transcribe_and_quit(monkeypatch):
    init_calls: list[tuple[str, str, str]] = []

    class FakeSegment:
        def __init__(self, text: str):
            self.text = text

    class FakeWhisperModel:
        def __init__(self, model_size: str, device: str = "auto", compute_type: str = "auto"):
            init_calls.append((model_size, device, compute_type))
            if device == "cuda":
                raise RuntimeError("CUDA driver not available")

        def transcribe(self, audio, **kwargs):
            assert isinstance(audio, np.ndarray)
            assert kwargs.get("initial_prompt") == "Technical interview"
            return [FakeSegment(" hello "), FakeSegment(" world ")], None

    monkeypatch.setitem(
        sys.modules,
        "faster_whisper",
        SimpleNamespace(WhisperModel=FakeWhisperModel),
    )

    pcm_i16 = (np.sin(np.linspace(0, 10, 1600)) * 10000).astype(np.int16).tobytes()
    b64_pcm = base64.b64encode(pcm_i16).decode("ascii")

    commands = [
        json.dumps({
            "cmd": "load",
            "model": "base",
            "device": "cuda",
            "compute_type": "float16",
            "initial_prompt": "Technical interview",
        }),
        json.dumps({
            "cmd": "transcribe",
            "pcm": b64_pcm,
            "rate": 16000,
        }),
        json.dumps({"cmd": "quit"}),
    ]
    stdin_buf = io.StringIO("\n".join(commands) + "\n")
    stdout_buf = io.StringIO()

    tp.main(in_stream=stdin_buf, out_stream=stdout_buf)

    lines = [json.loads(line) for line in stdout_buf.getvalue().splitlines() if line.strip()]
    assert lines[0] == {"status": "started"}
    assert lines[1] == {"status": "loading model base"}
    assert "warning" in lines[2] and "falling back" in lines[2]["warning"]
    assert lines[3] == {"status": "ready"}
    assert lines[4] == {"text": "hello world"}
    assert init_calls == [("base", "cuda", "float16"), ("base", "cpu", "int8")]


def test_transcription_protocol_rejects_transcribe_before_load():
    stdin_buf = io.StringIO(
        json.dumps({"cmd": "transcribe", "pcm": "", "rate": 16000}) + "\n"
        + json.dumps({"cmd": "quit"}) + "\n"
    )
    stdout_buf = io.StringIO()

    tp.main(in_stream=stdin_buf, out_stream=stdout_buf)

    lines = [json.loads(line) for line in stdout_buf.getvalue().splitlines() if line.strip()]
    assert lines[0] == {"status": "started"}
    assert lines[1] == {"error": "model not loaded"}
