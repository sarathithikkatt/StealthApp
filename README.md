# StealthApp (StealthAssistant)

**Version `0.1.6`** · [Setup Guide](SETUP.md) · [Technical Docs](DOCUMENTATION.md) · [Configuration](#configuration-configjson) · [Controls](#controls--usage)

**StealthApp** is a transparent, always-on-top, screen-capture-excluded desktop AI assistant built with PyQt6. It combines **silent window & region capture** (Tesseract OCR or Vision LLMs), **local microphone + WASAPI system audio transcription** (`faster-whisper` with optional GPU acceleration and VAD auto-chunking), and **streaming Markdown LLM chat** ([Ollama](https://ollama.com/) or any OpenAI-compatible server) inside a discreet HUD overlay that remains invisible to screen-sharing and recording software.

<p align="center">
  <img src="https://github.com/user-attachments/assets/6992cfde-910d-4c52-bae0-e30df7436261" width="700" alt="StealthAssistant overlay captured externally" />
</p>
<p align="center"><em>Captured using an external device — the overlay remains excluded from OS screen capture.</em></p>

---

## What It Is

Standard AI assistants and browser chats steal window focus, clutter your taskbar, and show up whenever you share your screen or record your desktop. **StealthApp** solves that by running as a frameless, semi-transparent desktop overlay (`StealthAssistant`) that:

1. **Stays invisible to capture tools** (OBS, Discord, Zoom, Microsoft Teams, screen recorders) via OS-level display affinity APIs.
2. **Stays out of your way** with zero-flicker pass-through mode, hold-`ALT` (or `Option` on macOS) interactivity, a persistent interactive lock toggle (`Ctrl+Shift+I`), on-the-fly opacity (`Ctrl+Wheel`), and corner resizing.
3. **Sees and hears silently on demand** via Win32 `PrintWindow` background capture, fullscreen region snipping (`Ctrl+Shift+S`), OCR or multimodal VLM routing, and mixed microphone + WASAPI system loopback transcription.
4. **Runs locally or against OpenAI-compatible APIs** with persona presets, rolling API context-budget trimming, bounded UI chat history (`max_chat_messages`), syntax-highlighted Markdown bubbles with one-click copy, and an instant panic clear hotkey (`Ctrl+Shift+X`).

### How Everything Connects

```mermaid
flowchart LR
    subgraph Overlay["OverlayWindow (Capture-Excluded & Click-Through)"]
        HB["HeaderBar & Preflight Banner"]
        AW["AudioWidget (Mic / System / Both · VAD · VU Meter)"]
        VW["VisionWidget (Chrome · Teams · Screen · Snip · OCR/VLM)"]
        OW["OllamaWidget (Presets · Model Picker · Markdown Chat)"]
    end

    MIC["Mic & WASAPI Loopback"] -->|"Resample to 16 kHz + Mix + VAD"| AR["AudioRecorder"]
    AR -->|"chunk_ready"| TW["TranscriptionWorker"]
    TW <-->|"JSON lines (stdin/stdout)"| SUB["Isolated Subprocess (faster-whisper auto / CPU int8)"]
    TW -->|"text_ready"| AW
    AW -->|"text_transcribed"| OW

    WIN["Target Window / SnipOverlay"] -->|"PrintWindow / grabWindow"| VW
    VW -->|"OCR mode"| OCR["OCRWorker (pytesseract)"]
    OCR -->|"text_extracted"| OW
    VW -->|"VLM mode (PNG bytes)"| OW

    OW <-->|"HTTP Streaming"| AI["Ollama (/api/chat) or OpenAI-Compat (/v1/chat/completions)"]
```

---

## Features & Why They Exist

### 1. OS-Level Screen-Capture Exclusion
- **What it does** (`src/stealthapp/core/capture_exclusion.py`):
  - **Windows**: Calls `SetWindowDisplayAffinity(hwnd, WDA_EXCLUDEFROMCAPTURE)` (`0x00000011`).
  - **macOS**: Resolves the `NSWindow` from `widget.winId()` via `get_macos_nswindow()` (`objc.objc_object`, with `NSApp.windows()` fallback) and sets `NSWindowSharingNone`.
  - **Linux**: Sets `_NET_WM_BYPASS_COMPOSITOR` on X11 (best-effort via `python-xlib`) and logs KWin window-rule instructions for KDE/Wayland users.
- **Why it is there**: Screen-sharing apps capture the desktop compositor frame. Setting display affinity at the window-manager level ensures only your physical display shows the overlay.

### 2. Zero-Flicker Click-Through, Interactive Lock, Opacity & Resize
- **What it does** (`src/stealthapp/core/overlay_window.py`):
  - Launches frameless, always-on-top, translucent (`WA_TranslucentBackground`), and hidden from the taskbar (`Qt.WindowType.Tool`).
  - **Windows pass-through**: Toggles `WS_EX_LAYERED | WS_EX_TRANSPARENT` via `SetWindowLongPtrW` and polls `VK_MENU` (`ALT`) every `50 ms` via `GetAsyncKeyState`.
  - **macOS pass-through**: Toggles `ns_window.setIgnoresMouseEvents_(enabled)` and listens for `Option` (`NSEventModifierFlagOption`) via `NSEvent` `NSEventMaskFlagsChanged` global/local monitors.
  - **Interactive Lock (`Ctrl+Shift+I`)**: Flips `_interactive_locked` so the overlay stays clickable without holding `ALT`. The bottom hint bar distinguishes **Gray** (Pass-Through), **Green** (Hold-ALT), and **Blue** (Interactive Locked).
  - **Global Win32 hotkeys (`WM_HOTKEY` thread, `QShortcut` on non-Windows)**: `Ctrl+H` (hide/show), `Ctrl+Shift+I` (interactive lock), `Ctrl+Shift+S` (region snip), `Ctrl+Space` with `Alt+M` fallback (push-to-talk), and `Ctrl+Shift+X` (panic clear).
  - **On-the-fly opacity & resize**: `Ctrl + Scroll Wheel` adjusts opacity between `0.30` and `1.0` in `0.05` increments; a bottom-right `QSizeGrip` resizes the overlay and `Ctrl + Drag` repositions it. Geometry and opacity changes are debounce-saved (`500 ms`) to `config.json`.
- **Why it is there**: Win32/Cocoa input-transparency toggles avoid Qt window re-show flicker, global hotkeys work even when another fullscreen app owns focus, and persistent lock/opacity/resize let you tune readability without editing config files.

### 3. Silent Window Capture, Region Snip, Privacy Guard & OCR / VLM
- **What it does** (`src/stealthapp/widgets/vision_widget.py`, `src/stealthapp/widgets/snip_overlay.py`, `src/stealthapp/ai/ocr_worker.py`):
  - **Silent `PrintWindow` capture**: **Chrome**, **Teams**, and **Screen** buttons capture target windows silently in the background via Win32 `PrintWindow(hwnd, hdc, PW_RENDERFULLCONTENT)` (`0x00000002`) without stealing foreground focus or sleeping. Falls back to `PIL.ImageGrab` / `QScreen.grabWindow` only if `PrintWindow` fails or triggers the blank-image guard (`std_dev < 15`).
  - **Region Snip (`Snip` button or `Ctrl+Shift+S`)**: Launches a fullscreen translucent crosshair overlay (`SnipOverlay`) that captures the dragged `QRect` via `QApplication.primaryScreen().grabWindow(0, x, y, w, h)` and routes the PNG bytes into the active OCR/VLM pipeline.
  - **Privacy Guard**: Captured images are never written to disk (`last_capture.png`) unless `"debug": true` is explicitly set in `config.json`.
  - **OCR & VLM modes**: Toggle **OCR** / **VLM** in the Vision header (`vision_mode`: `"ocr"` or `"vlm"`). OCR mode extracts text asynchronously with `pytesseract` + `ollama_ocr_prompt`; VLM mode skips Tesseract and emits `image_captured(bytes)` directly to `OllamaWidget` using `ollama_vision_model` (or OpenAI multimodal `image_url`).
- **Why it is there**: Background `PrintWindow` avoids visibly flashing target windows during a call, `SnipOverlay` lets you isolate just a single code block or diagram, privacy guarding keeps screenshots in memory by default, and VLM mode handles diagrams/math/UI that text OCR misses.

### 4. Microphone + WASAPI System Loopback, VAD Chunking & GPU Whisper
- **What it does** (`src/stealthapp/widgets/audio_widget.py`, `src/stealthapp/audio/recorder.py`, `src/stealthapp/ai/transcript.py`, `src/stealthapp/ai/_transcription_process.py`):
  - **Audio source modes (`Mic`, `System`, `Both`)**:
    - `"mic"`: Captures from the selected microphone via `sounddevice`.
    - `"system"`: Captures desktop/meeting audio on Windows via `PyAudioWPatch` WASAPI loopback (`get_default_wasapi_loopback()` and `get_loopback_device_info_generator()`).
    - `"both"`: Opens microphone and WASAPI loopback streams simultaneously, aligns and resamples both to `16 kHz` (`scipy.signal.resample` with linear interpolation fallback), and mixes with `np.clip((mic_f32 + sys_f32) * 0.5, -1.0, 1.0)`.
  - **VAD auto-chunking & Push-to-Talk**: When **VAD** (`audio_continuous_mode`) is enabled, monitors frame RMS (`audio_vad_threshold`) with 3-frame pre-roll and automatically emits `chunk_ready` after speech followed by `~1.0 s` of silence (`audio_silence_seconds`) or `audio_chunk_seconds` elapsed—no manual stop click needed. Global `Ctrl+Space` (or `Alt+M`) toggles recording anytime.
  - **Isolated Whisper with GPU fallback**: Sends `whisper_device` (`"auto"`) and `whisper_compute_type` (`"auto"`) to `_transcription_process.py`. Wraps `WhisperModel` loading (and lazy first-inference execution) in a `try/except` fallback to `device="cpu", compute_type="int8"` with a warning log if CUDA/cuDNN is unavailable.
- **Why it is there**: Capturing both mic and system audio unlocks live meeting/interview transcription, VAD eliminates manual clicking during long calls, and subprocess isolation + GPU fallback prevent native CTranslate2/CUDA errors from crashing the overlay.

### 5. Streaming Markdown Chat, Presets, Context Budget, OpenAI-Compat & Panic
- **What it does** (`src/stealthapp/widgets/ollama_widget.py`, `src/stealthapp/ai/ollama_client.py`, `src/stealthapp/ai/openai_compat_client.py`, `src/stealthapp/ai/base.py`, `src/stealthapp/ai/factory.py`):
  - **Markdown & Copy buttons**: Renders assistant responses in auto-sizing `QTextBrowser` bubbles using `markdown` + `Pygments` (`monokai` inline highlighting, with `QTextDocument.setMarkdown()` fallback), throttled every `~150 ms` during streaming and finalized on completion. Every assistant bubble includes a top-right **Copy** button (raw Markdown) and **Copy Code** button (extracted fenced code blocks when present).
  - **Prompt & Persona Presets + Model Picker**: Header preset dropdown (`General`, `Coding`, `Meeting Notes`, `Concise`) swaps `ollama_system_prompt` and `ollama_temperature` and clears prior history; async model picker fetches `/api/tags` or `/v1/models` and matches descriptions by exact name or base tag.
  - **Context & UI Window Management**: `trim_messages_to_budget()` enforces `max_context_chars` (`24000` chars / ~6,000 tokens default) on API payloads while keeping the system prompt pinned at index `0`; `max_chat_messages` (`60` default) caps displayed UI bubbles by trimming the oldest turns.
  - **OpenAI-Compatible Backend**: Set `"ai_engine": "openai_compat"` in `config.json` to stream SSE from `{openai_base_url}/v1/chat/completions` (LM Studio, vLLM, Groq, OpenRouter, etc.) with optional Bearer `openai_api_key` and `/v1/models` discovery.
  - **Panic / Quick-Clear (`Ctrl+Shift+X`)**: Immediately hides the overlay and snip window, cancels any active `httpx` stream, stops active recording, and clears chat history.

### 6. Startup Preflight, Standalone Windows Build & Tests
- **What it does** (`src/stealthapp/app.py`, `stealthapp.spec`, `tests/`):
  - **Startup Preflight**: Runs `shutil.which("tesseract")` and an async `GET /api/tags` (or `/v1/models` for `openai_compat`) check on launch and displays a non-blocking dismissible banner in `OverlayWindow` if a dependency is missing or unreachable.
  - **Standalone Packaging (`stealthapp.spec`)**: Bundles `faster_whisper`, `ctranslate2`, and `config.example.json` with `console=False`, intercepts `--transcription-worker` at the top of `app.py` before `QApplication` initialization, and strips PyQt6's older MSVC runtime DLLs so `ctranslate2` executes cleanly when frozen.
  - **Automated Tests (`tests/`)**: Comprehensive `pytest` coverage across CLI lifecycle, core utilities, `Config`, `AIEngineFactory`, `OCRWorker`, `_transcription_process` JSON-lines protocol, audio mixing/VAD, `PrintWindow`/VLM guards, context trimming, SSE parsing, `OverlayWindow` states, UI widgets, and preflight checks.

---

## Platform Support

| Capability | Windows | macOS | Linux |
| :--- | :--- | :--- | :--- |
| **Overlay UI (PyQt6)** | Supported | Supported | Supported |
| **Capture Exclusion** | `WDA_EXCLUDEFROMCAPTURE` | `NSWindowSharingNone` (`pyobjc-framework-Cocoa`) | Best-effort X11 `_NET_WM_BYPASS_COMPOSITOR` / KWin rule |
| **Click-Through & Modifier Hold** | `WS_EX_TRANSPARENT` + 50 ms `ALT` poll | `setIgnoresMouseEvents_` + `NSEvent` `Option` monitor | In-app interaction |
| **Global Hotkeys** | System-wide (`WM_HOTKEY` thread) | In-app shortcuts (`QShortcut`) | In-app shortcuts (`QShortcut`) |
| **Vision Capture** | Silent `PrintWindow` (Chrome/Teams), Full Screen, `SnipOverlay` | Full Screen & `SnipOverlay` (`grabWindow`) | Full Screen & `SnipOverlay` (`grabWindow`) |
| **Audio + Whisper** | Mic (`sounddevice`) + WASAPI Loopback (`PyAudioWPatch`) | Mic (`sounddevice`) + Whisper | Mic (`sounddevice`) + Whisper |
| **LLM Backends** | Ollama & OpenAI-compatible | Ollama & OpenAI-compatible | Ollama & OpenAI-compatible |
| **CLI (`start`/`stop`/`status`)** | Supported (`pythonw.exe` + PID) | Supported (detached process + PID) | Supported (detached process + PID) |

---

## Controls & Usage

| Input / Control | Action |
| :--- | :--- |
| **Hold `ALT` (`Option` on macOS)** | Enter temporary **Interactive Mode** (**Green** hint); releasing returns to **Pass-Through** (**Gray** hint) |
| **`Ctrl + Shift + I`** | Toggle persistent **Interactive Lock** (**Blue** hint) so the overlay stays clickable hands-free |
| **`Ctrl + H`** | Toggle overlay visibility (Hide / Show) |
| **`Ctrl + Shift + S` / `Snip` button** | Launch fullscreen region snip tool and route captured `QRect` to OCR or VLM |
| **`Ctrl + Space` (or `Alt + M`)** | Global Push-to-Talk toggle for audio recording |
| **`Ctrl + Shift + X`** | **Panic Clear** — hide overlay immediately, cancel active AI stream, stop mic, and wipe chat history |
| **`Ctrl + Scroll Wheel`** | Adjust overlay opacity (`0.30` – `1.0` in `0.05` steps, auto-saved) |
| **`Ctrl + Drag` / Bottom-right grip** | Reposition overlay / resize overlay (`500 ms` debounced save to `config.json`) |
| **Header `─` / `✕`** | Hide overlay / Cleanly exit application |
| **Audio `Mic`/`System`/`Both` & `VAD`** | Choose microphone, WASAPI system loopback, or mixed capture; toggle automatic VAD chunking |
| **Vision `OCR` / `VLM` toggle** | Switch between Tesseract OCR (`text_extracted`) and Vision LLM (`image_captured`) |
| **Preset / Model / `Copy` / `✕ clear`** | Switch persona preset, change model, copy Markdown/code from AI bubbles, or clear chat |

---

## Quick Setup

> See **[SETUP.md](SETUP.md)** for full step-by-step installation, OS permissions, backend configuration profiles, standalone `.exe` packaging, and troubleshooting.

### 1. Prerequisites
- **Python 3.11+** on your `PATH`
- **Tesseract OCR** *(for OCR mode)*: [UB Mannheim Windows Installer](https://github.com/UB-Mannheim/tesseract/wiki) / `choco install tesseract` (Windows), `brew install tesseract` (macOS), or `sudo apt install tesseract-ocr` (Linux)
- **Ollama** *(or any OpenAI-compatible server)*:
  ```bash
  ollama serve
  ollama pull llama3
  # Optional for VLM mode:
  ollama pull llama3.2-vision
  ```

### 2. Install

#### Windows (PowerShell)
```powershell
git clone https://github.com/sarathithikkatt/StealthApp.git
cd StealthApp
.\setup.bat            # or .\setup.bat --dev for pytest, ruff, pyinstaller
```

#### macOS / Linux (Bash)
```bash
git clone https://github.com/sarathithikkatt/StealthApp.git
cd StealthApp
chmod +x setup.sh
./setup.sh             # or ./setup.sh --dev for pytest, ruff, pyinstaller
```

#### Manual Install
```bash
python -m venv .venv
# Windows PowerShell: .\.venv\Scripts\Activate.ps1
# macOS / Linux:      source .venv/bin/activate
pip install -e .       # or pip install -e ".[dev]"
cp config.example.json config.json
```

---

## Running & Building

First activate `.venv` (`.venv\Scripts\Activate.ps1` on Windows, `source .venv/bin/activate` on macOS/Linux):

```bash
# Start detached in the background (pythonw.exe on Windows, detached session on macOS/Linux)
stealthapp start
# Start in the foreground with live console logs
stealthapp start --foreground
# Check background status or stop
stealthapp status
stealthapp stop
# Or run the GUI module directly
python -m stealthapp.app
```

> **Note**: The app reads `config.json` and writes `logs/` / `crash.log` relative to `STEALTHAPP_DIR` if set, or the current working directory otherwise.

### Standalone Windows Build (PyInstaller)

```powershell
pip install -e ".[dev]"
pyinstaller --noconfirm stealthapp.spec
```

Outputs a standalone windowed bundle to `dist\StealthApp\StealthApp.exe` (bundling `faster_whisper`, `ctranslate2`, and `config.example.json`, with `--transcription-worker` subprocess support).

### Running Tests & Lint Checks

```bash
pytest -v tests/
ruff check --select F,B,E9 src tests
```

---

## Configuration (`config.json`)

On setup, `config.example.json` is copied to `config.json` (git-ignored). Missing keys are automatically merged with `DEFAULTS` in `src/stealthapp/core/config.py`.

| Key | Default (`config.example.json` / `config.py`) | Description |
| :--- | :--- | :--- |
| `overlay_x`, `overlay_y` | `20`, `20` | Overlay top-left coordinates (saved on `Ctrl+Drag`) |
| `overlay_width`, `overlay_height` | `440`, `750` | Overlay dimensions in pixels (saved on resize grip drag) |
| `opacity` | `0.93` | Window opacity (`0.30` – `1.0`, updated via `Ctrl+Wheel`) |
| `max_chat_messages` | `60` | Maximum chat bubbles kept in the UI (oldest bubbles trimmed when exceeded) |
| `ai_engine` | `"ollama"` | AI backend (`"ollama"` or `"openai_compat"`) |
| `transcriber_engine` | `"whisper"` | Speech-to-text backend identifier |
| `ocr_engine` | `"tesseract"` | OCR backend identifier |
| `vision_mode` | `"ocr"` | Vision pipeline mode (`"ocr"` or `"vlm"`) |
| `ollama_vision_model` | `"llama3.2-vision"` | Model used when `vision_mode` is `"vlm"` |
| `ollama_vlm_prompt` | `"Analyze this screenshot and answer..."` | Default prompt sent alongside images in `"vlm"` mode |
| `audio_enabled` | `false` | Auto-loads Whisper and starts recording on launch when `true` |
| `audio_source_mode` | `"mic"` | Audio source (`"mic"`, `"system"`, or `"both"`) |
| `audio_device_index` | `null` | `sounddevice` mic input index (`null` selects default) |
| `audio_loopback_device_index` | `null` | WASAPI loopback output index on Windows (`null` selects default) |
| `audio_sample_rate` | `16000` | Target sample rate in Hz sent to Whisper |
| `audio_auto_resample` | `true` | Automatically resamples native stream rate to `audio_sample_rate` |
| `audio_chunk_seconds` | `5` | Maximum chunk duration in seconds for continuous VAD recording |
| `audio_continuous_mode` | `true` | Enables automatic RMS VAD speech chunking without manual stop |
| `audio_vad_threshold` | `0.015` | Float32 RMS threshold for speech detection |
| `audio_silence_seconds` | `1.0` | Post-speech silence duration before auto-emitting a chunk |
| `whisper_model` | `"base"` | `faster-whisper` model size (`tiny`, `base`, `small`, `medium`, etc.) |
| `whisper_device` | `"auto"` | CTranslate2 device (`"auto"`, `"cuda"`, `"cpu"`; auto-falls back to `"cpu"`) |
| `whisper_compute_type` | `"auto"` | CTranslate2 precision (`"auto"`, `"float16"`, `"int8"`, etc.; falls back to `"int8"`) |
| `whisper_initial_prompt` | `"This is a conversation in Indian English."` | Bias prompt passed to `faster-whisper` |
| `ollama_enabled` | `true` | Ping Ollama on startup when `true` |
| `ollama_base_url` | `"http://localhost:11434"` | Base URL for local Ollama API |
| `ollama_model` | `"llama3"` | Active Ollama model (auto-saved from dropdown) |
| `ollama_temperature` | `0.3` | Sampling temperature sent to Ollama / OpenAI-compatible backend |
| `max_context_chars` | `24000` | Rolling character budget (~6,000 tokens); trims oldest turns while keeping system prompt pinned |
| `ollama_system_prompt` | `"You are a helpful assistant..."` | System prompt prepended at index `0` |
| `ollama_ocr_prompt` | *(Structured analysis prompt)* | Prefix added ahead of OCR text |
| `openai_base_url` | `"http://localhost:1234"` | Base URL for `"openai_compat"` (LM Studio, vLLM, Groq, OpenRouter) |
| `openai_api_key` | `""` | Optional Bearer token for `"openai_compat"` endpoints |
| `openai_model` | `"gpt-4o-mini"` | Active model for `"openai_compat"` |
| `active_preset` | `"General"` | Active preset name selected in the header preset picker |
| `presets` | `General`, `Coding`, `Meeting Notes`, `Concise` | Maps preset names to `{"system_prompt": ..., "temperature": ...}` |
| `debug` | `false` | Enables saving `last_capture.png` on screen capture and logging transcripts to `transcripts.txt` |

---

## Project Structure

```text
StealthApp/
├── config.example.json                  # Starter configuration with presets and VLM/audio/OpenAI keys
├── pyproject.toml                       # Package metadata (v0.1.6), dependencies, dev tools, CLI entrypoint
├── stealthapp.spec                      # PyInstaller spec for standalone builds (console=False)
├── setup.bat / setup.sh                 # Venv creation, editable install (--dev optional), config & PATH checks
├── README.md                            # Project overview, features, rationale, and quickstart
├── SETUP.md                             # Step-by-step installation, configuration, build, and verification guide
├── DOCUMENTATION.md                     # Technical module notes
├── tests/                               # Automated pytest unit test suite
│   ├── conftest.py                      # Shared offscreen QApplication fixture
│   ├── test_ai_clients.py               # Context budget trimming, AI clients & OpenAI SSE parsing
│   ├── test_audio_and_vision.py         # Stream mixing, VAD, AudioRecorder, PrintWindow, privacy & VLM
│   ├── test_cli.py                      # Cross-platform CLI (start/stop/status) & PID handling
│   ├── test_config.py                   # Default merging, auto-generation, non-dict & UTF-8 persistence
│   ├── test_core_utils.py               # Version sync, logger setup & OS capture exclusion
│   ├── test_factory.py                  # AIEngineFactory instantiation & fallback handling
│   ├── test_ocr_worker.py               # Blank-frame rejection (std_dev < 15) & OCR signals
│   ├── test_overlay_and_preflight.py    # Interactive lock, opacity, panic clear, preflight checks
│   ├── test_transcription_protocol.py   # Subprocess JSON-lines protocol, validation & GPU fallback
│   └── test_widgets_ui.py               # HeaderBar, SnipOverlay, AudioWidget & OllamaWidget UI tests
└── src/stealthapp/
    ├── __init__.py                      # Package version (__version__ = "0.1.6")
    ├── __main__.py                      # CLI (`start`, `stop`, `status`, `--foreground`)
    ├── app.py                           # Entrypoint, --transcription-worker hook, async preflight, crash hooks
    ├── core/
    │   ├── capture_exclusion.py         # OS-level display exclusion + macOS NSWindow lookup
    │   ├── config.py                    # JSON config loading, deep-copied defaults merge, persistence
    │   ├── logger.py                    # Stdout + midnight-rotating `logs/YYYY-MM-DD.log`
    │   └── overlay_window.py            # Frameless HUD, pass-through/lock, WM_HOTKEY, opacity, grip, banner
    ├── audio/
    │   └── recorder.py                  # Mic + WASAPI loopback mixing, resampling, RMS VU & VAD chunker
    ├── ai/
    │   ├── base.py                      # AIEngine/Transcriber/OCRScanner interfaces & context trimming
    │   ├── factory.py                   # AIEngineFactory (`ollama`, `openai_compat`, `whisper`, `tesseract`)
    │   ├── ollama_client.py             # Streaming httpx client for Ollama `/api/chat` (incl. VLM `images`)
    │   ├── openai_compat_client.py      # Streaming SSE httpx client for `/v1/chat/completions`
    │   ├── ocr_worker.py                # Threaded pytesseract OCR + blank-frame guard (`std_dev < 15`)
    │   ├── transcript.py                # Subprocess manager (dev module or frozen `--transcription-worker`)
    │   └── _transcription_process.py    # Isolated worker running `faster-whisper` with CPU int8 fallback
    └── widgets/
        ├── header_bar.py                # Title bar with hide (`─`) and exit (`✕`) buttons
        ├── audio_widget.py              # Source/VAD controls, mic & loopback selectors, VU meter
        ├── vision_widget.py             # Silent PrintWindow capture, OCR/VLM toggle, Snip trigger
        ├── snip_overlay.py              # Fullscreen crosshair drag-to-snip overlay
        └── ollama_widget.py             # Preset & model pickers, Markdown/Pygments bubbles + Copy buttons
```

---

## Troubleshooting & Diagnostics

- **Overlay won't take clicks**: Hold `ALT` (`Option` on macOS) for temporary **Green** mode, or press `Ctrl+Shift+I` to toggle **Blue** Interactive Lock.
- **Capture Chrome / Teams reports window not found**: Ensure a visible top-level window title contains `"google chrome"` or `"microsoft teams"` (not minimized to tray), or use **Screen** / **Snip** (`Ctrl+Shift+S`).
- **OCR errors or blank captures**: Check the startup preflight banner (or `tesseract --version` in terminal). To inspect captured screenshots on disk, temporarily set `"debug": true` in `config.json` so `last_capture.png` is written.
- **Ctrl+Space hotkey unavailable**: If another IME or desktop tool already reserves `Ctrl+Space`, StealthApp automatically falls back to registering `Alt+M` for push-to-talk (logged in `logs/`).
- **AI status dot is red (`offline`) or preflight warning appears**: Verify `ollama serve` is running at `ollama_base_url` (or your OpenAI-compatible server is reachable at `openai_base_url`).
- **Logs & crash inspection**:
  - Runtime logs: `logs/YYYY-MM-DD.log` (or run `stealthapp start --foreground`)
  - Native segfaults & unhandled exceptions: `crash.log`
  - PID file (if `start` says `already running` unexpectedly): `~/.stealthapp/stealthapp.pid`

---

## Contributing

1. Clone the repository and run `.\setup.bat --dev` (Windows) or `./setup.sh --dev` (macOS/Linux) — see [SETUP.md](SETUP.md).
2. Run tests and checks before opening a PR: `pytest -v tests/` and `ruff check --select F,B,E9 src tests`.

---

## License

MIT License
