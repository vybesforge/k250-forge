# Changelog

## 4.2.1 — this repo is the skill; the web UI is not here

The `web/` tree left this repo in 3.0.3 (`git subtree split` into vfk250-web). README, NOTICE
and the GitHub About still described a "Hermes skill + companion web app". They now describe
this repo as the skill and its tests only. The companion UI lives in k250-forge (`web/`)
and in vfk250-web; it was not deleted from either. Firmware 2.x only, no pause/resume,
detached `k250` HR games, Linux/Windows/macOS for driving the box, HR strap Linux-only.

## 4.2.0 — leftover test tools gone; all three OSes drive the box

Version aligned across vfk250v2 and k250-forge.

- **Removed** `tools/ma_stream_diff.py` (a 3.0.0 MA-axis diagnostic, unused by the current
  suite or the skill). The 14-file stub suite is unchanged in count.
- **Cross-platform.** Driving the box works on Linux, Windows and macOS. `k250.cmd` is the
  Windows front door (`py scripts\k250 ...` also works). The venv is found automatically
  (`~/.vfk250/bin/python` or `~/.vfk250/Scripts/python.exe`). `hr_session` detaches and
  stops portably: Windows uses `CREATE_NEW_PROCESS_GROUP` / `CREATE_NO_WINDOW` (not POSIX
  `setsid`), and `os.kill(pid, 0)` is never used as a liveness probe there (it would be
  TerminateProcess). `ble_adapter.cycle` stays a no-op off Linux. The HR strap link
  (`k250 game`) still needs `bluetoothctl` and is Linux-only.

## 4.0.0 — firmware 2.x only, a queue, and an honest heart rate

A breaking release against 3.1.0: firmware v1 is refused, the `pause`/`resume` verbs stay gone,
and the warm hold is gone too. Teardown is always cold. Confirmed on the box (fw 2.00.09) and in
the stub suite.

- **Firmware 2.x only.** v1 is refused (it was the last firmware that accepted a `PA` write). The box's own pattern and Ramp Time are not on BLE: set Pattern = Stroke and Ramp Time = 0 by hand.
- **The warm hold is gone.** Every ending of an HR game (finish, stop, signal, failure, or the feed dying) zeroes the box, releases the strap, marks the HR file stopped and clears the lock/pid files.
- **HR-107: a stale heart rate is never current.** A foreground tool timeout killed the HR chain;
  `hr-live.json` kept the last beat and a model `cat`'d it as live. Now: `hr_session.py` starts the
  chain DETACHED (own session, log `~/.cache/k250/hr-run.log`) and returns one line at once, with
  `hr` / `status` / `stop` subcommands; every ending (finish, stop, signal, failure, feed death)
  tears down cold, marks the HR file `stopped` and clears `hr-game.lock` / `hr_link.pid`; startup
  clears stale ones; a game stops if its feed dies. `k250 hr` (`hr_feed.hr_now`) prints
  `HR 86 (live, 1s old)` or `NO LIVE HR (last 107, 4m old, feed stopped)`, never a stale number as
  current. The HR file carries a capped 60-beat ring (rebuilt per session). The warm hold and
  `--cold` are gone (teardown is always cold). `k250` is now an sh/python3 front door
  (`hr game stop link block` added); the other scripts also run under `bash` or `python3`.
  SKILL.md gives exact `$K/scripts/k250 ...` commands. New `tests/test_hr_stale.py`.
- **HR game and pattern are mutually exclusive.** Games need a carrier block (`flat`/`tide`). The
  driver publishes `driver-state.json`; a game takes `hr-game.lock`. `hr_modes` / `hr_drive`
  refuse a non-flat block, the driver refuses a non-flat `pattern` swap mid-game, `run_block`
  refuses a non-flat start under a game. One game at a time. Clear reason, exit 3.
- **Control channel is an append-only queue** (`control/NNNNNNNNN.json`, per-seq acks). A `zero`
  can no longer be lost behind the next message; `kill` runs first and supersedes its batch, and
  nothing lifts it. Any `level` (a person's or an HR game's) lifts a `zero`.
- **HR carriers are `flat` (default) and `tide`.** `pattern` now swaps every driven channel (ch2
  too) unless `--channel N` names one. HR still drives channel 1 only.
- **`hr_session.py` and `read_state.py` added** (from the live Hermes profile): the whole HR chain
  in one command, without its own adapter cycle (run_block does it), on the lean `hr-live.json`
  trace, `--carrier flat|tide`; a read-only box dump that refuses while a driver owns the link.
- **Docs:** the box powers itself off after ~10 min at PW 0 — park at 1 between scenes. Power rises
  lagging ~1 s is the box's own Ramp Time setting (not on BLE): set it to 0 by hand. The box's own
  pattern (set Stroke by hand) cannot be read or set over BLE on fw 2.x — probed, refused/ignored.
- **Lean pass:** SKILL.md and references cut by about a third; `hr-tuning.md` merged into
  `hr-play.md`; removed dead code (DFU/RLE helpers, `flush_repeats`, `pct`, `channel_window`,
  `PA_WRITABLE`, unused imports/locals) and stale `k250_show` references.
- **One ceiling per channel.** `channel_caps` / `cap_for` (a dead V2 leftover) are gone; `ceilings`
  is enforced once at the final PW write, under the lock, after scaling and slew, floored to an
  integer (12.6 -> 12). `Player` now owns `w_ch` / `ma_ch` / `force_zero` and the lock.
- **Caches:** `speed` clears the MA cache on every channel; the channel select (AC) is re-sent
  every ~2 s and on every zero.

## 3.1.0 — a cap you can move, a hold that was a trap, and a silence that lied

On-the-box session against fw 2.00.09 with a live HR game running. Two things asked for by the
wearer, and a run of bugs that only surfaced because the thing was actually driven.

**The scene cap is now LIVE.** `--cap` is the wearer's CEILING — it binds, and it is the block's
hardcap — while a small state file (`~/.cache/k250/hr-session.json`) carries the *scene* cap,
re-read every tick and clamped to that ceiling. Changing the ceiling mid-scene used to mean a full
restart (~110 s: adapter cycle, block connect, strap link, feed attach); changing the scene cap
now lands in one tick. The file can only move UNDER the wearer's word: missing, unreadable or
nonsense falls back to the ceiling. Confirmed live — 40 → 70 → 90 with the box following each
step, and a file saying 150 with the box never passing 90.

**A game that ends normally HOLDS.** Zero the power, keep the block, the strap and the feed: the
next scene is one `hr_modes` call instead of a full reconnect. Measured live, ~7 s to driving
against ~110 s cold. A game that FAILS still tears everything down; half a session is worse than
none.

**`zero` latches a pause, and a paused driver swallows every level write.** The trap this release
is built around. A warm hold implemented as `zero` silenced the box and then ignored the next
scene completely: the driver logged `LEVEL -> 62.2%`, the mode logged healthy PW/MA, and the box
sat at 0 for a whole scene — the wearer felt nothing at 63-78 %. A plain level cannot clear a
pause; only `resume` can. The hold now uses `level 0`, which silences WITHOUT latching, and the
two are documented as different tools: `level 0` is undone by the next level, `zero` waits for
`resume`. The latch stays the feature — it is the deliberate dip inside a scene, and a paused
driver cannot be re-energised by a stray pattern tick.

**A dead HR feed is announced, not silent.** The stale branch `continue`d before the periodic
print, so when the watch stopped broadcasting the mode held the floor and logged nothing. Live,
that read as "power seems very low" with no explanation anywhere.

**`link_status` no longer calls a held adapter IDLE.** `hr_holders` was computed AFTER the verdict,
so with a live holder and no driver the headline stayed "IDLE: … a single k250-status probe is now
appropriate" — and stage 1 of the wrapper trusts that verdict, so the next session would
power-cycle the adapter out from under a live link. A holder with no driver is BUSY. Not a safety
bug (the strap link does not touch the box's output), an ownership one.

**`hr_link` refused against its own `--check` probe.** `stray_holders()` counted any `hr_link.py`
process as a holder, including the read-only probe the docs call "safe to run at any time" — so
anything polling `--check` while `hr_link` started made it refuse: *"another hr_link (pids [..])
already holds the adapter."* It skips `--check` and `--release` now.

**Tests that touched the hardware.** A wrapper test stubbed the `stage_*` names but not
`teardown`, so it ran `k250_stop.py` against the real box — and wrote `cap: 10` into the real state
file. The harness is hermetic now (its own temp session file) and booby-trapped: a test that
reaches the real shell fails loudly instead of poking hardware. Separately `test_hr_link` stubbed
the block check but not `stray_holders`/`holder`, both of which read real state, so the suite
failed whenever the box was in use.

**Known unknown.** The mode's own `resume` did not take in one live run (no `RESUMED` in the
driver's log; the scene drove 63-78 % into a box that stayed at 0). The path is covered by
`test_hr_modes`, so the miss is environmental and unexplained. The `level 0` hold makes it moot —
recorded so nobody trusts `resume` blindly.

## 3.0.9 — the wedge, the pattern slot, and a guard that never ran

On-the-box session against fw 2.00.09, felt end to end. The real lesson was a step the skill had
demoted.

**The BlueZ wedge is the FIRST step, not a last resort.** `org.bluez.Error.InProgress` on the next
scan while BlueZ still reports `Discovering: no` follows *any* connect/disconnect, and it is what
made `hr_link` fail to link four times running while the strap sat plainly visible in discovery.
The fix was carried by an earlier version of this skill and the 3.x lean-out cut it down to a
reactive footnote: power-cycle the adapter **×3 before every block** — three times, not once. With
it in place the whole four-step HR flow came up first try.

**The box's Pattern is `Stroke` (`Intense` fallback), set by hand — never `Manual`.** `MA` is the
dial on the box's own generator, so a slot parked on `Manual` has nothing to act on. Felt on the
box: `Stroke` + `MA` 0 is slow/heavy, 100 is fast/buzzy. The old "set every driven channel to
Manual" line was wrong in SKILL.md, in `protocol.md`, and in the launcher's own log.

**`mirror` scaled its power off a fixed 22 % floor**, so at the 12-20 % ceilings this mode is
actually driven with, power pinned flat at the cap while only the character moved — the one thing
the mode promises is that power rides HR. The ride is now a *fraction* of the ceiling: identical
at cap 100, alive at cap 15. Confirmed live (PW 11↔14 as HR drifted 68↔80).

**A guard that never ran.** `tests/test_hr_games_tour.py` is opt-in (`K250_TOUR_TEST=1`), so a
plain sweep scored it as a pass forever — while it asserted the long-dead `box_ma` key and then
died on `KeyError`. It asserts `ma` now, and runs. Separately: `link_status` no longer calls a
bare adapter IDLE while an `hr_link`/`hr_drive` holds it, and `hr_link --check` no longer calls a
healthy holder a "stray" to be released.

## 3.0.8 — protocol.md stops arguing its own case

Asked why the evidence and traps were in there at all: because it had become half reference and
half *argument* -- dates of verification, how a value was measured, the internal control-file
mechanism, reverse-engineering trivia, and the same axis described THREE times (a field row, an
"output axes" table, and its own section).

Worse than history: one paragraph was a **stale research note** -- "whether a SCALAR write reaches
Pulse Adjust has never been tried" -- when the probe that answered it (refused) shipped weeks ago.
A model reading that would have gone looking for a lever that had already been tested and found
not to exist.

Cut, with the facts accounted for rather than assumed:

| gone | where the fact still lives |
|---|---|
| verification dates, "measured against real hardware", the radio SoC | `CHANGELOG.md` (its home) and git |
| the control-channel mechanism (`control.json`, seq-tied ack, u16LE offset, paused/cache) | the code that implements it; the operator policy is in SKILL.md |
| the per-platform probe commands | `link_status.py`, which actually runs them |
| the Windows signal/`TerminateProcess` detail | a comment on each (and one clause added there) |
| the literal `GP` list and the "Rhythm isn't in `GP` any more" story | the rule stays: read `GP`, never assume it |
| the duplicated axis table and section | SKILL.md's axis rule, stated once |
| the stale scalar-write open question | the probe result, in this file |

protocol.md: **2,261 → 1,194 tok** (139 → 80 lines). Whole skill read: **8,433 → 7,347** -- which
is now *below* where this session started (7,933), while carrying strictly more live content.

Proven by the same token-level diff as the last two trims, audited item by item: no command, key,
range, path or error string was dropped. The two candidates that looked real were checked -- every
platform probe is in link_status.py, and the asyncio signal nuance is now a comment where it
belongs.

## 3.0.7 — hr-play loses its duplicates

The biggest single reference (2,343 tok, 28% of the whole skill's read) was carrying its own
weight twice:

- **the four-command recipe appeared VERBATIM in two sections.** The wiring section's copy is
  gone and it now points at the one copy -- which is also where `BLOCK FIRST` keeps its emphasis,
  since that order is the trap that costs a whole debugging session.
- **"no `0x180D` advertiser → re-arm Broadcast HR" and "never power-cycle the radio mid-run"**
  were each stated twice, once in the wiring bullets and again in the triage list. The list cites
  the rules now instead of repeating them.
- a fixed-bug story (run without bleak and it "died as `Task exception was never retrieved`") and
  the "no env-var map, no FIFO" contrast with mechanisms that no longer exist.
- the one-message-slot mechanism sentence, which `protocol.md` owns; the policy stays here.

**Proven not to have dropped anything:** a token-level check against the previous revision —
every command, path, env var, UUID, error string and number — with the only absences being the
deliberate cuts above. One real loss it caught: the `BLOCK FIRST` emphasis, which is back.

2,343 → 2,128 tok. Whole skill read: 8,564 → **8,433** (7,933 at 2.3.4).

**Is it as small as it can get? Yes, materially.** What is left is a mode table, a structural
BlueZ explanation, a 5-step triage order, and tuning rules with numbers in them — content, not
padding. The only way to shrink it further is to delete a rule, and the header of this file says
which order those cost a session.

## 3.0.6 — no history lessons in the skill

A skill is instructions for the box as it is NOW. Narrating what an earlier version of the code
did is not instructions -- it is changelog material sitting in the place a model reads to decide
what to do. This project has already been bitten by exactly that once: v1 firmware notes bleeding
into a v2 manual as if they were live.

Stripped from every surface a model reads (SKILL.md, the references, and the script docstrings
and comments):

```
"The ENGINE's axis used to be 0..2500 and ran 0 = buzziest, which silently
 inverted every pattern"                        -> gone; the axis is the box's, stated once
"This command has been through the wringer: it used to multiply by a
 hardcoded 25, then hand the number to a driver that rescaled it..."   -> gone
"This used to be a flat BleakScanner.discover(timeout=12)"  ->  "A blind discovery scan does
                                                     not return early ..."
"the old 3000-6000 swing was entirely above this box's ceiling"        -> gone
"Older versions had no pidfile"                  ->  "A holder that wrote no pidfile still ..."
```

**What was kept, deliberately:** the PRESENT-TENSE reason a line is shaped the way it is,
because that is what stops the next person breaking it -- "a raise here would kill the control
task mid-run", "a bad name would otherwise exit 0 for a run that never happened", "a blind scan
waits out the whole clock". A warning about what will bite you is not a history lesson. Nor is
provenance on a measured value ("settled by the wearer at flat power, 2026-12-01") -- that is
how you know when to re-verify it.

The story still exists, in the two places it belongs: this file, and `git log`.

Every turn: 3,365 -> 3,325 tok. protocol.md 9,258 -> 8,706. 10/10 suites, and the 65 pattern MA
streams are unchanged (prose only).

## 3.0.5 — the front door gets a guard, and its help stops depending on line numbers

`scripts/k250` prints its own header comment as `--help` -- by LINE RANGE (`sed -n '2,26p'`).
So adding or deleting one comment line silently changed what a caller reads: one line more and
the output ends with `set -u`, one line fewer and a verb disappears from the list. It is
marker-delimited now (`# --- help ---` .. `# --- end help ---`), so the text and the output
cannot drift apart.

And the dispatcher introduced a silent-failure class worth pinning. A verb added to
`k250_control.py` that the dispatcher keeps rejecting reads to a caller as a BROKEN BOX, not as
CLI drift -- the worst shape of failure, because it sends the next session debugging the radio.
`tests/test_cli_surface.py` asserts:

- the dispatcher's verb list and `k250_control.py`'s argparse choices are IDENTICAL;
- each of the five aliases dispatches the verb its name promises, and is a thin alias rather
  than a second implementation;
- `--help` works with no venv and no box in the picture, and shows the header rather than
  script code;
- an unknown verb exits 2 -- never 0, never mimicking a zero.

It needs no BLE, no box and no venv: every path it walks returns before the interpreter is
resolved. 10/10 suites.

Also: `docs/NEXT-SESSION.md` no longer states a commit count that rots (it tells the next
session to count), and the remotes were audited -- `origin` (vfk250v2) and `k250-forge` are the
live ones; `k250v2` is private-but-reachable and `vfk250-mistake` is the abandoned repo, both
left in place because deleting a remote link is a judgement about the org, not a cleanup.

## 3.0.4 — the prose catches up with the axis, and the next session gets a plan

Flipping the values in 3.0.0 fixed the code and left the words behind. Seventeen docstrings,
comments and log lines still described the OLD axis, where the top was the slow end and `0`
was the buzz:

```
at the top of the axis so each beat is counted   ->  at the slow end   (the code writes MA 0)
Short buzzy licks at MA=0                        ->  at the buzz end   (the code writes MA 100)
"DROP to 0"  (a runtime log line)                ->  "DROP to the buzz"
Bounce: ... while MA rises                       ->  ... while MA slides from the buzz to the slow end
```

Nothing behavioural changed, and that is proven rather than asserted: `tools/ma_stream_diff.py`
reports **65/65 patterns writing IDENTICAL MA streams** across the fix. But the words matter --
they are what a model reads when choosing a pattern, and half of them promised the opposite
direction from the code they describe. A docstring that lies about direction is the same bug
this release exists to kill, one layer up.

Also `docs/NEXT-SESSION.md` — the end-to-end plan for testing 3.x on the box: the state of both
repos, the ordered tests with pass/fail criteria, the traps, and the publish commands. It is a
handoff, not documentation: delete it when 3.x ships.

## 3.0.3 — the web app leaves; it is its own repo now

`web/` is gone, extracted with its history intact (`git subtree split`) into
**https://github.com/vybesforge/vfk250-web** — where a UI belongs: this repo is a skill, and a
skill should be the driver plus the manual for it. The app's files were verified byte-identical
in the new repo before deletion.

Nothing here ever imported the app, so nothing broke. What moved:

- `requirements.txt` is the DRIVER's list now: `bleak`, and nothing else. fastapi / uvicorn /
  httpx / pyyaml / python-multipart were the bridge's and went with it.
- `.gitignore` drops the `web/` rules (they travelled with the app).
- README / NOTICE / SKILL.md point at the new repo, and SKILL.md states the dependency
  direction: the app spawns this skill's scripts; this skill needs nothing from the app.

The new repo's `config.yaml -> k250` names a *sibling* checkout
(`../vfk250/skill/vfk250/scripts/`), so nothing is copied between the two.

## 3.0.2 — one front door for the live channel, and the dead `pause` verb goes

Five wrapper scripts (`k250-zero`, `-resume`, `-level`, `-speed`, `-pattern`) each carried the
same ~25 lines of boilerplate: symlink resolution, `K250_DIR`/`VK250_PY` handling, the
"cannot run" guard, the venv fallback. Five copies of a path bug waiting to happen, and five
places to fix the next time the interpreter moves.

There is now ONE dispatcher, `scripts/k250`, with the logic and the docs in one place:

```
k250 zero | resume | level 34 | speed 80 | speed --auto | pattern tease | kill | status
k250 --help        # the same list, from the script itself
```

The five old names still work — they are three-line aliases into it (6,965 bytes of
boilerplate down to 882), so fingers that already know them are unaffected, and the
zero-is-not-stop warning is stated once instead of five times.

**And the `pause` verb is gone.** It was a synonym for `zero` (`cmd = "zero" if a.cmd ==
"pause"`) that nothing called — not the docs, not the web app, not a single test. The driver's
`paused` STATE stays; only the second name for the same command went. `k250 pause` now exits 2
and says so rather than silently doing a zero.

The `docs/ON-THE-BOX.md` section is still called "the pause channel" — that is the feature's
name in prose, and it stays.

Verified: 9/9 suites, and the no-driver contract by hand — `k250 level 34` with nothing
running exits 2, sends nothing, and says so.

## 3.0.1 — the lean-out: the always-loaded file keeps rules, the references keep evidence

Asked whether anything needed de-duping, so it was measured rather than guessed. What the
model pays on EVERY turn is `SKILL.md` alone; the three references are read on demand. So the
only number that matters:

```
every-turn cost   14,869 chars (~3,862 tok)  ->  12,661 chars (~3,289 tok)   -15%
```

Nothing was deleted from the *knowledge* -- it moved:

- the four-step HR procedure's reasoning, and the four pitfalls that cost real sessions, are
  now one line each and point at `references/hr-play.md`, which has carried the full procedure
  all along;
- the control-channel mechanism (`control.json`, the seq-tied ack, the paused/cache subtleties)
  moved into `references/protocol.md`, where the rest of the protocol lives;
- the firmware bullet stopped re-listing the axes it had already listed two bullets above.

Exact-duplicate sentences across the four files: **zero** (checked mechanically). The overlap
was always one fact stated twice in the file's own words, which is why this was a rewrite and
not a delete. The rule belongs in SKILL.md, the evidence in a reference, and that is the shape
now.

Dead code out, all of it unused rather than broken:

- `k250_codec.ack_seq()` -- nothing called it. Its fact (the box echoes the sequence number at
  u16LE offset 3 of the decoded frame) moved onto `frame()`'s docstring and into protocol.md;
- four imports in `k250_play.py` (`argparse`, `subprocess`, `signal`, `sys`), left over from
  the `main()` deleted in 2.5.0, and `time` in `k250_stop.py`, which the read-based stop
  confirmation in 2.6.0 made redundant.

`references/protocol.md` grew by ~1.3k chars -- on demand, and it is where the mechanism
belongs. Verified after: all 65 patterns still write identical MA (`tools/ma_stream_diff.py`),
9/9 suites.

## 3.0.0 — one MA axis: the box's own. The translation layer is gone.

"The mapping" existed because this project carried a SECOND speed axis: its own `0..2500`
"engine" axis, running `0` = buzziest, against the box's `0..100`, running `0` = slowest.
Every release this session made that contradiction more expensive instead of deleting it --
2.4.2 gave the conversion one owner, 2.7.0 inverted it correctly -- and the answer was that
the conversion should not exist at all.

MA is the box's number. `0` slowest, `100` fastest, sent as written. So the scaling, the
`--frequency` apex, the `MA_BOX_APEX` twin and the inversion are all gone, and the patterns
author `0..100` in the box's own direction.

- `ma()` is now a clamp and a send. Nothing converts, nothing flips.
- 80 `pl.ma(...)` sites and 12 `_ma_glide(...)` endpoints rewritten.
- `box_ma` is gone from the vocabulary: `speed N` and the HR games send `ma`.
- `--frequency` is gone from both launchers -- it was the second axis's apex, exposed as a flag.

**Proving a 65-pattern refactor is a no-op rather than believing it.** `tools/ma_stream_diff.py`
records every pattern's MA stream as the box sees it (fake clock, fixed seed, no radio),
before and after. Result: **57 patterns byte-identical, 8 different, 0 unexplained.** All
eight fall into two classes, each checked rather than waved through:

- **six glides** (`bounce`, `compress`, `engulf`, `milker`, `ripple`, `thrust`) now take the
  seconds they were written with. Their endpoints were past the old apex (`5500`, `6000`,
  `9000`), so the old glide saturated within a fraction of its duration and then sat at the
  end for the rest: same start, same end, the clamp had been hiding the author's intent.
- **two RNG sites** (`buzzline`, `cooldown`) draw the same random numbers and land in the same
  band, **mirrored about its midpoint** -- verified as exact mirrors, i.e. distributionally
  identical, read from the other end of the axis.

It also caught two real bugs the sweep of `pl.ma(...)` had missed: the `_ma_glide` callers
handing it engine-scale endpoints, and `int()` truncating where the old path rounded (which
shifted every ramp by up to a unit).

`tests/test_speed_axis.py` is rewritten a third time. It now guards the ABSENCE of the
conversion: `speed N` goes out unaltered, out-of-range is refused, `ma()` clamps, `MA_BOX_APEX`
and `--frequency` and `box_ma` are all *gone* -- and no numeric literal in any MA call is over
the axis, which is precisely how the old axis would try to come back.

Docs swept: SKILL.md, protocol.md, patterns.md, hr-play.md and ON-THE-BOX.md all now state one
axis, with the mapping table deleted rather than updated.

## 2.7.0 — MA was inverted: the axis now runs the way the box does

Settled on the box 2026-12-01 (fw `2.00.09`), by the wearer at flat power: **box MA `0` is the
SLOW end and `100` is the FAST end.** That had been an open question in this repo since the v1
purge, with `hr_modes`, `k250_control` and the SKILL warning each contradicting the others.

It also meant the code was wrong -- in the one direction that fails silently. The ENGINE's axis
has `0` at the buzziest end (that is how all 65 patterns are written) and `ma()` was mapping it
straight across (`value * 100 / ma_top`):

    pattern asks for  engine 0    (buzziest)  ->  box MA 0   = SLOWEST   <- INVERTED
    pattern asks for  engine 2500 (slowest)   ->  box MA 100 = FASTEST   <- INVERTED

Every pattern in this repository was running its gesture backwards, and nothing could catch it:
the box accepts whatever number arrives, so there was no echo to disagree with.

- `ma()` now INVERTS: engine `0` -> box `100`, engine `ma_top` -> box `0`. The midpoint
  (box `50`) is the one value where the difference cannot be seen.
- The `box_ma` control path -- what `k250_control.py speed N` and `hr_modes.py` send, in BOX
  units -- inverts through the same bridge, and the ack echo follows it.
- `hr_modes.py`, `k250_control.py`, `hr-play.md` and `test_hr_modes` were RIGHT all along: "a
  higher box MA is a faster stroke" is the box's own behaviour. Nothing in them changed except
  wording that had described the driver's axis as running the same way.
- The engine's 0-is-buzziest convention was right too -- the pattern docstrings, the wearer's
  older limits note, his scene notes. No pattern's intent changed; they now produce it.

`test_speed_axis` guards BOTH ends (`driver 0 -> box 100`, `driver 2500 -> box 0`) plus the
round trip at a non-default apex, so a later change cannot quietly flip it back. Three MA
expectations in `test_control_pause` moved with the mapping -- and those three failing was the
proof the inversion is live rather than a description of it. 9/9 suites.

`docs/ON-THE-BOX.md` gained the step that matters: the buzz must be at the START of the sweep,
so a lost inversion is caught by feel before it ships.

**Also settled this round, both in the "no lever" direction:** `Pulse Adjust` has no BLE lever
at all (no key, nothing on a second characteristic, scalar writes ignored), and `PA` cannot be
written either -- for a plugged channel it always reports `Rhythm`, a name the current firmware
does not even offer, so it is a leftover string rather than a reading. For plug state, `CA` is
the authority.

## 2.6.1 — PA reports a name the firmware does not offer, and GP was recorded wrong

Two facts, both from the same read.

**`PA` is a stale constant, and now provably so.** Asked while the Pattern was being changed
by hand on the box, a live slot kept reporting `Rhythm` -- one identical reading across a
100 s sampling window. That alone only means "it did not move". The proof is in `GP`: the
firmware's own pattern list no longer contains `Rhythm` at all.

```
GP the box reports now  : ["Climb","Stroke","Waves","Combo","Orgasm","Sine","Intense","Torment","Manual"]
GP this repo recorded   : ["Climb","Combo","Intense","Manual","Orgasm","Rhythm","Stroke","Torment","Waves"]
```

So the string `PA` reports for a live slot is not a reading of anything -- it is a leftover
from the firmware's past, and the selection is invisible over BLE. That closes the question
without needing anyone's word for what was on the screen.

**And `GP` itself was recorded wrong**, which is the second lesson: the list changed with
firmware 2.0 (`Sine` arrived, `Rhythm` went) and this repo had been quoting the old one as
though it were fixed. It is now marked as something to READ, never assume.

Same rule as everywhere else in this file: a value that lives on the box is quoted with the
date it was read, and re-read when it matters.

## 2.6.0 — the box will tell you its power, so a stop can be confirmed by READING it

`PW` is absent from a read-all, and every layer of this project had built on that: the stop path
confirmed zero from a *write echo* — which its own docstring admitted "is not proof either" — and
`link_status` reported power as `UNKNOWN: read-all does not report PW; a link is not proof of output`.

It is readable. An empty `PW` payload — exactly what a read-all already sends — returns the LIVE
level of the channel selected by `AC`. Verified on the box 2026-12-01: a level set by hand on the
knob, which no software had written, came back as `{"PW": 18}`, and it moved 0 -> 18 with nothing
written in between. The box does NOT push it: zero notifications while the knob was turned, so it
is read-on-request only.

- `K250.read_pw()` — asks, and returns the box's own state. Reading can never raise power, so it
  is safe to ask at any moment.
- `k250_stop.py` asks each channel BEFORE writing to it (it may already be at zero and need no
  write at all), and asks AGAIN after zeroing. A confirmation now means "the box says it is at
  zero" rather than "the box echoed our write", and the output names how each channel confirmed.
- `k250_play2.py`'s shutdown zero uses the same discipline.
- `link_status` and SKILL.md stop claiming it cannot be read.

`tests/test_stop_confirm.py`'s fake box is a box with a LEVEL now: an empty payload reads it, a
numeric one writes it, and a `stuck` channel never comes down. That made room for the case that
matters — a channel sitting at 30 must be read as non-zero, brought down, and read again: **16
checks, up from 14**.

Also: `k250_ble` gained the `time` import the new read needs (the suite caught it inside a minute).

**And the BLE surface is mapped** (read-only GATT discovery, same session): ONE vendor service
`086e0000-7935-0d3a-ca91-bfb0c8c34043` with ONE characteristic
`086e0001-7935-0d3a-ca91-bfb0c8c34043` (read / write / write-without-response / notify) carrying
every JSON key — plus the standard GATT and GAP services. There is no second characteristic, so an
unmapped control like Pulse Adjust is not hiding on one: it is either a JSON key nobody has found
or not exposed at all.

## 2.5.4 — one statement about firmware, and one about PA

**Firmware 1.x is mentioned once: it is not supported, and here is the link that fixes it** —
https://www.kinkstore.com/estim/firmware/ . Everything else that referenced it is gone: the
docstring notes about which axis used to be a period, the "v1 scale" aside in `creep`, the
comment about v1's controller in `link_status`, the "x1"/"x100" relative notation. The box
SHIPS with v1.08, so a refusal is the common case rather than an exotic one — and the refusal
message itself now carries the link, because that is where a user actually meets it.

The same rule, applied to the other side: there is one firmware now, so a fact qualified with
"on v2 firmware" is just a fact. Eleven of those qualifiers are gone.

**PA is now one simple statement, verified on the box rather than remembered.** A read-only
probe (nothing written — the box's own echo) returns
`{"PA": ["Rhythm","UNPLUG'D","UNPLUG'D","UNPLUG'D"]}`: it reports `Rhythm` for every slot
whatever is selected, and it lies about plug state. SKILL.md says one thing now — unusable
over BLE, set the pattern by hand, use `CA` for plug state — where it used to spend 1016
characters on two bullets about it.

**And a naming collision that was missing.** The box's panel and the wire disagree on words:
the box's **Pattern** (Rhythm, Stroke, Manual, ...) is the `PA` array on the wire, while the
box's own **PA** is **Pulse Adjust**, a separate dial at `-100 ... 0 ... +100`. So the wire key
`PA` is NOT Pulse Adjust. Pulse Adjust is not mapped over BLE at all — not in a read-all, no
known key carries it. `protocol.md` now carries the three-way table. `protocol.md` records that, plus one open question: the write refusal
was established for ARRAY writes, and nobody has tried a SCALAR write to `PA`. If one lands,
that is a third axis the driver does not use. It is not tested here on purpose — it changes
the character of a live pulse, so it gets a wearer, a spoken ceiling and low power.

## 2.5.3 — a manual describes the box as it is now

Old and no-longer-relevant material is not free: it is paid for on every load, and it can
be *wrong* in a way that costs more than saying nothing.

**`docs/OPERATING.md` is deleted — 119 lines.** It was a hand-maintained second copy of
SKILL.md, referenced by nothing in the repository, and it had already drifted into
contradicting the primary manual: it stated the MA direction as fact ("higher = faster") on
the exact axis SKILL.md now carries as unresolved, and it still pointed at `bin/` paths the
wrappers have never lived in. A second manual is a second thing to keep true, and this one
was not.

**SKILL.md carries no receipts, no dates and no v1-relative notation.** "verified on the
box's LCD 2026-12-01", "verified 2026-11-20 on fw 2.00.09" and "PW is the percent itself
(×1)" all came out of the always-loaded file. The receipts still exist — in
`references/protocol.md`, which is where a reader who wants provenance can pay for it. The
`×1` only ever meant anything relative to v1's ×100.

**The two `PA` bullets became one.** "PA slots lie" and "the PA pattern name is unreadable"
are the same lesson, and the merged bullet keeps the load-bearing half (only `CA` is
authoritative, and it is not in read-all).

**The Windows paragraph lost its duplicate.** A full paragraph on CIM/PnP probes sat in
SKILL.md *and* in `protocol.md`. SKILL.md gets one line and a pointer; the two Windows-only
dev notes that were in neither (the `signal.signal` handler, `TerminateProcess` running no
exit handler) moved into `protocol.md` so nothing was lost.

Net: the always-loaded file is **94 chars SMALLER than before this session** while carrying
new information it did not have, and the whole intake surface is +1875 chars — all of it in
the on-demand references.
## 2.5.2 — the direction question moves out of the always-loaded file

SKILL.md is paid for by every model that loads the skill; the references are paid for only
when someone goes looking. The MA-direction warning went into SKILL.md as fourteen lines,
which is the wrong side of that line for something a reader only needs when they are
actually touching the axis.

It is six lines now — the claim, the stakes, the calibration command, and a pointer — and
the long form (which files assert what, how the claim arose, what changes if it is true)
lives in `references/protocol.md`.

Measured against 2.3.4, the pushed tree: the always-loaded part is +713 chars (~178 tok)
and the on-demand part +1615. The increase is the direction warning itself, which is new
information that did not exist before this session — worth its cost, but not worth paying
for on every load.
## 2.5.1 — the HR games get driven, not just reasoned about

`test_hr_modes` proves the games' maths (bands, PW and MA bounds across a HR sweep) and
that the control channel acks. Neither proves that a game, run the way the command line
actually runs it, puts messages on the wire — and a game that posts nothing looks exactly
like a game that works.

`tests/test_hr_games_tour.py` drives each of the seven games through the shipped
`hr_modes.main([mode, ...])` against a stub driver fed by a live HR trace, and judges the
messages per game: it drove SPEED and LEVEL at all, every speed message carried `box_ma`
(never a driver-axis value), that value sat inside the box's own 1..99, no level exceeded
the caller's cap, and power AND character both moved rather than sitting pinned.

Opt-in — `K250_TOUR_TEST=1` — because every game calibrates for ~6 s off the trace, so the
full sweep is about a minute. `K250_TOUR_MODES=gate,mixed` runs a subset and
`K250_TOUR_FULL=1` also runs the shipped `tour` end to end. Without the variable it prints
a skip and exits 0, so the normal sweep stays fast.

It found nothing wrong: all seven games and the tour pass. It is a guard now, not a fix —
the point is that the next change to the driver's control channel cannot quietly deafen a
game without the suite saying so.

## 2.5.0 — the v1 layer comes out, and the engine stops pretending to be a driver

Everything 2.4.x did was about ONE firmware. This is the pass that removes the machinery
that only existed to hold two.

**The engine is a library now.** `k250_play.py` carried a second, single-channel driver in
its `main()` — its own BLE connect, its own firmware wait and refusal report, its own
channel prep, its own run loop, its own `--list`/`--limits-show` — duplicating what
`k250_play2.py` already does. Nothing launched it: `run_block` runs play2, the web app runs
play2, and SKILL.md has said "one driver code path" since v2.0.0. Gone, 273 lines.

**The limits/session reader goes with it, and that is worth knowing.** `find_limits`,
`load_limits`, `apply_limits`, `session_reserve` and the `--limits` /
`--override-ceiling` flags were reachable from ONE place: the dead driver above. So on
every real path — a `run_block` launch, the web page — the wearer's `limits.json` has not
been read at all for a while; the log even says so at the top of every run
("PAGE-DRIVEN (limits.json not read on this path)"). Deleting the code makes that visible
instead of silent. The ceiling still exists per run — it is the caller's `--cap`, which is
the v2 contract — but if you want the file to be a floor under EVERY run again, that is a
3-line backstop in `run_block` (`ceiling = min(caller_cap, limits.json power.max_percent)`).
The file itself is untouched.

**One set of axes, as constants.** `FW_AXES`, `UNKNOWN_AXES`, `ma_box_max_for`,
`pw_scale_for`, `pa_writable_for`, and the `ma_out_max` / `pw_scale` / `pa_writable` /
`override_power` fields they fed are replaced by `MA_BOX_APEX = 100.0` and
`PA_WRITABLE = False`. The driver gate is now simply "the major must be 2". `pct(p, scale)`
is `pct(p)`.

**Dead paths that only v1 could reach:**

- `Player.prepare_channels` — its PA half was unreachable (`pa_writable` is always False),
  so the read, the write and `set_pattern()` were dead weight with it.
- `Player.read_state`, `Player.detect_channels` — only reachable from the above.
- `hr_follow`'s trace helper `_hr_line_tail` (the pattern itself went in 2.4.1).
- `k250_play.py`'s orphaned limits comment block and the doubled comment/`return` in the
  firmware wait.
- `link_status` / `hr_link` stop watching for `k250_play.py`: after this it cannot own the
  box link at all.

Net: **2135 + 541 lines -> 1593 + 507**, about 575 gone, and the docs stop claiming 66
patterns (65).

**The HR stack is pinned so it cannot vanish quietly.** `tests/test_hr_intact.py` asserts
by name: the three HR scripts, all seven games plus `tour`, `hr_link`'s `--check`/`--release`,
`hr_drive`'s feed and driver roles, the `mirror` pattern, and `_mirror_trace` (the reader the
feed writes for — without it `mirror` is deaf). The v1 purge took `hr_follow` and the games
were never at risk, but nothing in the suite would have noticed if they had been.

`tests/test_pattern_axis.py` gained the engine-shape guard: no `main()`, no `__main__`, none
of the removed names, and one driver.

## 2.4.3 — the PW scale, verified on the box instead of inherited from the port

`pw_scale` for v2 has been `1.0` since the port, on the reasoning that both output axes
moved together. The MA side of that claim was measured by echo; the PW side never was,
and it is the one that matters most: it carries the current.

Measured at the box, 2026-12-01, fw `2.00.09`: with the driver writing 30, the box's
own LCD reads **30 %**. So v2 PW really is the percent itself (`0..100`) — same
scale as its MA axis, and the `x100` reading would have made every run tonight 0.3 %.

Recorded in `references/protocol.md` and the SKILL.md traps, because a read-back in
software cannot check this: **read-all does not report PW** (a link is not proof of
output), so the box's LCD is the only instrument. Re-check it first after any firmware
change.

## 2.4.2 — one owner for the MA mapping (the driver, not the CLI)

2.4.0 made `speed N` speak the box's axis (0..100) and then did the conversion itself
with a hardcoded x25. That factor is only right when the driver's own axis top is 2500,
and `run_block` launches the driver with `--frequency 2000`. So on the block path
`speed 50` landed on box MA 62 — and nothing in the output said so: the ack echoed the
driver-axis value, the log echoed whatever the box answered, and the two looked like
different things rather than one wrong one.

Found live at the box, walking MA 25 / 50 / 75 with the wearer: 500, 1000 and 1500 all
landed right by hand, and the arithmetic was mine to get wrong — which it did, once.

- `k250_control.py speed N` sends the box's MA as `box_ma` and does no arithmetic.
- the driver converts with ITS OWN apex (`ma_top`, from `--frequency`) — the only
  component that knows it, so the only place the conversion can be right for every
  launch.
- the ack carries `speed` (driver axis) *and* `box_ma` (what the box was told), and the
  log line prints both, so the two numbers cannot be mistaken for each other again.
- internal callers (`hr_modes`) still send `ma` in driver units, unchanged.

Box MA 50 is `speed 50` now, whatever the launch used.

## 2.4.1 — v1 out of the tree, and the patterns stop asking for numbers the box never had

2.4.0 dropped v1 from the driver's axes. This drops it from everything else, and fixes
what the v1 numbers were still doing to the patterns.

**The pattern axis, made honest.** The engine's speed axis is `0..ma_top` (2500, and
capped by the wearer's `limits.json`), and the whole pattern vocabulary was written
against a v1 axis that ran to 10000. So sixteen patterns were asking for something the
axis cannot reach:

- `heartbeat`, `metronome`, `heavy`, `rain` asked 7000-8000
- `edging_pulse`, `edging_continuous`, `verge`, `groove`, `switchback`, `lift`, `dread`
  asked 4000-5000
- `edging_wave` asked 3000-6000 — *entirely* above the ceiling, so a "wave" whose MA
  could only ever sit pinned at the top
- `pulse`, `ration` picked from lists whose top entries were above it
- `drift` swung to 4000, `creep` climbed to 4900, `map` stepped to 5000

`ma()` clamps to the axis first, so every one of those landed on the ceiling: eight
patterns with eight different names delivered the same character, and nothing said so —
the write just read `MA=100`.

They are now axis-relative, and the delivered values are *unchanged* (a value above the
ceiling and the ceiling are the same write). The exceptions are `jelly` and `drift`,
whose shaped swings now reach the top of the axis instead of clipping against it. Every
rate claim goes too: `MA=8000 ~= 1.25/s`, `2 beats/s`, `MA drifts 1000->4000` were v1
period arithmetic, and this axis is not a rate a comment can compute.

`tests/test_pattern_axis.py` guards it: no MA request may exceed the axis, and sixteen
patterns are run against a stub box to prove nothing is asked for past the top.

**v1 out of the tree.**

- `hr_follow` — the v1-only, controller-env HR pattern — is deleted, along with its
  comment block (dead text that was sitting inside `mirror`'s body) and its name in the
  codec. 65 patterns.
- `link_status` / `hr_link` stop watching for `k250_ctl.py` and `k250_stim_play.py`; the
  "controller" is just whichever driver owns the link now.
- `find_limits` loses the `limits.local.json` last-resort path and `--limits` stops
  advertising it.
- `README` states it: firmware **2.x only**, v1 dropped in 2.4.0.

`NOTICE` keeps its `k250-forge` attribution on purpose — that is the Apache-2.0 upstream
the engine layer came from, not a v1 artifact, and it has to stay.

## 2.4.0 — v2 only, and the speed axis tells the truth

Driven by a fallback model running a live scene — and by the two places the
instructions contradicted each other while it did.

**v1 is gone.** The driver is v2-only: a firmware whose major isn't 2 is refused
outright, and `FW_AXES` has one entry. The v1 branch (`pw_scale` ×100, the 0..10000
MA axis, writable `PA`) was dead weight that a small model kept reading as live
documentation. The retired material — the `FW_AXES["1"]` row, the per-firmware
table, the "v1: PW is percent×100" line, the `hr_follow` legacy section in
`hr-play.md` — is deleted, not fenced.

**The `speed` axis was lying about its own range.** `k250_control.py` advertised
the MA axis as `0..10000` and validated against 10000, but the driver's own apex is
`ma_top` = 2500. So `speed 8000` was ACCEPTED and then clamped by the driver: the box
pinned at MA 100 while the caller believed it had asked for 80 %, and no line in the
output said so. The CLI now takes the BOX's MA (`0..100`) and converts once at the
edge (×25), so the number you type is the number on the box and the number in the
run log's `MA` echo. Anything outside `0..100` is refused before a message is written.

**Direction, stated once.** `SKILL.md`, `patterns.md` and `protocol.md` said a higher
MA was a SLOWER, heavier beat; `hr_modes.py`, `hr-play.md` and the control CLI said
FASTER. On v2 it is FASTER — a higher MA is a tighter stroke — and v1 was a beat
PERIOD, so this is the one axis whose feel flipped between firmwares. The docs now
say it once, in units and in direction, and the v1 habit is named where it matters so
it cannot be re-derived from a stale comment.

Also fixed in passing:

- `k250_play.py` pointed the reader at a `references/firmware-2.md` that never
  existed (now `protocol.md`), carried the v1 `pct()` default of ×100, and defaulted
  `pw_scale`/`pa_writable` to v1 values before the firmware read.
- the five `k250-*` wrappers resolved their scripts through the retired
  `$HOME/k250-forge` path and a `$DIR/venv` no v2 host has, so they could not run as
  shipped (now their own directory, and `$HOME/.vfk250/bin/python`).
- SKILL.md's `speed 4000` example was itself out of range; it is now `speed 80`.
- a doubled comment block and a doubled `return 1` in the firmware-wait path.
- a stale `bin/` claim (the wrappers live in `scripts/`).

`tests/test_speed_axis.py` guards the contract: box MA 100 lands exactly on
`ma_top`, the driver clamps rather than wraps, the CLI refuses out-of-range values
before anything is sent, and `FW_AXES` has no v1 entry.

## 2.3.4 — see the holders a pidfile can't

2.3.3 finds holders by pidfile, which misses any `hr_link` started *before* it — and a legacy holder
still takes discovery on its next retry. So `--check`, the refusal, and `--release` now also scan the
process table for pidfile-less `hr_link` processes.

They match only commands that **start with a python**, deliberately: a `pgrep -f hr_link.py` during
verification "found" a holder that was really the shell wrapper around the invocation itself, whose
command line contains the script name. Same trap the driver-name check hit. The detector returns `[]`
in exactly that situation, which is the correct answer.

## 2.3.3 — stop `hr_link` from poisoning the NEXT session

`hr_link` holds the adapter's discovery ON forever — that is the whole trick, and it is also a
landmine: a holder that outlives the session that started it OWNS the adapter. Every later connect
then fails `InProgress` or `device not found`, and **neither error says why**. Seen live: a holder sat
for 50 minutes owning discovery while a fresh session hand-rolled connects against it, retried
`pair` into `InProgress`, and burned its own box link power-cycling the radio trying to recover.

- `hr_link` writes a pidfile, **refuses to become a second holder**, and **lets go by itself** after
  it has been linked to nothing for 10 min (`K250_HR_IDLE_REAP`) — the orphan case, self-healing.
- `hr_link.py --check` now reports the link, whether discovery is on, **and any stray holder by pid
  and age**; `--release` stops one.
- `link_status` gained `hr_link_holder` and appends the same warning to its assessment, so the box
  path sees the wedge too.
- `SKILL.md` / `hr-play.md` state the two rules that were missing (and that the retired
  `garmin-hr` had, which is why its absence hurt): **never write your own scan/connect
  script** — use `hr_link`/`hr_drive` and run `--check` before improvising — and **never power-cycle
  the radio during a scene**, which drops the box link and kills the run.

## 2.3.2 — carry over the one thing the retired HR skill knew

`garmin-hr` — a standalone Garmin-HR stack, now retired — was a working toolchain pointed at a
dead end: `hr-play`'s whole output is a `k250-scene` command, and that program was purged with v1. Its
caveat that "the combined HR+K250 path needs its own tested ownership workflow" is also obsolete, since
this skill now IS that workflow.

It held one fact worth keeping before the backup closed over it: **his fenix 6X sends HR but no RR
intervals (`rr=0`), so there is no HRV to read.** Recorded in `references/hr-play.md` with its
provenance, so nobody builds a mode or a claim on null RMSSD.

## 2.3.1 — the HR path, made survivable for a small model

Driven by watching a fallback model run an HR scene end to end. Nothing was wrong with the box path;
what was wrong was the *instructions*, so this is mostly arrows, not engine.

- `hr_modes` printed a blurb stating DEFAULT bands (`cross baseline+22%`) even when `--limit-pct`
  overrode them. A model tuned off that number and reasoned from it for the whole run. Blurbs no
  longer carry numbers, and every run logs `effective: …` with the bands it is actually using.
- `hr_drive` under a python without `bleak` died as `Task exception was never retrieved` — a crash
  with no stated cause. It now refuses up front and names an interpreter that has bleak.
- `SKILL.md` / `hr-play.md` say the operational things they had assumed: steps 2 and 3 are BACKGROUND
  jobs to leave running (foreground-with-timeout exits them, the trace goes stale, and the mode aborts
  `no fresh HR to calibrate`); the feed can take ~40 s to attach and a quiet first half-minute is
  normal, so do not kill it; and `gate` fails QUIETLY — check the log for `!! GATE CLOSED …` before
  reporting that the game ran.

## 2.3.0 — the strap link is one command, and it is honest about the order

Wiring a Garmin in Broadcast HR was a trap. It advertises `0x180D` happily, but plain
"scan then connect" fails `device 'dev_..' not found` — BlueZ DELETES a non-bonded device
the moment discovery stops, so the connect always races that deletion. It also *sometimes*
works, which reads as flakiness rather than as a structural race that retrying can't win.

`scripts/hr_link.py` encodes the fix: hold discovery ON, keep a `bluetoothctl` session alive
to hold the link, and reconnect when the watch's broadcast sleeps. It REFUSES when no block
is running, because a held discovery owns the adapter and makes the block's own scan fail
`InProgress` — so the order (**block first, strap second**) is load-bearing, and the helper
enforces it instead of documenting it and hoping.

Two bugs the HR path was hiding behind, both fixed:

- `link_status` counted `hr_drive.py` as a BOX driver, so a running HR feed read as `BUSY`
  and the launcher refused the very block the feed exists to serve (and the ordering became
  fragile in the other direction too).
- `hr_drive` connected by raw address (the losing race). It now tries the **address first**
  — the strap is already connected, so no scan is needed and it must not fight `hr_link`'s
  discovery — and only falls back to scanning for a `0x180D` advertiser.

`SKILL.md` carries the four-step ordered recipe; `references/hr-play.md` carries the why.
New `tests/test_hr_link.py` pins the order guard so it can't rot.

## 2.2.1 — leaner HR docs

The heart-rate guidance moves out of `SKILL.md` into `references/hr-play.md`. The
always-loaded `SKILL.md` now carries only the three-command recipe (`run_block` →
`hr_drive --feed-only` → `hr_modes`) plus a pointer, so a small local model holds
less and the v1 `hr_follow` env map (`K250_HR_LO/HI/DIR/…`) is no longer in its
working memory — that map is fenced in the reference as legacy, since v2 drives HR
through `hr_modes`. `SKILL.md` holds at ~3.4k tokens.

## 2.2.0 — heart-rate monitoring and games

The box can now follow a live heart rate, within the skill: a **monitor** reads a
standard BLE heart-rate strap, and a set of **game modes** moves POWER and CHARACTER in
step with the wearer's pulse — driven through the live control channel, so there is
never a second BLE client.

- **`scripts/hr_drive.py`** — reads a BLE HR strap (`0x180D` / `0x2A37`).
  `--trace FILE` streams `{"hr":N}` samples so an engine pattern (`hr_follow` /
  `mirror`) can ride them; `--cap N` puts the loop in DRIVER mode and creeps a running
  block's LIVE level up while the heart is coasting and eases it on a spike. The strap's
  BLE address is per-wearer (`K250_HR_ADDR` / `~/.config/k250/hr-watch.addr`) and is
  **never hardcoded** — with no address it REFUSES rather than guess a MAC.
- **`scripts/hr_modes.py <mode> --cap N`** — seven HR games (`mirror`, `punish`,
  `earned`, `gate`, `cooldown`, `mixed`, `reverse`) plus `tour`, driven by posting
  `level` and `speed` messages to a running block (`k250_control.py`). Each mode derives
  its bands as percentages of a baseline it measures from the wearer's own HR, so it fits
  the body in front of it — a fixed band only fits one person on one day.
- **Safety is structural.** `--cap` is required and every level is clamped to it (the
  driver clamps again); a stale trace holds LOW and never escalates on silence; rest is
  1% with the link held (not a disconnect); and every mode has a `--secs` deadline.
- **`tests/test_hr_modes.py`** — no radio and no box: mode bounds against the cap, the
  MA mapping direction, the acked-vs-refused difference on the control channel, and the
  HR-trace staleness check.
- The skill's frontmatter and the "Drive" notes now surface heart-rate play, so a
  small model reading the skill knows the box can be driven from a pulse.

## 2.1.1 — far smaller run logs

The box echoes `PW` on every keepalive, so a five-minute run wrote ~2,700
nearly-identical `STATE:` lines: a 50 KB log that was almost entirely repetition.
Measured: **~12,600 tokens** of log to convey a few dozen useful lines — the
single biggest cost in driving this box from a small local model, and it was paid
*per block*, not once.

`STATE:` output is now de-duplicated in **two lanes**, because the echoes
interleave (`{"PW": 45}`, `{"MA": 60}`, `{"PW": 45}`, `{"MA": 61}`, …). A single
"did the line change?" test sees each message as a change from the other and
collapses nothing; separating **power** from **everything else** is what makes it
work. Power is safety-critical and gets its own lane, so it prints the instant it
moves — including the `PW: 0` that confirms a stop. A change is never suppressed;
only repetition is, and it is reported as `(previous pw repeated xN)` rather than
silently dropped. `flush_repeats()` reports the counts at shutdown, and
`K250_STATE_RAW=1` restores one line per notification.

Measured on real captured notification streams, honestly by case:

| pattern | log, before | log, after |
|---|---|---|
| flat (no character sweep) | ~2,700 lines / **~12,600 tok** | ~12 lines / **~200 tok** |
| sweeping (`swell`, per 250 s) | ~188 lines | ~99 lines / **~483 tok** |

Measured over a full 10-minute sweeping block: **432 lines / ~2,288 tokens**. So a
block's log costs roughly **200–2,300 tokens instead of ~12,600** — about
90–99% smaller depending on whether the wave is moving the character axis. The
flat case is the best case, not the rule.

`SKILL.md` also names only the **eight patterns the launcher accepts** and points
at `references/patterns.md` for the other 58.

---

## 2.1.0 — the mid-scene control channel

Before this release the driver had exactly one way to drop power: **stop**, which
killed the run. That is the right shape for *end this* and completely wrong for the
beat between two beats, where the whole point is to drop power to zero and bring it
back **without** tearing down the link and the session. One button was doing two
jobs, and the wrong one was winning.

The box has exactly **one** BLE link, and during a scene the running driver owns it.
So a mid-scene change cannot be a second BLE client — it has to be a *message* to the
process that already holds the link. That is what `k250_control.py` is.

### Added

- **`k250_control.py`** — the control channel. Writes a command to `control.json` in
  the runtime dir; the driver's `watch_control()` task reads it, acts, and writes an
  **ack tied to the seq that asked**. That tie is the point: it makes *"the driver did
  it"* distinguishable from *"nobody was listening"*, which are very different claims
  and only one of them means the box is at zero.
- **`zero` / `pause`** — `PW=0` on **every** live channel, link held, run continues.
  Not the stop. `w()`/`w_ch()` clamp to 0 while paused, so every pattern obeys without
  any pattern knowing about pause, and the normal tick doubles as a keepalive at zero.
- **`resume`** — clears `paused` **and** the power-write cache. Without the cache
  clear the driver sees the level as "unchanged" and he stays at zero.
- **`level N`** — moves the whole pattern **shape** so its designed peak lands on N.
  The shape is preserved on purpose: flattening a wave to hit a number throws away the
  scene to hit a figure. The session's ceiling still clamps it, so this tool can never
  raise a limit.
- **`speed N` / `speed --auto`** — locks the **character** axis (MA). A pattern
  normally sweeps MA, and a sweep would quietly undo the decision on its very next
  tick, so the lock overrides the wave instead of racing it.
- **`pattern NAME`** — swaps **the driver's own waveform** mid-run. The session's clock
  is the deadline, not the wave: a swap changes what he feels for the time remaining
  and never restarts the run.
- **`kill`** — zero *and* end the run. The old stop, still the session ender.
- **`bin/k250-zero`, `k250-resume`, `k250-level`, `k250-speed`, `k250-pattern`** — the
  same commands for a human's fingers.
- **`tests/test_control_pause.py`** — 45 checks over all of the above.

### Notes on the three axes

`level`, `speed` and `pattern` are different axes and must not be confused:

| command | axis | what it changes |
|---|---|---|
| `level N` | POWER | where the wave sits; the shape moves, it is not flattened |
| `speed N` | MA (character) | buzz ↔ thump; locked, so a sweep cannot undo it |
| `pattern NAME` | the wave itself | the driver's OWN waveform — **not** the box's `PA` slot |

**`pattern` is not the box's pattern.** On v2 firmware the box refuses pattern (`PA`)
writes over BLE entirely; its own slot is set by hand on the device and nothing in
this project changes it. `pattern` swaps the stream of `PW` values the driver sends.

### Fixed

- **A stale control command was obeyed by the next run.** The control file persists on
  disk, so a fresh driver read the last thing said to its *predecessor* and acted on
  it — a brand-new block began life already paused at zero. Commands older than the
  run are now ignored.
- **`pattern` was missing from the accepted-ack list**, so a successful wave swap
  exited 1. Exit codes are the contract callers check, so a good result must not
  look like a failure.
- **`k250_ble.find()` had a hard-coded 12 s discovery window.** The box only
  advertises while it is awake and parked on Options → Remote App Control, so it
  drops off the air a minute or two after a wake: a hard window loses the race
  whenever the wearer is still walking to the box, and the scene fails on discovery
  with everything else ready. Now overridable with `K250_FIND_TIMEOUT`.

## Earlier

See `git log`. `2.0.x` extracted the v2 protocol work (per-channel zero confirmation,
BLE reader re-sync, loopback binding and an Origin gate on the web bridge).
