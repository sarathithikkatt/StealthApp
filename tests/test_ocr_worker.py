"""Unit tests for OCRWorker blank-frame rejection and image processing."""

import builtins
import io
import os
import sys
import threading
from types import SimpleNamespace

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

import numpy as np
from PIL import Image
from PyQt6.QtGui import QPixmap

from stealthapp.ai.ocr_worker import OCRWorker


def _pil_to_png_bytes(img: Image.Image) -> bytes:
    buf = io.BytesIO()
    img.save(buf, format="PNG")
    return buf.getvalue()


def test_is_blank_image_rejects_uniform_white_and_black():
    white = np.full((100, 100, 3), 255, dtype=np.uint8)
    black = np.zeros((100, 100, 3), dtype=np.uint8)
    low_noise_white = np.full((100, 100, 3), 250, dtype=np.uint8)
    low_noise_white[0, 0] = 245

    assert OCRWorker._is_blank_image(white) is True
    assert OCRWorker._is_blank_image(black) is True
    assert OCRWorker._is_blank_image(low_noise_white) is True


def test_is_blank_image_accepts_high_contrast_content():
    img = np.full((100, 100, 3), 255, dtype=np.uint8)
    img[20:80, 20:80] = 0  # black block -> high std_dev (> 15)
    assert float(np.std(img)) > 15
    assert OCRWorker._is_blank_image(img) is False


def test_run_ocr_emits_error_for_blank_frame(monkeypatch):
    fake_tesseract = SimpleNamespace(
        image_to_string=lambda img: "should not be called",
        TesseractNotFoundError=RuntimeError,
    )
    monkeypatch.setitem(sys.modules, "pytesseract", fake_tesseract)

    worker = OCRWorker()
    errors: list[str] = []
    extracted: list[str] = []
    worker.error_occurred.connect(errors.append)
    worker.text_extracted.connect(extracted.append)

    blank = Image.fromarray(np.full((64, 64, 3), 255, dtype=np.uint8))
    worker._run_ocr(_pil_to_png_bytes(blank))

    assert len(errors) == 1
    assert "blank" in errors[0].lower()
    assert extracted == []


def test_run_ocr_emits_text_for_non_blank_frame(monkeypatch):
    fake_tesseract = SimpleNamespace(
        image_to_string=lambda img: "  Hello World  ",
        TesseractNotFoundError=RuntimeError,
    )
    monkeypatch.setitem(sys.modules, "pytesseract", fake_tesseract)

    worker = OCRWorker()
    errors: list[str] = []
    extracted: list[str] = []
    worker.error_occurred.connect(errors.append)
    worker.text_extracted.connect(extracted.append)

    arr = np.full((64, 64, 3), 255, dtype=np.uint8)
    arr[10:50, 10:50] = 0
    worker._run_ocr(_pil_to_png_bytes(Image.fromarray(arr)))

    assert errors == []
    assert extracted == ["Hello World"]


def test_is_blank_image_midgray_and_invalid_input():
    midgray = np.full((64, 64, 3), 128, dtype=np.uint8)
    assert OCRWorker._is_blank_image(midgray) is False
    assert OCRWorker._is_blank_image(None) is False


def test_run_ocr_rejects_empty_bytes_and_null_pixmap(qapp, monkeypatch):
    worker = OCRWorker()
    errors: list[str] = []
    worker.error_occurred.connect(errors.append)

    worker._run_ocr(b"")
    assert errors == ["Image data is empty"]

    errors.clear()

    class SyncThread:
        def __init__(self, target=None, args=(), **_kw):
            self._target = target
            self._args = args

        def start(self):
            self._target(*self._args)

    monkeypatch.setattr(threading, "Thread", SyncThread)
    worker.scan(QPixmap())
    assert errors == ["Image data is empty"]


def test_run_ocr_rejects_whitespace_and_handles_missing_tesseract_and_corrupt_bytes(monkeypatch):
    class FakeTesseractMissing(Exception):
        pass

    fake_tesseract = SimpleNamespace(
        image_to_string=lambda img: "   \n\t  ",
        TesseractNotFoundError=FakeTesseractMissing,
    )
    monkeypatch.setitem(sys.modules, "pytesseract", fake_tesseract)

    worker = OCRWorker()
    errors: list[str] = []
    extracted: list[str] = []
    worker.error_occurred.connect(errors.append)
    worker.text_extracted.connect(extracted.append)

    arr = np.full((64, 64, 3), 255, dtype=np.uint8)
    arr[10:50, 10:50] = 0
    valid_bytes = _pil_to_png_bytes(Image.fromarray(arr))

    # Whitespace-only text -> error
    worker._run_ocr(valid_bytes)
    assert extracted == []
    assert "No text could be extracted" in errors[-1]

    # TesseractNotFoundError -> PATH error
    def raise_not_found(_img):
        raise FakeTesseractMissing("missing binary")

    fake_tesseract.image_to_string = raise_not_found
    worker._run_ocr(valid_bytes)
    assert "not in PATH" in errors[-1]

    # Corrupt image bytes -> OCR failed error
    worker._run_ocr(b"not-a-valid-png")
    assert errors[-1].startswith("OCR failed:")

    # ImportError -> dependency install hint
    real_import = builtins.__import__

    def fake_import(name, *args, **kwargs):
        if name == "pytesseract":
            raise ImportError("no pytesseract")
        return real_import(name, *args, **kwargs)

    monkeypatch.setattr(builtins, "__import__", fake_import)
    worker._run_ocr(valid_bytes)
    assert "pytesseract or PIL is not installed" in errors[-1]
