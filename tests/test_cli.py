"""Validation tests for the stealthapp CLI (__main__.py)."""

from types import SimpleNamespace
import sys
import pytest

import stealthapp.__main__ as cli_mod


def test_cli_rejects_missing_and_invalid_subcommands():
    with pytest.raises(SystemExit) as exc_missing:
        cli_mod.cli([])
    assert exc_missing.value.code != 0

    with pytest.raises(SystemExit) as exc_invalid:
        cli_mod.cli(["restart"])
    assert exc_invalid.value.code != 0


def test_cli_supports_posix_start_stop_status(tmp_path, monkeypatch, capsys):
    pid_path = tmp_path / ".stealthapp" / "stealthapp.pid"
    monkeypatch.setattr(cli_mod, "PID_PATH", pid_path)
    monkeypatch.setattr(sys, "platform", "darwin")
    monkeypatch.setattr(cli_mod, "psutil", None)

    spawned = []

    class FakeProc:
        pid = 5432

        def wait(self):
            return 0

    def fake_popen(cmd, **kwargs):
        spawned.append((cmd, kwargs))
        return FakeProc()

    monkeypatch.setattr(cli_mod.subprocess, "Popen", fake_popen)
    monkeypatch.setattr(cli_mod, "_is_pid_alive", lambda _p: False)
    assert cli_mod.cli(["start"]) == 0
    assert spawned[-1][0] == [sys.executable, "-m", "stealthapp.app"]
    assert spawned[-1][1].get("start_new_session") is True
    assert pid_path.read_text(encoding="utf-8") == "5432"
    assert "StealthApp started (pid: 5432)" in capsys.readouterr().out

    # Status and stop use POSIX kill(pid, SIGTERM)
    monkeypatch.setattr(cli_mod, "_is_pid_alive", lambda p: p == 5432)
    assert cli_mod.cli(["status"]) == 0
    assert "running (pid: 5432)" in capsys.readouterr().out

    killed = []
    monkeypatch.setattr(cli_mod.os, "kill", lambda pid, sig: killed.append((pid, sig)))
    assert cli_mod.cli(["stop"]) == 0
    assert killed == [(5432, cli_mod.signal.SIGTERM)]
    assert not pid_path.exists()
    assert "StealthApp stopped" in capsys.readouterr().out


def test_read_pid_handles_missing_corrupt_and_valid_files(tmp_path, monkeypatch):
    pid_path = tmp_path / ".stealthapp" / "stealthapp.pid"
    monkeypatch.setattr(cli_mod, "PID_PATH", pid_path)

    assert cli_mod._read_pid() is None

    pid_path.parent.mkdir(parents=True)
    pid_path.write_text("not-an-integer\n", encoding="utf-8")
    assert cli_mod._read_pid() is None

    pid_path.write_text("  4242 \n", encoding="utf-8")
    assert cli_mod._read_pid() == 4242


def test_is_pid_alive_validation_across_backends(monkeypatch):
    monkeypatch.setattr(cli_mod, "psutil", SimpleNamespace(pid_exists=lambda p: p == 123))
    assert cli_mod._is_pid_alive(123) is True
    assert cli_mod._is_pid_alive(999) is False

    # POSIX fallback via os.kill(pid, 0)
    monkeypatch.setattr(cli_mod, "psutil", None)
    monkeypatch.setattr(sys, "platform", "linux")

    def fake_kill_perm(_pid, _sig):
        raise PermissionError("denied")

    monkeypatch.setattr(cli_mod.os, "kill", fake_kill_perm)
    assert cli_mod._is_pid_alive(10) is True

    def fake_kill_missing(_pid, _sig):
        raise ProcessLookupError("no such process")

    monkeypatch.setattr(cli_mod.os, "kill", fake_kill_missing)
    assert cli_mod._is_pid_alive(10) is False

    monkeypatch.setattr(cli_mod.os, "kill", lambda _p, _s: None)
    assert cli_mod._is_pid_alive(10) is True


def test_is_pid_alive_win32_fallback(monkeypatch):
    monkeypatch.setattr(cli_mod, "psutil", None)
    monkeypatch.setattr(sys, "platform", "win32")

    closed = []

    class FakeKernel32:
        def __init__(self, handle, ok, exit_code):
            self._handle = handle
            self._ok = ok
            self._exit_code = exit_code

        def OpenProcess(self, _access, _inherit, _pid):
            return self._handle

        def GetExitCodeProcess(self, _handle, ptr):
            ptr._obj.value = self._exit_code
            return self._ok

        def CloseHandle(self, handle):
            closed.append(handle)

    fake_windll = SimpleNamespace(kernel32=FakeKernel32(handle=0, ok=0, exit_code=0))
    monkeypatch.setattr(cli_mod.ctypes, "windll", fake_windll, raising=False)
    assert cli_mod._is_pid_alive(55) is False

    fake_windll.kernel32 = FakeKernel32(handle=99, ok=1, exit_code=259)
    assert cli_mod._is_pid_alive(55) is True
    assert closed == [99]

    fake_windll.kernel32 = FakeKernel32(handle=100, ok=1, exit_code=0)
    assert cli_mod._is_pid_alive(55) is False
    assert closed == [99, 100]


def test_start_prevents_duplicate_and_cleans_stale_pid(tmp_path, monkeypatch, capsys):
    pid_path = tmp_path / ".stealthapp" / "stealthapp.pid"
    pid_path.parent.mkdir(parents=True)
    monkeypatch.setattr(cli_mod, "PID_PATH", pid_path)
    monkeypatch.setattr(sys, "platform", "win32")

    # Already running -> does not spawn
    pid_path.write_text("777", encoding="utf-8")
    monkeypatch.setattr(cli_mod, "_is_pid_alive", lambda p: p == 777)
    spawned = []
    monkeypatch.setattr(cli_mod.subprocess, "Popen", lambda *a, **kw: spawned.append((a, kw)))
    assert cli_mod.cli(["start"]) == 0
    assert spawned == []
    assert "already running" in capsys.readouterr().out

    # Stale PID -> cleaned up and new process spawned with fallback to python.exe
    pid_path.write_text("888", encoding="utf-8")
    monkeypatch.setattr(cli_mod, "_is_pid_alive", lambda _p: False)
    fake_exe = tmp_path / "Scripts" / "python.exe"
    fake_exe.parent.mkdir(parents=True)
    fake_exe.write_text("", encoding="utf-8")
    monkeypatch.setattr(sys, "executable", str(fake_exe))

    class FakeProc:
        pid = 1357

        def wait(self):
            return 42

    def fake_popen(cmd, **kwargs):
        spawned.append((cmd, kwargs))
        return FakeProc()

    monkeypatch.setattr(cli_mod.subprocess, "Popen", fake_popen)
    assert cli_mod.cli(["start"]) == 0
    assert pid_path.read_text(encoding="utf-8") == "1357"
    assert spawned[-1][0] == [str(fake_exe), "-m", "stealthapp.app"]
    assert "StealthApp started (pid: 1357)" in capsys.readouterr().out

    # Foreground returns proc.wait() exit code
    assert cli_mod.cli(["start", "--foreground"]) == 42


def test_stop_and_status_validate_pid_state(tmp_path, monkeypatch, capsys):
    pid_path = tmp_path / ".stealthapp" / "stealthapp.pid"
    pid_path.parent.mkdir(parents=True)
    monkeypatch.setattr(cli_mod, "PID_PATH", pid_path)
    monkeypatch.setattr(sys, "platform", "win32")

    # Stale PID on status -> unlinks and reports not running
    pid_path.write_text("999", encoding="utf-8")
    monkeypatch.setattr(cli_mod, "_is_pid_alive", lambda _p: False)
    assert cli_mod.cli(["status"]) == 0
    assert not pid_path.exists()
    assert "not running" in capsys.readouterr().out

    # Stale PID on stop -> unlinks and does not call taskkill
    pid_path.write_text("999", encoding="utf-8")
    taskkills = []
    monkeypatch.setattr(cli_mod.subprocess, "run", lambda cmd, **kw: taskkills.append(cmd))
    assert cli_mod.cli(["stop"]) == 0
    assert not pid_path.exists()
    assert taskkills == []
    assert "not running" in capsys.readouterr().out

    # Alive PID -> status reports running, stop calls taskkill and removes PID file
    pid_path.write_text("2468", encoding="utf-8")
    monkeypatch.setattr(cli_mod, "_is_pid_alive", lambda p: p == 2468)
    assert cli_mod.cli(["status"]) == 0
    assert "running (pid: 2468)" in capsys.readouterr().out

    assert cli_mod.cli(["stop"]) == 0
    assert taskkills == [["taskkill", "/F", "/PID", "2468"]]
    assert not pid_path.exists()
    assert "StealthApp stopped" in capsys.readouterr().out
