"""Unit tests for OverlayWindow interaction states, opacity, panic, and startup preflight."""

import os

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PyQt6.QtCore import QPoint, QPointF, Qt
from PyQt6.QtGui import QWheelEvent

import stealthapp.app as app_mod
from stealthapp.core.config import Config
from stealthapp.core.overlay_window import OverlayWindow


def test_overlay_interactive_lock_opacity_banner_and_panic(qapp, tmp_path, monkeypatch):
    cfg = Config(str(tmp_path / "cfg.json"))
    cfg.set_many({
        "audio_device_index": 0,
        "audio_loopback_device_index": None,
        "ollama_enabled": False,
    })

    win = OverlayWindow(cfg)
    try:
        # 1. Interactive lock transitions
        assert win._interaction_mode == "passthrough"
        win._toggle_interactive_lock()
        assert win._interactive_locked is True
        assert win._interaction_mode == "locked"
        assert "Locked" in win._hint.text()

        win._update_interaction_state(True)
        assert win._interaction_mode == "locked"

        win._toggle_interactive_lock()
        assert win._interactive_locked is False
        assert win._interaction_mode == "alt"
        win._update_interaction_state(False)
        assert win._interaction_mode == "passthrough"

        # 2. Ctrl+Wheel opacity clamping [0.30, 1.0]
        win._pending_opacity = 0.95
        ev_up = QWheelEvent(
            QPointF(10, 10),
            QPointF(10, 10),
            QPoint(0, 0),
            QPoint(0, 120),
            Qt.MouseButton.NoButton,
            Qt.KeyboardModifier.ControlModifier,
            Qt.ScrollPhase.NoScrollPhase,
            False,
        )
        win.wheelEvent(ev_up)
        assert win._pending_opacity == 1.0
        win.wheelEvent(ev_up)
        assert win._pending_opacity == 1.0

        win._pending_opacity = 0.32
        ev_down = QWheelEvent(
            QPointF(10, 10),
            QPointF(10, 10),
            QPoint(0, 0),
            QPoint(0, -120),
            Qt.MouseButton.NoButton,
            Qt.KeyboardModifier.ControlModifier,
            Qt.ScrollPhase.NoScrollPhase,
            False,
        )
        win.wheelEvent(ev_down)
        assert win._pending_opacity == 0.30

        # 3. Preflight banner
        win.show_banner("Tesseract missing")
        assert not win._banner.isHidden()
        assert "Tesseract missing" in win._banner_lbl.text()

        # 4. Panic clear
        win.show()
        win.ollama_widget._add_bubble("secret question", is_user=True)
        win._panic_clear()
        assert not win.isVisible()
        assert win.ollama_widget._client._history == []
    finally:
        win.audio_widget.close()
        win.close()


def test_preflight_checks_detect_missing_tesseract_and_unreachable_ollama(tmp_path, monkeypatch):
    cfg = Config(str(tmp_path / "cfg.json"))
    cfg.set_many({
        "ai_engine": "ollama",
        "ollama_enabled": True,
        "ollama_base_url": "http://127.0.0.1:59999",
    })
    monkeypatch.setattr(app_mod.shutil, "which", lambda cmd: None)
    issues = app_mod.check_preflight_issues(cfg)
    assert any("Tesseract" in i for i in issues)
    assert any("Ollama" in i for i in issues)
