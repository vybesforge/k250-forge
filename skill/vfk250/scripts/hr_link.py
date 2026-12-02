#!/usr/bin/env python3
"""hr_link — put the HR strap (Garmin watch on Broadcast HR) on the box's adapter.

TWO HARD-WON FACTS, encoded so nobody has to rediscover them:

1. BlueZ DELETES a non-bonded device the instant discovery stops. So the obvious
   "scan, then connect" loses a race with that deletion and fails
   `device 'dev_..' not found` — with the occasional lucky success that makes it
   look flaky rather than wrong. Hold discovery ON and connect while it is
   running, and a Garmin accepts. Stop discovery afterwards and the link drops
   again, so this keeps a `bluetoothctl` session alive to hold both.

2. The adapter's discovery must be FREE when the BOX connects — the block's own
   scan needs it. So the order is BLOCK FIRST, strap second. Enforced below,
   because getting it backwards costs a whole debugging session.

AND THE TRAP HOLDING-FOREVER CREATES, which it also defends against: a holder that
OUTLIVES its session silently owns the adapter, and every later connect fails
`InProgress` / `device not found` with nothing to point at. So it writes a pidfile,
refuses to become a second holder, reaps itself when it has held nothing for a
while, and `--release` stops one. `--check` is what you run BEFORE improvising.

Run it in the background; it prints STRAP LINKED once the watch is up, then holds
the link (and reconnects if the watch sleeps). `hr_drive.py` then attaches by
address — it does not need a scan of its own.

Usage:  hr_link.py            link + hold
        hr_link.py --check    report the link AND any stray holder, then exit
        hr_link.py --release  stop a holder that outlived its session
"""
from __future__ import annotations

import os
import signal
import subprocess
import sys
import time

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from hr_drive import resolve_addr   # the MAC pin: $K250_HR_ADDR or ~/.config/k250/hr-watch.addr

# Processes that own the BOX link. Mirrors link_status.DRIVERS; hr_drive is absent
# on purpose (it holds the strap, never the box).
BOX_DRIVERS = ("k250_play2.py",)
PIDFILE = os.path.expanduser("~/.cache/k250/hr_link.pid")
RETRY_EVERY = float(os.environ.get("K250_HR_RETRY", "8"))
LINK_WAIT = float(os.environ.get("K250_HR_LINK_WAIT", "90"))
# Held but linked to nothing for this long = orphaned by a session that ended. Let go, or the
# next session inherits a wedged adapter and no way to see why.
IDLE_REAP = float(os.environ.get("K250_HR_IDLE_REAP", "600"))
REASON = ("On the watch: Settings -> Sensors & Accessories -> Broadcast Heart Rate -> Start, "
          "screen awake. Phone Bluetooth OFF. The broadcast sleeps after a few minutes.")


def _run(cmd: list[str]) -> str:
    try:
        return subprocess.run(cmd, capture_output=True, text=True, timeout=10).stdout
    except Exception:
        return ""


def box_running() -> bool:
    """Is a box driver up? (If we can't tell, don't block the operator.)"""
    out = _run(["ps", "-eo", "cmd"])
    if not out:
        return True
    return any(d in out for d in BOX_DRIVERS)


def connected(addr: str) -> bool:
    return "Connected: yes" in _run(["bluetoothctl", "info", addr])


def discovering() -> bool:
    return "Discovering: yes" in _run(["bluetoothctl", "show"])


def holder() -> tuple[int, float] | None:
    """A live hr_link OTHER than this process: (pid, age_seconds). None if nobody holds."""
    try:
        pid = int(open(PIDFILE).read().split()[0])
        age = time.time() - os.path.getmtime(PIDFILE)
    except (OSError, ValueError, IndexError):
        return None
    if pid == os.getpid():
        return None
    try:
        os.kill(pid, 0)
    except OSError:
        return None                      # gone; the pidfile is just stale
    return pid, age


def stray_holders() -> list[int]:
    """Live hr_link processes other than us that wrote NO pidfile.

    A holder that wrote no pidfile still grabs discovery on its next retry, so the pidfile
    alone is not enough to say the adapter is free. The pidfile's OWN pid is excluded: a
    healthy current holder is not a stray, and calling it one sends the operator off to
    `--release` a link that is working. Matches only processes whose command line STARTS
    with a python (so the shell wrapper around this very invocation, whose command line
    contains the script name, is not mistaken for a holder).
    """
    out = _run(["ps", "-eo", "pid=,cmd="])
    me = os.getpid()
    try:
        keep = int(open(PIDFILE).read().split()[0])
    except (OSError, ValueError, IndexError):
        keep = None
    found = []
    for line in out.splitlines():
        pid_s, _, cmd = line.strip().partition(" ")
        try:
            pid = int(pid_s)
        except ValueError:
            continue
        if pid in (me, keep) or "hr_link.py" not in cmd:
            continue
        if "--check" in cmd or "--release" in cmd:
            continue          # a read-only probe (or a release) is not a holder
        first = (cmd.split() or [""])[0]
        if "python" in first:
            found.append(pid)
    return found


def clear_pidfile() -> None:
    try:
        os.unlink(PIDFILE)
    except OSError:
        pass


def report(addr: str) -> None:
    hold = holder()
    strays = stray_holders()
    print(f"strap {addr[-5:]}: " + ("LINKED" if connected(addr) else "not linked"))
    print("discovery: " + ("ON" if discovering() else "off"))
    if hold:
        print(f"holder: hr_link pid {hold[0]}, up {hold[1] / 60:.1f} min — it owns the adapter "
              "and is holding the link for you. Reuse it, or `hr_link.py --release` to clear it.")
    if strays:
        print(f"!! OTHER hr_link PROCESSES (no pidfile): {strays}. They take discovery on their "
              "next retry — stop them before linking.")
    if not hold and not strays and discovering():
        print("!! discovery is ON but no hr_link owns it — something else has the adapter. "
              "Stop it (`bluetoothctl scan off`) rather than improvising around it.")


def main(argv: list[str] | None = None) -> int:
    argv = sys.argv[1:] if argv is None else argv
    addr = resolve_addr()

    if "--check" in argv or "-c" in argv:
        report(addr)
        return 0

    if "--release" in argv:
        hold = holder()
        if hold:
            try:
                os.kill(hold[0], signal.SIGTERM)
                print(f"released hr_link pid {hold[0]} (had held {hold[1] / 60:.1f} min)")
            except OSError as e:
                print(f"could not signal pid {hold[0]}: {e}")
        else:
            print("no pidfile holder to release")
        stopped = []
        for pid in stray_holders():
            try:
                os.kill(pid, signal.SIGTERM)
                stopped.append(pid)
            except OSError:
                pass
        if stopped:
            print(f"stopped {len(stopped)} pidfile-less hr_link process(es): {stopped}")
        clear_pidfile()
        _run(["bluetoothctl", "scan off"])
        print("discovery: off")
        return 0

    hold = holder()
    strays = stray_holders()
    if hold or strays:
        who = (f"pid {hold[0]}, up {hold[1] / 60:.1f} min" if hold else f"pids {strays}")
        print(f"REFUSED: another hr_link ({who}) already holds the adapter's discovery. Reuse it, "
              "or release it: hr_link.py --release", flush=True)
        return 3
    if not box_running():
        print("REFUSED: start the block FIRST (run_block.py ...). Linking the strap turns the "
              "adapter's discovery ON and the block's own scan needs it free — in that order "
              "neither steals the other's link. Reverse it and one of them fails.", flush=True)
        return 3
    if connected(addr):
        print(f"STRAP LINKED already ({addr[-5:]}) — nothing to do", flush=True)
        return 0
    if discovering():
        print("REFUSED: discovery is already ON but no hr_link owns it — stop it first "
              "(`bluetoothctl scan off`); something else has the adapter.", flush=True)
        return 3

    print(f"linking strap {addr[-5:]} — holding discovery ON (the bit that matters) ...",
          flush=True)
    bt = subprocess.Popen(["bluetoothctl"], stdin=subprocess.PIPE,
                          stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, text=True)
    os.makedirs(os.path.dirname(PIDFILE), exist_ok=True)
    with open(PIDFILE, "w") as fh:
        fh.write(f"{os.getpid()} {time.time():.0f}\n")

    def say(line: str) -> None:
        if bt.stdin:
            bt.stdin.write(line + "\n")
            bt.stdin.flush()

    say("agent on")
    say("scan on")
    t0 = time.time()
    linked = False
    while True:
        say(f"connect {addr}")
        for _ in range(max(1, int(RETRY_EVERY))):
            time.sleep(1)
            if connected(addr):
                linked = True
                break
            if time.time() - t0 > LINK_WAIT:
                say("scan off")
                bt.terminate()
                clear_pidfile()
                print(f"REFUSED: no strap link after {LINK_WAIT:.0f}s. {REASON}", flush=True)
                return 4
        if linked:
            break

    print(f"STRAP LINKED ({addr[-5:]}) — holding the session so the link stays up", flush=True)
    last_linked = time.time()
    while True:                      # hold discovery; watch for the broadcast sleeping
        time.sleep(5)
        if connected(addr):
            last_linked = time.time()
            continue
        if time.time() - last_linked > IDLE_REAP:
            say("scan off")          # orphaned: let go instead of wedging the next session
            bt.terminate()
            clear_pidfile()
            print(f"let go after {IDLE_REAP / 60:.0f} min linked to nothing — run hr_link again "
                  "when you need the strap", flush=True)
            return 0
        print("strap dropped — reconnecting. If it keeps happening, re-arm Broadcast HR; "
              + REASON, flush=True)
        say(f"connect {addr}")


if __name__ == "__main__":
    sys.exit(main())
