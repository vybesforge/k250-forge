#!/usr/bin/env python3
"""The HR games, driven for real: shipped CLI, stub driver, no radio.

`test_hr_modes` proves the games' MATHS (bands, PW/MA bounds across a HR sweep) and
that the control channel acks. It does not prove that each game, run as the command
line actually runs it, puts messages on the wire — a game that silently posts nothing
looks exactly like a game that works.

So this drives each of the seven games through `hr_modes.main([mode, ...])` — the
shipped entry point — against a fake driver that accepts the control channel, fed by a
live HR trace. Per game it checks:

  * the game posted SPEED and LEVEL at all (silence is the failure that hides)
  * every speed message carries `ma` (the box's own number), never the retired `box_ma`
  * that `ma` is inside the box's axis, 1..99
  * no level message exceeds the caller's cap
  * power AND character both actually moved (not pinned at one value)

SLOW ON PURPOSE: each game calibrates for ~6 s off the trace, so the full sweep is
about a minute. It is therefore opt-in:

    K250_TOUR_TEST=1 python3 tests/test_hr_games_tour.py          # all seven (~60 s)
    K250_TOUR_TEST=1 K250_TOUR_MODES=gate,mixed python3 tests/... # just those two
    K250_TOUR_TEST=1 K250_TOUR_FULL=1 python3 tests/...           # also the shipped `tour`

Without K250_TOUR_TEST=1 it prints a skip and exits 0, so the normal sweep stays fast.

No radio, no box, nothing written outside a scratch dir.

Run: K250_TOUR_TEST=1 python3 tests/test_hr_games_tour.py
"""
import json
import math
import os
import sys
import tempfile
import threading
import time

GAMES = ("mirror", "punish", "earned", "gate", "cooldown", "mixed", "reverse")
PER_MODE_SECS = os.environ.get("K250_TOUR_SECS", "2")
CAP = float(os.environ.get("K250_TOUR_CAP", "20"))

if os.environ.get("K250_TOUR_TEST") != "1":
    print("hr games tour: SKIPPED (set K250_TOUR_TEST=1 to run; it takes ~1 minute, "
          "because every game calibrates for 6 s off the trace)")
    raise SystemExit(0)

SCRATCH = tempfile.mkdtemp(prefix="hr-tour-test-")
os.environ["XDG_CACHE_HOME"] = SCRATCH
TRACE = os.path.join(SCRATCH, "hr-live.jsonl")
os.environ["K250_HR_TRACE"] = TRACE

SCRIPTS = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))),
                       "skill", "vfk250", "scripts")
sys.path.insert(0, SCRIPTS)

import k250_codec                                    # noqa: E402
import hr_modes as hm                                # noqa: E402

RUNTIME = k250_codec.runtime_dir()
os.makedirs(RUNTIME, exist_ok=True)

FAILS = []


def check(name, ok, detail=""):
    print(("  ok    " if ok else "  FAIL  ") + name +
          (f"   [{detail}]" if detail and not ok else ""))
    if not ok:
        FAILS.append(name)


class TraceWriter(threading.Thread):
    """A live strap: a fresh sample every second, wandering in a normal band."""

    def __init__(self):
        super().__init__(daemon=True)
        self._stop = False
        self.t0 = time.time()

    def run(self):
        while not self._stop:
            ph = (time.time() - self.t0) / 6.0 * 2 * math.pi
            with open(TRACE, "a") as f:
                f.write(json.dumps({"hr": round(78.0 + 12.0 * math.sin(ph), 1),
                                    "t": time.time()}) + "\n")
            time.sleep(1.0)


class FakeDriver(threading.Thread):
    """Accepts the control channel exactly as a running block does: reads the message,
    acks its seq. Records everything it was asked to do."""

    def __init__(self):
        super().__init__(daemon=True)
        self._stop = False
        self.seen = []

    def run(self):
        ctl = os.path.join(RUNTIME, "control.json")
        ack = os.path.join(RUNTIME, "control-ack.json")
        last = None
        while not self._stop:
            try:
                with open(ctl) as f:
                    msg = json.load(f)
                if msg.get("seq") != last:
                    last = msg.get("seq")
                    self.seen.append(msg)
                    with open(ack + ".tmp", "w") as f:
                        json.dump({"seq": msg["seq"], "cmd": msg.get("cmd"),
                                   "state": msg.get("cmd"), "pid": 1}, f)
                    os.replace(ack + ".tmp", ack)
            except Exception:
                pass
            time.sleep(0.02)


def judge(label, msgs):
    """One game's messages: did it drive, in the box's units, inside the cap?"""
    speed = [m for m in msgs if m.get("cmd") == "speed"]
    level = [m for m in msgs if m.get("cmd") == "level"]
    check(f"{label}: drove SPEED", bool(speed), f"{len(speed)} messages")
    check(f"{label}: drove LEVEL", bool(level), f"{len(level)} messages")
    check(f"{label}: speed uses ma, never the retired box_ma",
          all("ma" in m and "box_ma" not in m for m in speed),
          str([m for m in speed if "ma" not in m or "box_ma" in m][:2]))
    check(f"{label}: ma inside the box's 1..99",
          all(1 <= float(m["ma"]) <= 99 for m in speed if "ma" in m),
          str([m for m in speed if "ma" in m and not 1 <= float(m["ma"]) <= 99][:3]))
    check(f"{label}: no level above the cap ({CAP:g})",
          all(float(m["level"]) <= CAP for m in level),
          str([m for m in level if float(m["level"]) > CAP][:3]))
    check(f"{label}: power moved", len({m["level"] for m in level}) > 1,
          str(sorted({m["level"] for m in level})[:8]))
    check(f"{label}: character moved", len({float(m["ma"]) for m in speed}) > 1,
          str(sorted({float(m["ma"]) for m in speed})[:8]))


def main():
    trace = TraceWriter()
    trace.start()
    time.sleep(1.2)
    drv = FakeDriver()
    drv.start()
    time.sleep(0.3)

    subset = os.environ.get("K250_TOUR_MODES", "").strip()
    games = [g.strip() for g in subset.split(",") if g.strip()] if subset else list(GAMES)
    bad = [g for g in games if g not in GAMES]
    if bad:
        print(f"unknown game(s) {bad}; one of {', '.join(GAMES)}")
        return 2

    for g in games:
        print(f"\n=== {g} (cap {CAP:g}, {PER_MODE_SECS}s) ===")
        before = len(drv.seen)
        rc = hm.main([g, "--cap", str(CAP), "--secs", PER_MODE_SECS])
        time.sleep(0.4)
        check(f"{g}: exited 0", rc == 0, f"rc={rc}")
        judge(g, drv.seen[before:])

    if os.environ.get("K250_TOUR_FULL") == "1":
        print("\n=== tour (all seven back to back, as shipped) ===")
        before = len(drv.seen)
        rc = hm.main(["tour", "--cap", str(CAP), "--secs", PER_MODE_SECS])
        time.sleep(0.4)
        check("tour: exited 0", rc == 0, f"rc={rc}")
        check("tour: seven games each posted something",
              len(drv.seen[before:]) >= 7, f"{len(drv.seen[before:])} messages")

    drv._stop = True
    trace._stop = True
    drv.join(timeout=2)

    print()
    if FAILS:
        print(f"HR GAMES: FAIL — {len(FAILS)} check(s): {FAILS}")
        return 1
    print(f"HR GAMES: PASS — {len(games)} game(s) drove the stub box, in the box's own "
          f"units, inside the cap")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
