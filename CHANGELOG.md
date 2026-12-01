# Changelog

What changed, and when. Versions are git tags — `v1.0`, `v2.0`, `v3.0` — so any older
version stays readable and runnable forever with `git checkout v1.0`. Nothing is
deleted or hidden: `main` is the current release, and the tags are the archive.

One exception, written up in v3.2.18 rather than passed over: the repository was
re-created to take personal detail out of the history that predates v3.2.16. That is the
only time anything has been removed from this project's record, and the fact that it
happened is part of the record.

---

## v4.1.2 — the operator skill covers heart-rate play

The engine has shipped heart-rate play since v3.9.0 — `hr_drive.py` monitors a BLE
heart-rate strap and `hr_modes.py` runs seven HR game modes — but the portable operator
skill (`agent-skill/`) never mentioned any of it, so an agent that loaded only the skill
would not know the box could be driven from a pulse. Docs-only.

- The skill's `description` now names **heart-rate monitoring and games**, and a short
  "Heart-rate play" section documents `hr_drive.py` (monitor / trace feeder / live driver)
  and `hr_modes.py` (the seven modes), the per-wearer strap address that is never
  hardcoded, and the rails: the limits file still binds, a stale trace holds **low**, and
  every mode rests at 1% with the link held.

## v4.1.1 — far smaller run logs

The box echoes `PW` on every keepalive, so a five-minute run wrote ~2,700
nearly-identical `STATE:` lines: a 50 KB log that was almost entirely repetition.
Measured: **~12,600 tokens** of log to convey a few dozen useful lines — the
biggest cost in driving this box from a small local model, paid *per block*.

`STATE:` output is now de-duplicated in **two lanes**, because the echoes
interleave (`{"PW": 45}`, `{"MA": 60}`, `{"PW": 45}`, `{"MA": 61}`, …). One
"did the line change?" test sees each message as a change from the other and
collapses nothing; separating **power** from **everything else** is what works.
Power gets its own lane and prints the instant it moves — including the `PW: 0`
that confirms a stop. A change is never suppressed; only repetition is, reported
as `(previous pw repeated xN)` rather than silently dropped. `flush_repeats()`
reports the counts at shutdown; `K250_STATE_RAW=1` restores the raw stream.

Measured on real captured notification streams, honestly by case:

| pattern | log, before | log, after |
|---|---|---|
| flat (no character sweep) | ~2,700 lines / **~12,600 tok** | ~12 lines / **~200 tok** |
| sweeping (`swell`, per 250 s) | ~188 lines | ~99 lines / **~483 tok** |

Measured over a full 10-minute sweeping block: **432 lines / ~2,288 tokens**. A
block's log therefore costs roughly **200–2,300 tokens instead of ~12,600** —
90–99% smaller depending on whether the wave is moving the character axis. The
flat case is the best case, not the rule.

---

## v4.1.0 — mid-scene control: zero without ending the session

**The problem.** The driver had exactly one way to drop power: **stop**, which killed
the run. That is right for *end this* and completely wrong for the beat between two
beats, where the point is to drop power to zero and bring it back **without** tearing
down the BLE link and the session. One button was doing two jobs, and the wrong one
was winning.

The box has exactly **one** BLE link and the running driver owns it, so a mid-scene
change cannot be a second BLE client — it has to be a *message* to the process that
already holds the link.

**Added** — `k250_control.py`, the control channel. It writes a command to
`control.json`; the driver's `watch_control()` task reads it, acts, and writes an
**ack tied to the seq that asked**. That tie is the whole point: it makes *"the driver
did it"* distinguishable from *"nobody was listening"*, and only one of those means the
box is at zero.

| command | axis | what it does |
|---|---|---|
| `zero` / `resume` | power | `PW=0` on every live channel, **link held**, run continues |
| `level N` | POWER | moves the wave's shape so its peak lands on N — the ceiling still clamps it |
| `speed N` / `--auto` | MA | locks the *character*; a sweeping wave can no longer undo it |
| `pattern NAME` | the wave | swaps the **driver's own** waveform mid-run |
| `kill` | — | zero **and** end the run |

`bin/k250-zero`, `k250-resume`, `k250-level`, `k250-speed`, `k250-pattern` wrap them.
`tests/test_control_pause.py` covers it (45 checks).

**`pattern` is not the box's pattern.** v2 firmware refuses pattern (`PA`) writes over
BLE entirely — its slot is set by hand on the device. `pattern` swaps the stream of
`PW` values the driver sends, which is ours.

**Fixed**

- **A stale control command was obeyed by the next run.** The control file persists on
  disk, so a fresh driver read the last thing said to its *predecessor* — a brand-new
  block began life already paused at zero. Commands older than the run are now ignored.
- **A successful `pattern` swap exited 1** (missing from the accepted-ack list). Exit
  codes are the contract callers check; a good result must not look like a failure.
- **Discovery had a hard-coded 12 s window** (`k250_ble.find`). The box only advertises
  awake *and* on Options → Remote App Control, so it drops off the air a minute after a
  wake: the fixed window loses the race whenever the wearer is still walking to the box,
  and the scene fails on discovery with everything else ready. Now `K250_FIND_TIMEOUT`.

**Scrubbed.** Operator paths and names were taken out of this project's history in the
same pass (`/home/user` → `/home/user`, the wearer's name removed, and every commit
re-authored to the project identity). Same reasoning as v3.2.18: this repository is
read by people who are not the person who wired the box.

## v4.0.2 — 2026-11-28

### Added — the held-link controller arrives (upstreamed from the bench)

The controller on the bench box had drifted 110 lines ahead of this repo. Upstreamed:

- **Every connection starts safe.** `hold_link` writes `PW=0` on connect — and on recovery —
  before anything else. Queued power is never replayed onto a fresh link.
- **The firmware wait is patient and re-asks.** `FV` is polled across the reader loop with
  `READ_ALL` re-sent every ~3 s up to 12 s, and a miss raises
  `READ TIMEOUT: no firmware field; not a version rejection` instead of the older single-shot
  read that could refuse a perfectly good box.
- **State is merged, not replaced.** `_write_state` keeps the owner's previous firmware/channel
  evidence when a partial notification arrives, so `/status` no longer blanks fields mid-run.
- **Probe parsing takes the last `BOX` line.** A probe that prints several lines no longer reads
  the wrong one; a present-but-addressless probe is still treated as not-present.

Covered by a new suite: `tests/test_ctl_ownership.py`.

### Fixed — the Windows stop no longer kills its own process listing

`k250_stop.py`'s PowerShell listing filtered on the command line alone. The `powershell` process
running that very query has `k250_play|k250_show` in *its own* command line, so it matched
itself — the stop tried to kill the query it had just run (`WinError 87`, "process already
exited"). It now also requires `$_.Name -match 'python'` and passes `-ErrorAction
SilentlyContinue`. This is the version the V2 bundle has carried all along; the engine root never
got it, so the v4.0.1 Windows ZIP shipped without it.

---

## v4.0.1 — 2026-11-28

### Fixed — a stop is CONFIRMED, and the BLE reader can no longer wedge

Two gaps an external review of the V2 skill (which bundles this engine) turned up in
code shared from here. Both are the same shape: a safety claim made from the wrong
witness.

**`k250_stop.py` called the box stopped because we had SENT the command.** It wrote
`PW=0` to every plugged channel, slept half a second, printed `STOPPED: … written`
and exited 0 — whether or not the box had answered. `PW` never appears in a read-all
(the box answers the read-all without it and only *echoes* PW when it is written), so
the only witness is that echo: a report FROM the box, not a report about ourselves.
The tool now clears `last`, re-sends the zero and waits for the echo, and exits 1
(UNCONFIRMED, with the physical power-off instruction) when none arrives. Re-sending
`PW=0` can never raise power, so retrying while we wait is safe.

**`k250_ble.py` could wedge on a malformed notification.** The reader appended every
packet to a buffer and cleared it only when the WHOLE buffer parsed — so one frame
that could never parse (junk on the wire, or a lost opening brace) sat in front of
every later frame: nothing parsed again and `last` froze at the last good state, with
the driver confidently reporting a box that had moved on. A silently stale reading is
the state the skill forbids acting on. `_take_object()` now re-syncs to the LAST `{`,
drops junk that holds no brace at all, caps the buffer so it cannot grow unbounded,
and returns the newest object when two arrive together. A frame merely split across
packets still just waits, as before.

Both are pinned by new suites. `tests/test_stop_confirm.py` drives the real `main()`
against a stub BLE client that echoes the write back (exit 0, "confirmed by the box"),
stays silent (exit 1, UNCONFIRMED) or answers a non-zero power (exit 1).
`tests/test_ble_resync.py` pins the buffer behaviour, including the junk-prefix case
that used to wedge the reader.

### Also — the routing suite was red against the shipped default

`tests/test_launcher_routing.py` drove a 20% run in AI mode, but the shipped
`limits.json` ceiling is 5%, so `_run_pattern` refused the run before it ever reached
the routing branch the suite exists to test. It passed on the bench — where the live
limits file sits far higher — and lied on a fresh clone, which is the failure mode
this repo keeps finding. It now lifts the ceiling for its own run (routing is its
subject; the limits contract is `test_launcher_limits.py`'s). The suite is green
again: 26 of 26.

---

## v3.9.0 — 2026-11-09

### Added — the `hr_follow` pattern: POWER *and* SPEED ride your heart rate

`k250_play.py` gains `hr_follow`, a pattern where **both output axes follow the
sampled heart rate** — not just power. As HR moves between a calm floor and a hard
ceiling it slides POWER (between the caller's base and peak) and SPEED/MA (between a
buzzy and a thumpy end) together. The **direction is the operator's choice**:

- `K250_HR_DIR=up` — effort escalates: HR up ⇒ power up, buzz faster (MA down)
- `K250_HR_DIR=down` — strain eases: HR up ⇒ power down, buzz slower (MA up)

Bands default to the values tuned live on the box (`K250_HR_LO` 105 → `K250_HR_HI`
140 bpm; both override-able). A **stale or missing HR holds at the calm end and never
escalates on silence** — the failsafe learned the hard way when a watch link dropped
mid-scene. Power clamps to the ceiling, MA to `ma_cap`.

It reads a heart-rate trace file the companion driver writes, because exactly one
process may hold the watch link and one may drive the box:

```bash
python hr_drive.py --trace ~/hr_trace.jsonl --feed-only      # stream HR, don't touch the box
K250_HR_TRACE=~/hr_trace.jsonl K250_HR_DIR=down \
  k250-scene hr_follow --base 20 --peak 60 --secs 600         # the pattern drives, following HR
```

`hr_drive.py` still offers its original standalone driver mode (raw PW creep/ease via
the held-link FIFO) and now also `--trace FILE` to emit `{"hr":N}` samples, and
`--feed-only` to stream HR without writing to the box (so it can't fight a pattern).
Its watch address resolves from `GARMIN_HR_ADDR` or `~/.config/k250/hr-watch.addr` and
refuses to run without one — never a hardcoded MAC. The existing `mirror` pattern
(beats *at* your heart rate) is now also listed under a **Heart rate** group on the
page alongside `hr_follow`.

### Fixed — scanning no longer dies with `org.bluez.Error.InProgress`

`k250_ble.py`, `ble_scan.py`, `k250_ctl.py` and `k250_status.py` now use the filtered
scan (`BleakScanner.find_device_by_filter`) instead of a fresh active `discover()`,
which reliably raises `org.bluez.Error.InProgress` when a previous scanner has not
released the adapter. `k250_status.py` also retries the find up to three times so a
cold-start miss straight after another scan becomes a real answer instead of a false
negative.

---

## v3.8.6 — 2026-10-24

### Changed — SECURITY.md says what the support level actually is

v3.8.5 pointed reporters at a contact address and promised a reply before publication.
Neither is true: this is a best-effort, one-person project with no security contact. The
file now says so plainly — open a public GitHub issue, expect no reply or timeline, and
the licence lets you fix it yourself. Docs-only.

---

## v3.8.5 — 2026-10-24

### Fixed — the bridge refuses control requests that did not come from your own local page

The launcher binds `127.0.0.1` only, which keeps the network out — but not the wearer's own
browser, which is on `127.0.0.1` too. A website open in another tab could POST to
`http://127.0.0.1:6969/run` with a `text/plain` body: browsers send that shape cross-site
**without a CORS preflight** ("simple request"), the bridge parsed the body as JSON regardless of
its type, and the box fired — `manual: true` meaning no ceiling — while the page never learned
whether it had worked (the response is opaque). A DNS-rebinding page (`evil.example` resolving to
`127.0.0.1`) got the same plus every GET. Confirmed against the live bridge before fixing.

Now, on every POST: `Content-Type` must be `application/json` (so a cross-site attempt must
preflight, and the preflight only passes for an origin the bridge echoes), an `Origin` that is
not `null` (a `file://` page), `127.0.0.1`, `localhost` or `[::1]` is refused outright, and on
every route a `Host` header that is not the bridge's own name is refused. Refusals are 403 and
never reach the engine. The page's own requests already carried `application/json`, so nothing
about normal use changes; a hand-written `curl` now needs `-H 'Content-Type: application/json'`
(the documented examples always had it). `tests/test_bridge_origin.py` runs a real
`ThreadingHTTPServer` on an ephemeral port with the engine stubbed, covers the allowed shapes and
every refused one, and was mutation-tested (gate removed → 8 checks red).

`/run` now answers 400 to a non-numeric `level`/`secs` instead of a traceback, matching `/run-stim`.

### Removed — reverse-engineering scratch out of the public tree

`beautify.py`, `extract.py`, `fetch_missing.py`, `fw_analyze.py`, `headers.txt` (a curl header
dump of the vendor site), `scan_connect.py`, `vesc_probe.py`, `k250_read.py`, `k250_watch.py`.
All September bench scratch superseded by the real tools; `FINDINGS.md` §6 already described them
as not in this repo. They remain in the history under earlier tags.

### Added

- `SECURITY.md` — how to report a safety/security problem, and what counts as one.
- `tests/run_all.sh` — runs every suite as the scripts they are and prints one verdict
  (`unittest discover` never worked on them; nothing said so).

---

## v3.8.4 — 2026-10-23

### Fixed — the launcher clears a stale BlueZ link to the box after every run

A run that ends abnormally (killed, crashed, or a stop that could not reach the box)
can leave BlueZ holding a phantom connection. The box stops advertising while connected,
so that stale link keeps it silent until cleared — which previously meant a manual
`bluetoothctl disconnect` before the next run. The launcher now does it automatically:
after the post-run zeroing, it finds any connected `Kx250` by name (the box's address is a
random static LE address that changes on power-cycle) and disconnects it. Safe when nothing
is connected — it just finds nothing.

Verified live: a SIGKILL'd process left the box silent and `Connected` in BlueZ; the
cleanup cleared the link and the box re-advertised on its own. Guarded by
`tests/test_stale_link_cleanup.py` (mocked `bluetoothctl`).

---

## v3.8.3 — 2026-10-23

### Fixed — imported stims ignored per-channel caps; a stop could land one event gap late

Two bugs reported by an external user who built a Windows desktop app on top of the repo
(full write-up in `FINDINGS.md` §8), both verified against source and guarded by a new
test (`tests/test_stim_play_fixes.py`, fake box, no radio):

- **`k250_stim_play.run()` computed `a.channel_caps` from the limits file but never handed
  it to the `Player`** — so an imported stim ran with per-channel caps silently off. The
  engine's own `k250_play.py` main() did the assignment; the stim launcher now does the
  same, so `cap_for()` clamps imported stims exactly as it clamps patterns.
- **The stim runner's `await asyncio.sleep(dt)` between events meant a stop landed only on
  the next write** — up to one event gap late. The loop now re-checks the stop flag right
  after the sleep, before the write, so a stop set mid-gap lands immediately instead of
  after one more frame. (The box holds power with no dead-man timer, so a late stop is a
  real safety gap.)

The new test fails on the unfixed code (cap ignored → writes to 37% past a 30% cap; a write
lands after the stop flag is set) and passes on the fixed code (writes clamp to 30%; zero
writes after the stop). Full suite green.

---

## v3.8.2 — 2026-10-22

### Changed — agent-skill: document how to recover a box that won't advertise after a drop

Docs-only. The portable `agent-skill/SKILL.md` (the copy agents load from a clone) now
carries the recovery procedure verified live on 2026-10-22:

- The box **stops advertising while connected**, so after a mid-session drop it won't
  re-advertise on its own.
- Recovery order, cheapest first: (1) `bluetoothctl disconnect <addr>` to clear the stale
  link on OUR side (a killed controller leaves BlueZ holding a phantom connection that
  keeps the box silent — check `bluetoothctl devices Connected` before blaming the box);
  (2) if that fails, power-cycle the box or toggle BLE mode off/on.
- A drop mid-session is **not reliably recoverable by software** — treat it as "run over,
  use the physical kill switch," and use the connect-time signal warning (≤ -80 dBm) to
  catch fragility before the drop.

No engine, behaviour, limits or test change — the running tools are identical to v3.8.1.

---

## v3.8.1 — 2026-10-22

### Changed — drop the mid-session signal ladder; report battery + signal at connect

Live testing (2026-10-22) proved the box **stops advertising while connected**, so a
mid-session drop cannot be reliably re-found — the reconnect loop structurally can't
see a silent box. Rather than promise a reconnect that can't work, this release is
honest about it:

- **Removed the mid-session RSSI sampler and the warn/cutoff ladder** (`k250_signal.py`
  deleted). The box doesn't advertise while connected, so there's no live signal to
  act on mid-session.
- **Connect-time reporting instead:** on initial connection the controller logs the
  box's **battery** (`battery: N%`) and **signal strength** (`signal: N dBm -- good`,
  or a loud `WEAK SIGNAL` warning at ≤ -80 dBm: "Connection may be flaky; if it drops
  it may not be re-findable"). That's the honest, useful tell — it warns *before* a
  drop instead of pretending to recover after one.
- **Probe reads RSSI from `AdvertisementData`** (`discover(return_adv=True)`), not the
  `BLEDevice` — the device object's `.rssi` is often None on this box, the
  advertisement's is always populated.
- **Reconnect kept but scoped honestly:** the subprocess probe + 10s backoff + serve-loop
  guard remain (they help when the box re-advertises), but the message no longer implies
  a drop is recoverable. A drop mid-session means "use the physical kill switch."

---

## v3.8.0 — 2026-10-22

### Added — held-link reconnect, weak-signal flag + mid-session signal ladder, and a patient firmware read

The big one: the held-link controller (`k250_ctl.py`) no longer dies when the box drops
mid-session, and it now watches the RF link, not just the box's own state.

- **Reconnect that actually reconnects.** A dropped link is re-probed from a **fresh
  subprocess** (the controller's own long-lived in-process `find()` was seen to miss an
  advertising box after a hard drop — live regression, 2026-10-22), with a backoff that
  grows to a 10s cap so a returning box is grabbed fast and a truly-gone one isn't
  hammered. The controller only exits on `quit`. A serve-loop error now zeroes the box
  via a fresh `k250-stop` instead of dying and leaving it energised.
- **Weak-signal flag at connect.** The probe reports the box's RSSI; a connect at or
  below -75 dBm logs a loud `WEAK SIGNAL` warning — the early RF tell the box's own
  JSON (battery/pattern) cannot give.
- **Mid-session signal ladder (C2).** A sidecar sampler (`k250_signal.py`) passively
  scans the box's RSSI every ~2s (it never connects, so it can't wedge the held link)
  and writes `signal.state`. The controller applies a ladder each tick: **warn at -77
  dBm** (keep playing, fragile), **cutoff at -82 dBm** (cancel the run and zero the box
  *while the link is still alive* — past ~-85 a drop means we can't zero on exit, so
  this catches it coming, not after). An unknown reading never cuts.
- **Patient firmware read.** The FV wait is now 12s and re-asks the box every ~3s
  instead of one silent 6s wait. A too-short single-shot timeout refused a perfectly
  good box, and a user on 2.009 read that as "the bot won't work with my firmware" —
  it was a read timeout, not a version problem. Any 2.x is supported; only an unknown
  *major* is refused, and that is a safety refusal, not a version gate. Same fix in
  `k250_stim_play.py`.
- **Bug fixes found while wiring it up:** the reconnect probe and sampler were matching
  the box by the codec's placeholder address (which never matches a real device) — both
  now match by name (`Kx250`), the durable identity (the box's address changes on
  power-cycle). `k250_stim_play.py` and `k250_signal.py` added to the sync whitelist so
  they ship with future syncs. `agent-skill/SKILL.md` updated to match the v2 pattern
  guidance (Stroke preferred, Intense fallback).

---

## v3.7.5 — 2026-10-22

### Changed — v2 firmware's recommended box pattern is `Stroke` (with `Intense` as the fallback); v1 stays `Manual`

Docs- and log-message-only. No engine behaviour, limits value or test changed — but the
"which pattern do I set on the box" guidance was pointing at the wrong slot for v2.

- **README (Firmware section):** on `v2.00.08b` set the box to **`Stroke`** (the deliberate
  hand-stroking built-in generator, the preferred option), with **`Intense`** as the second
  choice; on `v1.08` keep **`Manual`** (the best option there, since nothing competes with a
  manual). The note explaining *why* was reworked so it no longer implies leaving v2 off
  `Manual` is a mistake — on v2 the box is on its own generator no matter what (the repo
  cannot write the slot there), so the question is which generator to start from.
- **`k250_play.py`** — the runtime log line on v2 now says the pattern is set on the box by
  hand to `Stroke` (with `Intense` as fallback) instead of `Intense`. Comment/print only.
- Adds the limits-page screenshot that has been in `web/images/` since October to the README.

---

## v3.7.4 — 2026-10-14

### Added — `tools/publish.py`, the release-ritual helper that builds and attaches the Windows ZIP

Releases were shipping asset-less: the last portable ZIP attached to any release was
**v3.3.3**, and everything after (v3.3.4, v3.7.2, v3.7.3) had none. The old helper
(`bench/gh_publish.py`) was pruned with its folder, so the ritual silently lost its asset
step. `tools/publish.py` is the replacement, kept **in the repo** so it cannot vanish again:

- **`tools/publish.py`** (or `--tag v3.X.Y`) builds `k250-forge-windows-<tag>.zip` from
  `git archive` **at the tag** (not a fresh clone of main, which could ship code newer than
  the release it is attached to) plus the one-click launcher files when they exist there,
  and attaches it to that tag's GitHub release (creating it if missing).
- **Idempotent**: skips if the asset is already attached (`--force` rebuilds + re-uploads);
  re-running after a manual publish never duplicates.
- **Ships nothing stale**: a byte-for-byte check compares the installers and engine inside
  the zip against the tag and refuses to publish on any mismatch.
- Needs `GH_TOKEN`/`GITHUB_TOKEN` in the environment (a file, never in chat); the wrapper
  `~/.hermes/scripts/k250-publish` loads it from `~/.hermes/.env`.

No engine, behaviour, test or limits-value change — the running tools are identical to
v3.7.3; this is the ritual plumbing that puts a download on every release again.

---

## v3.7.3 — 2026-10-14

### Changed — the README states the firmware status honestly

- The Status section claimed **"the whole repo is verified on `v1.08`; `v2.00.08b` is untested and
  expected to need work."** That had been stale since the firmware-2 work landed — the bench box runs
  `2.00.08b` and is driven by this repo exactly like `v1.08` (the engine maps both axes from the
  firmware the box reports), and firmware-2 behaviour was verified by echo on the real box. The line
  is corrected to say both shipped firmwares are supported and verified on real hardware.
- The opening line now credits both fixtures (`v1.08`, and `v2.00.08b` after the bench box was
  updated) that everything here was measured against.
- Docs only: no engine, tool, test or limits-value change.

---

## v3.7.2 — 2026-10-08

### Fixed (SAFETY) — an unreadable firmware drove the box at FULL power

- **What happened:** a run asked for 24% and the box was driven at 100. The ceiling was not at
  fault -- it was enforced correctly (64). The engine reads the box's firmware to learn its units:
  `PW` is a percent x100 on v1 and the percent itself on v2. That run's startup read came back
  `{}` -- the box can send an early partial reply -- and the wait loop was `while k.last is None`,
  which `{}` satisfies. So it stopped waiting, never saw `FV`, and the scale fell back to v1's
  x100: 24% written as 2400, and the box pins that to its top. `last` reported `FV: 2.00.08b`
  moments later -- the firmware was knowable, it was simply asked too early.
- **The default failed OPEN, which is the wrong direction for a device on a body.** An unknown
  firmware now takes the SMALLER units (percent x1, MA apex 100): an under-drive is harmless, an
  over-drive is not. v1 is listed explicitly so "known v1" and "unknown firmware" stay distinct.
- **The drivers refuse to drive at all when the firmware is unknown**, instead of guessing its
  units -- in both the pattern path and the stim path. `k250_play.py` and `k250_stim_play.py`.
- **The startup read waits for `FV`**, not merely for a reply, up to 6 s.
- **The `axes` log line is now unconditional.** It was gated on `pw_scale != 100`, which made the
  one dangerous case -- scale unknown and defaulted -- the only silent one. Silence must never be
  what a bad scale looks like.
- Verified on the box: the same `Tide` that chose 24% and drove 100 now echoes `PW 10` for a 10%
  request, through both the CLI and the page, with the axes line logged every time.
- `tests/test_failsafe_axes.py` (54 checks) pins the safe direction and is mutation-proven to fail
  if the old default returns. Three checks in `test_firmware_axes.py` had asserted the old v1
  fallback and labelled it "fails safe" -- corrected, because on v2 hardware it is the opposite.

---

## v3.7.1 — 2026-10-07

### Fixed — the stop raced itself

- Two paths zero the box: the `/stop` handler, and the automatic zero when a run ends by itself. Both
  shell out to the stop tool, and the box allows **one connection at a time** — so when they overlapped,
  one failed and reported *"the stop tool could NOT reach the box, it may still be energised"* for a box
  that was already at zero. A false alarm on the one message that must never cry wolf.
- They are now serialised behind a lock and deduped within 5 s, so a redundant second run is skipped
  instead of colliding. `_stop()` also **waits for the engine to release the link** (the engine needs
  ~2-3 s to catch the signal, zero, and let go) and records its own result, so `/status` reports the stop
  that just happened rather than whatever the last automatic zero said.
- Verified end to end through the page: a 15 % run echoes `PW 15`, a mid-run stop lands, the box ends at
  `PW 0`, `last_zero` reports ok, and no engine is left behind.

### Changed — the held link is reverted: a fresh connection per run is the default again

- v3.7.0's persistent controller was ~100x faster (0.06 s against ~7 s) but it coupled every run to one
  long-lived process. When its BLE link dropped, the **process died on an unhandled disconnect** — the
  bridge silently fell back to spawning, and a stop could not reach the box. Faster is not worth that on
  a path that energises a person.
- The bridge no longer routes `/run`, `/run-stim` or `/stop` through the controller. It spawns a fresh
  engine per run, as before: boring, and reliable. Reconnecting per run also means nothing has to stay
  healthy for a stop to land.
- `k250_ctl.py` remains as a standalone tool for manual held-link work (its run/stop capability and a
  fix for the crash-on-disconnect are kept), but nothing in the page's path depends on it.

### Kept from v3.7.0 — the parts that are independent of the controller

- **`_stop()` checks the stop tool's exit code** and reports the failure instead of claiming "stopped".
  This proved itself within the hour: on a sleeping box it said
  `STOP FAILED: box not reachable — IT MAY STILL BE ENERGISED!` where the old code would have said
  "stopped" and meant nothing.
- **`Player.w()` refuses to raise power once a run is stopped**, so a write already in flight cannot land
  after a stop's zero and re-energise the box.
- The controller's runtime files stay **out of the checkout**, with the portability guards that keep a
  named pipe from breaking a clone's test suite.

 — 2026-10-07

### Added — one persistent link, so a run starts in 0.06s instead of ~7s

- A fresh BLE connection costs **~5.7 s** on this box (measured); every frame after it costs **~0.05 s**.
  Spawning a process per click was paying the connect cost for every run — and the state reads that
  looked like the culprit were 50 ms all along.
- `k250_ctl.py` now HOLDS the link open and runs patterns and stims on it (`run {...}`, `stop`, plus the
  raw-frame commands it already had). Measured: **FIFO write -> playing: 0.06 s.** The connect is paid
  once, when the controller starts.
- The bridge routes `/run`, `/run-stim` and `/stop` through the controller whenever one holds the link,
  and falls back to the spawn path when none does — so nothing depends on it being up.
- `/status` still works while the link is held: the controller publishes the box's state and what it is
  running, because nothing else can connect to ask it.

### Fixed — three that would have bitten later

- **`stop` did not reliably stop.** Setting the engine's stop flag only *asks* a pattern to end, and not
  every pattern checks it in every loop — a stop left the box running. Stop now flags, cancels the job,
  and **zeroes directly from the controller**, so it never depends on the pattern's cooperation.
- **A stopped run could still re-energise the box.** A power write already in flight could land *after*
  the stop's zero. `Player.w()` now refuses to raise power once stopped (zero writes still pass), closing
  that window at the source rather than racing it.
- **`_stop()` reported success it had not achieved** — it ignored the stop tool's exit code, so a box it
  could not reach still reported "stopped". It now reports the failure and says the box may be energised.

### Changed — the controller's runtime files moved out of the checkout

- `ctl.fifo` lived in the repo root, and **a named pipe in a source tree makes `shutil.copytree` fail** —
  so merely *running* the controller broke the test suite. FIFO, pid and state now live in
  `~/.cache/k250/` via `k250_codec.runtime_dir()`.
- `test_portability.py` gained two checks: runtime state must sit outside the checkout, and there must be
  no named pipes inside it. The pipe check was mutation-tested — it goes red on an injected FIFO.

 — 2026-10-07

### Fixed — every click spent two BLE round trips on a write that cannot work

- Before each run the engine read the pattern slot and wrote it back, on every firmware. On `2.x` that
  write is refused outright, so it was two wasted round trips — each waiting on the box for up to a 3 s
  timeout — plus a log line announcing a change that never happened (`set channels [1] to 'Manual'`).
  It is now gated on the firmware (`pa_writable_for`), so `2.x` skips the attempt and says what is
  actually true: the pattern is set on the box by hand.
- Measured on a real click: process spawn and imports cost **0.2 s**; everything else is BLE handshake,
  dominated by the box's own `READ_ALL` reply latency (**2.4 s**). The remaining delay is the radio, not
  the code.
- Deliberately NOT changed: the device scan is a filter scan that returns in **0.3 s**, and the box's
  address is random-static — it changes on power-cycle — so pinning a remembered address would often be
  stale and cost more than it saves. The scan stays.

 — 2026-10-07

### Changed — the pattern is set on the box, by hand

- **`2.x` refuses every `PA` (pattern slot) write**, so the tools can no longer choose the pattern —
  they shape whatever the box is running. The README and the agent skill now say so, with the step
  spelled out: **set it on the box before driving — `Intense` on `2.x`, `Manual` on `1.08`.**
- This is not cosmetic. Left on one of the box's own generators (`Rhythm` or any other built-in), the
  box's waveform runs and the level set from the page is laid **on top of** it rather than being the
  whole signal, so the number on the page is not the number felt. On the manual slot, what you ask for
  is what you get.

### Fixed — the bridge named a looser ceiling than the channel's

- `_power_ceiling()` reported the global `power.max_percent` and ignored a tighter per-channel cap, so
  a request between the two was accepted and then clamped silently by the engine — the reply named a
  level the box never received. It now resolves the way the engine does, per allowed channel, so a
  refusal names the figure that actually applies. **A ceiling is a bound, not a target**, and the
  number reported must be the number enforced.

### Changed — the shipped defaults are 5 % again

- `limits.json` ships at the conservative default: `max_percent` 5, `default_percent` 5, channel 1
  inheriting the global. Any figures from a working session belong to the wearer and are not shipped.

### Added — firmware-boundary probes

- `probe_ma_axis.py`, `probe_pw_axis.py`, `probe_set_pattern.py` and `probe_bench_drive.py`: map what a
  given firmware accepts on the frequency and power axes, test whether the pattern slot is writable,
  and drive a level with a choreographed frequency routine. Run them after a firmware change.

 — 2026-10-07

### Fixed — the frequency axis was dead on firmware 2.x

- The bench box now runs `2.00.08b`, and its **MA (frequency) axis is 0-100, not 0-10000.** Anything
  above the new top comes straight back as 100 — measured on the box by echo, where `MA 150` and
  `MA 2500` both return `100`. The engine's patterns are written against the 0-10000 axis, so **every
  MA write landed on the ceiling** and the frequency axis never moved: power worked, character did
  not. That was the entire symptom.
- The engine now takes the apex from the firmware the box reports (`ma_box_max_for(FV)`, carried as
  `Player.ma_out_max`) and maps its axis onto it. **v1.08 is untouched** — with no known shorter axis
  the values go out raw, exactly as before. **No pattern changed:** every one writes `pl.ma_top * u`,
  so a single knob moves the whole axis. Applies to `k250_play.py` and `k250_stim_play.py` alike,
  since they share the engine.
- `tests/test_ma_axis.py` guards it, including an assertion that the *unmapped* axis lands above the
  box's apex — so the test fails if the bug it fixes ever comes back.

### Fixed — the power axis was sending percent x100 to a box that wants percent

- v1.08 wanted `PW` as percent x100 (5 % -> `500`). **v2 takes the percent itself.** Measured on the
  box by echo: v2 accepts 1/3/5/10/20/25/30 verbatim, and `500` comes back as `100`. So an unmapped
  5 % run did not mean 5 % on v2 — it hit the box's top. **The page said 5 % while the box was driven
  at its maximum**, which is why a 5 % run felt like more than 5 %.
- Both axes now come from one firmware table (`FW_AXES`): `ma_box_max_for(FV)` for the MA apex and
  `pw_scale_for(FV)` for the power multiplier, applied where power is written. v1 behaviour is
  unchanged, and a wrong guess in this direction fails as an under-drive, not an over-drive.
- Verified end-to-end: an engine run at 5 % logs `PW = percent x1` and the box echoes **5**.

### Added — `probe_ma_axis.py`

- A cheap firmware check: sweeps MA values and prints what was sent against what the box echoed, so a
  rescaled axis shows up in a single pass. Run it after any firmware update.

### Known, NOT yet fixed — v2 refuses the `PA` (pattern) write

- On v1.08 the engine took a channel off the box's own generator by writing `PA` = `Manual`. **v2
  ignores every `PA` write** — seven frame shapes tried (blanks, a single-element list, spaces, a
  plain string, `Manual`, `GP`, all-identical, and again with the channel selected first) and the box
  reports its own pattern throughout, while `AC`, `PW` and `MA` writes all latch in the same session.
- So on v2 a channel keeps the box's own generator, that generator sets its own power — the box
  emitted `PW: 100` about once a second during a run set to 5 % — and our writes stack on top of a
  waveform we do not own. **Treat the level we set as a floor we assert, not a ceiling on what the
  box does.**
- `prepare_channels()` still does not verify its write, so this fails silently. Documented plainly
  rather than papered over.

 — 2026-10-07

### Removed

- Four entries in `LABEL_OVERRIDES` named stims the catalogue can no longer build, so
  those labels were unreachable: `maxVolumeCalibration` and `lightPleasureCalibration`
  (the Calibration group is gone), and `minIntensity` and `waterfall2BMediumLowFreq` (both
  dropped by the duplicate-signal check, in favour of Continuous light and Milking feeling
  respectively). The overrides went with the entries.
- The rendered catalogue is unchanged: the built list was fingerprinted before and after
  and came back identical (154 keys, same names, same order). Every remaining override is
  reachable — there is now a check that fail-able labels do not sit in the file.

 — 2026-10-07

### Added — one entry point for everything

- **`k250-play <key>`** — a single tool for both kinds of thing. The key may be an engine
  pattern name (`tide`, `crawl`), an imported stim key (`edge/edge_pulse_ease`), or the
  label the page shows (`Intro 6`, `Sine swell · slow`). An **ambiguous key is refused
  with the candidates** rather than silently guessed, and an unknown one says so.
- **`k250-play --list`** — every key in one list, grouped, each marked `pattern` or `stim`.
- It is a dispatcher, never a bypass: patterns hand off to `k250-scene` and stims to
  `k250_stim_play.py`, so the ceiling, the frequency cap, the slew limiter, the session
  accounting and the wearer-only override lock are the same ones those tools already
  enforce.

### Added — a Stop button beside Random

- The picker is long, so the panic button should never be a scroll away. A second **Stop**
  now sits next to **Random** at the top of the grid. Both run the identical handler, so
  neither can drift from the other.

### Added — the patterns the page was hiding

- The catalogue carried 60 of the engine's 64 patterns. **`crawl` and `pain_edge` are now
  offered.** `creep` is not: `crawl` is its own documented redo (its docstring calls it
  "the honest redo of creep"), so the superseded original stays callable by name but is no
  longer listed alongside its replacement.

### Removed — the Calibration group

- The Calibration panel is gone from the picker, with all four of its entries: `map`,
  `flat`, and the two calibration stims. Calibration is a setup task, not a scene, and it
  does not belong in the list you reach for mid-session.
- `map` and `flat` are still engine patterns and still runnable by name (`k250-play flat`);
  they are simply no longer offered on the page.

### Changed — the engine's own patterns read as words

- Engine patterns are displayed with spaces and a capital instead of their raw key —
  *Light pulse*, *Teasing stutter*, *Sweep hold zero*. **The key is unchanged**
  (`light_pulse`, `sweep_hold_zero`): that is still what you type, what the README
  documents, and what `k250-play` matches first.

### Changed — de-duplicated by what a stim plays, not by what it is called

- A name that appeared twice was already dropped. Now any stim whose **playable timeline
  is identical** to one already kept is dropped as well, so differently-named clones of a
  single signal collapse into one entry. The imported side went from 103 keys to 95:
  nothing reachable before is unreachable now — it simply is not offered twice.
- Where two identical stims carried different names, the better name wins; that choice is
  written down in `KEEP_NAMES` rather than left to dictionary order.

### Changed — names that said nothing now say something

- **`Volume …` → `… swell …`** (`volume` is the source's word for amplitude): *Sine
  swell · fast / medium / slow*, *Squeeze swell · 2B …*, *Frustration sine swell*, *Max
  amplitude calibration*.
- **`Intro 1`–`7`** were seven identical labels differing only by a digit. They are a
  descending-frequency staircase, so each now carries its own figure: *Intro 1 · 600 Hz*
  … *Intro 7 · 150 Hz*.
- **`Orgasmic (unsync) old` / `old2`** → *Orgasmic (unsynced) · 1500 Hz / 700 Hz / 500 Hz*.
- **`T&D n` → `Tease & deny n`**; `(unsync)` and `(unsynced)` are now one spelling; the
  `2 strong 1 light` set numbers 1–3 instead of 1, 2, 4.
- These labels are **measured from each stim's own data** when the catalogue is built, so
  they cannot drift out of step with the signal they describe.

### Added — a test for the catalogue

- `tests/test_stim_catalog.py` guards the lot: no two keys share a label, no two keys play
  the identical signal, every offered key resolves to something runnable, the Intro
  staircase is whole, and key resolution finds each kind of key — and refuses to guess.

---

## v3.4.0 — 2026-10-07

### Added — Manual / AI modes, and the page shows only one at a time

- **A Mode switch** at the top of the page. **Manual** is you driving — `limits.json` is out of the
  loop for these runs, and you are the limit. **AI** is the contract applying — the limits are
  enforced, and a level above the ceiling is *refused* rather than silently overridden. Section 2
  (AI limits) and section 3 (Manual drive) never show together, so the two cannot be mixed up.
- **Click-to-play.** There is no Run button any more: clicking a pattern or a stim plays it immediately
  at the chosen level, and it **loops until the Duration is up**. Clicking another stops the current
  run and starts the new one. Stop stays one click. The hard-stops acknowledgement is still required,
  and a level of 0 plays nothing.
- **A BLE device picker.** A Devices card scans and lists only the e-stim devices it recognises, and
  the picked device decides where a run goes — there is no manual K250/Coyote choice. It is
  read-only: it finds, it does not connect; the run holds the radio.
- **An imported stim catalogue.** A local stim library can be converted to the box's (frequency,
  intensity) axes, or written to a Coyote V3 as its native 20-byte `B0` frames. Imported stims sit in
  the same categories as the built-in patterns, de-duplicated, with readable names. **The library data
  itself is not in this repository** — on a fresh clone the feature is simply empty, by design.
- **Coyote V3 output is written but UNVERIFIED.** It has never been run against real hardware. Treat
  it as untested until it has been.

### Added — the page wears the brand

- The page now uses the shared forge palette, the self-hosted faces (Inter / Space Grotesk / JetBrains
  Mono), the monogram mark and the neon rule. The fonts and the mark are served by the bridge's
  `/static` route out of `web/`.

### Changed — one limits file, and it ships at 5 %

- **`limits.local.json` is retired; `limits.json` is the one contract.** The engine, the wrapper and
  the launcher all resolve the same file, and every page-driven run is launched with
  `--limits <that path>` — so what the page shows and writes is exactly what clamps the run. A legacy
  local file is honoured only when `limits.json` is missing. `install.sh` and `install.ps1` no longer
  create one.
- **The shipped defaults are deliberately low: 5 % for everyone.** The ceiling, the AI start figure and
  channel 1 all sit at 5 % out of the box, so nothing starts high by accident. Raise them only on an
  explicit, spoken request from the wearer.
- **The Manual level now starts at the file's `default_percent`** instead of a hardcoded number, so the
  page opens at the wearer's own starting figure rather than above it.

### Fixed

- **The page read a different limits file than the engine enforced.** The page read and wrote
  `limits.json` while the engine preferred `limits.local.json`, so an Apply could edit a file that
  nothing enforced. Both now resolve the same file.
- **Limits backups were misnamed.** Every backup was written as `limits.json.bak-*` regardless of which
  file was actually written. They are named after the real file now.
- **A per-channel `null` displayed the wrong value.** The file stores `null` to mean "inherit the global
  limit"; the page left the slider on its markup default instead of showing the value that applies.

---

## v3.3.4 — 2026-09-18

### Added — the page is gated behind the acknowledgement, and channels 2-4 are off

- **Everything below the hardware kill switch is hidden until the hard-stops acknowledgement is
  ticked.** The kill switch is hardware — it works with no software in the loop — so it is the last
  thing on the page that stays visible while the rest waits for you to confirm you have read the hard
  stops this time. Unticked on every load, on purpose; the prompt says so.
- **Channels 2, 3 and 4 are disabled and pinned at 0** — `channels.allowed: [1]`, per-channel power
  `0` — and **their sliders are gone from the page**: the rows still render, as readouts reading
  `0% (disabled)` / `off`. Channel 1 keeps its three controls, and the AI power ceiling keeps its own.
  The page writes disabled channels as power 0 with frequency/slew `null`, which is what the shipped
  `limits.json` now says, so page and engine agree.

### Fixed — a disabled channel could have dragged the ceiling to 0

The page derived its written ceiling with `Math.min()` across all four channel sliders. With 2-4
disabled at 0 that would have generated a **0% ceiling** — the same shape of bug as the old
min-of-sliders ceiling, arriving from the other direction. The ceiling now comes from the ceiling
control, and the frequency/slew minimums only consider *enabled* channels. Verified: with ch1 at 40
and the ceiling at 25, the generated file says ceiling 25 / ch1 40 / ch2-4 0.

### Fixed — two acknowledgement handlers doing one job

The page had an ack listener that collapsed the hard-stop list and unlocked Run, and this release
added a second for the gate. In a browser both fire; in the form suite's DOM stub only the last one
survives, so the test caught what a reader would not. They are now one handler.

### Tests

`tests/test_limits_form.py`: the "4x3 channel controls" assertion became "channel 1 is the only
channel with controls", plus checks that 2-4 have no sliders, that they still render as readouts, that
the generated file pins them at 0, that the shipped `limits.json` disables them, that the region below
the kill switch ships hidden with the gate wired to the acknowledgement, and that there is exactly one
ack handler (the two-handler bug above).

---

## v3.3.3 — 2026-09-18

### Breaking — the engine now drives ONLY channel 1. Channels 2–4 are disabled.

A two-channel drive went wrong on 2026-09-18: channel 2 received far more than
intended while channel 1 was the level that had been tuned. The engine had
per-channel caps and honored them, but a pattern's `base`/`peak` frame was channel
1's — channel 2 rode its *own* cap while the waveform software scaled to channel
1's figure, and the result was a lot more on channel 2 than expected. That behaviour
is gone until it is genuinely understood and re-derived.

- **`Player.w()` never selects a second channel.** The rotation branch is deleted; the
  engine always writes channel 1 only. This is a hard guard in the engine — the last
  line of defence — so it holds on every path: the bash wrapper, the direct Windows
  `python k250_play.py` route, and the loopback launcher page.
- **`detect_channels()` and `prepare_channels()` report channel 1 regardless of `CA`.**
  A channel the box says is plugged in no longer gets driven just because it's live.
  The per-channel caps map still exists and is still enforced, but channel 1 is the only
  channel that receives power.
- **New test guards the contract:** `tests/test_two_channel_power.py` asserts the engine
  never selects or powers a second channel, even when `CA` reports two live and a caps
  map raises channel 2's ceiling. Running it with a box plugged into 2+ channels now
  drives only the channel 1 output.

If multi-channel is re-derived and re-enabled later, it must land with its own
channel-relative power frame (so channel N is tuned to channel N's placement, not a copy
of channel 1's), its own test that fires on every platform, and an explicit human go.

---

## v3.3.2 — 2026-09-18

### Changed — the idle path got cheap, and the working copy got a drift check

Everything here was measured before it was changed, on the bench, with the numbers below.

- **The session timer no longer spawns a process.** The page polls `/status` every two seconds, and
  each poll ran `k250_session.py show --json`: one interpreter, 38 ms, thirty a minute, for two file
  reads. The bridge now imports the same module in-process — the same code the engine enforces, so the
  timer still cannot disagree with reality. Measured: **`/status` 49.5 ms → 1.7 ms**, process spawns
  **30/min → 0**.
- **The pattern list is computed once and cached.** It re-imported the engine on every call (~100 ms,
  measured); the library cannot change while the bridge runs. Measured: **`/patterns` 100.6 ms →
  16.0 ms** (first call), ~0 after. The page never used it; other callers did.
- **bleak is imported inside the functions that touch the radio**, so read-only paths (`--list`,
  `--limits-show`, a status read with no box present) stop paying for it. Honest note: the saving is
  smaller than the import cost suggests (~10 ms end to end) — what actually dominates those commands
  is the interpreter start and `asyncio`, both of which the architecture needs. The change is still
  correct; it just is not the 75 ms it looked like.
- **Backups are pruned to the newest 10** (`_prune_backups`). One was written per Apply, forever: 32
  files, 165 KB, every one indistinguishable to a human scanning a folder.
- **Five unused imports removed** (each appeared only on its import line, verified): `CHR` in
  `k250_play.py`, `CHR` + `READ_ALL` in `k250_stop.py`, `json` + `READ_ALL` in `k250_status.py`.
- **The wrapper and the engine now derive the limits file in one place.** The two copies had each
  accumulated a different fix: the repo's `DEFAULT_LIMITS` derivation (which had fixed a real
  two-ceilings-on-one-run bug where `K250_DIR` made the wrapper enforce `limits.json` while the engine
  read `limits.local.json`) was missing from the working copy. Merged; the wrapper still forwards no
  override, which is the point of it.
- **New: `tools/k250-drift`.** The working copy and the repo are two copies kept in step by hand, which
  is how they drift — that is what surfaced the wrapper divergence above. Run it before shipping; exit
  1 names the files that differ.
- **Three new regression guards** in `tests/test_launcher_limits.py`: the session read spawns nothing and
  still carries the enforcing numbers, the pattern list spawns the engine exactly once, and the prune
  keeps the newest 10 while the newest survives.

Not changed, and why: the engine's startup reads were left alone (merging two round trips saves ~0.07 s
and the ordering is pinned by tests), and the wrapper's ledger calls were left at two per run (~0.04 s
each, and one of them happens after the run by definition). Both are measured, not skipped.

---

## v3.3.1 — 2026-09-18

### Changed — one line of the findings doc named the author's workstation

`FINDINGS.md` described the device as attached to a specific machine model. It now says the bench
machine. Docs only: no engine, tool, test or limits-value change.

---

## v3.3.0 — 2026-09-18

### Added — the limits page can act, not just generate (`k250_launcher.py`, `k250-launcher`)

The page has always generated a `limits.json` for you to save by hand. It now talks to a small
loopback-only bridge, which both serves the page and lets it do the two things you actually want
from it: **Apply** writes the file, and **Run** plays a pattern through the same engine the CLI
uses. Open `http://127.0.0.1:6969/` — the bridge serves that page itself, so the page and the
bridge are same-origin and no CORS is involved; a `file://` page still works, and the bridge
answers it too.

Apply **merges**, it does not replace: the keys the page owns are written and everything else in
your file — `pattern_notes`, your notes, the disclaimer wording — is left alone, with a
timestamped backup taken first. That distinction is not theoretical: writing the page's whole
generated document over the file would have deleted them.

New `k250-launcher` on PATH (`bin/k250-launcher`), linked by the installer on Linux/macOS;
Windows uses `py -3 k250_launcher.py` from an activated venv, and the bridge finds the venv
either way (`venv/bin/python` or `venv\Scripts\python.exe`).

### Changed — one control sets the AI ceiling

The page computed the top-level ceiling as the **lowest of the four channel sliders**, so moving
one channel up while an unused channel sat low *lowered* the ceiling — the opposite of what it
looked like. The ceiling now has its own *AI power ceiling* slider, and the per-channel rows sit
under it and can only lower a channel. The page also loads its values from the file on open, has a
single duration row with presets, and refuses to Apply until it has actually read the file (a
failed read once let page defaults overwrite a live contract).

### Changed — the session budget is a TIMER, not a wall

It used to refuse a run once the budget was spent, and it used to roll the budget over after 15
quiet minutes. Both are gone: an idle gap no longer behaves differently from playing, there is no
cooldown to wait out and nothing to reset by hand — a spent session starts a new one *immediately*.
The page shows the ledger as a live timer (`session 12m04s of 1h00m · 47m56s left`), read through
the same module the engine uses, so the display cannot disagree with reality.

### Security — the AI limits are the wearer's, and no driver may exceed them

`--override-ceiling` exists for exactly one thing: the wearer's own Manual level, pushed by the
bridge from the page when they set a level above the ceiling. It is refused **everywhere else** —
without the bridge's marker, and always on the `k250-scene` wrapper path that every tool uses — so
no script or AI-driven run can raise the agreed ceiling. `power.default_percent` is no longer
written by Apply either: it is the wearer's tuned starting figure, not the page's.

### Added — `flat`, and 28 more patterns

`flat` holds one level with MA pinned at zero: the pattern that is the absence of a pattern, for
when the scene wants steadiness rather than drama. The engine now ships 64 patterns.

### Fixed — twelve seconds before every pattern

`find()` ran a blind `BleakScanner.discover(timeout=12)`, and a discovery scan does not return
early — it waits out the whole clock even with the box advertising on the desk. Every tool calls
`find()`, so every start began with twelve seconds of silence. A filter scan returns the moment the
advertisement matches: measured `found` at **0.6 s** and first output at **2.0 s** on the same
hardware, down from 12.1 s and 16.1 s. Fixed startup `sleep`s in the engine and in
`k250_show.py` were replaced with waits on the actual reply.

### Fixed — `k250_show.py` never set the box to Manual, and ignored the limits file

It drove the box while it sat in a patterned mode, so our `PW` writes went *into* the box's own
generator, and it took `--hardcap` at face value (default 60) without ever reading `limits.json` —
a setlist could exceed the agreed ceiling while the CLI and the page both obeyed it. It now calls
`prepare_channels()` first, verifies `PA` came back `Manual`, and clamps to the file.

### Tests

Four suites added (`test_session_timer.py`, `test_no_ai_override.py`, `test_launcher_limits.py`,
`test_flat_pattern.py`), and the existing ones updated where the behaviour they pinned was
deliberately changed: `test_limits_enforcement.py` now asserts a spent session rolls over instead
of refusing, `test_limits_form.py`'s DOM stub covers the new controls and asserts the page ships
with the acknowledgement unticked and never writes that field through Apply.

---

## v3.2.30 — 2026-09-17

### Changed — the folder rule is stated once, for every OS

Cutting the long version of that warning left it living only in the Windows section, where it was told
as a Windows story. Linux and macOS lost it entirely, so a clone into `/` or `/usr` failed with no
warning at all. It is back as one line in the install preamble, covering all three platforms, and it
stays in the Windows steps where it is natively part of the instruction.

### Changed — the opening line and the repository description now say the same thing

The description said "e-stim box" where the README said "e-stim **power** box" — the device's own name
is the Kink K250-4S E-Stim Power Box, so "power box" is the one that is right, and the description was
updated to match. The README's first sentence now also carries the description's "write your own
patterns", which the next paragraph was already explaining.

Docs only: no engine, tool, test or limits-value change.

## v3.2.29 — 2026-09-17

### Changed — the install section leads with the zero-effort path

Before the per-OS steps the README now names the two ways in: hand the repo to an AI harness (this
project is written to be installed that way — it ships a portable operator skill, and the steps are
worded to be followed literally), or install by hand one OS at a time below. Same result either way.

No engine, tool, test or limits-value change.

## v3.2.28 — 2026-09-17

### Changed — install.sh offers to put `~/.local/bin` on your PATH, instead of only telling you to

It already linked the three tools into `~/.local/bin` and created the directory when it was missing,
but it would not persist the PATH line — a fresh user got `command not found: k250-scene` in the next
terminal on the OSes (Linux and macOS) where `~/.local/bin` is often not on PATH at all. The Windows
installer (install.cmd) had just removed the same first-run wall on that platform; this closes it on the
other two.

The write is never silent: it happens only on an explicit yes. Interactively the installer asks
"Add ... to your PATH ... [Y/n]" (default yes); with stdin not a terminal it reads `K250_ADD_PATH` and,
with neither, writes nothing and just prints the reminder — an unattended run cannot edit a shell rc by
accident. The added line is one commented export, marked with the installer's name so it can be removed
in one go, and a second run sees the directory already persisted and does not duplicate it.

`tests/test_install.py` pins the behaviour without a network build (the sandbox ships a fake
`venv/bin/python` and `pip` so install.sh reaches its PATH step quickly): `K250_ADD_PATH=1` writes the
line exactly once, a no-TTY, no-flag run writes nothing, `K250_ADD_PATH=no` writes nothing, and a second
run does not duplicate. Nine suites now.

No engine, tool or limits-value change.

## v3.2.27 — 2026-09-17

### Fixed — install.ps1 could not parse on Windows, at all

The first run on a real Windows box died in the parser, nine errors deep, none of them naming the cause.
`install.ps1` was UTF-8 with no byte-order mark, and **Windows PowerShell 5.1 reads a `.ps1` without a BOM
as ANSI**. Every em-dash arrived as three characters -- `E2 80 94` read as `a-euro-rightdoublequote` --
and the last of those bytes is a `"`, which closed the string it sat inside and took the rest of the file
with it.

PowerShell 7 defaults to UTF-8, so the parse check that runs on Linux was clean: the installer was broken
only on the platform it was written for. `install.ps1` and `install.cmd` are now **pure ASCII** -- no
em-dash, no curly quote, nothing above 0x7F -- so the encoding of the file cannot matter to anyone who
reads or rewrites it.

`tests/test_portability.py` asserts both files carry no non-ASCII byte, and the check was mutation-tested:
injecting one em-dash turns it red and prints the bytes responsible. Anything that puts a non-ASCII
character back into either file fails the suite rather than reaching a Windows user.

No engine, tool or limits-value change.

## v3.2.26 — 2026-09-17

### Added — `install.cmd`, because the default execution policy refuses `.ps1` files

The first Windows run of `install.ps1` returned "cannot be loaded because running scripts is disabled on
this system" — Windows' default execution policy, which blocks scripts before the installer's own checks
ever see it. The documented fix was to type the bypass by hand, which is a poor first instruction.

`install.cmd` is the two-line launcher: it runs `install.ps1` with `-ExecutionPolicy Bypass` for that one
process. No policy is set, nothing persists, and the README now leads with it. Running the `.ps1` by hand
still works, with the bypass spelled out for anyone who prefers it.

`tests/test_portability.py` scans `.cmd` files like the rest of the shipped code and asserts the launcher
carries a per-process bypass and never a machine-wide `Set-ExecutionPolicy`.

No engine, tool or limits-value change.

## v3.2.25 — 2026-09-17

### Added — `install.ps1`, so the Windows route is one command like the others

Linux and macOS have had `install.sh` from the start; Windows had a list of commands to type, and a
first attempt at them from a freshly opened PowerShell fails in three places at once. From the Windows
system folder, `git clone` cannot create the directory, so `cd k250-forge` fails, so
`.\venv\Scripts\pip` is not a command — one cause wearing three costumes.

`install.ps1` does what `install.sh` does — venv, `bleak`, a conservative `limits.local.json`, a summary
of the tools — and adds the check the Windows route was missing: it writes to a probe file in its own
folder first and, if that fails, names the real problem (this is a directory you do not own; move to one
you do) instead of leaving three errors to work out. It finds the interpreter by trying `py -3`, then
`python`, then `python3`, because the `py` launcher ships with the python.org installer but not with the
Microsoft Store build of Python. It asks package metadata for the bleak version for the same reason
`install.sh` does. It edits nothing outside its own folder: no PATH, no registry.

`tests/test_portability.py` now scans `.ps1` files like any other shipped code, looks for a Windows home
path the way it already looked for a POSIX one, and asserts the installer's promises: it gates on
`import bleak` rather than a fixed Python floor, it does not write PATH or the registry entries, it
refuses an unwritable folder, and it names python.org when no interpreter is found. When a PowerShell is
on PATH it also parses the script and fails on a syntax error; with none present it skips, the same way
`test_limits_form.py` skips without node.

Both of its failure paths were exercised: run against a read-only directory it refuses and exits 1, and
run against a venv that did not produce `Scripts\python.exe` it names that rather than carrying on.

No engine, tool or limits-value change.

## v3.2.24 — 2026-09-17

### Fixed — the Windows install steps never said where to run them

Running the Windows route from a freshly opened PowerShell lands in `C:\WINDOWS\system32`, which is a
protected system directory. `git clone` cannot create the folder there, so `cd k250-forge` then fails,
so `.\venv\Scripts\pip` does not exist — three errors with one cause, and the README caused it by
never saying where to stand. The Install section now opens with that rule (a folder you own, never a
system directory), and the Windows steps start with `cd $HOME`.

The other half of the same report was real and separate: `py -3` assumes the `py` launcher, which ships
with the python.org installer but **not** with the Microsoft Store build of Python. Both spellings are
now given, with the `python -m venv venv` fallback and a pointer to python.org if neither resolves, and
`.\venv\Scripts\pip` not being recognised is named as the consequence of a failed venv step rather
than a second problem.

No engine, tool, test or limits-value change.

## v3.2.23 — 2026-09-17

### Changed — the second half of the README stopped saying things twice

Everything from "Multi-channel" onward had drifted into restating itself: First steps re-explained what
trap 3 says about `CA` and what the Tools list says about `k250-stop`; the AI-agent section described
itself as cold-startable twice and repeated its own clamping paragraph in a table cell; and the roadmap
carried three separate items for one idea (a UI over the engine, a composer, a composer UI), plus a
"not worth doing" line that repeated both bullets of Status.

The untested part of multi-channel — different patterns per channel — moved out of Status and next to
the rules it belongs to, as a **Still untested** line. Status is now the two genuine gaps it was meant
to be. First steps, the AI-agent table and the roadmap are pointers rather than second copies.

### Changed — a review pass over the protocol section

The "Five traps" heading became **Other Tech Notes**, the retraction note about the earlier 55-second
claim was dropped (the claim itself is gone, so the correction no longer needs to keep it alive), and
the multi-channel rules lost their preamble. A cross-reference in the multi-channel list that pointed at
"trap 4" now names the note it means, since the heading it referred to no longer exists.

No engine, tool, test or limits-value change.

## v3.2.22 — 2026-09-17

### Changed — the README now says what the project is before it says anything else

The file opened with a release line that was already wrong (it named v3.2.18 after v3.2.21 had
shipped), and then restated the same safety rules four separate times. It is ordered now for someone
who has never seen the box: what the project is, the hard stops, how to install it, the detailed
safety contract, then the reverse-engineering.

The hard stops — the list the limits page already carried — are stated in full once, at the top, and
referenced everywhere else. Install comes before the detail, and the technical sections follow it.
Sentences that appeared more than once were cut, along with a firmware string printed twice, and the
safety wording no longer assumes a skin tone.

### Changed — one wording of the skin rule, in all three places

`limits-form.html` and the shipped `limits.json` both said the skin should settle "back to normal
pink". Both now say "back to normal" — the check is that the skin is unchanged, not that it matches a
particular colour. The README's copy of the rule follows.

---

## v3.2.21 — 2026-09-16

### Fixed — `install.sh` claimed "already on your PATH" when it was only true for the current session

The installer's PATH check tested the **live shell** (`case ":$PATH:"`), not whether the line was
persisted. If the current session happened to have `~/.local/bin` on its PATH (a parent shell
exported it, or you added it manually), it printed "already on your PATH" — but a fresh terminal
reads the rc file and wouldn't find the tools. The check now asks the real question: does the rc
file carry the `export PATH=…~/.local/bin…` line? It picks the right file per shell (`.bashrc` /
`.zshrc`, and on macOS the login-shell `.bash_profile` / `.zprofile` when present), reports
"persisted in <file>" when it's there, and otherwise prints the exact line to add. The live-PATH
state is no longer treated as persistence.

---

## v3.2.20 — 2026-09-16

### Fixed — `test_wrapper_cli.py` leaked the installed `limits.local.json` into its temp clone

The v3.2.19 regression test for the wrapper/engine ceiling fix could fail on an *installed* repo.
`skeleton()` copies the repo with `shutil.copytree`, which does not respect `.gitignore` — so on any
machine whose repo root held a `limits.local.json` (install.sh writes one), that file leaked into the
temp clone. The wrapper then correctly reported `limits.local.json` while section 4 asserted
`limits.json`, failing 1-of-24 — but only where the tool had actually been installed, so it passed on
clean checkouts and looked like the suite was green.

The temp clone is now a genuine clean checkout: `skeleton()` also excludes the gitignored per-install
limits artifacts (`limits.local.json`, `limits.json.new`) alongside the usual caches. Verified both
with and without a root `limits.local.json` present under it, and from a fresh clone.

---

## v3.2.19 — 2026-09-16

### Fixed — two ceiling-safety bugs from the v3.2.18-era rewrite

**1. `install.sh` refused Python 3.9 on a false premise (regression since v3.2.8).**
The installer hard-blocked any Python below 3.10, claiming "bleak 3.x declares Requires-Python
>=3.10" — but that only holds for the newest bleak. pip resolves the newest release that runs on
*your* interpreter, so a Python 3.9 box gets bleak 1.1.1 (which installs and runs fine) and never
touches 3.x at all. The static floor therefore blocked a Python that works. It's gone. The real
gates were already there and stay: `pip install` resolving (it names the actual reason a genuinely
too-old Python fails) and the `import bleak` check that follows. The README no longer repeats the
3.10-floor claim either.

**2. The wrapper and the engine enforced different ceilings when `K250_DIR` was set.**
`k250-scene` preferred `limits.local.json` only inside its `K250_DIR`-empty branch. With
`K250_DIR` set (the normal shim case) the wrapper fell back to `limits.json` while the engine
(`k250_play.py find_limits`) read `limits.local.json` — two different `power.max_percent` values on
the same run. The comfort default lives in the shipped `limits.json`; your tuned values belong in
`limits.local.json`, and a divergence meant the wrapper could clamp to one ceiling while the engine
enforced another. The preference is now derived from `DIR` (`$K250_DIR` or `$HERE`) in one place,
matching `find_limits` exactly, so both always read the same file. New regression checks in
`test_wrapper_cli.py` give a clone a `limits.local.json` that differs from `limits.json` and assert
the wrapper and engine both read the `.local` file. The shipped `agent-skill/SKILL.md` was updated
to name `limits.local.json` as the preferred ceiling file.

Also: `test_portability.py`'s 1d check restated the old floor; it now asserts the installer gates
on `import bleak` and carries no hardcoded `MIN_PY_*` floor, and that the README makes no 3.10
claim.

---

## v3.2.18 — 2026-09-15

### Changed — the repository was deleted and re-created, and the name is now lowercase

Rewriting the history (v3.2.16) removed the personal detail from every *reachable* commit, but GitHub
still served the old blobs by SHA — fetchable through the API and blob URLs, content intact. No SHA
was discoverable from the repo (no forks, no stars, nothing linking to them), but "not discoverable"
is not "deleted", so the repository was deleted and re-created instead.

**Lossless, as it turns out:** the same 49 commits and 22 tags went into the new repo, the release
pages were rebuilt from the same notes, and the description and topics were re-set. What went away is
exactly what was meant to: the old objects, which die with the deleted repository rather than waiting
on an unbounded garbage collection.

**The name is now `k250-forge`, all lowercase** — what the clone instructions have always said, and
what the working directory here has always been called. The v3.2.1 entry below describes a case
mismatch between the repo name and the README; that mismatch is now fixed at the source rather than
papered over in the docs, so the entry is left as written: a record of what was true then.

---

## v3.2.17 — 2026-09-15

### Fixed — the changelog quoted what it had just removed

The v3.2.16 entry described the redaction and, in doing so, repeated a couple of the phrases that had
been taken out. Reworded. (No section was written for this one at the time — the commit message was
the whole record, which is not the convention here, so it is written up now rather than left out.)

---

## v3.2.16 — 2026-09-15

### Changed — personal detail removed from the docs, the comments and the code

This repo described its own testing in more detail than a public project should. Removed:

- **Session narratives.** The setlist comments in `k250_show.py` read as a session narrative. They now describe the *shape* of each
  set (staged escalation, long hold with nobody reporting, denial set) with the engineering intent
  intact and the people out of it.
- **One person's verdicts.** Pattern notes were attributed to an individual and written as their
  personal favourites. The docstrings and tables now say which patterns worked and why, in neutral
  terms.
- **A name.** It was in the engine's docstrings, the setlists and `FINDINGS.md`.
- **The box's actual BLE address**, in five files. A random static address is not identifying for long
  — it changes on power-cycle — but it was still this device's address, so it is a placeholder now.
  `find()` matches on name or service UUID anyway, which is the durable route.
- **Anatomy in the safety text.** The placement warning is the most important paragraph in the repo
  and it still says percentages do not transfer between sites; it no longer names specific ones.

Kept deliberately: the calibration figures, the working power band, the sweep periods and the pattern
vocabulary. Those are the useful part, and the README now frames them as observations from one
placement rather than as numbers to copy.

Credit for the call: the repo's owner read it as a stranger would and said it was too personal.

---

## v3.2.15 — 2026-09-15

### Added — a tip cup, and the line in the README

`.github/FUNDING.yml` with Ko-fi, which gives the repo a proper **Sponsor** button (Ko-fi is a
first-class GitHub funding key, so it gets the logo and the right link rather than a generic custom
URL). GitHub Sponsors slots in beside it as one added line once that account is enrolled — the two
coexist behind the same button, which is why setting up one now is not a rework later.

The README says it in the same breath as the licence, and says the important part out loud: nothing
here is paywalled, nothing will be, and the ceiling clamping works identically whether or not anyone
ever tips.

Credit where due: the funding button is the one thing in this repo I could not verify from the
machine — Ko-fi sits behind Cloudflare and answers `403` to anything that isn't a browser, and the
headless browser gets the interstitial too. That one was confirmed out-of-band rather than from here.

---

## v3.2.14 — 2026-09-15

### Added — Apache-2.0, and a licence section that explains the choice

The roadmap had sat on "a licence — the owner's call, not a technical question" since v3.0. Decided:
**Apache-2.0**, full canonical text (fetched from apache.org, not transcribed), appendix attribution
line filled in.

Why this one, in the README rather than only in the file: the project is deliberately written to be
read, copied and adapted — a `limits.json` you rewrite for your own body, an operator skill you drop
into your own agent. Apache-2.0 keeps that open while adding an explicit patent grant and requiring
modified files to be marked, which matters for a tool whose whole point is a safety contract someone
else will edit.

Also corrected: the layout listing (which had lost `FINDINGS.md` and gained a stray duplicate) and the
tag list in **Versions**, which still stopped at `v3.2.10`.

---

## v3.2.13 — 2026-09-15

### Changed — the install notes for all three platforms, after actually running on all three

Every platform section was rewritten against what the installs actually do now, not what they did
when they were written:

- **macOS:** the section said "no extra packages" and left out the one thing that will stop a Mac
  user — the stock `python3` is often Xcode's **3.9**, below `bleak`'s 3.10 floor. It now says so, with
  the `brew install python@3.12` fix and the `PATH` ordering that makes `install.sh` pick it up.
- **Windows:** `py -3` takes your *newest* Python 3, which may still be 3.9 — the failure looks like
  a network error. Now documented, with `py -0p` and `py -3.12 -m venv venv`.
- **Linux:** added that it runs **headless** — no desktop session anywhere in the toolchain, which is
  how this repo is actually driven (a box on a headless server).
- **Windows is now field-verified:** the install, the engine, the limits contract and driving the box
  over BLE on real hardware. The only branch unexercised there is the stop tool's process-kill line.

The v3.2.12 entry below is left as written, with a dated note, because that is what was known when it
shipped.

---

## v3.2.12 — 2026-09-15

### Fixed — three test bugs found by the first real run on Windows

The engine, the limits contract and the command surface all worked on Windows on first contact. Three
suites went red, and every one of them was a mistake in a test:

- **`test_write_policy.py` asserted a wall-clock count.** `writes >= 10` for "1.0 s at 0.1 s ticks" is
  an assumption about the clock: Windows' ~15.6 ms timer granularity gives about 9 iterations in a
  nominal second, so a test about the write *policy* failed because of the platform's timer. It now
  counts the ticks the loop actually ran and asserts against those — verified timing-independent
  (10 ticks → 10 writes, 4 → 4, 1 → 1).
- **`test_stop_parsers.py` patched the wrong command.** The "cannot list processes" case replaced the
  POSIX listing command, so on Windows the check ran the real PowerShell listing and was vacuous.
  It now patches whichever command the running platform would use.
- **`test_wrapper_cli.py` compared raw path strings.** Under Git Bash the wrapper reports `/c/Users/…`
  while Python thinks `C:\Users\…` — two checks failed on a difference that does not exist on disk.
  Paths are normalised before comparison.

The pattern is the same as every other finding in this project: the thing lying was the test, never
the engine.

### Windows status, stated precisely
- Verified on real hardware: clone, venv, `pip install bleak`, engine import, `--list` (35 patterns),
  `--limits-show`, session budget.
- **Not** verified there: BLE I/O — `k250_status.py` reaching the box, and the stop tool's
  process-kill path with a pattern running. No claim is made about those.

> **Update, later the same day:** the Windows box went on to find the box over BLE and drive it —
> real hardware, real patterns — so the BLE half of that gap is closed. The docs above are left as
> written because that is what was known when this version shipped; what remains unexercised on
> Windows is only the stop tool's `killed pattern pid N` line (the `PW=0` stop path is the same code
> everywhere, and is verified).

### Verified
- All eight suites pass on Linux after the changes (and the three touched suites are the ones the
  Windows run flagged).

---

## v3.2.11 — 2026-09-15

### Fixed — the last wrapper-only inspection command

`--limits-show` was the other thing only the bash wrapper could do, so on Windows there was no way to
read the active ceilings before running anything. The engine prints them now:

```powershell
.\venv\Scripts\python k250_play.py --limits-show
```

Same fields as the wrapper, same wording, read-only, no box needed — and printed from the same
resolver, so which file it names is the file it will actually use.

The first Windows walkthrough also showed that the engine printed the ceilings on *every* run's
startup; that was already there, but it is not a pre-flight check, which is why this exists.

### Verified
- Engine and wrapper produce identical `limits file` / `POWER ceiling` / `POWER start` / `stop word`
  lines, asserted field-by-field in `test_wrapper_cli.py` (now 18 checks) so the two cannot drift.
- All eight suites pass.

---

## v3.2.10 — 2026-09-15

### Fixed — Windows had no way to find out what the patterns are called

`--list` lived in the bash wrapper. The documented Windows route is the engine directly, no bash, so
on Windows the 35 pattern names were discoverable only by reading `k250_play.py`. Passing an unknown
pattern did print them, but as one comma-joined line, as an error.

The engine now owns the list:

```powershell
.\venv\Scripts\python k250_play.py --list      # 35 patterns, no box needed
```

- The wrapper delegates to it (`exec "$PY" "$PLAY" --list`), so there is one implementation and the
  two can't disagree — a test asserts they produce identical output.
- No pattern at all now says what to do instead of printing usage; an unknown pattern prints the list
  one per line, on stderr, with the name it didn't recognise.
- Found while walking the Windows path before a real-hardware test on that platform, i.e. before it
  cost anyone a confusing ten minutes.

### Verified
- Engine `--list` from an unrelated directory: 35 patterns, exit 0 (this is the Windows code path,
  exercised on Linux).
- Wrapper `--list` unchanged; `test_wrapper_cli.py` now cross-checks wrapper against engine (13 checks).
- All eight suites pass.

---

## v3.2.9 — 2026-09-15

### Fixed — the install asked for a Python that cannot install the dependency

The README said **Python 3.8+** and `install.sh` checked nothing. `bleak` 3.x declares
`Requires-Python >=3.10`. So a Linux user on a distro with 3.8 or 3.9 — Ubuntu 20.04, Debian 11 —
followed the instructions exactly and got:

```
ERROR: Could not find a version that satisfies the requirement bleak
```

which reads like a network or PyPI problem, not a version one. That is the precise class of failure
the preflight section exists to catch, and it was the one thing the preflight didn't check.

- `install.sh` now enforces a **3.10 floor** (`MIN_PY_MAJOR`/`MIN_PY_MINOR` at the top of the file,
  checked before the venv is built) and says what to do on each platform. Verified by pointing it at
  a stub `python3` that reports 3.9: it refuses with the explanation above and exits 1.
- The README's requirement now reads **3.10+**, with the reason stated — it is *bleak's* floor, not a
  preference.
- `tests/test_portability.py` now reads the floor out of `install.sh`, compares it against the
  installed bleak's own `Requires-Python` metadata, and asserts the README states the same number.
  Three numbers in three places, one check.

### Also, from the Linux install walk-through
- **The venv is not a style choice.** Debian/Ubuntu/Fedora block `pip install` into the system Python
  (PEP 668, `externally-managed-environment`); `install.sh` builds its own venv, so anyone who
  `pip install bleak` system-wide first gets an error that looks unrelated. Now stated.
- **bash 3.2+** is what `install.sh` and the wrappers need (any distro default; Alpine needs
  `apk add bash python3 python3-venv`).
- Everything else in the Linux section held up: BlueZ running, `~/.local/bin` on `PATH`, `rfkill`
  when scanning finds nothing, and never as root.

### Verified
- Fresh end-to-end install after the change: `bleak installed (bleak 3.0.2)`, symlinked
  `k250-scene --list` works from an unrelated directory.
- The old-Python path: refuses, explains, exits 1.
- All eight suites pass (portability now 16 checks).

---

## v3.2.8 — 2026-09-15

### Fixed — two Windows gaps on the path the README tells Windows users to take

Neither was reachable from macOS or Linux, and neither showed up in a clean-checkout audit, because
the Windows route is *python directly* — no wrapper, no bash — and the tests all ran the wrapper.

**`k250_stop.py` failed silently on Windows.** Before zeroing the pads it kills any running pattern
so nothing re-sends power; it found them with `ps -eo pid,comm,args`, which does not exist on
Windows. The whole thing sat inside `except Exception: return` — no kill, no message, and the tool
still reported a clean stop. That is the worst way for a stop to fail. It now lists processes per
platform (PowerShell `Get-CimInstance Win32_Process` on Windows, `ps` on POSIX) and **says so when it
cannot list them**, instead of continuing as if nothing were running. The macOS branch is fixed too:
`comm` there is `Python`, and the filter was case-sensitive, so it never matched a pattern.

**`k250_ctl.py` threw on Windows.** It drives a FIFO, and `os.mkfifo` does not exist there — an
`AttributeError` traceback for a tool someone might reasonably try. It now explains that Windows has
no FIFO and points at the engine, which is the equivalent tool.

Also: a guard for the class. `tests/test_portability.py` now checks that POSIX-only calls
(`os.mkfifo`) never appear unguarded, since Windows is a documented platform.

### Added
- `tests/test_stop_parsers.py` — 13 checks. Neither platform's listing can be run on the other, so
  the decision logic is factored into pure functions and tested against captured `ps` output (Linux
  and macOS shapes) and PowerShell output: finds patterns, never kills itself, ignores an unrelated
  python, ignores a `grep` that merely mentions the engine. The "cannot list processes" path is real:
  point it at a command that does not exist and it must return a reason, not silence.

### Verified
- Live on the real box: `k250-stop` exercised the new listing path end to end — no patterns running,
  `PW=0 written to channels [1]`, exit 0.
- All eight suites pass.

---

## v3.2.7 — 2026-09-15

### Fixed — a test that only passed on a machine that never used the box

`tests/test_wrapper_cli.py` asserted that `--limits-show` didn't write into the repo with

```python
not os.path.exists(os.path.join(ROOT, "session.json"))
```

That is a **proxy**, not the property. `session.json` is the session ledger, and a real run whose
working directory is the clone leaves one there — so the suite failed, permanently and reproducibly,
on the author's own bench (where patterns run constantly) while passing on any clean checkout. Green
only where nobody has ever driven the box: **the v3.2.1 bug inverted.** Introduced in v3.2.3 by me,
in the same commit that added the check.

Now the test snapshots the whole repo tree (path, size, mtime) before and after the `--limits-show`
run and compares. A pre-existing ledger is fine; a new file, a rewritten ledger, or any other write
is caught and named. It also asserts the inverse — that whatever state the run *does* touch landed in
the configured working directory, not the repo.

### Verified
- Reproduced first: with a ledger sitting in the repo (as on the bench), the old check failed and the
  suite exited 1.
- Mutation-tested the replacement rather than trusting it: injecting a `touch` into the
  `--limits-show` path makes the suite fail and name `MUTATION-PROOF`; reverting the injection
  restores a pass. A check that cannot fail is not a check.
- Passes both with a ledger present and on a clean tree.

---

## v3.2.6 — 2026-09-15

### Added — `battery.report_below_percent`, and the noise it replaces

Battery was mentioned in five places and the numbers disagreed: the README's roadmap wanted a warning
below ~25 % and a refusal below ~15 %, `FINDINGS.md` called 12 % "low-ish", and every status read
invited a comment on a pack that sits in the 20–30 % band on a bench charger. That is how a report
becomes noise, and noise gets tuned out — right up until the box goes flat mid-scene.

There is now one figure, in the config, where the other limits live:

```json
"battery": {
  "report_below_percent": 10,
  "note": "NOT a limit -- a reporting rule…"
}
```

**Mention the charge at or below it, or if the box drops off BLE and low charge is the plausible
cause. Nothing above it.** The shipped `limits.json`, `limits-form.html` (new field on the limits
page, defaulting to 10) and the operator skill all carry the same value, and a test keeps them
agreeing.

The README roadmap line proposing a ~25 %/15 % warning is **removed**, not renumbered around: it was
the loudest of the disagreeing voices.

### Added
- `tests/test_limits_form.py` — 20 checks. `limits-form.html` generates the entire contract in the
  browser, and nothing tested it: an edit to `build()` could drop `power.max_percent`, or add a config
  field (like this one) that the next regeneration silently loses. The test runs the page's own
  JavaScript in node against a small DOM stub, then asserts the output parses, still carries every key
  the engine reads, that the engine's own `load_limits`/`apply_limits` honour its ceiling and
  per-channel caps (and that a command line still cannot raise it), and that the form and the shipped
  file agree on the battery threshold. Skips cleanly where node is absent.

### Verified
- Run under node v22 with a DOM stub: 12 generated channel controls found, output valid, default
  battery threshold 10, engine reads a 10 % ceiling from it, per-channel caps round-trip.

---

## v3.2.5 — 2026-09-15

### Fixed — the primary tool could not run at all on macOS

`k250-scene <pattern>` — the tool you actually drive the box with — died on macOS's stock bash
(`/bin/bash`, **3.2.57**):

```
k250-scene: line 225: EXTRA[@]: unbound variable     exit 1
```

Under `set -u`, **bash before 4.4 treats an expansion of an empty array as an unbound variable**.
The final line of the wrapper expanded `"${FWD[@]}"` and `"${EXTRA[@]}"`; `EXTRA` is empty whenever
per-channel caps are unset, which is the shipped default. So the failure was not conditional — it
was every run, on every macOS machine, with the box never touched. Bash 4.4 changed the rule, and
this was written on bash 5, which is why it looked fine here.

Both expansions now use the standard guard:

```bash
"$PY" "$PLAY" ${FWD[@]+"${FWD[@]}"} --hardcap … ${EXTRA[@]+"${EXTRA[@]}"}
```

`--list` and `--limits-show` exit before that line, which is precisely why this survived three
rounds of "does the clone work" auditing: every check passed, and only *driving the box* failed.

Credit: found by the same clean-checkout audit, on macOS, by driving the hardware rather than the
CLI surface.

### Added
- `tests/test_shell_compat.py` — 27 checks. Static, everywhere: no unguarded `"${A[@]}"`/`"${A[*]}"`
  in a script with `set -u`, no bash-4-only syntax (`${v,,}`, `declare -A`, `mapfile`, `&>>`, `|&`,
  `;;&`, `[[ -v ]]`, `${v@Q}`), and every shipped shell file parses. Behavioural, when pointed at an
  older bash (`K250_TEST_OLD_BASH=/path/to/bash`): it drives the wrapper end to end against a stub
  python with per-channel caps both set and unset, and with the argument list empty, and asserts the
  engine is actually reached. The docstring records how to fetch a pre-4.4 bash without touching
  your system one.

### Verified
- Reproduced on a real **bash 3.2.39** (Ubuntu archive package, run under its own libncurses), first
  in isolation — `A=(); f "${A[@]}"` → `A[@]: unbound variable`, exit 1 — then on the actual
  wrapper: `line 225: EXTRA[@]: unbound variable`, exit 1, engine never invoked.
- Confirmed the reported "safe forms" on the same binary: `${!A[@]}` and `${#A[@]}` survive an empty
  array.
- After the fix, on bash 3.2: a normal run reaches the engine with the full argument list
  (`tide --base 5 --secs 5 --hardcap 50 --slew 25 --frequency 2500`), per-channel caps arrive as
  `--channel-caps`, an empty argument list no longer aborts, and exit is 0. Same behaviour on bash 5.
- All six suites pass, including the new one with the old bash attached.

---

## v3.2.4 — 2026-09-15

### Fixed — a fresh install printed a traceback while it was working

`install.sh` reported the bleak version with `bleak.__version__`. **bleak stopped exposing that
attribute** (it is metadata now), so on every current bleak the install printed

```
Traceback (most recent call last):
  File "<string>", line 1, in <module>
AttributeError: module 'bleak' has no attribute '__version__'
      bleak installed ()
```

in the middle of an otherwise successful install — the first output a stranger sees from this repo,
and it reads exactly like a failed install. Cosmetic, but only in the sense that the venv still
worked; the message was a lie.

Now read from the package metadata, with a fallback so a future packaging change degrades to a plain
`bleak` instead of a traceback:

```bash
... -c 'import importlib.metadata as m; print("bleak", m.version("bleak"))' 2>/dev/null || echo "bleak"
```

Credit: found by the same clean-checkout audit as v3.2.1–v3.2.3, and it is the one finding that had
nothing to do with portability — it was a local, uncommitted edit in the reviewer's tree that no
"does the clone work" check would ever have surfaced.

### Added
- `tests/test_portability.py` → 12 checks: no shipped file may introspect a dependency's version
  attribute. The check is written in two pieces so it does not trip itself.

### Verified
- Reproduced first: a fresh `install.sh` run in a clean copy with a scratch `$HOME` printed the
  traceback above, exit 0 — install fine, message wrong.
- After the fix, same run: `bleak installed (bleak 3.0.2)`, no traceback.
- The from-scratch install was then driven end to end: the symlinked `k250-scene --list` works from
  an unrelated cwd, and `--limits-show` correctly resolved to the fresh clone's conservative
  `limits.local.json` (10 % ceiling) rather than a developer's working limits.

---

## v3.2.3 — 2026-09-15

### Fixed — `k250-scene --list` only worked from inside the clone

Reported from a clean checkout: `--limits-show` worked, `--list` didn't —
`ModuleNotFoundError: No module named 'k250_play'`. The wrapper ran the listing from a
`python -` heredoc, and **`python -` puts the caller's cwd on `sys.path[0]`, not the wrapper's
directory**. So `--list` worked if you happened to be standing in the working directory and died
everywhere else. It now passes its own directory to the interpreter and inserts it into `sys.path`
explicitly.

Two more defects on the same path, found while fixing it:

- **The interpreter check ran too late.** `[ -x "$PY" ]` sat *after* argument handling, i.e. after
  the `--list` and `--limits-show` branches had already invoked python. With no venv, those now
  gave bash's raw `line 45: .../venv/bin/python: No such file or directory` — for `--list`, yes,
  but also potentially mid-scene. The check is now done once, immediately after the working
  directory is resolved, before anything calls python.
- **A failed path resolution was silent.** `HERE` fell back to `$HOME/K250-forge` when it could not
  resolve its own location, then reported that path as though it were fact. That is how a wrapper
  ends up naming a directory that is not your clone — the same class of bug as the hardcoded path
  in v3.2.1, one layer down. Now every wrapper checks that the modules are actually where it says
  they are, and **exits 1 with the path it looked in** instead of guessing. `k250-stop` says so in
  the terms that matter: it could not run, so treat the box as still energised and switch it off by
  hand.

### Added
- `tests/test_wrapper_cli.py` — 10 checks. Copies the tree to a temp directory, then runs
  `--list` and `--limits-show` from a *different* directory and asserts both work and that
  `--limits-show` names the limits file it actually read; asserts a directory with no modules exits
  1 and says where it looked; asserts nothing is written into the repo. Read-only — it never runs
  the engine.
- `session.json` is now gitignored. Running the tools in a clone created untracked session state.

### Verified
- Live wrapper from `/tmp`: `k250-scene --list` → 35 patterns, exit 0 (was `ModuleNotFoundError`).
- `K250_DIR=/tmp/nope k250-scene --list` → exits 1 and names `/tmp/nope`.
- Repo wrapper with no venv, from `/tmp` → "run ./install.sh first", exit 1 (was a raw bash error).

---


## v3.2.2 — 2026-09-15

### Fixed — a claim in this changelog that could not be checked

v3.0 said the "feels nothing" correction had landed "in the README, and in both operator skills."
An agent auditing a clean checkout went looking for those skills and found none — correctly, because
they are **Hermes-profile skills on the author's operator box** (`kink-k250-ble` in the default
profile, `pepper-k250` in another), not files in this repo. The correction genuinely is in both of
them, verified; the changelog simply cited something a reader can never see. That is the same class
of defect as a hardcoded path: true where it was written, unverifiable everywhere else.

Two changes, so the claim is now checkable:

- **`agent-skill/SKILL.md` ships in the repo** — a portable operator skill, meant to be copied into
  an agent's skills directory. It carries the two hard rules verbatim (stop word ends everything
  instantly; no sensation means power **down** and check the loop, never more power), the limits
  contract, the tool table including the Windows path, and the protocol traps that look like bugs.
  The README's "For an AI agent" section was material *for* a skill; this is the skill.
- **The v3.0 line is corrected in place** with the note above, rather than quietly reworded. Reading
  the changelog top to bottom should tell you what was believed and when it changed.

### Verified
- The correction really is present in both operator skills (quoted from the files, not remembered).
- `agent-skill/SKILL.md` parses as a valid skill: name, description, version in the frontmatter, and
  both hard rules present verbatim.

---


## v3.2.1 — 2026-09-15

### Fixed — found by an agent doing a clean checkout on macOS

**`tests/test_pattern_change.py` could not run for anyone but the author.** Line 3 was
`sys.path.insert(0, '/home/<user>/k250')` — a literal path into the author's home directory. On that
box it worked; on a fresh clone on macOS, Windows or another Linux box it raised
`ModuleNotFoundError: k250_play`. The README tells a stranger to run it with `venv/bin/python`, and
it failed for every one of them, every time.

The sting is *which* test it was: the only regression guard for the pattern-change rule — the rule
this changelog calls out as the one that used to silently zero channels — was the one test that
never actually ran outside the author's machine. The two suites written after it use the portable
idiom (`os.path.dirname(os.path.dirname(os.path.abspath(__file__)))`), so this was a stale file left
behind by a newer pattern, not a design choice. Now fixed to match.

**Repo and clone names disagreed on case.** The GitHub repo is `K250-forge`; the README said
`git clone …/k250-forge && cd k250-forge`. On macOS's case-insensitive filesystem both spellings
work — so the author's symlinks pointed at `~/k250-forge` while a clone made from the canonical URL
was `~/K250-forge`. It would break on any case-sensitive volume, and it read wrong to anyone
browsing. The README now uses the canonical `K250-forge.git` on all three platforms, and the wrapper
fallback paths match.

**`FINDINGS.md` §6 was titled with an absolute path** into the author's box, and two later lines
instructed `cd ~/k250`. Genericised, with a note that the recon assets are not in the repo and the
paths in that section are relative to the author's working directory.

### Added
- `tests/test_portability.py` — 6 checks that this class of bug cannot come back: no `/home/<user>`
  or `/Users/<user>` path in any shipped `.py`/`.sh`/wrapper, every test self-locates via `__file__`,
  the wrappers resolve their own location, and the package imports from wherever it was cloned.
  It caught the first version of itself (its own docstring quoted the bad line) — which is the point.

### Verified
- All four suites pass from a clean copy of the tree with no venv of its own, run with a python from
  a different clone entirely — i.e. the actual condition the feedback described.

---

## v3.2 — 2026-09-15

### Fixed — a real hole in the safety contract

**The limits file was only enforced by the bash wrapper.** `k250_play.py` never read `limits.json`
at all, and its `--hardcap` defaulted to `100` — no ceiling. Mac and Linux go through
`bin/k250-scene`, so they were capped; **Windows has no bash**, and the documented entry point there
is `python k250_play.py ...`, which was therefore uncapped. The README's claim that the safety lives
in the tool rather than the prompt was, for Windows, false.

The engine now reads the limits file itself (`limits.local.json`, then `limits.json`, next to the
script, else `$K250_LIMITS` or `--limits PATH`) and applies the same rule the wrapper does: **a
command-line ceiling can only lower the file's, never raise it.** The session budget is enforced on
the direct path too, reserving the time up front; the wrapper sets `K250_WRAPPED=1` so the ledger is
not charged twice (verified: a run whose engine wall time was ~22 s moved the ledger 24 s).

Verified live on the real box: a direct call asking for `--hardcap 90` clamped to the file's 50 %,
and the box finished at zero.

### Added
- `tests/test_limits_enforcement.py` — 12 checks: the file wins over the command line, `--slew 0`
  cannot lift a file cap, a file value of 0 still means "unlimited", `null` per-channel fields are
  dropped, no-file falls back to the command line, and the session budget refuses a run that *would*
  exceed it (which it initially did not — it checked the budget before reserving, so the last run
  could overshoot; caught by this test).

---

## v3.1 — 2026-09-15

### Changed
- **Power is no longer re-sent on every tick.** The box persists `PW`, and only a **pattern change**
  zeroes it — so writing it ~5×/s was redundant traffic, and those frames are part of what makes the
  box's own LCD churn while a pattern runs. A write now goes out only when the value changes, plus a
  keepalive every 2 s so a silent reset would still self-heal. `K250_PW_REFRESH=0` restores the old
  write-every-tick behaviour. `set_pattern()` drops the cache, so the one case that genuinely zeroes
  power still forces a re-send.

### Added
- `tests/test_write_policy.py` — flat power is written once, the keepalive fires, an unchanged value
  is skipped, and a pattern change forces a re-send.

### Measured on the real box (`speed_sweep --base 10 --secs 20`, one channel live)

| | before | after |
|---|---|---|
| `AC` writes — the ones that move the box's selected tab | 1 | 0–1 |
| power writes | 62 | **9** |
| total BLE frames | 140 | 149 |

**The honest read:** the traffic *moved*, it did not shrink — with no write on every tick the loop
runs about twice as fast, so `MA` writes roughly doubled. What makes the screen jump is the `AC`
writes, and those are 0–1 per run because `select()` only writes when the channel actually changes.
The power-write change is still right (fewer redundant frames, and the semantics now match the
hardware), but it is not the thing that calms the display.

---

## v3.0 — 2026-09-15

Session budget, the limits-page rebuild, and several safety corrections.

### Added
- **Enforced session budget.** `session.max_duration_s`, default **1800 s (30 min)**, with a
  `max_duration_s_ceiling` of 14400 s (4 h). `k250_session.py` keeps a ledger of *running* time;
  `k250-scene` refuses to start once the budget is spent, and tells you your options. A fresh
  session begins after 15 idle minutes, or deliberately with `--reset-session`.
  `K250_IGNORE_SESSION=1` is the documented, deliberate override.
- `tests/test_pattern_change.py` — regression test for the pattern-change rule.
- Hover hints on the Power / Frequency / Slew headers in `limits-form.html`.

### Changed
- **`limits-form.html`: the four channel rows *are* the page.** The separate Power, Frequency and
  Slew cards are gone, so all twelve sliders are visible without scrolling. Values sit to the left
  of their sliders.
- **The hard stops live in one place**, in Session & safety, behind a **single** acknowledgement.
  The four safety booleans and the speak flag collapse to `safety.hard_stops_acknowledged` plus the
  `safety.hard_stops` list it refers to — four ticks for one decision was duplication, not safety.
- Per-channel limits are always written; the top-level values are derived as the **most
  conservative channel**, so they only ever matter as a safe fallback.

### Fixed
- **The "feels nothing" rule was backwards, and dangerously so.** It said to hold the ceiling and go
  *longer, not harder*. In practice no sensation usually means a bad connection, and more power into
  a loose or half-attached pad concentrates the current into a smaller area — that is what burns
  people. The rule now reads: **power down first, then check the loop.** Corrected on the page, in
  the generated JSON, in the README, and in both operator skills *(clarification added in v3.2.2:
  "both operator skills" meant the two Hermes-profile skills on the author's own operator box —
  `kink-k250-ble` and `pepper-k250` — which were **never** part of this repo, so from a clone that
  claim could not be checked at all. The portable, in-repo version of that skill is now
  [`agent-skill/SKILL.md`](agent-skill/SKILL.md).)*
- **Pattern changes are handled in code, not assumed away.** `set_pattern()` now drops the frequency
  cache — otherwise `ma()` skips the re-send and leaves the channel silently at its zeroed frequency
  — and seeds the slew state with zero, because clearing it let the next write pass through
  unclamped and jump straight past the slew limit.
- **Retracted: "a power write can go missing."** It never happened. The only thing that zeroes a
  channel's power and frequency is a **pattern change**. The driver still writes power every tick,
  but as belt-and-braces, not because the box forgets.

---

## v2.0 — 2026-09-15

Per-channel limits, and the agreed names for the three controls.

### Added
- **Per-channel limits** — power, frequency and slew per channel, enforced in code. Different
  channels sit on different skin, so one global ceiling was the wrong shape.
- **The naming: POWER / FREQUENCY / SLEW.** The box labels the second control *Multi Adjust* and the
  companion app calls it `speed` internally, which is misleading — it changes *character*, not how
  fast anything moves. The rate of change is **slew**.
- `limits-form.html` (a page to build `limits.json`) and `install.sh` (venv + PATH tools).
- **Device discovery docs**: advertised name `Kx250-4S`, service UUID, and why the MAC must never be
  hardcoded (it's a random static LE address that changes on power-cycle).
- **Multi-channel driving, verified on two channels.**

### Fixed
- **A units bug in the limits file** that would have silently frozen the frequency axis: the old
  file stored slew in display units (`25`) where the engine expected raw (`2500`).
- **Per-channel slew was silently unlimited** — the lookup still used the old key name and fell
  through to "no limit".

---

## v1.0 — 2026-09-15

First release: the protocol, the engine, and the safety contract.

- **Reverse-engineered the BLE protocol.** JSON frames on service `086e0000-…`; keys `PW`, `MA`,
  `PA`, `AC`, `MP`, `CA`, `BC`, `FV`; and the finding that `PW`/`MA` run on a **0..10000** scale, not
  0..100 — the bug that makes a fresh implementation look like it does nothing.
- **Three findings that make it work at all:** the BLE link must be **held open** (the box zeroes
  output when it drops); `MA` is a genuine **second axis**, not a garnish; and the box **holds**
  `PW` rather than needing a keepalive.
- `k250_play.py` — pattern engine with 35 patterns, hardcap and slew clamping.
- `k250_show.py` — setlists that chain patterns in one BLE session; `k250_stop.py` — panic stop;
  `k250_ctl.py` — FIFO-driven persistent link.
- `limits.json` — the safety contract, enforced in code rather than described in prose, plus the
  README guidance: **at your own risk, start low and build, and percentages do not transfer
  between pad placements.**
