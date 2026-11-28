#!/usr/bin/env python3
"""K250-4S live controller — ONE persistent BLE link, driven from a FIFO.

Why this exists: a fresh BLE connection costs ~5.7 s on this box (measured), while every
frame after that costs ~0.05 s. A spawned process per click therefore pays ~7 s to start
something that runs in milliseconds. Hold the link open and a run starts essentially at once.

Start (background):
  <repo>/venv/bin/python k250_ctl.py > /tmp/k250_ctl.log 2>&1 &
Drive it (the FIFO lives in the runtime dir, not the checkout — see runtime_dir()):
  printf '%s\n' 'run {"kind":"pattern","key":"tide","level":5,"secs":30}' > <repo>/ctl.fifo
  printf '%s\n' 'run {"kind":"stim","key":"edge/edge_1_continuous","level":20,"secs":60}' > <repo>/ctl.fifo
  printf '%s\n' stop         > <repo>/ctl.fifo     # abort the run AND zero the box
  printf '%s\n' read         > <repo>/ctl.fifo     # force a read-all
  printf '%s\n' read         > <repo>/ctl.fifo
  printf '%s\n' '{"PW":"10"}' > <repo>/ctl.fifo    # raw frame
  printf '%s\n' quit         > <repo>/ctl.fifo     # zero output + disconnect
  printf '%s\n' read         > <repo>/ctl.fifo

Two files in the same runtime dir, so other tools can find/call it:
  ctl.pid    — the live controller's pid. Absent/stale = no controller, use the spawn path.
  ctl.state  — the box's last reported state, so /status can still answer while the link
               is held (nothing else can connect while we hold it).

SAFETY: the box HOLDS power — it has no dead-man timer. So: every run zeroes on the way
out (finished, aborted, or failed), `stop` zeroes, `quit` zeroes, and a run has a hard
deadline. A held link means nothing else can reach the box, so anyone who needs to stop it
must come through here (or the physical kill switch).
"""
import asyncio
import json
import os
import sys
import time

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)

from bleak import BleakClient                    # noqa: E402
from k250_codec import CHR, READ_ALL, runtime_dir  # noqa: E402
from k250_ble import K250, find                  # noqa: E402

# Runtime state lives OUTSIDE the checkout: a FIFO in the tree breaks any copy of it
# (shutil.copytree refuses a named pipe), and running the controller must never be able
# to break the test suite.
RUNTIME = runtime_dir()
FIFO = os.path.join(RUNTIME, "ctl.fifo")
PIDFILE = os.path.join(RUNTIME, "ctl.pid")
STATEFILE = os.path.join(RUNTIME, "ctl.state")
T0 = time.time()

# A dropped link is re-probed essentially forever (this is the held-link controller --
# its whole job is continuity), with a backoff that grows up to a cap so it never
# hammers a box that stopped advertising (asleep / off the remote-control screen).
# It only exits on `quit`. A box that never comes back just costs one find every
# backoff interval; giving up after a few seconds is what killed active sessions.
# Module level so the reconnect budget is testable.
RECONNECT_BACKOFF = 8.0
# Cap the re-probe gap LOW: a box in this testing drops and comes back within
# seconds, so a backoff that grew to 60s left the controller asleep for nearly a
# minute while the box was already back in range (dead air the operator felt). A
# 10s cap means worst-case pickup ~10s after the box returns, while a box that is
# genuinely gone (asleep / off the remote screen / cable out) still costs only one
# find every 10s -- not a hammer.
RECONNECT_BACKOFF_CAP = 10.0

# Signal floor (dBm): weaker than this at CONNECT time and the controller flags it.
# BLE is clean up to roughly -75 dBm; past ~-85 writes start dropping and a real drop
# is imminent. The box sits around -50 up close, so a weak connect is a loud warning.
WEAK_SIGNAL_DBM = -80

# what is going on right now, so `stop` can reach it
RUN = {"task": None, "pl": None, "key": None}
FW = {"fv": None}


def log(*a):
    print(f"[{time.time()-T0:6.1f}]", *a, flush=True)


def _write_state(box):
    """Publish the box's state AND what we are doing, for /status.

    Nothing else can connect while we hold the link, so this file is the only way the
    page can still tell what the box is doing."""
    try:
        tmp = STATEFILE + ".tmp"
        # Notifications are partial; preserve current owner's firmware/channel evidence.
        merged = {}
        try:
            with open(STATEFILE) as previous:
                cached = json.load(previous)
            if cached.get("pid") == os.getpid():
                merged.update(cached.get("box") or {})
        except (OSError, ValueError, TypeError):
            pass
        merged.update(box or {})
        with open(tmp, "w") as f:
            json.dump({"box": merged, "connected": True, "running": RUN["pl"] is not None,
                       "key": RUN.get("key"), "pid": os.getpid(),
                       "at": time.time()}, f)
        os.replace(tmp, STATEFILE)
    except Exception as e:
        log("could not write ctl.state:", e)


class Job:
    """The little namespace apply_limits() expects."""

    def __init__(self, **kw):
        self.__dict__.update(kw)


def build_player(k, spec, secs):
    """A Player carrying the same axes, caps and override rules as the spawned engine."""
    from k250_play import (Player, apply_limits, find_limits, load_limits,
                           ma_box_max_for, pa_writable_for, pw_scale_for)

    manual = bool(spec.get("manual"))
    lim_path = find_limits(spec.get("limits"))
    lim = load_limits(lim_path)
    # Manual mode hands in an EMPTY contract, so the ceiling falls out of the loop; the
    # wearer's Manual level is the override. Never implicit, always logged.
    ov = bool(spec.get("override_ceiling", manual))
    a = Job(hardcap=None, max_rate=None, ma_top=None, channel_caps="",
            base=spec.get("base"), peak=spec.get("peak"), override_ceiling=ov)
    a.hardcap, a.max_rate, a.ma_top, a.channel_caps = apply_limits(a, lim, override=ov)
    if isinstance(a.channel_caps, str) and a.channel_caps:
        try:
            a.channel_caps = json.loads(a.channel_caps)
        except Exception:
            log("ignoring bad channel_caps")
            a.channel_caps = ""

    pl = Player(k, a.hardcap)
    pl.ma_top = a.ma_top
    pl.ma_out_max = ma_box_max_for(FW["fv"])
    pl.pw_scale = pw_scale_for(FW["fv"])
    pl.pa_writable = pa_writable_for(FW["fv"])
    pl.max_rate = a.max_rate
    pl.override_power = ov
    if a.channel_caps:
        pl.channel_caps = a.channel_caps
    log(f"limits  : {lim_path or '(none)'}  ceiling {a.hardcap:g}%  freq {a.ma_top:g}"
        + ("  !! MANUAL OVERRIDE" if ov else ""))
    return pl


async def run_job(k, spec):
    """Play a pattern or a stim on the HELD link.

    The WHOLE body is inside the try/finally on purpose. The box holds power, and a
    half-built job must never leave RUN state set -- that would refuse every later run
    while claiming one was in progress. Any failure here clears the state and zeroes.
    """
    from k250_play import PATTERNS
    kind = spec.get("kind", "pattern")
    key = spec.get("key")
    secs = float(spec.get("secs") or 60)
    level = spec.get("level")
    if level is None:
        level = spec.get("base")
    try:
        level = float(level or 0)
    except Exception:
        level = 0.0
    if level <= 0:
        log("REFUSED: level 0 — nothing is sent at 0, on purpose")
        return

    pl = None
    RUN["key"] = f"{kind}:{key}"
    try:
        pl = build_player(k, spec, secs)
        await pl.prepare_channels()
        pl.deadline = time.time() + secs
        RUN["pl"] = pl
        log(f"PLAY {kind} {key} level={level:g}% secs={secs:g}")

        if kind == "stim":
            import stim_translate as T
            _cat, entry = T.find_stim(T.load_catalog(), key)
            if entry is None:
                log(f"REFUSED: unknown stim {key!r}")
                return
            tl, _bv = T.stim_timeline(entry)
            tl = [x for x in tl if x[0] <= secs]
            ef = T.flat(entry.get("effectFrequence"), 0) or 1.0
            ticks = T.to_k250(tl, level, ma_top=pl.ma_top, effect=ef)
            if not ticks:
                log("REFUSED: empty stim — nothing to play")
                return
            while not pl.stop and not pl.expired():
                cyc = time.time()
                for (t, pw, ma) in ticks:
                    if pl.stop or pl.expired():
                        break
                    dt = t - (time.time() - cyc)
                    if dt > 0:
                        await asyncio.sleep(dt)
                    await pl.ma(ma)
                    await pl.w(pw)
        else:
            fn = PATTERNS.get(key)
            if fn is None:
                log(f"REFUSED: unknown pattern {key!r}")
                return
            base = float(spec.get("base", level) or level)
            peak = float(spec.get("peak", level) or level)
            await fn(pl, base, peak, secs)
    except Exception as e:
        log("RUN FAILED:", type(e).__name__, e)
    finally:
        RUN["pl"] = None
        RUN["key"] = None
        # The box HOLDS power and has no dead-man timer. Zero on EVERY exit path.
        try:
            if pl is not None:
                await pl.w(0)
                await asyncio.sleep(0.15)
            await k.send({"PW": "0"})
            await asyncio.sleep(0.4)
            log("PW=0 (ended)")
        except Exception as e:
            # A cancelled job cannot always await its way through the zero -- the
            # controller zeroes directly on `stop`, so this is usually benign.
            log("note: this job could not zero on exit:", e,
                "(a stop should already have zeroed it — verify)")


def _flag_signal(where, present, rssi):
    """Flag a weak connection to the operator at CONNECT time (initial or reconnect).

    RSSI is only meaningful when the box is present; a '?' (unknown) is logged but
    not flagged, and a present-but-unknown signal is not treated as weak. At or worse
    than WEAK_SIGNAL_DBM (-80) we alert that the connection may be flaky. That's
    the practical limit: the box stops advertising while connected, so a mid-session
    drop cannot be reliably re-found -- an early weak-signal alert is the honest,
    useful tell, not a promise of reconnect.
    """
    if not present:
        return
    if rssi is None:
        log(f"!! signal (connect/{where}): unknown RSSI -- not flagged")
        return
    if rssi <= WEAK_SIGNAL_DBM:
        log(f"!! !! WEAK SIGNAL -- {where} at {rssi} dBm (floor {WEAK_SIGNAL_DBM}). "
            f"Connection may be flaky; if it drops it may not be re-findable.")
    else:
        log(f"   signal (connect/{where}): {rssi} dBm -- good")


async def probe_box_via_subprocess() -> bool:
    """Find the box from a FRESH interpreter (the path proven reliable).

    After a hard mid-run drop the controller's OWN in-process `find()` has been seen
    to miss a box that is perfectly visible (live, 2026-10-22: fresh-process finds
    returned in 0.1-2.9s every time while the long-running controller kept logging
    "box still off the air"). BlueZ can wedge per-process discovery state behind a
    dropped connection. Shelling the probe out side-steps that entirely -- each probe
    is a brand-new BlueZ discovery.

    Matches by NAME/UUID, never by ADDR: the box's address is a random static LE
    address that changes on power-cycle, and the codec's ADDR is a placeholder that
    never matches a real device. `find()` with no address matches on name ("Kx250")
    or service UUID, which is the durable identity.

    Returns (present, rssi): True + the box's signal strength (dBm, int) when it is on
    the air, (False, None) when it is not or the probe failed -- caller treats that as
    "not yet", never as a hard answer. The RSSI is what lets us flag a weak CONNECT.
    """
    import subprocess
    import textwrap
    script = textwrap.dedent(
        f"""\
        import asyncio, sys
        sys.path.insert(0, {HERE!r})
        async def _m():
            from bleak import BleakScanner
            hits = []

            def _cb(dv, adv):
                if dv.name and "Kx250" in dv.name:
                    hits.append((dv, adv))
                    return True          # stop at the first match
                return False

            try:
                await BleakScanner.find_device_by_filter(_cb, timeout=8)
            except Exception:
                pass
            if not hits:
                print("NOBOX")
            else:
                dv, adv = hits[0]
                rssi = getattr(adv, "rssi", None)
                print("BOX", dv.address, rssi if rssi is not None else "?")
        asyncio.run(_m())
        """
    )
    try:
        r = subprocess.run([sys.executable, "-c", "exec(" + repr(script) + ")"],
                           capture_output=True, timeout=15, cwd=HERE)
        out = r.stdout.decode(errors="replace").strip()
        rows = [line.split() for line in out.splitlines() if line.startswith("BOX ")]
        if rows:
            parts = rows[-1]
            addr = parts[1] if len(parts) > 1 else None
            # A present-but-addressless probe is NOT a usable box -- connecting to
            # None crashes BleakClient. Treat it as not-present so the loop re-probes.
            if not addr:
                return False, None, None
            try:
                rssi = int(parts[2])
            except (IndexError, ValueError):
                rssi = None
            return True, rssi, addr
        return False, None, None
    except Exception as e:
        log("   (probe subprocess failed:", type(e).__name__, e, ")")
        return False, None, None


async def hold_link(addr, queue, quit_now):
    """Connect once, serve the FIFO until `quit` or the link dies.

    Returns the reason:
      "quit" -- the operator asked, cleanly (box already zeroed on the way out).
      "lost" -- the link died; the box may hold its last power and must be
                 verified/zeroed on the next connect.

    The zero-on-every-exit and stop-handling the code above relies on live here:
    a drop mid-run leaves the box energised (no dead-man timer), so the caller
    reconnects and zeroes rather than silently walking away.
    """
    async with BleakClient(addr, timeout=30) as cl:
        k = K250(cl)
        await k.start()
        log("notifications on; link HELD OPEN")
        # Every connection starts safe, including recovery. Never replay queued power.
        await k.send({"PW": "0"})
        log("PW=0 written (connect safety; verify STATE echo)")
        FW["fv"] = None
        deadline = time.monotonic() + 12
        while not FW["fv"] and time.monotonic() < deadline:
            await k.send(READ_ALL)
            until = min(deadline, time.monotonic() + 3)
            while time.monotonic() < until:
                FW["fv"] = (k.last or {}).get("FV")
                if FW["fv"]:
                    break
                await asyncio.sleep(0.1)
        if not FW["fv"]:
            raise RuntimeError("READ TIMEOUT: no firmware field; not a version rejection")
        if k.last:
            _write_state(k.last)
        log("firmware:", FW["fv"])
        _bc = (k.last or {}).get("BC")
        if _bc is not None:
            log(f"battery: {_bc}%")

        discard_pending(queue)  # Never replay commands issued before readiness.
        log("READY: firmware read; new commands accepted")
        last_ping = time.time()

        # --- drain-and-coalesce the FIFO --------------------------------------
        # A raw-frame driver (hr_modes etc.) writes PW+MA every ~0.3 s -> several
        # frames/sec, while each BLE write + read-back costs ~0.7 s. One-line-per-
        # loop (the old shape) fell BEHIND the producer forever: the queue grew
        # unbounded, the process burned CPU draining it, and a later `stop` or
        # `PW=0` sat buried behind minutes of stale power frames -- so the box kept
        # climbing after we "stopped" it. Fix: each pass DRAINS the whole queue,
        # lets control commands (stop/quit/run) jump the queue, and COALESCES a
        # burst of raw JSON frames to the latest value per key (write once, not N).
        # A stop always wins and discards power frames queued behind it.
        def _drain_queue():
            """Pull everything currently queued -> (controls, coalesced_frame)."""
            controls = []          # ordered control commands (kind, payload)
            frame = {}             # coalesced latest raw JSON (last value per key)
            while not queue.empty():
                try:
                    ln = queue.get_nowait()
                except asyncio.QueueEmpty:
                    break
                s = ln.strip()
                if s in ("quit", "q"):
                    controls.append(("quit", None))
                elif s in ("stop", "!"):
                    controls.append(("stop", None))
                elif s == "read":
                    controls.append(("read", None))
                elif s.startswith("run "):
                    try:
                        controls.append(("run", json.loads(s[4:])))
                    except Exception as e:
                        log("BAD RUN SPEC:", e)
                elif s.startswith("w0 "):
                    try:
                        controls.append(("w0", json.loads(s[3:])))
                    except Exception as e:
                        log("BAD JSON:", e)
                elif s.startswith("stream "):
                    controls.append(("stream", s))
                else:
                    try:
                        obj = json.loads(s)
                        if isinstance(obj, dict):
                            frame.update(obj)      # later value per key wins
                        else:
                            log("BAD JSON:", s)
                    except Exception as e:
                        log("BAD JSON:", e)
            return controls, frame

        while not quit_now.is_set():
            # Block until at least one item (or 1s pass), then drain the rest.
            try:
                first = await asyncio.wait_for(queue.get(), timeout=1.0)
                queue.put_nowait(first)            # re-queue so the drain sees it
            except asyncio.TimeoutError:
                pass
            controls, frame = _drain_queue()

            do_quit = any(k == "quit" for k, _ in controls)
            do_stop = any(k == "stop" for k, _ in controls)
            if do_quit:
                break
            if not cl.is_connected:
                log("!! LINK LOST -- refusing the command, the box is not reachable")
                return "lost"

            # STOP handled first, ahead of any power frames: cancel job + zero.
            if do_stop:
                task = RUN["task"]
                if RUN["pl"] is not None:
                    log("!! STOP requested -- aborting and zeroing")
                else:
                    log("stop: nothing running; zeroing anyway")
                if RUN["pl"] is not None:
                    RUN["pl"].stop = True
                if task is not None and not task.done():
                    task.cancel()
                await k.send({"PW": "0"})
                log("PW=0 (stop)")
                frame = {}                         # discard power frames behind stop
                controls = []                      # stop must also defeat queued run/w0/stream

            # Apply the coalesced raw frame ONCE (PW/MA/AC in a single write).
            if frame:
                log("TX", frame)
                await k.send(frame)
                if any(key in frame for key in ("PW", "MA", "AC")):
                    await asyncio.sleep(0.05)
                    await k.send(READ_ALL)

            # Then non-stopping control commands, in order.
            for kind, payload in controls:
                if kind in ("quit", "stop"):
                    continue                       # already handled
                if kind == "run":
                    if RUN["task"] is not None and not RUN["task"].done():
                        log("REFUSED: a run is already going (send `stop` first)")
                    else:
                        RUN["task"] = asyncio.create_task(run_job(k, payload))
                elif kind == "read":
                    log("TX read-all")
                    await k.send(READ_ALL)
                elif kind == "w0":
                    log("TX(noresp)", payload)
                    await cl.write_gatt_char(
                        CHR, json.dumps(payload, separators=(",", ":")).encode(),
                        response=False)
                elif kind == "stream":
                    _, pl, secs, ms = payload.split()
                    obj = json.loads(pl)
                    t_end = time.time() + float(secs)
                    n = 0
                    while time.time() < t_end:
                        await k.send(obj)
                        n += 1
                        await asyncio.sleep(float(ms) / 1000.0)
                    log(f"streamed {obj} x{n} over {secs}s")
                    await k.send(READ_ALL)

            if k.last:
                _write_state(k.last)
            if not cl.is_connected:
                log("!! LINK LOST -- the box disconnected")
                if RUN["pl"] is not None:
                    log("!! a run was in progress; the box holds its last power -- "
                        "it must be zeroed on reconnect")
                return "lost"
            if time.time() - last_ping > 20:
                try:
                    await k.send(READ_ALL)
                except Exception as e:
                    log("!! keepalive failed:", type(e).__name__, e)
                    return "lost"
                last_ping = time.time()
        await cancel_active_job()
        log("TX {'PW':'0'} (safe down)")
        try:
            await k.send({"PW": "0"})
            await asyncio.sleep(0.8)
            await k.send(READ_ALL)
            await asyncio.sleep(0.6)
        except Exception as e:
            log("!! could not zero on the way out:", type(e).__name__, e)
            log("!! the box may still be energised -- use the physical kill switch")
    return "quit"


async def cancel_active_job():
    """No old producer may survive a disconnect or race a new connection."""
    if RUN["pl"] is not None:
        RUN["pl"].stop = True
    task = RUN["task"]
    if task is not None and not task.done():
        task.cancel()
        try:
            await asyncio.wait_for(task, timeout=3)
        except asyncio.CancelledError:
            pass
        except Exception as e:
            log("cancelled job cleanup:", type(e).__name__, e)
    RUN.update(task=None, pl=None, key=None)


def discard_pending(queue):
    while not queue.empty():
        queue.get_nowait()


def acquire_controller_lock():
    """Kernel-owned singleton; stale PID files are not locks."""
    import fcntl
    handle = open(os.path.join(RUNTIME, "ctl.lock"), "a+")
    try:
        fcntl.flock(handle, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except BlockingIOError:
        handle.close()
        raise RuntimeError("another K250 controller owns the runtime lock")
    return handle


async def main():
    if not hasattr(os, "mkfifo"):
        log("k250_ctl.py needs a FIFO, which Windows does not have.")
        log("  Use the pattern engine directly instead: "
            "python k250_play.py <pattern> --base N --secs N")
        log("  (it reads limits.json itself, so the ceiling still applies).")
        return 1
    try:
        controller_lock = acquire_controller_lock()
    except RuntimeError as e:
        log("REFUSED:", e)
        return 2
    if not os.path.exists(FIFO):
        os.mkfifo(FIFO)
    # Open O_RDWR, NOT O_RDONLY. A read-only FIFO with no external writer returns
    # EOF (b"") immediately, so `add_reader` re-fires in a tight loop -> 100% CPU
    # (measured at 60-80% when idle). Holding our OWN write end (O_RDWR) means the
    # pipe is never at EOF; an empty read then raises BlockingIOError, which we
    # catch, so the event loop sleeps between writes instead of spinning.
    fd = os.open(FIFO, os.O_RDWR | os.O_NONBLOCK)

    with open(PIDFILE, "w") as f:
        f.write(str(os.getpid()))

    quit_now = asyncio.Event()
    queue: asyncio.Queue = asyncio.Queue()
    loop = asyncio.get_running_loop()
    import signal

    def request_shutdown():
        # Wake the serving loop; never use SIGTERM's abrupt default exit.
        quit_now.set()
        queue.put_nowait("quit")

    for sig in (signal.SIGINT, signal.SIGTERM, signal.SIGHUP):
        loop.add_signal_handler(sig, request_shutdown)

    def on_fifo():
        try:
            data = os.read(fd, 4096)
        except BlockingIOError:
            return
        if not data:                     # EOF guard: never spin on a dead pipe
            return
        for line in data.decode(errors="replace").splitlines():
            if line.strip():
                queue.put_nowait(line.strip())

    loop.add_reader(fd, on_fifo)

    try:
        # The controller is a held-link server: it must not die just because the box
        # was off the air when it launched (asleep / left the remote-control screen /
        # cable out). Startup discovery shares the same patient re-probe loop as a
        # mid-session drop -- find until it has a box or the operator sends `quit`.
        box_present, rssi, box_addr = await probe_box_via_subprocess()
        _flag_signal("connect", box_present, rssi)
        backoff = RECONNECT_BACKOFF
        while not quit_now.is_set():
            # Offline requests are never replayed when the box comes back.
            pending = []
            while not queue.empty():
                pending.append(queue.get_nowait().strip())
            if any(s in ("quit", "q") for s in pending):
                break
            # Wait for the box before attempting a connection. The probe runs in a
            # FRESH interpreter because -- verified live -- the controller's own long-
            # lived in-process find() misses an advertising box after a hard drop,
            # while a fresh process finds it every time. Never attempt hold_link until
            # the probe confirms the box is actually on the air.
            if not box_present:
                # After a drop the box is EXPECTED to come back, so probe fast and
                # continuously (no long sleep up front) -- a box that re-advertises is
                # grabbed the moment it does. Only grow the backoff between failed
                # probes, so a box that has genuinely been gone a while stops hammering.
                box_present, rssi, box_addr = await probe_box_via_subprocess()
                if not box_present:
                    # A scan miss is not permission to disconnect anything.
                    # In particular ADDR was a placeholder, never the connected box.
                    log("   discovery miss; no automatic adapter reset/disconnect")
                    log(f"!! box still off the air -- next probe in {backoff:.0f}s ...")
                    await asyncio.sleep(backoff)
                    backoff = min(backoff * 2, RECONNECT_BACKOFF_CAP)
                    continue
                else:
                    backoff = RECONNECT_BACKOFF   # reset: fresh link
                    _flag_signal("reconnect", True, rssi)

            try:
                discard_pending(queue)
                reason = await hold_link(box_addr, queue, quit_now)
            except Exception as e:
                # An unexpected exception in the serve loop must NEVER silently kill the
                # controller -- a dead controller leaves the box energised (no dead-man
                # timer) and there is no one left to zero it. Log it, try to zero the box
                # straight from here (via a fresh k250-stop, the reliable path), and go
                # back to re-probing.
                log("!! SERVE-LOOP ERROR:", type(e).__name__, e)
                await cancel_active_job()
                discard_pending(queue)
                try:
                    import subprocess
                    stop_script = ("import asyncio;"
                                   "from k250_stop import main as s;"
                                   "raise SystemExit(asyncio.run(s()))")
                    subprocess.run([sys.executable, "-c", stop_script],
                                   capture_output=True, timeout=15, cwd=HERE)
                    log("   attempted PW=0 via fresh k250-stop after serve-loop error")
                except Exception as e2:
                    log("   could not zero after serve-loop error:",
                        type(e2).__name__, e2)
                box_present = False
                continue
            finally:
                await cancel_active_job()
                discard_pending(queue)
                # Do not publish yesterday's state as live after a lost link.
                try:
                    os.unlink(STATEFILE)
                except FileNotFoundError:
                    pass
            if reason == "quit" or quit_now.is_set():
                break
            # LINK LOST. The box may be energised; do NOT auto-resume an interrupted run --
            # the operator re-launches. Drop dev so the top of the loop re-probes for it.
            log("!! LINK LOST -- dropped the box handle; re-probing (not auto-resuming)")
            box_present = False
    finally:
        loop.remove_reader(fd)
        os.close(fd)
        try:
            if open(PIDFILE).read().strip() == str(os.getpid()):
                os.unlink(PIDFILE)
        except OSError:
            pass
        controller_lock.close()
    log("controller exited; see current zero echo for output confirmation")
    return 0


if __name__ == "__main__":
    import argparse
    parser = argparse.ArgumentParser(description=__doc__)
    parser.parse_args()  # Reject unsupported argv BEFORE touching BLE/FIFO/PID.
    sys.exit(asyncio.run(main()))
