#!/usr/bin/env python3
"""k250_control — the live control channel for a RUNNING driver.

The box has exactly ONE BLE link, and during a scene the running driver owns it.
So a mid-scene change cannot be a second BLE client: it has to be a *message* to
the process that already holds the link.

This writes that message. The driver watches the same file and acts on it:

    zero     write PW=0 on the live channel(s) — LINK KEPT, session alive.
             Pattern ticks stay at 0 until an explicit `level` or `pattern`.
    kill     zero and end the run — the same job as k250_stop.py.
    status   read the driver's last ack without touching the box at all.

WHY THIS EXISTS
---------------
`zero` and `kill` are not the same act and must not share a button. The stop
(`k250_stop.py`) kills the driver process; if it cannot confirm a zero it tells
the caller the box MAY STILL BE ENERGISED and to power it off physically. That is
the right shape for "end this" — and completely wrong for the beat between two
beats, where the whole point is to drop him to nothing and bring him back WITHOUT
tearing down the link and the session.

So: between beats, `zero`. To end, `kill` (or k250-stop).

WHAT `zero` GUARANTEES
----------------------
* PW=0 is written to every live channel (or `--channel N` for one), under the
  driver's write lock. A zero that leaves a second live channel energised is
  not a zero unless you named a single channel.
* Slew state is reset to 0, so the next pattern tick cannot interpolate from
  the old level and re-energise the box.
* The link is NOT closed and the driver is NOT killed. Pattern ticks keep
  writing zero (a keepalive at 0) until an explicit `level N` or `pattern NAME`
  lifts the hold. There is no `resume`.

WHAT IT DOES NOT DO
-------------------
It cannot raise power, and it never has. The ceiling still lives in the driver.

THE QUEUE
---------
Messages are append-only files (`control/NNNNNNNNN.json`); the driver reads every one in
seq order, `kill` first. Nothing a later message says can overwrite an earlier `zero`.
Any `level` (a person's or an HR game's) lifts a `zero`. Nothing lifts a `kill`: the
run ends, and a level queued in the same batch is dropped.
"""
from __future__ import annotations

import argparse
import asyncio
import json
import os
import sys
import time

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from k250_codec import runtime_dir, PATTERN_NAMES         # noqa: E402


# ------------------------------------------------------------------ the queue
# APPEND-ONLY, ONE FILE PER MESSAGE. The old single control.json was
# last-writer-wins: a `zero` followed 50 ms later by an HR `level` was one file
# overwritten, and the driver (polling at 0.15 s) only ever saw the level. Now every
# message gets its own seq file `control/000000042.json`; the driver reads them ALL,
# in seq order, KILL first. A message can be late; it can never be lost.
# `control.json` is still written as a mirror of the latest message (back-compat
# for tools that tail it); nothing the driver does depends on it.

def control_path() -> str:
    """Mirror of the LATEST message. Informational — the queue is `control_dir()`."""
    return os.path.join(runtime_dir(), "control.json")


def ack_path() -> str:
    """The latest ack. Per-seq acks live in `ack_dir()`."""
    return os.path.join(runtime_dir(), "control-ack.json")


def control_dir() -> str:
    d = os.path.join(runtime_dir(), "control")
    os.makedirs(d, exist_ok=True)
    return d


def ack_dir() -> str:
    d = os.path.join(runtime_dir(), "ack")
    os.makedirs(d, exist_ok=True)
    return d


def _write_json(path: str, obj: dict) -> None:
    """Atomic: a reader must never catch a half-written message and misread it.
    The temp name is per-process so two writers never trample one temp file."""
    tmp = f"{path}.{os.getpid()}.tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(obj, f)
        f.flush()
        os.fsync(f.fileno())
    os.replace(tmp, path)


def _seq_of(name: str) -> int | None:
    stem = name[:-5] if name.endswith(".json") else ""
    return int(stem) if stem.isdigit() else None


def latest_seq() -> int:
    """Highest seq currently queued (0 = none)."""
    try:
        return max((s for s in map(_seq_of, os.listdir(control_dir())) if s is not None),
                   default=0)
    except OSError:
        return 0


def send(cmd: str, level: float | None = None, channel: int | None = None,
         ma: float | None = None, name: str | None = None,
         source: str = "user") -> dict:
    """Post one command to the running driver. Returns the message actually written.

    `source` is "user" (a person / the AI at the CLI) or "hr" (an HR game or the
    HR driver mode). Recorded in the message and the log; both kinds of `level` lift a
    `zero`. Only `kill`/stop is final.

    The seq is claimed with a hard link (atomic, fails if taken), so two senders
    at the same instant get two different seqs instead of one overwriting the other."""
    d = control_dir()
    msg = {"cmd": cmd, "ts": time.time(), "by": os.getpid(), "source": source}
    if level is not None:
        msg["level"] = level
    if channel is not None:
        msg["channel"] = channel
    if ma is not None:
        msg["ma"] = ma                  # the box's MA, 0 slow .. 100 fast. One axis.
    if name is not None:
        msg["name"] = name
    tmp = os.path.join(d, f".{os.getpid()}.{time.time_ns()}.tmp")
    seq = latest_seq() + 1
    for _ in range(1000):
        msg["seq"] = seq
        final = os.path.join(d, f"{seq:09d}.json")
        with open(tmp, "w", encoding="utf-8") as f:
            json.dump(msg, f)
            f.flush()
            os.fsync(f.fileno())
        try:
            os.link(tmp, final)
            break
        except FileExistsError:
            seq += 1                    # somebody else got it — take the next
        except OSError:                 # a filesystem without hard links
            try:
                fd = os.open(final, os.O_CREAT | os.O_EXCL | os.O_WRONLY)
            except FileExistsError:
                seq += 1
                continue
            with os.fdopen(fd, "w", encoding="utf-8") as f:
                json.dump(msg, f)
            break
    else:
        raise RuntimeError("control queue: could not claim a sequence number")
    try:
        os.unlink(tmp)
    except OSError:
        pass
    try:
        _write_json(control_path(), msg)
    except OSError:
        pass                            # the mirror is a courtesy
    return msg


def pending(after_seq: int) -> list[tuple[int, dict]]:
    """Driver side: every queued message with seq > after_seq, in seq order.

    A file caught half-written (non-atomic fallback) stops the scan for this poll;
    after a second it is treated as junk and skipped, so one bad file can't wedge
    the queue."""
    d = control_dir()
    try:
        names = sorted(n for n in os.listdir(d) if (_seq_of(n) or 0) > after_seq)
    except OSError:
        return []
    out: list[tuple[int, dict]] = []
    for n in names:
        seq = _seq_of(n)
        p = os.path.join(d, n)
        try:
            with open(p, encoding="utf-8") as f:
                msg = json.load(f)
            if not isinstance(msg, dict):
                raise ValueError("not an object")
        except Exception:
            try:
                young = time.time() - os.path.getmtime(p) < 1.0
            except OSError:
                young = False
            if young:
                break
            msg = {"seq": seq, "cmd": None, "ts": 0}
        msg.setdefault("seq", seq)
        out.append((seq, msg))
    return out


def prune(upto_seq: int, keep: int = 8, keep_acks: int = 64) -> None:
    """Drop processed queue files and old acks, keeping the newest few. Lean.
    Acks are kept longer than messages: a sender may still be waiting on one."""
    for d, n_keep in ((control_dir(), keep), (ack_dir(), keep_acks)):
        try:
            names = sorted(n for n in os.listdir(d) if _seq_of(n) is not None)
        except OSError:
            continue
        for n in names[:-n_keep]:
            if (_seq_of(n) or 0) <= upto_seq:
                try:
                    os.unlink(os.path.join(d, n))
                except OSError:
                    pass


def read_control() -> dict | None:
    """The newest queued message (falls back to the mirror)."""
    seq = latest_seq()
    if seq:
        try:
            with open(os.path.join(control_dir(), f"{seq:09d}.json"), encoding="utf-8") as f:
                return json.load(f)
        except Exception:
            pass
    try:
        with open(control_path(), encoding="utf-8") as f:
            return json.load(f)
    except Exception:
        return None


def read_ack() -> dict | None:
    try:
        with open(ack_path(), encoding="utf-8") as f:
            return json.load(f)
    except Exception:
        return None


def _read_ack_for(seq: int) -> dict | None:
    try:
        with open(os.path.join(ack_dir(), f"{seq:09d}.json"), encoding="utf-8") as f:
            return json.load(f)
    except Exception:
        pass
    a = read_ack()                      # a driver that only writes the latest ack
    return a if a and a.get("seq") == seq else None


def ack(msg: dict, state: str, extra: dict | None = None) -> None:
    """Driver side: say what happened, tied to the seq that asked for it. Every seq
    has its own ack, so a burst of messages can't hide each other's outcome."""
    seq = (msg or {}).get("seq")
    obj = {"seq": seq, "cmd": (msg or {}).get("cmd"),
           "state": state, "ts": time.time(), "pid": os.getpid()}
    if extra:
        obj.update(extra)
    try:
        if isinstance(seq, int):
            _write_json(os.path.join(ack_dir(), f"{seq:09d}.json"), obj)
        _write_json(ack_path(), obj)
    except Exception:
        pass


def wait_ack(seq: int, timeout: float = 3.0) -> dict | None:
    """Wait for the driver to acknowledge THIS seq. None = nobody acted on it.

    Synchronous, for the CLI. It CANNOT be called from inside a running event
    loop: `time.sleep` would block the very driver it is waiting on, so the ack
    would never arrive. Anything async wants `ack_wait` — which is exactly the
    bug this pair exists to prevent.
    """
    t0 = time.time()
    while time.time() - t0 < timeout:
        a = _read_ack_for(seq)
        if a:
            return a
        time.sleep(0.05)
    return None


async def ack_wait(seq: int, timeout: float = 3.0) -> dict | None:
    """Async twin of `wait_ack`: yields to the loop so the driver can actually run."""
    t0 = time.time()
    while time.time() - t0 < timeout:
        a = _read_ack_for(seq)
        if a:
            return a
        await asyncio.sleep(0.05)
    return None


# ------------------------------------------- what is running / who owns the HR
# A HEART-RATE GAME AND A PATTERN DO NOT RUN TOGETHER. The game moves power and
# speed by posting `level`/`speed` into the running driver, so that driver must be
# on the plain `flat` carrier — a mother pattern would fight it every tick.
#   driver-state.json  the running driver says which pattern(s) it is playing
#   hr-game.lock       an HR game (or the HR driver mode) says it owns the power
# While the lock is live, the driver refuses any non-flat `pattern` swap and
# run_block refuses to start with one. hr_modes refuses a non-flat driver.

HR_CARRIER = "flat"                 # the default carrier: one level, nothing moving
# Patterns an HR game may ride on. `tide` writes power only (no MA), so it never fights the
# game's speed; it is allowed for scenes that want a slow swell under the game.
HR_CARRIERS = ("flat", "tide")


def _pid_alive(pid) -> bool:
    try:
        os.kill(int(pid), 0)
    except (OSError, TypeError, ValueError):
        return False
    return True


def _state_path() -> str:
    return os.path.join(runtime_dir(), "driver-state.json")


def _lock_path() -> str:
    return os.path.join(runtime_dir(), "hr-game.lock")


def write_driver_state(patterns: list[str], channels: list[int]) -> None:
    try:
        _write_json(_state_path(), {"pid": os.getpid(), "patterns": list(patterns),
                                    "channels": list(channels), "ts": time.time()})
    except OSError:
        pass


def clear_driver_state() -> None:
    try:
        with open(_state_path(), encoding="utf-8") as f:
            if json.load(f).get("pid") != os.getpid():
                return                  # not ours to delete
        os.unlink(_state_path())
    except Exception:
        pass


def read_driver_state() -> dict | None:
    """The running driver's state, or None (no file, or its process is gone)."""
    try:
        with open(_state_path(), encoding="utf-8") as f:
            st = json.load(f)
    except Exception:
        return None
    return st if _pid_alive(st.get("pid")) else None


def carrier_problem(patterns) -> str | None:
    """None if every pattern is the HR carrier, else a plain-words reason."""
    bad = [p for p in patterns if p and p not in HR_CARRIERS]
    if not bad:
        return None
    return (f"the block is running pattern '{bad[0]}'. A heart-rate game drives "
            f"power and speed itself and cannot share the channel with a pattern. "
            f"Switch with `k250 pattern {HR_CARRIER}` (or tide), or restart the block "
            f"with --pattern {HR_CARRIER}, then start the game.")


def hr_lock_holder() -> dict | None:
    """Who holds the HR lock (live pid only), or None."""
    try:
        with open(_lock_path(), encoding="utf-8") as f:
            lk = json.load(f)
    except Exception:
        return None
    return lk if _pid_alive(lk.get("pid")) else None


def hr_lock_acquire(who: str) -> str | None:
    """'new' = taken now (release it), 'mine' = this process already held it,
    None = somebody else holds it."""
    held = hr_lock_holder()
    if held:
        return "mine" if held.get("pid") == os.getpid() else None
    try:
        fd = os.open(_lock_path(), os.O_CREAT | os.O_EXCL | os.O_WRONLY)
    except FileExistsError:             # stale (dead pid): replace it
        try:
            os.unlink(_lock_path())
            fd = os.open(_lock_path(), os.O_CREAT | os.O_EXCL | os.O_WRONLY)
        except OSError:
            return None
    except OSError:
        return None
    with os.fdopen(fd, "w", encoding="utf-8") as f:
        json.dump({"pid": os.getpid(), "who": who, "ts": time.time()}, f)
    return "new"


def hr_lock_release() -> None:
    held = hr_lock_holder()
    if held and held.get("pid") == os.getpid():
        try:
            os.unlink(_lock_path())
        except OSError:
            pass


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(
        description="zero / level / kill a RUNNING k250 driver without guessing")
    ap.add_argument("cmd", choices=["zero", "level", "speed",
                                    "pattern", "kill", "status"])
    ap.add_argument("n", nargs="?", default=None,
                    help="level: percent. speed: the box's MA, 0..100. "
                         "pattern: the wave name.")
    ap.add_argument("--channel", type=int, default=None, choices=[1, 2, 3, 4],
                    help="for `level` (default 1); for `zero` / `pattern` (default: every "
                         "live channel)")
    ap.add_argument("--auto", action="store_true",
                    help="for `speed`: release the lock, hand character back to the pattern")
    ap.add_argument("--list", action="store_true",
                    help="for `pattern`: print the waves this driver knows, then stop")
    ap.add_argument("--timeout", type=float, default=3.0,
                    help="seconds to wait for the driver to acknowledge")
    ap.add_argument("--quiet", action="store_true")
    a = ap.parse_args(argv)

    cmd = a.cmd

    if cmd == "status":
        ctl, ok = read_control(), read_ack()
        print(json.dumps({"control": ctl, "ack": ok}, indent=2))
        return 0

    def _num(what):
        """Parse the positional as a number, or say what was wrong with it.

        The positional is a bare string because `pattern` takes a NAME and the
        others take numbers — one slot, three meanings, and guessing is how a
        typo becomes a command.
        """
        try:
            return float(a.n)
        except (TypeError, ValueError):
            print(f"{what} needs a number, got {a.n!r}", file=sys.stderr)
            raise SystemExit(2)

    level = ma = None
    if cmd == "level":
        if a.n is None:
            print("level needs a number: k250_control.py level 30", file=sys.stderr)
            return 2
        level = _num("level")
        # Typo guard only. The real ceiling is the driver's, and it stays there:
        # a level above it is clamped by the driver, never honoured by this tool.
        if not 0 <= level <= 100:
            print(f"level {level:g} is not a percent between 0 and 100", file=sys.stderr)
            return 2

    if cmd == "speed":
        if a.auto:
            ma = -1.0                       # the driver's "release the lock" signal
        elif a.n is None:
            print("speed needs a value: the box's MA, 0..100 (a HIGHER MA = a FASTER, "
                  "tighter stroke; 0 = the slowest thump) or --auto",
                  file=sys.stderr)
            return 2
        else:
            ma = _num("speed")
            if not 0 <= ma <= 100:
                print(f"speed {ma:g} is not an MA value between 0 and 100 "
                      f"(0 slow, 100 fast)", file=sys.stderr)
                return 2
            # Sent AS the box's MA. There is one axis and this is it -- no conversion
            # here, and none in the driver either.

    if cmd == "pattern":
        if a.list:
            print("\n".join(PATTERN_NAMES))
            return 0
        if not a.n:
            print(f"pattern needs a name from: {', '.join(PATTERN_NAMES)}",
                  file=sys.stderr)
            return 2
        if a.n not in PATTERN_NAMES:
            # The DRIVER owns this list; refusing here just saves a round trip.
            print(f"'{a.n}' is not one of: {', '.join(PATTERN_NAMES)}", file=sys.stderr)
            return 2

    if cmd == "level":
        channel = (a.channel or 1) - 1
    elif cmd in ("zero", "pattern") and a.channel is not None:
        channel = a.channel - 1
    else:
        channel = None

    msg = send(cmd, level=level, channel=channel,
               ma=ma, name=a.n if cmd == "pattern" else None)
    got = wait_ack(msg["seq"], a.timeout)
    if got is None:
        # NOT a failure of the box — nothing was ever driven. Say what it means.
        print(f"NO DRIVER ANSWERED: no running session picked up '{cmd}'.\n"
              f"  nothing was sent to the box (a driver must own the link to zero it).\n"
              f"  to zero with no driver running, use k250-stop (it connects and kills).",
              file=sys.stderr)
        return 2
    if not a.quiet:
        print(f"{got.get('state', '?')} — driver {got.get('pid')} acked '{cmd}' "
              f"(seq {got.get('seq')})", flush=True)
    # The driver is the authority on whether the box is at zero; it reports the
    # channels it zeroed in the ack, so we echo that rather than assuming.
    return 0 if got.get("state") in ("zeroed", "stopping", "level",
                                     "speed", "pattern") else 1


if __name__ == "__main__":
    raise SystemExit(main())
