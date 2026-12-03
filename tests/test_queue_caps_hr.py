#!/usr/bin/env python3
"""Three guarantees, each proven against the REAL Player / control queue (no radio):

  1. CONTROL QUEUE   a zero/kill can never be overwritten by a later message.
                     Every message gets its own seq file; none is lost; kill goes first;
                     an HR `level` may lift a zero; nothing lifts a kill.
  2. ONE CEILING     no PW write ever exceeds the channel's ceiling — after level
                     scaling, slew, level 100, fractional ceilings, a hold being lifted.
  3. HR vs PATTERN   a heart-rate game and a pattern do not share a block: refused with
                     a plain reason, in every direction (game->pattern, pattern->game,
                     game->game, pattern swap mid-game, run_block start).
  +  AC / MA caches  `speed` re-sends MA; the channel select is re-asserted.

Run: python3 tests/test_queue_caps_hr.py
"""
import asyncio
import json
import math
import os
import random
import subprocess
import sys
import tempfile
import threading
import time

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(ROOT, "skill", "vfk250", "scripts"))
SCRATCH = tempfile.mkdtemp(prefix="k250-qch-test-")
os.environ["XDG_CACHE_HOME"] = SCRATCH
os.environ["K250_SKIP_ADAPTER_CYCLE"] = "1"

try:
    import bleak  # noqa: F401
except ModuleNotFoundError:
    sys.modules["bleak"] = type(sys)("bleak")
    sys.modules["bleak"].BleakClient = object

import k250_control as control          # noqa: E402
import k250_play as play                # noqa: E402
import k250_play2 as play2              # noqa: E402
import hr_modes as hm                   # noqa: E402

FAILS = []


def check(name, cond, detail=""):
    print(("  PASS  " if cond else "  FAIL  ") + name + (f"   [{detail}]" if detail and not cond else ""))
    if not cond:
        FAILS.append(name)


class FakeBox:
    def __init__(self):
        self.sent = []

    async def send(self, obj):
        self.sent.append(obj)

    def pw_by_channel(self):
        """[(channel, int PW)] — the channel the box had selected when each PW arrived."""
        sel, out = None, []
        for o in self.sent:
            if "AC" in o:
                sel = int(o["AC"])
            if "PW" in o:
                out.append((sel, int(o["PW"])))
        return out


def reset_runtime():
    import shutil
    rt = control.runtime_dir()
    shutil.rmtree(rt, ignore_errors=True)
    os.makedirs(rt, exist_ok=True)


def new_dual(cap1=30.0, cap2=12.6):
    box = FakeBox()
    pl = play2.DualPlayer(box, cap1, cap2)
    pl.channels = [0, 1]
    pl.pw_refresh = 0
    pl.ac_settle = 0.0
    pl.level_ref[0], pl.level_ref[1] = 10.0, 10.0
    return pl, box


def new_single(cap=20.0):
    box = FakeBox()
    pl = play.Player(box, cap)
    pl.channels = [0]
    pl.pw_refresh = 0
    pl.ac_settle = 0.0
    pl.level_ref[0] = 10.0
    return pl, box


async def drain(pl, task, secs=0.6):
    await asyncio.sleep(secs)
    task.cancel()
    try:
        await task
    except asyncio.CancelledError:
        pass


# ---------------------------------------------------------------- 1. the queue
def test_queue_unique_seqs_under_contention():
    print("\nqueue: concurrent senders never share or lose a seq")
    reset_runtime()
    got, lock = [], threading.Lock()

    def worker():
        for _ in range(25):
            m = control.send("level", level=5, channel=0)
            with lock:
                got.append(m["seq"])

    ts = [threading.Thread(target=worker) for _ in range(8)]
    [t.start() for t in ts]
    [t.join() for t in ts]
    check("200 sends -> 200 distinct seqs", len(set(got)) == 200, f"{len(set(got))}")
    check("seqs are contiguous 1..200", sorted(got) == list(range(1, 201)))
    check("every message is on disk", len(control.pending(0)) == 200)


async def test_zero_then_hr_level_in_one_poll():
    print("\nqueue: zero then an HR level in one poll — both land, in order")
    reset_runtime()
    pl, box = new_single(40.0)
    pl.level_now[0] = 10.0
    task = asyncio.create_task(pl.watch_control())
    await asyncio.sleep(0.2)
    z = control.send("zero")
    lv = control.send("level", level=35, channel=0, source="hr")   # same poll window
    za = await control.ack_wait(z["seq"], 3.0)
    la = await control.ack_wait(lv["seq"], 3.0)
    check("zero acked as zeroed", (za or {}).get("state") == "zeroed", str(za))
    check("then the HR level applied (HR may raise from a zero)",
          (la or {}).get("state") == "level" and 0 not in pl.zero_hold, str(la))
    check("acks are in send order", za and la and za["ts"] <= la["ts"])
    # the reverse order: level then zero -> the zero is the last word
    a = control.send("level", level=30, channel=0, source="hr")
    b = control.send("zero")
    await control.ack_wait(a["seq"], 3.0)
    bb = await control.ack_wait(b["seq"], 3.0)
    check("level then zero -> held at zero", (bb or {}).get("state") == "zeroed" and 0 in pl.zero_hold)
    box.sent.clear()
    for _ in range(5):
        await pl.w(30)
    check("pattern ticks stay at 0", {v for _, v in box.pw_by_channel()} == {0},
          str(box.pw_by_channel()))
    ul = control.send("level", level=22, channel=0)               # source=user
    ua = await control.ack_wait(ul["seq"], 3.0)
    check("a user level lifts the hold too", (ua or {}).get("state") == "level" and 0 not in pl.zero_hold,
          str(ua))
    await drain(pl, task, 0.1)


async def test_nothing_lifts_a_kill():
    print("\nkill/stop is final: no level (HR or person) re-energises a stopping run")
    reset_runtime()
    pl, box = new_single(40.0)
    task = asyncio.create_task(pl.watch_control())
    await asyncio.sleep(0.2)
    k = control.send("kill")
    h = control.send("level", level=30, channel=0, source="hr")
    await control.ack_wait(k["seq"], 3.0)
    ha = await control.ack_wait(h["seq"], 3.0)
    check("an HR level queued behind a kill is superseded",
          (ha or {}).get("state") == "superseded-by-kill", str(ha))
    await pl._apply_control({"seq": 999, "cmd": "level", "level": 30, "channel": 0,
                             "source": "hr"}, "level")
    check("a level reaching a stopped run is refused, nothing set", 0 not in pl.level_now)
    box.sent.clear()
    await pl.w(30)
    check("a stopped run writes no power", not [v for _, v in box.pw_by_channel() if v > 0])
    await drain(pl, task, 0.05)


async def test_kill_goes_first_and_supersedes():
    print("\nqueue: kill in a burst runs first; the rest cannot undo it")
    reset_runtime()
    pl, box = new_single(40.0)
    task = asyncio.create_task(pl.watch_control())
    await asyncio.sleep(0.2)
    a = control.send("level", level=30, channel=0)
    k = control.send("kill")
    b = control.send("level", level=31, channel=0)
    ka = await control.ack_wait(k["seq"], 3.0)
    aa = await control.ack_wait(a["seq"], 3.0)
    ba = await control.ack_wait(b["seq"], 3.0)
    check("kill acked stopping", (ka or {}).get("state") == "stopping", str(ka))
    check("the level sent BEFORE the kill is superseded",
          (aa or {}).get("state") == "superseded-by-kill", str(aa))
    check("the level sent AFTER the kill is superseded",
          (ba or {}).get("state") == "superseded-by-kill", str(ba))
    check("run is stopping", pl.stop is True)
    check("no level was applied", 0 not in pl.level_now, str(pl.level_now))
    await drain(pl, task, 0.1)


async def test_per_seq_acks_and_prune():
    print("\nqueue: every seq keeps its own ack; the queue stays small")
    reset_runtime()
    pl, box = new_single(40.0)
    task = asyncio.create_task(pl.watch_control())
    await asyncio.sleep(0.2)
    msgs = [control.send("level", level=10 + i, channel=0) for i in range(30)]
    acks = [await control.ack_wait(m["seq"], 3.0) for m in msgs]
    check("all 30 acked, each with its own seq",
          all(a and a["seq"] == m["seq"] for a, m in zip(acks, msgs, strict=True)))
    await asyncio.sleep(0.4)
    left = len(os.listdir(control.control_dir()))
    check("processed queue files are pruned (<= 8 kept)", left <= 8, str(left))
    check("old acks are pruned too", len(os.listdir(control.ack_dir())) <= 64)
    await drain(pl, task, 0.1)


async def test_backlog_is_not_obeyed_by_a_new_driver():
    print("\nqueue: what was said to a previous driver is not an order to this one")
    reset_runtime()
    control.send("kill")
    control.send("zero")

    pl, _ = new_single(40.0)
    task = asyncio.create_task(pl.watch_control())
    await asyncio.sleep(0.5)
    stop, hold = pl.stop, set(pl.zero_hold)
    await drain(pl, task, 0.05)
    check("fresh driver ignores the old kill and zero", stop is False and not hold,
          f"{stop} {hold}")


async def test_pattern_swap_both_channels():
    print("\npattern: a swap reaches BOTH channels in a dual run (or the one named)")
    reset_runtime()
    pl, box = new_dual(30.0, 30.0)
    pl.deadline = time.time() + 30
    pl.zero_hold.update({0, 1})
    task = asyncio.create_task(pl.watch_control())
    await asyncio.sleep(0.2)
    m = control.send("pattern", name="tease")
    a = await control.ack_wait(m["seq"], 3.0)
    check("acked on ch1 and ch2", (a or {}).get("channels") == [1, 2], str(a))
    check("lifts the hold on both", not pl.zero_hold)
    names = ["flat", "tide"]
    # drive _play_waves' swap step with the real code, stubbing the waves
    seen = []

    async def wave(view, base, peak, secs):
        seen.append((view._ch, None))
        await asyncio.sleep(10)
    real = dict(play2.PATTERNS)
    for n in ("flat", "tide", "tease", "swell"):
        play2.PATTERNS[n] = wave
    try:
        pl.pattern_next, pl.pattern_next_chans = "tease", None
        run = asyncio.create_task(play2._play_waves(pl, [0, 1], names, [5, 5], [5, 5]))
        await asyncio.sleep(0.3)
        check("both channels now play tease", names == ["tease", "tease"], str(names))
        pl.pattern_next, pl.pattern_next_chans = "swell", [1]
        await asyncio.sleep(0.3)
        check("a named channel swaps only that one", names == ["tease", "swell"], str(names))
        pl.stop = True
        await asyncio.wait_for(run, 3)
    finally:
        play2.PATTERNS.clear()
        play2.PATTERNS.update(real)
    await drain(pl, task, 0.05)

    pl, _ = new_single(30.0)
    task = asyncio.create_task(pl.watch_control())
    await asyncio.sleep(0.2)
    m = control.send("pattern", name="tide", channel=1)
    a = await control.ack_wait(m["seq"], 3.0)
    check("a pattern for an undriven channel is refused",
          (a or {}).get("state") == "pattern-refused", str(a))
    await drain(pl, task, 0.05)


# ---------------------------------------------------------------- 2. the ceiling
async def test_ceiling_never_exceeded_fuzz():
    print("\nceiling: no PW above the channel ceiling — fuzz, single and dual, level 100")
    rnd = random.Random(250)
    bad = []
    for trial in range(40):
        dual = trial % 2 == 0
        caps = (rnd.choice([10.0, 12.6, 30.0, 55.5, 100.0]), rnd.choice([5.0, 12.6, 25.0, 100.0]))
        if dual:
            pl, box = new_dual(*caps)
        else:
            pl, box = new_single(caps[0])
        pl.max_rate = rnd.choice([0.0, 0.0, 25.0, 400.0])
        chans = [0, 1] if dual else [0]
        for ch in chans:
            pl.level_ref[ch] = rnd.choice([1.0, 5.0, 10.0, 50.0])
            pl.level_now[ch] = 100.0                    # the worst case: level 100
        for _ in range(60):
            ch = rnd.choice(chans)
            r = rnd.random()
            if r < 0.07:
                await pl.force_zero([ch])
            elif r < 0.12:
                pl.zero_hold.discard(ch)
            elif r < 0.17:
                pl.level_now[ch] = rnd.choice([0.0, 50.0, 100.0])
            else:
                await pl.w_ch(ch, rnd.choice([0.0, 1.0, 12.6, 50.0, 99.9, 100.0, 250.0]))
            if rnd.random() < 0.2:
                await asyncio.sleep(0.003)
        for c, v in box.pw_by_channel():
            top = math.floor(pl.ceiling(c))
            if v > top or v < 0:
                bad.append((trial, c, v, top))
    check("2000+ fuzzed writes: none above floor(ceiling)", not bad, str(bad[:5]))


async def test_ceiling_cases():
    print("\nceiling: the named cases")
    pl, box = new_dual(30.0, 12.6)
    pl.level_now[0] = pl.level_now[1] = 100.0           # level 100, shape ref 10 -> x10
    await pl.w_ch(0, 50)
    await pl.w_ch(1, 50)
    got = dict(box.pw_by_channel())
    check("ch1 level 100 -> exactly its ceiling 30", got.get(0) == 30, str(got))
    check("ch2 fractional ceiling 12.6 never rounds UP to 13", got.get(1) == 12, str(got))

    pl, box = new_single(20.0)
    await pl.w_ch(1, 50)
    check("a channel with no ceiling is fail-closed at 0", box.pw_by_channel() == [(1, 0)],
          str(box.pw_by_channel()))

    check("channel_caps / cap_for are gone",
          not hasattr(pl, "channel_caps") and not hasattr(pl, "cap_for")
          and not hasattr(pl, "ma_cap") and not hasattr(pl, "hardcap_for"))
    check("one ceiling map; ch1 hardcap is its alias", pl.ceilings == {0: 20.0} and pl.hardcap == 20.0)
    check("a ChanView reads its OWN channel's ceiling",
          play2.ChanView(new_dual(30.0, 12.6)[0], 1).hardcap == 12.6)

    pl, box = new_dual(30.0, 12.6)
    # slew must not carry an over-ceiling number either
    pl.max_rate = 1000.0
    pl.level_now[0] = pl.level_now[1] = 100.0
    for _ in range(5):
        await pl.w_ch(0, 100)
        await asyncio.sleep(0.01)
    check("with slew on and level 100, ch1 still tops out at 30",
          max(v for c, v in box.pw_by_channel() if c == 0) == 30)


async def test_zero_is_last_word_under_load():
    print("\nceiling/zero: ticks racing a zero — nothing non-zero lands after it")
    pl, box = new_dual(30.0, 30.0)
    pl.level_now[0] = pl.level_now[1] = 10.0
    stopflag = {"v": False}

    async def ticker(ch):
        while not stopflag["v"]:
            await pl.w_ch(ch, 25)
            await asyncio.sleep(0)

    ts = [asyncio.create_task(ticker(0)), asyncio.create_task(ticker(1))]
    await asyncio.sleep(0.1)
    await pl.force_zero()
    mark = len(box.sent)
    await asyncio.sleep(0.15)
    stopflag["v"] = True
    await asyncio.gather(*ts)
    after = box.sent[mark:]
    sel, nz = None, []
    for o in after:
        if "AC" in o:
            sel = int(o["AC"])
        if "PW" in o and int(o["PW"]) != 0:
            nz.append((sel, o["PW"]))
    check("after force_zero returned, every later PW is 0", not nz, str(nz[:5]))
    check("both channels got an explicit zero", {c for c, v in box.pw_by_channel() if v == 0} == {0, 1})


# ------------------------------------------------------------- AC / MA caches
async def test_ma_and_ac_cache():
    print("\ncaches: speed re-sends MA; the channel select is re-asserted")
    reset_runtime()
    pl, box = new_dual(30.0, 30.0)
    pl.pw_refresh = 60.0                 # long keepalive: only a cache bust can re-send
    pl.ac_refresh = 60.0
    task = asyncio.create_task(pl.watch_control())
    await asyncio.sleep(0.2)
    await pl.ma(60)
    n1 = sum(1 for o in box.sent if "MA" in o)
    await pl.ma(60)
    check("same MA twice -> sent once per channel (cache works)",
          sum(1 for o in box.sent if "MA" in o) == n1 == 2, str(box.sent))
    m = control.send("speed", ma=60)
    await control.ack_wait(m["seq"], 3.0)
    check("`speed` clears the MA cache on every channel and re-sends",
          sum(1 for o in box.sent if "MA" in o) >= n1 + 2, str(box.sent))
    await drain(pl, task, 0.05)

    pl, box = new_single(30.0)
    pl.ac_refresh = 0.05
    await pl.w_ch(0, 10)
    n_ac = sum(1 for o in box.sent if "AC" in o)
    await pl.w_ch(0, 11)
    check("same channel inside the window: no extra AC",
          sum(1 for o in box.sent if "AC" in o) == n_ac)
    await asyncio.sleep(0.08)
    await pl.w_ch(0, 12)
    check("after ac_refresh the AC select is re-asserted",
          sum(1 for o in box.sent if "AC" in o) == n_ac + 1)
    pl.ac_refresh = 60.0
    box.sent.clear()
    await pl.force_zero()
    check("a zero ALWAYS re-sends AC first", [list(o)[0] for o in box.sent][:2] == ["AC", "PW"],
          str(box.sent))


# ---------------------------------------------------------- 3. HR vs pattern
def fake_other_pid():
    """A live process that is not us (a stand-in for another HR game)."""
    return subprocess.Popen(["sleep", "30"])


def test_hr_modes_refuse_a_pattern():
    print("\nHR: a game refuses to start on a non-flat block")
    reset_runtime()
    control.write_driver_state(["tide"], [0])
    check("tide is an allowed HR carrier", control.carrier_problem(["tide"]) is None)
    check("so is flat", control.carrier_problem(["flat", "flat"]) is None)
    control.write_driver_state(["swell"], [0])
    before = control.latest_seq()
    hm.run_mode("mirror", 1.0, 30.0, calib=False)
    check("hr_modes.run_mode returns without posting anything", control.latest_seq() == before)
    check("and takes no HR lock", control.hr_lock_holder() is None)
    check("main() refuses with exit 3", hm.main(["mirror", "--cap", "30", "--secs", "1"]) == 3)
    check("main() sent nothing (no rest() into the pattern)", control.latest_seq() == before)
    check("the reason names the fix", "flat" in (control.carrier_problem(["swell"]) or ""))

    control.write_driver_state(["flat", "swell"], [0, 1])
    check("a dual block with ANY non-flat channel is refused too",
          hm.main(["mirror", "--cap", "30", "--secs", "1"]) == 3)

    control.write_driver_state(["flat"], [0])
    how, why = hm._claim("test")
    check("a flat block is accepted and the lock is taken", how == "new" and why is None
          and control.hr_lock_holder() is not None, f"{how} {why}")
    check("re-claiming from the same process is allowed (tour)",
          hm._claim("again")[0] == "mine")
    control.hr_lock_release()
    check("release removes it", control.hr_lock_holder() is None)

    # driver gone (dead pid) -> state ignored, not a refusal
    st = control._state_path()
    with open(st, "w") as f:
        json.dump({"pid": 2 ** 22 + 12345, "patterns": ["tide"], "channels": [0]}, f)
    check("a dead driver's state is ignored", control.read_driver_state() is None)


def test_one_game_at_a_time_and_stale_locks():
    print("\nHR: one game at a time; a dead game's lock is replaced")
    reset_runtime()
    other = fake_other_pid()
    try:
        with open(control._lock_path(), "w") as f:
            json.dump({"pid": other.pid, "who": "hr_drive", "ts": time.time()}, f)
        how, why = hm._claim("hr_modes mirror")
        check("second game refused while the first is alive", how is None and "already running" in why,
              f"{how} {why}")
        check("main() exit 3", hm.main(["mirror", "--cap", "30", "--secs", "1"]) == 3)
    finally:
        other.kill()
        other.wait()
    check("a lock whose pid is dead counts as free", control.hr_lock_holder() is None)
    check("and can be taken over", control.hr_lock_acquire("x") == "new")
    control.hr_lock_release()


async def test_pattern_swap_refused_during_game():
    print("\nHR: the driver refuses a pattern swap while a game owns the power")
    reset_runtime()
    other = fake_other_pid()
    try:
        with open(control._lock_path(), "w") as f:
            json.dump({"pid": other.pid, "who": "hr_modes mirror", "ts": time.time()}, f)
        pl, _ = new_single(40.0)
        task = asyncio.create_task(pl.watch_control())
        await asyncio.sleep(0.2)
        m = control.send("pattern", name="swell")
        a = await control.ack_wait(m["seq"], 3.0)
        check("pattern swell refused", (a or {}).get("state") == "pattern-refused"
              and a.get("why") == "hr-game", str(a))
        check("nothing queued for the swap loop", pl.pattern_next is None)
        m = control.send("pattern", name="flat")
        a = await control.ack_wait(m["seq"], 3.0)
        check("pattern flat is still allowed", (a or {}).get("state") == "pattern", str(a))
        m = control.send("pattern", name="tide")
        a = await control.ack_wait(m["seq"], 3.0)
        check("pattern tide is allowed too", (a or {}).get("state") == "pattern", str(a))
        await drain(pl, task, 0.05)
    finally:
        other.kill()
        other.wait()
    reset_runtime()
    pl, _ = new_single(40.0)
    task = asyncio.create_task(pl.watch_control())
    await asyncio.sleep(0.2)
    m = control.send("pattern", name="tide")
    a = await control.ack_wait(m["seq"], 3.0)
    check("with no game running, tide swaps as before", (a or {}).get("state") == "pattern", str(a))
    await drain(pl, task, 0.05)


def test_run_block_refuses_pattern_while_game():
    print("\nHR: run_block will not start a pattern under a running game")
    import run_block
    reset_runtime()
    other = fake_other_pid()
    try:
        with open(control._lock_path(), "w") as f:
            json.dump({"pid": other.pid, "who": "hr_drive", "ts": time.time()}, f)
        rc = run_block.main(["--cap", "50", "--level", "30", "--secs", "60", "--pattern", "swell"])
        check("run_block --pattern swell -> exit 3", rc == 3, str(rc))
        rc = run_block.main(["--cap", "50", "--level", "30", "--secs", "60", "--pattern", "flat",
                             "--cap2", "25", "--level2", "10", "--pattern2", "swell"])
        check("a non-carrier pattern2 is refused too", rc == 3, str(rc))
    finally:
        other.kill()
        other.wait()


def test_hr_drive_driver_mode_refuses():
    print("\nHR: hr_drive driver mode follows the same rules")
    import hr_drive
    reset_runtime()
    control.write_driver_state(["swell"], [0])
    before = control.latest_seq()
    check("driver mode on a pattern block -> exit 3",
          hr_drive.main(["--cap", "30", "--level", "10"]) == 3)
    check("it posted nothing", control.latest_seq() == before)
    check("and holds no lock", control.hr_lock_holder() is None)
    reset_runtime()


def test_driver_state_roundtrip():
    print("\nstate: the driver publishes what it plays, and removes it on exit")
    reset_runtime()
    pl, _ = new_single(30.0)
    pl.patterns_running = ["flat"]
    pl.publish_state()
    st = control.read_driver_state()
    check("state is readable and ours", st and st["pid"] == os.getpid() and st["patterns"] == ["flat"],
          str(st))
    pl.patterns_running[0] = "tide"
    pl.publish_state()
    check("a swap updates it", control.read_driver_state()["patterns"] == ["tide"])
    control.clear_driver_state()
    check("clear removes it", control.read_driver_state() is None)


async def main():
    test_queue_unique_seqs_under_contention()
    await test_zero_then_hr_level_in_one_poll()
    await test_nothing_lifts_a_kill()
    await test_kill_goes_first_and_supersedes()
    await test_pattern_swap_both_channels()
    await test_per_seq_acks_and_prune()
    await test_backlog_is_not_obeyed_by_a_new_driver()
    await test_ceiling_never_exceeded_fuzz()
    await test_ceiling_cases()
    await test_zero_is_last_word_under_load()
    await test_ma_and_ac_cache()
    test_hr_modes_refuse_a_pattern()
    test_one_game_at_a_time_and_stale_locks()
    await test_pattern_swap_refused_during_game()
    test_run_block_refuses_pattern_while_game()
    test_hr_drive_driver_mode_refuses()
    test_driver_state_roundtrip()
    print()
    if FAILS:
        print(f"FAILED: {len(FAILS)} -> {FAILS}")
        return 1
    print("QUEUE / CEILING / HR-EXCLUSIVITY: PASS — all checks")
    return 0


if __name__ == "__main__":
    raise SystemExit(asyncio.run(main()))
