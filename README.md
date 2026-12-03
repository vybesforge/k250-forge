# vfk250

**Drive the Kink K250-4S e-stim box from an AI agent or a browser** — single or
dual channel, with hard safety rails.

Two halves, one repo:

| | what | who it's for |
|---|---|---|
| [`skill/vfk250/`](skill/vfk250/) | A [Hermes Agent](https://hermes-agent.nousresearch.com/docs) skill: lean V2 driver manual + self-contained scripts | any Hermes profile — drop it in the skills directory and the agent can drive the box |
| [`web/`](web/) | Companion web app: FastAPI bridge + single-page UI (chat personas, per-channel ceilings, stim queue, portrait generation) | anyone — runs standalone, no Hermes required |

This repo holds the BLE driver, the Hermes skill, and the companion web UI
(Apache-2.0, see [NOTICE](NOTICE)). Firmware **2.x only**. The front door for the
skill is `scripts/k250` (Linux/macOS: `bash`, `sh` or `python3`; Windows: `k250.cmd`
or `py scripts\k250 ...`).

V2 adds:

- **One front door** — `scripts/k250`. A control queue (`control/NNNNNNNNN.json`) carries
  mid-scene messages; one ceiling per channel is applied at the final write. `zero` is
  not stop; there is no `pause`/`resume`.
- **One driver, one or two channels** — `k250_play2.py` gives every channel its
  own waveform frame and ceiling; AC-select + power writes are atomic under one
  lock, so a value can never land on the wrong channel.
- **Caller ceilings** — the cap comes from the wearer's word this session, enforced
  in both the launcher and the driver. No limits file to drift.
- **Detached HR games** — `k250 game MODE CAP SECS` starts the chain in the background and
  returns at once; `k250 hr` is the only way to read the heart rate (it will not present a
  stale sample as current); `k250 game stop` ends it. A game and a pattern never run together.
  The HR strap link is Linux-only (`bluetoothctl`); driving the box works on all three OSes.
- **Honest channel detection** — plug status is read from the box's `CA` array
  (the `PA` pattern slots lie about it; see the protocol reference).
- **Fail-closed everywhere** — unknown firmware, unplugged requested channel,
  busy link, bad arguments: refuse, report once, never retry, never degrade
  silently.
- **Host-portable** — Linux (BlueZ), Windows (WinRT) and macOS. The ownership
  check and the stop use whichever the host offers (`/proc` + `bluetoothctl`,
  the CIM process list + the present Bluetooth PnP tree, or `ps -eo` +
  `system_profiler`); the driver itself is one code path everywhere.
- **Loopback by default** — the web bridge listens on `127.0.0.1` and gates
  state-changing requests on `Origin`; exposing it past loopback is deliberate
  and, being unauthenticated, yours to protect. A stop is CONFIRMED only when the
  box echoes `PW=0`, and a driver that can't confirm zero exits with an
  unconfirmed-zero code rather than claiming success.

## The safety contract

1. A ceiling is obtained from the wearer **per session**; nothing drives without one.
2. Channel 1 only unless the wearer says channel 2 is wired and placed. **Current never crosses the heart or chest.**
3. The stop word (default `red`) is absolute: stop once, verify a fresh zero echo (`STATE: {"PW": 0}` in the log); if the box is unreachable it is NOT off — power it off physically (hold any knob ~2 s).
4. One BLE client at a time; a busy link is reported, never competed with.
5. A failed attempt is reported once. No retries, no escalation, never raise power to diagnose silence.

## Quick start

```bash
# driver environment (bleak)
python3 -m venv ~/.vfk250 && ~/.vfk250/bin/pip install bleak
export VK250_PY=~/.vfk250/bin/python
K=skill/vfk250          # or the installed skill folder

# read-only ownership/link check
$K/scripts/k250 link

# one bounded block: 30% for 5 minutes, ceiling 50
$K/scripts/k250 block --cap 50 --level 30 --secs 300 --pattern tide

# one bounded block with a power envelope: 10% floor, 25% peak
$K/scripts/k250 block --cap 50 --level 25 --base 10 --peak 25 --secs 300 --pattern swell

# heart-rate game (background; returns at once). Check with k250 hr; never cat hr-live.json.
$K/scripts/k250 game earned 80 300
$K/scripts/k250 hr
$K/scripts/k250 game stop

# stop the box (kills any driver, zeroes every plugged channel, prints confirmation)
$K/scripts/k250 stop
```

On Windows the driver venv lives under `Scripts\` instead of `bin/`. The `k250` script is an sh/python polyglot, so use `k250.cmd` or `py scripts\k250 ...` (do not run it with cmd.exe as a batch file). Driving the box works on Windows, macOS and Linux; the HR strap link (`k250 game`) is Linux-only (`bluetoothctl`).

```powershell
py -m venv $HOME\.vfk250
& "$HOME\.vfk250\Scripts\python.exe" -m pip install bleak
$env:VK250_PY = "$HOME\.vfk250\Scripts\python.exe"
$K = "skill\vfk250"   # or the installed skill folder

& $env:VK250_PY $K\scripts\k250 link
& $env:VK250_PY $K\scripts\k250 block --cap 50 --level 30 --secs 300 --pattern tide
& $env:VK250_PY $K\scripts\k250 stop
# or:  $K\scripts\k250.cmd link
```

Full operating manual: [`skill/vfk250/SKILL.md`](skill/vfk250/SKILL.md).
Before publishing any change: [`docs/ON-THE-BOX.md`](docs/ON-THE-BOX.md) — the hardware gate the unit tests cannot cover.
Testing 4.x end to end: run the suite (`K250_SKIP_ADAPTER_CYCLE=1 K250_TOUR_TEST=1; for t in tests/test_*.py; do python3 "$t" || echo FAIL $t; done`)
and then `docs/ON-THE-BOX.md`, which is the gate. Nothing here drives the radio.
Protocol details and firmware traps: [`skill/vfk250/references/protocol.md`](skill/vfk250/references/protocol.md).
Web app setup: [`web/README.md`](web/README.md).

## Hardware

[Kink K250-4S](https://kinkstore.com) 4-channel e-stim box, firmware
**2.x only** — the driver refuses any other major. Update at
https://www.kinkstore.com/estim/firmware/ . BLE name `Kx250-4S`. Hosts: Linux (BlueZ), Windows
(WinRT) and macOS —
all verified against real hardware. Before a session, set the box's own **Pattern = Stroke** and
**Ramp Time = 0** by hand (neither is readable or settable over BLE on fw 2.x). The box powers
itself off after ~10 min at PW 0; park at PW 1 between scenes. Nothing here is medical advice;
the wearer owns every limit.

## License

Apache-2.0 — see [LICENSE](LICENSE) and [NOTICE](NOTICE).
