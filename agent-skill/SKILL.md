---
name: k250-operator
description: "Use when driving the Kink K250-4S e-stim box from an agent. The two hard rules, the limits contract, the protocol traps, and heart-rate monitoring and games."
version: 1.1.0
---

# K250-4S — driving the box from an agent

Copy this folder into your agent's skills directory (or paste it into whatever your harness
auto-loads). Nothing here is specific to one agent: it is the portable version of the operator skill
used while building this repo, and it is deliberately short. The repo itself — `README.md`,
`FINDINGS.md`, `k250_play.py` — is the reference; this file is the part that must not be lost.

## The two hard rules

1. **The stop word ends everything, instantly.** No negotiation, no "one more", no check-in
   afterwards. Run `k250-stop` and stop talking about it. The wearer's stop word is in
   `limits.json` (`stop_word`, shipped default `red`). The hardware kill switch — hold any knob ~2 s
   — needs no software at all, and either one is sufficient.
2. **No sensation means power DOWN, then check the loop — never more power.** "I feel nothing" is a
   **fault report, not a blank cheque.** A pad that is loose or half-attached concentrates the
   current into a smaller area, and that is what burns people. Stop, lower, then verify pads are
   seated and the cable is attached. Never escalate into silence, and never tell the wearer it
   "should" be working.

## Non-negotiable

- **The limits file belongs to the wearer.** Never edit `limits.json`, and
  never work around the ceiling: a driver exists to hold the agreement, not to change it. If more
  is wanted, the wearer raises it themselves (the page's *AI power ceiling* → Apply, which merges
  and backs up). The one override is **their own Manual level**: when they set it above the ceiling
  the bridge marks that run, and the engine refuses the same flag on every tool path and without
  that marker. `--override-ceiling` is never a driver's flag.
- The ceiling lives in `limits.json` — and it is **clamped in code**. The engine refuses to write
  above `power.max_percent` no matter what you ask for, and a command-line `--hardcap` can only
  lower it. Never work around it, and never edit it to raise a limit mid-scene without a spoken,
  explicit request from the wearer. (`--limits-show` reports the one file
  that is actually enforced.)
- The session budget (`session.max_duration_s`) is enforced the same way, by `k250_session.py`.
  When it refuses, the answer is stop — not a workaround.
- Read `safety.hard_stops` in `limits.json` before the first run. No pad path across the chest or
  heart. Never on mains power. Loops loose.
- **The wearer is the only instrument.** See below.

## Operating

| | |
|---|---|
| check the box | `k250-status` — firmware, battery, **live channels**, pattern/speed per channel |
| **set the pattern FIRST** | **Ask the wearer to set it on the box by hand** — `Stroke` on `v2.00.08b` (preferred, `Intense` as fallback), `Manual` on `v1.08`. You cannot do it: 2.x refuses every pattern write over BLE. Left on one of the box's own generators, the box's waveform runs and your level is laid on top of it instead of being the whole signal |
| run a pattern | `k250-scene <pattern> --base N --secs N` · `k250-scene --list` for all of them |
| run any key | `k250-play <key> --level N` — ONE entry point for patterns **and** imported stims; the key can be a pattern name, a `category/name` stim key, or the label the page shows ("Intro 6"). `k250-play --list` shows the whole catalogue. An ambiguous key is refused with the candidates, never guessed |
| stop | `k250-stop` — zeroes every channel and kills any running pattern. Exit 1 = could not reach the box: treat as unsafe and get to it physically |
| your ceilings | `k250-scene --limits-show` · `python k250_play.py --limits-show` on Windows |
| no bash (Windows) | `venv\Scripts\python k250_play.py …` — the engine reads `limits.json` itself, so the ceiling still applies |

**Battery:** mention it at or below `battery.report_below_percent` in `limits.json` (10 % by default),
or if the box drops off BLE and low charge is the plausible cause. Above that it is noise — the pack
idles in the 20–30 % band on a bench charger, and it has gone flat mid-scene before, so the threshold
is the only figure worth acting on.

## Heart-rate play — monitoring and games

`hr_drive.py` reads a standard BLE heart-rate strap (service `0x180D`) and either DRIVES the box
(raw `PW` frames into the held-link controller's FIFO) or, with `--trace FILE --feed-only`, streams
`{"hr":N}` samples for an engine pattern to ride — one process holds the watch link, one drives the
box, never both. `hr_modes.py <mode>` runs **seven HR game modes** off that same trace: `mirror`,
`punish`, `earned`, `gate`, `cooldown`, `mixed`, `reverse` (`tour` plays them back to back). The
engine also ships the HR-reactive patterns `hr_follow` and `mirror`.

- The strap's BLE address is **per-wearer — never hardcoded**: set `GARMIN_HR_ADDR` or
  `~/.config/k250/hr-watch.addr`; the driver REFUSES to guess a MAC that could be someone else's body.
- The limits file still binds: PW is clamped to `power.max_percent`, MA to 1..99. A stale trace
  (>5 s) holds **low** and never escalates on silence, and every mode rests at `PW=1` on exit.
- Needs the held-link controller running (`k250_ctl.py`).

## Protocol traps that look like bugs

- **The value scales are firmware-dependent.** `v1.08`: `PW` and `MA` are both `0..10000` (1 % = 100).
  **`v2.00.08b`: both are plain `0..100`** — `PW=5` is 5 %, and `MA` clamps at 100 (anything above
  echoes back as `100`). The engine maps them from the firmware the box reports. Writing frames by
  hand means getting this right, or the box clamps silently and the axis looks dead.
- **`PW` is never reported back.** A read-all omits it — power is only echoed when written. Nothing
  in the software can confirm power is flowing; the wearer is the only instrument. `CA`
  (`Active`/`Unplugged`) proves an electrode is *attached*, which is load, not delivery.
- **A pattern change zeroes that channel's power and frequency.** Re-send power after any `PA`
  write; the engine's `set_pattern()` already drops its caches for this reason.
- **A channel with a blank pattern refuses power entirely** — the box echoes `PW: 0` while `CA`
  says `Active`. Give the channel a pattern first.
- **One BLE connection at a time.** Never run two tools at once. Don't pair the box in the OS
  Bluetooth settings — a paired connection locks the tool out; let the tool scan.
- **The box stops advertising when it sleeps.** A scan that finds nothing is usually that: wake it
  (press any knob ~1 s) and put it on Options → Remote App Control.
- **The box also stops advertising while connected** — so after a mid-session drop it won't
  re-advertise on its own. Recovery, cheapest first: (1) `bluetoothctl disconnect <addr>` to clear
  the stale link on OUR side (a killed controller leaves BlueZ holding a phantom connection that
  keeps the box silent — check `bluetoothctl devices Connected` before blaming the box); (2) if that
  fails, power-cycle the box or toggle BLE mode off/on. A drop mid-session is **not reliably
  recoverable by software** — treat it as "run over, use the physical kill switch," and use the
  connect-time signal warning (≤ -80 dBm) to catch fragility before the drop.
- **The LCD glitches while you drive it** — tab jumping, smearing. Cosmetic, and a useful sign that
  writes are landing. Not a bug to chase.
- In Manual mode `PW` = Power Multiplier and `MA` = Link Delay (seconds), not frequency. `MA` is a
  beat *period*: `MA=0` is the buzziest, `MA=10000` ≈ one beat per second. Slow beats deliver less
  average energy — compensate power upward as `MA` rises, or it reads as weak.
