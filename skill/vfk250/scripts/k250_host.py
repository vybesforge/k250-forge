"""Host-portable helpers: which python, detach a child, is a pid alive, stop it.

Linux, Windows and macOS. No BLE. The box is driven on all three; these helpers exist
so a launcher or a stop never uses a POSIX-only call (setsid, killpg, `os.kill(pid, 0)`)
that is wrong on Windows — `os.kill(pid, 0)` there is TerminateProcess, not a probe.
"""
from __future__ import annotations

import os
import signal
import subprocess
import sys
from pathlib import Path

# Windows creation flags (defined even when this file is imported on POSIX, so tests can
# inspect them). CREATE_NEW_PROCESS_GROUP lets us send CTRL_BREAK to ask a child to exit
# and run its teardown; CREATE_NO_WINDOW keeps a console from flashing up.
CREATE_NEW_PROCESS_GROUP = getattr(subprocess, "CREATE_NEW_PROCESS_GROUP", 0x00000200)
CREATE_NO_WINDOW = getattr(subprocess, "CREATE_NO_WINDOW", 0x08000000)


def pick_python() -> str:
    """Interpreter the skill should run under.

    Order: K250_PY, then VK250_PY, then the Setup venv (`~/.vfk250/bin/python` on
    POSIX, `~/.vfk250/Scripts/python.exe` on Windows), else this process's python.
    """
    for env in ("K250_PY", "VK250_PY"):
        v = os.environ.get(env)
        if v:
            return v
    base = Path.home() / ".vfk250"
    for cand in (base / "bin" / "python", base / "Scripts" / "python.exe"):
        if cand.exists():
            return str(cand)
    return sys.executable


def detach_kwargs() -> dict:
    """Popen kwargs so a child outlives the launcher (a tool timeout must not kill it)."""
    if os.name == "nt":
        return {"creationflags": CREATE_NEW_PROCESS_GROUP | CREATE_NO_WINDOW}
    return {"start_new_session": True}


def alive(pid) -> bool:
    """True if `pid` is a running process. Never uses `os.kill(pid, 0)` on Windows."""
    try:
        pid = int(pid)
    except (TypeError, ValueError):
        return False
    if pid <= 0:
        return False
    if os.name == "nt":
        return _alive_windows(pid)
    try:
        os.kill(pid, 0)
    except OSError:
        return False
    return True


def _alive_windows(pid: int) -> bool:
    import ctypes
    PROCESS_QUERY_LIMITED_INFORMATION = 0x1000
    STILL_ACTIVE = 259
    k32 = ctypes.windll.kernel32
    handle = k32.OpenProcess(PROCESS_QUERY_LIMITED_INFORMATION, False, pid)
    if not handle:
        return False
    try:
        code = ctypes.c_ulong()
        if k32.GetExitCodeProcess(handle, ctypes.byref(code)):
            return code.value == STILL_ACTIVE
        return True
    finally:
        k32.CloseHandle(handle)


def signal_stop(pid) -> None:
    """Ask a process we started to exit so its own teardown can run.

    POSIX: SIGTERM. Windows: CTRL_BREAK (the child was started with
    CREATE_NEW_PROCESS_GROUP; TerminateProcess would skip its finally).
    """
    pid = int(pid)
    if os.name == "nt":
        os.kill(pid, signal.CTRL_BREAK_EVENT)
    else:
        os.kill(pid, signal.SIGTERM)


def kill_group(pid) -> None:
    """Stop a child and its group (the HR feed, the game). Best-effort, never raises."""
    try:
        pid = int(pid)
    except (TypeError, ValueError):
        return
    try:
        if os.name == "nt":
            r = subprocess.run(["taskkill", "/PID", str(pid), "/T", "/F"],
                               capture_output=True, timeout=15)
            if r.returncode != 0:
                os.kill(pid, signal.SIGTERM)
        else:
            os.killpg(pid, signal.SIGTERM)
    except (OSError, subprocess.SubprocessError):
        pass


def install_stop_handler(fn) -> None:
    """Run `fn` on SIGTERM, and on Windows also on SIGBREAK (from signal_stop)."""
    signal.signal(signal.SIGTERM, fn)
    if os.name == "nt" and hasattr(signal, "SIGBREAK"):
        signal.signal(signal.SIGBREAK, fn)
