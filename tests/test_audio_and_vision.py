"""Unit tests for audio mixing, VAD chunking, AudioRecorder, VisionWidget, and capture guards."""

import io
import os
from pathlib import Path
from types import SimpleNamespace

import numpy as np
from PIL import Image

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PyQt6.QtGui import QPixmap

import stealthapp.audio.recorder as rec_mod
from stealthapp.audio.recorder import AudioRecorder, _VadChunker, mix_audio_streams
from stealthapp.ai.transcript import TranscriptionWorker
from stealthapp.core.config import Config
import stealthapp.widgets.vision_widget as vw_mod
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


def test_mix_and_vad_chunker_edge_cases():
    # Empty + empty -> empty float32
    empty = np.empty(0, dtype=np.float32)
    mixed_empty = mix_audio_streams(empty, empty)
    assert len(mixed_empty) == 0 and mixed_empty.dtype == np.float32

    # Negative saturation clips to -1.0
    neg_hot = np.full(10, -3.0, dtype=np.float32)
    assert np.all(mix_audio_streams(neg_hot, neg_hot) >= -1.0)

    # Push-to-talk (continuous=False) never auto-emits until flush()
    ptt = _VadChunker(continuous=False, vad_threshold=0.05, silence_secs=0.5, max_chunk_secs=1.0)
    speech = np.full(800, 0.2, dtype=np.float32)
    silence = np.zeros(800, dtype=np.float32)
    assert ptt.feed(speech, 0.0) is None
    assert ptt.feed(silence, 10.0) is None
    flushed = ptt.flush()
    assert flushed is not None and len(flushed) == 1600
    assert ptt.flush() is None

    # Continuous mode preserves up to 3 pre-roll frames and flushes on empty samples after silence
    vad = _VadChunker(continuous=True, vad_threshold=0.05, silence_secs=1.0, max_chunk_secs=5.0)
    quiet = np.full(100, 0.01, dtype=np.float32)
    for t in (0.0, 0.1, 0.2, 0.3):
        assert vad.feed(quiet, t) is None
    assert vad.feed(np.full(100, 0.2, dtype=np.float32), 0.4) is None
    out = vad.feed(np.empty(0, dtype=np.float32), 1.5)
    # 3 pre-roll frames (300) + 1 speech frame (100) = 400
    assert out is not None and len(out) == 400


def test_audio_recorder_mode_device_start_and_resampling_validations(tmp_path, monkeypatch):
    cfg = Config(str(tmp_path / "cfg.json"))
    cfg.set("audio_source_mode", "invalid_mode")
    rec = AudioRecorder(cfg)
    assert rec.get_source_mode() == "mic"

    # Case-insensitive config mode normalization
    cfg.set("audio_source_mode", "SYSTEM")
    rec_sys = AudioRecorder(cfg)
    assert rec_sys.get_source_mode() == "system"

    # set_source_mode validation
    assert rec.set_source_mode("bogus") is False
    assert rec.get_source_mode() == "mic"
    assert rec.set_source_mode("Both") is True
    assert cfg.get("audio_source_mode") == "both"

    rec._recording = True
    assert rec.set_source_mode("mic") is False
    assert rec.set_device(0) is False
    assert rec.set_loopback_device(0) is False
    rec._recording = False

    # start() missing dependency / OS guards
    errors: list[str] = []
    rec.error_occurred.connect(errors.append)

    monkeypatch.setattr(rec_mod, "_HAS_SD", False)
    rec.set_source_mode("mic")
    rec.start()
    assert rec._recording is False
    assert "sounddevice" in errors[-1]

    monkeypatch.setattr(rec_mod, "_HAS_SD", True)
    monkeypatch.setattr(rec_mod.platform, "system", lambda: "Linux")
    rec.set_source_mode("system")
    rec.start()
    assert rec._recording is False
    assert "WASAPI" in errors[-1]

    # Device validation against enumerated devices
    monkeypatch.setattr(
        AudioRecorder,
        "list_devices",
        staticmethod(lambda: [{"index": 2, "name": "USB Mic", "default_rate": 48000, "is_default": True}]),
    )
    monkeypatch.setattr(
        AudioRecorder,
        "list_loopback_devices",
        staticmethod(lambda: [{"index": 9, "name": "Speakers", "default_rate": 48000, "is_default": True}]),
    )
    assert rec.set_device(999) is False
    assert rec.set_device(2) is True
    assert cfg.get("audio_device_index") == 2

    assert rec.set_loopback_device(999) is False
    assert rec.set_loopback_device(9) is True
    assert cfg.get("audio_loopback_device_index") == 9

    # Resampling and chunk emission clipping validations
    arr = np.linspace(-0.5, 0.5, 160, dtype=np.float32)
    same = rec._resample_audio(arr, 16000, 16000)
    assert np.array_equal(same, arr)
    assert len(rec._resample_audio(np.empty(0, dtype=np.float32), 48000, 16000)) == 0

    if rec_mod._HAS_SCIPY:
        down_scipy = rec._resample_audio(np.ones(480, dtype=np.float32), 48000, 16000)
        assert len(down_scipy) == 160 and down_scipy.dtype == np.float32

    monkeypatch.setattr(rec_mod, "_HAS_SCIPY", False)
    down = rec._resample_audio(np.ones(480, dtype=np.float32), 48000, 16000)
    assert len(down) == 160 and down.dtype == np.float32

    chunks: list[tuple[bytes, int]] = []
    rec.chunk_ready.connect(lambda b, r: chunks.append((b, r)))
    rec._emit_chunk(np.empty(0, dtype=np.float32))
    assert chunks == []

    rec._emit_chunk(np.array([2.5, -2.5], dtype=np.float32))
    assert len(chunks) == 1
    pcm_i16 = np.frombuffer(chunks[0][0], dtype=np.int16)
    assert pcm_i16[0] == 32767
    assert pcm_i16[1] == -32767


def test_vision_win32_print_window_guards_and_widget_validations(qapp, tmp_path, monkeypatch):
    # Non-Windows helpers return 0 / None safely
    monkeypatch.setattr(vw_mod.platform, "system", lambda: "Linux")
    assert vw_mod.find_window_by_name(["chrome"]) == 0
    assert vw_mod.get_window_rect(123) is None
    assert vw_mod._print_window_to_pil(123) is None

    # Windows invalid hwnd / invalid rect guards
    monkeypatch.setattr(vw_mod.platform, "system", lambda: "Windows")
    assert vw_mod._print_window_to_pil(0) is None

    monkeypatch.setattr(vw_mod, "get_window_rect", lambda _h: (0, 0, 0, 100))
    assert vw_mod._print_window_to_pil(123) is None

    # PrintWindow blank-image guard vs valid high-contrast capture
    monkeypatch.setattr(vw_mod, "get_window_rect", lambda _h: (0, 0, 20, 20))

    class FakeFn:
        def __init__(self, impl):
            self._impl = impl
            self.argtypes = None
            self.restype = None

        def __call__(self, *args):
            return self._impl(*args)

    pixel_fill = {"byte": 255, "high_contrast": False}

    def fake_get_di_bits(_dc, _bmp, _start, height, buf, _bmi, _usage):
        raw = bytearray(20 * 20 * 4)
        if pixel_fill["high_contrast"]:
            for i in range(0, len(raw) // 2, 4):
                raw[i : i + 4] = b"\x00\x00\x00\xff"
            for i in range(len(raw) // 2, len(raw), 4):
                raw[i : i + 4] = b"\xff\xff\xff\xff"
        else:
            raw[:] = bytes([pixel_fill["byte"]]) * len(raw)
        vw_mod.ctypes.memmove(buf, bytes(raw), len(raw))
        return height

    fake_user32 = SimpleNamespace(
        GetWindowDC=FakeFn(lambda _h: 11),
        ReleaseDC=FakeFn(lambda _h, _dc: 1),
        PrintWindow=FakeFn(lambda _h, _dc, _f: 1),
    )
    fake_gdi32 = SimpleNamespace(
        CreateCompatibleDC=FakeFn(lambda _dc: 22),
        CreateCompatibleBitmap=FakeFn(lambda _dc, _w, _h: 33),
        SelectObject=FakeFn(lambda _dc, _obj: 44),
        DeleteObject=FakeFn(lambda _obj: 1),
        DeleteDC=FakeFn(lambda _dc: 1),
        GetDIBits=FakeFn(fake_get_di_bits),
    )
    monkeypatch.setattr(
        vw_mod.ctypes,
        "windll",
        SimpleNamespace(user32=fake_user32, gdi32=fake_gdi32),
        raising=False,
    )

    assert vw_mod._print_window_to_pil(123) is None  # Blank uniform image rejected (std_dev < 15)

    pixel_fill["high_contrast"] = True
    captured_pil = vw_mod._print_window_to_pil(123)
    assert captured_pil is not None and captured_pil.size == (20, 20)

    # VisionWidget mode toggle, missing window, empty/invalid PNG, and button lock/unlock
    monkeypatch.chdir(tmp_path)
    cfg = Config(str(tmp_path / "cfg.json"))
    cfg.set_many({"vision_mode": "ocr", "debug": False})
    vw = VisionWidget(cfg)

    vw._toggle_vision_mode()
    assert cfg.get("vision_mode") == "vlm"
    assert vw._mode_btn.text() == "VLM"
    vw._toggle_vision_mode()
    assert cfg.get("vision_mode") == "ocr"
    assert vw._mode_btn.text() == "OCR"

    monkeypatch.setattr(vw_mod, "find_window_by_name", lambda _names: 0)
    vw._capture_target(["google chrome"])
    assert "Could not find" in vw._info.text()

    scan_calls: list[QPixmap] = []
    monkeypatch.setattr(vw._scanner, "scan", lambda pm: scan_calls.append(pm))

    # Empty bytes and corrupt bytes are rejected before OCR
    vw.process_captured_bytes(b"")
    vw.process_captured_bytes(b"corrupt-png-bytes")
    assert scan_calls == []
    assert vw._info.text() == "Invalid capture image"

    # Valid PNG locks capture buttons; OCR success/error re-enables them
    buf = io.BytesIO()
    Image.new("RGB", (16, 16), (10, 20, 30)).save(buf, format="PNG")
    vw.process_captured_bytes(buf.getvalue())
    assert len(scan_calls) == 1
    assert not vw._btn_chrome.isEnabled()
    assert not vw._btn_snip.isEnabled()

    extracted: list[str] = []
    vw.text_extracted.connect(extracted.append)
    vw._on_ocr_success("Detected code")
    assert extracted == ["Detected code"]
    assert vw._btn_chrome.isEnabled()
    assert vw._btn_snip.isEnabled()

    vw._start_ocr(scan_calls[0])
    assert not vw._btn_screen.isEnabled()
    vw._on_ocr_error("blank")
    assert "OCR Error" in vw._info.text()
    assert vw._btn_screen.isEnabled()
