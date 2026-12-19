@echo off
setlocal

echo === StealthApp Setup ===
echo.

REM Optional --dev installs pytest, ruff, and pyinstaller alongside runtime deps
set "INSTALL_TARGET=-e ."
if /i "%~1"=="--dev" set "INSTALL_TARGET=-e .[dev]"

REM Find python
where python3.13 >nul 2>&1 && set PY=python3.13 || (
    where python3.12 >nul 2>&1 && set PY=python3.12 || (
        where python3.11 >nul 2>&1 && set PY=python3.11 || (
            where python3 >nul 2>&1 && set PY=python3 || (
                where python >nul 2>&1 && set PY=python || (
                    echo [ERROR] Python not found. Install Python 3.11+ from https://python.org
                    pause & exit /b 1
                )
            )
        )
    )
)

echo [1/4] Using: %PY%
%PY% --version

echo.
echo [2/4] Creating virtual environment...
if exist .venv (
    echo       .venv already exists, skipping.
) else (
    %PY% -m venv .venv
    if errorlevel 1 ( echo [ERROR] venv creation failed. & pause & exit /b 1 )
    echo       Done.
)

echo.
echo [3/4] Activating and installing dependencies (%INSTALL_TARGET%)...
call .venv\Scripts\activate.bat
python -m pip install --upgrade pip -q
pip install %INSTALL_TARGET%
if errorlevel 1 ( echo [ERROR] pip install failed. & pause & exit /b 1 )
echo       Done.

echo.
echo [4/4] Creating default config if missing...
if not exist config.json (
    copy /y config.example.json config.json >nul
    echo       config.json created. Edit it before running.
) else (
    echo       config.json already exists.
)

echo.
echo [Check] External tools in PATH:
where tesseract >nul 2>&1 && (
    echo       [OK] tesseract found
) || (
    echo       [NOTE] tesseract not found in PATH ^(only required for OCR mode; VLM mode works without it^)
)
where ollama >nul 2>&1 && (
    echo       [OK] ollama found
) || (
    echo       [NOTE] ollama not found in PATH ^(skip if using an OpenAI-compatible remote/local server^)
)

echo.
echo ============================================
echo  Setup complete!
echo  Run:  .venv\Scripts\activate
echo        stealthapp start
echo        (or: stealthapp start --foreground)
echo  See SETUP.md for full configuration details.
echo ============================================
pause
