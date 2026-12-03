# K250-4S protocol (load only when debugging)

BLE name `Kx250-4S`; the address changes on every power-cycle — discover by name, never hardcode.
One characteristic `086e0001-7935-0d3a-ca91-bfb0c8c34043` (write + notify), compact JSON. A read
is the same key with an empty value. fw **2.x only** (anything else is refused; so is a missing `FV`).

| key | meaning | value |
|---|---|---|
| `PW` | power on the channel `AC` selected | `"0".."100"`, the percent itself. Not in read-all: ask `{"PW":""}` |
| `MA` | Multi-Adjust, the character axis | `"0".."100"`: 0 slow, 100 fast |
| `AC` | selected channel | `"0".."3"`; refused if unplugged |
| `CA` | per-channel status | `["Active","Unplugged",..]` — the ONLY plug truth; ask it explicitly |
| `MP` | master power cap (box `L-05..L-100`) | caps everything in hardware |
| `PA`, `GP` | pattern slots / pattern list | **not settable, not truthful** (below) |
| `FV`,`BC`,`ER` | firmware, battery %, error text | read-only |

Every accepted write is echoed as a one-key object (`{"PW": 45}`).

## The box's own pattern: set by hand, cannot be read or set over BLE
Checked again on fw 2.00.09 (2026-12-02), box on `Stroke`: `PA` always reads `["Rhythm","UNPLUG'D",..]`
whatever the box shows. 14 write forms (array of 4, plain string, 1-element list, GP index as int/str,
object, `PA`+`AC` together, `GP` write, unknown keys `PT`/`PN`/`PR`) were all answered with that same
constant `PA` (or the unchanged `GP` list, or `{}`), and changed nothing — a control `MA` write latched
in the same session. So: the wearer sets the pattern to **Stroke** on the box, and sets **Ramp Time to
0** (also not reachable over BLE; otherwise a power rise lags ~1 s). Blank slot rejects power; never Manual.
Same result on 2.00.08b in October. Only v1 firmware accepted `PA` (support dropped).

## Behaviour that bites
- `PW`/`MA` are held per channel. Several channels = `AC` then write, atomic under one lock.
- Plug detection: `CA` only. `AC=n` is refused while n is unplugged.
- The box powers itself OFF after ~10 min at PW 0 (keepalive zeros don't count). Park at PW 1.
- Two names collide: wire `PA` = the box's **Pattern**; the box's **Pulse Adjust** is not mapped at all.
- A value over 100 clamps and sits there silently (`tests/test_speed_axis.py` pins the axis).

## Our side
- Control = append-only queue: `control/NNNNNNNNN.json` per message, `ack/NNNNNNNNN.json` per ack. The
  driver reads in seq order, `kill` first; any `level` lifts a `zero`; nothing lifts a `kill`. `pattern`
  swaps every driven channel (`--channel N` for one). `control.json`/`control-ack.json` mirror the latest.
- `driver-state.json` = what the driver plays; `hr-game.lock` = a game owns the power (carriers: flat, tide).
- One ceiling per channel (`--cap`/`--cap2`), applied once at the final write under the lock, after scaling
  and slew, floored to an integer (12.6 → 12). AC is re-sent every ~2 s and on every zero; MA after `speed`.

## Connection
- Advertises only while awake with the LCD on (**Options → Remote App Control**); asleep = invisible.
- On connect: subscribe, send read-all, WAIT for `FV` (re-ask every ~3 s, up to ~12 s).
- One BLE client at a time. `link_status.py` answers "is a driver running / is the box connected" on
  Linux (BlueZ), Windows (WinRT: a PnP node exists only while CONNECTED) and macOS.
- Windows venv python: `$HOME\.vfk250\Scripts\python.exe` (set `$env:VK250_PY`). Front door: `k250.cmd` or `py scripts\k250 ...`. The HR strap link is Linux-only; driving the box works on all three hosts.

## The BlueZ wedge (why the adapter cycle is ×3)
After any connect/disconnect, bleak can raise `org.bluez.Error.InProgress` on the next scan while BlueZ
says `Discovering: no`; `find()` then fails in ~2 s and looks like "box gone". `run_block.py` cycles the
adapter ×3 on Linux when IDLE (the controller can re-enumerate mid-cycle, so one pass doesn't stick;
`K250_SKIP_ADAPTER_CYCLE=1` skips). It drops every link, so never mid-scene. A strap visible in discovery
but refusing to connect is this, almost always.
