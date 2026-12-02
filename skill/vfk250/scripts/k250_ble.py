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
import time

# bleak is imported INSIDE the functions that touch the radio. It costs ~76 ms to
# import, and everything that only wants to read something — `--list`,
# `--limits-show`, the launcher's pattern list, a status read with no box present —
# was paying it for nothing. Same reasoning as the fast discovery: a driver's idle
# path should stay cheap, especially on modest hardware.
from k250_codec import ADDR, NAME, CHR, READ_ALL, SVC


def clean(txt: str) -> str:
    return txt.replace("\n", " ").replace("\r", " ").replace("\x00", "")


# One decoder reused: raw_decode() pulls a single object off the front of the
# buffer, which is what lets two concatenated reports both be delivered.
_DECODER = json.JSONDecoder()


def _take_objects(buf):
    """Pull EVERY complete JSON object out of a notification buffer.

    Returns `(objects, remaining)`. `remaining` is the tail that is not yet a
    complete object (a frame split across packets) and must wait for more.

    Draining ALL of them — not just the last — matters: two reports can arrive in
    one notification (the box batches its echoes), and returning only the newest
    would silently drop the other. A dropped report is exactly what a stop must
    never miss.

    On a frame that can never parse, the junk prefix is skipped by re-syncing to
    the LAST `{`, and a buffer that cannot be salvaged is dropped (capped) so a bad
    packet cannot wedge the reader on a stale `last` forever.
    """
    objs = []
    while True:
        s = buf.lstrip()
        if not s:
            return objs, ""
        try:
            obj, end = _DECODER.raw_decode(s)
        except Exception:
            i = s.rfind("{")
            if i > 0:                 # junk in front of a frame: skip to the frame
                buf = s[i:]
                continue
            buf = s if i == 0 else ""  # keep an unfinished frame; drop pure junk
            break
        objs.append(obj)
        buf = s[end:]
    if len(buf) > 4096:               # junk must not grow without bound
        buf = ""
    return objs, buf


class K250:
    def __init__(self, client):
        self.cl = client
        self.buf = ""
        self.last = None
        # Every PW report the box sends, counted. `last` is only the newest
        # message, so a confirmation that polled `last` could miss a zero report
        # that arrived just before another message, or read a stale value. These
        # two make "wait for a FRESH zero report" exact: snapshot pw_seen before
        # writing, wait for it to advance, then read pw_last.
        self.pw_seen = 0
        self.pw_last = None
        # Last key seen per lane, and how many identical ones were collapsed.
        # TWO lanes, not one: the box alternates a `PW` echo with an `MA` echo, so a
        # single "did the whole line change?" test sees every message as a change and
        # collapses nothing. Power and everything-else are de-duplicated separately.
        self._last = {}
        self._repeat = {}

    async def start(self):
        await self.cl.start_notify(CHR, self._on_notify)

    def _on_notify(self, _sender, data):
        self.buf += clean(data.decode("utf-8", "replace"))
        objs, self.buf = _take_objects(self.buf)
        for obj in objs:
            if isinstance(obj, dict) and "PW" in obj:
                self.pw_seen += 1
                self.pw_last = obj["PW"]
            self.last = obj
            self._emit(obj)

    def _emit(self, obj):
        """Print the box's state — but not the SAME state two thousand times.

        The box echoes `PW` on every keepalive, so a five-minute run wrote ~2,700
        nearly-identical `STATE:` lines: a 50 KB log that is 99% repetition. Every
        reader pays for all of it, and for a local model it is ~12k tokens of
        context spent to learn a few dozen lines — the single biggest cost in
        driving this box from a small model.

        De-duplication runs in TWO lanes because the echoes INTERLEAVE
        (`{"PW": 45}`, `{"MA": 60}`, `{"PW": 45}`, `{"MA": 61}`, ...). One lane
        would see each message as a change from the other and collapse nothing.
        Power is the safety-critical field, so it gets its own lane and prints the
        moment it moves — including the `PW: 0` that confirms a stop. Character
        (`MA`) and the rest share the second lane.

        `K250_STATE_RAW=1` restores one line per notification.
        """
        if os.environ.get("K250_STATE_RAW") == "1":
            print("STATE:", json.dumps(obj, ensure_ascii=False), flush=True)
            return
        if not isinstance(obj, dict):
            print("STATE:", json.dumps(obj, ensure_ascii=False), flush=True)
            return
        if "PW" in obj:                       # power lane: keyed on the value alone
            lane = "pw"
            key = json.dumps(obj["PW"], sort_keys=True)
        else:                                 # everything else, as one lane
            lane = "state"
            key = json.dumps(obj, ensure_ascii=False, sort_keys=True)
        if self._last.get(lane) == key:
            self._repeat[lane] = self._repeat.get(lane, 0) + 1
            return
        if self._repeat.get(lane):
            print(f"STATE: (previous {lane} repeated x{self._repeat[lane]})", flush=True)
            self._repeat[lane] = 0
        self._last[lane] = key
        print("STATE:", json.dumps(obj, ensure_ascii=False), flush=True)

    def flush_repeats(self):
        """Report any collapsed runs before exit, so the counts are honest."""
        for lane in ("pw", "state"):
            if self._repeat.get(lane):
                print(f"STATE: (previous {lane} repeated x{self._repeat[lane]})",
                      flush=True)
                self._repeat[lane] = 0

    async def read_pw(self, timeout: float = 1.5):
        """ASK the box what the SELECTED channel's power is. float, or None on silence.

        `PW` is absent from a read-all, so a bulk state dump cannot report it -- but it IS
        readable on request: an empty payload is exactly what a read-all already sends, and
        the box answers with the LIVE level of the channel selected by
        `AC`. Verified on the box 2026-12-01 -- a level set by hand, which no software had
        written, came back as `{"PW": 18}`.

        The reply is the box's own state, not an echo of anything we sent, and reading can
        never raise power. So this is safe to ask at any time, including while confirming a
        stop: "we sent zero" and "it is at zero" are different claims, and only one of them
        is what a stop is supposed to mean.
        """
        seen = self.pw_seen
        await self.send({"PW": ""})
        t0 = time.time()
        while time.time() - t0 < timeout:
            if self.pw_seen > seen and self.pw_last is not None:
                try:
                    return float(self.pw_last)
                except (TypeError, ValueError):
                    return None
            await asyncio.sleep(0.05)
        return None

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


async def find(timeout=12.0, address=None):
    """Return the box the MOMENT it answers; blind scan only as a fallback.

    A blind discovery scan does not return early — it waits out the whole clock even when
    the box is sitting right there advertising, which is twelve seconds of silence before
    every pattern starts, in every tool, because they all call this. A filter scan returns
    as soon as the advertisement matches (typically 1-2 s).

    The slow path is kept only for the case the filter can miss — a BlueZ scan
    race or an odd adapter — and it is NOT run after a clean timeout, or a box
    that is asleep would cost double the wait.

    `address` lets a caller pin one device (from the page's BLE picker); when
    given, only that address matches. Additive — the default finds by name as
    before.
    """
    from bleak import BleakScanner          # lazy: see the note at the top of this file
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
