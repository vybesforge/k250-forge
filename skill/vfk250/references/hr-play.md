# HR play — drive the box off the wearer's live heart rate

**One path: `scripts/hr_modes.py`.** It reads an HR **trace file** and posts `level` (POWER) /
`speed` (MA) to a RUNNING block over the control channel. One process holds the watch link, one
drives the box — never two watch connections, never a second BLE client.

Choosing a mode's numbers, and the internals you need while debugging a run: `hr-tuning.md`.

## The recipe (four commands — the order is load-bearing)

```bash
python3 scripts/run_block.py --cap CAP --level L --secs S --pattern tide      # 1. BLOCK FIRST
python3 scripts/hr_link.py                                                    # 2. background it
python3 scripts/hr_drive.py --trace ~/.cache/k250/hr-live.jsonl --feed-only   # 3. background it
python3 scripts/hr_modes.py <mode> --cap CAP --secs S                         # 4. the game
```

- `--cap` and `--secs` are REQUIRED — a mode with no deadline is a runaway on a person. `hr_modes`
  measures a baseline (median of ~6 s of live HR), then proves a driver is listening before it
  drives. Direction is baked into the mode; there is no `DIR` to set.
- **Steps 2 and 3 are BACKGROUND jobs — start them and leave them.** They are long-lived by design.
  Foreground them (or wrap them in `timeout`) and they exit, the trace goes stale, and the mode
  aborts `no fresh HR to calibrate`. The feed can take **~40 s** to attach; a quiet first
  half-minute is normal.
- **Interpreter:** `hr_link` needs only `bluetoothctl`; `hr_drive` and the box scripts need `bleak`
  (`~/.vfk250/bin/python`, or `VK250_PY`).
- **Read `effective:` in the mode's log** — the one-line blurb describes the mode; it does NOT carry
  this run's numbers.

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

`gate` fails QUIETLY — the one trap that reads as success. Check `hr-tuning.md` before running it.

### The live cap — move the scene cap mid-run, no restart

`--cap` is the wearer's **CEILING**: it binds, and it is the block's hardcap. The *scene* cap is
re-read from a state file **every tick** and clamped to that ceiling, so lowering it lands in
~0.5 s and raising it can never pass the wearer's word:

```
~/.cache/k250/hr-session.json      {"cap": 70, ...}
```

Missing, unreadable or nonsense falls back to the ceiling — the safe direction. The clamp is at
the WRITE, so a drop bites immediately even if a game misbehaves. Changing the ceiling itself
still needs a restart; changing the scene cap does not.

### After a game: it HOLDS (the warm hold)

A game that ends NORMALLY zeroes the power and KEEPS the block, the strap and the feed. The next
scene is one `hr_modes` call — **~7 s instead of ~110 s** (adapter cycle, block connect, strap
link, feed attach). A game that FAILS tears everything down instead; half a session is worse than
none. The hold leaves a `hr_link` holder owning the adapter (it is holding the STRAP for you, not
the box — the box's power is independent), so `link_status.py` reports BUSY until you
`hr_link.py --release`. Not a safety problem, an ownership one.

**A warm hold sets the POWER to 0 — it does NOT pause the driver.** The distinction matters: a
paused driver holds the box at 0 while ACKing and ignoring every level the next scene sends, and
a plain level cannot clear a pause. So the hold uses `level 0` (driver still running) rather than
`zero` (which pauses). If you ever DO pause by hand with `k250_control.py zero`, only
`k250_control.py resume` will bring it back — levels alone will not.

**Two different silences — do not confuse them:**

| how you silence it | what it is | how it comes back |
|---|---|---|
| `k250_control.py level 0` | a plain level write | the next `level N` restores it, instantly, no state |
| `k250_control.py zero` | a LATCHED pause (`PAUSED — PW=0, link held`) | only `k250_control.py resume` |

Use `level 0` to hold the box quiet between scenes (that is what the warm hold does). Use `zero`
for a deliberate dip *inside* a scene — it latches, so the scene's own level writes cannot undo
it, and it waits for `resume`. That latch is the feature: a paused driver cannot be re-energised
by a stray pattern tick.

**Known unknown — do not trust `resume` alone.** In one live run the mode's own `resume` did not
take: the driver logged no `RESUMED`, and the scene drove at 63–78% into a box that stayed at 0
for its whole length. The code path is covered by `test_hr_modes`, so the miss is environmental
and unexplained. The `level 0` hold above makes it moot, but if a scene after a hold feels like
nothing: `k250_control.py resume`, then re-send the level, then read the box's `PW` echo before
believing anything.

## Wire the strap — `hr_link.py` (step 2, then leave it running)

Do this AFTER the block is up: a held discovery owns the adapter, and the block's own scan then
fails `InProgress`. `hr_link.py` REFUSES when no block is running, because getting this order
backwards costs a whole debugging session. `hr_link.py --check` is safe to run at any time.

- **Power-cycle the adapter ×3 before every block**, or `hr_link` will not link however visible the
  strap looks. The wedge, its signature and why one pass does not stick: `protocol.md` (§ BlueZ
  wedge).
- The watch MAC is per-wearer: `K250_HR_ADDR` (or `GARMIN_HR_ADDR`), else one MAC in
  `~/.config/k250/hr-watch.addr`. With none it REFUSES — never guess a MAC.
- **No `0x180D` advertiser = the watch is not broadcasting** → re-arm **Broadcast Heart Rate** on
  the watch, screen awake. It cannot be done remotely; phone Bluetooth OFF helps.
- **The broadcast sleeps after a couple of minutes**, link held or not. The mode then reads stale HR
  and HOLDS LOW — that is the failsafe working, not a broken mode. The drop also re-wedges the
  adapter, so the next attempt needs the ×3 cycle again.
- **No HRV from this watch — quote HR only.** The fenix 6X sends HR but no RR intervals (`rr=0`), so
  RMSSD/pNN50 are null.

### When the strap won't connect — in THIS order

1. **`hr_link.py --check`.** A holder that outlived the session that started it OWNS the adapter, and
   every later connect fails `InProgress` / `device not found` — with nothing in those errors saying
   why. `hr_link.py --release` clears it. First suspect, not last.
2. Is the watch actually broadcasting? (Rule above.)
3. Only then look at hardware. **Never write your own scan/connect loop** — it loses the BlueZ race
   by construction. And never power-cycle the radio while a block is running.

## Safety (structural — do not defeat)

- **Stale HR holds LOW, never escalates** — no fresh sample within ~6 s and the level drops to the
  floor and HOLDS; it never climbs on silence. It now SAYS so, once, instead of going silent:
  silence read as "the mode is broken" and cost a live session to diagnose.
- `--cap` is the ceiling (the driver clamps again); MA is clamped 1..99. The live scene cap can
  only ever go UNDER the ceiling.
- STOP rests at 1% with the link held (not a disconnect); SIGINT/SIGTERM rest the same way; one mode
  at a time.
- Killing the controller mid-run may leave the box energised (no dead-man timer) — confirm `PW=0`
  with `k250_stop.py` / `link_status.py` BEFORE restarting.
