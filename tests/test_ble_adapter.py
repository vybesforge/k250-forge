#!/usr/bin/env python3
"""ble_adapter.cycle is a no-op when skipped, and refuses when a driver is up.

Never power-cycles a real adapter. No BLE, no box.

Run: python3 tests/test_ble_adapter.py
"""
import os
import sys

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(ROOT, "skill", "vfk250", "scripts"))

import ble_adapter as ba  # noqa: E402

FAILS = []


def check(name, cond, detail=""):
    print(("  ok    " if cond else "  FAIL  ") + name +
          (f"   [{detail}]" if detail and not cond else ""))
    if not cond:
        FAILS.append(name)


def main():
    print("ble_adapter — skip and refuse, never cycle here")
    os.environ["K250_SKIP_ADAPTER_CYCLE"] = "1"
    check("should_cycle is false when skip is set", ba.should_cycle() is False)
    check("cycle returns skipped", ba.cycle(log=lambda *_: None) == "skipped")
    os.environ.pop("K250_SKIP_ADAPTER_CYCLE", None)
    real_plat = ba.sys.platform
    try:
        ba.sys.platform = "win32"
        check("should_cycle is false on Windows", ba.should_cycle() is False)
        check("cycle is a no-op on Windows", ba.cycle(log=lambda *_: None) == "skipped")
        ba.sys.platform = "darwin"
        check("should_cycle is false on macOS", ba.should_cycle() is False)
        check("cycle is a no-op on macOS", ba.cycle(log=lambda *_: None) == "skipped")
    finally:
        ba.sys.platform = real_plat

    # Force the linux path to think a driver is running, without touching bluetoothctl.
    if sys.platform == "linux":
        real = ba.box_driver_running
        ba.box_driver_running = lambda: True
        try:
            check("cycle refuses while a driver is up",
                  ba.cycle(log=lambda *_: None) == "refused-busy")
        finally:
            ba.box_driver_running = real
    else:
        check("non-linux cycle is skipped", ba.cycle(log=lambda *_: None) == "skipped")

    print()
    if FAILS:
        print(f"BLE ADAPTER: FAIL — {FAILS}")
        return 1
    print("BLE ADAPTER: PASS — all checks")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
