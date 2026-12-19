"""Validation tests for HeaderBar, SnipOverlay, AudioWidget, and OllamaWidget."""

import io
import os
from types import SimpleNamespace

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PIL import Image
from PyQt6.QtCore import QEvent, QPoint, QPointF, QRect, Qt
from PyQt6.QtGui import QKeyEvent, QMouseEvent, QPixmap, QWheelEvent
from PyQt6.QtWidgets import QApplication, QPushButton

from stealthapp.core.config import Config
from stealthapp.widgets.audio_widget import AudioWidget, _VUMeter
from stealthapp.widgets.header_bar import HeaderBar
import stealthapp.widgets.ollama_widget as ow_widget_mod
from stealthapp.widgets.ollama_widget import (
    OllamaWidget,
    _Bubble,
    _ChatBrowser,
    _ChatScrollArea,
    _ModelFetcher,
    _extract_code_blocks,
    _render_markdown_html,
)
from stealthapp.widgets.snip_overlay import SnipOverlay


def test_header_bar_signals(qapp, tmp_path):
    cfg = Config(str(tmp_path / "cfg.json"))
    bar = HeaderBar(cfg)
    minimized = []
    closed = []
    bar.minimize_clicked.connect(lambda: minimized.append(True))
    bar.close_clicked.connect(lambda: closed.append(True))

    buttons = {b.text(): b for b in bar.findChildren(QPushButton)}
    buttons["─"].click()
    buttons["✕"].click()

    assert minimized == [True]
    assert closed == [True]


def test_snip_overlay_selection_normalization_size_guard_and_cancel(qapp, monkeypatch):
    snip = SnipOverlay()
    cancelled = []
    captured = []
    snip.cancelled.connect(lambda: cancelled.append(True))
    snip.region_captured.connect(captured.append)

    # Empty state returns null rect
    assert snip._selection_rect().isNull()

    # Reverse drag (bottom-right to top-left) normalizes rect
    press = QMouseEvent(
        QEvent.Type.MouseButtonPress,
        QPointF(100, 100),
        QPointF(100, 100),
        Qt.MouseButton.LeftButton,
        Qt.MouseButton.LeftButton,
        Qt.KeyboardModifier.NoModifier,
    )
    move = QMouseEvent(
        QEvent.Type.MouseMove,
        QPointF(40, 50),
        QPointF(40, 50),
        Qt.MouseButton.NoButton,
        Qt.MouseButton.LeftButton,
        Qt.KeyboardModifier.NoModifier,
    )
    snip.mousePressEvent(press)
    snip.mouseMoveEvent(move)
    norm = snip._selection_rect()
    assert norm == QRect(QPoint(100, 100), QPoint(40, 50)).normalized()
    assert norm.width() > 0 and norm.height() > 0

    # Escape cancels active drag
    esc = QKeyEvent(QEvent.Type.KeyPress, Qt.Key.Key_Escape, Qt.KeyboardModifier.NoModifier)
    snip.keyPressEvent(esc)
    assert len(cancelled) == 1
    assert snip._dragging is False

    # Right-click cancels
    rclick = QMouseEvent(
        QEvent.Type.MouseButtonPress,
        QPointF(10, 10),
        QPointF(10, 10),
        Qt.MouseButton.RightButton,
        Qt.MouseButton.RightButton,
        Qt.KeyboardModifier.NoModifier,
    )
    snip.mousePressEvent(rclick)
    assert len(cancelled) == 2

    # Tiny selection (< 5x5) is rejected and emits cancelled
    snip.mousePressEvent(
        QMouseEvent(
            QEvent.Type.MouseButtonPress,
            QPointF(10, 10),
            QPointF(10, 10),
            Qt.MouseButton.LeftButton,
            Qt.MouseButton.LeftButton,
            Qt.KeyboardModifier.NoModifier,
        )
    )
    snip.mouseReleaseEvent(
        QMouseEvent(
            QEvent.Type.MouseButtonRelease,
            QPointF(12, 12),
            QPointF(12, 12),
            Qt.MouseButton.LeftButton,
            Qt.MouseButton.NoButton,
            Qt.KeyboardModifier.NoModifier,
        )
    )
    assert len(cancelled) == 3
    assert captured == []

    # _grab_region guards: None screen, null pixmap, valid pixmap
    monkeypatch.setattr(QApplication, "primaryScreen", staticmethod(lambda: None))
    snip._grab_region(QRect(0, 0, 20, 20))
    assert len(cancelled) == 4

    monkeypatch.setattr(
        QApplication,
        "primaryScreen",
        staticmethod(lambda: SimpleNamespace(grabWindow=lambda *a: QPixmap())),
    )
    snip._grab_region(QRect(0, 0, 20, 20))
    assert len(cancelled) == 5

    valid_pm = QPixmap(20, 20)
    valid_pm.fill(Qt.GlobalColor.white)
    monkeypatch.setattr(
        QApplication,
        "primaryScreen",
        staticmethod(lambda: SimpleNamespace(grabWindow=lambda *a: valid_pm)),
    )
    snip._grab_region(QRect(0, 0, 20, 20))
    assert len(captured) == 1
    assert captured[0].startswith(b"\x89PNG")


def test_vu_meter_clamping_and_audio_widget_state_validations(qapp, tmp_path, monkeypatch):
    vu = _VUMeter()
    vu.set_level(-0.5)
    assert vu._level == 0.0
    vu.set_level(2.5)
    assert vu._level == 1.0
    vu.set_level(0.42)
    assert vu._level == 0.42

    monkeypatch.setattr(
        "stealthapp.widgets.audio_widget.AudioRecorder.list_devices",
        staticmethod(lambda: [{"index": 1, "name": "Built-in Mic", "default_rate": 48000, "is_default": True}]),
    )
    monkeypatch.setattr(
        "stealthapp.widgets.audio_widget.AudioRecorder.list_loopback_devices",
        staticmethod(lambda: []),
    )

    cfg = Config(str(tmp_path / "cfg.json"))
    cfg.set_many({"audio_enabled": False, "audio_source_mode": "mic"})
    aw = AudioWidget(cfg)
    try:
        # Empty loopback list inserts placeholder item with None data
        assert aw._loopback_dropdown.count() == 1
        assert aw._loopback_dropdown.itemData(0) is None
        assert "No WASAPI" in aw._loopback_dropdown.itemText(0)

        # Source mode toggles row visibility
        assert not aw._mic_row_widget.isHidden()
        assert aw._loopback_row_widget.isHidden()
        sys_idx = aw._source_dropdown.findData("system")
        aw._source_dropdown.setCurrentIndex(sys_idx)
        assert aw._mic_row_widget.isHidden()
        assert not aw._loopback_row_widget.isHidden()
        both_idx = aw._source_dropdown.findData("both")
        aw._source_dropdown.setCurrentIndex(both_idx)
        assert not aw._mic_row_widget.isHidden()
        assert not aw._loopback_row_widget.isHidden()

        # VAD toggle persists
        aw._vad_btn.setChecked(False)
        assert cfg.get("audio_continuous_mode") is False

        # Deferred model loading & failure handling
        aw._worker._ready = False
        monkeypatch.setattr("stealthapp.widgets.audio_widget.QMetaObject.invokeMethod", lambda *a, **kw: True)
        aw._start_recording()
        assert aw._pending_start is True
        assert not aw._btn.isEnabled()
        assert not aw._source_dropdown.isEnabled()
        assert not aw._device_dropdown.isEnabled()

        aw._on_model_loaded(False, "cuda init error")
        assert aw._pending_start is False
        assert aw._recording is False
        assert aw._btn.isEnabled()
        assert aw._btn.text() == "Start Mic"
        assert aw._source_dropdown.isEnabled()
        assert aw._device_dropdown.isEnabled()
        assert aw._loopback_dropdown.isEnabled()
        assert "Model load failed" in aw._info.text()

        # Pending start triggers recording once model loads
        aw._start_recording()
        assert aw._pending_start is True
        monkeypatch.setattr(aw._recorder, "start", lambda: None)
        aw._worker._ready = True
        aw._on_model_loaded(True, "")
        assert aw._pending_start is False
        assert aw._btn.text() == "Stop Mic"
        assert aw._btn.isEnabled()

        # Error stops recording, preserves error text, and re-enables controls
        aw._vu.set_level(0.75)
        aw._on_error("Stream lost")
        assert aw._recording is False
        assert aw._vu._level == 0.0
        assert aw._btn.text() == "Start Mic"
        assert "⚠ Stream lost" in aw._info.text()
        assert aw._device_dropdown.isEnabled()
        assert aw._loopback_dropdown.isEnabled()
        assert aw._source_dropdown.isEnabled()

        # Invalid / out-of-range dropdown index ignored cleanly
        aw._on_device_changed(-1)
        aw._on_loopback_changed(-1)
    finally:
        aw.close()


def test_markdown_helpers_bubble_safety_and_wheel_propagation(qapp):
    assert _extract_code_blocks("plain text only") == ""
    md = "Intro\n```python\nx = 1\n```\nMiddle\n```\ny = 2\n```"
    assert _extract_code_blocks(md) == "x = 1\n\ny = 2"

    html_out = _render_markdown_html("**bold**", is_user=False)
    assert html_out is not None and "<strong>bold</strong>" in html_out

    # User bubble escapes HTML and omits copy buttons
    user_bubble = _Bubble("<script>alert(1)</script>", is_user=True)
    assert user_bubble._copy_btn is None
    assert user_bubble._copy_code_btn is None
    assert "&lt;script&gt;" in user_bubble._browser.toHtml()

    # AI bubble shows Copy Code button only when fenced code is present
    ai_bubble = _Bubble("No code here", is_user=False)
    assert ai_bubble._copy_btn is not None
    assert ai_bubble._copy_code_btn.isHidden()

    ai_bubble.set_markdown("```py\nprint('hi')\n```")
    assert not ai_bubble._copy_code_btn.isHidden()
    ai_bubble._copy_code()
    assert QApplication.clipboard().text() == "print('hi')"
    ai_bubble._copy_markdown()
    assert QApplication.clipboard().text() == "```py\nprint('hi')\n```"

    # Ctrl+Wheel is ignored by chat browser and scroll area so OverlayWindow receives it
    for w in (_ChatBrowser(), _ChatScrollArea()):
        ev_ctrl = QWheelEvent(
            QPointF(5, 5),
            QPointF(5, 5),
            QPoint(0, 0),
            QPoint(0, 120),
            Qt.MouseButton.NoButton,
            Qt.KeyboardModifier.ControlModifier,
            Qt.ScrollPhase.NoScrollPhase,
            False,
        )
        ev_ctrl.accept()
        w.wheelEvent(ev_ctrl)
        assert not ev_ctrl.isAccepted()


def test_ollama_widget_input_preset_model_and_error_validations(qapp, tmp_path, monkeypatch):
    monkeypatch.setattr(_ModelFetcher, "start", lambda self: None)
    cfg = Config(str(tmp_path / "cfg.json"))
    cfg.set_many({
        "ai_engine": "ollama",
        "ollama_enabled": False,
        "ollama_ocr_prompt": None,
        "ollama_vision_model": "llama3.2-vision",
    })
    ow = OllamaWidget(cfg)

    sent_calls = []
    monkeypatch.setattr(ow._client, "chat", lambda text, images=None, model=None: sent_calls.append((text, images, model)))
    monkeypatch.setattr(ow._client, "cancel", lambda: sent_calls.append(("CANCEL", None, None)))

    # Empty / whitespace input rejected
    ow._input.setText("   \t ")
    ow._send()
    assert sent_calls == []

    # Empty transcription / OCR / image rejected
    ow.receive_transcription("")
    ow.receive_ocr("")
    ow.receive_image(b"")
    assert sent_calls == []

    # Transcription appends to existing input text
    ow._input.setText("Context:")
    ow.receive_transcription("what is GIL?")
    assert sent_calls[-1][0] == "Context: what is GIL?"
    assert ow._send_btn.isEnabled() is False

    # Error replaces initial placeholder bubble when _current_text == ""
    ow._on_error("connection dropped")
    assert ow._send_btn.isEnabled() is True
    assert ow._current_bubble is None
    assert "⚠ connection dropped" in ow._msg_lo.itemAt(ow._msg_lo.count() - 2).widget()._raw_text

    # OCR handles None prompt gracefully without TypeError
    ow.receive_ocr("def foo(): pass")
    assert sent_calls[-1][0] == "def foo(): pass\n---"

    # VLM uses custom typed prompt if non-empty, else config default
    buf = io.BytesIO()
    Image.new("RGB", (8, 8), (50, 50, 50)).save(buf, format="PNG")
    ow._input.setText("Explain this diagram")
    ow.receive_image(buf.getvalue())
    assert sent_calls[-1][0] == "Explain this diagram"
    assert sent_calls[-1][2] == "llama3.2-vision"
    assert len(sent_calls[-1][1]) == 1

    # cancel_active_stream resets UI state
    ow.cancel_active_stream()
    assert ow._send_btn.isEnabled() is True
    assert ow._current_bubble is None

    # Invalid preset ignored; valid preset updates config and clears history
    prev_preset = cfg.get("active_preset")
    ow._on_preset_change("DoesNotExist")
    assert cfg.get("active_preset") == prev_preset

    ow._on_preset_change("Coding")
    assert cfg.get("active_preset") == "Coding"
    assert cfg.get("ollama_temperature") == 0.2

    # _on_models_fetched validation: empty falls back to default, populated selects matching/first
    ow._on_models_fetched([])
    assert ow._model_combo.count() == 1
    assert ow._model_combo.currentText() == cfg.get("ollama_model")

    ow._on_models_fetched(["codellama", "mistral"])
    assert ow._model_combo.currentText() == "codellama"

    # Model descriptions support exact and base-tag lookup
    assert ow._describe_model("llama3.2-vision") == "Multimodal vision + chat"
    assert ow._describe_model("deepseek-coder:6.7b") == "Optimized for code generation"
    assert ow._describe_model("unknown-custom:latest") == ""

    # max_chat_messages trims oldest UI bubbles while preserving active/latest bubbles
    ow._clear()
    cfg.set("max_chat_messages", 4)
    for i in range(6):
        ow._add_bubble(f"msg-{i}", is_user=(i % 2 == 0))
    bubbles = [
        ow._msg_lo.itemAt(i).widget()
        for i in range(ow._msg_lo.count())
        if isinstance(ow._msg_lo.itemAt(i).widget(), _Bubble)
    ]
    assert [b._raw_text for b in bubbles] == ["msg-2", "msg-3", "msg-4", "msg-5"]


def test_model_fetcher_validates_endpoints_auth_and_filtering(monkeypatch):
    calls = []

    class FakeHttp:
        def __init__(self, status_code=200, payload=None, exc=None):
            self._status = status_code
            self._payload = payload or {}
            self._exc = exc

        def __enter__(self):
            return self

        def __exit__(self, *args):
            return False

        def get(self, url, headers=None):
            calls.append((url, headers))
            if self._exc:
                raise self._exc
            return SimpleNamespace(status_code=self._status, json=lambda: self._payload)

    # Ollama filters out empty names
    monkeypatch.setattr(
        ow_widget_mod.httpx,
        "Client",
        lambda **_kw: FakeHttp(200, {"models": [{"name": "llama3"}, {"name": ""}, {}]}),
    )
    fetcher_ol = _ModelFetcher("http://localhost:11434/", engine_type="ollama")
    out: list[list[str]] = []
    fetcher_ol.models_fetched.connect(out.append)
    fetcher_ol.run()
    assert calls[-1][0] == "http://localhost:11434/api/tags"
    assert out[-1] == ["llama3"]

    # OpenAI-compat normalizes /v1, sends Bearer key, filters empty IDs
    monkeypatch.setattr(
        ow_widget_mod.httpx,
        "Client",
        lambda **_kw: FakeHttp(200, {"data": [{"id": "gpt-4o"}, {"id": ""}]}),
    )
    fetcher_oa = _ModelFetcher("http://localhost:1234/v1/", engine_type="openai_compat", api_key="tok")
    fetcher_oa.models_fetched.connect(out.append)
    fetcher_oa.run()
    assert calls[-1] == ("http://localhost:1234/v1/models", {"Authorization": "Bearer tok"})
    assert out[-1] == ["gpt-4o"]

    # Non-200 status emits empty list
    monkeypatch.setattr(
        ow_widget_mod.httpx,
        "Client",
        lambda **_kw: FakeHttp(500, {}),
    )
    fetcher_oa.run()
    assert out[-1] == []
