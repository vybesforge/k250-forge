#!/usr/bin/env python3
"""K250-4S pattern engine — the LIBRARY, not a driver.

In Manual mode the Power Multiplier (PW) is the only continuous control, so a
"pattern" here is a time-series of PW values. MA (Multi Adjust) is the character
axis; the Reverse Polarity Switch is box-only (not in the BLE protocol).

VALUE SCALE: percent, and the box takes the percent as-is. A 30 % run writes
PW=30.

The ONLY thing that drives the box is `k250_play2.py` (one or two channels). It
imports this module for the pattern vocabulary and the Player engine. There is no
second entry point here, and no limits file: the ceiling is the caller's, for
that session.

Safety: every run ends with PW=0, and the caller's hardcap is what refuses to
write above it.
"""
import asyncio
import json
import os
import math
import random
import time

from k250_codec import PATTERN_NAMES

from k250_ble import K250
import k250_control as control

T0 = time.time()


def log(*a):
    print(f"[{time.time()-T0:6.1f}]", *a, flush=True)


class Player:
    def __init__(self, k: K250, hardcap: float):
        self.k = k
        # ONE CEILING PER CHANNEL, ONE PLACE. `ceilings[ch]` (percent, 0-based ch) is
        # the most power this session may ever write to that channel. It is enforced
        # once, at the final PW write, under the write lock, AFTER level scaling and
        # slew — nothing a pattern, a `level 100`, or a slew ramp does can get past
        # it. A channel with no entry has ceiling 0 (fail closed). `hardcap` is
        # channel 1's ceiling, kept as the name the patterns read to size themselves.
        self.hardcap = float(hardcap)
        self.ceilings: dict[int, float] = {0: self.hardcap}
        self.stop = False
        self.last = None
        self.ma_top = 100.0           # the box's own MA axis top. ONE axis: 0 slow, 100 fast.
        self.sweep_period = 8.0       # seconds per full speed sweep
        self.channels = [0]           # live channels (the driver sets these)
        self.deadline = None          # absolute time the run must end by
        self.max_rate = 0.0           # max POWER change, percent per second (0 = unlimited)
        self._ch_last = {}            # per-channel slew state
        self._pw_sent = {}            # per-channel (value, timestamp) of the last PW write
        self._ma_sent: dict[int, tuple[str, float]] = {}   # same, for MA
        # ONE LOCK for everything that touches the box. select+write is atomic, so a
        # value computed for one channel can never land on another, and a zero can
        # never interleave with a pattern tick.
        self._lock = asyncio.Lock()
        self._ch = None               # the channel the box currently has selected
        self._ch_at = 0.0             # when we last told it
        # ZERO HOLD: `k250_control.py zero` writes PW=0 and keeps the link.
        # Pattern ticks cannot re-energise a held channel. Cleared only by an
        # explicit `level` or `pattern` command — there is no resume.
        # NOT the same as `stop`: a stop ends the run.
        self.zero_hold: set[int] = set()
        # Live level control: `level N` moves the whole pattern SHAPE so its
        # designed peak lands on N — it does not flatten the wave, because the
        # wave is the scene and the level is only where it sits. Keyed by channel
        # so ch2 can never inherit ch1's numbers.
        self.level_ref: dict[int, float] = {}
        self.level_now: dict[int, float] = {}
        # LOCKED frequency: `speed N` overrides whatever the running pattern is
        # asking for. A sweep would otherwise quietly undo the decision on its
        # very next tick — the character of the whole run is the driver's call,
        # not something a wave gets to keep editing behind her back.
        self.ma_lock: float | None = None
        # NEXT WAVEFORM: `pattern <name>` swaps the driver's own local wave mid-run.
        # This is NOT the box's pattern slot (PA) — the box refuses those over
        # BLE and they are set by hand. These are ours, sent as PW, and they are
        # swappable without touching the link.
        self.pattern_next: str | None = None
        self.pattern_next_chans: list[int] | None = None   # None = every driven channel
        # Seconds before an unchanged power value is re-sent anyway as a safety
        # net. Keeps the box's LCD quiet without ever leaving it silently stale.
        # 0 = write power on every tick.
        self.pw_refresh = float(os.environ.get("K250_PW_REFRESH", "2.0"))
        # Same idea for the channel SELECT (AC): re-sent when the box might have
        # drifted off the channel we think it is on. See `select`.
        self.ac_refresh = float(os.environ.get("K250_AC_REFRESH", str(self.pw_refresh)))
        # Which patterns this driver is running (published for the HR exclusivity
        # check — see k250_control.driver-state).
        self.patterns_running: list[str] = []
        self.ac_settle = 0.04         # pause after an AC select, for the box to switch

    def ceiling(self, ch: int) -> float:
        """The most power this session may write to channel `ch` (0-based)."""
        return self.ceilings.get(ch, 0.0)

    def publish_state(self) -> None:
        control.write_driver_state(self.patterns_running, list(self.channels))

    def _limit(self, ch: int, p: float) -> float:
        return max(0.0, min(p, self.ceiling(ch)))

    def _slew_ch(self, ch: int, p: float) -> float:
        """Limit how fast POWER may move, in percent per second. Distinct from the
        ceiling: a gentle ceiling reached in one jump still hurts. Only power is
        rate-limited — MA jumps are the point of several patterns and stay instant."""
        rate = self.max_rate or 0.0
        if rate <= 0:
            return p
        now = time.time()
        prev = self._ch_last.get(ch)
        if prev is None:
            self._ch_last[ch] = (p, now)
            return p
        lp, lt = prev
        dt = max(now - lt, 1e-6)
        allowed = rate * dt
        if p > lp + allowed:
            p = lp + allowed
        elif p < lp - allowed:
            p = lp - allowed
        self._ch_last[ch] = (p, now)
        return p

    async def select(self, ch: int, force: bool = False):
        """Point the box at channel `ch` (AC).

        Skipped only while the box is KNOWN to be there: same channel, told within
        `ac_refresh` seconds, and not `force`d. AC is never read back, so a box that
        drifted (a dropped frame, its own UI) would otherwise stay on the wrong
        channel for the rest of the run and every PW would land on it. The cost of
        re-asserting is one tiny frame per `ac_refresh` per channel. Zero writes
        always force it — a zero must not trust a cache."""
        now = time.time()
        if not force and self._ch == ch and (now - self._ch_at) < self.ac_refresh:
            return
        self._ch, self._ch_at = ch, now
        await self.k.send({"AC": str(ch)})
        await asyncio.sleep(self.ac_settle)

    def _final(self, ch: int, p: float) -> int:
        """The integer that actually goes on the wire. The LAST ceiling check, and
        it floors the ceiling: 12.6% must never round UP to a PW of 13."""
        top = int(math.floor(self.ceiling(ch)))
        return max(0, min(int(round(p)), top))

    async def _write_pw(self, ch: int, p: float, zero: bool = False):
        """The ONE place power leaves this process. Caller holds the lock.

        Skips the write when the box already holds this value on this channel: the
        box PERSISTS PW, and redundant frames only make its LCD churn. A keepalive
        (`pw_refresh`, default 2 s) still re-sends an unchanged value, so if
        anything silently zeroes the power the pattern self-heals instead of
        running silent. `K250_PW_REFRESH=0` writes every tick. Zero never skips."""
        v = str(self._final(ch, p))
        now = time.time()
        last = self._pw_sent.get(ch)
        if (not zero and last is not None and last[0] == v
                and (now - last[1]) < self.pw_refresh):
            return
        await self.select(ch, force=zero)
        self._pw_sent[ch] = (v, time.time())
        await self.k.send({"PW": v})

    async def w_ch(self, ch: int, p: float):
        """Write power to ONE channel. Everything is decided UNDER THE LOCK, in
        this order: zero-hold -> level scale -> ceiling -> slew -> write. A pattern
        tick therefore cannot interleave with a zero, and the ceiling is applied
        to the final number, after every transformation that could raise it."""
        async with self._lock:
            if ch in self.zero_hold:
                p = 0.0
            else:
                p = self._limit(ch, self._scaled(p, ch))
                p = self._slew_ch(ch, p)
            # A STOPPED run must never raise power again: a write in flight can
            # otherwise land AFTER the stop's zero. Zero writes still go through.
            if self.stop and p > 0:
                return
            await self._write_pw(ch, p)

    async def w(self, p: float):
        """Write power on channel 1 (the single-channel entry point)."""
        await self.w_ch(0, p)

    async def hold(self, secs: float, p: float, tick: float = 0.1):
        end = time.time() + secs
        while time.time() < end:
            if self.stop or self.expired():
                return
            await self.w(p)
            await asyncio.sleep(tick)

    def _scaled(self, p: float, ch: int = 0) -> float:
        """Apply the live level control to a pattern's output.

        A run is designed for a peak (`--peak`), and `level N` moves the whole
        shape so that peak lands on N. Shape is preserved deliberately: flattening
        a wave to hit a number throws away the scene to hit a figure. No level has
        been set (`level_now` missing) means the pattern runs as authored.

        This is a SHAPE, not a cap: whatever it produces is still clamped to the
        channel's ceiling afterwards. The ceiling is not negotiable from here.
        """
        ref = self.level_ref.get(ch)
        now = self.level_now.get(ch)
        if not ref or ref <= 0 or now is None:
            return p
        if now <= 0:
            return 0.0
        return p * (now / ref)

    async def force_zero(self, chans: list[int] | None = None) -> list[int]:
        """Write PW=0 on the targeted channels, now, without dropping the link.

        Default is every live channel: a zero that leaves another plugged
        channel energised is not a zero. Pass `chans` (0-based) to target one.

        The hold and the slew reset are set BEFORE any await — so a pattern tick
        that gets the lock first sees the hold and writes 0 — and the zero itself
        goes out under the write lock, with the channel select re-asserted. A write
        already in flight finishes first; the zero is always the LAST word.
        The hold is lifted by `level` or `pattern`, not by resume.

        Returns the 1-based channels zeroed.
        """
        targets = list(chans) if chans is not None else (list(self.channels) or [0])
        now = time.time()
        self.zero_hold.update(targets)
        for ch in targets:
            self._ch_last[ch] = (0.0, now)
        async with self._lock:
            for ch in targets:
                await self._write_pw(ch, 0.0, zero=True)
                await asyncio.sleep(0.05)
                self._ch_last[ch] = (0.0, time.time())
        return [c + 1 for c in targets]

    async def watch_control(self) -> None:
        """Act on the control queue for as long as this run lasts.

        The box has ONE BLE link and this driver owns it, so a mid-scene change
        cannot arrive as a second client. It arrives as a message in the control
        queue instead — see k250_control.py. The queue is append-only (one file per
        seq), so two messages sent inside one poll are BOTH delivered, in order:
        a `zero` can no longer be overwritten by a `level` that follows it. A `kill`
        in the batch goes first and the rest of the batch is dropped.

        Every command is acked, tied to the seq that asked for it, so the caller
        can tell "the driver did it" from "nobody was listening" — which are very
        different, and only one of them means the box is at zero.
        """
        # A message written BEFORE this run began is not an instruction to THIS
        # run. The queue persists on disk, so without this guard the next driver
        # to start reads what was said to its predecessor and obeys it.
        since = time.time()
        last_seq = control.latest_seq()
        while not self.stop:
            batch = control.pending(last_seq)
            if batch:
                last_seq = batch[-1][0]
                live = [m for _, m in batch if float(m.get("ts", 0) or 0) >= since]
                kills = [m for m in live if m.get("cmd") == "kill"]
                if kills:
                    for m in live:
                        if m is not kills[0]:
                            control.ack(m, "superseded-by-kill")
                    live = kills[:1]
                for msg in live:
                    cmd = msg.get("cmd")
                    try:
                        await self._apply_control(msg, cmd)
                    except Exception as e:
                        # One failing command must NEVER deafen this channel for
                        # the rest of the run: a mid-scene zero/kill still has to
                        # land, and silence must never read as success.
                        control.ack(msg, "error",
                                    {"where": cmd, "error": e.__class__.__name__})
                        log(f"CONTROL ERROR on {cmd!r}: {e.__class__.__name__} — channel still live")
                control.prune(last_seq)
            await asyncio.sleep(0.15)

    async def _apply_control(self, msg: dict, cmd) -> None:
        """Apply ONE control message. Split out of `watch_control` so a failure in
        a handler is caught and acked there instead of killing the loop."""
        if cmd == "zero":
            targets = None
            if msg.get("channel") is not None:
                targets = [int(msg["channel"])]
                if targets[0] not in self.ceilings:
                    control.ack(msg, "zero-refused",
                                {"channel": targets[0] + 1, "why": "channel not driven here"})
                    log(f"ZERO REFUSED: ch{targets[0] + 1} is not driven by this run")
                    return
            chans = await self.force_zero(targets)
            control.ack(msg, "zeroed", {"channels": chans})
            log(f"ZERO — PW=0 on channels {chans}, link held")
        elif cmd == "resume":
            # Removed: a zero is lifted by `level` or `pattern`, not resume.
            control.ack(msg, "resume-gone")
            log("RESUME is gone — lift a zero with level N or pattern NAME")
        elif cmd == "level" and msg.get("level") is not None:
            ch = int(msg.get("channel", 0) or 0)
            if ch not in self.ceilings:
                control.ack(msg, "level-refused",
                            {"channel": ch + 1, "why": "channel not driven here"})
                log(f"LEVEL REFUSED: ch{ch + 1} is not driven by this run")
            elif self.stop:
                # KILL / STOP IS FINAL. Nothing raises power on a run that is ending.
                control.ack(msg, "level-refused", {"channel": ch + 1, "why": "stopping"})
                log("LEVEL REFUSED: the run is stopping")
            else:
                # Any level lifts a zero — a person's or an HR game's (source "hr").
                self.zero_hold.discard(ch)
                self.level_now[ch] = max(0.0, float(msg["level"]))
                self._pw_sent = {}      # force the new level out at once
                control.ack(msg, "level",
                            {"level": self.level_now[ch], "channel": ch + 1})
                log(f"LEVEL -> {self.level_now[ch]:g}% on ch{ch + 1}")
        elif cmd == "speed" and msg.get("ma") is not None:
            v = float(msg["ma"])
            self.ma_lock = None if v < 0 else v
            self._ma_sent.clear()               # force the write out, every channel
            if self.ma_lock is not None:
                await self.ma(self.ma_lock)
            control.ack(msg, "speed", {"speed": self.ma_lock})
            log("SPEED -> " + ("pattern (auto)" if v < 0 else f"{v:g} locked"))
        elif cmd == "pattern" and msg.get("name"):
            name = str(msg["name"])
            held = control.hr_lock_holder()
            targets = list(self.channels)
            if msg.get("channel") is not None:
                targets = [int(msg["channel"])]
            if any(c not in self.channels for c in targets):
                control.ack(msg, "pattern-refused",
                            {"pattern": name, "why": "channel not driven here"})
                log(f"PATTERN REFUSED: ch{targets[0] + 1} is not driven by this run")
            elif name not in PATTERN_NAMES:
                # Say so rather than pretending to have switched him.
                control.ack(msg, "pattern-refused", {"pattern": name})
                log(f"PATTERN REFUSED: '{name}' is not one of {PATTERN_NAMES}")
            elif held and name not in control.HR_CARRIERS:
                control.ack(msg, "pattern-refused",
                            {"pattern": name, "why": "hr-game",
                             "who": held.get("who")})
                log(f"PATTERN REFUSED: a heart-rate game ({held.get('who')}) is running "
                    f"and owns the power. Stop it first, or use pattern "
                    f"{' / '.join(control.HR_CARRIERS)}.")
            else:
                # Every driven channel by default (ch2 too, in a dual run), or the one
                # named. A swap lifts the zero hold on the channels it changes.
                self.zero_hold.difference_update(targets)
                self.pattern_next = name
                self.pattern_next_chans = targets
                control.ack(msg, "pattern", {"pattern": name,
                                             "channels": [c + 1 for c in targets]})
                log(f"PATTERN -> {name} on ch{', ch'.join(str(c + 1) for c in targets)}")
        elif cmd == "kill" and not self.stop:
            self.stop = True
            control.ack(msg, "stopping")
            log("!! KILL — zeroing and ending the session")

    async def sleep(self, secs: float):
        end = time.time() + secs
        while time.time() < end and not self.stop and not self.expired():
            await asyncio.sleep(0.05)

    def expired(self) -> bool:
        """True once the run's overall deadline has passed. Patterns that loop a
        whole composition must check this or they overshoot the requested time."""
        return self.deadline is not None and time.time() > self.deadline

    async def ma_ch(self, ch: int, value: float):
        """Set the CHARACTER axis on ONE channel (the box calls it Multi Adjust;
        the app calls it 'speed'). Same atomicity and keepalive as PW.

        ONE AXIS, and it is the box's own: 0 is the SLOWEST end, 100 is the FASTEST.
        The number goes out as-is -- no scaling, no apex of our own, and no inverted
        twin of this axis anywhere in this file. Over-range is simply the top of the
        axis. The box holds MA and PW independently -- writing MA does not clear PW.
        Only a PATTERN CHANGE (PA) zeroes them."""
        if self.ma_lock is not None:          # `speed N` wins over the pattern
            value = self.ma_lock
        v = str(int(max(0.0, min(value, self.ma_top))))
        async with self._lock:
            now = time.time()
            last = self._ma_sent.get(ch)
            if last is not None and last[0] == v and (now - last[1]) < self.pw_refresh:
                return
            await self.select(ch)
            self._ma_sent[ch] = (v, time.time())
            await self.k.send({"MA": v})

    async def ma(self, value: float):
        """Apply the character (MA) to EVERY driven channel."""
        for ch in (self.channels or [0]):
            await self.ma_ch(ch, value)


# ---------------------------------------------------------- research patterns
# Translated from the open-source Howl wave vocabulary
# (Penetration, BJ/engulf, Milker, Lick, and the "Jelly"/"Fangs" wave shapes).
# On the K250 the second axis (MA) is what carries the character: sliding along
# it IS the gesture. Power is the shape; MA is what the shape is made of.
# MA below is the BOX'S OWN AXIS: 0 = slowest/heaviest, 100 = fastest/buzziest, and the
# number is sent as written. There is no second axis and no conversion. A docstring that
# says "MA climbs" means it moves toward the SLOW end (higher = slower), so read every
# direction word against that. Settled on the box 2026-12-01; detail in protocol.md.

# --- the box's output axes ----------------------------------------
# One firmware means one set of numbers, so they are constants and not a table read
# through a firmware key. Getting either wrong fails SILENTLY -- the box clamps and
# the axis simply looks dead:
#
#   MA  the box's own axis, 0..100, measured by echo (MA 150 and MA 2500 both come back
#       100) and settled by feel 2026-12-01: 0 SLOW, 100 FAST. This IS the axis the engine
#       speaks -- patterns author 0..100 in the box's own direction, so nothing is scaled
#       and nothing is inverted anywhere.
#   PW  the box takes the PERCENT itself -- verified on the box's own LCD: writing 30
#       shows 30 %.
#   PA  the box refuses every pattern write over BLE; it is set by hand on the box.


def _major(fv) -> str:
    """The leading major version out of a firmware string like '2.00.08b--v2.00.08b'."""
    digits = ""
    for ch in str(fv or ""):
        if ch.isdigit():
            digits += ch
        elif digits:
            break
    return digits[:1] if digits else ""








async def _ma_glide(pl: Player, a: float, b: float, secs: float, tick: float = 0.05):
    """Smoothly move MA from a to b over `secs` seconds. The box holds MA, so
    this is a gentle interpolation -- the frequency axis glides instead of
    stepping, which is the source waveform signature (power and frequency move in
    counterpoint, not as discrete jumps)."""
    t0 = time.time()
    while time.time() - t0 < secs and not pl.stop and not pl.expired():
        u = (time.time() - t0) / secs
        u = u * u * (3 - 2 * u)          # smoothstep: ease in and out
        await pl.ma(a + (b - a) * u)
        await asyncio.sleep(tick)


async def p_thrust(pl: Player, base: float, peak: float, secs: float):
    """Fuck: the slow deep penetration stroke. Power ramps in like the thrust,
    holds deep, eases back out. MA glides in counterpoint -- buzzy at entry,
    sliding to slow and heavy at full depth, back to buzzy on the withdraw. The
    character changes with the depth, not just the power."""
    deep = min(pl.hardcap, peak)
    t0 = time.time()
    while time.time() - t0 < secs and not pl.stop:
        if pl.expired():
            return
        await _ma_glide(pl, 100, 0, 0.6)           # entry: buzzy -> slow heavy as it goes in
        await pl.hold(0.3, base * 0.5, tick=0.05)
        await pl.hold(0.3, deep * 0.75, tick=0.05)
        await pl.hold(0.9, deep, tick=0.05)          # deep, slow, heavy
        await _ma_glide(pl, 0, 100, 0.6)           # withdraw: slow heavy -> buzzy
        await pl.hold(0.3, deep * 0.7, tick=0.05)
        await pl.hold(0.4, base * 0.35, tick=0.05)




async def p_engulf(pl: Player, base: float, peak: float, secs: float):
    """Suck: the mouth works you. Short buzzy licks at the buzz end, then it takes
    you deep -- MA glides to slow and heavy as the power climbs -- holds, releases
    back to buzzy, and starts again."""
    deep = min(pl.hardcap, peak)
    t0 = time.time()
    while time.time() - t0 < secs and not pl.stop:
        if pl.expired():
            return
        await pl.ma(100)
        for _ in range(3):
            await pl.hold(random.uniform(0.15, 0.25), peak * 0.9, tick=0.05)
            await pl.hold(random.uniform(0.12, 0.22), base * 0.4, tick=0.05)
        await _ma_glide(pl, 100, 0, 0.8)           # engulf: buzzy -> slow heavy
        await pl.hold(0.5, peak * 0.95, tick=0.05)
        await pl.hold(1.0, deep, tick=0.05)          # deep, slow, held
        await _ma_glide(pl, 0, 100, 0.6)           # release: slow heavy -> buzzy
        await pl.hold(0.6, base * 0.5, tick=0.05)




async def p_sound(pl: Player, base: float, peak: float, secs: float):
    """Sounding rod: slow, deliberate, deep. MA sits at the buzzy end the whole
    time (52) while power creeps up over many seconds into a long hold at depth,
    then withdraws just as slowly. The patience is the sensation."""
    await pl.ma(52)
    deep = min(pl.hardcap, peak)
    t0 = time.time()
    while time.time() - t0 < secs and not pl.stop:
        if pl.expired():
            return
        for frac in (0.25, 0.5, 0.75, 1.0):
            await pl.hold(1.4, base + (deep - base) * frac, tick=0.1)
        await pl.hold(2.5, deep, tick=0.1)
        for frac in (0.75, 0.5, 0.25):
            await pl.hold(1.4, base + (deep - base) * frac, tick=0.1)
        await pl.hold(0.8, base * 0.3, tick=0.1)




async def p_milker(pl: Player, base: float, peak: float, secs: float):
    """Milker: a slow deep pull, then a fast buzz. MA glides to slow and heavy
    for the womp, then drops to 0 for the buzz -- the womp-then-buzz milking
    rhythm, the two axes in full contrast."""
    deep = min(pl.hardcap, peak)
    t0 = time.time()
    while time.time() - t0 < secs and not pl.stop:
        if pl.expired():
            return
        await _ma_glide(pl, 100, 0, 1.2)           # womp: buzzy -> slow heavy
        await pl.hold(1.8, deep, tick=0.05)
        await pl.hold(0.8, deep * 0.5, tick=0.05)
        await _ma_glide(pl, 0, 100, 0.4)           # buzz: slow heavy -> buzzy
        await pl.hold(0.9, peak * 0.85, tick=0.05)
        await pl.hold(0.4, base * 0.4, tick=0.05)




async def p_flick(pl: Player, base: float, peak: float, secs: float):
    """Lick: quick tongue-flicks. Short buzzy taps with tiny gaps, then one long
    slow sweep where MA slides to the slow end and back -- the tongue pressing
    harder, then easing."""
    t0 = time.time()
    while time.time() - t0 < secs and not pl.stop:
        if pl.expired():
            return
        await pl.ma(100)
        for _ in range(random.randint(2, 4)):
            await pl.hold(random.uniform(0.12, 0.2), peak * 0.85, tick=0.04)
            await pl.hold(random.uniform(0.1, 0.2), base * 0.35, tick=0.04)
        await _ma_glide(pl, 100, 40, 0.5)          # sweep in
        await pl.hold(random.uniform(0.7, 1.1), base + (peak - base) * 0.7, tick=0.05)
        await _ma_glide(pl, 40, 100, 0.4)          # sweep out
        await pl.hold(0.4, base * 0.4, tick=0.05)




async def p_jelly(pl: Player, base: float, peak: float, secs: float):
    """Jelly: a wobbling pulse. Power oscillates fast between a low and a high
    on a soft sine while MA wobbles in counterpoint -- when power is high MA goes
    to the buzz, when power is low MA slides to the slow end. Reads as a shake,
    soft moving inside."""
    lo, hi = base, peak * 0.9
    t0 = time.time()
    while time.time() - t0 < secs and not pl.stop:
        if pl.expired():
            return
        ph = (time.time() - t0) / 1.6 * 2 * math.pi
        await pl.w(lo + (hi - lo) * (0.5 - 0.5 * math.cos(ph)))
        # counterpoint: power high -> the buzz end, power low -> the slow end
        await pl.ma((1 - min(1.0, 1.2 + 1.2 * math.cos(ph))) * 100)
        await asyncio.sleep(0.06)




async def p_fangs(pl: Player, base: float, peak: float, secs: float):
    """Fangs: two quick bites per cycle -- a sharp pair of peaks with a small
    valley between, then a long low rest. MA stays at the buzz end so each bite
    stays sharp and sudden."""
    await pl.ma(100)
    t0 = time.time()
    while time.time() - t0 < secs and not pl.stop:
        if pl.expired():
            return
        await pl.hold(0.18, peak * 0.95, tick=0.04)
        await pl.hold(0.3, base * 0.5, tick=0.05)
        await pl.hold(0.18, min(pl.hardcap, peak), tick=0.04)
        await pl.hold(random.uniform(1.4, 2.4), base * 0.3, tick=0.08)




# ---------------------------------------------------------- DG-LAB translations
# The 16 official DG-LAB Coyote patterns, translated to the K250's two axes.
# Coyote intensity -> PW (power %); Coyote waveform freq -> MA, INVERTED
# (Coyote low Hz = thumpy = K250 high MA; Coyote high Hz = buzzy = K250 low MA).
# Power is the contract (base/peak); MA is the free axis.

async def p_heartbeat(pl: Player, base: float, peak: float, secs: float):
    """Heartbeat: lub-dub -- two quick surges then a pause, the classic. MA parked
    at the slow end so each beat is counted, not felt as buzz."""
    await pl.ma(0)
    hi = min(pl.hardcap, peak)
    t0 = time.time()
    while time.time() - t0 < secs and not pl.stop:
        if pl.expired():
            return
        await pl.hold(0.18, hi, tick=0.03)          # lub
        await pl.hold(0.14, base * 0.4, tick=0.03)
        await pl.hold(0.26, hi * 0.9, tick=0.03)    # dub
        await pl.hold(random.uniform(1.0, 1.4), base * 0.25, tick=0.08)  # rest


async def p_knead(pl: Player, base: float, peak: float, secs: float):
    """Knead: fast, even 0<->high alternation, like hands kneading. Regular and
    relentless -- no gaps to brace for."""
    await pl.ma(40)
    hi = min(pl.hardcap, peak)
    t0 = time.time()
    while time.time() - t0 < secs and not pl.stop:
        if pl.expired():
            return
        await pl.hold(0.2, hi, tick=0.03)
        await pl.hold(0.2, base * 0.5, tick=0.03)


async def p_crescendo(pl: Player, base: float, peak: float, secs: float):
    """Crescendo: discrete escalating pulses -- each one higher than the last,
    with a short drop between. Builds by steps, not a smooth ramp."""
    await pl.ma(20)
    hi = min(pl.hardcap, peak)
    t0 = time.time()
    while time.time() - t0 < secs and not pl.stop:
        if pl.expired():
            return
        for frac in (0.28, 0.52, 0.73, 0.87, 1.0):
            await pl.hold(0.5, base + (hi - base) * frac, tick=0.05)
            await pl.hold(0.3, base * 0.5, tick=0.05)
        await pl.hold(1.0, base * 0.3, tick=0.08)


async def p_compress(pl: Player, base: float, peak: float, secs: float):
    """Compress: power steady and high while MA walks DOWN -- the character sinks
    from buzzy to heavy thump under constant power. The squeeze."""
    hi = min(pl.hardcap, peak)
    t0 = time.time()
    while time.time() - t0 < secs and not pl.stop:
        if pl.expired():
            return
        await _ma_glide(pl, 20, 0, 4.0)            # sink to thump
        await pl.hold(3.0, hi, tick=0.08)
        await _ma_glide(pl, 0, 20, 2.0)            # back up


async def p_friction(pl: Player, base: float, peak: float, secs: float):
    """Friction: rapid granular pulses while MA climbs toward the slow end -- a
    rasping, dragging feel, like something rough moving over you."""
    hi = min(pl.hardcap, peak)
    t0 = time.time()
    while time.time() - t0 < secs and not pl.stop:
        if pl.expired():
            return
        for i in range(8):
            await pl.ma(max(68 - 36 * i, 0))
            await pl.hold(random.uniform(0.12, 0.3), hi, tick=0.03)
            await pl.hold(random.uniform(0.1, 0.25), base * 0.4, tick=0.03)


async def p_bounce(pl: Player, base: float, peak: float, secs: float):
    """Bounce: power bounces low->mid->high->low while MA slides from the buzz to
    the slow end, so each bounce lands at a different character."""
    hi = min(pl.hardcap, peak)
    t0 = time.time()
    while time.time() - t0 < secs and not pl.stop:
        if pl.expired():
            return
        for frac in (0.0, 0.33, 0.66, 1.0, 0.0):
            await pl.hold(0.6, base + (hi - base) * frac, tick=0.05)
        await _ma_glide(pl, 100, 0, 2.4)


async def p_ripple(pl: Player, base: float, peak: float, secs: float):
    """Ripple: power ripples 0->50->100->73 repeating while MA glides up under
    it -- wave on wave, the surface moving over something deeper."""
    hi = min(pl.hardcap, peak)
    t0 = time.time()
    while time.time() - t0 < secs and not pl.stop:
        if pl.expired():
            return
        for frac in (0.0, 0.5, 1.0, 0.73):
            await pl.hold(0.45, base + (hi - base) * frac, tick=0.04)
        await _ma_glide(pl, 100, 0, 1.8)


async def p_rain(pl: Player, base: float, peak: float, secs: float):
    """Rain: a burst of quick rise-fall taps, then a long steady hold -- the
    shower breaks and then just pours."""
    hi = min(pl.hardcap, peak)
    t0 = time.time()
    while time.time() - t0 < secs and not pl.stop:
        if pl.expired():
            return
        await pl.ma(52)
        for _ in range(random.randint(8, 12)):
            await pl.hold(0.2, base + (hi - base) * random.uniform(0.4, 1.0), tick=0.03)
            await pl.hold(0.2, base * 0.4, tick=0.03)
        await pl.ma(0)
        await pl.hold(random.uniform(3.0, 4.5), hi, tick=0.1)


async def p_tease(pl: Player, base: float, peak: float, secs: float):
    """Tease: a throttled build that never lands -- the level creeps up, pulls
    back, then stutters at high character, then drops to nothing."""
    hi = min(pl.hardcap, peak)
    t0 = time.time()
    while time.time() - t0 < secs and not pl.stop:
        if pl.expired():
            return
        for frac in (0.2, 0.4, 0.6, 0.8, 1.0):
            await pl.ma(60 * frac)
            await pl.hold(0.7, base + (hi - base) * frac, tick=0.05)
        await pl.ma(100)
        for _ in range(8):
            await pl.hold(0.2, hi, tick=0.03)
            await pl.hold(0.2, base * 0.3, tick=0.03)
        await pl.hold(0.8, 0, tick=0.05)


# ------------------------------------------------ imported stim translations
# The 12 imported stims, rebuilt for the K250's two axes.
# Source intensity -> PW (power %); the stim's character (pulse/stutter/wave/
# continuous) -> MA + PW timing. Power is the contract (base/peak); MA is free.

async def p_tickles(pl: Player, base: float, peak: float, secs: float):
    """Tickles: very low continuous stim, the 'is it even on?' frustration base.
    Barely-there power, steady buzzy MA."""
    await pl.ma(68)
    t0 = time.time()
    while time.time() - t0 < secs and not pl.stop:
        if pl.expired():
            return
        await pl.hold(2.0, base * 0.4, tick=0.1)


async def p_light_pulse(pl: Player, base: float, peak: float, secs: float):
    """Light pulses: low intensity pulsing, gentle frustration. Slow even on/off."""
    await pl.ma(40)
    t0 = time.time()
    while time.time() - t0 < secs and not pl.stop:
        if pl.expired():
            return
        await pl.hold(0.5, base * 0.6, tick=0.05)
        await pl.hold(0.5, base * 0.2, tick=0.05)


async def p_light_stutter(pl: Player, base: float, peak: float, secs: float):
    """Light stutter: low intensity stuttering, uneven gaps -- can't lock on."""
    await pl.ma(60)
    t0 = time.time()
    while time.time() - t0 < secs and not pl.stop:
        if pl.expired():
            return
        await pl.hold(random.uniform(0.15, 0.3), base * 0.6, tick=0.04)
        await pl.hold(random.uniform(0.2, 0.6), base * 0.15, tick=0.04)


async def p_teasing_pulse(pl: Player, base: float, peak: float, secs: float):
    """Teasing pulses: medium pulsing, pleasant. A rhythm you can settle into."""
    await pl.ma(0)
    t0 = time.time()
    while time.time() - t0 < secs and not pl.stop:
        if pl.expired():
            return
        await pl.hold(0.6, base + (peak - base) * 0.6, tick=0.05)
        await pl.hold(0.4, base * 0.3, tick=0.05)


async def p_teasing_stutter(pl: Player, base: float, peak: float, secs: float):
    """Teasing stutter: medium stuttering, playful -- builds then pulls back."""
    await pl.ma(28)
    t0 = time.time()
    while time.time() - t0 < secs and not pl.stop:
        if pl.expired():
            return
        for _ in range(random.randint(2, 4)):
            await pl.hold(random.uniform(0.2, 0.4), base + (peak - base) * 0.6, tick=0.04)
            await pl.hold(random.uniform(0.15, 0.3), base * 0.3, tick=0.04)
        await pl.hold(random.uniform(0.8, 1.4), base * 0.4, tick=0.08)


async def p_teasing_continuous(pl: Player, base: float, peak: float, secs: float):
    """Teasing continuous: medium continuous, a steady pleasant hum."""
    await pl.ma(20)
    t0 = time.time()
    while time.time() - t0 < secs and not pl.stop:
        if pl.expired():
            return
        await pl.hold(2.0, base + (peak - base) * 0.5, tick=0.1)


async def p_edging_pulse(pl: Player, base: float, peak: float, secs: float):
    """Edging pulses: high pulsing, pushes toward the edge. Stronger, faster."""
    await pl.ma(0)
    t0 = time.time()
    while time.time() - t0 < secs and not pl.stop:
        if pl.expired():
            return
        await pl.hold(0.4, peak, tick=0.04)
        await pl.hold(0.3, base * 0.4, tick=0.04)


async def p_edging_wave(pl: Player, base: float, peak: float, secs: float):
    """Edging waves: high wave stim, the swell that keeps you right at the line.
    MA sits at the slow end for the whole run."""
    t0 = time.time()
    while time.time() - t0 < secs and not pl.stop:
        if pl.expired():
            return
        ph = (time.time() - t0) / 6.0 * 2 * math.pi
        await pl.ma(0)      # pinned at the slow end for the whole run
        await pl.w(base + (peak - base) * (0.5 - 0.5 * math.cos(ph)))
        await asyncio.sleep(0.08)


async def p_edging_continuous(pl: Player, base: float, peak: float, secs: float):
    """Edging continuous: high continuous, relentless -- no relief, just the line."""
    await pl.ma(0)
    t0 = time.time()
    while time.time() - t0 < secs and not pl.stop:
        if pl.expired():
            return
        await pl.hold(2.0, peak * 0.9, tick=0.1)


async def p_pain_stutter(pl: Player, base: float, peak: float, secs: float):
    """Pain stutter: stuttering pain -- sharp, uneven, no rhythm to brace for."""
    await pl.ma(100)
    t0 = time.time()
    while time.time() - t0 < secs and not pl.stop:
        if pl.expired():
            return
        await pl.hold(random.uniform(0.1, 0.25), peak, tick=0.03)
        await pl.hold(random.uniform(0.15, 0.5), base * 0.2, tick=0.03)


async def p_pain_slow_ramp(pl: Player, base: float, peak: float, secs: float):
    """Pain slow ramp: ramps slowly to painful intensity, then holds -- the
    build is the point, the arrival is the punishment."""
    await pl.ma(100)
    t0 = time.time()
    while time.time() - t0 < secs and not pl.stop:
        if pl.expired():
            return
        for frac in (0.2, 0.4, 0.6, 0.8, 1.0):
            await pl.hold(1.2, base + (peak - base) * frac, tick=0.08)
        await pl.hold(2.0, peak, tick=0.08)
        await pl.hold(1.0, base * 0.3, tick=0.08)


async def p_pain_shocks(pl: Player, base: float, peak: float, secs: float):
    """Pain shocks: single sharp shocks with long gaps -- each one a surprise."""
    await pl.ma(100)
    t0 = time.time()
    while time.time() - t0 < secs and not pl.stop:
        if pl.expired():
            return
        await pl.hold(0.15, peak, tick=0.03)
        await pl.hold(random.uniform(2.0, 4.0), base * 0.2, tick=0.1)


async def p_flat(pl: Player, base: float, peak: float, secs: float):
    """Flat hold: one level, MA pinned at 0, nothing to anticipate and no let-up.

    The pattern is the absence of a pattern. Everything else in this library moves
    something — power, character, or both — so the wearer always has a shape to ride
    or brace against. This gives them nothing: same level, buzziest character, for as
    long as the caller says, which is the point when the scene wants steadiness
    rather than drama."""
    await pl.ma(100)
    t0 = time.time()
    while time.time() - t0 < secs and not pl.stop:
        if pl.expired():
            return
        await pl.hold(1.0, peak, tick=0.1)


# ---------------------------------------------------------------- patterns
# Each returns when done; every one must leave the box at 0 (done by caller).

async def p_tide(pl: Player, base: float, peak: float, secs: float):
    """Slow swell: smooth up-and-down between base and peak."""
    period = 8.0
    t0 = time.time()
    while time.time() - t0 < secs and not pl.stop:
        ph = (time.time() - t0) / period * 2 * math.pi
        v = base + (peak - base) * (0.5 - 0.5 * math.cos(ph))
        await pl.w(v)
        await asyncio.sleep(0.1)


async def p_stutter(pl: Player, base: float, peak: float, secs: float):
    """Irregular bursts: short spikes, uneven gaps, no rhythm to lock onto."""
    t0 = time.time()
    while time.time() - t0 < secs and not pl.stop:
        on = random.uniform(0.12, 0.35)
        off = random.uniform(0.18, 0.9)
        await pl.hold(on, random.uniform(peak * 0.85, peak), tick=0.05)
        await pl.hold(off, random.uniform(0, base * 0.4), tick=0.05)


async def p_trap(pl: Player, base: float, peak: float, secs: float):
    """Frustration loop: hold, drop to near-nothing for an UNKNOWN time,
    then come back higher than where it left. Relief is never predictable."""
    t0 = time.time()
    lvl = base
    while time.time() - t0 < secs and not pl.stop:
        await pl.hold(random.uniform(5, 8), lvl)
        await pl.hold(random.uniform(2.5, 7.0), random.uniform(0, max(1.0, base * 0.25)),
                      tick=0.05)
        lvl = min(peak, lvl + random.uniform(1.5, 3.0))
        await pl.hold(random.uniform(0.8, 1.6), min(peak + 3, lvl + 4), tick=0.05)


async def p_climb(pl: Player, base: float, peak: float, secs: float):
    """Sawtooth: creep up in small steps, snap back to base. Repeat."""
    t0 = time.time()
    while time.time() - t0 < secs and not pl.stop:
        lvl = base
        while lvl < peak and not pl.stop:
            await pl.hold(1.6, lvl, tick=0.1)
            lvl += (peak - base) / 5.0
        await pl.hold(0.4, base, tick=0.05)


async def p_dice(pl: Player, base: float, peak: float, secs: float):
    """Random walk with surprise zeros — keeps you guessing where it sits."""
    t0 = time.time()
    lvl = base
    while time.time() - t0 < secs and not pl.stop:
        lvl = max(base * 0.5, min(peak, lvl + random.uniform(-4, 5)))
        if random.random() < 0.22:
            await pl.hold(random.uniform(0.2, 0.5), 0, tick=0.05)
        await pl.hold(random.uniform(0.6, 2.2), lvl, tick=0.1)


async def p_edge(pl: Player, base: float, peak: float, secs: float):
    """Hover just under a level, then push over it for a beat."""
    t0 = time.time()
    while time.time() - t0 < secs and not pl.stop:
        await pl.hold(random.uniform(4, 7), base)
        await pl.hold(random.uniform(0.6, 1.4), min(pl.hardcap, peak), tick=0.05)
        await pl.hold(random.uniform(3, 6), base * 0.85)


async def p_verge(pl: Player, base: float, peak: float, secs: float):
    """Edge, sharpened: hover buzzy under the line, then push OVER it in thump
    mode (MA to the slow end) so you can count the beats you can't have."""
    t0 = time.time()
    while time.time() - t0 < secs and not pl.stop:
        await pl.ma(100)
        await pl.hold(random.uniform(4, 7), base)
        await pl.ma(0)
        await pl.hold(random.uniform(0.9, 1.5), min(pl.hardcap, peak), tick=0.05)
        await pl.ma(100)
        await pl.hold(random.uniform(3, 6), base * 0.85)


async def p_groove(pl: Player, base: float, peak: float, secs: float):
    """Locked to the thump: MA held at the slow end, power pulsing once per
    beat so each thump lands heavier. Slow, deliberate, unavoidable."""
    await pl.ma(0)
    t0 = time.time()
    while time.time() - t0 < secs and not pl.stop:
        lvl = random.uniform(peak * 0.88, peak)
        await pl.hold(0.45, lvl, tick=0.05)          # on the beat
        await pl.hold(0.55, base, tick=0.05)          # off the beat


async def p_switchback(pl: Player, base: float, peak: float, secs: float):
    """Climb, but the snap-back is not relief — it's a thump. Steps up buzzy,
    then drops into slow heavy beats before starting over."""
    t0 = time.time()
    while time.time() - t0 < secs and not pl.stop:
        await pl.ma(100)
        lvl = base
        while lvl < peak and not pl.stop:
            await pl.hold(1.6, lvl, tick=0.1)
            lvl += (peak - base) / 5.0
        await pl.ma(0)
        for _ in range(3):
            await pl.hold(0.5, min(pl.hardcap, peak), tick=0.05)
            await pl.hold(0.5, base * 0.6, tick=0.05)
        await pl.ma(100)
        await pl.hold(0.5, base, tick=0.05)


async def p_map(pl: Player, base: float, peak: float, secs: float):
    """CALIBRATION: hold power flat at `base`, step MA from the FAST end to the SLOW
    end in 20 even steps. Report which steps feel good -- this is how the axis gets
    mapped by FEEL, the only way it can be."""
    steps = 20
    await pl.ma(100)
    await pl.hold(1.0, base, tick=0.1)
    for i in range(steps):
        if pl.stop:
            return
        v = round(100 - 100 * i / (steps - 1))
        await pl.ma(v)
        await pl.hold(secs / steps, base, tick=0.1)
        if i % 5 == 0:
            print(f"      MA={v} of {pl.ma_top:g}  (step {i + 1}/{steps})", flush=True)


async def p_lift(pl: Player, base: float, peak: float, secs: float):
    """verge, with MA compensation: thump segments get +8% power because the top of
    the axis delivers less average energy. Beat count varies 1-3 so it's never
    the same."""
    t0 = time.time()
    while time.time() - t0 < secs and not pl.stop:
        await pl.ma(100)
        await pl.hold(random.uniform(5, 9), base)
        await pl.ma(0)
        comp = min(pl.hardcap, peak + 8)
        for _ in range(random.randint(1, 3)):
            await pl.hold(random.uniform(0.55, 1.1), comp, tick=0.05)
            await pl.hold(random.uniform(0.5, 0.9), base * 0.5, tick=0.05)
        await pl.ma(100)
        await pl.hold(random.uniform(3, 6), base * 0.8)


async def p_dread(pl: Player, base: float, peak: float, secs: float):
    """Scarcity: long stretches near nothing, then a SINGLE heavy beat. The
    reward is rare enough that you start waiting for it."""
    t0 = time.time()
    while time.time() - t0 < secs and not pl.stop:
        await pl.ma(100)
        await pl.hold(random.uniform(9, 17), max(4, base * 0.35))
        await pl.ma(0)
        await pl.hold(random.uniform(1.0, 1.8), min(pl.hardcap, peak + 8), tick=0.05)
        await pl.ma(100)
        await pl.hold(random.uniform(2, 4), base * 0.6)


async def p_pulse(pl: Player, base: float, peak: float, secs: float):
    """Mid-to-heavy MA with irregular power pulses — busier than groove, less
    chaotic than stutter. The rhythm drifts instead of repeating."""
    t0 = time.time()
    while time.time() - t0 < secs and not pl.stop:
        await pl.ma(random.choice([40, 12, 0, 0]))
        await pl.hold(random.uniform(0.25, 0.6), random.uniform(peak * 0.8, peak),
                      tick=0.05)
        await pl.hold(random.uniform(0.3, 0.9), random.uniform(base * 0.7, base * 1.1),
                      tick=0.05)


async def p_drift(pl: Player, base: float, peak: float, secs: float):
    """Slow power swell (tide) while MA drifts from the buzzy end to the slow end of
    the axis and back — the character changes underneath you without the power ever
    jumping."""
    t0 = time.time()
    while time.time() - t0 < secs and not pl.stop:
        ph = (time.time() - t0) / 20.0 * 2 * math.pi
        m = (1.0 - min(1.0, 1.0 + 0.6 * math.sin(ph))) * 100
        await pl.ma(m)
        v = base + (peak - base) * (0.5 - 0.5 * math.cos(ph / 2.5))
        await pl.w(v)
        await asyncio.sleep(0.12)


async def p_metronome(pl: Player, base: float, peak: float, secs: float):
    """Slow heavy beat (MA at the slow end), power surging on it, and the
    surge creeps UP over the run because slow beats deliver less average energy."""
    await pl.ma(0)
    t0 = time.time()
    lvl = base
    period = 0.8
    while time.time() - t0 < secs and not pl.stop:
        lvl = min(pl.hardcap, lvl + 0.6)
        await pl.hold(period * 0.5, lvl, tick=0.05)
        await pl.hold(period * 0.5, base * 0.55, tick=0.05)


async def p_ration(pl: Player, base: float, peak: float, secs: float):
    """Discrete rations: a random 2-5 beats at peak in the mid-to-heavy band, then a
    long silence. You always know it's coming back — you never know when."""
    t0 = time.time()
    while time.time() - t0 < secs and not pl.stop:
        await pl.ma(random.choice([20, 0, 0]))
        for _ in range(random.randint(2, 5)):
            await pl.hold(random.uniform(0.4, 0.8), random.uniform(peak * 0.85, peak),
                          tick=0.05)
            await pl.hold(random.uniform(0.3, 0.7), base * 0.4, tick=0.05)
        await pl.ma(100)
        await pl.hold(random.uniform(5, 9), max(3, base * 0.25), tick=0.1)


async def p_creep(pl: Player, base: float, peak: float, secs: float):
    """Frequency staircase: POWER HELD FLAT, MA walks toward the slow end in small
    steps then drops back to the buzz. Only the character changes."""
    t0 = time.time()
    while time.time() - t0 < secs and not pl.stop:
        for i in range(12):
            if pl.stop:
                return
            await pl.ma(max(80 - i * 16, 0))
            await pl.hold(1.8, (base + peak) / 2, tick=0.12)
        await pl.ma(100)


async def p_cooldown(pl: Player, base: float, peak: float, secs: float):
    """Ration's best feature, made the whole point: a burst of beats in the
    mid band, then MA drops to 0 and power falls to a low BUZZ that just sits
    there and hums. The cooldown is the reward, not the absence of one."""
    t0 = time.time()
    while time.time() - t0 < secs and not pl.stop:
        await pl.ma(random.uniform(0, 52))
        for _ in range(random.randint(4, 6)):
            await pl.hold(random.uniform(0.35, 0.7), random.uniform(peak * 0.85, peak),
                          tick=0.05)
            await pl.hold(random.uniform(0.25, 0.55), base * 0.5, tick=0.05)
        await pl.ma(100)
        print(f"      COOLDOWN at {time.time()-t0:.0f}s", flush=True)
        await pl.hold(random.uniform(3.5, 5.5), base * 0.35, tick=0.1)
        await pl.hold(random.uniform(1.0, 2.0), 0, tick=0.1)


async def p_buzzline(pl: Player, base: float, peak: float, secs: float):
    """Held in the fast half of the axis: power climbs smoothly while MA wanders
    inside that band (0..64) every ~1.5 s. Busy, continuous, never silent."""
    t0 = time.time()
    t_next = 0.0
    while time.time() - t0 < secs and not pl.stop:
        el = time.time() - t0
        if el >= t_next:
            await pl.ma(random.uniform(0, 64))
            t_next = el + 1.5
        v = base + (peak - base) * (0.5 - 0.5 * math.cos(el / 7.0 * 2 * math.pi))
        await pl.w(v)
        await asyncio.sleep(0.12)


async def p_crawl(pl: Player, base: float, peak: float, secs: float):
    """The honest redo of creep: power HELD FLAT, MA ping-pongs 100 -> 0 -> 100 (fast
    end to slow end and back) in 10-steps, while power keeps getting re-sent after
    each change."""
    hold_p = (base + peak) / 2
    t0 = time.time()
    step = 0
    direction = 1
    while time.time() - t0 < secs and not pl.stop:
        await pl.ma(100 - step * 10)
        await pl.hold(2.0, hold_p, tick=0.1)
        step += direction
        if step >= 10:
            direction = -1
        if step <= 0:
            direction = 1


async def p_heavy(pl: Player, base: float, peak: float, secs: float):
    """Slow end done right: MA at the slow end, but power COMPENSATED hard
    (+18%) because the slow end delivers far less average energy than the buzzy end."""
    await pl.ma(0)
    comp = min(pl.hardcap, peak + 18)
    t0 = time.time()
    while time.time() - t0 < secs and not pl.stop:
        for _ in range(random.randint(3, 6)):
            await pl.hold(random.uniform(0.5, 0.9), comp, tick=0.05)
            await pl.hold(random.uniform(0.5, 0.8), base * 0.45, tick=0.05)
        await pl.hold(random.uniform(2.5, 4.5), base * 0.5, tick=0.1)


async def p_sweep_drop(pl: Player, base: float, peak: float, secs: float):
    """The hard edge the sine sweep only hints at: climb speed 0 -> ma_top over
    ~6 s, sit at the top, then DROP INSTANTLY back to 0 and hold there. The
    landing is a step, not a glide."""
    t0 = time.time()
    while time.time() - t0 < secs and not pl.stop:
        steps = 20
        for i in range(steps + 1):
            if pl.stop:
                return
            await pl.ma((1 - i / steps) * 100)
            await pl.w(base)
            await asyncio.sleep(0.3)
        await pl.hold(3.5, base, tick=0.1)          # sit at the top
        await pl.ma(100)                              # THE DROP
        print(f"      DROP to the buzz at {time.time()-t0:.0f}s", flush=True)
        await pl.hold(3.0, base * 0.85, tick=0.1)


async def p_sweep_hold_zero(pl: Player, base: float, peak: float, secs: float):
    """Sine sweep, but it DWELLS at both ends — long at 0 (buzzy, humming) and
    long at ma_top (slow), and refuses to linger in the middle."""
    period = pl.sweep_period * 1.6
    t0 = time.time()
    while time.time() - t0 < secs and not pl.stop:
        el = time.time() - t0
        ph = (el / period * 2 * math.pi) % (2 * math.pi)
        u = 0.5 - 0.5 * math.cos(ph)
        u = u ** 0.55 * (1 - u) ** 0.45 / 0.5      # push toward the extremes
        u = max(0.0, min(1.0, u))
        await pl.ma((1 - u) * 100)
        await pl.w(base)
        await asyncio.sleep(0.1)


async def p_speed_sweep(pl: Player, base: float, peak: float, secs: float):
    """SPEED SWEEP: power held flat, MA sine-sweeps 100 <-> 0 continuously (fast end
    to slow end). Same power the whole time — only the speed axis moves."""
    period = pl.sweep_period
    t0 = time.time()
    while time.time() - t0 < secs and not pl.stop:
        el = time.time() - t0
        u = 0.5 - 0.5 * math.cos(el / period * 2 * math.pi)
        await pl.ma((1 - u) * 100)
        await pl.w(base)
        await asyncio.sleep(0.1)


async def p_speed_step(pl: Player, base: float, peak: float, secs: float):
    """SPEED STAIRCASE: power flat, MA steps 0 -> ma_top in 5 plateaus, then
    resets. Discrete speeds instead of a glide."""
    t0 = time.time()
    while time.time() - t0 < secs and not pl.stop:
        for i in range(6):
            if pl.stop:
                return
            await pl.ma((1 - i / 5.0) * 100)
            await pl.hold(2.2, base, tick=0.1)


async def p_lie(pl: Player, base: float, peak: float, secs: float):
    """The lie: POWER FALLS from peak to base while MA ramps 0 -> ma_top. The
    number on the display drops and the feel climbs anyway."""
    t0 = time.time()
    while time.time() - t0 < secs and not pl.stop:
        el = time.time() - t0
        u = min(1.0, el / (secs * 0.85))
        await pl.ma((1 - u) * 100)
        await pl.w(peak - (peak - base) * u)
        await asyncio.sleep(0.1)


async def p_dual(pl: Player, base: float, peak: float, secs: float):
    """Staged: power climbs in 5 discrete steps while MA glides smoothly up to
    ma_top. They arrive together but by different routes."""
    t0 = time.time()
    stage = 0
    while time.time() - t0 < secs and not pl.stop:
        el = time.time() - t0
        u = min(1.0, el / (secs * 0.85))
        stage = min(5, int(u * 5))
        await pl.ma((1 - u) * 100)
        await pl.w(base + (peak - base) * (stage / 5.0))
        await asyncio.sleep(0.1)


async def p_ascend(pl: Player, base: float, peak: float, secs: float):
    """BOTH axes climbing together: MA slides 100 -> 0 (fast end to slow end) while
    power ramps base -> peak. Verdict source: crawl proved MA lifts the feel with
    power held flat; this adds the power rise on top of it."""
    t0 = time.time()
    rise = secs * 0.75
    while time.time() - t0 < secs and not pl.stop:
        el = time.time() - t0
        u = min(1.0, el / rise)
        u = u * u * (3 - 2 * u)                      # smoothstep
        await pl.ma((1 - u) * 100)
        await pl.w(base + (peak - base) * u)
        await asyncio.sleep(0.1)


async def p_swell(pl: Player, base: float, peak: float, secs: float):
    """ascend, but it comes back down: MA 100 -> 0 -> 100 (fast, slow, fast) and
    power base -> peak -> base. A full breath in and out."""
    t0 = time.time()
    up = secs * 0.45
    down = secs * 0.45
    while time.time() - t0 < secs and not pl.stop:
        el = time.time() - t0
        if el < up:
            u = el / up
        elif el < up + secs * 0.1:
            u = 1.0
        else:
            u = max(0.0, 1.0 - (el - up - secs * 0.1) / down)
        u = u * u * (3 - 2 * u)
        await pl.ma((1 - u) * 100)
        await pl.w(base + (peak - base) * u)
        await asyncio.sleep(0.1)


async def p_arc(pl: Player, base: float, peak: float, secs: float):
    """COMPOSED ARC (all four verified winners in one motion):
      1. two speed sweeps at your calibrated power (flat, ~13 s travel)
      2. MA slides from the buzz to the slow end, sits, then HARD DROP to the buzz
      3. cooldown: MA at the buzz end, humming at you
      4. back into the sweep, slightly hotter, and repeat
    """
    t0 = time.time()
    period = 13.0
    while time.time() - t0 < secs and not pl.stop:
        # --- 1. sweeps at base power
        for _ in range(2):
            s = time.time()
            while time.time() - s < period and not pl.stop:
                u = 0.5 - 0.5 * math.cos((time.time() - s) / period * 2 * math.pi)
                await pl.ma((1 - u) * 100)
                await pl.w(base)
                await asyncio.sleep(0.1)
        if pl.stop:
            return
        # --- 2. climb, sit at the top, hard drop
        for i in range(21):
            if pl.stop:
                return
            await pl.ma((1 - i / 20.0) * 100)
            await pl.w(base)
            await asyncio.sleep(0.3)
        await pl.hold(3.0, base, tick=0.1)
        await pl.ma(100)
        print(f"      DROP to the buzz at {time.time()-t0:.0f}s", flush=True)
        await pl.hold(2.5, base * 0.92, tick=0.1)
        # --- 3. cooldown hum
        print(f"      COOLDOWN at {time.time()-t0:.0f}s", flush=True)
        await pl.hold(5.0, base * 0.72, tick=0.1)
        # --- 4. back into the sweep, hotter
        s = time.time()
        while time.time() - s < period and not pl.stop:
            u = 0.5 - 0.5 * math.cos((time.time() - s) / period * 2 * math.pi)
            await pl.ma((1 - u) * 100)
            await pl.w(peak)
            await asyncio.sleep(0.1)


async def p_high_sweep(pl: Player, base: float, peak: float, secs: float):
    """HIGH SLOW SWEEP — both axes moving, both slowly, both out of phase.
    Power breathes 35 <-> 50 over 20 s while speed breathes 0 <-> ma_top over
    the same 20 s, offset a quarter turn so they never peak together."""
    T = 20.0
    t0 = time.time()
    while time.time() - t0 < secs and not pl.stop:
        el = time.time() - t0
        su = 0.5 - 0.5 * math.cos(el / T * 2 * math.pi)
        pu = 0.5 - 0.5 * math.cos(el / T * 2 * math.pi + math.pi / 2)
        await pl.ma((1 - su) * 100)
        await pl.w(base + (peak - base) * pu)
        await asyncio.sleep(0.1)


async def p_power_sweep(pl: Player, base: float, peak: float, secs: float):
    """POWER SWEEP — speed parked mid-dial so the power axis is isolated.
    Power glides base <-> peak slowly; nothing else moves."""
    await pl.ma(50)
    T = 20.0
    t0 = time.time()
    while time.time() - t0 < secs and not pl.stop:
        el = time.time() - t0
        u = 0.5 - 0.5 * math.cos(el / T * 2 * math.pi)
        await pl.w(base + (peak - base) * u)
        await asyncio.sleep(0.1)


async def p_pain_edge(pl: Player, base: float, peak: float, secs: float):
    """Lives in the pleasure band, then takes a scheduled excursion above it.
    Slow speed throughout; the power steps out of the window for a few seconds
    and comes back down. Above the window is the point."""
    t0 = time.time()
    await pl.ma(55)
    while time.time() - t0 < secs and not pl.stop:
        await pl.hold(random.uniform(6, 10), random.uniform(base, peak), tick=0.12)
        over = min(pl.hardcap, peak + random.uniform(6, 10))
        print(f"      ABOVE THE WINDOW: {over:.0f}% at {time.time()-t0:.0f}s", flush=True)
        await pl.hold(random.uniform(1.5, 3.0), over, tick=0.06)
        await pl.hold(random.uniform(2.0, 4.0), base * 0.9, tick=0.1)


async def p_power_sweep_rich(pl: Player, base: float, peak: float, secs: float):
    """POWER SWEEP, with a shape instead of a sine:
      - rise slowly to peak (7 s)
      - DWELL at the top (4 s) while speed drifts 8 -> 16, so the peak gets
        heavier the longer it sits there
      - fall faster than it rose (5 s)
      - rest just above base (2 s)
    Speed also wanders gently through the rise so it isn't a static axis."""
    t0 = time.time()
    while time.time() - t0 < secs and not pl.stop:
        cyc = time.time() - t0
        ph = cyc % 18.0
        if ph < 7.0:                                  # rise
            u = ph / 7.0
            u = u * u * (3 - 2 * u)
            v = base + (peak - base) * u
            await pl.ma((1 - (0.32 + 0.06 * math.sin(cyc / 3.0))) * 100)
        elif ph < 11.0:                               # dwell, speed climbs
            u = (ph - 7.0) / 4.0
            v = peak
            await pl.ma((1 - (0.32 + 0.32 * u)) * 100)
        elif ph < 16.0:                               # fall, faster
            u = 1.0 - (ph - 11.0) / 5.0
            v = base + (peak - base) * u
            await pl.ma((1 - 0.64 * (1 - (ph - 11.0) / 5.0 * 0.4)) * 100)
        else:                                         # rest
            v = base * 1.03
            await pl.ma(80)
        await pl.w(v)
        await asyncio.sleep(0.08)


async def p_signature(pl: Player, base: float, peak: float, secs: float):
    """SIGNATURE — every element that worked, assembled in the order it flowed.

    1. open: speed sweep, power FLAT at base (~38%), 0<->25 over 13 s, x2
    2. high breath: power base<->peak (~38-50%) with speed out of phase
    3. MA slides from the buzz to the slow end, sits, then HARD DROP to the buzz
    4. beats on the landing, still at the buzz
    5. cooldown: MA at the buzz end, humming
    6. one deliberate excursion ABOVE the pleasure window, then back
    7. return to the sweep
    """
    T = pl.sweep_period
    t0 = time.time()
    while time.time() - t0 < secs and not pl.stop and not pl.expired():
        # 1. open sweeps
        print(f"      [1] SWEEP x2 at {base}%  ({time.time()-t0:.0f}s)", flush=True)
        for _ in range(2):
            s = time.time()
            while time.time() - s < T and not pl.stop and not pl.expired():
                u = 0.5 - 0.5 * math.cos((time.time() - s) / T * 2 * math.pi)
                await pl.ma((1 - u) * 100)
                await pl.w(base)
                await asyncio.sleep(0.1)
        if pl.stop:
            return
        # 2. high breath, axes out of phase
        print(f"      [2] HIGH BREATH {base}-{peak}%  ({time.time()-t0:.0f}s)", flush=True)
        s = time.time()
        while time.time() - s < 20.0 and not pl.stop and not pl.expired():
            el = time.time() - s
            await pl.ma((1 - (0.5 - 0.5 * math.cos(el / 20.0 * 2 * math.pi))) * 100)
            await pl.w(base + (peak - base) *
                       (0.5 - 0.5 * math.cos(el / 20.0 * 2 * math.pi + math.pi / 2)))
            await asyncio.sleep(0.1)
        if pl.stop:
            return
        # 3. climb, sit, hard drop
        for i in range(21):
            if pl.stop:
                return
            await pl.ma((1 - i / 20.0) * 100)
            await pl.w(base)
            await asyncio.sleep(0.3)
        await pl.hold(3.0, base, tick=0.1)
        await pl.ma(100)
        print(f"      [3] HARD DROP to the buzz  ({time.time()-t0:.0f}s)", flush=True)
        # 4. beats on the landing
        for _ in range(2):
            await pl.hold(0.6, min(pl.hardcap, peak * 0.98), tick=0.05)
            await pl.hold(0.6, base * 0.55, tick=0.05)
        # 5. cooldown hum
        print(f"      [5] COOLDOWN hum  ({time.time()-t0:.0f}s)", flush=True)
        await pl.hold(5.0, base * 0.72, tick=0.1)
        # 6. excursion above the window
        over = min(pl.hardcap, 56.0)
        print(f"      [6] ABOVE THE WINDOW {over:.0f}%  ({time.time()-t0:.0f}s)", flush=True)
        await pl.hold(2.0, over, tick=0.06)
        await pl.hold(2.5, base * 0.95, tick=0.1)
        # 7. one sweep to close the loop
        s = time.time()
        while time.time() - s < T and not pl.stop and not pl.expired():
            u = 0.5 - 0.5 * math.cos((time.time() - s) / T * 2 * math.pi)
            await pl.ma((1 - u) * 100)
            await pl.w(base)
            await asyncio.sleep(0.1)


def _mirror_trace():
    """Load a heart trace: JSONL from garmin-hr ({"hr":N}), a JSON list, or
    comma-separated bpm. Returns smoothed beat intervals in seconds."""
    path = os.environ.get("K250_MIRROR_TRACE", "")
    hrs = []
    if path and os.path.isfile(path):
        with open(path) as fh:
            for line in fh:
                line = line.strip()
                if not line:
                    continue
                try:
                    s = json.loads(line)
                    if isinstance(s, dict) and s.get("hr"):
                        hrs.append(float(s["hr"]))
                    elif isinstance(s, (int, float)):
                        hrs.append(float(s))
                except Exception:
                    for tok in line.replace(",", " ").split():
                        try:
                            hrs.append(float(tok))
                        except Exception:
                            pass
    if not hrs:
        hrs = [float(x) for x in os.environ.get("K250_MIRROR_HR", "90").replace(",", " ").split()]
    tail = hrs[-40:] or [90.0]
    mean = sum(tail) / len(tail)
    peak = max(tail)
    # three shapes: his rate, his hardest rate, and a mean -- smoothed, bounded
    return [60.0 / max(40.0, min(190.0, r)) for r in (mean, peak, mean)]


async def p_mirror(pl: Player, base: float, peak: float, secs: float):
    """THE MIRROR: the box beats at his own heart rate, then drags him down,
    then overdrives him above it. Needs a trace (K250_MIRROR_TRACE jsonl or
    K250_MIRROR_HR bpm); falls back to 90 bpm so it always runs."""
    intervals = _mirror_trace()
    hi = min(pl.hardcap, peak)
    lo = base * 0.25
    await pl.ma(100)                         # fast carrier: the BEAT is the power
                                           # envelope, not the MA axis
    t0 = time.time()
    p1 = secs * 0.30                       # mirror
    p2 = secs * 0.75                       # drag
    print(f"      MIRROR: {60.0/intervals[0]:.0f} bpm -> drag -> surge  "
          f"(base={base} peak={peak} hi={hi} lo={lo} hardcap={pl.hardcap})", flush=True)

    def beat(iv):
        # lub-dub, then rest -- the shape of a heart, not a metronome
        return [(0.16, hi), (0.12, lo), (0.22, hi * 0.85), (max(0.10, iv - 0.50), lo)]

    while time.time() - t0 < secs and not pl.stop:
        el = time.time() - t0
        if el < p1:
            iv = intervals[0]
        elif el < p2:
            u = (el - p1) / max(1e-6, p2 - p1)
            iv = intervals[0] * (1.0 + 0.85 * u)   # one beat slower, and slower
        else:
            u = min(1.0, (el - p2) / max(1e-6, secs - p2))
            iv = intervals[1] * (0.85 - 0.28 * u)  # above his own hardest rate
        for hold_s, pw in beat(iv):
            if pl.stop or pl.expired():
                return
            _p = min(hi, pw) if pw > lo else lo
            if os.environ.get("K250_MIRROR_DEBUG"):
                print(f"      DBG beat {hold_s:.2f}s p={_p}", flush=True)
            await pl.hold(hold_s, _p, tick=0.04)




PATTERNS = {
    "tide": p_tide, "stutter": p_stutter, "trap": p_trap,
    "climb": p_climb, "dice": p_dice, "edge": p_edge,
    "verge": p_verge, "groove": p_groove, "switchback": p_switchback,
    "map": p_map, "lift": p_lift, "dread": p_dread, "pulse": p_pulse,
    "drift": p_drift, "metronome": p_metronome, "ration": p_ration,
    "creep": p_creep,
    "cooldown": p_cooldown, "buzzline": p_buzzline, "crawl": p_crawl,
    "heavy": p_heavy, "ascend": p_ascend, "swell": p_swell,
    "speed_sweep": p_speed_sweep, "speed_step": p_speed_step,
    "lie": p_lie, "dual": p_dual,
    "sweep_drop": p_sweep_drop, "sweep_hold_zero": p_sweep_hold_zero,
    "arc": p_arc,
    "high_sweep": p_high_sweep, "power_sweep": p_power_sweep,
    "pain_edge": p_pain_edge, "power_sweep_rich": p_power_sweep_rich,
    "signature": p_signature,
    "thrust": p_thrust, "engulf": p_engulf, "sound": p_sound,
    "milker": p_milker, "flick": p_flick, "jelly": p_jelly,
    "fangs": p_fangs,
    "heartbeat": p_heartbeat, "knead": p_knead, "crescendo": p_crescendo,
    "compress": p_compress, "friction": p_friction, "bounce": p_bounce,
    "ripple": p_ripple, "rain": p_rain, "tease": p_tease,
    "tickles": p_tickles, "light_pulse": p_light_pulse, "light_stutter": p_light_stutter,
    "teasing_pulse": p_teasing_pulse, "teasing_stutter": p_teasing_stutter,
    "teasing_continuous": p_teasing_continuous,
    "edging_pulse": p_edging_pulse, "edging_wave": p_edging_wave,
    "edging_continuous": p_edging_continuous,
    "pain_stutter": p_pain_stutter, "pain_slow_ramp": p_pain_slow_ramp,
    "pain_shocks": p_pain_shocks,
    "flat": p_flat, "mirror": p_mirror,
}


# Drift alarm: launcher/bridge pre-validate pattern names against
# k250_codec.PATTERN_NAMES without importing this module (bleak-free). If the
# tables ever diverge, fail HERE, loudly, at driver import — never mid-scene.
assert set(PATTERNS) == set(PATTERN_NAMES), (
    'PATTERNS drifted from k250_codec.PATTERN_NAMES — '
    f'only-in-play={sorted(set(PATTERNS) - set(PATTERN_NAMES))} '
    f'only-in-codec={sorted(set(PATTERN_NAMES) - set(PATTERNS))}')

