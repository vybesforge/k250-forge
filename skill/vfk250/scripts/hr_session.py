#!/usr/bin/env python3
''''exec "$(p=${VK250_PY:-$HOME/.vfk250/bin/python}; [ -x "$p" ] && echo "$p" || echo python3)" "$0" "$@" # '''
__doc__ = """hr_session.py — the whole HR chain, started DETACHED, with nothing left behind.

    hr_session.py earned --cap 80 --secs 300   START a game. Returns at once with one line
                                               (pid, log, how to check, how to stop). The
                                               game runs on its own; a tool timeout cannot kill it.
    hr_session.py hr                           the heart rate NOW: `HR 86 (live, 1s old)` or
                                               `NO LIVE HR (last 107, 4m old, feed stopped)`
    hr_session.py status                       is a game running? which stage? how far along?
    hr_session.py stop                         end it: zero the box, free the strap, clean up

Modes: mirror punish earned gate cooldown mixed reverse tour. `--cap` and `--secs` are REQUIRED
(a session with no ceiling is the one thing the skill forbids). `--carrier tide` puts a slow
swell under the game (default flat). `--no-cycle` skips run_block's adapter cycle (only if it
was just done). `--plan` prints the plan and touches nothing.

The chain, in order (each stage waits for the last): 0 ownership check (never drive under a
live owner) -> 1 the block FIRST (run_block power-cycles the adapter x3 itself) -> 2 hr_link
(the strap) -> 3 hr_drive (HR feed) -> 4 hr_modes (the game). However it ends -- normal end,
`stop`, a signal, a failure, the feed dying -- teardown zeroes the box, releases the strap,
marks the HR file stopped, and clears hr-game.lock and hr_link.pid. Startup clears stale ones.

The K250 powers itself OFF after ~10 minutes at PW 0: after a game, start the next within that.

Files (all under ~/.cache/k250/): hr-run.log (this run's output), hr-run.json (pid/stage),
hr-live.json (latest beat + last 60), hr-session.json (the live cap).

Env: VK250_PY (python with bleak; default ~/.vfk250/bin/python or Scripts\\python.exe), K250_HR_TRACE (HR file).
"""
import argparse
import json
import os
import signal
import subprocess
import sys
import tempfile
import time
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
import hr_feed  # noqa: E402
import k250_host  # noqa: E402
# The box scripts need `bleak`, and under Hermes sys.executable is Hermes' own venv (no bleak),
# so prefer the skill's documented venv (POSIX bin/ or Windows Scripts/). VK250_PY always wins.
PY = k250_host.pick_python()
PY_LINK = sys.executable                   # hr_link needs only bluetoothctl + stdlib
TRACE = Path(os.environ.get("K250_HR_TRACE")
             or os.path.expanduser("~/.cache/k250/hr-live.json"))
# One state file for the session: the LIVE scene cap, and (once hr_link learns it) the strap's
# MAC. The mode re-reads the cap every tick, so changing it costs no restart; keeping the MAC
# here means the next session connects straight to the strap instead of scanning for it.
SESSION = Path(os.environ.get("K250_SESSION")
               or os.path.expanduser("~/.cache/k250/hr-session.json"))


def write_session(cap):
    """Publish the session state: the live cap, preserving anything already learned.

    Written fresh each run so a stale cap cannot leak forward, but the watch MAC survives --
    it is the expensive thing to rediscover.
    """
    try:
        old = json.loads(SESSION.read_text())
        if not isinstance(old, dict):
            old = {}
    except Exception:
        old = {}
    old["cap"] = cap
    old["updated"] = time.time()
    SESSION.parent.mkdir(parents=True, exist_ok=True)
    tmp = SESSION.with_suffix(".tmp")
    tmp.write_text(json.dumps(old, indent=2))
    os.replace(tmp, SESSION)

MODES = ("mirror", "punish", "earned", "gate", "cooldown", "mixed", "reverse", "tour")
COMMANDS = ("hr", "status", "stop")   # not games: read or end what is running
CARRIERS = ("flat", "tide")   # the patterns an HR game may ride (k250_control.HR_CARRIERS)
BLOCK_PAT = "flat"            # default carrier: one level, nothing moving under the game
LINK_WAIT = 100           # s to wait for hr_link to report LINKED
FEED_WAIT = 75            # s to wait for a fresh sample (the feed can take ~40 s to attach)
# The block must outlive the game even when the SETUP runs long: linking can burn LINK_WAIT and
# the feed FEED_WAIT, so up to 175 s of the block is gone before the game's first second. A
# margin shorter than that lets the carrier expire mid-scene (the mode then posts levels to a
# dead driver). Extra is harmless -- teardown stops the block either way.
BLOCK_MARGIN = 240
STOP_WAIT = 90            # s `stop` waits for the run's own teardown before saying so
FRESH = 4.0               # s: a sample older than this is NOT fresh


class Fail(Exception):
    """A stage did not come up. Carries what to check, not just what broke."""

    def __init__(self, what, hint=""):
        super().__init__(what)
        self.what = what
        self.hint = hint


def log(msg=""):
    print(f"hr_session: {msg}" if msg else "hr_session:", flush=True)


def sh(cmd):
    return subprocess.run(cmd, capture_output=True, text=True)


def bg(cmd, log=None):
    """Start a long-lived child in its OWN process group, so teardown can reach it whole.

    With `log`, its output is captured to that path -- so a failure can QUOTE the child's own
    reason instead of guessing at it.
    """
    if log:
        fh = open(log, "w")
        return subprocess.Popen(cmd, stdout=fh, stderr=subprocess.STDOUT,
                                **k250_host.detach_kwargs())
    return subprocess.Popen(cmd, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                            **k250_host.detach_kwargs())


def tail_of(path, n=3):
    """The child's own last words, for a failure message."""
    try:
        lines = [l.strip() for l in Path(path).read_text(errors="replace").splitlines()
                 if l.strip()]
    except OSError:
        return "no output captured"
    return " | ".join(lines[-n:]) or "it printed nothing"


def link_linked():
    """Is the strap actually up? Ask hr_link, not its process."""
    return ": LINKED" in sh([PY_LINK, script("hr_link.py"), "--check"]).stdout


def script(name):
    return str(HERE / name)


# ---------------------------------------------------------------- pure, testable

def parse_block_record(stdout):
    """run_block prints ONE json record, then prose. Return (pid, log_path)."""
    lines = [l for l in (stdout or "").splitlines() if l.strip().startswith("{")]
    if not lines:
        raise Fail("run_block printed no JSON record", (stdout or "").strip()[:200])
    try:
        rec = json.loads(lines[0])
        return rec["pid"], Path(rec["log"])
    except (ValueError, KeyError) as e:
        raise Fail(f"run_block's record was unreadable ({e})", lines[0][:200])


def block_state(log_text):
    """'play' | 'refused' | 'missing' | 'waiting' — from the block's own log."""
    if "PLAY" in log_text:
        return "play"
    if "REFUSING" in log_text:
        return "refused"
    if "not found" in log_text or "FAILED" in log_text:
        return "missing"
    return "waiting"


def trace_fresh(path=None, window=FRESH, now=None):
    """A LIVE beat newer than `window` seconds (a stopped record is never fresh)."""
    path = path or TRACE
    hr, age = hr_feed.read_hr(str(path))
    if hr is None:
        return False
    if now is not None:
        age = now - hr_feed.read_sample(str(path)).get("t", 0)
    return age < window


# ---------------------------------------------------------------- the stages

def stage_ownership():
    r = sh([PY_LINK, script("link_status.py")])
    try:
        d = json.loads(r.stdout)
    except ValueError:
        return                                   # unreadable: don't block the operator
    if d.get("drivers"):
        raise Fail(f"the box already has an owner ({d['drivers']})",
                   "stop it first: k250_stop.py, or hr_link.py --release")
    log(f"      {d.get('assessment', '')[:96]}")


def stage_block(cap, level, secs, carrier=BLOCK_PAT, no_cycle=False):
    """Launch the carrier block. run_block.py does the x3 adapter cycle itself (while IDLE);
    `no_cycle` passes K250_SKIP_ADAPTER_CYCLE=1 when it was just done."""
    cmd = [PY, script("run_block.py"), "--cap", str(cap), "--level", str(level),
           "--secs", str(secs), "--pattern", carrier]
    if no_cycle:
        cmd = ["env", "K250_SKIP_ADAPTER_CYCLE=1"] + cmd
    pid, logp = parse_block_record(sh(cmd).stdout)
    t0 = time.time()
    while time.time() - t0 < 40:
        txt = logp.read_text(errors="replace") if logp.exists() else ""
        state = block_state(txt)
        if state == "play":
            log(f"      block up (pid {pid}), {carrier} at {level:g}%")
            return pid, logp
        if state in ("refused", "missing"):
            why = next((l for l in txt.splitlines()
                        if "REFUSING" in l or "not found" in l or "FAILED" in l), state)
            raise Fail(f"the driver would not drive ({state})", why.strip()[:200])
        time.sleep(1)
    raise Fail(f"no PLAY in the block log within 40s ({logp})", "read that log")


def stage_link(timeout=LINK_WAIT):
    if sys.platform != "linux":
        raise Fail("the HR strap link is Linux-only (hr_link uses bluetoothctl)",
                   "the box itself can still be driven on this host: k250 block / k250 stop")
    # The block's own scan can leave BlueZ discovery ON, and hr_link then REFUSES by design --
    # "discovery is already ON but no hr_link owns it". Clear it so hr_link can take it over.
    if "Discovering: yes" in sh(["bluetoothctl", "show"]).stdout:
        log("      clearing discovery the block's scan left on")
        sh(["bluetoothctl", "scan off"])
    logf = Path(tempfile.gettempdir()) / f"hr_link.{os.getpid()}.log"
    p = bg([PY_LINK, script("hr_link.py")], logf)
    t0 = time.time()
    while time.time() - t0 < timeout:
        if link_linked():                      # ASK, before judging the process
            log("      strap LINKED, discovery held")
            return p
        if p.poll() is not None:
            # It exits 0 when the strap was ALREADY linked ("nothing to do") -- the check above
            # had first refusal, so reaching here means it really did fail. Quote its reason.
            raise Fail("hr_link did not leave the strap up", tail_of(logf))
        time.sleep(3)
    try:
        k250_host.kill_group(p.pid)
    except OSError:
        pass
    raise Fail(f"the strap did not link in {timeout}s",
               "is Broadcast HR on, screen awake, phone Bluetooth off? run_block already "
               "cycled the adapter x3")


def stage_feed(timeout=FEED_WAIT):
    logf = Path(tempfile.gettempdir()) / f"hr_drive.{os.getpid()}.log"
    p = bg([PY, script("hr_drive.py"), "--trace", str(TRACE), "--feed-only"], logf)
    t0 = time.time()
    while time.time() - t0 < timeout:
        if p.poll() is not None:
            raise Fail("hr_drive exited instead of streaming", tail_of(logf))
        if trace_fresh():
            log(f"      HR streaming -> {TRACE}")
            return p
        time.sleep(2)
    try:
        k250_host.kill_group(p.pid)
    except OSError:
        pass
    # hr_drive's own last words say WHY (no advertiser / Broadcast HR off / watch asleep) --
    # quote them, then add the one thing only the wearer can do.
    raise Fail(f"no fresh HR in {TRACE} after {timeout}s ({tail_of(logf)})",
               "the watch is not broadcasting: re-arm Broadcast HR on it, screen awake "
               "(it cannot be done remotely)")


def stage_game(mode, cap, secs, feed=None):
    """Run the game as a child in its own group. If the HR feed dies under it, stop the game:
    a blind game must never keep pushing on silence."""
    log(f"      running {mode} for {secs}s at cap {cap:g}% (live cap: {SESSION})")
    p = subprocess.Popen([PY, script("hr_modes.py"), mode,
                          "--cap", str(cap), "--secs", str(secs), "--capfile", str(SESSION)],
                         **k250_host.detach_kwargs())
    try:
        while True:
            rc = p.poll()
            if rc is not None:
                return rc
            if feed is not None and feed.poll() is not None:
                raise Fail("the HR feed died mid-game", "the strap dropped or the feed crashed; "
                           "the game was stopped")
            time.sleep(1)
    finally:
        if p.poll() is None:                 # gentle: the mode rests the block on SIGTERM
            try:
                k250_host.kill_group(p.pid)
                p.wait(timeout=15)
            except Exception:
                pass


# ---------------------------------------------------------------- files: run record, lock, pid

# hr-game.lock is k250_control's; hr_link.pid is hr_link's. Both live beside the HR file.
LOCK = Path(os.path.expanduser("~/.cache/k250/hr-game.lock"))
PIDFILE = Path(os.path.expanduser("~/.cache/k250/hr_link.pid"))


def run_path():
    return SESSION.parent / "hr-run.json"


def log_path():
    return SESSION.parent / "hr-run.log"


def _alive(pid):
    return k250_host.alive(pid)


def read_run():
    try:
        rec = json.loads(run_path().read_text())
        return rec if isinstance(rec, dict) else None
    except Exception:
        return None


def write_run(**kw):
    """Merge into the one-record run file (atomic). Small: it never holds history."""
    rec = read_run() or {}
    rec.update(kw)
    run_path().parent.mkdir(parents=True, exist_ok=True)
    tmp = run_path().with_suffix(".tmp")
    tmp.write_text(json.dumps(rec))
    os.replace(tmp, run_path())


def set_stage(name):
    write_run(stage=name, pid=os.getpid())


def _file_pid(path):
    try:
        txt = Path(path).read_text()
    except OSError:
        return None
    try:
        return json.loads(txt).get("pid")
    except Exception:
        return txt.split()[0] if txt.split() else None


def clear_stale():
    """Delete hr-game.lock and hr_link.pid when the process named in them is dead."""
    gone = []
    for f in (LOCK, PIDFILE):
        if f.exists() and not _alive(_file_pid(f)):
            try:
                f.unlink()
                gone.append(f.name)
            except OSError:
                pass
    return gone


def last_line(text, *words):
    return next((ln.strip() for ln in reversed(text.splitlines())
                 if any(w in ln for w in words)), "")


def ago(sec):
    return hr_feed._ago(sec)


# ---------------------------------------------------------------- teardown

def teardown(feed):
    """Bring the chain down, however the run ended: kill the feed, zero the box (k250_stop
    confirms), release the strap, mark the HR file stopped, clear the lock and pid files.
    Cold on purpose: nothing is left running, nothing reads as current."""
    log("[teardown]")
    if feed is not None and feed.poll() is None:
        try:
            k250_host.kill_group(feed.pid)
        except OSError:
            pass
    r = sh([PY, script("k250_stop.py")])
    out = r.stdout or ""
    line = next((l for l in out.splitlines() if "STOPPED" in l or "UNCONFIRMED" in l), "")
    if line:
        log("      " + line.strip())
    if "UNCONFIRMED" in out or r.returncode not in (0,):
        log("      !! STOP UNCONFIRMED — the box may still be energised. Power it off by "
            "hand (hold any knob ~2 s).")
    rel = sh([PY_LINK, script("hr_link.py"), "--release"])
    got = (rel.stdout or "").strip().splitlines()
    log("      " + (got[-1] if got else "hr_link released"))
    hr_feed.mark_stopped(str(TRACE))
    cleared = clear_stale()
    log("      HR file marked stopped" + (f"; cleared {', '.join(cleared)}" if cleared else ""))
    log("      the box powers itself OFF after ~10 min at PW 0.")


# ---------------------------------------------------------------- commands: hr / status / stop

def cmd_hr(recent=False):
    print(hr_feed.hr_now(str(TRACE)))
    if recent:
        rec = hr_feed.read_sample(str(TRACE)) or {}
        print("recent: " + " ".join(str(x) for x in rec.get("recent", [])))
    return 0


def cmd_status():
    rec = read_run()
    if rec and rec.get("state") in ("starting", "running") and _alive(rec.get("pid")):
        el = time.time() - rec.get("started", time.time())
        print(f"GAME RUNNING: {rec.get('mode')} pid {rec.get('pid')}, stage '{rec.get('stage')}', "
              f"{ago(el)} in (game {rec.get('secs')}s, cap {rec.get('cap'):g}%)")
        print(hr_feed.hr_now(str(TRACE)))
        print(f"log: {rec.get('log')}   stop: k250 game stop")
        return 0
    if not rec:
        print("NO GAME RUNNING (none started)")
        return 0
    if rec.get("state") == "done":
        rc = rec.get("rc")
        print(f"NO GAME RUNNING (last: {rec.get('mode')} ended "
              f"{'ok' if rc == 0 else f'FAILED rc={rc}'}, {ago(time.time() - rec.get('ended', 0))} ago)")
    else:
        print(f"NO GAME RUNNING (last {rec.get('mode')} run died: its process is gone)")
    if rec.get("rc") != 0:
        try:
            tail = [ln for ln in Path(rec["log"]).read_text(errors="replace").splitlines()
                    if ln.strip()][-3:]
        except Exception:
            tail = []
        for ln in tail:
            print("  " + ln.strip())
    print(f"log: {rec.get('log')}")
    return 0


def cmd_stop():
    rec = read_run()
    if rec and rec.get("state") in ("starting", "running") and _alive(rec.get("pid")):
        k250_host.signal_stop(rec["pid"])               # its own teardown does the real work
        t0 = time.time()
        while _alive(rec["pid"]) and time.time() - t0 < STOP_WAIT:
            time.sleep(1)
        if _alive(rec["pid"]):
            print(f"!! pid {rec['pid']} is still tearing down after {STOP_WAIT}s — read "
                  f"{rec.get('log')}; if in doubt run k250 stop")
            return 1
        try:
            txt = Path(rec["log"]).read_text(errors="replace")
        except Exception:
            txt = ""
        line = last_line(txt, "STOPPED", "UNCONFIRMED")
    else:
        log("no game running — stopping the box anyway")
        teardown(None)
        return 0
    print(line or "ended; read the log to confirm the box is at PW 0")
    return 0 if "STOPPED" in line else 1


# ---------------------------------------------------------------- start (detached) / run

def launch_detached(a):
    rec = read_run()
    if rec and rec.get("state") in ("starting", "running") and _alive(rec.get("pid")):
        print(f"REFUSED: a game is already running (pid {rec['pid']}, {rec.get('mode')}). "
              "Check: k250 game status. Stop: k250 game stop.")
        return 3
    clear_stale()
    cmd = [sys.executable, str(Path(__file__).resolve()), a.mode, "--cap", str(a.cap),
           "--secs", str(a.secs), "--level", str(a.level), "--carrier", a.carrier,
           "--foreground"] + (["--no-cycle"] if a.no_cycle else [])
    lp = log_path()
    lp.parent.mkdir(parents=True, exist_ok=True)
    with open(lp, "w") as fh:
        p = subprocess.Popen(cmd, stdin=subprocess.DEVNULL, stdout=fh,
                             stderr=subprocess.STDOUT, close_fds=True,
                             **k250_host.detach_kwargs())
    write_run(state="starting", pid=p.pid, mode=a.mode, cap=a.cap, secs=a.secs,
              started=time.time(), log=str(lp), stage="starting", rc=None, ended=None)
    print(f"STARTED {a.mode} game, pid {p.pid} — it runs on its own (up to ~3 min to link the "
          f"strap, then {a.secs}s). HR now: k250 hr | status: k250 game status | "
          f"stop: k250 game stop | log: {lp}")
    return 0


def print_plan(a):
    print(f"hr_session --plan   mode={a.mode}  cap={a.cap:g}%  game={a.secs}s  "
          f"block={a.secs + BLOCK_MARGIN}s   (starts detached; returns at once)")
    n = 0
    n += 1
    print(f"  {n}. ownership check — link_status.py must not report a driver "
          f"(never drive under a live owner)")
    n += 1
    print(f"  {n}. {'K250_SKIP_ADAPTER_CYCLE=1 ' if a.no_cycle else ''}{PY} "
          f"{script('run_block.py')} --cap {a.cap:g} --level {a.level:g} "
          f"--secs {a.secs + BLOCK_MARGIN} --pattern {a.carrier}   (power-cycles the adapter "
          f"x3 first unless skipped; wait for PLAY)")
    n += 1
    print(f"  {n}. {PY_LINK} {script('hr_link.py')}   (background; wait for ': LINKED')")
    n += 1
    print(f"  {n}. {PY} {script('hr_drive.py')} --trace {TRACE} --feed-only   "
          f"(background; wait for a fresh sample)")
    n += 1
    print(f"  {n}. {PY} {script('hr_modes.py')} {a.mode} --cap {a.cap:g} --secs {a.secs}")
    print("  teardown, however it ends: k250_stop.py + hr_link.py --release, HR file marked "
          "stopped, hr-game.lock and hr_link.pid cleared — ONLY what this run started")


def run_chain(a):
    """The foreground body (this is what the detached child runs)."""
    # A bare `kill` (SIGTERM) would otherwise end this process WITHOUT running the finally
    # below -- leaving the block still driving and the adapter held by a corpse. Send it
    # down the same path ^C takes.
    def _term(signum, frame):
        raise KeyboardInterrupt

    k250_host.install_stop_handler(_term)

    rc = None
    feed = None
    started = False            # tear down ONLY what this script started
    try:
        write_run(state="running", pid=os.getpid(), mode=a.mode, cap=a.cap, secs=a.secs,
                  started=time.time(), log=str(log_path()), rc=None, ended=None)
        clear_stale()
        log(f"mode={a.mode} cap={a.cap:g}% secs={a.secs}")
        write_session(a.cap)
        log(f"      live cap -> {SESSION}  (lower it to ease off mid-scene, no restart)")
        n = 0
        n += 1
        set_stage("ownership")
        log(f"[{n}] ownership — never drive under a live owner")
        stage_ownership()
        n += 1
        set_stage("block")
        log(f"[{n}] block first ({a.carrier} carrier; run_block cycles the adapter)")
        _pid, _logp = stage_block(a.cap, a.level, a.secs + BLOCK_MARGIN,
                                  carrier=a.carrier, no_cycle=a.no_cycle)
        started = True
        n += 1
        set_stage("strap")
        log(f"[{n}] the strap")
        stage_link()
        n += 1
        set_stage("feed")
        log(f"[{n}] the HR feed")
        feed = stage_feed()
        n += 1
        set_stage("game")
        log(f"[{n}] the game")
        rc = stage_game(a.mode, a.cap, a.secs, feed)
        log(f"game exited {rc}")
        return rc
    except KeyboardInterrupt:
        log("interrupted")
        rc = 130
        return rc
    except Fail as e:
        log(f"FAILED: {e.what}")
        if e.hint:
            log(f"        -> {e.hint}")
        rc = 3
        return rc
    except Exception as e:                    # a missing script, a dead subprocess, a typo
        log(f"FAILED: unexpected {type(e).__name__}: {e}")
        log("        -> that is a bug in hr_session.py, not in the box; the chain was torn "
            "down (exit 5)")
        rc = 5
        return rc
    finally:
        set_stage("ending")
        if started:
            teardown(feed)                    # every ending: nothing left running or "live"
        else:
            log("[teardown] nothing of ours was started — leaving the box alone")
        write_run(state="done", rc=rc, ended=time.time(), stage="ended")


def main(argv=None):
    ap = argparse.ArgumentParser(
        description="START an HR game detached (returns at once), or: hr | status | stop")
    ap.add_argument("mode", choices=MODES + COMMANDS,
                    help="a game to start, or hr (heart rate now) / status / stop")
    ap.add_argument("--cap", type=float, help="ceiling %%, from the wearer THIS session")
    ap.add_argument("--secs", type=int, help="game length; the block is sized to outlive it")
    ap.add_argument("--level", type=float, default=6.0,
                    help="the block's resting level %% (default 6)")
    ap.add_argument("--no-cycle", action="store_true",
                    help="tell run_block to skip its x3 adapter cycle (only if it was just done)")
    ap.add_argument("--carrier", choices=CARRIERS, default=BLOCK_PAT,
                    help="the block under the game: flat (default) or tide")
    ap.add_argument("--plan", action="store_true",
                    help="print the plan and exit; touch nothing")
    ap.add_argument("--foreground", action="store_true",
                    help="run the chain in this process (what the detached child does)")
    ap.add_argument("--recent", action="store_true", help="with `hr`: also the last ~60 beats")
    a = ap.parse_args(argv)

    if a.mode == "hr":
        return cmd_hr(a.recent)
    if a.mode == "status":
        return cmd_status()
    if a.mode == "stop":
        return cmd_stop()

    if a.cap is None or a.secs is None:
        ap.error("a game needs --cap and --secs (the wearer's ceiling, and how long)")
    if not 0 < a.cap <= 100:
        ap.error("--cap must be between 0 and 100")
    if not 1 <= a.secs <= 3600:
        ap.error("--secs must be between 1 and 3600")
    if not 0 <= a.level <= a.cap:
        ap.error("--level must sit between 0 and --cap")

    if a.plan:
        print_plan(a)
        return 0
    if not a.foreground:
        return launch_detached(a)
    return run_chain(a)


if __name__ == "__main__":
    sys.exit(main())
