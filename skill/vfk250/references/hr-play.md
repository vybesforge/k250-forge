# HR play — drive the box off the wearer's live heart rate

**One path: `scripts/hr_modes.py`.** It reads an HR **trace file** and posts `level` (POWER) /
`speed` (MA) to a RUNNING block over the control channel. One process holds the watch link, one
drives the box — never two watch connections, never a second BLE client.

## The recipe (four commands — the order is load-bearing)

```bash
python3 scripts/run_block.py --cap CAP --level L --secs S --pattern tide      # 1. BLOCK FIRST
python3 scripts/hr_link.py                                                    # 2. background it
python3 scripts/hr_drive.py --trace ~/.cache/k250/hr-live.jsonl --feed-only   # 3. background it
python3 scripts/hr_modes.py <mode> --cap CAP --secs S                         # 4. the game
```

`--cap` and `--secs` are REQUIRED — a mode with no deadline is a runaway on a person. `hr_modes`
measures a baseline (median of ~6 s of live HR), then proves a driver is listening before it
drives. Direction is baked into the mode — you do NOT set a `DIR`.

**Steps 2 and 3 are BACKGROUND jobs — start them and leave them.** They are long-lived by
design: `hr_link` holds the adapter's discovery, `hr_drive` holds the strap link. Foreground them
(or wrap them in `timeout`) and they exit, the trace goes stale, and the mode aborts with
`no fresh HR to calibrate`. The feed can take **~40 s** to attach — it retries. A quiet first
half-minute is normal; a watchdog that kills a process for not having written yet kills it right
before it starts working.

**Interpreter:** `hr_link` needs only `bluetoothctl`; `hr_drive` and the box scripts need `bleak`
— run those with a python that has it (`~/.vfk250/bin/python`, or `VK250_PY`). `hr_drive` refuses
with a clear message when bleak is missing; run it without and that message is the thing to read,
not a mystery.

**Read `effective:` in the mode's log.** The one-line blurb describes the mode; it does NOT carry
this run's numbers. `effective: limit-pct=15 … cap=65 secs=120` does.

| mode | what it does |
|---|---|
| `mirror` | one stroke per heartbeat; power rides gently with HR |
| `punish` | hold a band around baseline; drift out and it drops |
| `earned` | stay calm under baseline+% for N s to unlock a step; a spike resets and costs ground |
| `gate` | power creeps up; cross baseline+% and it SLAMS to zero, latched until you settle |
| `cooldown` | calmer = softer AND slower, tapering to nothing (aftercare) |
| `mixed` | power DROPS as HR climbs but speed RISES (quiet, frantic) |
| `reverse` | power DOWN and strokes SLOW as HR climbs (pure inverted edging) |
| `tour` | all of the above back to back |

## Wire the strap — `hr_link.py` (one command, then leave it running)

Run this after the block is up (step 2 of the recipe above) — the order is the trap.

A Garmin in Broadcast HR advertises `0x180D` fine, but plain "scan then connect" fails
`device 'dev_..' not found` — and now and then it *works*, which makes it look flaky instead of
wrong. The cause is structural, so retrying harder never fixes it:

- **BlueZ DELETES a non-bonded device the moment discovery stops.** The connect always races that
  deletion and usually loses. With discovery held ON it connects every time — and stopping
  discovery afterwards drops the link again. `hr_link.py` keeps a `bluetoothctl` session alive
  holding both, and reconnects if the watch's broadcast sleeps.
- **Do NOT link the strap before the block.** A held discovery owns the adapter, and the block's
  own scan then fails `InProgress`. `hr_link.py` REFUSES when no block is running, because
  getting this order backwards costs a whole debugging session.

`hr_link.py --check` reports `LINKED` / `not linked` and is safe to run at any time.

- The watch MAC is per-wearer: `K250_HR_ADDR` (or `GARMIN_HR_ADDR`), else one MAC in
  `~/.config/k250/hr-watch.addr`. With none it REFUSES — never guess a MAC.
- `hr_drive` tries the ADDRESS first (the strap is already connected, so no scan is needed and it
  must not fight `hr_link`'s discovery); only if that fails does it scan for a `0x180D` advertiser.
- **No `0x180D` advertiser anywhere = the watch is not broadcasting** → re-arm **Broadcast Heart
  Rate** (Settings → Sensors & Accessories), screen awake. It cannot be done remotely. Phone
  Bluetooth OFF helps; an active Garmin Connect link competes for the watch.
- **The broadcast sleeps after a couple of minutes**, link held or not. The mode then reads stale HR
  and HOLDS LOW — that is the failsafe working, not a broken mode. Re-arm it on the watch; and note
  the drop also re-wedges the adapter, so the next attempt needs the ×3 cycle again.
- **No HRV from this watch — quote HR only.** The fenix 6X sends HR but no RR intervals (`rr=0`),
  so RMSSD/pNN50 are null. Do not build a mode or a claim on HRV from this strap; only some
  straps broadcast RR at all. (Not re-verified — check `rr_ms` in the JSONL if it matters.)
- **Power-cycle the adapter ×3 BEFORE every block or HR attempt** — three times, not once, and not
  only once it is already broken: `for i in 1 2 3; do bluetoothctl power off; sleep 2; bluetoothctl
  power on; sleep 2; done`. `InProgress` on the next scan while BlueZ still says `Discovering: no`
  follows *any* connect/disconnect, and it is what makes `hr_link` fail to link at all while the
  strap is plainly visible in discovery. It drops the BOX link, so redo the block afterwards.

### When the strap won't connect — in THIS order

1. **`hr_link.py --check`.** It names a **stray holder** (pid + age) and whether discovery is on.
   A holder that outlived the session that started it OWNS the adapter, and every later connect
   fails `InProgress` / `device not found` — with nothing in those errors saying why. Clear it
   with `hr_link.py --release`. This is the first suspect, not the last.
2. Is the watch actually broadcasting? (Rule above.)
3. Only then look at hardware.
4. **Do not write your own scan/connect loop.** It loses the BlueZ race *by construction*, so it
   can only spend your minutes — and a hand-rolled "hold" that drops the link then reads as the
   watch being broken. Use `hr_link.py`; it exists precisely because this is hard.
5. **Do not power-cycle the radio while a block is running** (rule above) — that is recovery for a
   wedged adapter when nothing is playing.

## Safety (structural — do not defeat)

- **Stale HR holds LOW, never escalates** — no fresh sample within ~6 s and the level drops to the
  floor and HOLDS; it never climbs on silence.
- `--cap` is the ceiling (the driver clamps again); MA is clamped 1..99.
- STOP rests at 1% with the link held (not a disconnect); SIGINT/SIGTERM rest the same way; one
  mode at a time.
- Killing the controller mid-run may leave the box energised (no dead-man timer) — confirm `PW=0`
  with `k250_stop.py` / `link_status.py` BEFORE restarting.

## Tune to HIS span

- Bands are a % of a baseline from HIS current HR (median ~6 s) — the same config fits the body in
  front of it (75 resting vs 95 warmed up).
- **A band must STRADDLE the baseline** — a floor equal to the baseline punishes a resting wearer;
  widen both ways (e.g. base−8 %..base+18 %).
- **`gate` fails QUIETLY — check the log, not your assumption.** Its default limit is baseline+22%.
  If his HR sits *at* his baseline and never climbs, the line is never crossed and the power just
  walks to the cap with no drama; sit him ON the line and it ping-pongs zero↔low and never builds.
  The log distinguishes them: `!! GATE CLOSED @ HR n (limit m)` is the slam. **No such line after a
  run means the threshold was never reached — widen `--limit-pct`, don't shorten the run, and
  don't report a game that never fired.**
- **A band wider than his real HR span makes the inversion imperceptible** — he occupies a thin
  slice of a linear ruler `pos=(hr-lo)/(hi-lo)`, so power barely moves. Narrow it to his span
  (rest ~75, worked ~100 ⇒ 70→100). Watch the trace to find both ends.
- Rewards must **BUILD** (`<≈+1.5/tick`, ~3–5 %/s); punish drops may be sharp.

## Reading it while it runs

- Poll `ctl.running`, NOT the top-level `running` — that field only reflects launcher-spawned runs,
  so a control-channel mode looks "dead after 4 s" if you read the wrong one.
- `ctl.box.PW` / `.MA` are intermittent write echoes; a `None` snapshot means no frame landed that
  instant. Log HR beside them so the coupling is visible.
- **Send POWER every tick, CHARACTER only when it moved**, and wait for each ack: `control.json`
  holds ONE message, so back-to-back posts clobber each other, and `send()` returns False when
  nobody answers (prove a driver is listening first).
- MA is the box's own `0..100`, higher = faster (99 ≈ 4 beats/s, 1 ≈ 0.25/s), and the games send
  that number as-is. Character only — it is not the level.
