#!/usr/bin/env python3
"""K250-4S BLE driver — read state / set fields / monitor.

Usage:
  python k250_ble.py read                  # one state sync
  python k250_ble.py monitor [seconds]     # stay connected, print updates
  python k250_ble.py set AC=1 MA=0         # set fields (values are strings)
  python k250_ble.py raw '{"FV":""}'       # send a literal JSON object
"""
import asyncio
import json
import os
import sys

# bleak is imported INSIDE the functions that touch the radio. It costs ~76 ms to
# import, and everything that only wants to read something — `--list`,
# `--limits-show`, the launcher's pattern list, a status read with no box present —
# was paying it for nothing. Same reasoning as the fast discovery: a driver's idle
# path should stay cheap, especially on modest hardware.
from k250_codec import ADDR, NAME, CHR, READ_ALL, SVC


def clean(txt: str) -> str:
    return txt.replace("\n", " ").replace("\r", " ").replace("\x00", "")


def _take_object(buf):
    """Pull one complete JSON object out of a notification buffer.

    Returns `(obj, remaining)`. `obj` is None when the buffer does not hold a
    complete object yet — a frame split across packets is a `{"AC"` fragment and
    must simply wait for the rest.

    On a frame that can NEVER parse, the buffer is first re-synced to the LAST
    `{`: without that, a prefix of junk sits in front of every later frame, so
    nothing parses again and `last` freezes at the last good state forever. Junk
    with no `{` at all is dropped, and the buffer is capped so it cannot grow
    without bound. Two complete objects arriving together yield the LAST one.
    """
    if not buf:
        return None, buf
    try:
        return json.loads(buf), ""
    except Exception:
        pass
    i = buf.rfind("{")
    if i < 0:
        return None, ""
    if i > 0:
        buf = buf[i:]
    if len(buf) > 4096:
        return None, ""
    try:
        return json.loads(buf), ""
    except Exception:
        return None, buf


class K250:
    def __init__(self, client):
        self.cl = client
        self.buf = ""
        self.last = None

    async def start(self):
        await self.cl.start_notify(CHR, self._on_notify)

    def _on_notify(self, _sender, data):
        self.buf += clean(data.decode("utf-8", "replace"))
        obj, self.buf = _take_object(self.buf)
        if obj is None:
            return
        self.last = obj
        print("STATE:", json.dumps(obj, ensure_ascii=False), flush=True)

    async def send(self, obj: dict):
        payload = json.dumps(obj, separators=(",", ":")).encode()
        await self.cl.write_gatt_char(CHR, payload, response=True)


def _matches(dev, adv=None):
    uu = [u.lower() for u in (getattr(adv, "service_uuids", None) or [])]
    if dev.address and dev.address.upper() == ADDR:
        return True
    if SVC.lower() in uu:
        return True
    return bool(dev.name and "Kx250" in dev.name)


def _find_timeout(default=12.0):
    """Discovery window, overridable per call site with K250_FIND_TIMEOUT.

    The box only advertises while it is awake AND parked on Options -> Remote
    App Control, so it drops off the air a minute or two after a wake. A hard
    12 s window loses the race whenever the wearer is still walking to the box;
    a scene then fails on discovery even though everything else is ready. The
    env var lets a driver wait patiently instead of failing and retrying.
    """
    try:
        return max(1.0, float(os.environ.get("K250_FIND_TIMEOUT") or default))
    except (TypeError, ValueError):
        return default


async def find(timeout=None, address=None):
    """Return the box the MOMENT it answers; blind scan only as a fallback.

    This used to be a flat `BleakScanner.discover(timeout=12)`, and a discovery
    scan does not return early — it waits out the whole clock even when the box
    is sitting right there advertising. That was the twelve seconds of silence
    before every pattern started, in every tool, because they all call this.
    A filter scan returns as soon as the advertisement matches (typically 1-2 s).

    The slow path is kept only for the case the filter can miss — a BlueZ scan
    race or an odd adapter — and it is NOT run after a clean timeout, or a box
    that is asleep would cost double the wait.

    `address` lets a caller pin one device (from the page's BLE picker); when
    given, only that address matches. Additive — the default finds by name as
    before.
    """
    from bleak import BleakScanner          # lazy: see the note at the top of this file
    timeout = _find_timeout() if timeout is None else float(timeout)
    want = (address or "").upper() or None

    def ok(d, a):
        if want is not None:
            return bool(d.address and d.address.upper() == want)
        return _matches(d, a)

    try:
        dev = await BleakScanner.find_device_by_filter(ok, timeout=timeout)
        if dev is not None:
            return dev
        return None
    except Exception:
        pass

    # Fallback: a second filtered pass. `BleakScanner.discover()` opens a
    # separate active scan and reliably dies with
    # org.bluez.Error.InProgress when a previous scanner has not released the
    # adapter — so it is not a safe fallback here. The filtered scan returns as
    # soon as it matches, and a clean miss just means the box is asleep.
    try:
        return await BleakScanner.find_device_by_filter(ok, timeout=timeout)
    except Exception:
        return None


async def main():
    args = sys.argv[1:] or ["read"]
    mode = args[0]
    dev = await find()
    if dev is None:
        print("K250 not found.\n"
              "  - wake the box: press any knob for ~1 second (side LED glows red)\n"
              "  - put it on Options -> 'Remote App Control'\n"
              "  - it advertises as 'Kx250-4S' (not 'k250'), at about -50 dBm up close\n"
              "  - it only advertises when awake and on that screen")
        return 1
    print("found", dev.address, dev.name)
    from bleak import BleakClient          # lazy: see the note at the top of this file
    async with BleakClient(dev, timeout=30) as cl:
        k = K250(cl)
        await k.start()
        await asyncio.sleep(1.0)

        if mode == "read":
            await k.send(READ_ALL)
            await asyncio.sleep(3.0)

        elif mode == "monitor":
            secs = float(args[1]) if len(args) > 1 else 15.0
            await k.send(READ_ALL)
            await asyncio.sleep(secs)

        elif mode == "set":
            for kv in args[1:]:
                key, _, val = kv.partition("=")
                print("set", key, "=", val)
                await k.send({key: val})
                await asyncio.sleep(0.4)
            await k.send(READ_ALL)
            await asyncio.sleep(3.0)

        elif mode == "raw":
            obj = json.loads(" ".join(args[1:]))
            print("raw", obj)
            await k.send(obj)
            await asyncio.sleep(3.0)

        else:
            print(__doc__)
            return 2

        print("last:", json.dumps(k.last, ensure_ascii=False))
    return 0


if __name__ == "__main__":
    sys.exit(asyncio.run(main()))
