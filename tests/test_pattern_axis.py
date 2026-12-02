#!/usr/bin/env python3
"""Every pattern's MA request has to land INSIDE the axis the box actually has.

The MA axis is the box's own, 0..`ma_top` (100 -- there is no second axis any more), so
`--frequency`). It is the axis the whole pattern vocabulary is written against, with 0 at
the buzziest end and the top the slow, heavy one.

`ma()` clamps to that axis BEFORE it maps onto the box, so a request above the top is
silent and invisible in the log: eight patterns with eight different names can all deliver
the same character, and the write just reads as the ceiling. A pattern asking for more than
the axis has is therefore a pattern whose character never happens.

So: no MA request may exceed the axis. Either it is axis-relative (`pl.ma_top`) or it is a
literal inside the axis.

No radio, no box.

Run: python3 tests/test_pattern_axis.py
"""
import ast
import asyncio
import os
import sys
import tempfile

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
SCRIPTS = os.path.join(ROOT, "skill", "vfk250", "scripts")
sys.path.insert(0, SCRIPTS)

SCRATCH = tempfile.mkdtemp(prefix="k250-axis-test-")
os.environ["XDG_CACHE_HOME"] = SCRATCH

try:
    import bleak  # noqa: F401
except ModuleNotFoundError:
    sys.modules["bleak"] = type(sys)("bleak")
    sys.modules["bleak"].BleakClient = object

import k250_play as play                # noqa: E402
import k250_codec as codec              # noqa: E402

FAILS = []


def check(name, cond, detail=""):
    print(("  ok    " if cond else "  FAIL  ") + name +
          (f"   [{detail}]" if detail and not cond else ""))
    if not cond:
        FAILS.append(name)


# ------------------------------------------------------- the default axis top
AXIS = play.Player(None, 100.0).ma_top      # the documented default apex
check("the MA axis tops out at 100 by default (the box's own)", AXIS == 100.0, str(AXIS))


# ------------------------------------------------------------- static: source
def test_no_v1_ma_literals():
    print("\nsource: no MA request reaches past the axis")
    tree = ast.parse(open(os.path.join(SCRIPTS, "k250_play.py"), encoding="utf-8").read())
    off = []
    for node in ast.walk(tree):
        if (isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute)
                and node.func.attr in ("ma", "ma_ch")):
            for a in ast.walk(node):
                if (isinstance(a, ast.Constant) and isinstance(a.value, (int, float))
                        and not isinstance(a.value, bool) and a.value > AXIS):
                    off.append((node.lineno, a.value))
    check("no numeric MA literal above the axis", not off, str(off))


# ------------------------------------------------------------ runtime: the real
class FakeBox:
    def __init__(self):
        self.sent = []

    async def send(self, obj):
        self.sent.append(obj)

    @property
    def ma_writes(self):
        return [int(o["MA"]) for o in self.sent if "MA" in o]


async def probe(name, secs=0.6):
    """Run one pattern against a stub box; return (requested, delivered) MA values."""
    box = FakeBox()
    pl = play.Player(box, 85.0)
    pl.ma_top = AXIS
    pl.channels = [0]
    pl.deadline = None
    pl.level_ref[0] = 20.0
    pl.level_now[0] = 20.0
    asked = []
    real_ma = pl.ma

    async def spy(v):
        asked.append(float(v))
        return await real_ma(v)

    pl.ma = spy
    await play.PATTERNS[name](pl, 10.0, 20.0, secs)
    return asked, box.ma_writes


async def test_patterns_stay_inside():
    print("\nruntime: the heavy patterns ask for the ceiling and the box gets 100")
    for name in ("heartbeat", "groove", "verge", "metronome", "heavy", "dread",
                 "edging_wave", "edging_continuous", "jelly", "drift",
                 "pulse", "ration", "creep", "cooldown", "map", "rain"):
        asked, got = await probe(name)
        check(f"{name}: nothing asked past the axis",
              asked and max(asked) <= AXIS, f"asked max={max(asked) if asked else None}")
        check(f"{name}: nothing delivered past the box's apex",
              not got or max(got) <= 100, f"got max={max(got) if got else None}")


def test_engine_is_a_library():
    """One driver. The engine used to carry a second, single-channel entry point
    AND a limits/session reader that only that entry point could reach — so on every
    real path (run_block, the web app) nothing read the limits file at all."""
    print("\nthe engine is a library, not a second driver")
    src = open(os.path.join(SCRIPTS, "k250_play.py"), encoding="utf-8").read()
    check("no module-level main()", "async def main(" not in src)
    check("no __main__ block", '__main__' not in src)
    for gone in ("FW_AXES", "UNKNOWN_AXES", "ma_out_max", "pw_scale", "pa_writable",
                 "find_limits", "load_limits", "apply_limits", "session_reserve",
                 "limits.json", "set_pattern", "read_state", "prepare_channels"):
        check(f"the engine no longer carries {gone}", gone not in src)
    check("the one driver is still there",
          os.path.isfile(os.path.join(SCRIPTS, "k250_play2.py")))
    check("and it is what the launcher runs",
          "k250_play2.py" in open(os.path.join(SCRIPTS, "run_block.py"),
                                  encoding="utf-8").read())


def test_v1_pattern_is_gone():
    print("\nhr_follow is gone from the vocabulary")
    check("hr_follow is not launchable", "hr_follow" not in play.PATTERNS)
    check("hr_follow is not in the codec's name set", "hr_follow" not in codec.PATTERN_NAMES)
    check("the driver's table still matches the codec",
          set(play.PATTERNS) == set(codec.PATTERN_NAMES),
          f"{len(play.PATTERNS)} vs {len(codec.PATTERN_NAMES)}")


async def main():
    test_no_v1_ma_literals()
    await test_patterns_stay_inside()
    test_engine_is_a_library()
    test_v1_pattern_is_gone()
    print()
    if FAILS:
        print(f"PATTERN AXIS: FAIL — {len(FAILS)} check(s): {FAILS}")
        return 1
    print("PATTERN AXIS: PASS — all checks")
    return 0


if __name__ == "__main__":
    raise SystemExit(asyncio.run(main()))
