#!/usr/bin/env python3
"""k250_play2.py — TWO-CHANNEL K250-4S pattern engine (derived 2026-11-19).

Why this exists: the original k250_play.py pins ch1 — multi-channel was pulled
on 2026-09-18 after a two-channel drive sent channel 2 far more than intended
(the waveform's base/peak frame was channel 1's while channel 2 sat on its own
cap). This driver re-derives two-channel behaviour with the incident fixed by
construction:

  * EVERY channel gets its OWN waveform frame (pattern/base/peak/hardcap).
    Channel 2 never inherits channel 1's numbers. Patterns that scale off
    `pl.hardcap` scale off the cap of the channel they are driving.
  * ONE process, ONE BLE link. AC-select + PW/MA write are ATOMIC under a
    single asyncio lock, so a value computed for one channel can never land
    on the other.
  * Per-channel ceilings (--hardcap ch1, --hardcap2 ch2) are clamped on EVERY
    write, on top of the per-channel slew limiter.
  * Ceilings come from the CALLER — the wearer's word this session, or the
    companion web page's sliders. This driver reads no limits file.
  * REFUSES when channel 2 is requested but not Active/plugged (never silently
    drives one channel when two were asked for), and REFUSES unknown firmware.
  * Stop/SIGINT/exit zeroes EVERY driven channel and echoes state.

Usage:
  k250_play2.py PATTERN --base N --peak N --secs N --hardcap N \
      [--pattern2 P2 --base2 N --peak2 N --hardcap2 N] \
      [--slew S] [--sweep-period S] [--address AA:BB:..]

Without --pattern2 it behaves like a single-channel run on ch1.
"""
import argparse
import asyncio
import json
import signal
import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

from k250_codec import READ_ALL
from k250_ble import K250, find
import k250_play as kp
import k250_control as control
from k250_play import PATTERNS, _major, log


class DualPlayer(kp.Player):
    """Player with a second channel. The select+write atomicity, the per-channel
    ceilings, the zero hold and the keepalives all live in `Player`; this only adds
    channel 2's ceiling and refuses the single-channel `w()` entry point."""

    def __init__(self, k, hardcap: float, hardcap2: float):
        super().__init__(k, hardcap)
        self.hardcap2 = float(hardcap2)
        self.ceilings[1] = self.hardcap2

    # The single-channel POWER entry point must never be used here —
    # patterns go through w_ch (via ChanView).
    async def w(self, p: float):
        raise RuntimeError("DualPlayer: call w_ch(ch, p) — w() is disabled")


class ChanView:
    """The Player-shaped facade one pattern coroutine sees, bound to ONE channel.

    Exposes every attribute/method the PATTERNS touch, with per-channel values
    where per-channel is the point (hardcap) and shared values elsewhere."""

    def __init__(self, pl: DualPlayer, ch: int):
        self._pl = pl
        self._ch = ch

    # ---- per-channel ----
    @property
    def hardcap(self) -> float:
        return self._pl.ceiling(self._ch)

    # ---- shared, read-only ----
    @property
    def stop(self) -> bool:
        return self._pl.stop

    @property
    def ma_top(self) -> float:
        return self._pl.ma_top

    @property
    def sweep_period(self) -> float:
        return self._pl.sweep_period

    @property
    def max_rate(self) -> float:
        return self._pl.max_rate

    @property
    def deadline(self):
        return self._pl.deadline

    # ---- methods ----
    def expired(self) -> bool:
        return self._pl.expired()

    async def w(self, p: float):
        await self._pl.w_ch(self._ch, p)

    async def ma(self, value: float):
        await self._pl.ma_ch(self._ch, value)

    async def hold(self, secs: float, p: float, tick: float = 0.1):
        end = time.time() + secs
        while time.time() < end:
            if self._pl.stop or self.expired():
                return
            await self.w(p)
            await asyncio.sleep(tick)

    async def sleep(self, secs: float):
        await self._pl.sleep(secs)

def _ch_active(ca, i: int) -> bool:
    """CA is the authoritative per-channel status array (Active/Unplugged).
    NEVER use PA for plug detection — a live channel can show a blank/UNPLUG'D
    pattern slot (verified on the box 2026-11-19: CA=['Active','Active',...]
    while PA=['Rhythm',"UNPLUG'D",...])."""
    if isinstance(ca, list) and i < len(ca):
        return "active" in str(ca[i]).strip().lower()
    return False


async def _zero_reported(k, chans, tries: int = 3) -> bool:
    """True only when the BOX REPORTS PW=0 on EVERY channel we drove.

    Each channel is selected, then ASKED -- `read_pw()` sends the empty `PW` payload the
    box answers with the live level of the selected channel, which is a read and not a
    write echo. If it is not zero, we write zero and ask again. So a `True` here means
    "the box says it is at zero", which is what a stop is supposed to mean; an accepted
    write would only mean "we sent zero".

    `PW` carries no channel id, so the AC select is what makes the answer attributable —
    confirming only the last channel would leave a second one unproven. Every read snapshots
    `pw_seen` and waits for it to advance, so a value already sitting in `last` can neither
    satisfy the check nor fail it. Re-sending PW=0 can never raise power.
    """
    for ch in chans:
        ok = False
        for _ in range(tries):
            await k.send({"AC": str(ch)})
            await asyncio.sleep(0.05)
            if await k.read_pw() == 0.0:
                ok = True
                break
            await k.send({"PW": "0"})
            await asyncio.sleep(0.05)
            if await k.read_pw() == 0.0:
                ok = True
                break
        if not ok:
            return False
    return True


async def _play_waves(pl, chans, names, bases, peaks) -> None:
    """Run the wave(s) for the run's remaining time, swapping them live.

    A `pattern` command sets `pl.pattern_next`; THIS loop is the only thing that consumes
    it, so a swap that is not honoured here acks and logs while the wave never changes.
    The session clock is the deadline: a swap changes only what runs for the time
    that is left, and never restarts the run. Raises whatever a wave raised.
    """
    while not pl.stop and not pl.expired():
        left = max(0.0, pl.deadline - time.time())
        if left <= 0:
            break
        tasks = [
            asyncio.create_task(
                PATTERNS[names[i]](ChanView(pl, chans[i]), bases[i], peaks[i], left)  # type: ignore[arg-type]
            )
            for i in range(len(chans))
        ]
        while (not any(t.done() for t in tasks) and not pl.stop
               and not pl.expired() and not pl.pattern_next):
            await asyncio.sleep(0.05)
        if pl.pattern_next and not pl.stop and not pl.expired():
            # A swap reaches EVERY driven channel unless one was named. Each channel keeps
            # its own base/peak/ceiling — only the wave changes.
            want = getattr(pl, "pattern_next_chans", None)
            for i, ch in enumerate(chans):
                if want is None or ch in want:
                    names[i] = pl.pattern_next
            pl.pattern_next = None
            pl.pattern_next_chans = None
            getattr(pl, "publish_state", lambda: None)()
            for t in tasks:
                t.cancel()
            await asyncio.gather(*tasks, return_exceptions=True)
            left = max(0.0, pl.deadline - time.time())
            for i, ch in enumerate(chans):
                log(f"PLAY {names[i]} base={bases[i]}% peak={peaks[i]}% "
                    f"secs={left:.0f} (ch{ch + 1}, swapped live)")
            continue
        # a wave finished on its own (or raised): cancel the rest and surface a
        # REAL error; otherwise the run simply ended its full length
        for t in tasks:
            t.cancel()
        results = await asyncio.gather(*tasks, return_exceptions=True)
        for r in results:
            if isinstance(r, BaseException) and not isinstance(r, asyncio.CancelledError):
                raise r
        break


async def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("pattern", help="channel-1 pattern name (see k250_play.py --list)")
    ap.add_argument("--base", type=float, default=18.0)
    ap.add_argument("--peak", type=float, default=None, help="default: --base")
    ap.add_argument("--secs", type=float, default=30.0)
    ap.add_argument("--hardcap", type=float, required=True,
                    help="channel-1 ceiling (percent), from the page")
    ap.add_argument("--pattern2", default=None, help="channel-2 pattern (enables ch2)")
    ap.add_argument("--base2", type=float, default=10.0)
    ap.add_argument("--peak2", type=float, default=None, help="default: --base2")
    ap.add_argument("--hardcap2", type=float, default=30.0,
                    help="channel-2 ceiling (percent), from the page")
    ap.add_argument("--slew", type=float, default=0.0)
    ap.add_argument("--sweep-period", type=float, default=8.0)
    ap.add_argument("--address", default=None)
    a = ap.parse_args()

    a.peak = a.base if a.peak is None else a.peak
    a.peak2 = a.base2 if a.peak2 is None else a.peak2
    dual = a.pattern2 is not None

    # ---- validation: fail before touching BLE ----
    errs = []
    if a.pattern not in PATTERNS:
        errs.append(f"unknown pattern {a.pattern!r}")
    if dual and a.pattern2 not in PATTERNS:
        errs.append(f"unknown pattern2 {a.pattern2!r}")
    if not (0 <= a.base <= 100 and 0 <= a.peak <= 100):
        errs.append("base/peak out of 0..100")
    if not (0 < a.hardcap <= 100):
        errs.append("hardcap must be 0<x<=100")
    if not (1 <= a.secs <= 3600):
        errs.append("secs must be 1..3600")
    if dual:
        if not (0 <= a.base2 <= 100 and 0 <= a.peak2 <= 100):
            errs.append("base2/peak2 out of 0..100")
        if not (0 < a.hardcap2 <= 100):
            errs.append("hardcap2 must be 0<x<=100")
    if max(a.base, a.peak) > a.hardcap:
        errs.append("ch1 base/peak exceeds hardcap")
    if dual and max(a.base2, a.peak2) > a.hardcap2:
        errs.append("ch2 base2/peak2 exceeds hardcap2")
    held = control.hr_lock_holder()
    if held:
        bad = control.carrier_problem([a.pattern] + ([a.pattern2] if dual else []))
        if bad:
            errs.append(f"a heart-rate game ({held.get('who')}) owns the power right now; "
                        f"start with --pattern {control.HR_CARRIER}"
                        + (f" --pattern2 {control.HR_CARRIER}" if dual else "")
                        + " (or tide), or stop the game first")
    if errs:
        print("REFUSED: " + "; ".join(errs), file=sys.stderr, flush=True)
        return 2

    print(f"limits  : PAGE-DRIVEN (limits.json not read on this path). "
          f"CH1 ceiling {a.hardcap:g}%" + (f"   CH2 ceiling {a.hardcap2:g}%" if dual else ""),
          flush=True)

    dev = await find(address=a.address)
    if dev is None:
        log("K250 not found")
        return 1
    log("found", dev.address, dev.name)

    from bleak import BleakClient
    async with BleakClient(dev, timeout=30) as cl:
        k = K250(cl)
        await k.start()
        await asyncio.sleep(0.35)
        await k.send(READ_ALL)
        # wait for the firmware field, re-asking — copied from k250_play.main()
        t0 = time.time()
        while not (k.last or {}).get("FV") and time.time() - t0 < 12.0:
            if time.time() - t0 > 3.0 and int((time.time() - t0) / 3.0) != int((time.time() - 0.05 - t0) / 3.0):
                try:
                    await k.send(READ_ALL)
                except Exception:
                    pass
            await asyncio.sleep(0.05)
        log(f"state before: {json.dumps(k.last or {}, ensure_ascii=False)}")

        _fv = (k.last or {}).get("FV")
        if not _fv:
            log("!! REFUSING TO DRIVE: the box never reported its firmware within 12s.")
            log("!! READ TIMEOUT, not a version problem — wake the box and retry.")
            return 1
        if _major(_fv) != "2":
            log(f"!! REFUSING TO DRIVE: firmware {_fv} is not 2.x — this driver requires 2.x.")
            log("!! Update it: https://www.kinkstore.com/estim/firmware/")
            return 1

        pl = DualPlayer(k, a.hardcap, a.hardcap2)
        pl.sweep_period = a.sweep_period
        pl.max_rate = a.slew
        log(f"axes    : firmware {_fv} — PW and MA are both the box's own 0..100 "
            f"(MA 0 = slow, 100 = fast), PA refused by the box")

        # ---- channel detection: ask for CA (authoritative), refuse rather than guess ----
        # CA is NOT part of read-all; it must be requested explicitly (same move
        # as k250_stop.py). PA slots lie about plug state.
        state = dict(k.last or {})
        ca = None
        k.last = None
        await k.send({"CA": ""})
        for _ in range(25):
            if k.last and "CA" in k.last:
                ca = k.last["CA"]
                break
            await asyncio.sleep(0.1)
        if not isinstance(ca, list):
            log("!! REFUSING TO DRIVE: channel status (CA) could not be read within 2.5s.")
            return 1
        log(f"channels: CA={ca}")
        ch1_ok = _ch_active(ca, 0)
        ch2_ok = _ch_active(ca, 1)
        if not ch1_ok:
            log("!! REFUSING TO DRIVE: channel 1 does not read Active/plugged. "
                "Seat the pads and check the cable; never raise power to diagnose silence.")
            return 1
        if dual and not ch2_ok:
            log("!! REFUSING TO DRIVE: channel 2 was requested but does not read "
                "Active/plugged. Plug ch2 pads (NEVER across heart or chest) and "
                "set ch2's box Pattern slot to a running waveform by hand (e.g. "
                "Stroke) — the box refuses pattern writes over BLE. Nothing was "
                "driven on either channel.")
            return 1
        pl.channels = [0, 1] if dual else [0]
        log(f"live channels: {[c + 1 for c in pl.channels]}")
        log("pattern : the box refuses PA writes — set EVERY driven channel's box "
            "Pattern slot to a RUNNING waveform BY HAND (e.g. Stroke). A blank slot rejects "
            "power; the box's own generator under our stream is what MA dials, so that is the "
            "wanted state, not a conflict. Do not park the slot on Manual.")
        # documented failure mode: a live channel (CA Active) with a blank/UNPLUG'D
        # pattern slot REJECTS power writes — the box echoes PW:0. Surface it loudly
        # so a silent channel is diagnosed, never "fixed" by raising power.
        pa_list = state.get("PA")
        if isinstance(pa_list, list):
            for ch in pl.channels:
                slot = str(pa_list[ch]).strip() if ch < len(pa_list) else ""
                if slot.lower() in ("", "unplugged", "unplug'd", "blank"):
                    log(f"!! WARNING: ch{ch + 1} pattern slot reads '{slot}' — the box may "
                        f"REJECT power writes on it (PW echoes 0). Set that channel's box "
                        f"Pattern slot to a running waveform by hand. Never raise power to "
                        f"diagnose silence.")

        pl.deadline = time.time() + a.secs

        # Per-channel level references: ch2's shape is sized by ITS OWN peak, never
        # ch1's (the 2026-09-18 over-drive rule).
        pl.level_ref[0] = float(a.peak) if a.peak and a.peak > 0 else 100.0
        pl.level_now[0] = float(a.peak or 0.0)
        if dual:
            pl.level_ref[1] = float(a.peak2) if a.peak2 and a.peak2 > 0 else 100.0
            pl.level_now[1] = float(a.peak2 or 0.0)

        # Same control channel as the library Player: mid-scene zero/level/kill
        # without tearing down the link.
        ctl = asyncio.create_task(pl.watch_control())

        def sigint(*_):
            pl.stop = True
            log("!! ABORT — zeroing")
        for sig in (signal.SIGINT, signal.SIGTERM):
            try:
                loop = asyncio.get_running_loop()
                loop.add_signal_handler(sig, sigint)
            except (NotImplementedError, RuntimeError):
                # Windows: asyncio has no add_signal_handler there, so fall back to
                # signal.signal -- the plain handler still zeroes before we exit.
                signal.signal(sig, sigint)

        log(f"PLAY {a.pattern} base={a.base}% peak={a.peak}% secs={a.secs} (ch1)")
        chans = [0] + ([1] if dual else [])
        names = [a.pattern] + ([a.pattern2] if dual else [])
        bases = [a.base] + ([a.base2] if dual else [])
        peaks = [a.peak] + ([a.peak2] if dual else [])
        if dual:
            log(f"PLAY {a.pattern2} base={a.base2}% peak={a.peak2}% secs={a.secs} (ch2)")
        rc = 0
        pl.patterns_running = names     # the SAME list _play_waves updates on a swap
        pl.publish_state()              # so an HR game can see what it would share with
        try:
            await _play_waves(pl, chans, names, bases, peaks)
        except Exception as e:
            # A pattern dies mid-run when the BLE link drops (a write raises). The
            # shutdown below still zeroes the box — but the process must exit on the
            # ZERO contract (0 / 4), not a raw traceback a caller reads as "the code
            # is broken". Name what stopped it; the finally sets the code from
            # whether the box confirmed zero.
            log(f"!! pattern stopped early: {e.__class__.__name__}: {e}")
        finally:
            ctl.cancel()
            pl.stop = True
            control.clear_driver_state()
            driven = list(pl.channels)
            confirmed = False
            try:
                for ch in driven:
                    await pl.w_ch(ch, 0.0)
                await asyncio.sleep(0.4)
                async with pl._lock:
                    for ch in driven:
                        await pl.select(ch, force=True)
                        await k.send({"PW": "0"})
                        await asyncio.sleep(0.15)
                # The box must REPORT zero — the writes going out over a live link
                # is not the same claim, and a read-all never carries PW.
                confirmed = await _zero_reported(k, driven)
                if not confirmed:
                    raise RuntimeError("the box never echoed PW=0")
                await asyncio.sleep(0.8)
                await k.send(READ_ALL)
                await asyncio.sleep(1.0)
                log("last:", json.dumps(k.last, ensure_ascii=False))
            except Exception as e:
                # the link dropped mid-shutdown — a dead link must never leave the
                # box hot. One fresh reconnect attempt to zero every driven channel.
                log(f"!! zeroing over the live link failed ({e.__class__.__name__}); "
                    f"attempting one fresh reconnect to zero")
                try:
                    dev2 = await find(address=a.address)
                    if dev2 is None:
                        raise RuntimeError("box not advertising (asleep or out of range)")
                    async with BleakClient(dev2, timeout=30) as cl2:
                        k2 = K250(cl2)
                        await k2.start()
                        await asyncio.sleep(0.5)
                        for ch in driven:
                            await k2.send({"AC": str(ch)})
                            await asyncio.sleep(0.05)
                            await k2.send({"PW": "0"})
                            await asyncio.sleep(0.05)
                        await asyncio.sleep(0.5)
                        confirmed = await _zero_reported(k2, driven)
                        if not confirmed:
                            raise RuntimeError("the box never echoed PW=0 after reconnect")
                        await k2.send(READ_ALL)
                        await asyncio.sleep(1.0)
                        log("reconnect zero state:", json.dumps(k2.last or {}, ensure_ascii=False))
                except Exception as e2:
                    log(f"!! reconnect zeroing ALSO failed: {e2}")
            if confirmed:
                log("all zeroed (ended)")
            else:
                log("!! ZEROING UNCONFIRMED — the link is down and recovery failed. The box")
                log("!! may still hold its last power. Power it off PHYSICALLY: hold any knob ~2 s.")
                rc = 4
    return rc


if __name__ == "__main__":
    try:
        raise SystemExit(asyncio.run(main()))
    except KeyboardInterrupt:
        raise SystemExit(130)
