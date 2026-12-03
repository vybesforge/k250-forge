#!/usr/bin/env python3
"""hr_session.py's own logic — no radio, no box, no block.

The wrapper exists to get five steps into the right ORDER, and the two failures that matter are
the ones that cost a whole session: cycling the adapter under a live owner, and tearing down a
session it never started. Neither can be tested on the box safely, so they are tested here
against mocks — which is the point of this file, and why it runs in the default sweep rather
than behind an env gate. A guard nobody runs scores as a pass forever.

Per run it checks:

  * it refuses arguments that would mean an unsafe session (no ceiling, no deadline)
  * --plan prints the plan and touches nothing
  * REGRESSION: ownership is checked BEFORE the block (whose launcher cycles the adapter)
  * the carrier is flat by default, tide on request, and nothing else
  * REGRESSION: a refused startup invokes no stage and does NOT tear down (it would
    k250_stop someone else's scene)
  * the log and trace parsers read real artefact shapes

No radio, no box, nothing written outside a scratch dir.

Run: python3 tests/test_hr_session.py
"""
import contextlib
import importlib.util
import io
import json
import os
import sys
import tempfile
import time
from pathlib import Path

HERE = Path(__file__).resolve().parent
ROOT = HERE.parent

SCRIPTS = ROOT / "scripts"                        # skill layout (this rides with the script)
if not (SCRIPTS / "hr_session.py").exists():      # repo layout: tests/ sits at the top level
    SCRIPTS = ROOT / "skill" / "vfk250" / "scripts"

STAGES = ("stage_ownership", "stage_block", "stage_link", "stage_feed",
          "stage_game", "teardown")

FAILS = []


def check(name, ok, detail=""):
    print(("  ok    " if ok else "  FAIL  ") + name +
          (f"   [{detail}]" if detail and not ok else ""))
    if not ok:
        FAILS.append(name)


def load():
    spec = importlib.util.spec_from_file_location("hr_session", SCRIPTS / "hr_session.py")
    m = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(m)
    return m


class FakeRun:
    """Stands in for subprocess.run's result."""

    def __init__(self, stdout="", returncode=0, stderr=""):
        self.stdout, self.stderr, self.returncode = stdout, stderr, returncode


def busy_link_status(cmd):
    """A link_status.py body that reports an existing owner."""
    return FakeRun(stdout=json.dumps({
        "drivers": [{"pid": 1234, "script": "k250_play2.py", "argv": []}],
        "assessment": "BUSY: existing driver owns/may own the link.",
    }))


def silence(m, calls, keep=()):
    """Replace every stage with a recorder. `keep` names stages that must stay REAL -- a test
    that mocks the thing it is testing passes vacuously.

    Records CYCLE / BLOCK / TEARDOWN ... -- not the attribute name -- so the assertions below
    cannot pass on an empty list by accident.
    """
    for n in STAGES:
        if n in keep:
            continue
        label = n.replace("stage_", "").upper()
        if n == "stage_block":
            # main() UNPACKS this one: (pid, logpath). A bare None stub explodes as an
            # "unexpected TypeError" that reads like a bug in the wrapper.
            setattr(m, n, (lambda label: lambda *a, **k: (
                calls.append(label), (4242, Path("/tmp/block-stub.log")))[1])(label))
            continue
        setattr(m, n, (lambda label: lambda *a, **k: calls.append(label))(label))
    # Hermetic, and booby-trapped. Never write the REAL session file, and never reach the real
    # shell: a unit test that shells out would poke the actual box. (It did once -- a test that
    # stubbed the stage_* names but not `teardown` ran k250_stop.py for real.) Tests that need a
    # fake shell install their own AFTER calling this.
    scratch = Path(tempfile.mkdtemp(prefix="hr-test-"))
    m.SESSION = scratch / "hr-session.json"
    m.TRACE = scratch / "hr-live.json"          # never the real HR file, lock or pid file
    m.LOCK = scratch / "hr-game.lock"
    m.PIDFILE = scratch / "hr_link.pid"

    def _tripwire(cmd, *a, **k):
        raise AssertionError(f"a unit test reached the real shell: {cmd!r}")

    m.sh = _tripwire
    m.bg = _tripwire


class FakeProc:
    """A child that has already exited (poll() -> rc)."""

    def __init__(self, rc=0):
        self.rc, self.pid = rc, 999999

    def poll(self):
        return self.rc


def fake_sh(discovering=False, linked=True):
    """A `sh` that answers bluetoothctl and `hr_link --check`, recording every call."""
    calls = []

    def _sh(cmd):
        calls.append(cmd)
        if cmd[:2] == ["bluetoothctl", "show"]:
            return FakeRun(stdout="\tDiscovering: %s\n" % ("yes" if discovering else "no"))
        if cmd[-1] == "--check":
            return FakeRun(stdout=("strap 25:6C: LINKED\n" if linked
                                   else "strap 25:6C: not linked\n"))
        return FakeRun(stdout="")
    return _sh, calls


def run_quietly(m, argv, foreground=True):
    """main() normally LAUNCHES the chain detached and returns; tests drive the chain itself, so
    they add --foreground (what the detached child gets) unless the call is hr/status/stop/--plan."""
    if foreground and argv[0] in m.MODES and "--plan" not in argv:
        argv = argv + ["--foreground"]
    buf = io.StringIO()
    with contextlib.redirect_stdout(buf):
        rc = m.main(argv)
    return rc, buf.getvalue()


def test_module_shape():
    print("\nthe module is shaped the way this test assumes")
    m = load()
    # If a stage is renamed these mocks would silently stop firing and every check below would
    # pass vacuously -- so fail loudly here instead.
    for n in STAGES:
        check(f"stage exists: {n}", callable(getattr(m, n, None)), "renamed?")
    check("no adapter cycle of its own (run_block does it)",
          not hasattr(m, "CYCLE") and not hasattr(m, "stage_cycle"))
    check("carrier defaults to flat; tide allowed", m.BLOCK_PAT == "flat"
          and set(m.CARRIERS) == {"flat", "tide"})
    check("trace is the lean hr-live.json", str(m.TRACE).endswith("hr-live.json"), str(m.TRACE))
    src = open(SCRIPTS / "hr_session.py").read().lower()
    check("no pause/resume wording left", "pause" not in src and "resume" not in src)
    check("the warm hold is gone (teardown is always cold)",
          not hasattr(m, "KEEP_MARGIN") and "--cold" not in src)
    check("MODES matches the game list", len(m.MODES) == 8 and "mirror" in m.MODES)


def test_bad_arguments():
    print("\nit refuses arguments that would mean an unsafe session")
    m = load()
    bad = [
        (["mirror", "--secs", "60"], "no --cap"),
        (["mirror", "--cap", "40"], "no --secs"),
        (["bogus", "--cap", "40", "--secs", "60"], "unknown mode"),
        (["mirror", "--cap", "101", "--secs", "60"], "cap over 100"),
        (["mirror", "--cap", "0", "--secs", "60"], "cap of 0"),
        (["mirror", "--cap", "40", "--secs", "9999"], "secs beyond an hour"),
        (["mirror", "--cap", "40", "--secs", "60", "--level", "50"], "level above cap"),
        (["mirror", "--cap", "40", "--secs", "60", "--carrier", "swell"], "non-carrier block"),
    ]
    for argv, what in bad:
        try:
            with contextlib.redirect_stderr(io.StringIO()):
                m.main(argv)
            check(f"refused: {what}", False, "it did NOT refuse")
        except SystemExit as e:
            check(f"refused: {what}", e.code == 2, f"exit {e.code}")


def test_plan_touches_nothing():
    print("\n--plan prints the plan and touches nothing")
    m = load()
    calls = []
    silence(m, calls)
    rc, out = run_quietly(m, ["mirror", "--cap", "40", "--secs", "180", "--plan"])
    check("exit 0", rc == 0, f"rc={rc}")
    check("no stage ran", calls == [], str(calls))
    check("names mode/cap/secs", "mirror" in out and "40" in out and "180" in out)
    check("ownership step is FIRST", out.index("ownership") < out.index("run_block"),
          "the block (and its adapter cycle) must not precede the ownership check")
    check("plan uses the flat carrier", "--pattern flat" in out)
    rc, out = run_quietly(m, ["mirror", "--cap", "40", "--secs", "180", "--plan",
                              "--carrier", "tide", "--no-cycle"])
    check("--carrier tide reaches the block", "--pattern tide" in out)
    check("--no-cycle is passed to run_block as the skip env", "K250_SKIP_ADAPTER_CYCLE=1" in out)


def test_ownership_guards_before_cycling():
    print("\nREGRESSION: with a live owner it refuses, cycles nothing, tears down nothing")
    m = load()
    calls = []
    silence(m, calls, keep=("stage_ownership",))   # FIRST: silence installs the tripwire
    m.sh = busy_link_status                        # ...so install the fake shell after it
    rc, out = run_quietly(m, ["mirror", "--cap", "40", "--secs", "60"])
    check("refused (exit 3)", rc == 3, f"rc={rc}")
    check("started no block under a live owner", "BLOCK" not in calls, str(calls))
    check("invoked no stage at all", calls == [], str(calls))
    check("did NOT tear down someone else's scene", "TEARDOWN" not in calls, str(calls))
    check("said why", "owner" in out, out.strip()[:80])


def test_stage_block_command():
    print("\nstage_block launches the carrier, and only skips the cycle when asked")
    m = load()
    seen = []

    def fake(cmd):
        seen.append(cmd)
        return FakeRun(stdout='{"pid": 7, "log": "/nonexistent/block.log"}\n')
    m.sh = fake
    m.time.sleep = lambda s: None
    real_time = m.time.time
    t = [0.0]

    def fast():
        t[0] += 50
        return t[0]
    m.time.time = fast
    try:
        try:
            m.stage_block(5, 2, 60, carrier="tide")
        except m.Fail:
            pass
        try:
            m.stage_block(5, 2, 60, no_cycle=True)
        except m.Fail:
            pass
    finally:
        m.time.time = real_time
    check("tide carrier passed", "--pattern" in seen[0] and seen[0][seen[0].index("--pattern") + 1] == "tide",
          str(seen[0]))
    check("default run lets run_block cycle", "K250_SKIP_ADAPTER_CYCLE=1" not in seen[0])
    check("no_cycle sets the skip env", "K250_SKIP_ADAPTER_CYCLE=1" in seen[1]
          and seen[1][seen[1].index("--pattern") + 1] == "flat", str(seen[1]))


def test_started_flag_runs_teardown():
    print("\nbut it DOES tear down once it has started something of its own")
    m = load()
    calls = []
    m.sh = lambda cmd: FakeRun(stdout=json.dumps({"drivers": [], "assessment": "IDLE"}))
    silence(m, calls)
    m.stage_block = lambda *a, **k: (calls.append("BLOCK"), (4321, Path("/tmp/x.log")))[1]

    def no_link(*a, **k):
        raise m.Fail("no link", "re-arm Broadcast HR")
    m.stage_link = no_link
    rc, out = run_quietly(m, ["mirror", "--cap", "40", "--secs", "60", "--no-cycle"])
    check("fails with the stage's own message", rc == 3 and "no link" in out, f"rc={rc}")
    check("passed the hint through", "re-arm Broadcast HR" in out)
    check("did not run the game", "GAME" not in calls, str(calls))
    check("DID tear down its own block", "TEARDOWN" in calls, str(calls))


def test_sigterm_is_trapped():
    print("\nREGRESSION: a bare `kill` (SIGTERM) tears down, like ^C — it used to die bare")
    m = load()
    calls = []
    silence(m, calls)          # stubs teardown TOO -- a unit test must never poke the box
    handlers = {}
    host = m.k250_host
    real = host.install_stop_handler

    def _install(fn):
        handlers["fn"] = fn
        return real(fn)

    host.install_stop_handler = _install
    try:
        run_quietly(m, ["mixed", "--cap", "10", "--secs", "5", "--no-cycle"])
    finally:
        host.install_stop_handler = real
    check("main installed a stop handler", "fn" in handlers)
    h = handlers.get("fn")
    if h is None:
        return
    try:
        h(m.signal.SIGTERM, None)
        check("it raises KeyboardInterrupt — the path that tears down", False)
    except KeyboardInterrupt:
        check("it raises KeyboardInterrupt — the path that tears down", True)


def test_link_tolerates_already_linked():
    print("\nREGRESSION: hr_link exiting 0 because the strap was ALREADY linked is a SUCCESS")
    m = load()
    m.sh, calls = fake_sh(discovering=False, linked=True)
    m.bg = lambda cmd, log=None: FakeProc(0)      # exits at once, like "nothing to do"
    try:
        p = m.stage_link(timeout=2)
    except m.Fail as e:
        check("did not fail on an already-linked strap", False, e.what)
        return
    check("did not fail on an already-linked strap", p is not None)
    check("judged the LINK, not the process", any(c[-1] == "--check" for c in calls), str(calls))


def test_stray_discovery_cleared():
    print("\nREGRESSION: it clears discovery the block's scan left ON (hr_link refuses it)")
    m = load()
    m.sh, calls = fake_sh(discovering=True, linked=True)
    m.bg = lambda cmd, log=None: FakeProc(0)
    try:
        m.stage_link(timeout=2)
    except m.Fail:
        pass
    check("issued `bluetoothctl scan off` first",
          ["bluetoothctl", "scan off"] in calls, str(calls[:3]))
    check("that is exactly the refusal hr_link names in its own message",
          "scan off" in open(SCRIPTS / "hr_link.py").read())


def test_teardown_is_always_cold_and_cleans_up():
    print("\nREGRESSION (HR-107): every ending tears down cold AND leaves no live-looking files")
    from hr_feed_loader import load_feed
    feed = load_feed()
    for how, game in (("normal end", lambda *a, **k: 0), ("game failed", lambda *a, **k: 1)):
        m = load()
        calls = []
        silence(m, calls, keep=("teardown",))     # the REAL teardown, on a fake shell
        seen = []

        def fake(cmd):
            seen.append(cmd)
            if "k250_stop.py" in " ".join(map(str, cmd)):
                return FakeRun(stdout="STOPPED: PW=0 confirmed by the box on channels [1]\n")
            return FakeRun(stdout="released\n")

        m.sh = fake
        m.stage_block = lambda *a, **k: (4321, Path("/tmp/x.log"))
        m.stage_link = lambda *a, **k: None
        m.stage_feed = lambda *a, **k: None
        m.stage_ownership = lambda *a, **k: None
        m.stage_game = game
        # the leftovers a dead run used to leave behind
        feed.write_hr(str(m.TRACE), 107)
        m.LOCK.write_text(json.dumps({"pid": 999999, "t": 1}))
        m.PIDFILE.write_text("999998 1796268688")
        rc, out = run_quietly(m, ["mixed", "--cap", "40", "--secs", "5"])

        def ran(name):
            return any(any(name in str(arg) for arg in c) for c in seen)

        check(f"[{how}] killed the driver (k250_stop)", ran("k250_stop.py"), str(seen))
        check(f"[{how}] released the strap", ran("--release"), str(seen))
        check(f"[{how}] did NOT keep a warm hold", not ran("k250_control.py"), str(seen))
        check(f"[{how}] hr-live.json is marked stopped",
              feed.read_hr(str(m.TRACE)) == (None, None))
        check(f"[{how}] hr-game.lock cleared", not m.LOCK.exists())
        check(f"[{how}] hr_link.pid cleared", not m.PIDFILE.exists())
        rec = m.read_run()
        check(f"[{how}] run record says done", rec and rec["state"] == "done", str(rec))


def test_startup_clears_only_dead_files():
    print("\nstartup clears stale lock/pid files whose process is dead, and ONLY those")
    m = load()
    silence(m, [])
    m.LOCK.write_text(json.dumps({"pid": 999999, "t": 1}))
    m.PIDFILE.write_text("999998 1796268688")
    gone = m.clear_stale()
    check("both dead files removed", not m.LOCK.exists() and not m.PIDFILE.exists(), str(gone))
    m.LOCK.write_text(json.dumps({"pid": os.getpid(), "t": 1}))      # a LIVE owner
    m.PIDFILE.write_text(f"{os.getpid()} 1796268688")
    m.clear_stale()
    check("files of a live process are kept", m.LOCK.exists() and m.PIDFILE.exists())


def test_feed_death_stops_the_game():
    print("\nif the HR feed dies mid-game the game is stopped (it must not push on silence)")
    m = load()
    calls = []
    silence(m, calls, keep=("stage_game",))

    class Game:                       # a game that never ends by itself
        pid = 999997
        killed = []

        def poll(self):
            return None

        def wait(self, timeout=None):
            return 0

    real_popen, real_kg = m.subprocess.Popen, m.k250_host.kill_group
    m.subprocess.Popen = lambda *a, **k: Game()
    m.k250_host.kill_group = lambda pid: Game.killed.append((pid, "stop"))
    m.time.sleep = lambda s: None
    try:
        try:
            m.stage_game("mirror", 40, 60, feed=FakeProc(rc=1))      # the feed has exited
            check("raised Fail when the feed died", False)
        except m.Fail as e:
            check("raised Fail when the feed died", "feed died" in e.what, e.what)
    finally:
        m.subprocess.Popen, m.k250_host.kill_group = real_popen, real_kg
    check("the game's group was told to stop", any(pid == Game.pid for pid, _ in Game.killed),
          str(Game.killed))


def test_detached_launch_returns_at_once():
    print("\nthe default start is DETACHED: it returns at once with a one-line status")
    m = load()
    silence(m, [])
    spawned = {}

    class P:
        pid = 4242

    def fake_popen(cmd, **kw):
        spawned["cmd"], spawned["kw"] = cmd, kw
        return P()

    m.subprocess.Popen = fake_popen
    m.clear_stale = lambda: []
    rc, out = run_quietly(m, ["earned", "--cap", "80", "--secs", "300"], foreground=False)
    check("exit 0", rc == 0, f"rc={rc}")
    check("ONE line", len(out.strip().splitlines()) == 1, out)
    check("the line has pid, log, check, status and stop",
          all(w in out for w in ("4242", "hr-run.log", "k250 hr", "k250 game status",
                                 "k250 game stop")), out)
    check("it spawned a new session (survives a tool timeout)",
          spawned["kw"].get("start_new_session") is True and "--foreground" in spawned["cmd"])
    check("stdin closed, output to the log file",
          spawned["kw"].get("stdin") == m.subprocess.DEVNULL
          and spawned["kw"].get("stdout") not in (None, m.subprocess.PIPE))
    check("cap and secs reach the child",
          spawned["cmd"][spawned["cmd"].index("--cap") + 1] == "80.0"
          and spawned["cmd"][spawned["cmd"].index("--secs") + 1] == "300")
    rec = m.read_run()
    check("the run record is written", rec and rec["pid"] == 4242 and rec["mode"] == "earned",
          str(rec))
    # a second start while the first lives is refused
    rec["pid"] = os.getpid()
    rec["state"] = "running"
    m.write_run(**rec)
    spawned.clear()
    rc, out = run_quietly(m, ["earned", "--cap", "80", "--secs", "300"], foreground=False)
    check("a second start is refused (exit 3) and spawns nothing",
          rc == 3 and "REFUSED" in out and not spawned, f"rc={rc} {out[:80]}")


def test_status_hr_and_stop_lines():
    print("\nstatus / hr / stop speak in short literal lines")
    from hr_feed_loader import load_feed
    feed = load_feed()
    m = load()
    silence(m, [], keep=("teardown",))
    rc, out = run_quietly(m, ["status"])
    check("status with nothing started", "NO GAME RUNNING" in out, out)
    feed.write_hr(str(m.TRACE), 86)
    rc, out = run_quietly(m, ["hr"])
    check("hr prints a live line", out.startswith("HR 86 (live,"), out)
    m.write_run(state="running", pid=os.getpid(), mode="earned", cap=80.0, secs=300,
                started=time.time() - 65, log="/tmp/x.log", stage="game")
    rc, out = run_quietly(m, ["status"])
    check("status while running names mode, stage, elapsed, the HR line and how to stop",
          all(w in out for w in ("GAME RUNNING", "earned", "game", "1m", "HR 86", "k250 game stop")),
          out)
    m.write_run(state="running", pid=999999)             # the supervisor is gone
    rc, out = run_quietly(m, ["status"])
    check("a vanished supervisor reads as died, never as running",
          "NO GAME RUNNING" in out and "died" in out, out)
    # stop with no supervisor: it still tears down (cold) and cleans up
    seen = []
    m.sh = lambda cmd: (seen.append(cmd), FakeRun(stdout="STOPPED: PW=0 confirmed\n"))[1]
    rc, out = run_quietly(m, ["stop"])
    check("stop with no game still runs the stop + release",
          any("k250_stop.py" in str(c) for c in seen) and any("--release" in str(c) for c in seen),
          str(seen))
    check("and leaves the HR file marked stopped", feed.read_hr(str(m.TRACE)) == (None, None))


def test_a_failed_game_goes_cold():
    print("\n...but a game that did NOT end normally tears everything down")
    m = load()
    calls = []
    silence(m, calls, keep=("teardown",))
    seen = []

    def fake(cmd):
        seen.append(cmd)
        return FakeRun(stdout="STOPPED: PW=0 confirmed by the box on channels [1]\n")

    m.sh = fake
    m.stage_game = lambda *a, **k: 1          # the game failed
    run_quietly(m, ["mixed", "--cap", "40", "--secs", "5"])

    def ran(name):
        return any(any(name in str(arg) for arg in c) for c in seen)

    check("killed the driver (k250_stop)", ran("k250_stop.py"), str(seen))
    check("released the strap", ran("--release"), str(seen))


def test_parsers():
    print("\nthe parsers, on real artefact shapes")
    m = load()
    good = ('{"pid": 42, "log": "/tmp/block-x.log", "secs": 60}\n'
            "LAUNCHED independently. Read the log to verify PLAY and the eventual fresh zero.\n")
    pid, logp = m.parse_block_record(good)
    check("parse_block_record: pid + log", pid == 42 and str(logp).endswith("block-x.log"))
    try:
        m.parse_block_record("no json at all")
        check("parse_block_record: garbage refused", False, "it did not refuse")
    except m.Fail as e:
        check("parse_block_record: garbage refused", "no JSON" in e.what, e.what)

    states = {
        # the real shapes, verbatim: a driver that played, one that refused an unplugged
        # channel (k250_play2.py:372), one that never found the box (k250_play2.py:315),
        # and one still starting up
        "play": "[ 6.5] PLAY flat base=12.0% peak=12.0% secs=200.0 (ch1)\n",
        "refused": "!! REFUSING TO DRIVE: channel 1 does not read Active/plugged.\n",
        "missing": "[ 12.2] K250 not found\n",
        "waiting": "[ 0.3] connecting\n",
    }
    for want, text in states.items():
        got = m.block_state(text)
        check(f"block_state -> {want}", got == want, got)


def test_detach_and_alive_are_portable():
    print("\nREGRESSION: detach and liveness are portable (Windows os.kill(pid, 0) is TerminateProcess)")
    import k250_host as h
    real = h.os.name
    try:
        h.os.name = "posix"
        d = h.detach_kwargs()
        check("posix detach is a new session", d == {"start_new_session": True}, str(d))
        h.os.name = "nt"
        d = h.detach_kwargs()
        check("windows detach is a new process group, no console",
              d.get("creationflags") == h.CREATE_NEW_PROCESS_GROUP | h.CREATE_NO_WINDOW
              and "start_new_session" not in d, str(d))
    finally:
        h.os.name = real
    check("this process is alive", h.alive(os.getpid()))
    check("a clearly-dead pid is not", not h.alive(999999999))
    check("garbage is not alive", not h.alive(None) and not h.alive("nope"))
    src = open(SCRIPTS / "k250_host.py", encoding="utf-8").read()
    a, b = src.index("def _alive_windows"), src.index("\ndef ", src.index("def _alive_windows") + 1)
    check("the Windows liveness probe never uses os.kill (that would be TerminateProcess)",
          "os.kill" not in src[a:b] and "OpenProcess" in src[a:b])
    src_s = open(SCRIPTS / "hr_session.py", encoding="utf-8").read()
    check("hr_session no longer calls killpg or start_new_session itself",
          "killpg" not in src_s and "start_new_session" not in src_s)
    check("pick_python looks for the Windows venv path",
          "Scripts" in src and "python.exe" in src)


def test_trace_fresh():
    print("\ntrace freshness (the gate before the game starts)")
    m = load()
    d = Path(tempfile.mkdtemp(prefix="hr-session-test-"))
    f = d / "hr-live.json"
    from hr_feed_loader import load_feed
    feed = load_feed()
    feed.write_hr(str(f), 80)
    check("a just-written trace is fresh", m.trace_fresh(f))
    check("a beat 60 s old is NOT fresh (mtime no longer decides)",
          not m.trace_fresh(f, now=time.time() + 60), "stale reads must fail closed")
    feed.mark_stopped(str(f))          # this REWRITES the file: its mtime is brand new
    check("a stopped record is NOT fresh even though its mtime is", not m.trace_fresh(f))
    check("a missing trace is not fresh", not m.trace_fresh(d / "nope.json"))


def main():
    test_module_shape()
    test_bad_arguments()
    test_plan_touches_nothing()
    test_ownership_guards_before_cycling()
    test_stage_block_command()
    test_started_flag_runs_teardown()
    test_sigterm_is_trapped()
    test_teardown_is_always_cold_and_cleans_up()
    test_startup_clears_only_dead_files()
    test_feed_death_stops_the_game()
    test_detached_launch_returns_at_once()
    test_status_hr_and_stop_lines()
    test_a_failed_game_goes_cold()
    test_link_tolerates_already_linked()
    test_stray_discovery_cleared()
    test_parsers()
    test_detach_and_alive_are_portable()
    test_trace_fresh()
    print()
    if FAILS:
        print(f"HR SESSION: FAIL — {len(FAILS)} check(s): {FAILS}")
        return 1
    print("HR SESSION: PASS — it refuses what it must, touches nothing it should not, "
          "and tears down only its own")
    return 0


if __name__ == "__main__":
    sys.exit(main())
