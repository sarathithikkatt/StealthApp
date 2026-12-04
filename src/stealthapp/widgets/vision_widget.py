"""
VisionWidget — silent background screen & window capture UI.
Supports Chrome, Teams, Full Screen, and Region Snip via Win32 PrintWindow
(with ImageGrab/grabWindow fallback) and routes captures to OCR or VLM.
"""

from __future__ import annotations

import ctypes
import ctypes.wintypes
import io
import os
import platform
from pathlib import Path

from PyQt6.QtCore import QBuffer, QIODevice, pyqtSignal
from PyQt6.QtGui import QPixmap
from PyQt6.QtWidgets import QApplication, QHBoxLayout, QLabel, QPushButton, QVBoxLayout, QWidget

from stealthapp.ai.factory import AIEngineFactory
from stealthapp.core.logger import get_logger

logger = get_logger(__name__)

_PW_RENDERFULLCONTENT = 0x00000002
_BI_RGB = 0
_DIB_RGB_COLORS = 0


class _BITMAPINFOHEADER(ctypes.Structure):
    _fields_ = [
        ("biSize", ctypes.wintypes.DWORD),
        ("biWidth", ctypes.wintypes.LONG),
        ("biHeight", ctypes.wintypes.LONG),
        ("biPlanes", ctypes.wintypes.WORD),
        ("biBitCount", ctypes.wintypes.WORD),
        ("biCompression", ctypes.wintypes.DWORD),
        ("biSizeImage", ctypes.wintypes.DWORD),
        ("biXPelsPerMeter", ctypes.wintypes.LONG),
        ("biYPelsPerMeter", ctypes.wintypes.LONG),
        ("biClrUsed", ctypes.wintypes.DWORD),
        ("biClrImportant", ctypes.wintypes.DWORD),
    ]


class _BITMAPINFO(ctypes.Structure):
    _fields_ = [
        ("bmiHeader", _BITMAPINFOHEADER),
        ("bmiColors", ctypes.wintypes.DWORD * 3),
    ]


def find_window_by_name(substrings: list[str]) -> int:
    """Find first visible top-level window whose title contains any substring."""
    if platform.system() != "Windows":
        return 0
    hwnds: list[int] = []

    def callback(hwnd, _):
        if ctypes.windll.user32.IsWindowVisible(hwnd):
            length = ctypes.windll.user32.GetWindowTextLengthW(hwnd)
            if length > 0:
                buf = ctypes.create_unicode_buffer(length + 1)
                ctypes.windll.user32.GetWindowTextW(hwnd, buf, length + 1)
                title = buf.value.lower()
                for sub in substrings:
                    if sub.lower() in title:
                        hwnds.append(hwnd)
                        break
        return True

    try:
        user32 = ctypes.windll.user32
        enum_proc = ctypes.WINFUNCTYPE(ctypes.c_bool, ctypes.wintypes.HWND, ctypes.wintypes.LPARAM)
        user32.EnumWindows(enum_proc(callback), 0)
    except Exception as e:
        logger.error(f"Failed to enumerate windows: {e}")

    return int(hwnds[0]) if hwnds else 0


def get_window_rect(hwnd: int) -> tuple[int, int, int, int] | None:
    """Get window coordinates (left, top, right, bottom)."""
    if platform.system() != "Windows":
        return None
    try:
        rect = ctypes.wintypes.RECT()
        if ctypes.windll.user32.GetWindowRect(ctypes.wintypes.HWND(hwnd), ctypes.byref(rect)):
            return (rect.left, rect.top, rect.right, rect.bottom)
    except Exception as e:
        logger.error(f"Failed to get window rect: {e}")
    return None


def _print_window_to_pil(hwnd: int):
    """Silently capture a window via Win32 PrintWindow(PW_RENDERFULLCONTENT).

    Returns a PIL.Image on success, or None if PrintWindow fails or triggers
    the blank-image guard (std_dev < 15).
    """
    if platform.system() != "Windows" or not hwnd:
        return None

    rect = get_window_rect(hwnd)
    if not rect:
        return None
    left, top, right, bottom = rect
    width = right - left
    height = bottom - top
    if width <= 0 or height <= 0:
        logger.warning(f"PrintWindow skipped: invalid rect size {width}x{height}")
        return None

    user32 = ctypes.windll.user32
    gdi32 = ctypes.windll.gdi32

    # Ensure 64-bit safe GDI handle argtypes/restypes
    user32.GetWindowDC.argtypes = [ctypes.wintypes.HWND]
    user32.GetWindowDC.restype = ctypes.wintypes.HDC
    user32.ReleaseDC.argtypes = [ctypes.wintypes.HWND, ctypes.wintypes.HDC]
    user32.ReleaseDC.restype = ctypes.c_int
    user32.PrintWindow.argtypes = [ctypes.wintypes.HWND, ctypes.wintypes.HDC, ctypes.wintypes.UINT]
    user32.PrintWindow.restype = ctypes.wintypes.BOOL

    gdi32.CreateCompatibleDC.argtypes = [ctypes.wintypes.HDC]
    gdi32.CreateCompatibleDC.restype = ctypes.wintypes.HDC
    gdi32.CreateCompatibleBitmap.argtypes = [ctypes.wintypes.HDC, ctypes.c_int, ctypes.c_int]
    gdi32.CreateCompatibleBitmap.restype = ctypes.wintypes.HBITMAP
    gdi32.SelectObject.argtypes = [ctypes.wintypes.HDC, ctypes.wintypes.HGDIOBJ]
    gdi32.SelectObject.restype = ctypes.wintypes.HGDIOBJ
    gdi32.DeleteObject.argtypes = [ctypes.wintypes.HGDIOBJ]
    gdi32.DeleteObject.restype = ctypes.wintypes.BOOL
    gdi32.DeleteDC.argtypes = [ctypes.wintypes.HDC]
    gdi32.DeleteDC.restype = ctypes.wintypes.BOOL
    gdi32.GetDIBits.argtypes = [
        ctypes.wintypes.HDC,
        ctypes.wintypes.HBITMAP,
        ctypes.wintypes.UINT,
        ctypes.wintypes.UINT,
        ctypes.c_void_p,
        ctypes.POINTER(_BITMAPINFO),
        ctypes.wintypes.UINT,
    ]
    gdi32.GetDIBits.restype = ctypes.c_int

    hwnd_dc = None
    mem_dc = None
    bmp = None
    old_bmp = None
    try:
        hwnd_dc = user32.GetWindowDC(hwnd)
        if not hwnd_dc:
            return None
        mem_dc = gdi32.CreateCompatibleDC(hwnd_dc)
        if not mem_dc:
            return None
        bmp = gdi32.CreateCompatibleBitmap(hwnd_dc, width, height)
        if not bmp:
            return None
        old_bmp = gdi32.SelectObject(mem_dc, bmp)

        ok = user32.PrintWindow(hwnd, mem_dc, _PW_RENDERFULLCONTENT)
        if not ok:
            logger.warning(f"PrintWindow returned False for hwnd={hwnd}")
            return None

        bmi = _BITMAPINFO()
        bmi.bmiHeader.biSize = ctypes.sizeof(_BITMAPINFOHEADER)
        bmi.bmiHeader.biWidth = width
        bmi.bmiHeader.biHeight = -height  # top-down DIB
        bmi.bmiHeader.biPlanes = 1
        bmi.bmiHeader.biBitCount = 32
        bmi.bmiHeader.biCompression = _BI_RGB

        buf = ctypes.create_string_buffer(width * height * 4)
        lines = gdi32.GetDIBits(mem_dc, bmp, 0, height, buf, ctypes.byref(bmi), _DIB_RGB_COLORS)
        if lines == 0:
            logger.warning(f"GetDIBits failed for hwnd={hwnd}")
            return None

        import numpy as np
        from PIL import Image

        pil_img = Image.frombuffer("RGB", (width, height), buf.raw, "raw", "BGRX", 0, 1).copy()
        std_dev = float(np.std(np.array(pil_img)))
        logger.info(f"PrintWindow captured {width}x{height} (std_dev={std_dev:.1f})")
        if std_dev < 15:
            logger.warning(f"PrintWindow triggered blank-image guard (std_dev={std_dev:.1f} < 15)")
            return None
        return pil_img
    except Exception as exc:
        logger.warning(f"PrintWindow failed: {exc}")
        return None
    finally:
        if mem_dc and old_bmp:
            gdi32.SelectObject(mem_dc, old_bmp)
        if bmp:
            gdi32.DeleteObject(bmp)
        if mem_dc:
            gdi32.DeleteDC(mem_dc)
        if hwnd_dc:
            user32.ReleaseDC(hwnd, hwnd_dc)


def _pil_to_png_bytes(pil_img) -> bytes:
    buf = io.BytesIO()
    pil_img.save(buf, format="PNG")
    return buf.getvalue()


def _pixmap_to_png_bytes(pixmap: QPixmap) -> bytes:
    buf = QBuffer()
    buf.open(QIODevice.OpenModeFlag.WriteOnly)
    if not pixmap.save(buf, "PNG"):
        return b""
    return buf.data().data()


class VisionWidget(QWidget):
    text_extracted = pyqtSignal(str)
    image_captured = pyqtSignal(bytes)
    snip_requested = pyqtSignal()

    def __init__(self, config):
        super().__init__()
        self.config = config
        self._scanner = AIEngineFactory.create_ocr_scanner(config)
        self._scanner.text_extracted.connect(self._on_ocr_success)
        self._scanner.error_occurred.connect(self._on_ocr_error)
        self._build()

    def _build(self):
        lo = QVBoxLayout(self)
        lo.setContentsMargins(10, 6, 10, 6)
        lo.setSpacing(4)
        self.setStyleSheet("background:transparent;")

        hdr = QHBoxLayout()
        title = QLabel("VISION")
        title.setStyleSheet(
            "color:rgba(255,255,255,0.35);font-size:9px;"
            "font-family:'Consolas',monospace;letter-spacing:2px;background:transparent;"
        )
        hdr.addWidget(title)
        hdr.addStretch()

        mode = (self.config.get("vision_mode", "ocr") or "ocr").lower()
        self._mode_btn = QPushButton(mode.upper())
        self._mode_btn.setFixedSize(36, 16)
        self._mode_btn.setToolTip("Toggle OCR (Tesseract) vs VLM (Vision LLM)")
        self._mode_btn.setStyleSheet(self._mode_btn_style(mode))
        self._mode_btn.clicked.connect(self._toggle_vision_mode)
        hdr.addWidget(self._mode_btn)

        self._status_dot = QLabel("●")
        self._status_dot.setStyleSheet("color:rgba(255,255,255,0.2);font-size:10px;background:transparent;")
        hdr.addWidget(self._status_dot)
        lo.addLayout(hdr)

        btn_layout = QHBoxLayout()
        btn_layout.setSpacing(4)

        self._btn_chrome = QPushButton("Chrome")
        self._btn_teams = QPushButton("Teams")
        self._btn_screen = QPushButton("Screen")
        self._btn_snip = QPushButton("Snip")

        for btn in (self._btn_chrome, self._btn_teams, self._btn_screen, self._btn_snip):
            btn.setFixedHeight(20)
            btn.setStyleSheet(self._btn_style())
            btn_layout.addWidget(btn)

        lo.addLayout(btn_layout)

        self._btn_chrome.clicked.connect(lambda: self._capture_target(["google chrome"]))
        self._btn_teams.clicked.connect(lambda: self._capture_target(["microsoft teams"]))
        self._btn_screen.clicked.connect(lambda: self._capture_target([]))
        self._btn_snip.clicked.connect(self.snip_requested.emit)

        self._info = QLabel("Ready")
        self._info.setStyleSheet(
            "color:rgba(255,255,255,0.25);font-size:10px;"
            "font-family:'Consolas',monospace;background:transparent;"
        )
        lo.addWidget(self._info)

    def _toggle_vision_mode(self):
        current = (self.config.get("vision_mode", "ocr") or "ocr").lower()
        new_mode = "vlm" if current == "ocr" else "ocr"
        self.config.set("vision_mode", new_mode)
        self._mode_btn.setText(new_mode.upper())
        self._mode_btn.setStyleSheet(self._mode_btn_style(new_mode))
        self._info.setText(f"Vision mode: {new_mode.upper()}")

    def _capture_target(self, target_names: list[str]):
        hwnd = 0
        if target_names:
            hwnd = find_window_by_name(target_names)
            if hwnd == 0:
                self._info.setText(f"Could not find '{target_names[0]}'")
                logger.warning(f"Window not found for: {target_names}")
                return
            logger.info(f"Found window hwnd={hwnd} for: {target_names}")

        self._info.setText("Capturing...")
        self._status_dot.setStyleSheet("color:rgba(255,200,50,0.9);font-size:10px;background:transparent;")

        png_bytes = b""
        pixmap: QPixmap | None = None

        # 1. Silent PrintWindow capture for target windows
        if hwnd != 0:
            pil_img = _print_window_to_pil(hwnd)
            if pil_img is not None:
                png_bytes = _pil_to_png_bytes(pil_img)

        # 2. Fallback to ImageGrab / PyQt grabWindow if PrintWindow failed/blank or full screen
        if not png_bytes:
            if hwnd != 0:
                try:
                    from PIL import ImageGrab

                    rect = get_window_rect(hwnd)
                    if rect:
                        left, top, right, bottom = rect
                        logger.info(
                            f"Fallback ImageGrab with rect: left={left}, top={top}, right={right}, bottom={bottom}"
                        )
                        pil_img = ImageGrab.grab(bbox=(left, top, right, bottom))
                        png_bytes = _pil_to_png_bytes(pil_img)
                except Exception as e:
                    logger.warning(f"PIL ImageGrab fallback failed: {e}")

            if not png_bytes:
                logger.info("Falling back to PyQt grabWindow")
                screen = QApplication.primaryScreen()
                if screen is not None:
                    if hwnd != 0:
                        pixmap = screen.grabWindow(hwnd)
                        if pixmap.isNull() or pixmap.width() <= 0 or pixmap.height() <= 0:
                            rect = get_window_rect(hwnd)
                            if rect:
                                left, top, right, bottom = rect
                                full_pixmap = screen.grabWindow(0)
                                pixmap = full_pixmap.copy(left, top, right - left, bottom - top)
                            else:
                                pixmap = screen.grabWindow(0)
                    else:
                        pixmap = screen.grabWindow(0)

                    if pixmap is not None and not pixmap.isNull():
                        png_bytes = _pixmap_to_png_bytes(pixmap)

        if not png_bytes:
            self._info.setText("Capture failed")
            self._status_dot.setStyleSheet("color:rgba(255,80,80,0.9);font-size:10px;background:transparent;")
            return

        self.process_captured_bytes(png_bytes, pixmap=pixmap)

    def process_captured_bytes(self, png_bytes: bytes, pixmap: QPixmap | None = None) -> None:
        """Process captured PNG bytes through privacy guard and OCR or VLM pipeline."""
        if not png_bytes:
            return

        # Privacy guard: only persist debug capture when explicitly enabled
        if self.config.get("debug", False):
            try:
                debug_path = Path(os.getcwd()) / "last_capture.png"
                with open(debug_path, "wb") as f:
                    f.write(png_bytes)
                logger.info(f"Saved debug capture to: {debug_path}")
            except Exception as e:
                logger.error(f"Failed to save debug image: {e}")

        vision_mode = (self.config.get("vision_mode", "ocr") or "ocr").lower()
        if vision_mode == "vlm":
            kb = len(png_bytes) / 1024
            vlm_model = self.config.get("ollama_vision_model", "llama3.2-vision")
            self._info.setText(f"Captured {kb:.1f} KB → VLM ({vlm_model})")
            self._status_dot.setStyleSheet("color:rgba(80,200,120,0.9);font-size:10px;background:transparent;")
            self.image_captured.emit(png_bytes)
            return

        if pixmap is None or pixmap.isNull():
            pixmap = QPixmap()
            pixmap.loadFromData(png_bytes, "PNG")

        if pixmap.isNull():
            self._info.setText("Invalid capture image")
            self._status_dot.setStyleSheet("color:rgba(255,80,80,0.9);font-size:10px;background:transparent;")
            return

        self._info.setText(f"Captured {pixmap.width()}x{pixmap.height()}. Running OCR...")
        self._start_ocr(pixmap)

    def _start_ocr(self, pixmap: QPixmap):
        self._scanner.scan(pixmap)
        for btn in (self._btn_chrome, self._btn_teams, self._btn_screen, self._btn_snip):
            btn.setEnabled(False)

    def _on_ocr_success(self, text: str):
        self._info.setText(f"OCR Success: {len(text)} chars.")
        self._status_dot.setStyleSheet("color:rgba(80,200,120,0.9);font-size:10px;background:transparent;")
        self.text_extracted.emit(text)
        self._reset_buttons()

    def _on_ocr_error(self, err: str):
        self._info.setText(f"OCR Error: {err}")
        self._status_dot.setStyleSheet("color:rgba(255,80,80,0.9);font-size:10px;background:transparent;")
        self._reset_buttons()

    def _reset_buttons(self):
        for btn in (self._btn_chrome, self._btn_teams, self._btn_screen, self._btn_snip):
            btn.setEnabled(True)

    @staticmethod
    def _btn_style() -> str:
        return """
            QPushButton {
                background: rgba(255,255,255,0.08); color: rgba(255,255,255,0.8);
                border: none; border-radius: 4px; font-size: 9px;
                font-family: 'Consolas', monospace; padding: 0 6px;
            }
            QPushButton:hover { background: rgba(255,255,255,0.18); }
            QPushButton:disabled { opacity: 0.4; }
        """

    @staticmethod
    def _mode_btn_style(mode: str) -> str:
        if mode == "vlm":
            bg = "rgba(120,200,255,0.22)"
            fg = "rgba(120,200,255,0.95)"
        else:
            bg = "rgba(255,255,255,0.08)"
            fg = "rgba(255,255,255,0.65)"
        return f"""
            QPushButton {{
                background: {bg}; color: {fg};
                border: none; border-radius: 3px; font-size: 8px;
                font-family: 'Consolas', monospace;
            }}
            QPushButton:hover {{ background: rgba(255,255,255,0.18); }}
        """
