#!/usr/bin/env python3
"""Linux BlueZ adapter cycle — the known fix for the post-connect wedge.

After any connect/disconnect the adapter can raise `org.bluez.Error.InProgress`
on the *next* scan while BlueZ still reports `Discovering: no`. `find()` then
fails in ~2 s and looks like "the device is gone". On some controllers (a
Realtek 0bda:a760 was observed to re-enumerate hci4→hci8→hci10→hci0) a single
power off/on does not stick, so the cycle is three passes.

This is an adapter/firmware issue, not a missing bleak retry. Bounded retries
on a wedged controller still fail fast. The fix that actually works is a
power cycle, and it DROPS every BLE link, so it must never run while a box
driver is live.

`run_block.py` calls `cycle()` on Linux after the ownership check reports IDLE,
so the operator (or a small model) no longer has to type the loop. Set
`K250_SKIP_ADAPTER_CYCLE=1` to skip (tests, or a host that does not wedge).
Windows and macOS are no-ops: there is no BlueZ wedge there.
"""
from __future__ import annotations

import os
import subprocess
import sys
import time

DRIVERS = ("k250_play2.py",)


def _run(cmd: list[str], timeout: float = 15) -> subprocess.CompletedProcess:
    return subprocess.run(cmd, capture_output=True, text=True, timeout=timeout)


def box_driver_running() -> bool:
    """True if a box driver is up. If we cannot tell, assume yes (do not cycle)."""
    if sys.platform != "linux":
        return False
    try:
        r = _run(["ps", "-eo", "cmd"], timeout=10)
    except Exception:
        return True
    if r.returncode != 0 or not r.stdout:
        return True
    return any(d in r.stdout for d in DRIVERS)


def should_cycle() -> bool:
    if sys.platform != "linux":
        return False
    if os.environ.get("K250_SKIP_ADAPTER_CYCLE") == "1":
        return False
    return True


def cycle(times: int = 3, log=print) -> str:
    """Run the ×N power cycle, or explain why it was skipped.

    Returns one of: "cycled", "skipped", "refused-busy", "failed".
    """
    if not should_cycle():
        return "skipped"
    if box_driver_running():
        log("adapter cycle REFUSED: a box driver is running — a cycle would "
            "drop the live link. Stop the scene first.")
        return "refused-busy"
    log(f"cycling the Bluetooth adapter ×{times} (BlueZ wedge; this takes ~{times * 4}s) ...")
    try:
        for i in range(1, times + 1):
            _run(["bluetoothctl", "power", "off"])
            time.sleep(2)
            _run(["bluetoothctl", "power", "on"])
            time.sleep(2)
            log(f"  adapter cycle {i}/{times} done")
    except Exception as e:
        log(f"adapter cycle failed ({e.__class__.__name__}: {e}) — scan may still wedge")
        return "failed"
    return "cycled"
