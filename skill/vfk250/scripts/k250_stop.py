#!/usr/bin/env python3
''''exec "$(p=${VK250_PY:-$HOME/.vfk250/bin/python}; [ -x "$p" ] && echo "$p" || echo python3)" "$0" "$@" # '''
__doc__ = """K250-4S — INSTANT STOP. Zeroes power on every live channel and exits.

Designed to be safe to run at any time, including while a pattern is playing:
first kills any running pattern process (so it can't re-send power), then
connects and writes PW=0 to every channel the box reports as plugged in.

The stop is CONFIRMED only when the BOX REPORTS zero. That is a read, not a write echo:
`PW` is absent from a read-all, but an empty `PW` payload returns the selected channel's
live level, so each channel is asked before anything is written to it — and asked again
after. Exit 0 = confirmed zero; exit 1 =
NOT confirmed (box unreachable, or it never reported zero) — the caller must
treat that as UNSAFE, because the box may still be energised.
"""
import asyncio
import os
import signal
import subprocess
import sys

from k250_ble import K250, find

try:                                        # normal install: bleak is present
    from bleak import BleakClient
except ImportError:                         # bleak-less python: main() fails SAFE
    BleakClient = None                      # type: ignore[assignment]

MINE = os.getpid()

PS_POSIX = ["ps", "-eo", "pid=,comm=,args="]
# Windows has no `ps`. Ask PowerShell for the pid + command line of anything running the engine;
# one "pid,commandline" line per match, so there is nothing to unquote.
# `$_.Name -match 'python'` is load-bearing: the PowerShell process running THIS query has
# `k250_play` in its own command line, so a CommandLine-only filter matches itself and
# the stop tries to kill the query it just ran (WinError 87, the process is already gone).
PS_WINDOWS = ["powershell", "-NoProfile", "-NonInteractive", "-Command",
              "Get-CimInstance Win32_Process -ErrorAction SilentlyContinue | Where-Object { $_.Name -match 'python' -and "
              "$_.CommandLine -match 'k250_play' } "
              "| ForEach-Object { \"$($_.ProcessId),$($_.CommandLine)\" }"]


def parse_posix(text, mine):
    """`ps -eo pid=,comm=,args=` -> pids of engine processes that are not us."""
    out = []
    for line in text.splitlines():
        parts = line.split(None, 2)
        if len(parts) < 3:
            continue
        pid, comm, args = parts
        if "python" not in comm.lower():          # macOS reports "Python"
            continue
        for token in ("k250_play",):
            if token in args and "k250_stop" not in args and pid.isdigit() and int(pid) != mine:
                out.append(int(pid))
                break
    return out


def parse_windows(text, mine):
    """PowerShell's "pid,commandline" lines -> pids of engine processes that are not us."""
    out = []
    for line in text.splitlines():
        pid, _, args = line.strip().partition(",")
        if not pid.strip().isdigit():
            continue
        if "k250_play" in args:
            if "k250_stop" in args or int(pid) == mine:
                continue
            out.append(int(pid))
    return out


def player_pids():
    """(pids, how) — how is None when the listing could not be done at all, which the caller
    must say out loud rather than silently continuing as if nothing were running."""
    if os.name == "nt":
        cmd, parse = PS_WINDOWS, parse_windows
    else:
        cmd, parse = PS_POSIX, parse_posix
    try:
        r = subprocess.run(cmd, capture_output=True, text=True, timeout=20)
    except Exception as e:
        return [], f"could not list processes ({e})"
    if r.returncode != 0:
        return [], f"process listing failed (exit {r.returncode})"
    return parse(r.stdout, MINE), None


def kill_players():
    """Kill any running k250_play* so nothing re-sends power after we zero it.

    On Windows, os.kill(pid, SIGTERM) is TerminateProcess — abrupt, which is what a stop
    wants, and it runs NO exit handler at all: the explicit PW=0 writes below are the ones
    that matter, not anything the process would have done on its way out.
    """
    pids, why = player_pids()
    if why:
        print(f"WARNING: {why} — this stop cannot confirm no pattern is still running.",
              flush=True)
        return
    for pid in pids:
        try:
            os.kill(pid, signal.SIGTERM)
            print(f"killed pattern pid {pid}", flush=True)
        except Exception as e:
            print(f"could not kill {pid}: {e}", flush=True)


async def main():
    # The driver needs `bleak`; fail HERE, before anything touches the radio, so a
    # bleak-less python gets a clear SAFE verdict (exit 1 = UNCONFIRMED) instead of
    # an import traceback from deep inside find(). `BleakClient` is a module global
    # so tests can inject a fake; a real one is imported at the top when present.
    global BleakClient
    if BleakClient is None:
        try:
            from bleak import BleakClient
        except ImportError:
            print("STOP FAILED: this python has no `bleak`, so the box cannot be "
                  "reached — treat it as UNSAFE. Run the stop with a python that has "
                  "bleak (the skill's venv, e.g. ~/.vfk250/bin/python, or set VK250_PY).",
                  flush=True)
            return 1

    kill_players()
    await asyncio.sleep(1.5)          # let the pattern's own zero-on-exit run

    dev = await find()
    if dev is None:
        print("STOP FAILED: box not reachable — IT MAY STILL BE ENERGISED!\n"
              "  Get to it physically and hold any knob for 2 seconds to power it off.\n"
              "  (If it was asleep it stops advertising: wake it — press a knob ~1 s — and\n"
              "   put it on Options -> 'Remote App Control', then run k250-stop again.)",
              flush=True)
        return 1

    async with BleakClient(dev, timeout=25) as cl:
        k = K250(cl)
        await k.start()
        await asyncio.sleep(0.6)
        ca = None
        k.last = None
        await k.send({"CA": ""})
        for _ in range(25):
            if k.last and "CA" in k.last:
                ca = k.last["CA"]
                break
            await asyncio.sleep(0.1)
        chans = list(range(4))
        if isinstance(ca, list):
            chans = [i for i, s in enumerate(ca)
                     if str(s).strip().lower() != "unplugged"] or list(range(4))

        # Confirm each channel, one at a time, by ASKING the box what it is at.
        #
        # PW carries no channel id, so the AC select is what makes the answer attributable
        # to that channel; confirming only the last one would leave a two-channel stop
        # unproven on the other. And the answer must be the box's OWN state: an echo of our
        # write says the write landed, not that anything is at zero. So: ask first (it may
        # already be at zero and need no write at all), and if it is not zero, write zero
        # and ask AGAIN. Re-sending PW=0 can never raise power, so retrying is safe; no
        # answer at all is UNCONFIRMED.
        unconfirmed = []
        how = {}
        for ch in chans:
            confirmed_by = None
            for _ in range(3):
                await k.send({"AC": str(ch)})
                await asyncio.sleep(0.05)
                if await k.read_pw() == 0.0:
                    confirmed_by = "read"
                    break
                await k.send({"PW": "0"})
                await asyncio.sleep(0.05)
                if await k.read_pw() == 0.0:
                    confirmed_by = "zeroed, then read"
                    break
            if confirmed_by is None:
                unconfirmed.append(ch + 1)
            else:
                how[ch + 1] = confirmed_by
        if unconfirmed:
            print(f"STOP UNCONFIRMED on channel(s) {unconfirmed} — IT MAY STILL BE ENERGISED!\n"
                  f"  Get to it physically and hold any knob for 2 seconds to power it off.",
                  flush=True)
            return 1
        detail = "; ".join(f"[{c}] {m}" for c, m in how.items())
        print(f"STOPPED: PW=0 confirmed by the box on channels {[c + 1 for c in chans]}"
              f"  ({detail})", flush=True)
        return 0
    return 0


if __name__ == "__main__":
    sys.exit(asyncio.run(main()))