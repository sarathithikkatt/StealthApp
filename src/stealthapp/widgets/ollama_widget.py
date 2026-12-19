"""
OllamaWidget — chat interface connected to a local Ollama instance.
Streams responses token-by-token.
"""

from __future__ import annotations

import base64
import html
import math
import re

import httpx
from PyQt6.QtCore import Qt, QThread, QTimer, pyqtSignal, pyqtSlot
from PyQt6.QtWidgets import (
    QApplication, QComboBox, QFrame, QHBoxLayout, QLabel,
    QLineEdit, QPushButton, QScrollArea, QSizePolicy, QTextBrowser,
    QVBoxLayout, QWidget,
)

from stealthapp.ai.factory import AIEngineFactory
from stealthapp.core.logger import get_logger

try:
    import markdown as _md
    _HAS_MARKDOWN = True
    _MD_CONVERTER = _md.Markdown(
        extensions=["fenced_code", "codehilite", "tables", "sane_lists", "nl2br"],
        extension_configs={
            "codehilite": {
                "noclasses": True,
                "pygments_style": "monokai",
                "guess_lang": False,
            }
        },
    )
except ImportError:
    _HAS_MARKDOWN = False
    _MD_CONVERTER = None

logger = get_logger(__name__)

_CODE_BLOCK_RE = re.compile(r"```[a-zA-Z0-9_+-]*\n(.*?)```", re.DOTALL)

_BUBBLE_USER_STYLE = """
    QFrame#bubble {
        background: rgba(120,200,255,0.12);
        border-radius: 8px;
    }
"""
_BUBBLE_AI_STYLE = """
    QFrame#bubble {
        background: rgba(255,255,255,0.05);
        border-radius: 8px;
    }
"""
_COPY_BTN_STYLE = """
    QPushButton {
        background: rgba(255,255,255,0.07);
        color: rgba(255,255,255,0.55);
        border: none;
        border-radius: 3px;
        font-size: 8pt;
        font-family: 'Consolas', monospace;
        padding: 1px 6px;
    }
    QPushButton:hover {
        background: rgba(255,255,255,0.18);
        color: rgba(255,255,255,0.9);
    }
"""

_HTML_TEMPLATE = """<!DOCTYPE html>
<html>
<head>
<style>
body {{
    color: {text_color};
    font-family: 'Segoe UI', sans-serif;
    font-size: 10.5pt;
    margin: 0;
    padding: 0;
}}
p {{ margin: 0 0 6px 0; }}
p:last-child {{ margin-bottom: 0; }}
a {{ color: #78c8ff; text-decoration: underline; }}
code {{
    font-family: 'Consolas', 'Courier New', monospace;
    font-size: 9.5pt;
    background-color: rgba(255, 255, 255, 0.08);
    padding: 1px 3px;
}}
pre {{
    font-family: 'Consolas', 'Courier New', monospace;
    font-size: 9pt;
    background-color: #1c1e26;
    padding: 6px;
    margin: 4px 0;
    white-space: pre-wrap;
}}
.codehilite {{
    background-color: #1c1e26;
    padding: 6px;
    margin: 4px 0;
}}
.codehilite pre {{
    margin: 0;
    padding: 0;
    background-color: transparent;
}}
ul, ol {{ margin: 2px 0 6px 16px; padding-left: 8px; }}
li {{ margin: 1px 0; }}
h1, h2, h3, h4 {{ color: #d8f0ff; margin: 6px 0 4px 0; }}
blockquote {{
    border-left: 2px solid rgba(120, 200, 255, 0.45);
    margin: 4px 0;
    padding-left: 8px;
    color: rgba(255, 255, 255, 0.72);
}}
table {{
    border-collapse: collapse;
    margin: 4px 0;
}}
th, td {{
    border: 1px solid rgba(255, 255, 255, 0.16);
    padding: 3px 6px;
}}
</style>
</head>
<body>{body}</body>
</html>"""


def _render_markdown_html(text: str, is_user: bool) -> str | None:
    """Render Markdown (+ Pygments code highlighting) to styled HTML, or None if unavailable."""
    if not _HAS_MARKDOWN or _MD_CONVERTER is None:
        return None
    _MD_CONVERTER.reset()
    body = _MD_CONVERTER.convert(text)
    text_color = "rgba(255,255,255,0.92)" if is_user else "rgba(205,250,210,0.94)"
    return _HTML_TEMPLATE.format(text_color=text_color, body=body)


def _extract_code_blocks(text: str) -> str:
    """Return concatenated fenced code blocks from Markdown text, or empty string."""
    blocks = [m.strip("\n") for m in _CODE_BLOCK_RE.findall(text)]
    return "\n\n".join(blocks)


class _ChatBrowser(QTextBrowser):
    """QTextBrowser that passes Ctrl+Wheel events up for overlay opacity control."""

    def wheelEvent(self, event):
        mods = event.modifiers() | QApplication.keyboardModifiers()
        if mods & Qt.KeyboardModifier.ControlModifier:
            event.ignore()
            return
        super().wheelEvent(event)


class _ChatScrollArea(QScrollArea):
    """QScrollArea that passes Ctrl+Wheel events up for overlay opacity control."""

    def wheelEvent(self, event):
        mods = event.modifiers() | QApplication.keyboardModifiers()
        if mods & Qt.KeyboardModifier.ControlModifier:
            event.ignore()
            return
        super().wheelEvent(event)


class _Bubble(QFrame):
    def __init__(self, text: str, is_user: bool):
        super().__init__()
        self.setObjectName("bubble")
        self._is_user = is_user
        self._raw_text = text

        self.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Fixed)
        self.setStyleSheet(_BUBBLE_USER_STYLE if is_user else _BUBBLE_AI_STYLE)

        lo = QVBoxLayout(self)
        lo.setContentsMargins(10, 6, 10, 6)
        lo.setSpacing(3)

        self._copy_btn: QPushButton | None = None
        self._copy_code_btn: QPushButton | None = None
        if not is_user:
            hdr = QHBoxLayout()
            hdr.setContentsMargins(0, 0, 0, 0)
            hdr.setSpacing(4)
            hdr.addStretch()

            self._copy_code_btn = QPushButton("Copy Code")
            self._copy_code_btn.setFixedHeight(17)
            self._copy_code_btn.setStyleSheet(_COPY_BTN_STYLE)
            self._copy_code_btn.clicked.connect(self._copy_code)
            self._copy_code_btn.hide()
            hdr.addWidget(self._copy_code_btn)

            self._copy_btn = QPushButton("Copy")
            self._copy_btn.setFixedHeight(17)
            self._copy_btn.setStyleSheet(_COPY_BTN_STYLE)
            self._copy_btn.clicked.connect(self._copy_markdown)
            hdr.addWidget(self._copy_btn)
            lo.addLayout(hdr)

        self._browser = _ChatBrowser()
        self._browser.setOpenExternalLinks(True)
        self._browser.setReadOnly(True)
        self._browser.setFrameShape(QFrame.Shape.NoFrame)
        self._browser.setVerticalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self._browser.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self._browser.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Fixed)
        self._browser.setStyleSheet("background: transparent; border: none; color: rgba(255,255,255,0.92);")
        self._browser.viewport().setAutoFillBackground(False)
        self._browser.document().setDocumentMargin(1)
        self._browser.document().documentLayout().documentSizeChanged.connect(
            lambda _: self._sync_height()
        )
        lo.addWidget(self._browser)

        self.set_markdown(text)

    def set_markdown(self, text: str) -> None:
        self._raw_text = text
        if self._is_user:
            escaped = html.escape(text).replace("\n", "<br>")
            self._browser.setHtml(
                _HTML_TEMPLATE.format(
                    text_color="rgba(255,255,255,0.92)",
                    body=f"<p>{escaped}</p>",
                )
            )
        else:
            rendered = _render_markdown_html(text, is_user=False)
            if rendered is not None:
                self._browser.setHtml(rendered)
            else:
                self._browser.document().setMarkdown(text)
            if self._copy_code_btn is not None:
                has_code = bool(_extract_code_blocks(text))
                self._copy_code_btn.setVisible(has_code)
        self._sync_height()

    def setText(self, text: str) -> None:
        self.set_markdown(text)

    def _copy_markdown(self) -> None:
        cb = QApplication.clipboard()
        if cb is not None:
            cb.setText(self._raw_text)
        if self._copy_btn is not None:
            self._copy_btn.setText("Copied!")
            QTimer.singleShot(1400, lambda: self._reset_btn(self._copy_btn, "Copy"))

    def _copy_code(self) -> None:
        code = _extract_code_blocks(self._raw_text)
        if not code:
            return
        cb = QApplication.clipboard()
        if cb is not None:
            cb.setText(code)
        if self._copy_code_btn is not None:
            self._copy_code_btn.setText("Copied!")
            QTimer.singleShot(1400, lambda: self._reset_btn(self._copy_code_btn, "Copy Code"))

    @staticmethod
    def _reset_btn(btn: QPushButton | None, label: str) -> None:
        if btn is not None:
            try:
                btn.setText(label)
            except RuntimeError:
                pass

    def _sync_height(self) -> None:
        w = self._browser.viewport().width()
        if w <= 20:
            w = max(self.width() - 20, 280)
        doc = self._browser.document()
        doc.setTextWidth(w)
        h = int(math.ceil(doc.size().height())) + 4
        self._browser.setFixedHeight(max(20, h))
        self.updateGeometry()

    def resizeEvent(self, event) -> None:
        super().resizeEvent(event)
        self._sync_height()


class _ModelFetcher(QThread):
    """Background thread that fetches installed models via httpx (Ollama or OpenAI-compat)."""
    models_fetched = pyqtSignal(list)

    def __init__(self, base_url: str, engine_type: str = "ollama", api_key: str = ""):
        super().__init__()
        self._base_url = base_url.rstrip("/")
        self._engine_type = engine_type
        self._api_key = api_key

    def run(self):
        try:
            with httpx.Client(timeout=5.0) as client:
                if self._engine_type == "openai_compat":
                    url = (
                        f"{self._base_url}/models"
                        if self._base_url.endswith("/v1")
                        else f"{self._base_url}/v1/models"
                    )
                    headers = {"Authorization": f"Bearer {self._api_key}"} if self._api_key else {}
                    resp = client.get(url, headers=headers)
                    if resp.status_code == 200:
                        data = resp.json()
                        names = [m.get("id", "") for m in data.get("data", [])]
                        self.models_fetched.emit([n for n in names if n])
                    else:
                        logger.error(f"[ModelFetcher] status={resp.status_code}")
                        self.models_fetched.emit([])
                else:
                    resp = client.get(f"{self._base_url}/api/tags")
                    if resp.status_code == 200:
                        data = resp.json()
                        names = [m.get("name", "") for m in data.get("models", [])]
                        self.models_fetched.emit([n for n in names if n])
                    else:
                        logger.error(f"[ModelFetcher] status={resp.status_code}")
                        self.models_fetched.emit([])
        except Exception as e:
            logger.error(f"[ModelFetcher] failed: {e}")
            self.models_fetched.emit([])


class OllamaWidget(QWidget):
    def __init__(self, config):
        super().__init__()
        self.config = config
        logger.info("__init__ start")
        self._client = AIEngineFactory.create_ai_engine(config)
        self._client.token_received.connect(self._on_token)
        self._client.response_done.connect(self._on_done)
        self._client.error_occurred.connect(self._on_error)
        self._client.status_changed.connect(self._on_status)
        self._current_bubble: _Bubble | None = None
        self._current_text = ""

        self._render_timer = QTimer(self)
        self._render_timer.setSingleShot(True)
        self._render_timer.setInterval(150)
        self._render_timer.timeout.connect(self._flush_streaming_render)

        self._build()
        # Load available Ollama models asynchronously
        self._load_available_models()

        if config.get("ollama_enabled", True):
            logger.info("pinging Ollama")
            self._client.ping()
        logger.info("__init__ done")

    def _build(self):
        lo = QVBoxLayout(self); lo.setContentsMargins(0,0,0,0); lo.setSpacing(0)
        self.setStyleSheet("background:transparent;")

        # Header
        hdr = QWidget(); hdr.setStyleSheet("background:rgba(255,255,255,0.03);")
        hl = QHBoxLayout(hdr); hl.setContentsMargins(10,5,10,5); hl.setSpacing(4)
        engine_type = str(self.config.get("ai_engine", "ollama") or "ollama").lower()
        title = QLabel("OPENAI" if engine_type == "openai_compat" else "OLLAMA")
        title.setStyleSheet("color:rgba(255,255,255,0.35);font-size:9pt;font-family:'Consolas',monospace;letter-spacing:2px;background:transparent;")
        hl.addWidget(title); hl.addStretch()

        # Preset selection combo box
        self._preset_combo = QComboBox()
        self._preset_combo.setStyleSheet("color:rgba(160,220,255,0.9);font-size:8.5pt;font-family:'Consolas',monospace;background:rgba(255,255,255,0.07);border:none;border-radius:3px;padding:2px 4px;")
        self._preset_combo.setToolTip("Switch persona / system prompt preset")
        self._populate_presets()
        self._preset_combo.currentTextChanged.connect(self._on_preset_change)
        hl.addWidget(self._preset_combo)

        # Model selection combo box
        self._model_combo = QComboBox()
        self._model_combo.setStyleSheet("color:rgba(255,255,255,0.9);font-size:8.5pt;font-family:'Consolas',monospace;background:rgba(255,255,255,0.07);border:none;border-radius:3px;padding:2px 4px;")
        hl.addWidget(self._model_combo)
        # Description label for selected model
        self._model_desc_lbl = QLabel()
        self._model_desc_lbl.setMaximumWidth(95)
        self._model_desc_lbl.setStyleSheet("color:rgba(255,255,255,0.45);font-size:8pt;font-family:'Consolas',monospace;background:transparent;")
        hl.addWidget(self._model_desc_lbl)
        # Connect change signal
        self._model_combo.currentTextChanged.connect(self._on_model_change)

        self._status_dot = QLabel("●")
        self._status_dot.setStyleSheet("color:rgba(255,255,255,0.2);font-size:10pt;background:transparent;margin-left:6px;")
        hl.addWidget(self._status_dot)

        clear_btn = QPushButton("✕ clear")
        clear_btn.setFixedSize(52, 18)
        clear_btn.setStyleSheet("QPushButton{background:rgba(255,255,255,0.06);color:rgba(255,255,255,0.4);border:none;border-radius:3px;font-size:9pt;}QPushButton:hover{background:rgba(255,255,255,0.14);}")
        clear_btn.clicked.connect(self._clear)
        hl.addWidget(clear_btn)
        lo.addWidget(hdr)

        # Message scroll area
        self._scroll = _ChatScrollArea()
        self._scroll.setWidgetResizable(True)
        self._scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self._scroll.setMinimumHeight(140)
        self._scroll.setStyleSheet("""
            QScrollArea{border:none;background:transparent;}
            QScrollBar:vertical{background:rgba(255,255,255,0.05);width:4px;border-radius:2px;}
            QScrollBar::handle:vertical{background:rgba(255,255,255,0.2);border-radius:2px;}
            QScrollBar::add-line:vertical,QScrollBar::sub-line:vertical{height:0;}
        """)

        self._msg_container = QWidget(); self._msg_container.setStyleSheet("background:transparent;")
        self._msg_lo = QVBoxLayout(self._msg_container)
        self._msg_lo.setContentsMargins(10,6,10,6); self._msg_lo.setSpacing(6)
        self._msg_lo.addStretch()

        placeholder_text = (
            "Ask AI anything…\nMake sure your OpenAI-compatible server is running."
            if engine_type == "openai_compat"
            else "Ask Ollama anything…\nMake sure `ollama serve` is running."
        )
        self._placeholder = QLabel(placeholder_text)
        self._placeholder.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self._placeholder.setWordWrap(True)
        self._placeholder.setStyleSheet("color:rgba(255,255,255,0.18);font-size:10pt;font-family:'Consolas',monospace;padding:12px;background:transparent;")
        self._msg_lo.insertWidget(0, self._placeholder)

        self._scroll.setWidget(self._msg_container)
        lo.addWidget(self._scroll)

        # Input row
        input_row = QWidget(); input_row.setStyleSheet("background:rgba(255,255,255,0.03);")
        il = QHBoxLayout(input_row); il.setContentsMargins(8,6,8,6); il.setSpacing(6)

        self._input = QLineEdit()
        self._input.setPlaceholderText("Ask something...")
        self._input.setStyleSheet("""
            QLineEdit {
                background: rgba(255,255,255,0.07);
                color: rgba(255,255,255,0.9);
                border: 1px solid rgba(255,255,255,0.1);
                border-radius: 6px;
                padding: 4px 8px;
                font-size:11pt;
                font-family: 'Segoe UI', sans-serif;
            }
            QLineEdit:focus { border-color: rgba(120,200,255,0.4); }
        """)
        self._input.returnPressed.connect(self._send)
        il.addWidget(self._input)

        send_btn = QPushButton("↵")
        send_btn.setFixedSize(28, 26)
        send_btn.setStyleSheet("""
            QPushButton{background:rgba(120,200,255,0.15);color:rgba(120,200,255,0.9);border:none;border-radius:5px;font-size:14pt;}
            QPushButton:hover{background:rgba(120,200,255,0.3);}
            QPushButton:disabled{opacity:0.3;}
        """)
        send_btn.clicked.connect(self._send)
        self._send_btn = send_btn
        il.addWidget(send_btn)
        lo.addWidget(input_row)

    def _send(self):
        text = self._input.text().strip()
        if not text: return
        self._input.clear()
        self._send_btn.setEnabled(False)
        if self._placeholder.isVisible(): self._placeholder.hide()

        self._add_bubble(text, is_user=True)
        self._start_response_bubble()

        self._client.chat(text)

    @pyqtSlot(str)
    def receive_transcription(self, text: str):
        if not text: return
        try:
            logger.info(f"[OllamaWidget] Receiving transcribed text: {text}")
            current_text = self._input.text()
            if current_text:
                self._input.setText(current_text + " " + text)
            else:
                self._input.setText(text)
            self._send()
            logger.info("[OllamaWidget] Successfully dispatched transcribed text to Ollama chat")
        except Exception as e:
            logger.error(f"[OllamaWidget] Failed to process incoming transcription: {e}")

    @pyqtSlot(str)
    def receive_ocr(self, text: str):
        if not text: return
        try:
            logger.info(f"[OllamaWidget] Receiving OCR text: {len(text)} chars")
            prompt = self.config.get("ollama_ocr_prompt")
            if prompt is None:
                prompt = ""
            prompt = prompt + f"{text}\n---\n"
            self._input.setText(prompt)
            logger.info(f"[OllamaWidget] Prepared prompt for OCR text: {prompt[:200]}...")
            self._send()
            logger.info("[OllamaWidget] Successfully dispatched OCR text to Ollama chat")
        except Exception as e:
            logger.error(f"[OllamaWidget] Failed to process incoming OCR text: {e}")

    @pyqtSlot(bytes)
    def receive_image(self, image_bytes: bytes):
        if not image_bytes:
            return
        try:
            b64_img = base64.b64encode(image_bytes).decode("ascii")
            vision_model = self.config.get("ollama_vision_model", "llama3.2-vision")
            typed = self._input.text().strip()
            self._input.clear()
            prompt = typed or self.config.get(
                "ollama_vlm_prompt",
                "Analyze this screenshot and answer any question or explain what is shown clearly and concisely.",
            )

            self._send_btn.setEnabled(False)
            if self._placeholder.isVisible():
                self._placeholder.hide()

            self._add_bubble(f"[VLM · {vision_model}] {prompt}", is_user=True)
            self._start_response_bubble()

            self._client.send_message(prompt, images=[b64_img], model=vision_model)
            logger.info(f"[OllamaWidget] Dispatched VLM request with model={vision_model}")
        except Exception as e:
            logger.error(f"[OllamaWidget] Failed to process incoming VLM image: {e}")

    @pyqtSlot(str)
    def _on_token(self, token: str):
        had_text = bool(self._current_text)
        self._current_text += token
        if self._current_bubble:
            if not had_text:
                self._current_bubble.set_markdown(self._current_text)
                self._scroll_bottom()
            elif not self._render_timer.isActive():
                self._render_timer.start()

    def _flush_streaming_render(self) -> None:
        if self._current_bubble and self._current_text:
            self._current_bubble.set_markdown(self._current_text)
            self._scroll_bottom()

    @pyqtSlot(str)
    def _on_done(self, full: str):
        self._render_timer.stop()
        final_text = full or self._current_text
        if self._current_bubble and final_text:
            self._current_bubble.set_markdown(final_text)
        self._current_bubble = None
        self._current_text = ""
        self._send_btn.setEnabled(True)
        self._scroll_bottom()

    @pyqtSlot(str)
    def _on_error(self, msg: str):
        self._render_timer.stop()
        if self._current_bubble is not None and self._current_text == "":
            self._current_bubble.set_markdown(f"⚠ {msg}")
        else:
            self._add_bubble(f"⚠ {msg}", is_user=False)
        self._current_bubble = None
        self._current_text = ""
        self._send_btn.setEnabled(True)

    @pyqtSlot(str)
    def _on_status(self, status: str):
        colors = {"ready": "rgba(80,200,120,0.9)", "thinking": "rgba(255,200,50,0.9)", "offline": "rgba(255,80,80,0.7)"}
        self._status_dot.setStyleSheet(f"color:{colors.get(status,'rgba(255,255,255,0.2)')};font-size:10pt;background:transparent;margin-left:6px;")

    def _start_response_bubble(self) -> None:
        self._current_text = ""
        self._current_bubble = _Bubble("…", is_user=False)
        self._msg_lo.insertWidget(self._msg_lo.count() - 1, self._current_bubble)
        self._trim_chat_bubbles()
        self._scroll_bottom()

    def _add_bubble(self, text: str, is_user: bool):
        b = _Bubble(text, is_user)
        self._msg_lo.insertWidget(self._msg_lo.count()-1, b)
        self._trim_chat_bubbles()
        self._scroll_bottom()

    def _trim_chat_bubbles(self) -> None:
        """Enforce max_chat_messages cap by removing oldest non-active bubbles."""
        raw_cap = self.config.get("max_chat_messages", 60)
        if isinstance(raw_cap, bool) or not isinstance(raw_cap, int) or raw_cap <= 0:
            return
        bubbles = [
            w
            for i in range(self._msg_lo.count())
            if (w := self._msg_lo.itemAt(i).widget()) is not None and isinstance(w, _Bubble)
        ]
        excess = len(bubbles) - raw_cap
        for w in bubbles:
            if excess <= 0:
                break
            if w is self._current_bubble:
                continue
            self._msg_lo.removeWidget(w)
            w.deleteLater()
            excess -= 1

    def cancel_active_stream(self) -> None:
        """Cancel any in-flight AI HTTP stream and reset UI input state."""
        self._render_timer.stop()
        if hasattr(self._client, "cancel"):
            self._client.cancel()
        self._current_bubble = None
        self._current_text = ""
        self._send_btn.setEnabled(True)

    def clear_history(self) -> None:
        self._clear()

    def _clear(self):
        self.cancel_active_stream()
        self._client.clear_history()
        for i in reversed(range(self._msg_lo.count())):
            w = self._msg_lo.itemAt(i).widget()
            if w and w is not self._placeholder: w.deleteLater()
        self._placeholder.show()

    def _scroll_bottom(self):
        QTimer.singleShot(40, lambda: self._scroll.verticalScrollBar().setValue(
            self._scroll.verticalScrollBar().maximum()))

    # ---------------------------------------------------------------------
    # Preset & Model selection handling
    # ---------------------------------------------------------------------
    def _populate_presets(self) -> None:
        presets = self.config.get("presets", {}) or {}
        self._preset_combo.blockSignals(True)
        self._preset_combo.clear()
        if isinstance(presets, dict) and presets:
            self._preset_combo.addItems(list(presets.keys()))
            active = self.config.get("active_preset", "")
            if active in presets:
                self._preset_combo.setCurrentText(active)
        self._preset_combo.blockSignals(False)

    def _on_preset_change(self, preset_name: str) -> None:
        presets = self.config.get("presets", {}) or {}
        preset = presets.get(preset_name)
        if not isinstance(preset, dict):
            return
        logger.info(f"[OllamaWidget] Preset changed to {preset_name}")
        updates = {"active_preset": preset_name}
        if "system_prompt" in preset:
            updates["ollama_system_prompt"] = preset["system_prompt"]
        if "temperature" in preset:
            updates["ollama_temperature"] = preset["temperature"]
        self.config.set_many(updates)
        self._clear()

    def _model_config_key(self) -> str:
        engine_type = str(self.config.get("ai_engine", "ollama") or "ollama").lower()
        return "openai_model" if engine_type == "openai_compat" else "ollama_model"

    def _on_model_change(self, model_name: str):
        """Handle user selecting a different model from the combo box."""
        logger.info(f"[OllamaWidget] Model changed to {model_name}")
        self._client.set_model(model_name)
        self.config.set(self._model_config_key(), model_name)
        desc = self._describe_model(model_name)
        self._model_desc_lbl.setText(desc)
        self._model_combo.setToolTip(desc or model_name)
        self._clear()

    def _load_available_models(self):
        """Spawn a background QThread to fetch installed models."""
        engine_type = str(self.config.get("ai_engine", "ollama") or "ollama").lower()
        if engine_type == "openai_compat":
            base_url = self.config.get("openai_base_url", "http://localhost:1234")
            api_key = self.config.get("openai_api_key", "")
        else:
            base_url = self.config.get("ollama_base_url", "http://localhost:11434")
            api_key = ""
        self._model_fetcher = _ModelFetcher(base_url, engine_type=engine_type, api_key=api_key)
        self._model_fetcher.models_fetched.connect(self._on_models_fetched)
        self._model_fetcher.start()

    @pyqtSlot(list)
    def _on_models_fetched(self, models: list):
        """Populate combo box once background fetch completes."""
        model_key = self._model_config_key()
        default_model = "gpt-4o-mini" if model_key == "openai_model" else "llama3"
        self._model_combo.blockSignals(True)
        self._model_combo.clear()
        if models:
            self._model_combo.addItems(models)
            current = self.config.get(model_key, default_model)
            if current in models:
                self._model_combo.setCurrentText(current)
            else:
                self._model_combo.setCurrentIndex(0)
            selected = self._model_combo.currentText()
            self._client.set_model(selected)
            desc = self._describe_model(selected)
            self._model_desc_lbl.setText(desc)
            self._model_combo.setToolTip(desc or selected)
        else:
            fallback = self.config.get(model_key, default_model)
            self._model_combo.addItem(fallback)
            self._model_combo.setCurrentText(fallback)
            desc = self._describe_model(fallback)
            self._model_desc_lbl.setText(desc)
            self._model_combo.setToolTip(desc or fallback)
        self._model_combo.blockSignals(False)

    @classmethod
    def _describe_model(cls, model_name: str) -> str:
        """Look up a short model description by exact name or base tag."""
        if not model_name:
            return ""
        if model_name in cls._MODEL_DESCRIPTIONS:
            return cls._MODEL_DESCRIPTIONS[model_name]
        base = model_name.split(":", 1)[0]
        return cls._MODEL_DESCRIPTIONS.get(base, "")

    # Mapping of known model names to short descriptions
    _MODEL_DESCRIPTIONS = {
        "llama3": "General‑purpose chat model",
        "llama3:8b": "General‑purpose (8 B params)",
        "llama3:70b": "High‑capability large model",
        "llama3.1": "Meta Llama 3.1 chat model",
        "llama3.2": "Fast Llama 3.2 chat model",
        "llama3.2-vision": "Multimodal vision + chat",
        "codellama": "Optimized for coding tasks",
        "codellama:7b": "Lightweight coding model",
        "codellama:34b": "High‑accuracy coding model",
        "mistral": "Fast & lightweight",
        "mistral:7b": "Fast & lightweight (7 B)",
        "mixtral": "Mixture‑of‑experts, strong reasoning",
        "gemma": "Google Gemma model",
        "gemma:2b": "Ultra‑lightweight Gemma",
        "gemma:7b": "Balanced Gemma model",
        "phi3": "Microsoft Phi‑3, small but capable",
        "phi3:mini": "Ultra‑fast Phi‑3 mini",
        "qwen": "Alibaba Qwen, multilingual",
        "qwen2.5": "Qwen 2.5 general chat",
        "qwen2.5-coder": "Qwen 2.5 coding model",
        "deepseek-coder": "Optimized for code generation",
        "neural-chat": "Intel neural chat model",
        "orca-mini": "Fast, lightweight Q&A model",
        "gpt-4o": "OpenAI flagship multimodal",
        "gpt-4o-mini": "Fast, low‑cost OpenAI model",
    }
