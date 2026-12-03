#!/usr/bin/env python3
"""Latest-only live HR sample, and the one honest way to read it.

One small file, overwritten atomically on every beat: the newest heart rate, its time, and the
last ~60 beats (a capped ring, rebuilt each session, so it never grows). A sample older than
LIVE_S seconds is NOT current. `hr_now()` is the only thing a person or model should use to
answer "what is the heart rate?" -- never `cat` the file: it still holds the last beat after
the feed has died.

    python3 hr_feed.py            ->  HR 86 (live, 1s old)
                                      NO LIVE HR (last 107, 4m old, feed stopped)
    python3 hr_feed.py --recent   ->  the same, plus the last ~60 beats
"""
from __future__ import annotations

import json
import os
import subprocess
import sys
import time

DEFAULT_PATH = os.path.expanduser(
    os.environ.get("K250_HR_TRACE", "~/.cache/k250/hr-live.json")
)
LIVE_S = float(os.environ.get("K250_HR_LIVE", "5"))   # older than this = not live
RECENT_N = 60                                          # ring size


def _atomic(path: str, obj: dict) -> None:
    path = os.path.expanduser(path)
    parent = os.path.dirname(path)
    if parent:
        os.makedirs(parent, exist_ok=True)
    tmp = path + ".tmp"
    with open(tmp, "w", encoding="utf-8") as fh:
        json.dump(obj, fh)
        fh.flush()
        os.fsync(fh.fileno())
    os.replace(tmp, path)


def write_hr(path: str, hr: int, recent: list | None = None) -> None:
    """Atomically replace the file with the current sample (+ the capped ring, if given)."""
    obj = {"hr": int(hr), "t": round(time.time(), 3)}
    if recent:
        obj["recent"] = [int(x) for x in recent[-RECENT_N:]]
    _atomic(path, obj)


def mark_stopped(path: str) -> None:
    """The feed has ended: keep the last beat for diagnosis but flag it NOT live."""
    s = read_sample(path)
    if s is not None and not s.get("stopped"):
        s["stopped"] = round(time.time(), 3)
        try:
            _atomic(path, s)
        except OSError:
            pass


def read_sample(path: str) -> dict | None:
    """The raw record, or None if missing/unreadable."""
    try:
        with open(os.path.expanduser(path), encoding="utf-8") as fh:
            rec = json.load(fh)
        float(rec["hr"])
        return rec if isinstance(rec, dict) else None
    except Exception:
        return None


def read_hr(path: str) -> tuple[float | None, float | None]:
    """(hr, age_seconds) for a sample the feed is still writing; (None, None) if the file is
    missing, unreadable, or flagged stopped. Age is returned so callers can judge staleness."""
    rec = read_sample(path)
    if rec is None or rec.get("stopped"):
        return None, None
    return float(rec["hr"]), time.time() - float(rec.get("t", 0))


def _ago(sec: float) -> str:
    sec = max(0, int(sec))
    return f"{sec}s" if sec < 60 else f"{sec // 60}m" if sec < 3600 else f"{sec // 3600}h"


def feed_running() -> bool:
    """True if an hr_drive.py process is up (Linux/macOS: ps; Windows: CIM)."""
    try:
        if os.name == "nt":
            r = subprocess.run(
                ["powershell", "-NoProfile", "-NonInteractive", "-Command",
                 "Get-CimInstance Win32_Process -ErrorAction SilentlyContinue | "
                 "Where-Object { $_.Name -match 'python' -and $_.CommandLine -match 'hr_drive.py' } | "
                 "ForEach-Object { $_.ProcessId }"],
                capture_output=True, text=True, timeout=8)
            return bool((r.stdout or "").strip())
        out = subprocess.run(["ps", "-eo", "args="], capture_output=True, text=True,
                             timeout=5).stdout
    except Exception:
        return False
    return any("hr_drive.py" in ln and "python" in ln.split(" ")[0] for ln in out.splitlines())


def hr_now(path: str = DEFAULT_PATH, now: float | None = None,
           running: bool | None = None) -> str:
    """One line. Live: `HR 86 (live, 1s old)`. Otherwise `NO LIVE HR (...)` -- a stale sample
    is only ever shown as the LAST value, never as current."""
    rec = read_sample(path)
    now = time.time() if now is None else now
    if rec is None:
        return "NO LIVE HR (no sample yet, feed stopped)"
    age = now - float(rec.get("t", 0))
    stopped = bool(rec.get("stopped"))
    if not stopped and age <= LIVE_S:
        return f"HR {int(float(rec['hr']))} (live, {_ago(age)} old)"
    if running is None:
        running = False if stopped else feed_running()
    why = ("feed running but no beats: re-arm Broadcast HR on the watch, screen awake"
           if running and not stopped else "feed stopped")
    return f"NO LIVE HR (last {int(float(rec['hr']))}, {_ago(age)} old, {why})"


def main(argv: list[str] | None = None) -> int:
    argv = sys.argv[1:] if argv is None else argv
    print(hr_now())
    if "--recent" in argv:
        rec = read_sample(DEFAULT_PATH) or {}
        print("recent: " + " ".join(str(x) for x in rec.get("recent", [])))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
