"""
OpenAICompatClient — streaming SSE client for OpenAI-compatible endpoints
(LM Studio, vLLM, Groq, OpenRouter, OpenAI, etc.) using httpx.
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


def parse_sse_line(line: str) -> tuple[bool, str]:
    """Parse one SSE line from /v1/chat/completions.

    Returns (is_done, token_text).
    """
    s = line.strip()
    if not s or s.startswith(":"):
        return False, ""
    if not s.startswith("data:"):
        return False, ""
    payload = s[5:].strip()
    if payload == "[DONE]":
        return True, ""
    try:
        data = json.loads(payload)
    except json.JSONDecodeError:
        return False, ""
    choices = data.get("choices") or []
    if not choices:
        return False, ""
    first = choices[0] or {}
    delta = first.get("delta") or {}
    token = delta.get("content") or ""
    if not token:
        msg = first.get("message") or {}
        token = msg.get("content") or ""
    return False, token


class OpenAICompatClient(AIEngine):
    def __init__(self, config):
        super().__init__()
        self.config = config
        self._base = str(config.get("openai_base_url", "http://localhost:1234")).rstrip("/")
        self._api_key = str(config.get("openai_api_key", "") or "").strip()
        self._model = str(config.get("openai_model", "gpt-4o-mini"))
        self._history: list[dict] = []
        self._cancel_event = threading.Event()
        self._stream_lock = threading.Lock()
        self._active_client = None
        logger.info(f"OpenAICompatClient initialized with base={self._base} model={self._model}")

    def _v1_url(self, suffix: str) -> str:
        base = self._base.rstrip("/")
        if base.endswith("/v1"):
            return f"{base}{suffix}"
        return f"{base}/v1{suffix}"

    def _headers(self) -> dict[str, str]:
        headers = {"Content-Type": "application/json"}
        if self._api_key:
            headers["Authorization"] = f"Bearer {self._api_key}"
        return headers

    def chat(
        self,
        user_message: str,
        images: list[str] | None = None,
        model: str | None = None,
    ):
        if not _HAS_HTTPX:
            self.error_occurred.emit("httpx not installed.\nRun: pip install httpx")
            return
        self._cancel_event.clear()
        if images:
            content: list[dict] = [{"type": "text", "text": user_message}]
            for img in images:
                content.append({
                    "type": "image_url",
                    "image_url": {"url": f"data:image/png;base64,{img}"},
                })
            msg = {"role": "user", "content": content}
        else:
            msg = {"role": "user", "content": user_message}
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
        self.chat(text, images=images, model=model)

    def cancel(self):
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
        self.config.set("openai_model", model)

    def ping(self):
        threading.Thread(target=self._ping, daemon=True).start()

    def _ping(self):
        try:
            with httpx.Client(timeout=4) as c:
                r = c.get(self._v1_url("/models"), headers=self._headers())
            self.status_changed.emit("ready" if r.status_code == 200 else "offline")
        except Exception:
            self.status_changed.emit("offline")

    def _build_messages(self) -> list[dict]:
        system_prompt = self.config.get("ollama_system_prompt")
        max_chars = int(self.config.get("max_context_chars", 24000))
        return trim_messages_to_budget(system_prompt, self._history, max_chars=max_chars)

    def _stream_chat(self, user_message: str, model: str | None = None):
        self.status_changed.emit("thinking")
        messages = self._build_messages()
        active_model = model or self._model
        payload: dict = {
            "model": active_model,
            "messages": messages,
            "stream": True,
        }
        temp = self.config.get("ollama_temperature", None)
        if temp is not None:
            payload["temperature"] = float(temp)

        start_time = time.time()
        full = ""
        client = httpx.Client(timeout=60)
        with self._stream_lock:
            self._active_client = client
        try:
            with client.stream(
                "POST",
                self._v1_url("/chat/completions"),
                headers=self._headers(),
                json=payload,
            ) as resp:
                resp.raise_for_status()
                for line in resp.iter_lines():
                    if self._cancel_event.is_set():
                        break
                    done, token = parse_sse_line(line)
                    if token:
                        full += token
                        self.token_received.emit(token)
                    if done:
                        break

            if self._cancel_event.is_set():
                logger.info(f"[OpenAICompat][{active_model}] Stream cancelled")
                self.status_changed.emit("ready")
                return

            self._history.append({"role": "assistant", "content": full})
            self.response_done.emit(full)
            self.status_changed.emit("ready")
            elapsed = time.time() - start_time
            logger.info(f"[OpenAICompat][{active_model}] Response Time: {elapsed:.2f}s")
        except httpx.ConnectError:
            if not self._cancel_event.is_set():
                self.error_occurred.emit(
                    f"Cannot connect to OpenAI-compatible endpoint ({self._base})."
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
