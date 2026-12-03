# On-the-box check — the gate before publishing

The unit suites drive the REAL `Player` against a stub box, so they prove the logic and
prove nothing about the radio, the firmware, or the box's own echo. Anything that
touches the driver path needs this list before it goes to the repo.

Every step states what you should SEE. If you cannot point at the line, the step did not
pass — "it felt fine" is not a result.

**Before anything:** pads on **ch1**, loop complete and seated. Box on, LCD on
**Options → Remote App Control**, box Pattern = Stroke and Ramp Time = 0 set by hand. Decide the ceiling
NOW, from the wearer, for this session. The stop word (default `red`) is absolute.

Set a low ceiling for all of this — every step below is a plumbing check, not a scene.
`K` below is `skill/vfk250` in this repo (or the installed skill folder).

## 1. The driver still connects, drives and zeroes

```bash
$K/scripts/k250 block --cap 15 --level 12 --secs 30 --pattern flat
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
$K/scripts/k250 speed 50     # box MA, 0..100
```

The box must echo `STATE: {"MA": 50}`; `speed 101` must be REFUSED before anything is sent.

## 3. The zero channel — the safety path

```bash
$K/scripts/k250 zero      # PW=0, LINK HELD, run alive
$K/scripts/k250 level 12  # lift the zero / move the level
$K/scripts/k250 kill      # zero AND end the run
```

`zero` must drop power to nothing while the log keeps ticking (link held). Pattern ticks
stay at 0 until `level` or `pattern`. There is no `resume`. If `zero` returns exit 2
(`NO DRIVER ANSWERED`), nothing was sent and the box is unchanged — say so, never report
it as a stop.

## 4. A pattern that moves the character

```bash
$K/scripts/k250 block --cap 15 --level 12 --secs 60 --pattern speed_sweep
```

Flat power, MA sweeping. The wearer should feel the sweep OPEN into a buzz at the start; if it thickens
into a thump instead, the MA axis is inverted somewhere. Stop and fix before publishing.

## 5. The heart-rate path end to end

Strap in Broadcast HR. The game starts DETACHED and returns at once (a tool timeout must not
kill it). **Never `cat` hr-live.json.**

```bash
$K/scripts/k250 game mirror 20 60     # START: mode CAP% SECS; up to ~3 min to link the strap
$K/scripts/k250 game status           # running? which stage?
$K/scripts/k250 hr                    # `HR 86 (live, 1s old)` or `NO LIVE HR (...)` — the only read
$K/scripts/k250 game stop             # end it, zero the box, free the strap
```

- `k250 hr` must never print a stale sample as current. On `NO LIVE HR`, say so.
- `hr_modes` (in the log) prints its `effective:` bands, and a beat per heartbeat.
- Run `python3 tests/test_hr_intact.py` and `python3 tests/test_hr_stale.py` — they pin this
  by name so it cannot vanish quietly.

## 6. Stop it properly

```bash
$K/scripts/k250 stop
```

Exit 0 = the box echoed `PW=0` on every plugged channel. Anything else is UNCONFIRMED:
power the box off physically (hold any knob ~2 s). Never SIGKILL a driver — the box holds
its last power with no dead-man switch.

## Then

```bash
K250_SKIP_ADAPTER_CYCLE=1 K250_TOUR_TEST=1
for t in tests/test_*.py; do python3 $t || break; done
```

All green, every step above seen with your own eyes, and only then a push.
