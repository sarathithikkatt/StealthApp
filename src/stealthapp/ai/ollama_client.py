"""
OllamaClient — thin async wrapper around the Ollama /api/chat endpoint.
Streams tokens back via a Qt signal so the UI updates incrementally.
"""

from __future__ import annotations

import json
import threading
import time

from stealthapp.ai.base import AIEngine, trim_messages_to_budget
from stealthapp.core.logger import get_logger

logger = get_logger(__name__)

try:
    import httpx
    _HAS_HTTPX = True
except ImportError:
    _HAS_HTTPX = False


class OllamaClient(AIEngine):
    def __init__(self, config):
        start_init = time.time()
        super().__init__()
        self.config = config
        self._base = config.get("ollama_base_url", "http://localhost:11434").rstrip("/")
        self._model = config.get("ollama_model", "llama3")
        self._system = config.get("ollama_system_prompt")
        self._history: list[dict] = []
        self._cancel_event = threading.Event()
        self._stream_lock = threading.Lock()
        self._active_client = None
        elapsed = time.time() - start_init
        logger.info(f"OllamaClient initialized with base={self._base} model={self._model}")
        logger.info(f"[OllamaClient] Initialized in {elapsed:.4f}s")

    # ── Public API ────────────────────────────────────────────────────────────

    def chat(
        self,
        user_message: str,
        images: list[str] | None = None,
        model: str | None = None,
    ):
        """Send a message. Streams response tokens via token_received signal."""
        if not _HAS_HTTPX:
            self.error_occurred.emit("httpx not installed.\nRun: pip install httpx")
            return
        self._cancel_event.clear()
        msg: dict = {"role": "user", "content": user_message}
        if images:
            msg["images"] = list(images)
        self._history.append(msg)
        threading.Thread(
            target=self._stream_chat,
            args=(user_message, model),
            daemon=True,
        ).start()

    def send_message(
        self,
        text: str,
        images: list[str] | None = None,
        model: str | None = None,
    ):
        """Send a text (and optional base64 PNG images) message to /api/chat."""
        self.chat(text, images=images, model=model)

    def cancel(self):
        """Abort any active HTTP stream immediately."""
        self._cancel_event.set()
        with self._stream_lock:
            client = self._active_client
        if client is not None:
            try:
                client.close()
            except Exception:
                pass

    def clear_history(self):
        self._history.clear()

    def set_model(self, model: str):
        self._model = model
        self.config.set("ollama_model", model)

    def ping(self):
        """Check if Ollama is running. Emits status_changed."""
        logger.info("ping() scheduling background check")
        threading.Thread(target=self._ping, daemon=True).start()

    # ── Internals ─────────────────────────────────────────────────────────────

    def _ping(self):
        start_time = time.time()
        logger.info("_ping start")
        try:
            with httpx.Client(timeout=3) as c:
                r = c.get(f"{self._base}/api/tags")
            if r.status_code == 200:
                self.status_changed.emit("ready")
            else:
                self.status_changed.emit("offline")
        except Exception:
            self.status_changed.emit("offline")
        elapsed = time.time() - start_time
        logger.info(f"_ping done in {elapsed:.2f}s")

    def _build_messages(self) -> list[dict]:
        system_prompt = self.config.get("ollama_system_prompt")
        max_chars = int(self.config.get("max_context_chars", 24000))
        return trim_messages_to_budget(system_prompt, self._history, max_chars=max_chars)

    def _stream_chat(self, user_message: str, model: str | None = None):
        self.status_changed.emit("thinking")
        messages = self._build_messages()
        active_model = model or self._model
        temp = self.config.get("ollama_temperature", None)

        payload: dict = {"model": active_model, "messages": messages, "stream": True}
        if temp is not None:
            payload["options"] = {"temperature": float(temp)}

        start_time = time.time()
        logger.info(f"[Ollama][{active_model}] Input: {user_message}")

        full = ""
        client = httpx.Client(timeout=60)
        with self._stream_lock:
            self._active_client = client
        try:
            with client.stream("POST", f"{self._base}/api/chat", json=payload) as resp:
                resp.raise_for_status()
                for line in resp.iter_lines():
                    if self._cancel_event.is_set():
                        break
                    if not line:
                        continue
                    try:
                        data = json.loads(line)
                    except json.JSONDecodeError:
                        continue
                    token = data.get("message", {}).get("content", "")
                    if token:
                        full += token
                        self.token_received.emit(token)
                    if data.get("done"):
                        break

            if self._cancel_event.is_set():
                logger.info(f"[Ollama][{active_model}] Stream cancelled")
                self.status_changed.emit("ready")
                return

            self._history.append({"role": "assistant", "content": full})
            self.response_done.emit(full)
            self.status_changed.emit("ready")

            elapsed = time.time() - start_time
            logger.info(f"[Ollama][{active_model}] Output: {full}")
            logger.info(f"[Ollama][{active_model}] Response Time: {elapsed:.2f}s")
            logger.debug(f"[Ollama][{active_model}] History updated: {self._history}")
        except httpx.ConnectError:
            if not self._cancel_event.is_set():
                self.error_occurred.emit(
                    "Cannot connect to Ollama.\nMake sure `ollama serve` is running."
                )
                self.status_changed.emit("offline")
        except Exception as e:
            if self._cancel_event.is_set():
                self.status_changed.emit("ready")
            else:
                self.error_occurred.emit(str(e))
                self.status_changed.emit("ready")
        finally:
            with self._stream_lock:
                if self._active_client is client:
                    self._active_client = None
            try:
                client.close()
            except Exception:
                pass
