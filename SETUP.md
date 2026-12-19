# StealthApp Setup Instructions

This guide covers full installation, OS prerequisites, first-run configuration, running via the CLI, building a standalone Windows `.exe`, and verifying your environment.

---

## 1. Prerequisites

### Python
- **Python 3.11 or newer** (tested on Python 3.13) with `pip` and `venv` available on your `PATH`.

### Tesseract OCR *(required for `ocr` vision mode; optional for `vlm` mode)*
- **Windows**: Install via the [UB Mannheim Tesseract Installer](https://github.com/UB-Mannheim/tesseract/wiki) or `choco install tesseract`, and ensure the install folder (e.g. `C:\Program Files\Tesseract-OCR`) is in your system `PATH`.
- **macOS**:
  ```bash
  brew install tesseract
  ```
- **Linux (Debian/Ubuntu)**:
  ```bash
  sudo apt update && sudo apt install -y tesseract-ocr
  ```
Verify installation:
```bash
tesseract --version
```

### AI Backend *(choose Ollama or an OpenAI-compatible server)*
- **Option A — Local Ollama (default)**:
  1. Install [Ollama](https://ollama.com/).
  2. Start the server and pull a chat model (and optionally a vision model for `VLM` mode):
     ```bash
     ollama serve
     ollama pull llama3
     # Optional for VLM screenshot analysis:
     ollama pull llama3.2-vision
     ```
- **Option B — OpenAI-Compatible Endpoint** (LM Studio, vLLM, Groq, OpenRouter, etc.):
  Set `"ai_engine": "openai_compat"`, `"openai_base_url"`, `"openai_api_key"` (if required), and `"openai_model"` in `config.json` (see [First-Run Configuration](#4-first-run-configuration-configjson)).

### Audio & GPU Notes
- **Windows System Audio (`System` / `Both`)**: Uses `PyAudioWPatch` WASAPI loopback (installed automatically on Windows via `pyproject.toml`), requiring no virtual audio cable.
- **Linux Audio**: `sounddevice` uses PortAudio; if your distribution does not bundle it, install `libportaudio2` / `portaudio19-dev` (e.g. `sudo apt install -y libportaudio2`).
- **Whisper Acceleration (`faster-whisper`)**: Defaults to `"whisper_device": "auto"` and `"whisper_compute_type": "auto"`. If CUDA/cuDNN is unavailable at load or first inference, StealthApp automatically falls back to `device="cpu", compute_type="int8"`.

### OS Permissions & Compositor Notes
- **macOS**: Grant your terminal / Python runtime **Screen Recording** (for screen/snip capture) and **Accessibility / Input Monitoring** (for global `Option`-key `NSEvent` interaction detection) under *System Settings → Privacy & Security*.
- **Linux**: X11 sets `_NET_WM_BYPASS_COMPOSITOR` best-effort (`python-xlib` optional). On KDE Plasma / Wayland, add a Window Rule for `StealthApp` under *Settings → Window Rules* if you want compositor-level capture rules.

---

## 2. Option A: Automated Setup (Recommended)

Clone the repository and run the setup script for your platform. Both scripts create `.venv`, install `stealthapp` in editable mode, create `config.json` from `config.example.json` if missing, and check for `tesseract` and `ollama` in `PATH`.

### Windows (PowerShell or CMD)
```powershell
git clone https://github.com/sarathithikkatt/StealthApp.git
cd StealthApp
.\setup.bat
```
Include `--dev` to also install `pytest`, `ruff`, and `pyinstaller`:
```powershell
.\setup.bat --dev
```

### macOS / Linux (Bash)
```bash
git clone https://github.com/sarathithikkatt/StealthApp.git
cd StealthApp
chmod +x setup.sh
./setup.sh
```
Include `--dev` for test, lint, and packaging tools:
```bash
./setup.sh --dev
```

---

## 3. Option B: Manual Setup

### Windows (PowerShell)
> **Note**: If PowerShell blocks script activation, run once:
> `Set-ExecutionPolicy -Scope CurrentUser RemoteSigned`

```powershell
git clone https://github.com/sarathithikkatt/StealthApp.git
cd StealthApp
python -m venv .venv
.\.venv\Scripts\Activate.ps1
python -m pip install --upgrade pip
pip install -e .
# Optional dev dependencies (pytest, ruff, pyinstaller):
# pip install -e ".[dev]"
Copy-Item config.example.json config.json
```

*(In Windows Command Prompt, activate with `.venv\Scripts\activate.bat` and copy with `copy config.example.json config.json`.)*

### macOS / Linux (Bash)
```bash
git clone https://github.com/sarathithikkatt/StealthApp.git
cd StealthApp
python3 -m venv .venv
source .venv/bin/activate
python -m pip install --upgrade pip
pip install -e .
# Optional dev dependencies (pytest, ruff, pyinstaller):
# pip install -e ".[dev]"
cp config.example.json config.json
```

---

## 4. First-Run Configuration (`config.json`)

On launch, `Config` loads `config.json` (git-ignored) and merges any missing keys from `DEFAULTS` in `src/stealthapp/core/config.py`. Common starting profiles:

### Local Ollama + OCR (Default)
```json
{
  "ai_engine": "ollama",
  "ollama_base_url": "http://localhost:11434",
  "ollama_model": "llama3",
  "vision_mode": "ocr"
}
```

### Multimodal Vision LLM (`VLM` Mode)
```json
{
  "ai_engine": "ollama",
  "vision_mode": "vlm",
  "ollama_vision_model": "llama3.2-vision"
}
```

### OpenAI-Compatible Server (LM Studio, vLLM, Groq, OpenRouter)
```json
{
  "ai_engine": "openai_compat",
  "openai_base_url": "http://localhost:1234",
  "openai_api_key": "",
  "openai_model": "gpt-4o-mini"
}
```

### Live Meeting Transcription (`Mic` + Windows WASAPI Loopback)
```json
{
  "audio_source_mode": "both",
  "audio_continuous_mode": true,
  "whisper_model": "base",
  "whisper_device": "auto",
  "whisper_compute_type": "auto"
}
```

---

## 5. Launching & Managing StealthApp

Activate `.venv` first (`.venv\Scripts\Activate.ps1` on Windows or `source .venv/bin/activate` on macOS/Linux):

```bash
# Start detached in the background (pythonw.exe on Windows, detached session on macOS/Linux)
stealthapp start

# Start in the foreground with live console logs
stealthapp start --foreground

# Check whether the background instance is alive
stealthapp status

# Stop the background instance
stealthapp stop
```

You can also run the GUI entrypoint directly:
```bash
python -m stealthapp.app
```

> **Working Directory Override**: Set `STEALTHAPP_DIR` to point StealthApp at a specific directory for `config.json`, `logs/`, and `crash.log`.

---

## 6. Standalone Windows Build (PyInstaller)

To bundle `StealthApp.exe` with `faster_whisper`, `ctranslate2`, and `config.example.json`:

```powershell
.\.venv\Scripts\Activate.ps1
pip install -e ".[dev]"
pyinstaller --noconfirm stealthapp.spec
```

The standalone bundle is written to `dist\StealthApp\StealthApp.exe`. On first launch, if `config.json` does not exist in the working directory (`STEALTHAPP_DIR` or current folder), `StealthApp.exe` copies the bundled `config.example.json` automatically and spawns itself with `--transcription-worker` for Whisper isolation.

---

## 7. Verification & Setup Troubleshooting

Run the automated checks after setup:
```bash
pytest -v tests/
ruff check --select F,B,E9 src tests
```

Check external dependencies directly:
```bash
tesseract --version
ollama list
```

If something fails at runtime:
- **Preflight banner**: Watch the amber banner at the top of the overlay on startup—it reports missing `tesseract` or unreachable AI endpoints.
- **Logs & crash traces**: Inspect `logs/YYYY-MM-DD.log` and `crash.log`, or run `stealthapp start --foreground`.
- **Stale PID file**: If `stealthapp start` says `already running` unexpectedly, run `stealthapp status` or remove `~/.stealthapp/stealthapp.pid`.
- **Overlay pass-through**: Hold `ALT` (`Option` on macOS) for temporary **Green** interaction mode, or press `Ctrl+Shift+I` to toggle **Blue** Interactive Lock.
