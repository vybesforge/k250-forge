#!/usr/bin/env python3
"""hr_drive — drive the K250 off a live heart rate, or feed a pattern with one.

Reads a standard BLE heart-rate strap (service `0x180D`, characteristic `0x2A37`).

Exactly one process may hold the watch link and exactly one may drive the box, so
there are two roles and they never overlap:

  hr_drive.py --trace FILE            FEED: keep the latest `{"hr":N,"t":...}` in FILE
                                      (one sample, overwritten). Writes nothing to the box.
  hr_drive.py --trace F --feed-only   FEED ONLY: the same stream, but explicit — use it
                                      when a pattern is already driving the block.
  hr_drive.py --cap N [--level L]     DRIVER: creep the block's LIVE level up while the
                                      heart is coasting and ease it on a spike, by
                                      posting to a RUNNING block through the control
                                      channel (`k250_control.py`). `--cap` is required.

The strap's BLE address is PER-WEARER and is never hardcoded: set `K250_HR_ADDR` (or
the older `GARMIN_HR_ADDR`), or put one MAC in `~/.config/k250/hr-watch.addr`. With none
of those it REFUSES rather than guess at a MAC that could be someone else's device.

Safety:
  - DRIVER mode writes only through the running driver, so the block's own ceiling still
    clamps every value; `--cap` is a second, lower bound on this loop.
  - if the heart signal goes stale (>STALE s) the level HOLDS LOW instead of climbing —
    a blind loop must never keep pushing on silence.
  - any exception or SIGTERM drops the level to 0 on the way out.
"""
from __future__ import annotations

import asyncio
import os
import signal
import sys
import time

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import k250_control                      # noqa: E402

HR_CHR = "00002a37-0000-1000-8000-00805f9b34fb"   # standard BLE Heart Rate Measurement
ADDR_FILE = os.path.expanduser("~/.config/k250/hr-watch.addr")
STALE_S = float(os.environ.get("K250_HR_STALE", "5.0"))


def _hr_advert(dev, adv) -> bool:
    """A device advertising the standard BLE Heart Rate service (0x180D) — the same
    filter the skill's wiring step uses. Matches a CLASS of device, never a guessed
    MAC (a strap's address re-rolls on its own power-cycle)."""
    uu = [str(u).lower() for u in ((adv.service_uuids if adv else []) or [])]
    return any("180d" in u for u in uu)

# The loop's own bounds. `--cap` (required in DRIVER mode) is the authority; these only
# shape the creep. A floor keeps a stale read from stranding the block at nothing.
MIN_LEVEL = float(os.environ.get("HR_MIN_LEVEL", "20"))
FLOOR_BPM = float(os.environ.get("HR_PUSH_BPM", "105"))   # below this: coasting -> push
SPIKE_BPM = float(os.environ.get("HR_EASE_BPM", "145"))   # above this: ease off
STEP_UP = 2.0
STEP_DOWN = 6.0
STALE_HOLD = float(os.environ.get("HR_STALE_LEVEL", "30"))
TICK = 1.0


def resolve_addr() -> str:
    """The watch MAC, from the environment or the config file — never a default."""
    for var in ("K250_HR_ADDR", "GARMIN_HR_ADDR"):
        env = os.environ.get(var, "").strip()
        if env:
            return env
    try:
        with open(ADDR_FILE) as fh:
            addr = fh.read().strip()
        if addr:
            return addr
    except FileNotFoundError:
        pass
    sys.exit(f"error: no heart-rate strap address. Set K250_HR_ADDR (or GARMIN_HR_ADDR) "
             f"or put one MAC in {ADDR_FILE}. Refusing to guess a MAC.")


def parse_hr(data: bytearray) -> int:
    """Standard HR Measurement: 16-bit only when the low bit of the flags is set."""
    return int.from_bytes(data[1:3], "little") if data[0] & 0x01 else data[1]


class Loop:
    def __init__(self, trace: str | None, feed_only: bool, cap: float, level: float):
        self.trace = trace
        self.feed_only = feed_only
        self.cap = cap
        self.level = level
        self.last_hr: int | None = None
        self.recent: list[int] = []      # the last RECENT_N beats; rebuilt each run, never grows
        self.last_hr_at = 0.0
        self._hr_task = None          # strong ref to the reader task (see run())

    def log(self, msg: str) -> None:
        print(f"{time.strftime('%H:%M:%S')} {msg}", flush=True)

    def write_trace(self, hr: int) -> None:
        """Overwrite the live HR file with THIS beat only — no history."""
        if not self.trace:
            return
        try:
            from hr_feed import RECENT_N, write_hr
            self.recent = (self.recent + [hr])[-RECENT_N:]
            write_hr(self.trace, hr, self.recent)
        except Exception as e:                 # never raise into the read loop
            self.log(f"HR write failed: {e}")

    def send_level(self, value: float) -> None:
        """Post a live level to the running block. Clamped to this loop's own cap."""
        if self.feed_only:
            return                             # a pattern is driving; only HR is ours
        n = max(0.0, min(self.cap, value))
        try:
            k250_control.send("level", level=round(n, 1), channel=0, source="hr")
        except Exception as e:
            self.log(f"control write failed: {e}")

    async def _hold(self, c) -> None:
        """Subscribe to HR on an open client and hold the link until it drops."""

        def cb(_, data: bytearray) -> None:
            self.last_hr = parse_hr(data)
            self.last_hr_at = time.time()
            self.write_trace(self.last_hr)

        self.log("strap connected — HR streaming")
        await c.start_notify(HR_CHR, cb)
        while c.is_connected:
            await asyncio.sleep(2)
        self.log("strap disconnected — reconnecting")

    async def read_hr(self) -> None:
        from bleak import BleakClient, BleakScanner
        addr = resolve_addr()
        while True:
            try:
                # Two ways the strap is reachable, and they need different first
                # moves. (1) Already CONNECTED — a held bluetoothctl discovery+connect
                # is what gets a Garmin watch to accept at all — so its BlueZ object
                # exists: connect BY ADDRESS, no scan, which also avoids clashing with
                # a discovery already running. (2) Advertising but not connected:
                # discover it first. The address file pins WHICH strap either way, so
                # this never guesses a MAC.
                self.log(f"looking for the strap (...{addr[-5:]}) ...")
                try:
                    async with BleakClient(addr, timeout=15) as c:
                        self.log("strap already connected — attaching")
                        await self._hold(c)
                    await asyncio.sleep(5)
                    continue
                except Exception as e:
                    self.log(f"not already connected ({type(e).__name__}) — scanning")
                dev = await BleakScanner.find_device_by_filter(_hr_advert, timeout=12)
                if dev is None:
                    raise RuntimeError("no Heart-Rate advertiser found "
                                       "(Broadcast HR off, or the watch is asleep)")
                if dev.address.upper() != addr.upper():
                    self.log(f"note: found {dev.address[-5:]} not the pinned {addr[-5:]}"
                             " — the watch re-rolled its random address")
                self.log(f"connecting to {dev.name or '?'} (...{dev.address[-5:]}) ...")
                async with BleakClient(dev, timeout=25) as c:
                    await self._hold(c)
            except Exception as e:
                self.log(f"strap error: {e} — retrying in 5s")
            await asyncio.sleep(5)

    async def run(self) -> None:
        if self.feed_only:
            self.log(f"start (feed-only): streaming HR to {self.trace}, NOT driving the box")
        else:
            self.log(f"start: floor {FLOOR_BPM:.0f}, spike {SPIKE_BPM:.0f}, "
                     f"level cap {self.cap:g}"
                     + (f"  trace->{self.trace}" if self.trace else ""))
            self.send_level(self.level)
        # HOLD the reference: the event loop keeps only a weak one, so a bare
        # create_task(...) can be garbage-collected before it ever connects — the
        # reader then dies silently and no sample ever arrives.
        self._hr_task = asyncio.create_task(self.read_hr())
        while True:
            await asyncio.sleep(TICK)
            now = time.time()
            if self.last_hr is None or (now - self.last_hr_at) > STALE_S:
                if not self.feed_only and self.level > STALE_HOLD:
                    self.level = min(self.cap, STALE_HOLD)
                    self.log(f"HR stale — holding low at {self.level:g}")
                    self.send_level(self.level)
                continue
            if self.feed_only:
                continue                       # the trace is the whole output
            hr = self.last_hr
            why = None
            if hr > SPIKE_BPM:
                self.level -= STEP_DOWN
                why = "EASING"
            elif hr < FLOOR_BPM:
                self.level += STEP_UP
                why = "pushing"
            self.level = max(MIN_LEVEL, min(self.cap, self.level))
            if why:
                # log the value actually SENT, never the pre-clamp intent
                self.log(f"HR {hr} — {why} to {self.level:g}")
            self.send_level(self.level)


def main(argv=None) -> int:
    args = list(sys.argv[1:] if argv is None else argv)
    trace = None
    feed_only = False
    cap = None
    level = 25.0
    i = 0
    while i < len(args):
        a = args[i]
        if a == "--trace" and i + 1 < len(args):
            trace = os.path.expanduser(args[i + 1]); i += 2; continue
        if a.startswith("--trace="):
            trace = os.path.expanduser(a.split("=", 1)[1]); i += 1; continue
        if a == "--cap" and i + 1 < len(args):
            cap = float(args[i + 1]); i += 2; continue
        if a == "--level" and i + 1 < len(args):
            level = float(args[i + 1]); i += 2; continue
        if a == "--feed-only":
            feed_only = True; i += 1; continue
        i += 1

    if feed_only and not trace:
        print("error: --feed-only needs --trace FILE (there is nothing else to do)",
              file=sys.stderr)
        return 2
    if not feed_only:
        if cap is None:
            print("error: DRIVER mode needs --cap N (the block's ceiling); "
                  "for a feed only, pass --trace FILE --feed-only", file=sys.stderr)
            return 2
        if not 0 < cap <= 100:
            print(f"error: --cap {cap:g} is not a percent between 0 and 100", file=sys.stderr)
            return 2

    # The feed needs `bleak`. Without it the reader task dies INSIDE asyncio and all you get
    # is "Task exception was never retrieved" — useless to a person and fatal to a small
    # model's debugging. Say it plainly instead.
    try:
        import bleak  # noqa: F401
    except ImportError:
        print("error: this python has no `bleak`, so the strap cannot be read. Run hr_drive "
              "with a python that has it — the skill's venv, e.g. ~/.vfk250/bin/python "
              "(or set VK250_PY).", file=sys.stderr)
        return 2

    # DRIVER mode moves power itself, so it is an HR game: it needs the flat carrier
    # and the HR lock, same as hr_modes. (--feed-only only reads the strap.)
    owns = None
    if not feed_only:
        st = k250_control.read_driver_state()
        prob = k250_control.carrier_problem(st.get("patterns") or []) if st else None
        if prob:
            print(f"REFUSED: {prob}", file=sys.stderr)
            return 3
        owns = k250_control.hr_lock_acquire("hr_drive")
        if owns is None:
            h = k250_control.hr_lock_holder() or {}
            print(f"REFUSED: another heart-rate game is already running "
                  f"({h.get('who')}, pid {h.get('pid')}). One at a time.", file=sys.stderr)
            return 3

    loop = Loop(trace, feed_only, cap or 100.0, level)

    def stopped():
        if trace:
            from hr_feed import mark_stopped
            mark_stopped(trace)           # the last beat must not read as current

    def shutdown(*_):
        stopped()
        if owns == "new":
            k250_control.hr_lock_release()
        if feed_only:
            loop.log("SHUTDOWN — feed-only, leaving the box to the pattern")
            sys.exit(0)
        loop.log("SHUTDOWN — dropping the level to 0")
        try:
            k250_control.send("level", level=0, channel=0, source="hr")
        except Exception as e:
            loop.log(f"zero on exit FAILED: {e}")
        sys.exit(0)

    signal.signal(signal.SIGTERM, shutdown)
    signal.signal(signal.SIGINT, shutdown)
    try:
        asyncio.run(loop.run())
    except KeyboardInterrupt:
        shutdown()
    finally:
        stopped()
        if owns == "new":
            k250_control.hr_lock_release()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
