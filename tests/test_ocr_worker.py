"""Unit tests for OCRWorker blank-frame rejection and image processing."""

import io
import os
import sys
from types import SimpleNamespace

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

import numpy as np
from PIL import Image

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
