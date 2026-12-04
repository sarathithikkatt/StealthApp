from __future__ import annotations
from typing import Any
from PyQt6.QtCore import QObject, pyqtSignal, pyqtSlot
from PyQt6.QtGui import QPixmap


def estimate_message_chars(msg: dict[str, Any]) -> int:
    """Estimate character footprint of a chat message (text parts only)."""
    content = msg.get("content", "")
    if isinstance(content, str):
        return len(content)
    if isinstance(content, list):
        total = 0
        for part in content:
            if isinstance(part, dict) and part.get("type") == "text":
                total += len(part.get("text", ""))
            else:
                total += 256
        return total
    return len(str(content))


def trim_messages_to_budget(
    system_prompt: str | None,
    history: list[dict[str, Any]],
    max_chars: int = 24000,
) -> list[dict[str, Any]]:
    """Build payload messages keeping system_prompt at index 0 and trimming oldest turns.

    Mutates ``history`` in-place to drop the oldest user/assistant pairs from the front
    whenever total character count exceeds ``max_chars`` (~6,000 tokens at 4 chars/tok).
    """
    sys_chars = len(system_prompt) if system_prompt else 0
    total = sys_chars + sum(estimate_message_chars(m) for m in history)

    while total > max_chars and len(history) > 1:
        if (
            len(history) >= 2
            and history[0].get("role") == "user"
            and history[1].get("role") == "assistant"
        ):
            dropped = history[:2]
            del history[:2]
        else:
            dropped = [history.pop(0)]
        total -= sum(estimate_message_chars(m) for m in dropped)

    messages: list[dict[str, Any]] = []
    if system_prompt:
        messages.append({"role": "system", "content": system_prompt})
    messages.extend(history)
    return messages

class AIEngine(QObject):
    """Base interface for all AI engines."""
    token_received  = pyqtSignal(str)    # incremental token
    response_done   = pyqtSignal(str)    # full response when complete
    error_occurred  = pyqtSignal(str)
    status_changed  = pyqtSignal(str)    # "thinking" / "ready" / "offline"

    def chat(
        self,
        user_message: str,
        images: list[str] | None = None,
        model: str | None = None,
    ):
        raise NotImplementedError

    def send_message(
        self,
        text: str,
        images: list[str] | None = None,
        model: str | None = None,
    ):
        self.chat(text, images=images, model=model)

    def cancel(self):
        pass

    def clear_history(self):
        raise NotImplementedError

    def set_model(self, model: str):
        raise NotImplementedError

    def ping(self):
        raise NotImplementedError


class Transcriber(QObject):
    """Base interface for all transcription engines."""
    text_ready = pyqtSignal(str)
    model_loaded = pyqtSignal(bool, str)
    error_occurred = pyqtSignal(str)
    silence_timeout = pyqtSignal()

    def load_model(self):
        raise NotImplementedError

    @pyqtSlot(bytes, int)
    def process_chunk(self, pcm: bytes, rate: int):
        raise NotImplementedError

    @property
    def is_active(self) -> bool:
        raise NotImplementedError

    @is_active.setter
    def is_active(self, value: bool):
        raise NotImplementedError


class OCRScanner(QObject):
    """Base interface for all OCR engines."""
    text_extracted = pyqtSignal(str)
    error_occurred = pyqtSignal(str)

    def scan(self, pixmap: QPixmap):
        raise NotImplementedError
