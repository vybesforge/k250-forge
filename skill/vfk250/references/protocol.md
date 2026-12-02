# K250-4S protocol reference

BLE device name `Kx250-4S`. The address is random/static and changes on every power-cycle —
never record or hardcode a MAC; discover by name.

## Host → device writes (compact JSON on the write characteristic)

| key | meaning | value |
|---|---|---|
| `PW` | Power, on the channel selected by `AC` | `"0".."100"`, the percent itself. **The dangerous direction is x100** — a 30 % run would be 0.3 %. Software cannot check it (read-all does not report `PW`), so re-check this axis first after any firmware change. |
| `MA` | Multi-Adjust = the character axis | `"0".."100"`: `0` SLOW, `100` FAST |
| `PA` | The box's **Pattern** slots, array of 4 — see the naming table below. NOT Pulse Adjust | writes refused; the value is junk |
| `AC` | Selected/active channel | `"0".."3"` — refused for an unplugged channel |
| `MP` | Master power cap (box UI `L-05`..`L-100`) | caps every channel regardless of software |
| `CA` | Per-channel status | `["Active","Unplugged",...]` — request it explicitly: `{"CA": ""}` |
| `GP` | Pattern list (dropdown source) | read it, never assume it — it changes between firmware |
| `FV` | Firmware version (read-only) | e.g. `"2.00.09--v2.00.09"` |
| `BC` | Battery % | integer |
| `ER` | Error code | `"0"` normal |

Device → host: every accepted write is echoed as a one-key JSON object (`STATE: {"PW": 45}`);
a read-all returns the combined state object.

This driver is **2.x only**: it refuses any firmware whose major is not 2, and refuses outright
when `FV` never arrives.

## Channel semantics

- `PW`/`MA` writes apply to the channel selected by `AC`. Multi-channel driving = alternate
  `AC` then write, serialized so select+write is atomic.
- The box HOLDS `PW` and `MA` per channel once written. A PATTERN CHANGE (`PA`) zeroes that
  channel's power and frequency.
- A BLANK pattern slot rejects power writes (echoes `{"PW": 0}`). A slot set to one of the box's
  own waveforms runs that generator, and **that is the state `MA` dials** — set every driven
  channel's slot **by hand** to **`Stroke`** (`Intense` as fallback). Not `Manual`: it is the
  wrong slot for this driver, and the character axis then has nothing to act on.
- **Plug detection: only `CA` is authoritative.** Ask it explicitly. `PA` says `UNPLUG'D` for
  channels `CA` calls `Active`, and every `PA` slot reads `Rhythm` whatever is selected — so
  neither is a read of anything; ask the wearer.
- `AC=n` is refused while channel n is unplugged.
- One message slot: `control.json` holds a single message, so back-to-back posts clobber each
  other — wait for each ack.

## Character: one axis, and it is the box's

`PW` and `MA` are both the box's own `0..100`, sent as the number written — no scaling, no apex
of our own, no inversion. `k250_control.py speed N` sends that number and the ack echoes it
(`SPEED -> 50 locked`).

The one way to get it wrong: nothing rescales, so a value over the top just clamps and sits
there, silently. `tests/test_speed_axis.py` asserts no MA literal in the engine is over the axis.

### Three names that collide

| on the BOX | on the wire | range | what it is |
|---|---|---|---|
| **Pattern** — Rhythm, Stroke, Manual, Climb, … | `PA` (array of 4 names) | — | which of the BOX's own waveforms runs |
| **Multi Adjust** | `MA` | `"0".."100"` | the character / frequency dial |
| **Pulse Adjust** | *not mapped* | `-100 … 0 … +100` | a second character dial |
| Power | `PW` | `"0".."100"` | the level |

So the wire key `PA` is the box's **Pattern**, while the box's **PA** is **Pulse Adjust**. Read
the column, not the letters — the collision is the firmware's, not ours.

- The box's **Pattern** cannot be read or written over BLE: set it by hand.
- **Pulse Adjust** is not reachable over BLE: no key carries it.

## Connection lifecycle

- The box advertises only while awake with the LCD on (**Options → Remote App Control**). A
  sleeping box is invisible: not connected ≠ off.
- On connect: subscribe to notifications, send read-all, and WAIT for `FV` before trusting any
  axis (early partial replies can be empty). Re-ask every ~3 s for up to ~12 s before declaring
  a read timeout.
- ONE BLE client at a time; two concurrent drivers corrupt each other's channel selection. Check
  ownership first (`link_status.py`).
- Host support — Linux (BlueZ), Windows (WinRT through bleak) and macOS, all three verified.
  `link_status.py` answers the same two questions on each (running driver processes; is the box
  connected) with the platform's own tools. On Windows a Bluetooth PnP node exists only while
  the peripheral is CONNECTED, so that listing IS the live-link signal; a non-paired Web
  Bluetooth link is invisible to it.

## The BlueZ wedge (and why the cycle is ×3)

After **any** connect/disconnect the adapter can wedge. The signature: bleak raises
`org.bluez.Error.InProgress` on the *next* scan while BlueZ still reports `Discovering: no`,
and `find()` then fails in ~2 s regardless of the timeout — so it reads as "the device is
gone" when the adapter is the thing that is stuck.

Fix, **before every block or HR attempt, not after it breaks**:

```bash
for i in 1 2 3; do bluetoothctl power off; sleep 2; bluetoothctl power on; sleep 2; done
```

Three times, not one — the controller can re-enumerate while it cycles (the Realtek 0bda:a760 on
this box went hci4→hci8→hci10→hci0), which is why a single pass does not stick. It drops the box
link, so redo the block afterwards — and note the
wedge *returns* after the strap drops mid-scene, so a second HR attempt needs the cycle
again. A strap that is plainly visible in discovery but will not connect is this, almost
always.
