# Pattern vocabulary — all 65

Loaded **on demand**. `SKILL.md` names only the eight the launcher accepts; this
file is the full engine vocabulary the driver can be asked to run.

## The eight the launcher takes

`run_block.py --pattern` accepts exactly these — they are the ones with a tuned
`base`/`peak` frame:

```
arc  compress  signature  speed_sweep  sweep_drop  swell  tease  tide
```

## Why the list moved out of SKILL.md

It was inlined "so a small model needs no lookup". Measured, that was the wrong
trade: the list is ~8.7 KB of the skill's 13 KB — **~2,200 tokens on every single
load**, to reveal 58 names a launcher call would refuse. Naming the eight that
work costs two lines, and `k250_control.py pattern --list` answers the rest in
one cheap command. Context is the scarce resource on a local model; spend it on
the scene, not on sixty-three names it cannot use.

## All 65 names

Authoritative source: `k250_codec.py` → `PATTERN_NAMES` (stdlib-only, so a tool
can validate without `bleak` installed). The driver asserts its own table matches
this set at import, so drift fails loudly at start-up, never mid-scene.

```
  arc, ascend, bounce, buzzline, climb, compress, cooldown, crawl, creep,
  crescendo, dice, dread, drift, dual, edge, edging_continuous,
  edging_pulse, edging_wave, engulf, fangs, flat, flick, friction, groove,
  heartbeat, heavy, high_sweep, jelly, knead, lie, lift,
  light_pulse, light_stutter, map, metronome, milker, mirror, pain_edge,
  pain_shocks, pain_slow_ramp, pain_stutter, power_sweep, power_sweep_rich,
  pulse, rain, ration, ripple, signature, sound, speed_step, speed_sweep,
  stutter, sweep_drop, sweep_hold_zero, swell, switchback, tease,
  teasing_continuous, teasing_pulse, teasing_stutter, thrust, tickles,
  tide, trap, verge
```

## Live names (the other axis)

`k250_control.py pattern NAME` swaps the **driver's own wave mid-run** and takes
any of the 65 above. It is not the box's `PA` slot — the box refuses those
over BLE and they are set by hand.

## Character, not level

The character axis is `MA` (`k250_control.py speed N`, the box's own **0..100**):
a HIGHER MA is a FASTER, tighter stroke (99 ≈ 4 beats/s, 1 ≈ 0.25/s). It changes what the
wave is *made of*, not how strong it is -- `speed N` and `level N` are different
axes, so do not read one as the other. A pattern normally sweeps MA; `speed N`
locks it against the sweep. (the driver refuses any other firmware.)
