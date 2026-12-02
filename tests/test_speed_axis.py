#!/usr/bin/env python3
"""The MA axis: ONE unit, one range, one direction — the box's own.

This file has been rewritten twice, and the history is the lesson.

It started guarding a translation: the CLI spoke the box's `0..100` and the driver spoke
its own `0..2500` "engine" axis, so something had to convert, and the conversion was
wrong in three ways at once (a hardcoded `x25`, a receiver that rescaled again, a clamp
that pinned the box at 100 for anything over 8000). Then it guarded an INVERSION: the
engine's axis ran 0 = buzziest while the box's runs 0 = slowest, so `ma()` flipped every
value on the way out. That flip was correct, but it existed only to reconcile two axes.

There is one axis now. MA is the box's own number, 0 = slowest, 100 = fastest, and it is
sent as written. So this file guards the ABSENCE of a conversion:

  * `speed N` takes the box's MA, 0..100, and sends it unchanged;
  * anything outside that range is REFUSED before a message is written;
  * `ma()` clamps to the top and sends the value; nothing is scaled, nothing is flipped;
  * no numeric literal anywhere in the engine's MA calls is an engine-scale number --
    a `pl.ma(2500)` sneaking back in is how the old second axis would return.

The direction itself is not provable in software: it was settled by FEEL on the box
(2026-12-01, wearer, flat power). `docs/ON-THE-BOX.md` step 4 is the check that catches a
lost direction, and it needs the pads.

No radio, no box.

Run: python3 tests/test_speed_axis.py
"""
import os
import re
import sys
import tempfile

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
SCRIPTS = os.path.join(ROOT, "skill", "vfk250", "scripts")
sys.path.insert(0, SCRIPTS)

# Point the runtime dir at a scratch dir BEFORE importing, so this test can never
# touch a live session's control channel.
SCRATCH = tempfile.mkdtemp(prefix="k250-speed-test-")
os.environ["XDG_CACHE_HOME"] = SCRATCH

try:
    import bleak  # noqa: F401
except ModuleNotFoundError:
    sys.modules["bleak"] = type(sys)("bleak")
    sys.modules["bleak"].BleakClient = object

import k250_control as control          # noqa: E402
import k250_play as play                # noqa: E402

FAILS = []


def check(name, cond, detail=""):
    print(("  ok    " if cond else "  FAIL  ") + name +
          (f"   [{detail}]" if detail and not cond else ""))
    if not cond:
        FAILS.append(name)


class FakeBox:
    def __init__(self):
        self.sent = []

    async def send(self, obj):
        self.sent.append(obj)

    @property
    def ma_writes(self):
        return [o["MA"] for o in self.sent if "MA" in o]


# --------------------------------------------------------------- the CLI units
def test_cli_speaks_the_box_axis():
    print("\nCLI: `speed N` is the box's MA (0..100) and is sent unchanged")

    seen = {}

    def fake_send(cmd, **kw):
        seen["cmd"], seen["kw"] = cmd, kw
        return {"seq": 1}

    real_send, real_wait = control.send, control.wait_ack
    control.send = fake_send
    control.wait_ack = lambda seq, timeout: {"state": "speed", "pid": 1, "seq": seq}
    try:
        for val, want in (("80", 80.0), ("0", 0.0), ("100", 100.0), ("37", 37.0)):
            seen.clear()
            rc = control.main(["speed", val, "--quiet"])
            check(f"`speed {val}` is accepted", rc == 0, f"rc={rc}")
            check(f"`speed {val}` goes out as {want:g}, unaltered",
                  seen.get("kw", {}).get("ma") == want, str(seen))

        seen.clear()
        rc = control.main(["speed", "--auto", "--quiet"])
        check("`speed --auto` releases the lock", rc == 0, f"rc={rc}")
        check("--auto sends the driver's -1 sentinel",
              seen.get("kw", {}).get("ma") == -1.0, str(seen))

        # The values that used to saturate the box are REFUSED, not clamped.
        for bad in ("8000", "2500", "101", "-1"):
            seen.clear()
            rc = control.main(["speed", bad, "--quiet"])
            check(f"`speed {bad}` is REFUSED, not clamped",
                  rc == 2 and not seen, f"rc={rc} seen={seen}")
    finally:
        control.send, control.wait_ack = real_send, real_wait


# ------------------------------------------------------------ the driver side
async def test_driver_sends_it_as_written():
    print("\ndriver: the value is the box's, and it goes out as written")
    box = FakeBox()
    pl = play.Player(box, 100.0)
    pl.channels = [0]
    pl.deadline = None

    for v, want in ((0, "0"), (37, "37"), (100, "100")):
        await pl.ma(v)
        check(f"ma({v}) -> box MA {want}", box.ma_writes[-1] == want, str(box.ma_writes))

    await pl.ma(4000)
    check("ma(4000) clamps to the box's top (100), never wraps or errors",
          box.ma_writes[-1] == "100", str(box.ma_writes))

    await pl.ma(-5)
    check("ma(-5) clamps to 0", box.ma_writes[-1] == "0", str(box.ma_writes))


# ------------------------------------------------- the control message, too
async def test_the_message_is_the_number():
    print("\nthe control channel carries the same number (no box_ma, no conversion)")
    box = FakeBox()
    pl = play.Player(box, 100.0)
    pl.channels = [0]
    pl.deadline = None
    await pl._apply_control({"seq": 1, "cmd": "speed", "ma": 50}, "speed")
    check("speed ma=50 -> box write 50", box.ma_writes and box.ma_writes[-1] == "50",
          str(box.ma_writes))
    check("the lock holds the same number", pl.ma_lock == 50.0, str(pl.ma_lock))


# ------------------------------------------------------ the axis has no twin
def test_there_is_no_second_axis():
    print("\nthere is no second axis: no apex, no scaling, no inversion")
    check("the axis tops out at 100", play.Player(None, 100.0).ma_top == 100.0)
    check("MA_BOX_APEX is gone (it was the box's copy of our own axis)",
          not hasattr(play, "MA_BOX_APEX"))

    src = open(os.path.join(SCRIPTS, "k250_play.py"), encoding="utf-8").read()
    # THE guard that matters: an engine-scale literal in an MA call is exactly how the
    # 0..2500 axis would come back, and it would fail silently and feel wrong.
    lits = [int(m.group(1)) for m in re.finditer(r"pl\.ma\((\d+)\)", src)]
    lits += [float(m.group(1)) for m in re.finditer(r"pl\.ma\((\d+\.\d+)\)", src)]
    lits += [int(m.group(1)) for m in re.finditer(r"_ma_glide\(pl, *(\d+)", src)]
    over = sorted({v for v in lits if v > 100})
    check(f"no MA literal in the engine is over the axis ({len(lits)} checked)",
          not over, f"engine-scale values: {over}")

    check("nothing in the tree still says box_ma",
          not any("box_ma" in open(os.path.join(SCRIPTS, f), encoding="utf-8").read()
                  for f in ("k250_play.py", "k250_play2.py", "k250_control.py",
                            "hr_modes.py", "run_block.py")))
    check("--frequency is gone from the launchers",
          not any("--frequency" in open(os.path.join(SCRIPTS, f), encoding="utf-8").read()
                  for f in ("k250_play2.py", "run_block.py")))


# ------------------------------------------------------------------- firmware
def test_v2_only():
    print("\nthe axes are constants now, because there is only one firmware")
    check("the box refuses PA writes", play.PA_WRITABLE is False)
    check("the per-firmware table is gone", not hasattr(play, "FW_AXES"))
    check("the per-firmware helpers are gone",
          not any(hasattr(play, n) for n in
                  ("ma_box_max_for", "pw_scale_for", "pa_writable_for")))
    check("a 2.x major is what this driver accepts",
          play._major("2.00.09--v2.00.09") == "2")
    check("a 1.x box is refused (it must be updated first)", play._major("1.00.05") != "2")
    check("a missing FV is refused too", play._major("") == "")


async def main():
    test_cli_speaks_the_box_axis()
    await test_driver_sends_it_as_written()
    await test_the_message_is_the_number()
    test_there_is_no_second_axis()
    test_v2_only()
    print()
    if FAILS:
        print(f"SPEED AXIS: FAIL — {len(FAILS)} check(s): {FAILS}")
        return 1
    print("SPEED AXIS: PASS — all checks")
    return 0


if __name__ == "__main__":
    import asyncio
    raise SystemExit(asyncio.run(main()))
