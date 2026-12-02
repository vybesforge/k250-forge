# HR tuning & debugging — the bands, and the internals

Load this when you are *choosing* a mode's numbers or *diagnosing* a run. The procedure, the modes
and the traps are in `hr-play.md`.

## Tune to HIS span

- Bands are a % of a baseline from HIS current HR (median ~6 s) — the same config fits the body in
  front of it (75 resting vs 95 warmed up).
- **A band must STRADDLE the baseline** — a floor equal to the baseline punishes a resting wearer;
  widen both ways (e.g. base−8 %..base+18 %).
- **`gate` fails QUIETLY — check the log, not your assumption.** Its default limit is baseline+22%.
  If his HR sits *at* his baseline and never climbs, the line is never crossed and the power just
  walks to the cap with no drama; sit him ON the line and it ping-pongs zero↔low and never builds.
  The log distinguishes them: `!! GATE CLOSED @ HR n (limit m)` is the slam. **No such line after a
  run means the threshold was never reached — widen `--limit-pct`, don't shorten the run, and don't
  report a game that never fired.**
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
