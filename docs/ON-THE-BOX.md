# On-the-box check — the gate before publishing

The unit suites drive the REAL `Player` against a stub box, so they prove the logic and
prove nothing about the radio, the firmware, or the box's own echo. Anything that
touches the driver path needs this list before it goes to the repo.

Every step states what you should SEE. If you cannot point at the line, the step did not
pass — "it felt fine" is not a result.

**Before anything:** pads on **ch1**, loop complete and seated. Box powered on, LCD on
**Options → Remote App Control** (the only state it advertises in). Decide the ceiling
NOW, from the wearer, for this session. The stop word (default `red`) is absolute.

Set a low ceiling for all of this — every step below is a plumbing check, not a scene.

## 1. The driver still connects, drives and zeroes

```bash
python3 scripts/run_block.py --cap 15 --level 12 --secs 30 --pattern flat
```

Then read the log it prints, WHOLE (it is compact):

- `found <addr> Kx250-4S` — discovery worked.
- `axes    : firmware 2.00.09--v2.00.09 — PW and MA are both the box's own 0..100
  (MA 0 = slow, 100 = fast), PA refused by the box` — the one axis line, no table.
- `live channels: [1]`
- `PLAY flat base=12.0% peak=12.0% secs=30.0 (ch1)`
- `STATE: {"PW": 12}` — the box echoing the level.
- at the end, a **fresh** `STATE: {"PW": 0}` with `all zeroed (ended)`. Only that supports
  a "stopped" claim.

## 2. Live control, in the BOX's own numbers

```bash
python3 scripts/k250_control.py speed 50     # box MA, 0..100
```

- The box must sit at **MA 50** — check its own echo in the log (`STATE: {"MA": 50}`).
- The ack and the log carry both numbers: `SPEED -> 1250 locked (box MA 50)`.
- `speed 50` must NOT land on box MA 62. That was the bug: the CLI converted with a
  hardcoded factor while the launcher chose a different axis top.
- `speed 101` must be REFUSED before anything is sent.

## 3. The pause channel — the safety path

```bash
python3 scripts/k250_control.py zero      # power to 0, LINK HELD, run alive
python3 scripts/k250_control.py resume    # back to the pattern's level
python3 scripts/k250_control.py kill      # zero AND end the run
```

`zero` must drop power to nothing while the log keeps ticking (link held). If `zero`
returns exit 2 (`NO DRIVER ANSWERED`), nothing was sent and the box is unchanged — say so,
never report it as a stop.

## 4. A pattern that MOVES the character — and which end is the buzz

```bash
python3 scripts/run_block.py --cap 15 --level 12 --secs 60 --pattern speed_sweep
```

Flat power, MA sweeping the axis, so the wearer feels the whole character range without power
changing under him. Two things to confirm, and the second is the one that matters:

1. the patterns still write MA through the mapping at all;
2. **the buzz is at the START of the sweep, not the end.** `speed_sweep`'s docstring ramps
   from the buzziest end, and the box's `0` is its SLOW end — so if he reports the sweep
   *thickening* into a thump instead of opening up into a buzz, the inversion in `ma()` has
   been lost and every pattern in the repo is running backwards.

If that happens, stop and fix `ma()` before publishing: the failure is silent everywhere else.

## 5. The heart-rate path end to end

Strap in Broadcast HR. **Order matters** (block first, strap second):

```bash
python3 scripts/run_block.py --cap 20 --level 12 --secs 180 --pattern flat
python3 scripts/hr_link.py                      # background it; prints STRAP LINKED
python3 scripts/hr_drive.py --trace ~/.cache/k250/hr-live.jsonl --feed-only   # background too
python3 scripts/hr_modes.py mirror --cap 20 --secs 60                         # foreground
```

- `hr_link.py --check` reports the link and names any stray holder.
- `hr_modes` prints its `effective:` bands, and a beat per heartbeat. It sends the MA itself
  -- one axis, so there is no arithmetic left for the games to do.
- Run `python3 tests/test_hr_intact.py` — it pins all of this by name so it cannot vanish
  quietly.

## 6. Stop it properly

```bash
python3 scripts/k250_stop.py
```

Exit 0 = the box echoed `PW=0` on every plugged channel. Anything else is UNCONFIRMED:
power the box off physically (hold any knob ~2 s). Never SIGKILL a driver — the box holds
its last power with no dead-man switch.

## Then

```bash
python3 tests/test_ble_resync.py && python3 tests/test_control_pause.py && \
python3 tests/test_hr_intact.py && python3 tests/test_hr_link.py && \
python3 tests/test_hr_modes.py && python3 tests/test_pattern_axis.py && \
python3 tests/test_speed_axis.py && python3 tests/test_stop_confirm.py
```

All eight green, and every step above seen with your own eyes, and only then a push.

One more suite is opt-in because it is slow (~1 minute — every HR game calibrates for
6 s off the trace), and it is worth running whenever the HR path or the driver's control
channel has changed:

```bash
K250_TOUR_TEST=1 python3 tests/test_hr_games_tour.py
```

It drives each of the seven games through the shipped command line against a stub driver
and judges the messages per game. `K250_TOUR_MODES=gate,mixed` runs a subset;
`K250_TOUR_FULL=1` also runs the shipped `tour` end to end.
