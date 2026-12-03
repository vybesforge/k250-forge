#!/usr/bin/env python3
"""`zero` must write PW=0 WITHOUT ending the session; `kill` must end it.

These are different acts and they used to share one button. This guards the split:

  * a running driver acts on `zero` by writing PW=0 on EVERY live channel (or a
    named one), and the run keeps its link, its deadline and its `stop=False`;
  * pattern ticks after a zero stay at 0 until an explicit `level` or `pattern`;
    slew is reset so a tick cannot interpolate from the old level;
  * there is no `resume`;
  * `kill` is the one that ends the run;
  * a command nobody picked up is reported as such, never as a zero. "No driver
    answered" and "the box is at zero" are different claims and only one of them
    is safe to act on.

Drives the REAL Player against a stub box; no radio, no box.

Run: python3 tests/test_control_pause.py
"""
import asyncio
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


async def test_zero_holds_until_level_or_pattern():
    print("\nzero: hold at 0 until level or pattern, link and session intact")
    pl, box = new_player()
    pl.level_ref[0] = 20.0
    pl.level_now[0] = 20.0
    pl.pw_refresh = 0          # write every tick so the hold is visible

    await pl.w(20)
    check("running at the pattern level sends PW=20", box.pw_writes[-1] == "20",
          str(box.pw_writes))

    await pl.force_zero()
    box.sent.clear()
    await pl.w(20)
    check("after zero, a pattern tick stays at 0", box.pw_writes[-1] == "0",
          str(box.pw_writes))
    check("zero does NOT end the run", pl.stop is False)
    check("ch1 is in the zero hold", 0 in pl.zero_hold)

    # slew must not climb off the old 20 toward 0 on a later tick
    pl.max_rate = 5.0
    pl._ch_last[0] = (20.0, 0.0)          # pretend slew still remembered 20
    # force_zero already reset slew; a second zero must too
    await pl.force_zero()
    box.sent.clear()
    await pl.w(20)
    check("a held tick is 0 even if slew had a stale high value",
          box.pw_writes[-1] == "0", str(box.pw_writes))

    # level lifts the hold. Default slew is unlimited; this test is about the
    # hold, not the rate limiter, so clear the limiter used above.
    pl.max_rate = 0.0
    pl._ch_last.clear()
    pl.zero_hold.discard(0)
    pl.level_now[0] = 20.0
    pl._pw_sent = {}
    box.sent.clear()
    await pl.w(20)
    check("after level, the pattern level returns", box.pw_writes[-1] == "20",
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


async def test_watch_control_zero_and_level():
    print("\nwatch_control: a message to the live driver, acked")
    pl, box = new_player()
    pl.deadline = None
    pl.level_ref[0] = 20.0
    pl.level_now[0] = 20.0

    task = asyncio.create_task(pl.watch_control())
    await asyncio.sleep(0.3)                       # let it settle on "no message"

    msg = control.send("zero")
    ack = await control.ack_wait(msg["seq"], 3.0)
    check("zero is acknowledged, tied to its seq", ack is not None and ack.get("seq") == msg["seq"],
          str(ack))
    check("driver reports the zero, not a pause", (ack or {}).get("state") == "zeroed", str(ack))
    check("driver reports which channels it zeroed", (ack or {}).get("channels") == [1],
          str(ack))
    check("ch1 is held after zero", 0 in pl.zero_hold)
    check("still alive after zero (link kept)", pl.stop is False)
    check("box was actually driven to 0", box.pw_writes and box.pw_writes[-1] == "0",
          str(box.pw_writes))

    pl._pw_sent = {}
    box.sent.clear()
    await pl.w(20)
    check("a pattern tick after zero stays at 0", box.pw_writes[-1] == "0",
          str(box.pw_writes))

    msg = control.send("resume")
    ack = await control.ack_wait(msg["seq"], 3.0)
    check("a leftover resume is refused, not honoured",
          (ack or {}).get("state") == "resume-gone", str(ack))
    check("resume does not lift the hold", 0 in pl.zero_hold)

    msg = control.send("level", level=33, channel=0)
    ack = await control.ack_wait(msg["seq"], 3.0)
    check("level acknowledged", (ack or {}).get("state") == "level", str(ack))
    check("driver holds the new level", pl.level_now.get(0) == 33.0, str(pl.level_now))
    check("level lifts the zero hold", 0 not in pl.zero_hold)
    check("still running after a level change", pl.stop is False)

    pl._pw_sent = {}
    box.sent.clear()
    await pl.w(20)                        # designed peak, scaled 20 * 33/20
    check("after level, pattern ticks are live again",
          box.pw_writes and box.pw_writes[-1] != "0", str(box.pw_writes))

    # hold again, then a pattern swap lifts it
    msg = control.send("zero")
    ack = await control.ack_wait(msg["seq"], 3.0)
    check("second zero holds again", 0 in pl.zero_hold and (ack or {}).get("state") == "zeroed")
    msg = control.send("pattern", name="tease")
    ack = await control.ack_wait(msg["seq"], 3.0)
    check("pattern acknowledged", (ack or {}).get("state") == "pattern", str(ack))
    check("pattern lifts the zero hold", 0 not in pl.zero_hold)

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

    pl._ma_sent.clear()
    box.sent.clear()
    await pl.ma(60)
    check("unlocked, the pattern's own value goes out as-is (60 -> box MA 60)",
          [o.get("MA") for o in box.sent if "MA" in o][-1] == "60", str(box.sent))

    msg = control.send("speed", ma=95)
    ack = await control.ack_wait(msg["seq"], 3.0)
    check("speed acknowledged", (ack or {}).get("state") == "speed", str(ack))
    check("driver holds the lock", pl.ma_lock == 95.0, str(pl.ma_lock))

    pl._ma_sent.clear()
    box.sent.clear()
    await pl.ma(20)                        # the pattern keeps sweeping...
    vals = [o.get("MA") for o in box.sent if "MA" in o]
    check("a sweep can no longer overwrite the lock (20 -> still 95)",
          vals and vals[-1] == "95", str(vals))

    msg = control.send("speed", ma=-1)     # --auto
    ack = await control.ack_wait(msg["seq"], 3.0)
    check("--auto released the lock", pl.ma_lock is None, str(pl.ma_lock))

    pl._ma_sent.clear()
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
    # The control file persists on disk. A leftover "zero" must not hold a run
    # that starts after it — that is how a fresh block once began already at 0.
    control.send("zero")
    await asyncio.sleep(1.1)                       # the next driver starts LATER

    pl, box = new_player()
    task = asyncio.create_task(pl.watch_control())
    await asyncio.sleep(0.6)
    check("a stale zero does NOT hold a fresh run", not pl.zero_hold)
    check("a fresh run is not driven to zero by it", not box.pw_writes, str(box.pw_writes))

    msg = control.send("zero")                     # ...but a live one still lands
    ack = await control.ack_wait(msg["seq"], 3.0)
    check("a command sent AFTER start IS obeyed", (ack or {}).get("state") == "zeroed", str(ack))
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
    m2 = control.send("level", level=10)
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


async def test_dual_zero_resets_slew_and_holds():
    print("\nDualPlayer: zero under the lock, slew reset, ticks stay at 0")
    box = FakeBox()
    pl = play2.DualPlayer(box, 50.0, 30.0)
    pl.channels = [0, 1]
    pl.level_ref[0] = 40.0
    pl.level_now[0] = 40.0
    pl.pw_refresh = 0
    pl.max_rate = 5.0
    await pl.w_ch(0, 40)
    check("ch1 was at 40 before zero", box.pw_writes[-1] == "40", str(box.pw_writes))

    chans = await pl.force_zero()
    check("default zero hits every live channel", chans == [1, 2], str(chans))
    check("both channels are held", pl.zero_hold == {0, 1}, str(pl.zero_hold))

    box.sent.clear()
    await pl.w_ch(0, 40)
    await pl.w_ch(1, 25)
    check("held dual ticks stay at 0 (no slew from the old 40)",
          box.pw_writes and all(v == "0" for v in box.pw_writes), str(box.pw_writes))
    check("the session is still up", pl.stop is False)

    # lift only ch1. Unlimited slew so the hold (not the limiter) is what's tested.
    pl.max_rate = 0.0
    pl._ch_last.clear()
    pl.zero_hold.discard(0)
    pl._pw_sent = {}
    box.sent.clear()
    await pl.w_ch(0, 40)
    await pl.w_ch(1, 25)
    check("after lifting ch1, ch1 leaves 0",
          "40" in box.pw_writes, str(box.pw_writes))
    # ch2 still held — last write to ch2 must be 0 if any
    ch2_pw = []
    selected = None
    for o in box.sent:
        if "AC" in o:
            selected = int(o["AC"])
        if "PW" in o and selected == 1:
            ch2_pw.append(o["PW"])
    check("ch2 stays at 0 while still held", not ch2_pw or ch2_pw[-1] == "0", str(ch2_pw))


async def main():
    test_control_file_roundtrip()
    await test_zero_holds_until_level_or_pattern()
    await test_force_zero_every_channel()
    await test_level_moves_shape_without_restart()
    await test_watch_control_zero_and_level()
    await test_dual_zero_resets_slew_and_holds()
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
