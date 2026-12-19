"""Validation tests for core logger and OS capture_exclusion modules."""

import logging
from pathlib import Path
import sys
import tomllib
from types import SimpleNamespace

import stealthapp
from stealthapp.core import capture_exclusion
from stealthapp.core import logger as logger_mod


def test_package_version_matches_pyproject():
    pyproject = Path(__file__).resolve().parents[1] / "pyproject.toml"
    data = tomllib.loads(pyproject.read_text(encoding="utf-8"))
    assert stealthapp.__version__ == data["project"]["version"]


def test_get_logger_creates_logs_dir_and_prevents_duplicate_handlers(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    root = logging.getLogger()
    saved_handlers = list(root.handlers)
    saved_level = root.level
    root.handlers.clear()
    try:
        log1 = logger_mod.get_logger("stealthapp.test1")
        log2 = logger_mod.get_logger("stealthapp.test2")

        assert log1.name == "stealthapp.test1"
        assert log2.name == "stealthapp.test2"
        assert (tmp_path / "logs").is_dir()
        assert len(root.handlers) == 2

        for h in list(root.handlers):
            h.close()
        root.handlers.clear()
    finally:
        root.handlers.clear()
        root.handlers.extend(saved_handlers)
        root.setLevel(saved_level)


def test_capture_exclusion_windows_validation(monkeypatch):
    monkeypatch.setattr(capture_exclusion.platform, "system", lambda: "Windows")

    calls = []

    class FakeUser32:
        def __init__(self, result):
            self._result = result

        def SetWindowDisplayAffinity(self, hwnd_ptr, affinity):
            calls.append((hwnd_ptr.value, affinity))
            if isinstance(self._result, Exception):
                raise self._result
            return self._result

    monkeypatch.setattr(
        capture_exclusion.ctypes,
        "windll",
        SimpleNamespace(user32=FakeUser32(1)),
        raising=False,
    )
    assert capture_exclusion.apply(12345) is True
    assert calls[-1] == (12345, capture_exclusion._WDA_EXCLUDEFROMCAPTURE)

    monkeypatch.setattr(
        capture_exclusion.ctypes,
        "windll",
        SimpleNamespace(user32=FakeUser32(0)),
        raising=False,
    )
    monkeypatch.setattr(capture_exclusion.ctypes, "get_last_error", lambda: 5)
    assert capture_exclusion.apply(12345) is False

    monkeypatch.setattr(
        capture_exclusion.ctypes,
        "windll",
        SimpleNamespace(user32=FakeUser32(OSError("boom"))),
        raising=False,
    )
    assert capture_exclusion.apply(12345) is False


def test_capture_exclusion_macos_validation(monkeypatch):
    # Non-Darwin immediately returns None
    monkeypatch.setattr(capture_exclusion.platform, "system", lambda: "Windows")
    assert capture_exclusion.get_macos_nswindow(111) is None

    monkeypatch.setattr(capture_exclusion.platform, "system", lambda: "Darwin")

    sharing_calls = []

    class FakeNSWin:
        def setSharingType_(self, val):
            sharing_calls.append(val)

    fake_win = FakeNSWin()

    class FakeView:
        def window(self):
            return fake_win

    monkeypatch.setitem(
        sys.modules,
        "objc",
        SimpleNamespace(objc_object=lambda c_void_p: FakeView()),
    )
    monkeypatch.setitem(
        sys.modules,
        "AppKit",
        SimpleNamespace(NSApp=SimpleNamespace(windows=lambda: [])),
    )

    assert capture_exclusion.get_macos_nswindow(999) is fake_win
    assert capture_exclusion.apply(999) is True
    assert sharing_calls == [0]

    # Fallback to NSApp.windows() when get_macos_nswindow returns None
    monkeypatch.setattr(capture_exclusion, "get_macos_nswindow", lambda _id: None)
    monkeypatch.setitem(
        sys.modules,
        "AppKit",
        SimpleNamespace(NSApp=SimpleNamespace(windows=lambda: [])),
    )
    assert capture_exclusion.apply(999) is False

    extra_win = FakeNSWin()
    monkeypatch.setitem(
        sys.modules,
        "AppKit",
        SimpleNamespace(NSApp=SimpleNamespace(windows=lambda: [extra_win])),
    )
    assert capture_exclusion.apply(999) is True
    assert sharing_calls == [0, 0]


def test_capture_exclusion_linux_validation(monkeypatch):
    monkeypatch.setattr(capture_exclusion.platform, "system", lambda: "Linux")

    props_written = []

    class FakeWin:
        def change_property(self, atom, prop_type, fmt, data):
            props_written.append((atom, prop_type, fmt, data))

    class FakeDisplay:
        def create_resource_object(self, kind, wid):
            assert kind == "window"
            assert wid == 42
            return FakeWin()

        def intern_atom(self, name):
            return name

        def sync(self):
            pass

    monkeypatch.setitem(
        sys.modules,
        "Xlib",
        SimpleNamespace(
            display=SimpleNamespace(Display=FakeDisplay),
            X=SimpleNamespace(CARDINAL=6),
        ),
    )
    assert capture_exclusion.apply(42) is True
    assert props_written == [("_NET_WM_BYPASS_COMPOSITOR", 6, 32, [2])]

    # Wayland / missing X11 fallback returns False without raising
    def failing_display():
        raise RuntimeError("No X11 display")

    monkeypatch.setitem(
        sys.modules,
        "Xlib",
        SimpleNamespace(
            display=SimpleNamespace(Display=failing_display),
            X=SimpleNamespace(CARDINAL=6),
        ),
    )
    assert capture_exclusion.apply(42) is False
