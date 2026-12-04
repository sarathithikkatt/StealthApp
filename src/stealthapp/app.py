"""Application bootstrap."""

import asyncio
import os
import shutil
import signal
import sys
import threading
import faulthandler

# Allow running from repo root without install
_src = os.path.join(os.path.dirname(__file__), "..", "..")
if _src not in sys.path:
    sys.path.insert(0, _src)

# Intercept frozen worker subprocess BEFORE loading PyQt6 / QApplication
if "--transcription-worker" in sys.argv:
    from stealthapp.ai._transcription_process import main as _worker_main
    _worker_main()
    sys.exit(0)

from PyQt6.QtCore import QObject, pyqtSignal
from PyQt6.QtWidgets import QApplication
from stealthapp.core.config import Config
from stealthapp.core.overlay_window import OverlayWindow
from stealthapp.core.logger import get_logger

logger = get_logger(__name__)


async def _check_ai_reachable(config: Config) -> str | None:
    """Asynchronously probe the configured AI backend and return a warning or None."""
    try:
        import httpx
    except ImportError:
        return "httpx is not installed"

    engine = str(config.get("ai_engine", "ollama") or "ollama").lower()
    if engine == "ollama":
        if not config.get("ollama_enabled", True):
            return None
        base_url = str(config.get("ollama_base_url", "http://localhost:11434")).rstrip("/")
        url = f"{base_url}/api/tags"
        headers = {}
        label = f"Ollama ({base_url})"
    else:
        base_url = str(config.get("openai_base_url", "http://localhost:1234")).rstrip("/")
        url = f"{base_url}/models" if base_url.endswith("/v1") else f"{base_url}/v1/models"
        api_key = str(config.get("openai_api_key", "") or "").strip()
        headers = {"Authorization": f"Bearer {api_key}"} if api_key else {}
        label = f"AI endpoint ({base_url})"

    try:
        async with httpx.AsyncClient(timeout=3.0) as client:
            resp = await client.get(url, headers=headers)
        if resp.status_code != 200:
            return f"{label} returned HTTP {resp.status_code}"
    except Exception:
        return f"{label} is unreachable"
    return None


def check_preflight_issues(config: Config) -> list[str]:
    """Run startup dependency checks (Tesseract + async AI /api/tags probe)."""
    issues: list[str] = []
    if shutil.which("tesseract") is None:
        issues.append("Tesseract OCR not found in PATH")
    ai_issue = asyncio.run(_check_ai_reachable(config))
    if ai_issue:
        issues.append(ai_issue)
    return issues


class _PreflightRunner(QObject):
    warning_ready = pyqtSignal(str)

    def start(self, config: Config) -> None:
        def _worker():
            try:
                issues = check_preflight_issues(config)
                if issues:
                    msg = "Preflight warning: " + " · ".join(issues)
                    logger.warning(msg)
                    self.warning_ready.emit(msg)
            except Exception as exc:
                logger.warning(f"Preflight check failed: {exc}")

        threading.Thread(target=_worker, daemon=True, name="preflight-check").start()


def run():
    # Work from the directory that holds config.json / stats.json
    # so relative paths in config resolve correctly.
    launch_dir = os.environ.get("STEALTHAPP_DIR", os.getcwd())
    os.chdir(launch_dir)

    if getattr(sys, "frozen", False) and hasattr(sys, "_MEIPASS"):
        cfg_dest = os.path.join(launch_dir, "config.json")
        cfg_example = os.path.join(sys._MEIPASS, "config.example.json")
        if not os.path.exists(cfg_dest) and os.path.exists(cfg_example):
            try:
                shutil.copyfile(cfg_example, cfg_dest)
            except Exception:
                pass

    logger.info("starting up")
    logger.info(f"launch_dir={launch_dir}")
    # Enable faulthandler to capture native crashes (segfaults) to a file
    try:
        crash_path = os.path.join(launch_dir, "crash.log")
        _crash_file = open(crash_path, "w")
        faulthandler.enable(file=_crash_file)
        for _sig in (getattr(signal, s) for s in ("SIGSEGV", "SIGABRT", "SIGFPE", "SIGILL") if hasattr(signal, s)):
            try:
                faulthandler.register(_sig, file=_crash_file, all_threads=True)
            except Exception:
                pass
        logger.info(f"faulthandler logging to {crash_path}")
    except Exception:
        pass
    # Global exception hooks to capture unhandled exceptions and thread errors
    def _sys_excepthook(exc_type, exc_value, exc_tb):
        logger.error("Unhandled exception:", exc_info=(exc_type, exc_value, exc_tb))
        print("[EXCEPTION] Unhandled:")
        traceback.print_exception(exc_type, exc_value, exc_tb)

    def _thread_excepthook(args):
        # args is threading.ExceptHookArgs
        logger.error(f"Unhandled in thread {getattr(args,'thread',None)}", exc_info=(args.exc_type, args.exc_value, args.exc_traceback))
        print(f"[EXCEPTION] Unhandled in thread {getattr(args,'thread',None)}")
        traceback.print_exception(args.exc_type, args.exc_value, args.exc_traceback)

    sys.excepthook = _sys_excepthook
    threading.excepthook = _thread_excepthook
    app = QApplication(sys.argv)
    app.setApplicationName("StealthApp")
    app.setQuitOnLastWindowClosed(True)

    config = Config("config.json")
    logger.info("config loaded")
    try:
        window = OverlayWindow(config)
        logger.info("window created")
        preflight = _PreflightRunner(window)
        preflight.warning_ready.connect(window.show_banner)
        preflight.start(config)
        window.show()
        logger.info("window shown")
    except Exception as exc:
        import traceback

        logger.error(f"exception while creating/showing window: {exc}")
        traceback.print_exc()
        sys.exit(1)

    try:
        rc = app.exec()
    except Exception as exc:
        import traceback

        logger.error(f"exception in app.exec(): {exc}")
        traceback.print_exc()
        rc = 1

    logger.info(f"exiting rc={rc}")
    sys.exit(rc)


if __name__ == "__main__":
    run()
