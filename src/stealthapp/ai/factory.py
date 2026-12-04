from __future__ import annotations

from stealthapp.ai.base import AIEngine, OCRScanner, Transcriber
from stealthapp.ai.ocr_worker import OCRWorker
from stealthapp.ai.ollama_client import OllamaClient
from stealthapp.ai.openai_compat_client import OpenAICompatClient
from stealthapp.ai.transcript import TranscriptionWorker
from stealthapp.core.logger import get_logger

logger = get_logger(__name__)


class AIEngineFactory:
    @staticmethod
    def create_ai_engine(config) -> AIEngine:
        engine_type = str(config.get("ai_engine", "ollama") or "ollama").lower()
        if engine_type == "ollama":
            return OllamaClient(config)
        if engine_type == "openai_compat":
            return OpenAICompatClient(config)
        logger.warning(f"Unknown ai_engine={engine_type!r}; falling back to OllamaClient")
        return OllamaClient(config)

    @staticmethod
    def create_transcriber(config) -> Transcriber:
        engine_type = str(config.get("transcriber_engine", "whisper") or "whisper").lower()
        if engine_type != "whisper":
            logger.warning(
                f"Unknown transcriber_engine={engine_type!r}; falling back to TranscriptionWorker"
            )
        return TranscriptionWorker(
            model_size=config.get("whisper_model", "base"),
            initial_prompt=config.get(
                "whisper_initial_prompt", "This is a conversation in Indian English."
            ),
            debug=config.get("debug", False),
            device=config.get("whisper_device", "auto"),
            compute_type=config.get("whisper_compute_type", "auto"),
        )

    @staticmethod
    def create_ocr_scanner(config) -> OCRScanner:
        engine_type = str(config.get("ocr_engine", "tesseract") or "tesseract").lower()
        if engine_type != "tesseract":
            logger.warning(f"Unknown ocr_engine={engine_type!r}; falling back to OCRWorker")
        return OCRWorker()
