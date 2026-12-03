#!/usr/bin/env python3
''''exec "$(p=${VK250_PY:-$HOME/.vfk250/bin/python}; [ -x "$p" ] && echo "$p" || echo python3)" "$0" "$@" # '''
__doc__ = """What is the box at RIGHT NOW? Read-only -- this script writes nothing.

Asks for everything the box will answer: the read-all, plus the keys that are NOT in a
read-all (`PW`, `CA`) and the enumerations (`GP`, `PA`). Use it to check state without
launching a driver, which would take the BLE link and start changing power.

    "$VK250_PY" scripts/read_state.py                 # one dump
    "$VK250_PY" scripts/read_state.py --watch 100     # sample every 2 s, print only CHANGES

`--watch` is how you find out whether a field MOVES at all: leave it running while something is
changed by hand on the box and see whether the value follows. That is how `PA` was shown to be a
constant placeholder rather than a reading of the selected Pattern.

PRECONDITION: one BLE client at a time. Run `link_status.py` first; do not use this while a
driver is running. Needs a python with bleak (`~/.vfk250/bin/python`, or `$VK250_PY`).

Reads can never raise power, so this is safe to run at any time -- but it is NOT a substitute
for `k250_stop.py`, which is the thing that actually zeroes a channel.
"""
import argparse
import asyncio
import json
import os
import sys
import time

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

from k250_ble import K250, find          # noqa: E402
from k250_codec import READ_ALL          # noqa: E402

# Keys that are NOT part of a read-all and must be asked for by name. A read is an EMPTY
# payload, which is exactly what a read-all already sends.
EXTRAS = (("PW", {"PW": ""}), ("CA", {"CA": ""}), ("GP", {"GP": ""}), ("PA", {"PA": ""}))


async def ask(k, payload, key, timeout=4.0):
    """Ask for one key. None means NO ANSWER -- never substitute a remembered value."""
    k.last = None
    await k.send(payload)
    t0 = time.time()
    while not (k.last or {}).get(key) and time.time() - t0 < timeout:
        await asyncio.sleep(0.1)
    return (k.last or {}).get(key)


async def dump(k, timeout=4.0):
    """One full read. Wait for `FV` in the read-all: early partial replies can be empty."""
    k.last = None
    await k.send(READ_ALL)
    t0 = time.time()
    while not (k.last or {}).get("FV") and time.time() - t0 < 8.0:
        await asyncio.sleep(0.1)
    state = dict(k.last or {})
    for key, payload in EXTRAS:
        state[key] = await ask(k, payload, key, timeout)
    return state


async def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--watch", type=float, default=0.0, metavar="SECS",
                    help="sample for SECS and print only changes (default: one dump)")
    ap.add_argument("--every", type=float, default=2.0, metavar="SECS")
    a = ap.parse_args()

    # One BLE client at a time: if a driver owns the link, ask IT (k250_control.py status)
    # instead of fighting it for the box.
    from k250_control import read_driver_state
    st = read_driver_state()
    if st:
        print(f"a driver (pid {st.get('pid')}) owns the link — not reading. "
              f"Use k250_control.py status, or stop the driver first.")
        return 3

    dev = await find(timeout=25)
    if dev is None:
        print("box not on the air (asleep, or another client holds the link)")
        return 1
    print(f"found {dev.address} {dev.name}")

    from bleak import BleakClient
    async with BleakClient(dev, timeout=30) as cl:
        k = K250(cl)
        await k.start()
        await asyncio.sleep(0.4)

        if a.watch <= 0:
            print(json.dumps(await dump(k), indent=2))
            print("(nothing was written)")
            return 0

        print(f"sampling every {a.every:g}s for {a.watch:g}s -- change something on the box now")
        seen = []
        t0 = time.time()
        while time.time() - t0 < a.watch:
            row = await dump(k, timeout=1.5)
            if not seen or seen[-1][1] != row:
                print(f"  t={time.time() - t0:5.1f}s  {json.dumps(row)}", flush=True)
                seen.append((time.time() - t0, row))
            await asyncio.sleep(a.every)
        print(f"\n{len(seen)} distinct reading(s) in {a.watch:g}s"
              + ("  -- NOTHING MOVED" if len(seen) == 1 else ""))
        return 0


if __name__ == "__main__":
    raise SystemExit(asyncio.run(main()))
