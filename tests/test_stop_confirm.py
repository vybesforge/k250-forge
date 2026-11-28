"""A stop must not be called a success just because the zero command was sent.

`k250_stop.py` wrote `PW=0` to every plugged channel, slept half a second, printed
"STOPPED: ... written" and exited 0 — whether or not the box had actually gone to
zero. `PW` never appears in a read-all (the box answers the read-all without it and
only *echoes* PW when it is written), so the only witness is that echo: a report
from the box, not a report about ourselves. A stop tool that says "stopped" over a
link that never answered is the worst shape a safety tool can fail in.

It now clears `last`, re-sends the zero and waits for the box's echo, and exits 1
(UNCONFIRMED, with the physical power-off instruction) when no echo arrives.

Two layers here: the pure decision (`confirmed_zero`) and the real `main()` driven
against a stub BLE client that either echoes writes back or stays silent — no radio,
no box.

Run: venv/bin/python tests/test_stop_confirm.py
"""
import asyncio
import io
import json
import os
import sys
from contextlib import redirect_stdout

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import k250_stop as S                                    # noqa: E402

CA = json.dumps({"CA": ["Active", "Unplugged", "Unplugged", "Unplugged"]})

# Patch the sleep the real main() uses so the fixed preamble waits stay instant.
_REAL_SLEEP = asyncio.sleep


async def _fast_sleep(t, *a):
    return await _REAL_SLEEP(min(t, 0.02))


class FakeClient:
    """A box that echoes its writes back as notifications (mode), or does not."""
    mode = "echo"                     # echo | silent | wrong

    def __init__(self, *a, **k):
        self.cb = None

    async def __aenter__(self):
        return self

    async def __aexit__(self, *a):
        return False

    async def start_notify(self, _chr, cb):
        self.cb = cb

    async def write_gatt_char(self, _chr, payload, response=True):
        obj = json.loads(payload.decode())
        if "CA" in obj:
            self.cb(None, CA.encode())
        elif "PW" in obj:
            if FakeClient.mode == "echo":
                self.cb(None, json.dumps({"PW": int(obj["PW"])}).encode())
            elif FakeClient.mode == "wrong":          # answers, but not zero
                self.cb(None, json.dumps({"PW": 3}).encode())


class FakeDev:
    address = "AA:BB:CC:11:22:33"     # documented placeholder, never a real box
    name = "Kx250-4S"


async def _find(*a, **k):
    return FakeDev()


def drive(mode):
    """Run the REAL main() against the fake box; return (exit_code, stdout)."""
    FakeClient.mode = mode
    saved = (S.find, S.BleakClient, S.kill_players, asyncio.sleep)

    S.find = _find
    S.BleakClient = FakeClient
    S.kill_players = lambda: None                        # no process scraping here
    asyncio.sleep = _fast_sleep
    buf = io.StringIO()
    try:
        with redirect_stdout(buf):
            rc = asyncio.run(S.main())
    finally:
        S.find, S.BleakClient, S.kill_players, asyncio.sleep = saved
    return rc, buf.getvalue()


def main():
    checks, fails = [], []

    def check(label, ok, note=""):
        checks.append((label, ok, note))
        if not ok:
            fails.append(label)

    # ---- the pure decision ----
    check("PW=0 (int) confirms", S.confirmed_zero({"PW": 0}) is True)
    check("PW='0' (str) confirms", S.confirmed_zero({"PW": "0"}) is True)
    check("PW=3 does not confirm", S.confirmed_zero({"PW": 3}) is False)
    check("a state with no PW does not confirm", S.confirmed_zero({"AC": 0}) is False)
    check("nothing at all does not confirm", S.confirmed_zero(None) is False)
    check("garbage PW does not confirm", S.confirmed_zero({"PW": "??"}) is False)

    # ---- the real main(), fake box ----
    rc, out = drive("echo")
    check("box echoes zero -> exit 0", rc == 0, f"exit={rc}")
    check("box echoes zero -> 'confirmed by the box'", "confirmed by the box" in out)
    check("box echoes zero -> no UNCONFIRMED line", "UNCONFIRMED" not in out)

    rc, out = drive("silent")
    check("box silent -> exit 1", rc == 1, f"exit={rc}")
    check("box silent -> UNCONFIRMED", "UNCONFIRMED" in out)
    check("box silent -> never claims success", "confirmed by the box" not in out)
    check("box silent -> tells the wearer how to kill it", "hold any knob" in out)

    rc, out = drive("wrong")
    check("box answers non-zero -> exit 1", rc == 1, f"exit={rc}")
    check("box answers non-zero -> UNCONFIRMED", "UNCONFIRMED" in out)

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
