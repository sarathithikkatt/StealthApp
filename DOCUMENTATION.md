# StealthApp Technical Documentation

## Overview

**StealthApp** (**StealthAssistant**) is a transparent, always-on-top, screen-capture-excluded desktop AI overlay built with PyQt6. It combines silent window/region capture (Tesseract OCR or Vision LLMs), local microphone + Windows WASAPI system loopback transcription (`faster-whisper`), and streaming Markdown LLM chat (Ollama or OpenAI-compatible endpoints).

---

## Architecture

The codebase under `src/stealthapp/` is organized into four layers:

- **Entry & CLI (`__main__.py`, `app.py`)**: Background/foreground process management, frozen `--transcription-worker` routing, crash logging (`faulthandler`), and async startup preflight checks.
- **Core (`core/`)**: JSON configuration management, rotating file + stdout logging, OS capture exclusion, and the frameless pass-through `OverlayWindow` with global hotkeys.
- **Audio & AI (`audio/`, `ai/`)**: Mic + WASAPI loopback mixing and RMS VAD chunking, abstract interfaces & factory, streaming Ollama and OpenAI-compatible SSE clients, OCR worker, and isolated `faster-whisper` subprocess protocol.
- **Widgets (`widgets/`)**: `HeaderBar`, `AudioWidget`, `VisionWidget`, `SnipOverlay`, and `OllamaWidget` connected via typed Qt signals/slots (`str`, `bytes`, `(bytes, int)`).

---

## Entrypoint & CLI

### `src/stealthapp/__main__.py`
- Implements the `stealthapp` console script (`start [--foreground]`, `stop`, `status`).
- Tracks the running PID in `~/.stealthapp/stealthapp.pid`.
- **Windows**: Launches detached via `pythonw.exe` (`DETACHED_PROCESS | CREATE_NO_WINDOW`) unless `--foreground` is passed; `stop` terminates via `taskkill /F /PID`.
- **macOS / Linux**: Launches detached via `start_new_session=True` unless `--foreground` is passed; `stop` sends `SIGTERM` via `os.kill()`.

### `src/stealthapp/app.py`
- Intercepts `--transcription-worker` at module import time (before importing PyQt6) so frozen PyInstaller builds can spawn themselves as the isolated Whisper subprocess.
- Sets the working directory from `STEALTHAPP_DIR` (or `os.getcwd()`), copies bundled `config.example.json` to `config.json` when frozen and missing, enables `faulthandler` to `crash.log`, and installs `sys.excepthook` / `threading.excepthook`.
- Runs `_PreflightRunner` (`check_preflight_issues()` / `_check_ai_reachable()`) in a background daemon thread to check `shutil.which("tesseract")` and `GET /api/tags` (or `/v1/models` for `openai_compat`), displaying a dismissible warning banner in `OverlayWindow` if anything is missing or unreachable.

---

## Core Modules

### `src/stealthapp/core/config.py`
- Manages `Config`, `DEFAULTS`, `DEFAULT_PRESETS`, and `PROMPTS`.
- Deep-copies `DEFAULTS` per instance, merges keys from `config.json` (ignoring invalid JSON or non-object JSON with a log warning), creates `config.json` if missing, and provides `get()`, `set()`, and `set_many()`.

### `src/stealthapp/core/logger.py`
- `get_logger(name)` configures the root logger once with a stdout `StreamHandler` and a midnight-rotating `TimedRotatingFileHandler` writing `logs/YYYY-MM-DD.log` (`backupCount=30`, UTF-8).

### `src/stealthapp/core/capture_exclusion.py`
- `apply(hwnd)` applies OS-level screen-capture exclusion:
  - **Windows**: `SetWindowDisplayAffinity(hwnd, WDA_EXCLUDEFROMCAPTURE)` (`0x00000011`).
  - **macOS**: Resolves the `NSWindow` via `get_macos_nswindow(win_id)` (`objc.objc_object` + `.window()`, with `NSApp.windows()` fallback) and sets `setSharingType_(0)` (`NSWindowSharingNone`).
  - **Linux**: Best-effort X11 `_NET_WM_BYPASS_COMPOSITOR` property via `python-xlib`, logging KWin window-rule instructions on Wayland.

### `src/stealthapp/core/overlay_window.py`
- `OverlayWindow(QMainWindow)`: Frameless, always-on-top, translucent `Tool` window.
- **Click-through & Interactive Lock**:
  - Windows toggles `WS_EX_LAYERED | WS_EX_TRANSPARENT` via `SetWindowLongPtrW` and polls `VK_MENU` (`ALT`) every `50 ms`.
  - macOS toggles `ns_window.setIgnoresMouseEvents_()` and attaches global/local `NSEvent` monitors for `NSEventMaskFlagsChanged` (`Option`).
  - `Ctrl+Shift+I` toggles `_interactive_locked`, updating the bottom hint bar (**Gray** pass-through, **Green** hold-ALT, **Blue** locked).
- **Hotkeys**: Global Win32 `WM_HOTKEY` thread (or `QShortcut` on non-Windows) for `Ctrl+H` (hide/show), `Ctrl+Shift+I` (interactive lock), `Ctrl+Shift+S` (region snip), `Ctrl+Space` with `Alt+M` fallback (push-to-talk toggle), and `Ctrl+Shift+X` (`_panic_clear()`).
- **Geometry & Opacity**: `Ctrl+Wheel` adjusts opacity (`0.30`–`1.0`), bottom-right `QSizeGrip` resizes (`500 ms` debounced saves), and `Ctrl+Drag` repositions.

---

## Audio & AI Modules

### `src/stealthapp/audio/recorder.py`
- `AudioRecorder(QObject)` supports `audio_source_mode` (`"mic"`, `"system"`, `"both"`):
  - `"mic"` captures via `sounddevice.InputStream`.
  - `"system"` captures Windows WASAPI loopback via `PyAudioWPatch`.
  - `"both"` captures both streams, resamples each to `audio_sample_rate` (`16000 Hz`, using `scipy.signal.resample` with `np.interp` fallback), and mixes via `mix_audio_streams()`.
- `_VadChunker` provides RMS voice activity detection with 3-frame pre-roll (`audio_vad_threshold`, `audio_silence_seconds`, `audio_chunk_seconds`) in continuous mode, or buffers until `stop()` in push-to-talk mode.

### `src/stealthapp/ai/base.py` & `src/stealthapp/ai/factory.py`
- `base.py` defines `AIEngine`, `Transcriber`, and `OCRScanner` Qt interfaces plus `estimate_message_chars()` and `trim_messages_to_budget()` (keeping the system prompt at index `0` while dropping oldest turns beyond `max_context_chars`).
- `factory.py` provides `AIEngineFactory` (`ollama` / `openai_compat`, `whisper`, `tesseract`, with safe fallbacks on unknown keys).

### `src/stealthapp/ai/ollama_client.py` & `src/stealthapp/ai/openai_compat_client.py`
- `OllamaClient(AIEngine)` streams NDJSON from `{ollama_base_url}/api/chat` via `httpx`, supporting `images` (base64 PNGs), `cancel()`, `ollama_temperature`, and `/api/tags` pings.
- `OpenAICompatClient(AIEngine)` streams SSE via `parse_sse_line()` from `{openai_base_url}/v1/chat/completions` with optional `Authorization: Bearer` header, multimodal `image_url` payloads, `cancel()`, and `/v1/models` pings.

### `src/stealthapp/ai/ocr_worker.py`
- `OCRWorker(OCRScanner)` serializes `QPixmap` to PNG bytes on the calling thread and runs `pytesseract.image_to_string()` inside a daemon `threading.Thread`.
- `_is_blank_image()` rejects uniform bright/dark captures (`std_dev < 15` and `mean > 240 or mean < 15`).

### `src/stealthapp/ai/transcript.py` & `src/stealthapp/ai/_transcription_process.py`
- `TranscriptionWorker(Transcriber)` isolates `faster-whisper` in a child process speaking JSON lines over stdin/stdout (`load`, `transcribe`, `quit`), validating PCM chunks (`_validate_audio`), tracking round-trip latency, and optionally appending timestamped lines to `transcripts.txt` when `debug=True`.
- `_transcription_process.py` loads `WhisperModel` with `whisper_device` and `whisper_compute_type` and falls back to `device="cpu", compute_type="int8"` on load or lazy first-inference errors.

---

## Widget Modules

- **`widgets/header_bar.py` (`HeaderBar`)**: Title bar emitting `minimize_clicked` (`─`) and `close_clicked` (`✕`).
- **`widgets/audio_widget.py` (`AudioWidget`, `_VUMeter`)**: Source selector (`Mic`/`System`/`Both`), `VAD` toggle, mic & WASAPI loopback dropdowns, deferred model loading on first start, and `text_transcribed(str)`.
- **`widgets/vision_widget.py` (`VisionWidget`)**: Silent Win32 `_print_window_to_pil()` (`PW_RENDERFULLCONTENT` + `std_dev < 15` guard, `ImageGrab`/`grabWindow` fallback), **Chrome** / **Teams** / **Screen** / **Snip** buttons, **OCR** / **VLM** mode toggle, privacy-guarded `last_capture.png` (`debug=True`), `text_extracted(str)`, `image_captured(bytes)`, and `snip_requested()`.
- **`widgets/snip_overlay.py` (`SnipOverlay`)**: Fullscreen translucent drag-to-select overlay emitting `region_captured(bytes)` (minimum `5x5` px) or `cancelled()`.
- **`widgets/ollama_widget.py` (`OllamaWidget`, `_Bubble`, `_ModelFetcher`)**: Preset & async model pickers (`_MODEL_DESCRIPTIONS` exact + base-tag lookup), throttled (`150 ms`) Markdown + Pygments (`monokai`) `QTextBrowser` bubbles with **Copy** and **Copy Code** buttons, `max_chat_messages` UI bubble cap, and `receive_transcription`, `receive_ocr`, and `receive_image` slots.

---

## Packaging, Dependencies & Tests

- **Runtime (`pyproject.toml`)**: `PyQt6`, `watchdog`, `sounddevice`, `numpy`, `scipy`, `faster-whisper`, `httpx`, `av`, `typing-extensions`, `pytesseract`, `pillow`, `markdown`, `Pygments`, `PyAudioWPatch` (Windows), `pyobjc-framework-Cocoa` (macOS).
- **Dev (`[project.optional-dependencies].dev`)**: `ruff`, `pyinstaller`, `pytest`.
- **Standalone Build (`stealthapp.spec`)**: PyInstaller windowed bundle (`dist/StealthApp/StealthApp.exe`) bundling `faster_whisper`, `ctranslate2`, `config.example.json`, and filtering stale PyQt6 MSVC runtime DLLs.
- **Tests (`tests/`)**: Automated `pytest` unit suite running with `QT_QPA_PLATFORM=offscreen` across CLI, core utilities, config, factory, AI clients, OCR worker, audio/vision, overlay/preflight, transcription protocol, and widgets.
