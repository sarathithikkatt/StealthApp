#!/usr/bin/env bash
set -e

echo "=== StealthApp Setup ==="

# Optional --dev installs pytest, ruff, and pyinstaller alongside runtime deps
INSTALL_TARGET=(-e .)
if [[ "${1:-}" == "--dev" ]]; then
    INSTALL_TARGET=(-e ".[dev]")
fi

# Find python
PY=$(command -v python3.13 || command -v python3.12 || command -v python3.11 || command -v python3 || true)
if [[ -z "$PY" ]]; then
    echo "[ERROR] Python 3.11+ not found."
    exit 1
fi
echo "[1/4] Using: $PY ($($PY --version))"

echo "[2/4] Creating virtual environment..."
if [[ -d .venv ]]; then
    echo "      .venv already exists, skipping."
else
    "$PY" -m venv .venv
fi

echo "[3/4] Installing dependencies (${INSTALL_TARGET[*]})..."
# shellcheck source=/dev/null
source .venv/bin/activate
python -m pip install --upgrade pip -q
pip install "${INSTALL_TARGET[@]}"

echo "[4/4] Creating default config if missing..."
if [[ ! -f config.json ]]; then
    cp config.example.json config.json
    echo "      config.json created. Edit it before running."
else
    echo "      config.json already exists."
fi

echo ""
echo "[Check] External tools in PATH:"
if command -v tesseract >/dev/null 2>&1; then
    echo "      [OK] tesseract found"
else
    echo "      [NOTE] tesseract not found in PATH (only required for OCR mode; VLM mode works without it)"
fi
if command -v ollama >/dev/null 2>&1; then
    echo "      [OK] ollama found"
else
    echo "      [NOTE] ollama not found in PATH (skip if using an OpenAI-compatible server)"
fi

echo ""
echo "Setup complete!"
echo "Run:  source .venv/bin/activate && stealthapp start"
echo "      (or: stealthapp start --foreground)"
echo "See SETUP.md for full configuration details."
