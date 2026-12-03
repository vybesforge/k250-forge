#!/usr/bin/env python3
"""hr_modes — heart-rate game modes for the K250, driven live through the control channel.

Each mode reads the HR trace that `hr_drive.py --trace FILE` writes and moves the box's
POWER and CHARACTER in step with the wearer's pulse. There is no second BLE client: it
posts `level` (POWER) and `speed` (MA) messages to a RUNNING block through
`k250_control.py`, and the driver that owns the link acts on them.

So start a block first, then run a mode against it:

  python3 scripts/run_block.py --cap 50 --level 8 --secs 600 --pattern flat   # the block
  python3 scripts/hr_drive.py --trace /tmp/hr-live.json --feed-only           # the HR feed
  python3 scripts/hr_modes.py mirror --cap 50 --secs 60

Modes (each derives its bands as a % of a baseline it measures from your own HR):
  mirror    one stroke per heartbeat; power rides gently with HR
  punish    hold a band around your baseline; drift out and it drops
  earned    stay calm to unlock more; a spike resets and costs you ground
  gate      power creeps up; cross the limit and it SLAMS to zero until you settle
  cooldown  calmer = softer AND slower, tapering toward nothing (aftercare)
  mixed     power DROPS as HR climbs but speed RISES (quiet, frantic)
  reverse   power DOWN and strokes SLOW as HR climbs (pure inverted edging)
  tour      all of the above back to back

Safety, baked into every mode:
  - `--cap` (required) is the ceiling. Every level is clamped to it, and the driver's own
    ceiling clamps it again — this loop can never raise power past either.
  - a stale HR trace (>STALE s) holds the level LOW and never escalates on silence.
  - STOP = rest at 1% with the link held (not a disconnect); SIGINT/SIGTERM rest the same way.
  - one mode at a time, and every mode has a `--secs` deadline. No deadline = a runaway.

Environment:
  K250_HR_TRACE   path to the latest-only HR file (default ~/.cache/k250/hr-live.json)
  K250_RUNTIME    overrides the runtime dir holding control.json (see k250_codec)
"""
from __future__ import annotations

import json
import os
import signal
import sys
import time
from pathlib import Path

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
import k250_control                      # noqa: E402
from hr_feed import DEFAULT_PATH as _HR_DEFAULT, read_hr   # noqa: E402

TRACE = os.path.expanduser(os.environ.get("K250_HR_TRACE", _HR_DEFAULT))
# One state file for the session: the live scene cap, and (once learned) the strap's MAC.
# Shared with hr_link/hr_drive, so it answers both "how hard may this go" and "which strap".
SESSION = os.path.expanduser(os.environ.get("K250_SESSION", "~/.cache/k250/hr-session.json"))
PW_FLOOR = 8.0          # below this reads as off; never send fiddly 1-2% noise
REST_PW = 1.0           # the "rested" level: barely on, link held, no drop
MA_MIN, MA_MAX = 1, 99  # box MA units: 1 = slow (~0.25 beat/s), 99 = fast (~4/s)
TICK = 0.5
STALE = 6.0
ACK_TIMEOUT = 2.0

_stop = {"flag": False}


def log(msg: str) -> None:
    print(f"{time.strftime('%H:%M:%S')} {msg}", flush=True)


def _ma_band(value: float) -> float:
    """Clamp an MA to the range this game stays inside (1..99; 99 = FAST).

    Deliberately not 0 or 100: the ends are for deliberate, stated choices, and a
    game chasing a heart rate should not quietly take the character to either stop.
    No conversion happens here -- it is the box's own axis, sent as-is.
    """
    return max(MA_MIN, min(MA_MAX, value))


def live_cap(ceiling: float, path: str | None = None) -> float:
    """The scene cap, re-read EVERY TICK, clamped to the wearer's ceiling.

    The file can only move the cap UNDER the ceiling: the ceiling is an argument, so the
    wearer's word still binds and a stale or edited file cannot raise it. Missing, unreadable
    or nonsense -> the ceiling, which is the safe direction.
    """
    try:
        raw = Path(path or SESSION).read_text().strip()
        try:
            v = float(json.loads(raw).get("cap"))
        except (ValueError, AttributeError):
            v = float(raw)                    # a bare number works too: `echo 70 > file`
    except Exception:
        return ceiling
    return max(0.0, min(ceiling, v))


def send(pw: float | None = None, ma: float | None = None, cap: float = 0.0) -> bool:
    """Post a live level and/or speed to the running block. Returns False if nobody acked."""
    ok = True
    if pw is not None:
        msg = k250_control.send("level", level=round(max(0.0, min(cap, pw)), 1), channel=0,
                                   source="hr")
        ok = k250_control.wait_ack(msg["seq"], ACK_TIMEOUT) is not None and ok
    if ma is not None:
        msg = k250_control.send("speed", ma=round(_ma_band(ma), 1), source="hr")
        ok = k250_control.wait_ack(msg["seq"], ACK_TIMEOUT) is not None and ok
    return ok


def rest(cap: float) -> None:
    """Bring the block to rest (1%, slowest) WITHOUT dropping the link, on ch1."""
    send(pw=REST_PW, ma=MA_MIN, cap=cap)


def hr_now() -> tuple[float | None, float | None]:
    """The current (hr, age_s), or (None, None). The file holds only the latest sample."""
    return read_hr(TRACE)


def beats_to_ma(bps: float) -> float:
    """Beats/sec -> box MA (0.25/s -> 1, 4/s -> 99)."""
    return max(MA_MIN, min(MA_MAX, 1 + (bps - 0.25) / (3.75 / 98.0)))


def clamp(v: float, lo: float, hi: float) -> float:
    return max(lo, min(hi, v))


def pos_of(hr: float, lo: float, hi: float) -> float:
    return clamp((hr - lo) / max(1.0, (hi - lo)), 0.0, 1.0)


def calibrate(secs: float = 6.0) -> float | None:
    """Sample the live HR for `secs` and return the median — the baseline everything
    downstream is expressed as a % of, so it adapts to today's body."""
    samples = []
    t0 = time.time()
    while time.time() - t0 < secs and not _stop["flag"]:
        hr, age = hr_now()
        if hr is not None and age is not None and age <= STALE:
            samples.append(hr)
        time.sleep(0.4)
    if not samples:
        return None
    samples.sort()
    return samples[len(samples) // 2]


def band_of(base: float, lo_pct: float, hi_pct: float) -> tuple[float, float]:
    return base * (1 + lo_pct / 100.0), base * (1 + hi_pct / 100.0)


# ============================ MODES ==================================
# Each mode keeps a dict of state across ticks and returns (pw, ma).

def m_mirror(st, hr, base=None, cap=100.0):
    """One stroke per heartbeat. Power rides gently with HR too.

    The ride is a FRACTION of the ceiling, not a fixed absolute band: at cap 100 it is
    the original 22..52 %, and at the low caps this mode is actually driven with
    (12-20 %) it scales down with the ceiling instead of pinning flat at it.
    """
    ma = beats_to_ma(hr / 60.0)
    lo, hi = band_of(base or hr, -10, 25)
    return clamp(cap * (0.22 + 0.30 * pos_of(hr, lo, hi)), 0.0, cap), ma


def m_punish(st, hr, base=None, lo_pct=-8, hi_pct=18, cap=100.0):
    """Hold a band AROUND your baseline. Band straddles it so rest sits inside; drop
    well below or spike past +hi% and it punishes."""
    lo, hi = band_of(base or hr, lo_pct, hi_pct)
    lvl = st.get("lvl", 30.0)
    lvl += 1.2 if lo <= hr <= hi else -12.0
    st["lvl"] = clamp(lvl, PW_FLOOR, cap)
    return st["lvl"], 40


def m_earned(st, hr, base=None, thr_pct=12, hold=8.0, step=6.0, back=14.0, cap=100.0):
    """Stay calm under baseline+thr% for `hold` seconds to unlock more; a spike resets."""
    thr = (base or hr) * (1 + thr_pct / 100.0)
    lvl = st.get("lvl", 25.0)
    calm = st.get("calm", 0.0)
    if hr < thr:
        calm += TICK
        if calm >= hold:
            lvl += step
            calm = 0.0
    else:
        calm = 0.0
        lvl -= back
    st["calm"] = calm
    st["lvl"] = clamp(lvl, PW_FLOOR, cap)
    return st["lvl"], 35


def m_gate(st, hr, base=None, limit_pct=22, settle_pct=8, cap=100.0):
    """Power creeps toward the ceiling; cross baseline+limit_pct -> slam to ZERO and latch
    denied until HR settles under baseline+settle_pct. The wearer's own pulse pulls it."""
    limit = (base or hr) * (1 + limit_pct / 100.0)
    settle = (base or hr) * (1 + settle_pct / 100.0)
    if st.get("denied"):
        if hr < settle:
            st["denied"] = False
            st["lvl"] = 20.0
            return st["lvl"], 30
        return 0.0, MA_MIN
    lvl = st.get("lvl", 25.0) + 0.9
    if hr >= limit:
        st["denied"] = True
        log(f"  !! GATE CLOSED @ HR {hr:.0f} (limit {limit:.0f}) — slammed to zero")
        return 0.0, MA_MIN
    st["lvl"] = clamp(lvl, PW_FLOOR, cap)
    return st["lvl"], 30


def m_cooldown(st, hr, base=None, cap=100.0):
    """Aftercare: the calmer (lower HR), the softer AND slower — taper to nothing."""
    lo, hi = band_of(base or hr, -20, 25)
    p = pos_of(hr, lo, hi)
    return PW_FLOOR + (cap - PW_FLOOR) * p, beats_to_ma(0.5 + 2.5 * p)


def m_mixed(st, hr, base=None, cap=100.0):
    """Quiet but frantic: power DROPS as HR climbs, speed RISES."""
    lo, hi = band_of(base or hr, -10, 30)
    p = pos_of(hr, lo, hi)
    return cap - (cap - 28) * p, 20 + (90 - 20) * p


def m_reverse(st, hr, base=None, cap=100.0):
    """Pure inverted edging: high HR = power DOWN and strokes SLOW."""
    lo, hi = band_of(base or hr, -10, 28)
    p = pos_of(hr, lo, hi)
    return cap - (cap - 25) * p, 90 - (90 - 15) * p


MODES = {
    "mirror": m_mirror,
    "punish": m_punish,
    "earned": m_earned,
    "gate": m_gate,
    "cooldown": m_cooldown,
    "mixed": m_mixed,
    "reverse": m_reverse,
}

BLURB = {
    "mirror": "MIRROR — one stroke per heartbeat; your pulse IS the beat",
    "punish": "PUNISH — hold a band around your baseline; drift out and it drops",
    "earned": "EARNED — stay calm under the threshold to unlock more; spike and lose it",
    "gate": "GATE — power creeps up; cross the limit and it SLAMS to zero until you settle",
    "cooldown": "COOLDOWN — calmer = softer & slower, tapering to nothing",
    "mixed": "MIXED — power DROPS as HR climbs, but speed RISES (quiet, frantic)",
    "reverse": "REVERSE — power DOWN and strokes SLOW as HR climbs (pure inverted edging)",
}


def _claim(who: str) -> tuple[str | None, str | None]:
    """Take the HR-game lock, after checking the running block is on the flat carrier.

    A HEART-RATE GAME AND A PATTERN DO NOT RUN TOGETHER: this game posts power and
    speed every tick, and a mother pattern would fight it on every tick of its own.
    Returns (how, None) on success — how is 'new' (release it) or 'mine' — or
    (None, reason) with plain words to show the person."""
    st = k250_control.read_driver_state()
    if st:
        prob = k250_control.carrier_problem(st.get("patterns") or [])
        if prob:
            return None, prob
    how = k250_control.hr_lock_acquire(who)
    if how is None:
        h = k250_control.hr_lock_holder() or {}
        return None, (f"another heart-rate game is already running ({h.get('who')}, "
                      f"pid {h.get('pid')}). One at a time — stop it first.")
    return how, None


def run_mode(name: str, secs: float, cap: float, calib: bool = True,
             capfile: str | None = None, **kw) -> None:
    how, why = _claim(f"hr_modes {name}")
    if why:
        log(f"  !! REFUSED: {why}")
        return
    try:
        _run_mode(name, secs, cap, calib, capfile, **kw)
    finally:
        if how == "new":
            k250_control.hr_lock_release()


def _run_mode(name: str, secs: float, cap: float, calib: bool = True,
              capfile: str | None = None, **kw) -> None:
    fn = MODES[name]
    log(f"=== {BLURB[name]} ===")
    if capfile:
        log(f"  live cap: re-read from {capfile} every tick, never above {cap:g}%")
    # The blurb is a description, NOT this run's numbers. Print the effective bands
    # beside it, or a reader (especially a small model) tunes off a default that the
    # command line overrode.
    eff = " ".join(f"{k.replace('_', '-')}={v:g}" for k, v in sorted(kw.items()))
    log(f"  effective: {eff or 'defaults'}  cap={cap:g} secs={secs:g}")
    st: dict = {}
    base = None
    if calib:
        log("  calibrating: reading HR for ~6s to set the baseline ...")
        base = calibrate(6.0)
        if base is None:
            log("  !! no fresh HR to calibrate — aborting (block left at rest)")
            rest(cap)
            return
        log(f"  baseline HR = {base:.0f} bpm — bands are % of this")
    # Prove a driver is actually listening BEFORE we pretend to drive it.
    # A prior `zero` is lifted by the level we send next — there is no resume.
    if not send(pw=PW_FLOOR, cap=live_cap(cap, capfile)):
        log("  !! NO RUNNING BLOCK ANSWERED — start one with run_block.py first, then retry.")
        return
    st["base"] = base
    t0 = time.time()
    last_print = 0.0
    last_ma = None
    stale_warned = False
    while time.time() - t0 < secs and not _stop["flag"]:
        # Re-read the cap EVERY TICK, so a change lands in ~TICK s -- and clamp every write to
        # it, so a drop bites immediately even if a game misbehaves.
        c = live_cap(cap, capfile)
        hr, age = hr_now()
        if hr is None or (age is not None and age > STALE):
            # Announce the transition, once. This branch `continue`s before the periodic print,
            # so without this the mode goes SILENT while it holds the floor -- and the wearer
            # just feels nothing, with no idea the feed died.
            if not stale_warned:
                log(f"  !! HR STALE (last sample {age:.0f}s ago) — holding at the floor, never "
                    f"escalating. Re-arm Broadcast HR on the watch.")
                stale_warned = True
            send(pw=PW_FLOOR, ma=MA_MIN, cap=c)       # stale: hold LOW, never escalate
            time.sleep(TICK)
            continue
        if stale_warned:
            log("  HR back — resuming")
            stale_warned = False
        pw, ma = fn(st, hr, base=base, cap=c, **kw)
        ma = clamp(ma, MA_MIN, MA_MAX)
        # One message slot: send POWER every tick, CHARACTER only when it moved, and wait
        # for each ack so the two never race for the slot.
        send(pw=pw, cap=c)
        if last_ma is None or abs(ma - last_ma) >= 1:
            send(ma=ma, cap=c)
            last_ma = ma
        if time.time() - last_print >= 4:
            last_print = time.time()
            extra = ""
            if name == "earned":
                extra = f" calm={st.get('calm', 0):.0f}/{float(kw.get('hold', 8.0)):.0f}"
            if name == "gate":
                extra = " DENIED" if st.get("denied") else ""
            if capfile:
                extra += f" cap={c:g}"
            log(f"  t={time.time() - t0:4.0f}s HR={hr:.0f} -> PW={int(pw)} MA={int(ma)}{extra}")
        time.sleep(TICK)
    rest(cap)
    log(f"=== {name} done — rested at {int(REST_PW)}% (link still held) ===")


def _sig(*_):
    _stop["flag"] = True


def main(argv=None) -> int:
    args = list(sys.argv[1:] if argv is None else argv)
    if not args:
        print(__doc__)
        return 2
    name = args[0]
    secs = 40.0
    cap = None
    capfile = None
    kw: dict = {}
    i = 1
    while i < len(args):
        a = args[i]
        if a == "--capfile" and i + 1 < len(args):
            capfile = args[i + 1]
            i += 2
            continue
        if i + 1 < len(args) and a in ("--secs", "--cap", "--lo-pct", "--hi-pct",
                                       "--thr-pct", "--limit-pct", "--settle-pct", "--hold"):
            val = float(args[i + 1]); i += 2
            if a == "--secs":
                secs = val
            elif a == "--cap":
                cap = val
            else:
                kw[a[2:].replace("-", "_")] = val
            continue
        i += 1

    if cap is None:
        print("error: --cap N is required (the block's ceiling — there is no limits file "
              "on this path)", file=sys.stderr)
        return 2
    if not 0 < cap <= 100:
        print(f"error: --cap {cap:g} is not a percent between 0 and 100", file=sys.stderr)
        return 2
    if secs <= 0:
        print("error: --secs must be positive — a mode with no deadline is a runaway",
              file=sys.stderr)
        return 2

    if name != "tour" and name not in MODES:
        print(f"unknown mode {name!r}. one of: {', '.join(MODES)} | tour", file=sys.stderr)
        return 2
    # Claim the power BEFORE touching the block — including the `rest` in the finally
    # below, which would otherwise post a level into a pattern we were refused.
    how, why = _claim(f"hr_modes {name}")
    if why:
        print(f"REFUSED: {why}", file=sys.stderr)
        return 3

    signal.signal(signal.SIGTERM, _sig)
    signal.signal(signal.SIGINT, _sig)
    try:
        if name == "tour":
            for m in ("mirror", "punish", "earned", "gate", "cooldown", "mixed", "reverse"):
                if _stop["flag"]:
                    break
                run_mode(m, secs, cap, capfile=capfile)
                time.sleep(1.5)
            log("=== TOUR complete — rested at 1% (link held) ===")
        elif name in MODES:
            run_mode(name, secs, cap, capfile=capfile, **kw)
        else:
            print(f"unknown mode {name!r}. one of: {', '.join(MODES)} | tour", file=sys.stderr)
            return 2
    finally:
        try:
            rest(cap)
        except Exception:
            pass
        if how == "new":
            k250_control.hr_lock_release()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
