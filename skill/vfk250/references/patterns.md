# Patterns (load only to pick a wave name)

`run_block.py --pattern` takes: `arc compress signature speed_sweep sweep_drop swell tease tide flat`
(each has a tuned base/peak frame). `k250 pattern NAME` swaps the DRIVER's wave mid-run (any name below,
all driven channels); it is not the box's own Pattern slot, which is set by hand.

Source of truth: `k250_codec.PATTERN_NAMES` (the driver asserts it matches its table at import).

```
arc ascend bounce buzzline climb compress cooldown crawl creep crescendo dice dread drift dual edge
edging_continuous edging_pulse edging_wave engulf fangs flat flick friction groove heartbeat heavy
high_sweep jelly knead lie lift light_pulse light_stutter map metronome milker mirror pain_edge
pain_shocks pain_slow_ramp pain_stutter power_sweep power_sweep_rich pulse rain ration ripple
signature sound speed_step speed_sweep stutter sweep_drop sweep_hold_zero swell switchback tease
teasing_continuous teasing_pulse teasing_stutter thrust tickles tide trap verge
```

`MA` (`speed N`, the box's 0..100, higher = faster) sets what the wave is made of; `level` is how
strong. A pattern normally sweeps MA; `speed N` locks it.
