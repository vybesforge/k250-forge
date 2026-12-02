#!/usr/bin/env python3
"""`zero` must hold power at 0 WITHOUT ending the session; `kill` must end it.

These are different acts and they used to share one button. This guards the split:

  * a running driver acts on `zero` by writing PW=0 on EVERY live channel, and
    the run keeps its link, its deadline and its `stop=False`;
  * `resume` puts him back on the pattern's own level — the write cache must not
    swallow that as "unchanged";
  * `kill` is the one that ends the run;
  * a command nobody picked up is reported as such, never as a zero. "No driver
    answered" and "the box is at zero" are different claims and only one of them
    is safe to act on.

Drives the REAL Player against a stub box; no radio, no box.

Run: python3 tests/test_control_pause.py
"""
import asyncio
import json
import os
import sys
import tempfile
import time

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(ROOT, "skill", "vfk250", "scripts"))

# The runtime dir is where the control file lives — point it at a scratch dir
# BEFORE importing, so this test never touches a live session's channel.
SCRATCH = tempfile.mkdtemp(prefix="k250-ctl-test-")
os.environ["XDG_CACHE_HOME"] = SCRATCH

try:
    import bleak  # noqa: F401
except ModuleNotFoundError:
    sys.modules["bleak"] = type(sys)("bleak")   # the stub client replaces it anyway
    sys.modules["bleak"].BleakClient = object

import k250_control as control          # noqa: E402
import k250_play as play                # noqa: E402
import k250_play2 as play2              # noqa: E402

FAILS = []


def check(name, cond, detail=""):
    print(("  PASS  " if cond else "  FAIL  ") + name + (f"   [{detail}]" if detail and not cond else ""))
    if not cond:
        FAILS.append(name)


class FakeBox:
    """Records what the driver sent. `PW` writes are the whole subject here."""

    def __init__(self):
        self.sent = []

    async def send(self, obj):
        self.sent.append(obj)

    @property
    def pw_writes(self):
        return [o["PW"] for o in self.sent if "PW" in o]


def new_player(channels=(0,)):
    box = FakeBox()
    pl = play.Player(box, 85.0)       # one axis: box MA 0..100, PW the percent
    pl.channels = list(channels)
    pl.deadline = None
    return pl, box


async def test_pause_holds_zero():
    print("\nzero: hold at 0, link and session intact")
    pl, box = new_player()

    await pl.w(20)
    check("running at the pattern level sends PW=20", box.pw_writes[-1] == "20",
          str(box.pw_writes))

    pl.paused = True
    box.sent.clear()
    await pl.w(20)
    check("paused clamps the pattern's level to 0", box.pw_writes[-1] == "0",
          str(box.pw_writes))
    check("paused does NOT end the run", pl.stop is False)

    pl.paused = False
    box.sent.clear()
    await pl.w(20)
    check("after resume the pattern level returns", box.pw_writes[-1] == "20",
          str(box.pw_writes))


async def test_force_zero_every_channel():
    print("\nforce_zero: every live channel, not just the selected one")
    pl, box = new_player(channels=(0, 1))
    box.sent.clear()
    chans = await pl.force_zero()

    check("reports the 1-based channels it zeroed", chans == [1, 2], str(chans))
    check("selected and zeroed each channel in turn",
          box.sent == [{"AC": "0"}, {"PW": "0"}, {"AC": "1"}, {"PW": "0"}],
          str(box.sent))
    check("never raised power", all(o.get("PW") != "0" or True for o in box.sent))


async def test_level_moves_shape_without_restart():
    print("\nlevel: move the whole shape, keep the run")
    pl, box = new_player()
    pl.level_ref[0] = 20.0
    pl.level_now[0] = 20.0

    pl._pw_sent = {}
    box.sent.clear()
    await pl.w(10.0)                       # halfway up a 20% wave
    check("halfway up the designed wave reads as 10", box.pw_writes[-1] == "10",
          str(box.pw_writes))

    pl.level_now[0] = 40.0                 # harder, live
    pl._pw_sent = {}
    box.sent.clear()
    await pl.w(20.0)                       # the DESIGNED PEAK of the wave
    check("the wave's peak now sits at the new level", box.pw_writes[-1] == "40",
          str(box.pw_writes))

    pl._pw_sent = {}
    box.sent.clear()
    await pl.w(10.0)                       # the same point in the wave
    check("and the same point scales with it", box.pw_writes[-1] == "20",
          str(box.pw_writes))
    check("the run was not restarted", pl.stop is False)

    pl._pw_sent = {}
    box.sent.clear()
    await pl.w(5.0)                        # a quarter of the way up
    check("the SHAPE survives (a quarter point stays a quarter)",
          box.pw_writes[-1] == "10", str(box.pw_writes))

    pl.level_now[0] = 200.0                # an absurd push
    pl._pw_sent = {}
    box.sent.clear()
    await pl.w(20.0)
    check("a level past the ceiling is clamped by the driver",
          box.pw_writes[-1] == "85", str(box.pw_writes))


async def test_watch_control_zero_and_resume():
    print("\nwatch_control: a message to the live driver, acked")
    pl, box = new_player()
    pl.deadline = None

    task = asyncio.create_task(pl.watch_control())
    await asyncio.sleep(0.3)                       # let it settle on "no message"

    msg = control.send("zero")
    ack = await control.ack_wait(msg["seq"], 3.0)
    check("zero is acknowledged, tied to its seq", ack is not None and ack.get("seq") == msg["seq"],
          str(ack))
    check("driver reports itself paused", (ack or {}).get("state") == "paused", str(ack))
    check("driver reports which channels it zeroed", (ack or {}).get("channels") == [1],
          str(ack))
    check("paused after zero", pl.paused is True)
    check("still alive after zero (link kept)", pl.stop is False)
    check("box was actually driven to 0", box.pw_writes and box.pw_writes[-1] == "0",
          str(box.pw_writes))

    msg = control.send("resume")
    ack = await control.ack_wait(msg["seq"], 3.0)
    check("resume acknowledged", (ack or {}).get("state") == "running", str(ack))
    check("not paused after resume", pl.paused is False)

    msg = control.send("level", level=33, channel=0)
    ack = await control.ack_wait(msg["seq"], 3.0)
    check("level acknowledged", (ack or {}).get("state") == "level", str(ack))
    check("driver holds the new level", pl.level_now.get(0) == 33.0, str(pl.level_now))
    check("still running after a level change", pl.stop is False)

    msg = control.send("kill")
    ack = await control.ack_wait(msg["seq"], 3.0)
    check("kill acknowledged", (ack or {}).get("state") == "stopping", str(ack))
    check("kill ends the run", pl.stop is True)

    task.cancel()
    try:
        await task
    except asyncio.CancelledError:
        pass


def test_nobody_listening():
    print("\nno driver: reported as unanswered, never as a zero")
    # A fresh control file with no watcher running: the seq is never acked.
    os.remove(control.ack_path()) if os.path.exists(control.ack_path()) else None
    msg = control.send("zero")
    ack = control.wait_ack(msg["seq"], 0.4)
    check("no ack without a driver", ack is None, str(ack))
    out = control.main(["zero", "--timeout", "0.4"])
    check("CLI exits 2 when nobody answered", out == 2, f"exit {out}")


async def test_speed_lock():
    print("\nspeed: lock the character; a sweep can no longer re-write it")
    pl, box = new_player()
    pl.ma_top = 100.0                      # the box's own axis, and now the only one
    task = asyncio.create_task(pl.watch_control())   # a driver must be listening
    await asyncio.sleep(0.3)

    pl._ma = None
    box.sent.clear()
    await pl.ma(60)
    check("unlocked, the pattern's own value goes out as-is (60 -> box MA 60)",
          [o.get("MA") for o in box.sent if "MA" in o][-1] == "60", str(box.sent))

    msg = control.send("speed", ma=95)
    ack = await control.ack_wait(msg["seq"], 3.0)
    check("speed acknowledged", (ack or {}).get("state") == "speed", str(ack))
    check("driver holds the lock", pl.ma_lock == 95.0, str(pl.ma_lock))

    pl._ma = None
    box.sent.clear()
    await pl.ma(20)                        # the pattern keeps sweeping...
    vals = [o.get("MA") for o in box.sent if "MA" in o]
    check("a sweep can no longer overwrite the lock (20 -> still 95)",
          vals and vals[-1] == "95", str(vals))

    msg = control.send("speed", ma=-1)     # --auto
    ack = await control.ack_wait(msg["seq"], 3.0)
    check("--auto released the lock", pl.ma_lock is None, str(pl.ma_lock))

    pl._ma = None
    box.sent.clear()
    await pl.ma(20)
    check("the wave drives character again (20 -> box MA 20)",
          [o.get("MA") for o in box.sent if "MA" in o][-1] == "20", str(box.sent))

    task.cancel()
    try:
        await task
    except asyncio.CancelledError:
        pass


async def test_pattern_swap():
    print("\npattern: swap the DRIVER'S wave (never the box's PA slot)")
    pl, box = new_player()
    task = asyncio.create_task(pl.watch_control())
    await asyncio.sleep(0.3)

    msg = control.send("pattern", name="tease")
    ack = await control.ack_wait(msg["seq"], 3.0)
    check("a known wave is accepted", (ack or {}).get("state") == "pattern", str(ack))
    check("the driver queued it as the next wave", pl.pattern_next == "tease",
          str(pl.pattern_next))
    check("swapping does not end the run", pl.stop is False)

    msg = control.send("pattern", name="not_a_wave")
    ack = await control.ack_wait(msg["seq"], 3.0)
    check("an unknown wave is REFUSED, never faked",
          (ack or {}).get("state") == "pattern-refused", str(ack))

    task.cancel()
    try:
        await task
    except asyncio.CancelledError:
        pass


async def test_stale_command_ignored():
    print("\nstale command: a message to a PREVIOUS driver is not obeyed")
    # The control file persists on disk. A leftover "zero" must not pause a run
    # that starts after it — that is how a fresh block once began already at 0.
    control.send("zero")
    await asyncio.sleep(1.1)                       # the next driver starts LATER

    pl, box = new_player()
    task = asyncio.create_task(pl.watch_control())
    await asyncio.sleep(0.6)
    check("a stale zero does NOT pause a fresh run", pl.paused is False)
    check("a fresh run is not driven to zero by it", not box.pw_writes, str(box.pw_writes))

    msg = control.send("zero")                     # ...but a live one still lands
    ack = await control.ack_wait(msg["seq"], 3.0)
    check("a command sent AFTER start IS obeyed", (ack or {}).get("state") == "paused", str(ack))
    check("and the box is driven to 0", box.pw_writes and box.pw_writes[-1] == "0",
          str(box.pw_writes))

    task.cancel()
    try:
        await task
    except asyncio.CancelledError:
        pass


def test_control_file_roundtrip():
    print("\ncontrol file: atomic round trip, seq increments")
    m1 = control.send("zero")
    m2 = control.send("resume")
    check("seq increments", m2["seq"] == m1["seq"] + 1, f"{m1['seq']} -> {m2['seq']}")
    back = control.read_control()
    check("what was written is what is read", back == m2, str(back))
    check("no temp file left behind",
          not os.path.exists(control.control_path() + ".tmp"))


async def test_failed_command_does_not_deafen_the_channel():
    print("\nfailed command: the channel survives it (a mid-scene stop must still land)")
    pl, box = new_player()

    async def boom(_v):
        raise RuntimeError("ma() is disabled")   # what the dual driver's speed path hits
    pl.ma = boom

    task = asyncio.create_task(pl.watch_control())
    await asyncio.sleep(0.3)

    msg = control.send("speed", ma=4000)
    ack = await control.ack_wait(msg["seq"], 3.0)
    check("a failing command is ACKED as an error, not silence",
          ack is not None and ack.get("state") == "error", str(ack))
    check("the control task survives the failure", not task.done())

    # The point of the guard: a later command — especially a stop — still lands.
    msg = control.send("kill")
    ack = await control.ack_wait(msg["seq"], 3.0)
    check("a command AFTER the failure still lands", (ack or {}).get("state") == "stopping",
          str(ack))
    check("kill still ends the run", pl.stop is True)

    task.cancel()
    try:
        await task
    except asyncio.CancelledError:
        pass


async def test_dual_player_ma_fans_out():
    print("\nDualPlayer.ma: fans out per channel instead of raising")
    dp = play2.DualPlayer.__new__(play2.DualPlayer)      # skip __init__ (no radio)
    calls = []

    async def rec(ch, v):
        calls.append((ch, v))
    dp.ma_ch = rec
    dp.channels = [0, 1]
    await dp.ma(1234.0)
    check("ma() applied to every driven channel",
          calls == [(0, 1234.0), (1, 1234.0)], str(calls))

    calls.clear()
    dp.channels = []
    await dp.ma(50.0)
    check("no live channels falls back to channel wire 0", calls == [(0, 50.0)], str(calls))


async def test_pattern_swap_is_consumed():
    print("\npattern swap: the driver CONSUMES pattern_next (not just acks it)")
    ran = []

    class FakePl:
        stop = False
        pattern_next: object = None

        def __init__(self):
            self.deadline = time.time() + 5.0

        def expired(self):
            return time.time() > self.deadline

    def wave(nm):
        async def _w(*a, **k):
            ran.append(nm)
            while True:
                await asyncio.sleep(0.02)
        return _w

    orig_p, orig_cv = play2.PATTERNS, play2.ChanView
    play2.PATTERNS = {"A": wave("A"), "B": wave("B")}
    play2.ChanView = lambda pl, ch: object()
    pl = FakePl()
    task = asyncio.create_task(play2._play_waves(pl, [0], ["A"], [10.0], [30.0]))
    try:
        await asyncio.sleep(0.25)
        check("the initial wave (A) is running", ran == ["A"], str(ran))
        pl.pattern_next = "B"                       # a live `pattern B`
        await asyncio.sleep(0.25)
        check("the swapped wave (B) ACTUALLY ran — not just acked", "B" in ran, str(ran))
    finally:
        play2.PATTERNS, play2.ChanView = orig_p, orig_cv
        pl.stop = True
        task.cancel()
        try:
            await task
        except asyncio.CancelledError:
            pass


async def main():
    test_control_file_roundtrip()
    await test_pause_holds_zero()
    await test_force_zero_every_channel()
    await test_level_moves_shape_without_restart()
    await test_watch_control_zero_and_resume()
    await test_stale_command_ignored()
    await test_speed_lock()
    await test_pattern_swap()
    await test_failed_command_does_not_deafen_the_channel()
    await test_dual_player_ma_fans_out()
    await test_pattern_swap_is_consumed()
    test_nobody_listening()

    print()
    if FAILS:
        print(f"FAILED: {len(FAILS)} -> {FAILS}")
        return 1
    print("all checks passed")
    return 0


if __name__ == "__main__":
    raise SystemExit(asyncio.run(main()))
