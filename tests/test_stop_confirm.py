#!/usr/bin/env python3
"""The stop tool must PROVE zero, per channel, from the box's own reports.

A stop that says "STOPPED" because it sent the command is the failure this guards
against. `PW` is absent from a read-all, but the box ANSWERS when asked for it on its
own -- so the confirmation is a READ of the box's live level, not an echo of our write.
A PW reply carries no channel id, which is why each channel is selected, zeroed
and confirmed in turn. Confirming only the last channel leaves the other unproven.

Drives the REAL `k250_stop.main()` against a stub BLE client; no radio, no box.

Run: python3 tests/test_stop_confirm.py
"""
import asyncio
import io
import json
import os
import sys
from contextlib import redirect_stdout

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(ROOT, "skill", "vfk250", "scripts"))

try:
    import bleak  # noqa: F401
except ModuleNotFoundError:                  # the fake client replaces it anyway
    import types
    _stub = types.ModuleType("bleak")
    # k250_stop does `from bleak import BleakClient` at import time; the drive()
    # below swaps S.BleakClient for the fake, so this only has to EXIST.
    setattr(_stub, "BleakClient", type("BleakClient", (), {}))
    sys.modules["bleak"] = _stub

import k250_stop as S                        # noqa: E402


class FakeClient:
    """A box with a per-channel LEVEL, answering reads and writes the way the real one does.

    ca     - the channel-status array the box reports
    mode   - "echo" (normal), "silent" (never answers PW at all), "wrong" (answers 3 always)
    level  - {channel_index: current level}: an empty PW payload READS it, a numeric one
             writes it. Seeding a non-zero level is how a test checks that a stop actually
             brings an energised channel down rather than assuming it started at zero.
    stuck  - {channel_index: value}: a channel that never comes down. Reads and echoes both
             keep saying that value, so a stop must report it unconfirmed.
    """
    ca = ["Active", "Unplugged", "Unplugged", "Unplugged"]
    mode = "echo"
    level = {}
    stuck = {}

    def __init__(self, *a, **k):
        self.cb = None
        self.sel = 0

    async def __aenter__(self):
        return self

    async def __aexit__(self, *a):
        return False

    async def start_notify(self, _chr, cb):
        self.cb = cb

    async def write_gatt_char(self, _chr, payload, response=True):
        obj = json.loads(payload.decode())
        if "CA" in obj:
            self.cb(None, json.dumps({"CA": self.ca}).encode())
        elif "AC" in obj:
            self.sel = int(obj["AC"])
            self.cb(None, json.dumps({"AC": self.sel}).encode())
        elif "PW" in obj:
            if FakeClient.mode == "silent":
                return
            if FakeClient.mode == "wrong":
                self.cb(None, json.dumps({"PW": 3}).encode())
                return
            if self.sel in FakeClient.stuck:
                self.cb(None, json.dumps({"PW": FakeClient.stuck[self.sel]}).encode())
                return
            if obj["PW"] == "":                      # a READ: report the live level
                val = FakeClient.level.get(self.sel, 0)
            else:                                    # a WRITE: the box takes it
                val = int(obj["PW"])
                FakeClient.level[self.sel] = val
            self.cb(None, json.dumps({"PW": val}).encode())


class FakeDev:
    address = "AA:BB:CC:11:22:33"             # documented placeholder, never real
    name = "Kx250-4S"


async def _find(*a, **k):
    return FakeDev()


_REAL_SLEEP = asyncio.sleep


async def _fast(t, *a):
    return await _REAL_SLEEP(min(t, 0.02))


def drive(**kw):
    """Run the REAL main() against the fake box; return (exit_code, stdout)."""
    for k, v in kw.items():
        setattr(FakeClient, k, v)
    saved = (S.find, S.BleakClient, S.kill_players, asyncio.sleep)
    S.find, S.BleakClient, S.kill_players, asyncio.sleep = _find, FakeClient, (lambda: None), _fast
    buf = io.StringIO()
    try:
        with redirect_stdout(buf):
            rc = asyncio.run(S.main())
    finally:
        S.find, S.BleakClient, S.kill_players, asyncio.sleep = saved
        FakeClient.ca = ["Active", "Unplugged", "Unplugged", "Unplugged"]
        FakeClient.mode, FakeClient.level, FakeClient.stuck = "echo", {}, {}
    return rc, buf.getvalue()


def main():
    checks, fails = [], []

    def check(label, ok, note=None):
        checks.append((label, ok, note))
        if not ok:
            fails.append(label)

    rc, out = drive()
    check("one channel, box reports zero -> exit 0", rc == 0, f"exit={rc}")
    check("one channel -> says confirmed by the box", "confirmed by the box" in out)
    check("one channel -> no UNCONFIRMED line", "UNCONFIRMED" not in out)

    rc, out = drive(mode="silent")
    check("no report at all -> exit 1", rc == 1, f"exit={rc}")
    check("no report -> UNCONFIRMED", "UNCONFIRMED" in out)
    check("no report -> how to kill it physically", "hold any knob" in out)

    rc, out = drive(mode="wrong")
    check("box answers non-zero -> exit 1", rc == 1, f"exit={rc}")
    check("box answers non-zero -> UNCONFIRMED", "UNCONFIRMED" in out)
    check("box answers non-zero -> never claims success", "confirmed by the box" not in out)

    # AN ENERGISED CHANNEL: the box is at 30 and takes writes. The stop must READ that it
    # is not at zero, bring it down, and confirm by reading again -- not by trusting the
    # echo of its own write.
    rc, out = drive(level={0: 30})
    check("an energised channel -> exit 0", rc == 0, f"exit={rc}")
    check("an energised channel -> zeroed, then confirmed by reading",
          "zeroed, then read" in out, out.strip()[:120])

    # THE PER-CHANNEL CASE: two channels live, ch1 reads zero, ch2 will not come down.
    rc, out = drive(ca=["Active", "Active", "Unplugged", "Unplugged"],
                    stuck={1: 5})
    check("two channels, one unconfirmed -> exit 1", rc == 1, f"exit={rc}")
    check("two channels -> names the unconfirmed channel", "channel(s) [2]" in out, out.strip()[:80])
    check("two channels -> does NOT claim success", "confirmed by the box" not in out)

    # ...and with both answering zero it must pass on both, not just the last.
    rc, out = drive(ca=["Active", "Active", "Unplugged", "Unplugged"])
    check("two channels, both zero -> exit 0", rc == 0, f"exit={rc}")
    check("two channels, both zero -> confirms both", "channels [1, 2]" in out, out.strip()[:80])

    for label, ok, note in checks:
        print(f"  {'ok  ' if ok else 'FAIL'}  {label}" + (f"  — {note}" if note else ""))
    print()
    if fails:
        print(f"STOP CONFIRM: FAIL ({len(fails)} of {len(checks)} checks)")
        return 1
    print(f"STOP CONFIRM: PASS — all {len(checks)} checks")
    return 0


if __name__ == "__main__":
    sys.exit(main())