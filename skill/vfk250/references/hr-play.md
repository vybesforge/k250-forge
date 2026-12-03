# HR play (load only when a game or the strap misbehaves)

Games read the latest heart-rate beat and post `level` (power) / `speed` (MA) to a RUNNING block. One
process holds the strap, one drives the box. A game and a pattern never run together: the block under
it must be `flat` (default) or `tide` (power only, no MA). Anything else, or a second game, is refused
(exit 3, with the reason); a non-carrier `pattern` swap is refused while a game runs. Channel 1 only.

## One command
`k250 game MODE CAP SECS [--carrier tide]` (= `hr_session.py MODE --cap CAP --secs SECS`) runs the four steps
below in order, DETACHED (log `~/.cache/k250/hr-run.log`), and returns at once. `k250 hr` = heart rate now
(`HR 86 (live, 1s old)` / `NO LIVE HR (last 107, 4m old, feed stopped)`); `k250 game status`; `k250 game stop`.
However it ends (finish, stop, signal, failure, feed dying) it zeroes the box, releases the strap, marks the HR
file stopped and clears `hr-game.lock` / `hr_link.pid`; startup clears stale ones. **Never `cat hr-live.json`**: it
keeps the last beat after the feed dies. The box shuts off ~10 min after PW 0.

## By hand (order is load-bearing)
```bash
python3 scripts/run_block.py --cap CAP --level L --secs S --pattern flat     # 1. block FIRST
python3 scripts/hr_link.py                                                   # 2. background
python3 scripts/hr_drive.py --trace ~/.cache/k250/hr-live.json --feed-only   # 3. background
python3 scripts/hr_modes.py MODE --cap CAP --secs S                          # 4. the game
```
`--cap` and `--secs` are required. Steps 2–3 are long-lived background jobs (feed attach ~40 s); foreground
or `timeout` them and the trace goes stale ("no fresh HR to calibrate"). `hr_link` needs only
`bluetoothctl`; the rest need bleak. Read `effective:` in the mode's log: it carries the real numbers.

| mode | what it does |
|---|---|
| `mirror` | one stroke per heartbeat; power rides gently with HR |
| `punish` | hold a band around baseline; drift out and it drops |
| `earned` | stay calm under baseline+% for N s to unlock a step; a spike resets |
| `gate` | power creeps up; cross baseline+% and it SLAMS to zero until you settle |
| `cooldown` | calmer = softer AND slower, tapering to nothing |
| `mixed` | power DROPS as HR climbs but speed RISES |
| `reverse` | power DOWN and strokes SLOW as HR climbs |
| `tour` | all of the above |

**Live scene cap:** `--cap` is the ceiling; `~/.cache/k250/hr-session.json` `{"cap": 70}` is re-read every
tick and clamped under it (missing/garbage → the ceiling). Lower it mid-scene, no restart.

**Silences:** `level 0` and `zero` both write PW 0; any later `level N` (yours or a game's) lifts either.
`kill` is final.

## Tuning
- Bands are % of a baseline from the wearer's current HR (median ~6 s). A band must STRADDLE the baseline
  (e.g. base−8 %..base+18 %) and match his real span; too wide and power barely moves.
- `gate` fails QUIETLY: if HR never crosses baseline+22 % the power just walks to the cap. The proof it
  fired is `!! GATE CLOSED @ HR n (limit m)` in the log. No such line → widen `--limit-pct`; don't shorten
  the run, don't report a game that never fired.
- Rewards must BUILD (~3–5 %/s); punish drops may be sharp. Send power every tick, MA only when it moved,
  and wait for each ack (`send()` is False when nobody answers).
- Poll `ctl.running`, not top-level `running`. `ctl.box.PW/MA` are intermittent echoes (None = no frame).
- MA is the box's own 0..100, higher = faster; character only, not level.

## Strap won't connect — in this order
1. `hr_link.py --check`: a holder that outlived its session owns the adapter, so every connect fails
   `InProgress` / not found. `hr_link.py --release` clears it. First suspect.
2. Is the watch broadcasting (no `0x180D` advertiser = no)? Re-arm Broadcast Heart Rate, screen awake,
   phone Bluetooth off. It sleeps after a couple of minutes; the game then reads stale HR and HOLDS LOW
   (the failsafe, not a bug) and the wedge returns: start a fresh `run_block`.
3. Watch MAC: `K250_HR_ADDR` / `GARMIN_HR_ADDR`, else `~/.config/k250/hr-watch.addr`; none → refuses.
4. Never write your own scan/connect loop, never cycle the adapter mid-scene. No HRV (HR only).

## Safety
Stale HR (>~6 s) holds LOW and says so once. `--cap` is clamped again by the driver; MA clamped 1..99.
STOP/SIGINT/SIGTERM rest at 1% with the link held. A killed controller may leave the box energised (no
dead-man timer): confirm PW=0 with `k250 stop` before restarting.
