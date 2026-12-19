"""
OverlayWindow — Transparent, always-on-top, capture-excluded overlay.

ALT key strategy (Windows)
──────────────────────────
Rather than toggling Qt's WindowTransparentForInput flag (which requires
re-showing the window and causes flicker), we use the Windows layered-window
approach:

  • The window is always visible and never re-shown after startup.
  • Pass-through mode  → WS_EX_LAYERED | WS_EX_TRANSPARENT
    (mouse events fall through to whatever is underneath)
  • Interactive mode   → WS_EX_LAYERED only  (remove TRANSPARENT)
    (normal Qt mouse delivery resumes)

SetWindowLongPtr on the extended style is the only Win32 call needed —
no Qt flag toggling, zero flicker.
"""

from __future__ import annotations

import ctypes
import ctypes.wintypes
import os
import platform
import sys
import threading

from PyQt6.QtCore import Qt, QPoint, QTimer, pyqtSignal, pyqtSlot
from PyQt6.QtGui import QKeySequence, QShortcut
from PyQt6.QtWidgets import (
    QApplication, QHBoxLayout, QLabel, QMainWindow, QPushButton,
    QSizeGrip, QVBoxLayout, QWidget,
)

from stealthapp.core import capture_exclusion
from stealthapp.core.config import Config
from stealthapp.widgets.audio_widget import AudioWidget
from stealthapp.widgets.vision_widget import VisionWidget
from stealthapp.widgets.header_bar import HeaderBar
from stealthapp.widgets.ollama_widget import OllamaWidget
from stealthapp.widgets.snip_overlay import SnipOverlay
from stealthapp.core.logger import get_logger

logger = get_logger(__name__)

# ── Windows constants ─────────────────────────────────────────────────────────

_GWL_EXSTYLE       = -20
_WS_EX_LAYERED     = 0x00080000
_WS_EX_TRANSPARENT = 0x00000020

_VK_MENU     = 0x12          # ALT key virtual-key code
_VK_SPACE    = 0x20
_VK_H        = 0x48
_VK_I        = 0x49
_VK_M        = 0x4D
_VK_S        = 0x53
_VK_X        = 0x58
_MOD_ALT     = 0x0001
_MOD_CONTROL = 0x0002
_MOD_SHIFT   = 0x0004
_WM_HOTKEY   = 0x0312
_WM_QUIT     = 0x0012

_HOTKEY_TOGGLE_HIDE      = 1
_HOTKEY_INTERACTIVE_LOCK = 2
_HOTKEY_SNIP             = 3
_HOTKEY_PTT              = 4
_HOTKEY_PANIC            = 5


# ── Win32 helpers ─────────────────────────────────────────────────────────────

def _is_windows() -> bool:
    return platform.system() == "Windows"


def _is_macos() -> bool:
    return sys.platform == "darwin"


def _win_set_passthrough(hwnd: int, enabled: bool) -> None:
    """Toggle WS_EX_TRANSPARENT on the overlay window (zero-flicker)."""
    if not _is_windows():
        return
    try:
        user32 = ctypes.windll.user32
        style = user32.GetWindowLongPtrW(hwnd, _GWL_EXSTYLE)
        if enabled:
            style |= _WS_EX_LAYERED | _WS_EX_TRANSPARENT
        else:
            style = (style | _WS_EX_LAYERED) & ~_WS_EX_TRANSPARENT
        user32.SetWindowLongPtrW(hwnd, _GWL_EXSTYLE, style)
    except Exception as exc:
        logger.error(f"SetWindowLongPtr error: {exc}")


class _WinMSG(ctypes.Structure):
    """Minimal MSG struct for the hotkey message loop."""
    _fields_ = [
        ("hwnd",    ctypes.c_void_p),
        ("message", ctypes.c_uint),
        ("wParam",  ctypes.c_void_p),
        ("lParam",  ctypes.c_void_p),
        ("time",    ctypes.c_uint),
        ("pt_x",    ctypes.c_long),
        ("pt_y",    ctypes.c_long),
    ]


# ── Main window ───────────────────────────────────────────────────────────────

class OverlayWindow(QMainWindow):
    _hotkey_triggered = pyqtSignal(int)
    _macos_option_changed = pyqtSignal(bool)

    def __init__(self, config: Config) -> None:
        super().__init__()
        self.config = config
        self._hwnd: int | None = None
        self._drag_pos: QPoint | None = None
        self._alt_held = False
        self._interactive_locked = False
        self._interaction_mode = "passthrough"
        self._hotkey_thread_id: int | None = None
        self._registered_hotkeys: set[int] = set()
        self._macos_monitors: list = []
        self._ready_for_geometry_save = False

        self._hotkey_triggered.connect(self._on_hotkey_triggered)
        self._macos_option_changed.connect(self._update_interaction_state)

        self._opacity_save_timer = QTimer(self)
        self._opacity_save_timer.setSingleShot(True)
        self._opacity_save_timer.setInterval(500)
        self._opacity_save_timer.timeout.connect(self._save_opacity)
        self._pending_opacity: float = float(self.config.get("opacity", 0.93))

        self._resize_save_timer = QTimer(self)
        self._resize_save_timer.setSingleShot(True)
        self._resize_save_timer.setInterval(500)
        self._resize_save_timer.timeout.connect(self._save_size)

        logger.info("__init__ start")
        self._init_window()
        logger.info("init_window done")
        self._build_ui()
        logger.info("build_ui done")
        self._setup_shortcuts()
        logger.info("setup_shortcuts done")
        self._start_services()
        logger.info("start_services done")

        # Deferred post-show setup (capture exclusion, pass-through, hotkey).
        QTimer.singleShot(250, self._post_show_setup)

    # ── Window flags & geometry ───────────────────────────────────────────────

    def _init_window(self) -> None:
        self.setWindowTitle("StealthAssistant")
        self.setWindowFlags(
            Qt.WindowType.FramelessWindowHint
            | Qt.WindowType.WindowStaysOnTopHint
            | Qt.WindowType.Tool           # hides from taskbar
        )
        self.setAttribute(Qt.WidgetAttribute.WA_TranslucentBackground)
        self.setFocusPolicy(Qt.FocusPolicy.StrongFocus)
        self.setMinimumSize(320, 380)
        self.setGeometry(
            self.config.get("overlay_x"),
            self.config.get("overlay_y"),
            self.config.get("overlay_width"),
            self.config.get("overlay_height"),
        )
        self.setWindowOpacity(self._pending_opacity)

    # ── Post-show initialisation (Win32 side) ─────────────────────────────────

    def _post_show_setup(self) -> None:
        logger.info("post_show_setup start")
        self._hwnd = int(self.winId())
        self._ready_for_geometry_save = True
        capture_exclusion.apply(self._hwnd)
        self._set_passthrough(True)   # start in pass-through

        if _is_macos():
            self._setup_macos_option_monitor()
            logger.info("post_show_setup done (macOS)")
            return

        if not _is_windows():
            return

        # Poll ALT state so we can toggle interactive mode.
        self._alt_timer = QTimer(self)
        self._alt_timer.setInterval(50)
        self._alt_timer.timeout.connect(self._poll_alt_state)
        self._alt_timer.start()

        # Global hotkeys registered & pumped inside a dedicated message-loop thread.
        try:
            threading.Thread(
                target=self._hotkey_message_loop,
                daemon=True,
                name="hotkey-loop",
            ).start()
        except Exception as exc:
            logger.error(f"hotkey setup error: {exc}")
        logger.info("post_show_setup done")

    # ── UI layout ─────────────────────────────────────────────────────────────

    def _build_ui(self) -> None:
        root = QWidget()
        root.setObjectName("root")
        root.setStyleSheet("""
            #root {
                background: rgba(8, 10, 16, 0.90);
                border-radius: 14px;
                border: 1px solid rgba(255, 255, 255, 0.06);
            }
        """)
        self.setCentralWidget(root)

        layout = QVBoxLayout(root)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(0)

        self.header = HeaderBar(self.config)
        self.header.close_clicked.connect(self._quit)
        self.header.minimize_clicked.connect(self._toggle_visibility)
        layout.addWidget(self.header)

        # Non-blocking preflight dependency warning banner (hidden unless needed)
        self._banner = QWidget()
        self._banner.setStyleSheet(
            "background: rgba(255, 175, 45, 0.16); "
            "border-bottom: 1px solid rgba(255, 175, 45, 0.35);"
        )
        banner_lo = QHBoxLayout(self._banner)
        banner_lo.setContentsMargins(10, 4, 8, 4)
        banner_lo.setSpacing(6)
        self._banner_lbl = QLabel("")
        self._banner_lbl.setWordWrap(True)
        self._banner_lbl.setStyleSheet(
            "color: rgba(255, 220, 130, 0.95); font-size: 9px; "
            "font-family: 'Consolas', monospace; background: transparent;"
        )
        banner_lo.addWidget(self._banner_lbl, 1)
        banner_close = QPushButton("✕")
        banner_close.setFixedSize(16, 16)
        banner_close.setStyleSheet(
            "QPushButton{background:transparent;color:rgba(255,220,130,0.8);border:none;font-size:10px;}"
            "QPushButton:hover{color:white;}"
        )
        banner_close.clicked.connect(self._banner.hide)
        banner_lo.addWidget(banner_close)
        self._banner.hide()
        layout.addWidget(self._banner)

        layout.addWidget(_Divider())

        self.audio_widget = AudioWidget(self.config)
        layout.addWidget(self.audio_widget)

        layout.addWidget(_Divider())

        self.vision_widget = VisionWidget(self.config)
        layout.addWidget(self.vision_widget)

        layout.addWidget(_Divider())

        self.ollama_widget = OllamaWidget(self.config)
        layout.addWidget(self.ollama_widget)

        self._snip_overlay = SnipOverlay()
        self._snip_overlay.region_captured.connect(self.vision_widget.process_captured_bytes)
        self.vision_widget.snip_requested.connect(self._launch_snip)

        try:
            self.audio_widget.text_transcribed.connect(self.ollama_widget.receive_transcription)
            self.vision_widget.text_extracted.connect(self.ollama_widget.receive_ocr)
            self.vision_widget.image_captured.connect(self.ollama_widget.receive_image)
            logger.info("[OverlayWindow] Successfully connected widgets to OllamaWidget")
        except Exception as e:
            logger.error(f"[OverlayWindow] Failed to connect widgets to OllamaWidget: {e}")

        bottom_row = QHBoxLayout()
        bottom_row.setContentsMargins(6, 0, 4, 2)
        bottom_row.setSpacing(4)

        self._hint = QLabel(_hint_text("passthrough"))
        self._hint.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self._hint.setStyleSheet(_hint_css("passthrough"))
        bottom_row.addWidget(self._hint, 1)

        self._size_grip = QSizeGrip(self)
        self._size_grip.setFixedSize(16, 16)
        self._size_grip.setStyleSheet("background: transparent;")
        bottom_row.addWidget(
            self._size_grip,
            0,
            Qt.AlignmentFlag.AlignBottom | Qt.AlignmentFlag.AlignRight,
        )
        layout.addLayout(bottom_row)

    # ── Keyboard shortcuts ────────────────────────────────────────────────────

    def _setup_shortcuts(self) -> None:
        if not _is_windows():
            for seq, cb in [
                ("Ctrl+H", self._toggle_visibility),
                ("Ctrl+Shift+I", self._toggle_interactive_lock),
                ("Ctrl+Shift+S", self._launch_snip),
                ("Ctrl+Space", self.audio_widget.toggle_recording),
                ("Alt+M", self.audio_widget.toggle_recording),
                ("Ctrl+Shift+X", self._panic_clear),
            ]:
                sc = QShortcut(QKeySequence(seq), self)
                sc.setContext(Qt.ShortcutContext.ApplicationShortcut)
                sc.activated.connect(cb)

    def _toggle_visibility(self) -> None:
        self.setVisible(not self.isVisible())

    def _toggle_interactive_lock(self) -> None:
        self._interactive_locked = not self._interactive_locked
        logger.info(f"Interactive lock toggled: {self._interactive_locked}")
        self._update_interaction_state(self._alt_held)

    def _launch_snip(self) -> None:
        logger.info("Launching SnipOverlay")
        self._snip_overlay.start_snip()

    def _panic_clear(self) -> None:
        """Immediately hide overlay, cancel active streams, stop mic, and clear chat."""
        logger.info("Panic clear triggered (Ctrl+Shift+X)")
        self.hide()
        if hasattr(self, "_snip_overlay"):
            self._snip_overlay.hide()
        self.ollama_widget.cancel_active_stream()
        self.audio_widget.stop_recording()
        self.ollama_widget.clear_history()

    # ── Background services ───────────────────────────────────────────────────

    def _start_services(self) -> None:
        pass

    @pyqtSlot(str)
    def show_banner(self, message: str) -> None:
        """Show a non-blocking dependency warning banner in the overlay."""
        if not message:
            self._banner.hide()
            return
        self._banner_lbl.setText(f"⚠ {message}")
        self._banner.show()

    # ── ALT & Interactive Lock state ──────────────────────────────────────────

    def _set_passthrough(self, enabled: bool) -> None:
        if not self._hwnd:
            return
        if _is_windows():
            _win_set_passthrough(self._hwnd, enabled)
        elif _is_macos():
            ns_win = capture_exclusion.get_macos_nswindow(self._hwnd)
            if ns_win is not None:
                try:
                    ns_win.setIgnoresMouseEvents_(bool(enabled))
                except Exception as exc:
                    logger.error(f"macOS setIgnoresMouseEvents_ failed: {exc}")

    def _setup_macos_option_monitor(self) -> None:
        """Attach global & local NSEvent monitors for Option key on macOS."""
        if not _is_macos():
            return
        try:
            from AppKit import NSEvent  # type: ignore

            NSEventMaskFlagsChanged = 1 << 12
            NSEventModifierFlagOption = 1 << 19

            def _handle_flags(event):
                try:
                    option_down = bool(event.modifierFlags() & NSEventModifierFlagOption)
                    self._macos_option_changed.emit(option_down)
                except Exception:
                    pass
                return event

            def _handle_global_flags(event):
                _handle_flags(event)

            global_mon = NSEvent.addGlobalMonitorForEventsMatchingMask_handler_(
                NSEventMaskFlagsChanged, _handle_global_flags
            )
            local_mon = NSEvent.addLocalMonitorForEventsMatchingMask_handler_(
                NSEventMaskFlagsChanged, _handle_flags
            )
            for mon in (global_mon, local_mon):
                if mon is not None:
                    self._macos_monitors.append(mon)
            logger.info("macOS Option-key NSEvent monitors attached")
        except ImportError:
            logger.warning("macOS: pyobjc-framework-Cocoa not installed; Option monitor unavailable")
        except Exception as exc:
            logger.error(f"macOS NSEvent monitor setup failed: {exc}")

    def _update_interaction_state(self, alt_pressed: bool) -> None:
        self._alt_held = alt_pressed
        new_mode = (
            "locked"
            if self._interactive_locked
            else ("alt" if alt_pressed else "passthrough")
        )
        if new_mode == self._interaction_mode:
            return

        prev_mode = self._interaction_mode
        self._interaction_mode = new_mode
        is_interactive = new_mode != "passthrough"
        self._set_passthrough(not is_interactive)

        if is_interactive and prev_mode == "passthrough":
            self.activateWindow()
            self.setFocus()

        self._hint.setText(_hint_text(new_mode))
        self._hint.setStyleSheet(_hint_css(new_mode))

    # Qt key events (used when the overlay already has focus)
    def keyPressEvent(self, event) -> None:
        if event.key() == Qt.Key.Key_Alt and not self._alt_held:
            self._update_interaction_state(True)
        super().keyPressEvent(event)

    def keyReleaseEvent(self, event) -> None:
        if event.key() == Qt.Key.Key_Alt and self._alt_held:
            self._update_interaction_state(False)
        super().keyReleaseEvent(event)

    def _poll_alt_state(self) -> None:
        """Poll the system ALT key state (Windows) to synthesise press/release.

        Necessary because a fullscreen applications typically owns keyboard focus while
        the overlay is in pass-through mode, so Qt never delivers key events.
        """
        try:
            is_down = bool(ctypes.windll.user32.GetAsyncKeyState(_VK_MENU) & 0x8000)
            self._update_interaction_state(is_down)
        except Exception:
            pass   # polling must never crash the UI thread

    # ── Global hotkeys (background thread) ────────────────────────────────────

    def _hotkey_specs(self) -> list[tuple[int, int, int, object, str]]:
        """Return (id, modifiers, vk, callback, label) specs for global Win32 hotkeys."""
        return [
            (_HOTKEY_TOGGLE_HIDE, _MOD_CONTROL, _VK_H, self._toggle_visibility, "Ctrl+H"),
            (
                _HOTKEY_INTERACTIVE_LOCK,
                _MOD_CONTROL | _MOD_SHIFT,
                _VK_I,
                self._toggle_interactive_lock,
                "Ctrl+Shift+I",
            ),
            (
                _HOTKEY_SNIP,
                _MOD_CONTROL | _MOD_SHIFT,
                _VK_S,
                self._launch_snip,
                "Ctrl+Shift+S",
            ),
            (
                _HOTKEY_PTT,
                _MOD_CONTROL,
                _VK_SPACE,
                self.audio_widget.toggle_recording,
                "Ctrl+Space",
            ),
            (
                _HOTKEY_PANIC,
                _MOD_CONTROL | _MOD_SHIFT,
                _VK_X,
                self._panic_clear,
                "Ctrl+Shift+X",
            ),
        ]

    @pyqtSlot(int)
    def _on_hotkey_triggered(self, hotkey_id: int) -> None:
        dispatch = {
            _HOTKEY_TOGGLE_HIDE: self._toggle_visibility,
            _HOTKEY_INTERACTIVE_LOCK: self._toggle_interactive_lock,
            _HOTKEY_SNIP: self._launch_snip,
            _HOTKEY_PTT: self.audio_widget.toggle_recording,
            _HOTKEY_PANIC: self._panic_clear,
        }
        cb = dispatch.get(hotkey_id)
        if cb is not None:
            cb()

    def _hotkey_message_loop(self) -> None:
        """Register global hotkeys on this thread and pump WM_HOTKEY."""
        user32 = ctypes.windll.user32
        kernel32 = ctypes.windll.kernel32
        self._hotkey_thread_id = kernel32.GetCurrentThreadId()

        for hid, mods, vk, _cb, label in self._hotkey_specs():
            if user32.RegisterHotKey(None, hid, mods, vk):
                self._registered_hotkeys.add(hid)
                logger.info(f"Registered global hotkey {label} (id={hid})")
            elif hid == _HOTKEY_PTT and user32.RegisterHotKey(None, hid, _MOD_ALT, _VK_M):
                self._registered_hotkeys.add(hid)
                logger.info(f"Ctrl+Space busy; registered fallback hotkey Alt+M (id={hid})")
            else:
                logger.warning(f"RegisterHotKey failed — {label} unavailable")

        if not self._registered_hotkeys:
            return

        msg = _WinMSG()
        try:
            while True:
                ret = user32.GetMessageW(ctypes.byref(msg), 0, 0, 0)
                if ret == 0 or ret == -1:
                    break
                if msg.message == _WM_HOTKEY:
                    hid = int(msg.wParam)
                    if hid in self._registered_hotkeys:
                        self._hotkey_triggered.emit(hid)
                user32.TranslateMessage(ctypes.byref(msg))
                user32.DispatchMessageW(ctypes.byref(msg))
        except Exception as exc:
            logger.error(f"hotkey message loop error: {exc}")
        finally:
            for hid in list(self._registered_hotkeys):
                try:
                    user32.UnregisterHotKey(None, hid)
                except Exception:
                    pass
            self._registered_hotkeys.clear()

    def _unregister_hotkey(self) -> None:
        if _is_windows() and self._hotkey_thread_id:
            try:
                ctypes.windll.user32.PostThreadMessageW(
                    self._hotkey_thread_id, _WM_QUIT, 0, 0
                )
            except Exception:
                pass
        if _is_macos() and self._macos_monitors:
            try:
                from AppKit import NSEvent  # type: ignore

                for mon in self._macos_monitors:
                    NSEvent.removeMonitor_(mon)
                self._macos_monitors.clear()
            except Exception:
                pass

    # ── On-the-fly Opacity & Resize ───────────────────────────────────────────

    def wheelEvent(self, event) -> None:
        mods = event.modifiers() | QApplication.keyboardModifiers()
        if mods & Qt.KeyboardModifier.ControlModifier:
            delta = event.angleDelta().y() or event.pixelDelta().y()
            if delta != 0:
                step = 0.05 if delta > 0 else -0.05
                self._pending_opacity = round(
                    max(0.30, min(1.0, self._pending_opacity + step)), 2
                )
                self.setWindowOpacity(self._pending_opacity)
                self._opacity_save_timer.start()
                event.accept()
                return
        super().wheelEvent(event)

    def _save_opacity(self) -> None:
        self.config.set("opacity", self._pending_opacity)

    def resizeEvent(self, event) -> None:
        super().resizeEvent(event)
        if self._ready_for_geometry_save and self.isVisible():
            self._resize_save_timer.start()

    def _save_size(self) -> None:
        self.config.set_many({
            "overlay_width": self.width(),
            "overlay_height": self.height(),
        })

    # ── Ctrl+drag to reposition ───────────────────────────────────────────────

    def mousePressEvent(self, event) -> None:
        mods = event.modifiers() | QApplication.keyboardModifiers()
        if (
            event.button() == Qt.MouseButton.LeftButton
            and mods & Qt.KeyboardModifier.ControlModifier
        ):
            self._drag_pos = (
                event.globalPosition().toPoint() - self.frameGeometry().topLeft()
            )
        super().mousePressEvent(event)

    def mouseMoveEvent(self, event) -> None:
        mods = event.modifiers() | QApplication.keyboardModifiers()
        if (
            self._drag_pos is not None
            and event.buttons() & Qt.MouseButton.LeftButton
            and mods & Qt.KeyboardModifier.ControlModifier
        ):
            self.move(event.globalPosition().toPoint() - self._drag_pos)
        super().mouseMoveEvent(event)

    def mouseReleaseEvent(self, event) -> None:
        if self._drag_pos is not None:
            self._drag_pos = None
            pos = self.pos()
            self.config.set_many({"overlay_x": pos.x(), "overlay_y": pos.y()})
        super().mouseReleaseEvent(event)

    # ── Shutdown ──────────────────────────────────────────────────────────────

    def _quit(self) -> None:
        """Cleanly shut down: unregister hotkey, then terminate the process."""
        self._unregister_hotkey()
        QApplication.instance().quit()   # graceful Qt teardown
        os._exit(0)                      # hard-kill the Python process

    def closeEvent(self, event) -> None:
        self._unregister_hotkey()
        super().closeEvent(event)


# ── Small helpers ─────────────────────────────────────────────────────────────

class _Divider(QWidget):
    def __init__(self) -> None:
        super().__init__()
        self.setFixedHeight(1)
        self.setStyleSheet("background: rgba(255, 255, 255, 0.07);")


def _hint_text(mode: str) -> str:
    if mode == "alt":
        return "🟢  Interactive — release ALT to return input to desktop"
    if mode == "locked":
        return "🔵  Interactive Locked   ·   Ctrl+Shift+I  unlock   ·   Ctrl+H  hide"
    return "Hold  ALT  to interact   ·   Ctrl+Shift+I  lock   ·   Ctrl+H  hide   ·   Ctrl+drag  move"


def _hint_css(mode: str) -> str:
    colors = {
        "passthrough": "rgba(255, 255, 255, 0.25)",
        "alt": "rgba(100, 255, 150, 0.85)",
        "locked": "rgba(100, 180, 255, 0.90)",
    }
    color = colors.get(mode, colors["passthrough"])
    return (
        f"color: {color};"
        "font-size: 10px;"
        "font-family: 'Consolas', monospace;"
        "padding: 7px;"
        "background: transparent;"
    )