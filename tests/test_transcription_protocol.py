"""Unit tests for _transcription_process protocol and TranscriptionWorker validations."""

import base64
import io
import json
import os
import sys
from types import SimpleNamespace

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

import numpy as np

from stealthapp.ai import _transcription_process as tp
from stealthapp.ai import transcript as tr_mod
from stealthapp.ai.transcript import TranscriptionWorker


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


def test_transcription_protocol_rejects_malformed_json_unknown_cmd_and_ignores_bom():
    stdin_buf = io.StringIO(
        "\ufeff   \n"
        + "{not-json\n"
        + json.dumps({"cmd": "ping"}) + "\n"
        + json.dumps({"cmd": "quit"}) + "\n"
    )
    stdout_buf = io.StringIO()

    tp.main(in_stream=stdin_buf, out_stream=stdout_buf)

    lines = [json.loads(line) for line in stdout_buf.getvalue().splitlines() if line.strip()]
    assert lines[0] == {"status": "started"}
    assert "protocol error" in lines[1]["error"]
    assert lines[2] == {"error": "unknown cmd: ping"}


def test_transcription_protocol_cpu_int8_load_failure_does_not_loop(monkeypatch):
    init_calls = []

    class FailingWhisperModel:
        def __init__(self, model_size: str, device: str = "auto", compute_type: str = "auto"):
            init_calls.append((model_size, device, compute_type))
            raise RuntimeError("weights corrupted")

    monkeypatch.setitem(
        sys.modules,
        "faster_whisper",
        SimpleNamespace(WhisperModel=FailingWhisperModel),
    )

    stdin_buf = io.StringIO(
        json.dumps({"cmd": "load", "model": "base", "device": "cpu", "compute_type": "int8"}) + "\n"
        + json.dumps({"cmd": "quit"}) + "\n"
    )
    stdout_buf = io.StringIO()

    tp.main(in_stream=stdin_buf, out_stream=stdout_buf)

    lines = [json.loads(line) for line in stdout_buf.getvalue().splitlines() if line.strip()]
    assert init_calls == [("base", "cpu", "int8")]
    assert not any("warning" in entry for entry in lines)
    assert any("model load failed" in entry.get("error", "") for entry in lines)


def test_transcription_protocol_runtime_fallback_normalization_and_bad_pcm(monkeypatch):
    transcribe_audio_peaks = []

    class FakeSegment:
        def __init__(self, text: str):
            self.text = text

    class FakeWhisperModel:
        def __init__(self, model_size: str, device: str = "auto", compute_type: str = "auto"):
            self.device = device

        def transcribe(self, audio, **_kwargs):
            if self.device == "cuda":
                raise RuntimeError("cuDNN error during inference")
            if len(audio) > 0:
                transcribe_audio_peaks.append(float(np.max(np.abs(audio))))
            return [FakeSegment("fallback"), FakeSegment(""), FakeSegment("ok")], None

    monkeypatch.setitem(
        sys.modules,
        "faster_whisper",
        SimpleNamespace(WhisperModel=FakeWhisperModel),
    )

    # Low-amplitude audio (max ~ 0.305) should be normalized to 1.0 before transcribe()
    pcm_i16 = np.array([10000, -10000, 5000, -5000], dtype=np.int16).tobytes()
    b64_pcm = base64.b64encode(pcm_i16).decode("ascii")

    stdin_buf = io.StringIO(
        json.dumps({"cmd": "load", "model": "base", "device": "cuda", "compute_type": "float16"}) + "\n"
        + json.dumps({"cmd": "transcribe", "pcm": b64_pcm, "rate": 16000}) + "\n"
        + json.dumps({"cmd": "transcribe", "pcm": "!!!invalid-base64!!!", "rate": 16000}) + "\n"
        + json.dumps({"cmd": "quit"}) + "\n"
    )
    stdout_buf = io.StringIO()

    tp.main(in_stream=stdin_buf, out_stream=stdout_buf)

    lines = [json.loads(line) for line in stdout_buf.getvalue().splitlines() if line.strip()]
    assert any("falling back to cpu/int8" in e.get("warning", "") for e in lines)
    assert any(e == {"text": "fallback ok"} for e in lines)
    assert any("transcribe failed" in e.get("error", "") for e in lines)
    assert transcribe_audio_peaks and np.isclose(transcribe_audio_peaks[0], 1.0, atol=1e-5)


def test_transcription_worker_validation_guards_broken_pipe_and_privacy(tmp_path, monkeypatch):
    worker = TranscriptionWorker(debug=False)

    # Audio validation
    assert worker._validate_audio(b"", 16000) is False
    assert worker._validate_audio(b"\x00\x01", 0) is False
    assert worker._validate_audio(b"\x00\x01", -16000) is False
    assert worker._validate_audio(b"\x00\x01", "16000") is False
    assert worker._validate_audio(b"\x00\x01", 16000.5) is False
    assert worker._validate_audio(b"\x00\x01", True) is False
    assert worker._validate_audio(b"\x00\x01", False) is False
    assert worker._validate_audio(b"\x00\x01", 16000) is True

    # process_chunk ignores inactive worker or invalid audio
    sent_calls = []
    monkeypatch.setattr(worker, "_send_transcribe", lambda p, r: sent_calls.append((p, r)) or True)

    worker.is_active = False
    worker.process_chunk(b"\x01\x02", 16000)
    assert sent_calls == []

    worker.is_active = True
    worker.process_chunk(b"", 16000)
    worker.process_chunk(b"\x01\x02", -1)
    assert sent_calls == []

    worker.process_chunk(b"\x01\x02", 16000)
    assert sent_calls == [(b"\x01\x02", 16000)]

    # Restore real _send_transcribe and test missing proc / BrokenPipeError reset
    monkeypatch.undo()
    assert worker._send_transcribe(b"\x01\x02", 16000) is False

    class BrokenStdin:
        def write(self, _data):
            raise BrokenPipeError("broken pipe")

        def flush(self):
            pass

    worker._proc = SimpleNamespace(stdin=BrokenStdin(), terminate=lambda: None)
    assert worker._send_transcribe(b"\x01\x02", 16000) is False
    assert worker._proc is None

    # load_model re-entry guard when already _loading
    worker._loading = True
    popen_calls = []
    monkeypatch.setattr("subprocess.Popen", lambda *a, **kw: popen_calls.append(a))
    worker.load_model()
    assert popen_calls == []
    worker._loading = False

    # Privacy guard for _write_transcript_to_file
    fake_file = tmp_path / "src" / "stealthapp" / "ai" / "transcript.py"
    fake_file.parent.mkdir(parents=True)
    fake_file.write_text("", encoding="utf-8")
    monkeypatch.setattr(tr_mod, "__file__", str(fake_file))

    transcript_path = tmp_path / "transcripts.txt"
    worker._debug = False
    worker._write_transcript_to_file("secret line")
    assert not transcript_path.exists()

    worker._debug = True
    worker._write_transcript_to_file("recorded line")
    assert transcript_path.exists()
    assert "recorded line" in transcript_path.read_text(encoding="utf-8")

    # shutdown handles None or populated proc safely
    terminated = []
    written = []

    class OkStdin:
        def write(self, data):
            written.append(json.loads(data))

        def flush(self):
            pass

    worker._proc = SimpleNamespace(stdin=OkStdin(), terminate=lambda: terminated.append(True))
    worker.shutdown()
    assert written == [{"cmd": "quit"}]
    assert terminated == [True]
