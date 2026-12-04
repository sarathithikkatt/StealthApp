"""Unit tests for AIEngineFactory instantiation and invalid key handling."""

import os

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from stealthapp.ai.factory import AIEngineFactory
from stealthapp.ai.ocr_worker import OCRWorker
from stealthapp.ai.ollama_client import OllamaClient
from stealthapp.ai.openai_compat_client import OpenAICompatClient
from stealthapp.ai.transcript import TranscriptionWorker
from stealthapp.core.config import Config


def test_factory_creates_ollama_client(tmp_path):
    cfg = Config(str(tmp_path / "cfg.json"))
    cfg.set("ai_engine", "ollama")
    engine = AIEngineFactory.create_ai_engine(cfg)
    assert isinstance(engine, OllamaClient)


def test_factory_creates_openai_compat_client(tmp_path):
    cfg = Config(str(tmp_path / "cfg.json"))
    cfg.set("ai_engine", "openai_compat")
    engine = AIEngineFactory.create_ai_engine(cfg)
    assert isinstance(engine, OpenAICompatClient)


def test_factory_creates_transcriber_and_ocr(tmp_path):
    cfg = Config(str(tmp_path / "cfg.json"))
    cfg.set_many({
        "transcriber_engine": "whisper",
        "whisper_device": "cpu",
        "whisper_compute_type": "int8",
        "ocr_engine": "tesseract",
    })
    transcriber = AIEngineFactory.create_transcriber(cfg)
    ocr = AIEngineFactory.create_ocr_scanner(cfg)
    assert isinstance(transcriber, TranscriptionWorker)
    assert transcriber._device == "cpu"
    assert transcriber._compute_type == "int8"
    assert isinstance(ocr, OCRWorker)


def test_factory_handles_invalid_engine_keys_gracefully(tmp_path):
    cfg = Config(str(tmp_path / "cfg.json"))
    cfg.set_many({
        "ai_engine": "nonexistent_backend",
        "transcriber_engine": "unknown_stt",
        "ocr_engine": "unknown_ocr",
    })
    assert isinstance(AIEngineFactory.create_ai_engine(cfg), OllamaClient)
    assert isinstance(AIEngineFactory.create_transcriber(cfg), TranscriptionWorker)
    assert isinstance(AIEngineFactory.create_ocr_scanner(cfg), OCRWorker)
