"""Unit tests for OverlayWindow interaction states, opacity, panic, and startup preflight."""

import asyncio
import builtins
import os
from types import SimpleNamespace

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

import httpx
from PyQt6.QtCore import QPoint, QPointF, Qt
from PyQt6.QtGui import QMouseEvent, QWheelEvent

import stealthapp.app as app_mod
import stealthapp.core.overlay_window as ow_mod
from stealthapp.core.config import Config
from stealthapp.core.overlay_window import OverlayWindow


def _make_overlay(tmp_path, monkeypatch):
    """Create OverlayWindow with external network calls stubbed out for clean teardown."""
    monkeypatch.setattr(
        "stealthapp.widgets.audio_widget.AudioRecorder.list_devices",
        staticmethod(lambda: []),
    )
    monkeypatch.setattr(
        "stealthapp.widgets.audio_widget.AudioRecorder.list_loopback_devices",
        staticmethod(lambda: []),
    )
    monkeypatch.setattr(
        "stealthapp.widgets.ollama_widget._ModelFetcher.start",
        lambda self: None,
    )
    cfg = Config(str(tmp_path / "cfg.json"))
    cfg.set_many({
        "audio_device_index": 0,
        "audio_loopback_device_index": None,
        "ollama_enabled": False,
    })
    return OverlayWindow(cfg), cfg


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


def test_preflight_skips_disabled_ollama_and_validates_openai_urls_and_status(tmp_path, monkeypatch):
    cfg = Config(str(tmp_path / "cfg.json"))
    cfg.set_many({"ai_engine": "ollama", "ollama_enabled": False})
    assert asyncio.run(app_mod._check_ai_reachable(cfg)) is None

    recorded_calls = []

    class FakeAsyncClient:
        def __init__(self, status_code=200, exc=None):
            self._status_code = status_code
            self._exc = exc

        async def __aenter__(self):
            return self

        async def __aexit__(self, *args):
            return False

        async def get(self, url, headers=None):
            recorded_calls.append((url, headers))
            if self._exc is not None:
                raise self._exc
            return SimpleNamespace(status_code=self._status_code)

    # OpenAI URL already ending in /v1 should not duplicate /v1; empty key omits Authorization
    cfg.set_many({
        "ai_engine": "openai_compat",
        "openai_base_url": "http://localhost:1234/v1/",
        "openai_api_key": "   ",
    })
    monkeypatch.setattr(httpx, "AsyncClient", lambda **_kw: FakeAsyncClient(status_code=200))
    assert asyncio.run(app_mod._check_ai_reachable(cfg)) is None
    assert recorded_calls[-1] == ("http://localhost:1234/v1/models", {})

    # Non-v1 URL adds /v1/models and trimmed Bearer token; non-200 status returns HTTP warning
    cfg.set_many({
        "openai_base_url": "http://localhost:1234",
        "openai_api_key": " sk-secret ",
    })
    monkeypatch.setattr(httpx, "AsyncClient", lambda **_kw: FakeAsyncClient(status_code=401))
    err = asyncio.run(app_mod._check_ai_reachable(cfg))
    assert "HTTP 401" in err
    assert recorded_calls[-1] == (
        "http://localhost:1234/v1/models",
        {"Authorization": "Bearer sk-secret"},
    )

    # Healthy Tesseract + healthy AI -> empty issues list
    monkeypatch.setattr(app_mod.shutil, "which", lambda _cmd: "/usr/bin/tesseract")
    monkeypatch.setattr(httpx, "AsyncClient", lambda **_kw: FakeAsyncClient(status_code=200))
    assert app_mod.check_preflight_issues(cfg) == []


def test_check_ai_reachable_handles_missing_httpx(tmp_path, monkeypatch):
    cfg = Config(str(tmp_path / "cfg.json"))
    real_import = builtins.__import__

    def fake_import(name, *args, **kwargs):
        if name == "httpx":
            raise ImportError("no httpx")
        return real_import(name, *args, **kwargs)

    monkeypatch.setattr(builtins, "__import__", fake_import)
    assert asyncio.run(app_mod._check_ai_reachable(cfg)) == "httpx is not installed"


def test_preflight_runner_emits_only_when_issues_exist(qapp, tmp_path, monkeypatch):
    cfg = Config(str(tmp_path / "cfg.json"))
    warnings: list[str] = []

    monkeypatch.setattr(app_mod, "check_preflight_issues", lambda _c: ["A", "B"])
    runner = app_mod._PreflightRunner()
    runner.warning_ready.connect(warnings.append)

    orig_thread = app_mod.threading.Thread

    class SyncThread:
        def __init__(self, target=None, **_kw):
            self._target = target

        def start(self):
            self._target()

    monkeypatch.setattr(app_mod.threading, "Thread", SyncThread)
    runner.start(cfg)
    assert warnings == ["Preflight warning: A · B"]

    warnings.clear()
    monkeypatch.setattr(app_mod, "check_preflight_issues", lambda _c: [])
    runner.start(cfg)
    assert warnings == []
    monkeypatch.setattr(app_mod.threading, "Thread", orig_thread)


def test_overlay_passthrough_guards_and_win32_bitflags(monkeypatch):
    monkeypatch.setattr(ow_mod, "_is_windows", lambda: False)
    # Non-Windows is a no-op
    ow_mod._win_set_passthrough(123, True)

    styles = []

    class FakeUser32:
        def __init__(self, initial):
            self._style = initial

        def GetWindowLongPtrW(self, _hwnd, _idx):
            return self._style

        def SetWindowLongPtrW(self, _hwnd, _idx, style):
            self._style = style
            styles.append(style)

    monkeypatch.setattr(ow_mod, "_is_windows", lambda: True)
    fake_user32 = FakeUser32(initial=0)
    monkeypatch.setattr(ow_mod.ctypes, "windll", SimpleNamespace(user32=fake_user32), raising=False)

    ow_mod._win_set_passthrough(123, True)
    assert styles[-1] == (ow_mod._WS_EX_LAYERED | ow_mod._WS_EX_TRANSPARENT)

    ow_mod._win_set_passthrough(123, False)
    assert styles[-1] & ow_mod._WS_EX_LAYERED
    assert not (styles[-1] & ow_mod._WS_EX_TRANSPARENT)


def test_overlay_guards_wheel_resize_drag_banner_and_hotkeys(qapp, tmp_path, monkeypatch):
    from PyQt6.QtCore import QEvent

    win, cfg = _make_overlay(tmp_path, monkeypatch)
    try:
        # Null hwnd guard on _set_passthrough
        win._hwnd = None
        monkeypatch.setattr(ow_mod, "_is_windows", lambda: True)
        called = []
        monkeypatch.setattr(ow_mod, "_win_set_passthrough", lambda h, e: called.append((h, e)))
        win._set_passthrough(True)
        assert called == []

        # Empty banner hides banner
        win.show_banner("Problem")
        assert not win._banner.isHidden()
        win.show_banner("")
        assert win._banner.isHidden()

        # Wheel without Ctrl or with zero delta does not change opacity
        win._pending_opacity = 0.80
        ev_no_ctrl = QWheelEvent(
            QPointF(10, 10),
            QPointF(10, 10),
            QPoint(0, 0),
            QPoint(0, 120),
            Qt.MouseButton.NoButton,
            Qt.KeyboardModifier.NoModifier,
            Qt.ScrollPhase.NoScrollPhase,
            False,
        )
        win.wheelEvent(ev_no_ctrl)
        assert win._pending_opacity == 0.80

        ev_zero = QWheelEvent(
            QPointF(10, 10),
            QPointF(10, 10),
            QPoint(0, 0),
            QPoint(0, 0),
            Qt.MouseButton.NoButton,
            Qt.KeyboardModifier.ControlModifier,
            Qt.ScrollPhase.NoScrollPhase,
            False,
        )
        win.wheelEvent(ev_zero)
        assert win._pending_opacity == 0.80

        # resizeEvent before _ready_for_geometry_save does not schedule timer
        win.show()
        win._ready_for_geometry_save = False
        win._resize_save_timer.stop()
        win.resize(460, 770)
        assert not win._resize_save_timer.isActive()

        win._ready_for_geometry_save = True
        win.resize(480, 780)
        assert win._resize_save_timer.isActive()
        win._resize_save_timer.stop()
        win._save_size()
        assert cfg.get("overlay_width") == 480
        assert cfg.get("overlay_height") == 780

        # Drag requires ControlModifier + LeftButton
        press_plain = QMouseEvent(
            QEvent.Type.MouseButtonPress,
            QPointF(10, 10),
            QPointF(100, 100),
            Qt.MouseButton.LeftButton,
            Qt.MouseButton.LeftButton,
            Qt.KeyboardModifier.NoModifier,
        )
        win.mousePressEvent(press_plain)
        assert win._drag_pos is None

        press_ctrl = QMouseEvent(
            QEvent.Type.MouseButtonPress,
            QPointF(10, 10),
            QPointF(100, 100),
            Qt.MouseButton.LeftButton,
            Qt.MouseButton.LeftButton,
            Qt.KeyboardModifier.ControlModifier,
        )
        win.mousePressEvent(press_ctrl)
        assert win._drag_pos is not None

        move_ctrl = QMouseEvent(
            QEvent.Type.MouseMove,
            QPointF(20, 20),
            QPointF(150, 160),
            Qt.MouseButton.NoButton,
            Qt.MouseButton.LeftButton,
            Qt.KeyboardModifier.ControlModifier,
        )
        win.mouseMoveEvent(move_ctrl)

        release_ctrl = QMouseEvent(
            QEvent.Type.MouseButtonRelease,
            QPointF(20, 20),
            QPointF(150, 160),
            Qt.MouseButton.LeftButton,
            Qt.MouseButton.NoButton,
            Qt.KeyboardModifier.ControlModifier,
        )
        win.mouseReleaseEvent(release_ctrl)
        assert win._drag_pos is None
        assert cfg.get("overlay_x") == win.pos().x()
        assert cfg.get("overlay_y") == win.pos().y()

        # Unknown hotkey ID is safely ignored; known ID toggles lock
        assert win._interactive_locked is False
        win._on_hotkey_triggered(99999)
        assert win._interactive_locked is False
        win._on_hotkey_triggered(ow_mod._HOTKEY_INTERACTIVE_LOCK)
        assert win._interactive_locked is True

        # _hint_text / _hint_css fall back cleanly on unknown mode
        assert "Hold  ALT" in ow_mod._hint_text("unknown_mode")
        assert "rgba(255, 255, 255, 0.25)" in ow_mod._hint_css("unknown_mode")
    finally:
        win.audio_widget.close()
        win.close()


def test_overlay_hotkey_loop_falls_back_to_alt_m_and_cleans_up(qapp, tmp_path, monkeypatch):
    win, _ = _make_overlay(tmp_path, monkeypatch)
    try:
        reg_attempts = []
        unregistered = []

        class FakeUser32:
            def RegisterHotKey(self, _hwnd, hid, mods, vk):
                reg_attempts.append((hid, mods, vk))
                # Fail Ctrl+Space primary PTT hotkey so Alt+M fallback triggers
                if hid == ow_mod._HOTKEY_PTT and mods == ow_mod._MOD_CONTROL and vk == ow_mod._VK_SPACE:
                    return 0
                return 1

            def GetMessageW(self, _msg_ptr, _h, _min, _max):
                return 0  # Immediately exit loop cleanly

            def UnregisterHotKey(self, _hwnd, hid):
                unregistered.append(hid)
                return 1

        fake_kernel32 = SimpleNamespace(GetCurrentThreadId=lambda: 7777)
        monkeypatch.setattr(
            ow_mod.ctypes,
            "windll",
            SimpleNamespace(user32=FakeUser32(), kernel32=fake_kernel32),
            raising=False,
        )

        win._hotkey_message_loop()

        assert (ow_mod._HOTKEY_PTT, ow_mod._MOD_ALT, ow_mod._VK_M) in reg_attempts
        assert len(unregistered) == 5
        assert win._registered_hotkeys == set()
    finally:
        win.audio_widget.close()
        win.close()
