"""Config loader — reads config.json, merges with defaults, persists changes."""

from __future__ import annotations
import copy
import json, os
from typing import Any
from stealthapp.core.logger import get_logger

logger = get_logger(__name__)

DEFAULT_PRESETS: dict[str, dict[str, Any]] = {
    "General": {
        "system_prompt": "You are a helpful assistant. Be concise and accurate.",
        "temperature": 0.3,
    },
    "Coding": {
        "system_prompt": (
            "You are a senior software engineer. Prioritize correctness, edge cases, "
            "clean code, and concise time/space complexity."
        ),
        "temperature": 0.2,
    },
    "Meeting Notes": {
        "system_prompt": (
            "Summarize live conversation and audio into clear bullet points, "
            "key decisions, and action items."
        ),
        "temperature": 0.3,
    },
    "Concise": {
        "system_prompt": "Answer in 1-3 direct sentences or short bullets. No filler.",
        "temperature": 0.2,
    },
}

PROMPTS: dict[str, str] = {
    "ollama_system_prompt": "DEFAULT_OLLAMA_SYSTEM_PROMPT",
    "ollama_ocr_prompt": "DEFAULT_OLLAMA_OCR_PROMPT",
    "whisper_initial_prompt": "DEFAULT_WHISPER_INITIAL_PROMPT",
}

DEFAULTS: dict[str, Any] = {
    "overlay_x": 20,
    "overlay_y": 20,
    "overlay_width": 440,
    "overlay_height": 750,
    "opacity": 0.93,
    "max_chat_messages": 60,
    "ai_engine": "ollama",
    "transcriber_engine": "whisper",
    "ocr_engine": "tesseract",
    "audio_enabled": False,
    "audio_source_mode": "mic",
    "audio_device_index": None,
    "audio_loopback_device_index": None,
    "audio_sample_rate": 16000,
    "audio_chunk_seconds": 5,
    "audio_continuous_mode": True,
    "audio_vad_threshold": 0.015,
    "audio_silence_seconds": 1.0,
    "audio_auto_resample": True,
    "whisper_model": "base",
    "whisper_device": "auto",
    "whisper_compute_type": "auto",
    "ollama_enabled": True,
    "ollama_base_url": "http://localhost:11434",
    "ollama_model": "llama3",
    "ollama_temperature": 0.3,
    "max_context_chars": 24000,
    "openai_base_url": "http://localhost:1234",
    "openai_api_key": "",
    "openai_model": "gpt-4o-mini",
    "vision_mode": "ocr",
    "ollama_vision_model": "llama3.2-vision",
    "ollama_vlm_prompt": "Analyze this screenshot and answer any question or explain what is shown clearly and concisely.",
    "active_preset": "General",
    "presets": DEFAULT_PRESETS,
    **PROMPTS,
    "debug": False,
}


class Config:
    def __init__(self, path: str = "config.json"):
        self._path = path
        self._data: dict[str, Any] = copy.deepcopy(DEFAULTS)
        self._load()

    def _load(self):
        if os.path.exists(self._path):
            try:
                with open(self._path, encoding="utf-8") as f:
                    loaded = json.load(f)
                if isinstance(loaded, dict):
                    self._data.update(loaded)
                else:
                    logger.warning(f"Ignoring non-object JSON in {self._path}; using defaults")
            except json.JSONDecodeError as e:
                logger.error(f"JSON error in {self._path}: {e}")
        else:
            self._save()

    def _save(self):
        with open(self._path, "w", encoding="utf-8") as f:
            json.dump(self._data, f, indent=2)

    def get(self, key: str, fallback: Any = None) -> Any:
        return self._data.get(key, fallback if fallback is not None else DEFAULTS.get(key))

    def set(self, key: str, value: Any):
        self._data[key] = value
        self._save()

    def set_many(self, updates: dict[str, Any]):
        self._data.update(updates)
        self._save()
