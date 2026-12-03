#!/usr/bin/env python3
''''exec "$(p=${VK250_PY:-$HOME/.vfk250/bin/python}; [ -x "$p" ] && echo "$p" || echo python3)" "$0" "$@" # '''
__doc__ = """vfk250 run_block — one bounded K250 pattern block, launched detached.

V2 contract:
  * The CEILING comes from the caller (--cap / --cap2): the wearer's word this
    session, or the companion web page. There is no limits file on this path.
  * One ownership check, one launch, one JSON record. No retries, no recovery.
  * Playback continues independently of this launcher; read the log for PLAY
    and the final fresh PW-zero echoes. Never wrap this in `timeout` or pipe it
    to `head`.

Usage:
  run_block.py --cap 50 --level 30 --secs 300 --pattern swell
  run_block.py --cap 50 --level 30 --secs 300 --pattern swell --base 10 --peak 25
  run_block.py --cap 50 --level 30 --secs 300 --pattern swell \
               --cap2 25 --level2 12 --pattern2 tide
Env:
  VK250_PY  python interpreter with bleak installed (default: this one)
"""
import argparse
import json
import math
import os
import subprocess
import sys
import time
from pathlib import Path

SCRIPTS = Path(__file__).resolve().parent
sys.path.insert(0, str(SCRIPTS))
from link_status import snapshot


def _pick_python() -> str:
    """The interpreter the DRIVER runs under — it must be able to `import bleak`.

    Order: an explicit VK250_PY, else the venv the skill's Setup section creates
    (`~/.vfk250` — `bin/python` on POSIX, `Scripts/python.exe` on Windows), else the
    interpreter running this launcher. So following Setup needs no env var on any
    platform; only a genuinely bleak-less box has to be told which python to use.
    """
    env = os.environ.get('VK250_PY')
    if env:
        return env
    base = Path.home() / '.vfk250'
    for cand in (base / 'bin' / 'python', base / 'Scripts' / 'python.exe'):
        if cand.exists():
            return str(cand)
    return sys.executable


def _has_bleak(py: str) -> bool:
    """Cheap: turns 'the driver needs bleak' from a driver traceback into a message."""
    try:
        return subprocess.run([py, '-c', 'import bleak'], capture_output=True,
                              timeout=30).returncode == 0
    except (OSError, subprocess.SubprocessError):
        return False


def main(argv=None):
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument('--cap', required=True, type=float,
                   help='channel-1 ceiling in percent — from the wearer/page, this session')
    p.add_argument('--level', required=True, type=float,
                   help='channel-1 flat level (sets base == peak)')
    p.add_argument('--base', type=float, default=None,
                   help='channel-1 power floor %% (default: --level)')
    p.add_argument('--peak', type=float, default=None,
                   help='channel-1 power peak %% (default: --level)')
    p.add_argument('--secs', required=True, type=int)
    p.add_argument('--pattern', required=True, help="driver validates against its pattern table")
    p.add_argument('--cap2', type=float, default=None, help='channel-2 ceiling (dual mode)')
    p.add_argument('--level2', type=float, default=None)
    p.add_argument('--pattern2', default=None)
    p.add_argument('--slew', type=float, default=0.0)
    a = p.parse_args(argv)

    dual = a.level2 is not None or a.pattern2 is not None or a.cap2 is not None
    # ch1 envelope. --level is the flat default; --base/--peak override it so a block
    # can ramp between two powers (the driver has always taken them -- the launcher
    # collapsed both onto --level).
    ch1_base = a.level if a.base is None else a.base
    ch1_peak = a.level if a.peak is None else a.peak
    errs = []
    if not all(math.isfinite(v) for v in (a.cap, a.level, ch1_base, ch1_peak)):
        errs.append('non-finite cap/level/base/peak')
    if not (0 < a.level <= a.cap <= 100):
        errs.append('require 0 < level <= cap <= 100')
    if not (0 <= ch1_base <= 100 and 0 <= ch1_peak <= 100):
        errs.append('require 0 <= base/peak <= 100')
    if max(ch1_base, ch1_peak) > a.cap:
        errs.append('ch1 base/peak exceeds cap')
    if not (1 <= a.secs <= 3600):
        errs.append('secs must be 1..3600')
    if dual:
        if not (a.level2 is not None and a.pattern2 is not None and a.cap2 is not None):
            errs.append('dual mode needs --level2, --pattern2 and --cap2 together')
        elif not (0 <= a.level2 <= a.cap2 <= 100):
            errs.append('require 0 <= level2 <= cap2 <= 100')
    # Fail fast on a pattern the driver will refuse: this launcher detaches the child and
    # prints LAUNCHED, so a bad name would otherwise exit 0 for a run that never happened --
    # a failed attempt reported as a success, which the V2 contract forbids.
    # The name table lives in k250_codec (stdlib-only), so this pre-check works
    # even where the launcher's python has no bleak — k250_play asserts its live
    # PATTERNS table matches the codec set at driver import (drift fails there).
    from k250_codec import PATTERN_NAMES as _PATTERNS
    for _nm in (a.pattern, a.pattern2 if dual else None):
        if _nm and _nm not in _PATTERNS:
            errs.append(f'unknown pattern {_nm!r}')
    if errs:
        print('REFUSED: ' + '; '.join(errs), flush=True)
        return 2

    # A heart-rate game and a pattern do not run together: while one owns the power,
    # a block may only start on the plain flat carrier.
    from k250_control import hr_lock_holder, carrier_problem
    _held = hr_lock_holder()
    _bad = carrier_problem([a.pattern] + ([a.pattern2] if dual else [])) if _held else None
    if _bad:
        print(f"REFUSED: a heart-rate game ({_held.get('who')}) owns the power. "
              f"Start with --pattern flat (or tide)" + (" --pattern2 flat" if dual else "")
              + ", or stop the game first.", flush=True)
        return 3

    state = snapshot()
    if not state['assessment'].startswith('IDLE:'):
        print('BLOCKED: ' + state['assessment'] + ' Report once; do not retry or recover.',
              flush=True)
        return 3

    # Linux BlueZ: after a prior connect/disconnect the adapter can wedge so the
    # child's own scan fails InProgress and looks like "box gone". The cycle
    # drops every link, so it only runs now, while IDLE. Mid-scene it must not.
    from ble_adapter import cycle as _cycle_adapter
    _cycle_adapter()

    py = _pick_python()
    if not _has_bleak(py):
        print("REFUSED: the driver needs a python with `bleak` installed, and "
              f"{py!r} has none — nothing was launched. Once per machine:\n"
              "  Linux/macOS:  python3 -m venv ~/.vfk250 && ~/.vfk250/bin/pip install bleak\n"
              "  Windows:      py -m venv %USERPROFILE%\\.vfk250 && "
              "%USERPROFILE%\\.vfk250\\Scripts\\pip.exe install bleak\n"
              "Then re-run — that venv is found automatically — or set VK250_PY.",
              flush=True)
        return 2
    cmd = [py, str(SCRIPTS / 'k250_play2.py'),
           a.pattern, '--base', str(ch1_base), '--peak', str(ch1_peak),
           '--secs', str(a.secs), '--hardcap', str(a.cap),
           '--slew', str(a.slew)]
    if dual:
        cmd += ['--pattern2', a.pattern2,
                '--base2', str(a.level2), '--peak2', str(a.level2),
                '--hardcap2', str(a.cap2)]

    runtime = Path(os.environ.get('XDG_CACHE_HOME', str(Path.home() / '.cache'))) / 'vfk250'
    runtime.mkdir(parents=True, exist_ok=True)
    logfile = runtime / f'block-{time.time_ns()}.log'
    # Private process session + file stdout: a timeout/kill on THIS launcher
    # cannot take playback down with it. start_new_session is POSIX-only and is
    # silently ignored on Windows, so Windows gets its own isolation: a new
    # process GROUP (so a Ctrl+C in the launcher's console never reaches the
    # detached driver) with no console window of its own.
    detach: dict = {}
    if os.name == 'nt':
        detach['creationflags'] = (subprocess.CREATE_NEW_PROCESS_GROUP
                                   | getattr(subprocess, 'CREATE_NO_WINDOW', 0))
    else:
        detach['start_new_session'] = True
    with logfile.open('wb') as output:
        child = subprocess.Popen(cmd, cwd=str(SCRIPTS), stdin=subprocess.DEVNULL,
                                 stdout=output, stderr=subprocess.STDOUT,
                                 close_fds=True, **detach)
    record = {'pid': child.pid, 'log': str(logfile), 'secs': a.secs,
              'level': a.level, 'base': ch1_base, 'peak': ch1_peak,
              'cap': a.cap, 'pattern': a.pattern,
              'level2': a.level2 if dual else None,
              'pattern2': a.pattern2 if dual else None,
              'cap2': a.cap2 if dual else None,
              'started_at': time.time(), 'state': 'STARTING_NOT_VERIFIED'}
    (runtime / 'block-last.json').write_text(json.dumps(record, indent=2))
    print(json.dumps(record), flush=True)
    print('LAUNCHED independently. Read the log to verify PLAY and the eventual fresh zero '
          'echoes. Do not relaunch because this launcher exited. Stop with k250_stop.py.',
          file=sys.stderr, flush=True)
    return 0


if __name__ == '__main__':
    raise SystemExit(main())
