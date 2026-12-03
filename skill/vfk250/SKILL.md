---
name: vfk250
description: "Use when driving a Kink K250-4S e-stim box over BLE — single or dual channel, with heart-rate monitoring and games."
version: 4.2.0
author: vybesforge
license: Apache-2.0
platforms: [linux, macos, windows]
metadata:
  hermes:
    tags: [k250, e-stim, ble, hardware]
---

# vfk250 — drive a Kink K250-4S

This file is all you need. Open `references/` only when a step below says so.
`K` = this skill's folder: `~/.hermes/skills/vfk250` (default profile) or `~/.hermes/profiles/local/skills/vfk250` (MM). Run everything as `$K/scripts/k250 VERB`, setting `K=` in the same command; never python3/bash by hand.

## Safety (read first)

1. Ask the wearer for a ceiling (percent) **this session**. No number → ask once, do not drive. It is `--cap`.
2. Channel 1 only, unless the wearer says channel 2 is wired **and** placed. Never across the heart or chest.
3. Wearer sets the box's Maximum Power Level (`MP`) to their true max first. Software caps are a backup.
4. Stop word (default `red`) is absolute: run **stop** once (`k250 game stop` if a game is running, else `k250 stop`). Box unreachable = **not off**: hold any knob ~2 s.
5. One BLE client. If `k250 link` is not `IDLE`, report the owner and stop. Never start a second driver.
6. A failed launch ends the attempt: report once. No retries, never raise power to diagnose silence.
7. Launchers exit at once; playback continues. Never wrap them in `timeout` or pipe to `head`.
8. `zero` ≠ stop: `zero` writes PW=0 and keeps the scene; `kill` / `stop` ends the run.
9. A heart-rate game and a pattern never run together (see HR play).
10. The box powers itself OFF after ~10 min at PW 0. Between scenes park at `level 1`.

## Setup (once)

```bash
python3 -m venv ~/.vfk250 && ~/.vfk250/bin/pip install bleak
export VK250_PY=~/.vfk250/bin/python
```

Windows (venv under `Scripts\`, not `bin/`): `py -m venv %USERPROFILE%\.vfk250` then
`%USERPROFILE%\.vfk250\Scripts\pip.exe install bleak`. Run the front door as
`$K\scripts\k250.cmd VERB` or `py $K\scripts\k250 VERB` (the sh polyglot needs a Unix shell).

Box: on, LCD at **Options → Remote App Control**, pads on channel 1. By hand on the box, before a session: **Pattern = Stroke** (BLE can't read or set the box's own pattern; Never Manual, a blank slot rejects power) and **Ramp Time = 0** (also not on BLE; otherwise power rises lag ~1 s). Never hardcode a MAC. Hosts: Linux, Windows, macOS — see `references/protocol.md`. The HR strap link (`k250 game`) is Linux-only (`bluetoothctl`); driving the box works on all three.

On Linux `run_block.py` power-cycles the Bluetooth adapter ×3 itself before launch. Never do it yourself, never mid-scene.

## 1. Check the link (read-only)

`$K/scripts/k250 link` → `IDLE` = safe to launch. Anything else: report the owner, do nothing.

## 2. Drive a block

```bash
$K/scripts/k250 block --cap 50 --level 30 --secs 300 --pattern tide
```

Patterns: `arc compress signature speed_sweep sweep_drop swell tease tide` (+ `flat`); all: `k250 pattern --list`. Optional `--base B --peak P` (≤ cap). Bounds: `0 < level <= cap <= 100`, `1 <= secs <= 3600`.

It prints JSON + `LAUNCHED` and exits; playback goes on. Read the log it names, whole: look for `PLAY ...`, and at the end a fresh `STATE: {"PW": 0}` with `all zeroed (ended)`. Only that means it stopped.

## 3. Change a running block

Messages to the running driver (it owns the only BLE link), via `$K/scripts/k250`. **Exit 2 = NO DRIVER ANSWERED**: nothing sent, power unchanged. Not a zero. With no driver use `k250 stop`.

| Goal | Command |
|---|---|
| Silence, keep the scene | `k250 zero` |
| Raise / move power (also lifts a zero) | `k250 level 34` (ch2: `--channel 2`) |
| Lock character (MA 0 slow … 100 fast) | `k250 speed 80` |
| Give character back to the wave | `k250 speed --auto` |
| Swap the wave on every live channel | `k250 pattern tease` |
| End the run | `k250 kill` |
| Last ack, no BLE | `k250 status` |
| Read the box with no driver | `$K/scripts/read_state.py` |

After `zero` the pattern stays at PW 0 until the next `level N` or `pattern NAME`. `kill` is final. `level` = power, `speed` = character, `pattern` = which wave.

## 4. Stop

`$K/scripts/k250 stop` — kills any driver, zeroes every plugged channel, prints `STOPPED:` only when the **box reports** PW=0. Exit 1 / driver exit 4 = UNCONFIRMED → power off by hand. Never SIGKILL a driver.

## Dual channel

Add `--cap2 25 --level2 12 --pattern2 tide` to `k250 block`. Each channel has its own pattern, level, cap. Refused unless ch2 reads **Active**. Set each channel's box Pattern to Stroke by hand. Start a new channel at ~10%.

## HR play (heart-rate games)

**HR game → runs in the background and returns at once. Check HR with `k250 hr`. Stop with `k250 game stop`.**

```bash
$K/scripts/k250 game earned 80 300    # START: MODE CAP% SECS (cap = wearer's number); add --carrier tide if wanted
$K/scripts/k250 hr                    # heart rate NOW: `HR 86 (live, 1s old)` or `NO LIVE HR (...)`
$K/scripts/k250 game status           # running? which stage?
$K/scripts/k250 game stop             # end it, zero the box, free the strap
```

- Linking the strap takes up to ~3 min. Poll `game status` / `hr` every ~30 s; never start a second game.
- `k250 hr` is the **only** way to read heart rate; never `cat` hr-live.json. On `NO LIVE HR`, say so; never quote the old number.
- Modes: `mirror punish earned gate cooldown mixed reverse tour`. Channel 1 only. A game and a pattern never run together. Strap trouble, tuning: `references/hr-play.md`.

## Firmware

2.x only (refused otherwise). `PW` and `MA` are the box's own 0..100, sent as written. Protocol traps: `references/protocol.md`.
