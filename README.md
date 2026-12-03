# StealthApp (StealthAssistant)

**StealthApp** is a transparent, always-on-top, screen-capture-excluded desktop AI assistant built with PyQt6. It combines **on-screen OCR** (Tesseract), **local voice transcription** (`faster-whisper`), and **streaming local LLM chat** ([Ollama](https://ollama.com/)) inside a discreet HUD overlay that remains invisible to screen-sharing and recording software—with all audio, screenshots, and prompts processed entirely on your machine.

<p align="center">
  <img src="https://github.com/user-attachments/assets/6992cfde-910d-4c52-bae0-e30df7436261" width="700" alt="StealthAssistant overlay captured externally" />
</p>
<p align="center"><em>Captured using an external device — the overlay remains excluded from OS screen capture.</em></p>

---

## What It Is

Standard AI assistants and browser chats steal window focus, clutter your taskbar, and show up whenever you share your screen or record your desktop. **StealthApp** solves that by running as a frameless, semi-transparent desktop overlay (`StealthAssistant`) that:

1. **Stays invisible to capture tools** (OBS, Discord, Zoom, Microsoft Teams, screen recorders) via OS-level display affinity APIs.
2. **Stays out of your way** by letting mouse clicks pass straight through to underlying apps until you hold `ALT` to interact with it.
3. **Sees and hears on demand** by extracting text from Chrome, Microsoft Teams, or your full screen and transcribing microphone input locally, then piping either directly into your local Ollama model.

### How Everything Connects

```mermaid
flowchart LR
    subgraph Overlay["OverlayWindow (Capture-Excluded & Click-Through)"]
        HB["HeaderBar<br/>Hide / Quit"]
        AW["AudioWidget<br/>VU Meter · Mic Selector"]
        VW["VisionWidget<br/>Chrome · Teams · Screen"]
        OW["OllamaWidget<br/>Model Picker · Streaming Chat"]
    end

    MIC["Microphone Input"] -->|"Native Rate → 16 kHz PCM"| AR["AudioRecorder"]
    AR -->|"chunk_ready"| TW["TranscriptionWorker"]
    TW <-->|"JSON lines (stdin/stdout)"| SUB["Isolated Subprocess<br/>faster-whisper (CPU int8)"]
    TW -->|"text_ready"| AW
    AW -->|"text_transcribed"| OW

    WIN["Target Window / Screen"] -->|"ImageGrab / grabWindow"| VW
    VW -->|"PNG bytes"| OCR["OCRWorker (QThread)<br/>pytesseract"]
    OCR -->|"text_extracted"| OW

    OW <-->|"HTTP Streaming (/api/chat, /api/tags)"| OLLAMA["Local Ollama Server<br/>localhost:11434"]
```

---

## Features & Why They Exist

### 1. OS-Level Screen-Capture Exclusion
- **What it does**: Marks the overlay window as non-capturable immediately after startup (`src/stealthapp/core/capture_exclusion.py`):
  - **Windows**: Calls `SetWindowDisplayAffinity(hwnd, WDA_EXCLUDEFROMCAPTURE)` (`0x00000011`).
  - **macOS**: Sets `NSWindow.sharingType = NSWindowSharingNone` via PyObjC (`pyobjc-framework-Cocoa`).
  - **Linux**: Sets `_NET_WM_BYPASS_COMPOSITOR` on X11 (best-effort via `python-xlib`) and logs KWin window-rule instructions for KDE/Wayland users.
- **Why it is there**: Software like OBS, Zoom, Teams, and Discord captures the desktop compositor frame. Without OS-level exclusion, an always-on-top assistant would appear in shared screens and recordings. Setting display affinity at the window-manager level ensures only your physical monitor displays the overlay.

### 2. Zero-Flicker Click-Through & Hold-`ALT` Interactivity
- **What it does** (`src/stealthapp/core/overlay_window.py`):
  - Launches frameless, always-on-top, translucent (`WA_TranslucentBackground`), and hidden from the taskbar (`Qt.WindowType.Tool`).
  - Starts in **pass-through mode** using Win32 extended styles `WS_EX_LAYERED | WS_EX_TRANSPARENT`.
  - Polls the Windows `ALT` key (`VK_MENU`) every `50 ms` via `GetAsyncKeyState`: holding `ALT` removes `WS_EX_TRANSPARENT` and turns the hint bar green so you can click buttons, type, scroll, or select text; releasing `ALT` restores pass-through immediately.
  - Registers a global `Ctrl+H` hotkey (`RegisterHotKey` on a dedicated `WM_HOTKEY` thread) to toggle visibility anytime, plus `Ctrl+Drag` to move the overlay and persist `overlay_x` / `overlay_y` in `config.json`.
- **Why it is there**:
  - **Why Win32 `SetWindowLongPtrW` instead of Qt's `WindowTransparentForInput`?** Toggling Qt's transparent-input flag forces Qt to re-show the window, producing noticeable flicker. Flipping `WS_EX_TRANSPARENT` directly at the Win32 layer is instantaneous and zero-flicker.
  - **Why global key polling & `RegisterHotKey`?** While in pass-through mode or working inside another/fullscreen application, that external app owns keyboard focus, so Qt never receives key press/release events. System-level polling and `WM_HOTKEY` guarantee `ALT` and `Ctrl+H` work regardless of which window is focused.
  - **Why `Qt.WindowType.Tool`?** Prevents the overlay from appearing as a separate window in the Windows taskbar or `Alt+Tab` switcher.

### 3. Targeted Window Capture & Background OCR
- **What it does** (`src/stealthapp/widgets/vision_widget.py`, `src/stealthapp/ai/ocr_worker.py`):
  - Provides one-click **Capture Chrome**, **Capture Teams**, and **Capture Screen** buttons.
  - For Chrome/Teams on Windows: locates the visible target window (`EnumWindows`), saves the currently active foreground `HWND`, brings the target window forward briefly (`0.3 s`) to ensure a fresh render, captures its bounding box, and immediately restores focus to your previous window.
  - Uses a multi-stage capture pipeline (`PIL.ImageGrab.grab` → `QScreen.grabWindow(hwnd)` → full-screen grab + crop) and saves a debug copy to `last_capture.png`.
  - Rejects empty/uniform captures (`std_dev < 15` with extreme brightness/darkness), extracts text asynchronously via `pytesseract` in a background thread, prepends `ollama_ocr_prompt`, and dispatches the result directly to Ollama.
- **Why it is there**:
  - **Why targeted window buttons with focus restore?** Capturing the full desktop picks up sidebars, desktop icons, and unrelated text that degrade OCR quality. Targeting a specific browser or meeting window—and restoring your previous window focus automatically—captures clean text without making you manually crop or switch windows.
  - **Why the 3-step capture fallback?** Hardware-accelerated Chromium/Electron windows (Chrome, Teams) frequently return blank frames from Qt's `grabWindow(hwnd)` on Windows. Trying `ImageGrab` first and falling back to full-screen crop prevents silent capture failures.
  - **Why blank-image detection and a structured `ollama_ocr_prompt`?** Stops garbage/empty screenshots from wasting inference time, and instructs the local LLM to clean OCR noise, restate the question clearly, state assumptions, and reason step-by-step.
  - **Why serialize to PNG bytes in a worker thread?** `QPixmap` objects are not safe across threads; converting to PNG bytes lets Tesseract run off the GUI thread so the overlay stays responsive.

### 4. Isolated Microphone Capture & Local Whisper Transcription
- **What it does** (`src/stealthapp/widgets/audio_widget.py`, `src/stealthapp/audio/recorder.py`, `src/stealthapp/ai/transcript.py`, `src/stealthapp/ai/_transcription_process.py`):
  - Includes a live 20-bar color-coded **VU meter** (green → yellow → red with smooth decay), **Start Mic** / **Stop Mic** toggle, and an input **Device dropdown + refresh (`⟳`)** button showing available microphones, default device, and sample rates.
  - Captures mono audio at the selected device's native sample rate while active, resamples to `16 kHz` (using `scipy.signal.resample` with a linear-interpolation fallback) when you stop recording, and sends 16-bit PCM chunks via base64 JSON lines to a separate child subprocess (`_transcription_process.py`) running `faster-whisper` (`device="cpu"`, `compute_type="int8"`, `vad_filter=True`, `beam_size=5`, `best_of=5`, configurable `whisper_initial_prompt`).
  - Automatically appends the transcribed text to the Ollama chat input and submits it.
  - If `audio_enabled` is `false` (or until clicked), Whisper model loading is deferred until you press **Start Mic**. When `debug: true`, timestamps and transcripts are also appended to `transcripts.txt`.
- **Why it is there**:
  - **Why run `faster-whisper` in a child subprocess?** Native ML/CTranslate2 libraries are memory-heavy and can experience native segfaults or stall the Python GIL. Isolating Whisper behind a `stdin`/`stdout` JSON protocol keeps the PyQt6 UI responsive and prevents an audio/model crash from taking down the entire overlay.
  - **Why record at native device rate and resample afterward?** Many Windows microphones and Bluetooth headsets reject `16 kHz` streams or produce distorted audio if forced out of their native sample rate. Recording natively and downsampling afterward ensures reliable capture while still feeding Whisper the `16 kHz` audio it expects.
  - **Why deferred model loading & `vad_filter=True`?** Deferring startup loading saves RAM and startup time when you only need screen OCR or text chat, while VAD filtering strips dead silence and `whisper_initial_prompt` improves recognition of your accent or domain vocabulary.
  - **Why include a live VU meter and device selector?** Lets you verify your microphone is picking up audio before speaking without opening system sound settings.

### 5. Local Streaming LLM Chat & Dynamic Model Switching
- **What it does** (`src/stealthapp/widgets/ollama_widget.py`, `src/stealthapp/ai/ollama_client.py`):
  - Streams responses token-by-token from your local Ollama server (`/api/chat`) into mouse-selectable chat bubbles while preserving multi-turn conversation history.
  - Fetches installed local models asynchronously on startup via `GET /api/tags`, populates a live model selector dropdown with brief model descriptions (`llama3`, `codellama`, `mistral`, `mixtral`, `gemma`, `phi3`, `qwen`, `deepseek-coder`, `neural-chat`, `orca-mini`, etc.), and persists changes to `config.json`.
  - Shows real-time Ollama connectivity via a status dot (green = `ready`, yellow = `thinking`, red = `offline`) and includes a `✕ clear` button to reset chat history.
- **Why it is there**:
  - **Why stream tokens incrementally?** Reading words as they generate drastically reduces perceived latency when referencing the overlay in real time.
  - **Why live `/api/tags` discovery and model switching?** Different moments need different models—e.g., a fast small model (`phi3:mini`, `mistral`) for spoken Q&A versus a code/reasoning model (`codellama`, `llama3`) for OCR problems. Switching models automatically clears prior history so prompts don't bleed across contexts.
  - **Why Ollama exclusively?** Keeps 100% of your screen captures, voice transcripts, and queries off the cloud with zero API keys or subscription dependencies.

### 6. Modular AI Engine Factory
- **What it does** (`src/stealthapp/ai/base.py`, `src/stealthapp/ai/factory.py`):
  - Abstracts LLM chat (`AIEngine`), speech-to-text (`Transcriber`), and OCR (`OCRScanner`) behind Qt-signal base interfaces instantiated via `AIEngineFactory` using config keys (`ai_engine`, `transcriber_engine`, `ocr_engine`).
- **Why it is there**: Separates UI widgets from inference implementations so new local or external engines can be plugged in without rewriting widget code.

### 7. Detached CLI Launcher, Rotating Logs & Crash Diagnostics
- **What it does** (`src/stealthapp/__main__.py`, `src/stealthapp/app.py`, `src/stealthapp/core/logger.py`):
  - Provides `stealthapp start [--foreground]`, `stealthapp stop`, and `stealthapp status` commands with PID tracking in `~/.stealthapp/stealthapp.pid`.
  - On Windows, background `start` launches `pythonw.exe` with `DETACHED_PROCESS | CREATE_NO_WINDOW`.
  - Logs daily rotating files to `logs/YYYY-MM-DD.log` (30-day retention) and registers native `faulthandler` signals (`SIGSEGV`, `SIGABRT`, `SIGFPE`, `SIGILL`) plus `sys.excepthook` / `threading.excepthook` to write crashes to `crash.log`.
- **Why it is there**: Running via a normal terminal leaves a visible console window in your taskbar and screen shares. Running detached through `pythonw.exe` keeps the process completely hidden during normal use while `logs/` and `crash.log` (plus `--foreground`) preserve full diagnostics when debugging native libraries or drivers.

---

## Platform Support

| Capability | Windows | macOS | Linux |
| :--- | :--- | :--- | :--- |
| **Overlay UI (PyQt6)** | Supported | Supported | Supported |
| **Capture Exclusion** | `WDA_EXCLUDEFROMCAPTURE` | `NSWindowSharingNone` (`pyobjc-framework-Cocoa`) | Best-effort X11 `_NET_WM_BYPASS_COMPOSITOR` / KWin rule |
| **Click-Through & `ALT` Polling** | `WS_EX_TRANSPARENT` + 50 ms `GetAsyncKeyState` | Not active (Win32-specific) | Not active (Win32-specific) |
| **Global `Ctrl+H` Hotkey** | System-wide (`RegisterHotKey`) | In-app shortcut (`QShortcut`) | In-app shortcut (`QShortcut`) |
| **Vision Capture** | Chrome, Teams, Full Screen | Full Screen (`grabWindow(0)`) | Full Screen (`grabWindow(0)`) |
| **Audio + Whisper + Ollama** | Supported | Supported | Supported |
| **CLI (`start`/`stop`/`status`)** | Supported (`pythonw.exe` + PID) | Direct launch (`python -m stealthapp.app`) | Direct launch (`python -m stealthapp.app`) |

---

## Controls & Usage

| Input / Control | Action |
| :--- | :--- |
| **Hold `ALT`** | Enter **Interactive Mode** (overlay accepts clicks, typing, scrolling, and text selection) |
| **Release `ALT`** | Return to **Pass-Through Mode** (mouse events fall through to apps underneath) |
| **`Ctrl + Drag`** | Reposition the overlay window and save coordinates to `config.json` |
| **`Ctrl + H`** | Toggle overlay visibility (Hide / Show) |
| **Header `─` / `✕`** | Hide overlay / Cleanly exit application |
| **Start Mic / Stop Mic** | Hold/toggle recording on the selected input device; clicking **Stop Mic** resamples audio to `16 kHz`, transcribes via `faster-whisper`, and sends the text to Ollama |
| **Capture Chrome / Teams / Screen** | Grabs the target window (or full screen), runs Tesseract OCR, wraps text in `ollama_ocr_prompt`, and streams an AI response |
| **Model Dropdown / `✕ clear`** | Switch the active Ollama model (persisted to `config.json`) or clear chat history |

---

## Installation

### 1. Prerequisites
- **Python 3.11+** added to your `PATH`
- **Tesseract OCR** (required for Vision OCR):
  - **Windows**: [UB Mannheim Installer](https://github.com/UB-Mannheim/tesseract/wiki) or `choco install tesseract`
  - **macOS**: `brew install tesseract`
  - **Linux**: `sudo apt install tesseract-ocr`
- **Ollama**: [Install Ollama](https://ollama.com/), start the server, and pull at least one model:
  ```bash
  ollama serve
  ollama pull llama3
  ```

### 2. Setup

Clone the repository and run the setup script for your OS (creates `.venv`, installs `stealthapp` in editable mode, and copies `config.example.json` to `config.json` if missing):

#### Windows (PowerShell)
```powershell
git clone https://github.com/sarathithikkatt/StealthApp.git
cd StealthApp
.\setup.bat
```

#### macOS / Linux (Bash)
```bash
git clone https://github.com/sarathithikkatt/StealthApp.git
cd StealthApp
chmod +x setup.sh
./setup.sh
```

#### Manual Installation
```bash
python -m venv .venv
# Activate .venv, then:
pip install -e .
cp config.example.json config.json
```

---

## Running StealthApp

First activate the virtual environment:

- **Windows (PowerShell)**:
  ```powershell
  .venv\Scripts\Activate.ps1
  ```
- **macOS / Linux**:
  ```bash
  source .venv/bin/activate
  ```

### CLI Management (Windows)

```powershell
# Start detached in the background (uses pythonw.exe — no console window)
stealthapp start
# or: python -m stealthapp start

# Start in the foreground with live console logs
stealthapp start --foreground

# Check whether the background process is running
stealthapp status

# Stop the background process
stealthapp stop
```

### Direct Launch (All Platforms / Debugging)

```bash
python -m stealthapp.app
```

> **Note**: The app reads `config.json` and writes `logs/` / `crash.log` relative to `STEALTHAPP_DIR` if set, or the current working directory otherwise.

---

## Configuration (`config.json`)

On setup, `config.example.json` is copied to `config.json` (git-ignored). If `config.json` does not exist when the app starts, `Config` auto-generates one from `DEFAULTS` in `src/stealthapp/core/config.py`—seeding from `config.example.json` is recommended because it includes full default prompt templates.

| Key | Default (`config.example.json` / `config.py`) | Description |
| :--- | :--- | :--- |
| `overlay_x`, `overlay_y` | `20`, `20` | Overlay top-left screen coordinates (auto-saved on `Ctrl+Drag`) |
| `overlay_width`, `overlay_height` | `440`, `750` | Initial overlay dimensions in pixels |
| `opacity` | `0.93` | Window opacity (`0.0` – `1.0`) |
| `max_chat_messages` | `60` | Configured chat message cap |
| `ai_engine` | `"ollama"` | AI backend identifier used by `AIEngineFactory` |
| `transcriber_engine` | `"whisper"` | Speech-to-text backend identifier |
| `ocr_engine` | `"tesseract"` | OCR backend identifier |
| `audio_enabled` | `true` (example) / `false` (code default) | Auto-loads Whisper and starts microphone recording on launch when `true` |
| `audio_device_index` | `null` | SoundDevice input index (`null` selects system default; updated via UI dropdown) |
| `audio_sample_rate` | `16000` | Target sample rate in Hz sent to Whisper |
| `audio_auto_resample` | `true` | Automatically resamples from the microphone's native rate to `audio_sample_rate` |
| `audio_chunk_seconds` | `5` | Configured audio chunk duration parameter |
| `whisper_model` | `"base"` | `faster-whisper` model size passed on load (e.g., `tiny`, `base`, `small`, `medium`) |
| `whisper_initial_prompt` | `"This is a conversation in Indian English."` | Bias prompt passed to `faster-whisper` for context/accent accuracy |
| `ollama_enabled` | `true` | Ping Ollama on startup when `true` |
| `ollama_base_url` | `"http://localhost:11434"` | Base URL for the local Ollama API |
| `ollama_model` | `"llama3"` | Active Ollama model (auto-updated when changed in the UI dropdown) |
| `ollama_system_prompt` | `"You are a helpful assistant..."` | System prompt prepended to every Ollama `/api/chat` call |
| `ollama_ocr_prompt` | *(Structured analysis prompt)* | Prefix added ahead of OCR text before sending to Ollama |
| `debug` | `false` | Enables appending timestamped Whisper transcripts to `transcripts.txt` |

---

## Project Structure

```text
StealthApp/
├── config.example.json                  # Recommended starter configuration
├── pyproject.toml                       # Package metadata, dependencies, CLI entrypoint
├── setup.bat / setup.sh                 # Venv creation, editable install, config bootstrap
├── README.md                            # Project overview, features, rationale, and guide
├── DOCUMENTATION.md                     # Technical module notes
└── src/stealthapp/
    ├── __main__.py                      # CLI (`start`, `stop`, `status`, `--foreground`)
    ├── app.py                           # QApplication bootstrap, faulthandler & excepthook setup
    ├── core/
    │   ├── capture_exclusion.py         # OS-level display exclusion (Win32 / macOS / X11)
    │   ├── config.py                    # JSON config loading, defaults merge, auto-save
    │   ├── logger.py                    # Stdout + midnight-rotating `logs/YYYY-MM-DD.log`
    │   └── overlay_window.py            # Frameless HUD, WS_EX_TRANSPARENT, ALT polling, Ctrl+H
    ├── audio/
    │   └── recorder.py                  # SoundDevice input capture, VU RMS level, resampling
    ├── ai/
    │   ├── base.py                      # Abstract Qt interfaces (AIEngine, Transcriber, OCRScanner)
    │   ├── factory.py                   # AIEngineFactory for instantiating engines from config
    │   ├── ollama_client.py             # Streaming httpx client for Ollama `/api/chat` & `/api/tags`
    │   ├── ocr_worker.py                # Threaded pytesseract OCR + blank-frame guard
    │   ├── transcript.py                # Subprocess manager for isolated Whisper transcription
    │   └── _transcription_process.py    # Isolated child worker running `faster-whisper`
    └── widgets/
        ├── header_bar.py                # Title bar with hide (`─`) and exit (`✕`) buttons
        ├── audio_widget.py              # VU meter, mic selector, Start/Stop Mic controls
        ├── vision_widget.py             # Chrome, Teams, and Screen capture + OCR wiring
        └── ollama_widget.py             # Model picker, status indicator, streaming chat bubbles
```

---

## Troubleshooting & Diagnostics

- **Overlay won't take clicks**: Hold `ALT` until the bottom hint turns green (`Interactive`). On non-Windows platforms, Win32 pass-through is inactive so clicks work normally.
- **Capture Chrome / Teams reports window not found**: Ensure a visible top-level window title contains `"google chrome"` or `"microsoft teams"` (not minimized to tray), or use **Capture Screen**.
- **OCR errors (`TesseractNotFoundError` or blank image)**: Verify `tesseract --version` works in your terminal and inspect `last_capture.png` in the project directory to confirm the grabbed region isn't blank.
- **Ollama status dot is red (`offline`)**: Confirm `ollama serve` is running at `ollama_base_url` (`http://localhost:11434`) and that at least one model is installed (`ollama list`).
- **Logs & crash inspection**:
  - Runtime logs: `logs/YYYY-MM-DD.log` (or run `stealthapp start --foreground`)
  - Native segfaults & unhandled exceptions: `crash.log`
  - PID file (if `start` says `already running` unexpectedly): `~/.stealthapp/stealthapp.pid`

---

## Contributing

1. Clone the repository and run `.\setup.bat` (Windows) or `./setup.sh` (macOS/Linux).
2. Install dev tools if needed (`pip install -e ".[dev]"` for `ruff` and `pyinstaller`).
3. Run in foreground for live log output: `python -m stealthapp start --foreground` (or `python -m stealthapp.app`).

---

## License

MIT License
