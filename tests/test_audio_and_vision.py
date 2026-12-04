"""Unit tests for audio mixing, VAD chunking, vision privacy guard, and VLM routing."""

import os
from pathlib import Path
import numpy as np
from PIL import Image
import io

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from stealthapp.audio.recorder import _VadChunker, mix_audio_streams
from stealthapp.ai.transcript import TranscriptionWorker
from stealthapp.core.config import Config
from stealthapp.widgets.vision_widget import VisionWidget


def test_mix_audio_streams_aligns_lengths_and_clips():
    mic = np.full(160, 0.8, dtype=np.float32)
    sys_audio = np.full(100, 0.6, dtype=np.float32)
    mixed = mix_audio_streams(mic, sys_audio)
    assert len(mixed) == 160
    assert np.allclose(mixed[:100], 0.7)
    assert np.allclose(mixed[100:], 0.4)

    hot = np.full(10, 3.0, dtype=np.float32)
    assert np.all(mix_audio_streams(hot, hot) <= 1.0)


def test_vad_chunker_emits_on_silence_and_max_duration():
    chunker = _VadChunker(continuous=True, vad_threshold=0.05, silence_secs=1.0, max_chunk_secs=5.0)
    silence = np.zeros(1600, dtype=np.float32)
    speech = np.full(1600, 0.2, dtype=np.float32)

    assert chunker.feed(silence, 0.0) is None
    assert chunker.feed(speech, 1.0) is None
    assert chunker.feed(silence, 1.5) is None
    chunk = chunker.feed(silence, 2.1)
    assert chunk is not None and len(chunk) >= 3200

    # Max duration trigger even during continuous speech
    assert chunker.feed(speech, 10.0) is None
    chunk2 = chunker.feed(speech, 15.1)
    assert chunk2 is not None and len(chunk2) >= 3200


def test_vision_privacy_guard_and_vlm_routing(qapp, tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)

    cfg = Config(str(tmp_path / "cfg.json"))
    cfg.set_many({"debug": False, "vision_mode": "vlm"})

    vw = VisionWidget(cfg)
    ocr_calls = []
    monkeypatch.setattr(vw._scanner, "scan", lambda pm: ocr_calls.append(pm))

    received_imgs: list[bytes] = []
    vw.image_captured.connect(received_imgs.append)

    buf = io.BytesIO()
    Image.new("RGB", (32, 32), (10, 120, 220)).save(buf, format="PNG")
    png_bytes = buf.getvalue()

    vw.process_captured_bytes(png_bytes)
    assert not (Path(tmp_path) / "last_capture.png").exists()
    assert ocr_calls == []
    assert received_imgs == [png_bytes]

    cfg.set("debug", True)
    vw.process_captured_bytes(png_bytes)
    assert (Path(tmp_path) / "last_capture.png").exists()


def test_transcription_worker_frozen_command(monkeypatch):
    monkeypatch.setattr("sys.frozen", False, raising=False)
    cmd_dev = TranscriptionWorker._build_worker_command()
    assert cmd_dev[1:] == ["-m", "stealthapp.ai._transcription_process"]

    monkeypatch.setattr("sys.frozen", True, raising=False)
    cmd_frozen = TranscriptionWorker._build_worker_command()
    assert cmd_frozen[1:] == ["--transcription-worker"]
