---
name: vfk250
description: "Use when driving a Kink K250-4S e-stim box over BLE — single or dual channel, with heart-rate monitoring and games."
version: 3.0.9
author: vybesforge
license: Apache-2.0
platforms: [linux, macos, windows]
metadata:
  hermes:
    tags: [k250, e-stim, ble, hardware]
---

# vfk250 — K250-4S control (lean, V2)

## When to Use

Load this skill whenever a Kink K250-4S e-stim box must be driven, stopped, or
status-checked over BLE — scenes, manual blocks, dual-channel work, the vfk250
companion web app, or diagnosing link/ownership/channel state.

Self-contained driver for the Kink K250-4S 4-channel e-stim box over Bluetooth LE.
Engine layer from the k250-forge project (Apache-2.0, see NOTICE). V2 differences:
one driver code path for one or two channels (`k250_play2.py`), ceilings come from
the caller (the wearer's word or the companion web page) instead of a limits file,
and plug detection uses the authoritative `CA` array. The companion web app is its
own repo now — https://github.com/vybesforge/vfk250-web — and it spawns the scripts
in here; nothing in this skill depends on it.

## Setup (once per machine)

```bash
# Linux / macOS
python3 -m venv ~/.vfk250 && ~/.vfk250/bin/pip install bleak
export VK250_PY=~/.vfk250/bin/python     # the driver needs bleak; run_block honours this
```

```powershell
# Windows (PowerShell) -- same venv, different bin dir
py -m venv $HOME\.vfk250
& "$HOME\.vfk250\Scripts\python.exe" -m pip install bleak
$env:VK250_PY = "$HOME\.vfk250\Scripts\python.exe"
```

- **Windows is a supported host.** BLE runs on bleak's WinRT backend (verified against
  a live `Kx250-4S`: discovery, GATT connect, notifications and state reads all work).
  `link_status.py` and `k250_stop.py` reach for PowerShell where Linux uses `/proc` and
  `bluetoothctl`, and the launcher detaches playback with a Windows process group.
  Point `VK250_PY` at the venv's `Scripts\python.exe` — there is no `bin/python`.
- **macOS is a supported host** — verified against hardware, like Windows. It has no
  `/proc` (`link_status.py` falls back to `ps -eo`) and no `bluetoothctl` (it reads the
  `Connected:` group of `system_profiler SPBluetoothDataType`). If it ever reports
  `UNKNOWN`, that probe is the first thing to check.

- Box: powered on, LCD on **Options → Remote App Control** (that is when it advertises).
- Pads: channel 1 only by default, loop complete, seated. Channel 2 only per the dual rules below.
- Never hardcode a MAC: the BLE address is random per power-cycle; discovery is by the name `Kx250-4S`.

## The contract (non-negotiable)

1. Get a CEILING (percent) from the wearer **in this session**. None stated → ask once and do not drive. Pass it as `--cap`. Numbers from old sessions are not permission.
2. Channel 1 is the only channel unless the wearer says channel 2 is wired **and** placed. Current must never cross the heart or chest. No mains, no chest path, ever.
2b. **The box's hardware Maximum Power Level (MP) is the authoritative cap** — have the wearer set it to their true maximum BEFORE any AI-driven scene. Software ceilings and driver clamps are defense in depth, not a guarantee: an AI can make mistakes. (The web stack is tested down to small local models — testing is not a guarantee.)
3. The stop word (default `red`) is absolute: run stop ONCE and verify a fresh zero echo (`STATE: {"PW": 0}` in the log). Unreachable does NOT mean off — have the wearer power the box off physically (hold any knob ~2 s).
4. One BLE client at a time. `link_status.py` reports ownership; BUSY/BLOCKED means an owner exists, never that output is zero. Never start a second driver or reset the adapter while output is uncertain.
5. A failed launch ends the attempt: report once, stop. No retries, no escalation, never raise power to diagnose silence.
6. The launcher returns immediately while playback runs detached. Never wrap it in `timeout` or pipe it to `head`; that kills long scenes early.

## Drive

```bash
python3 scripts/run_block.py --cap CAP --level LVL --secs SECS --pattern tide
```

- Prints one JSON record `{pid, log, state: STARTING_NOT_VERIFIED, ...}` plus a LAUNCHED line. The launcher exiting is NOT the end of playback.
- Read the log once: expect `PLAY <pattern> base=...%`, `PW` echoes while it runs, and at the end fresh `STATE: {"PW": 0}` lines with `all zeroed (ended)`. Only that fresh zero supports a "stopped/zero" claim.
- **The log is compact.** Repeated identical `STATE:` lines collapse to one line plus `(previous repeated xN)`, so a five-minute run is ~200 tokens, not ~12,000. **Read it whole — do not `grep` around it.** A `PW: 0` always appears on a change, which is exactly what confirms a stop. `K250_STATE_RAW=1` restores one line per notification if you ever need the raw stream.
- **Eight patterns are launchable** (the ones with a tuned envelope): `arc`, `compress`, `signature`, `speed_sweep`, `sweep_drop`, `swell`, `tease`, `tide`. The engine ships **65**; the full list is in `references/patterns.md`. To ask at runtime, cheapest first: `scripts/k250_control.py pattern --list`, or read `k250_codec.PATTERN_NAMES` (stdlib-only — the launcher pre-validates against it, so an unknown name is REFUSED before launch).
- **Heart-rate play — FOUR steps, IN THIS ORDER: `run_block` → `hr_link` → `hr_drive
  --feed-only` → `hr_modes`. Read `references/hr-play.md` FIRST** — it is the whole
  procedure (modes, bands, the `effective:` line). The four pitfalls that cost real
  sessions:
  - steps 2 and 3 MUST be background jobs — never a foreground timeout (the feed exits, the
    trace goes stale, the mode aborts `no fresh HR to calibrate`);
  - **never write your own scan/connect script** — use `hr_link.py` / `hr_drive.py`; a
    hand-rolled connect loses the BlueZ race. Link won't come up → `hr_link.py --check` FIRST,
    then act on what it says;
  - **a held link OUTLIVES the session that started it** and then OWNS the adapter, so every
    later connect fails `InProgress` with nothing to point at. `--check` names it, `--release`
    clears it;
  - **never power-cycle the radio during a scene** — it drops the box link and kills the run.
- Optional envelope: `--base B --peak P` override the flat `--level` (both ≤ cap; the JSON record echoes level, base and peak).
- Bounds enforced in launcher AND driver: `0 < level <= cap <= 100`, `1 <= secs <= 3600`.

## Dual channel (V2)

Same launcher, add the ch2 fields — `k250_play2.py` is the single code path for one or two channels:

```bash
python3 scripts/run_block.py --cap 50 --level 30 --secs 300 --pattern swell \
                             --cap2 25 --level2 12 --pattern2 tide
```

- Each channel gets its OWN waveform frame (pattern/base/peak) and its OWN ceiling; ch2 never inherits ch1's numbers. AC-select + PW/MA writes are atomic under one lock, so a value can never land on the wrong channel.
- Preconditions (the driver verifies and REFUSES both channels rather than degrading silently):
  - ch2 must read **Active** in `CA` (pads plugged).
  - Each driven channel's box **Pattern** is set **by hand** (the box refuses `PA` writes over BLE): **`Stroke`, `Intense` as fallback**. A blank slot rejects power (echoes `PW: 0`); the generator running under our stream is what `MA` dials — wanted, not a conflict. **Never `Manual`.**
- Start low (≈10%) on a freshly wired channel and verify per-channel echoes in the log before raising anything.

## Zero (between beats) vs Stop (end the session)

These are different acts and must not share a button. Zero drops him to nothing
and keeps the scene; stop ends the run.

```bash
"$VK250_PY" scripts/k250_control.py zero        # power to 0, LINK HELD, session alive
"$VK250_PY" scripts/k250_control.py resume      # back to the pattern's own level
"$VK250_PY" scripts/k250_control.py level 34    # move the level LIVE, no restart
"$VK250_PY" scripts/k250_control.py level 45 --channel 2
"$VK250_PY" scripts/k250_control.py speed 80    # lock CHARACTER (box MA 0..100); higher = FASTER
"$VK250_PY" scripts/k250_control.py speed --auto  # release it back to the wave
"$VK250_PY" scripts/k250_control.py pattern tease # swap the DRIVER'S wave mid-run
"$VK250_PY" scripts/k250_control.py pattern --list
"$VK250_PY" scripts/k250_control.py kill        # zero AND end the run
"$VK250_PY" scripts/k250_control.py status      # read the last ack; no BLE, no box
```

`scripts/k250 <verb>` is the same for a human's fingers (`k250 zero`, `k250 speed 80`,
`k250 --help`). `k250-zero` / `k250-resume` / `k250-level` / `k250-speed` / `k250-pattern`
still work — they are thin aliases for it, not a second implementation.

**`level` vs `speed` vs `pattern` — three different axes, do not mix them up:**

| command | axis | what it changes |
|---|---|---|
| `level N` | POWER | where the wave sits; the shape moves, it is not flattened |
| `speed N` | MA / character, box **0..100** | a HIGHER MA = a FASTER, tighter stroke; **locked**, so a sweeping wave cannot undo it |
| `pattern NAME` | the wave itself | the driver's OWN waveform — **not** the box's `PA` slot |

**`pattern` swaps the DRIVER'S wave, not the box's slot** (the box refuses `PA` writes; its
own Pattern is set by hand). Ours is the stream of `PW` values, swappable live, and the run
keeps its deadline and ceiling through the swap.

The commands are *messages* to the running driver — it owns the single BLE link, so a
mid-scene change cannot be a second client. What must not be got wrong:

- **`zero` ≠ `stop`** — zero keeps the link, the deadline and the scene; stop ends it.
- **Exit 2 = NO DRIVER ANSWERED**: nothing was sent to the box, power is unchanged. Never
  report it as a zero; with no driver running, zeroing power is `k250-stop`.
- A `zero` only reaches a driver started **after** it landed. In doubt, `status`.

## Stop — the session ender

```bash
"$VK250_PY" scripts/k250_stop.py
```

- Kills any running `k250_play*` driver, then zeroes every plugged channel and prints a `STOPPED:` line naming the channels it wrote.
- Exit 1 / no zero echo = UNCONFIRMED → physical power-off (hold a knob ~2 s). Never SIGKILL a driver yourself: the box holds its last power with no dead-man switch.
- **Link drop mid-run**: `k250_play2.py` catches the dead link during shutdown, makes ONE fresh reconnect attempt to zero every driven channel, and exits **4 = ZEROING UNCONFIRMED** if that also fails (the log then carries the physical power-off instruction). Treat exit 4 as an unconfirmed stop, never as success.
- A kill cannot be undone by `resume` — the driver is gone. That is the point.

## Status / ownership (read-only; never touches BLE)

```bash
python3 scripts/link_status.py
```

IDLE → safe to launch (or make one direct probe). BUSY/CONFLICT → report the existing owner and do nothing. A stale cache is not live evidence, and a link is not proof of output — but the box will TELL you if asked: an empty `PW` payload (`read_pw()`) returns the live level of the selected channel. It is only absent from a read-all.

## Firmware & protocol traps

- **Firmware 1.x is NOT supported — and the box SHIPS with v1.08**, so a new one is refused.
  Update it with Kink's updater: https://www.kinkstore.com/estim/firmware/ . The driver refuses
  any non-2.x major, and refuses when `FV` never arrives (the axis values themselves are in the
  bullets below and in `references/protocol.md`).
- **Both output axes are the box's own, `0..100`, and there is no conversion anywhere:**
  `PW` `0` = off, `100` = peak; `MA` `0` = slowest, `100` = fastest. Sent as written — no
  scaling, no apex of our own, no inversion. Settled by feel on the box 2026-12-01.
  `tests/test_speed_axis.py` guards the absence of any of that — including an engine-scale
  literal in an MA call.
- **The box's Pattern is not readable or writable over BLE** — and note the wire calls it
  `PA` while the box calls it **Pattern**: it is NOT Pulse Adjust. A live slot reports a
  constant `Rhythm` whatever is selected — a name the current firmware does not even offer,
  so it is a leftover, not a reading. Set the Pattern by hand. For plug state use `CA`, which
  is NOT in read-all: request it explicitly (`{"CA": ""}`).
- `MP` is the box's own master cap (L-05..L-100) and limits every channel regardless of software. Ask the wearer what it is set to; don't assume.
- **BlueZ wedge: `org.bluez.Error.InProgress` on the NEXT scan while BlueZ still says `Discovering: no`, `find()` then failing.** It follows *any* connect/disconnect → **power-cycle ×3 before EVERY block or HR attempt**, not once (`for i in 1 2 3; do bluetoothctl power off; sleep 2; bluetoothctl power on; sleep 2; done`). It drops the box link too. Skipping it is why `hr_link` fails to link while the strap sits visible in discovery. Mechanics: `references/protocol.md`.
- **Windows**: no BlueZ to wedge, and ownership/link come from the process list and a PnP node instead — the same two questions, different probes. Details: `references/protocol.md`.

## Companion web app (separate repo)

Not here any more — it is its own project: **https://github.com/vybesforge/vfk250-web**
(FastAPI bridge + single-page UI: chat personas, per-channel ceilings, a stim queue,
portrait generation). It spawns the scripts in this skill, so a checkout of this repo is
its runtime dependency and `config.yaml → k250` points at it. Nothing in this skill
imports or needs the app.
