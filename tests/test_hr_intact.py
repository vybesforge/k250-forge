#!/usr/bin/env python3
"""The HR stack is a promise: it must not vanish quietly.

A deletion can take a working feature with it, and nothing here would notice. `hr_follow`
went (it read its settings from the controller's environment) and the rest of the HR path
must not follow it, so:

So this pins the whole HR surface by name:

  * hr_link.py   — hold the strap link (its whole trick is holding discovery ON)
  * hr_drive.py  — FEED a live HR trace, or DRIVE the block's level off it
  * hr_modes.py  — the games: mirror, punish, earned, gate, cooldown, mixed, reverse + tour
  * `mirror`     — the engine pattern that paces beats at the wearer's own heart rate
  * `_mirror_trace` — the reader the feed writes for, without which `mirror` is deaf

No radio, no box.

Run: python3 tests/test_hr_intact.py
"""
import ast
import os
import sys

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
SCRIPTS = os.path.join(ROOT, "skill", "vfk250", "scripts")
sys.path.insert(0, SCRIPTS)

FAILS = []
HR_SCRIPTS = ("hr_link.py", "hr_drive.py", "hr_modes.py")
GAMES = {"mirror", "punish", "earned", "gate", "cooldown", "mixed", "reverse"}


def check(name, cond, detail=""):
    print(("  ok    " if cond else "  FAIL  ") + name +
          (f"   [{detail}]" if detail and not cond else ""))
    if not cond:
        FAILS.append(name)


def source(fn):
    return open(os.path.join(SCRIPTS, fn), encoding="utf-8").read()


def test_files_present_and_parse():
    print("\nthe three HR scripts are here and still parse")
    for fn in HR_SCRIPTS:
        path = os.path.join(SCRIPTS, fn)
        ok = os.path.isfile(path)
        check(f"{fn} exists", ok)
        if ok:
            try:
                ast.parse(source(fn))
                check(f"{fn} parses", True)
            except SyntaxError as e:
                check(f"{fn} parses", False, str(e))


def test_games():
    print("\nthe games are all still launchable, tour included")
    import hr_modes as hm
    check("the seven games are defined", set(hm.MODES) == GAMES,
          f"{sorted(set(hm.MODES))} vs {sorted(GAMES)}")
    check("every game has a blurb", set(hm.BLURB) >= GAMES,
          f"{sorted(set(hm.BLURB))}")
    check("`tour` is still handled (all of them back to back)",
          '"tour"' in source("hr_modes.py"))


def test_the_link_and_the_feed():
    print("\nthe strap link and the HR feed are intact")
    check("hr_link still names the box drivers it refuses to collide with",
          "BOX_DRIVERS" in source("hr_link.py"))
    check("hr_link still exposes --check / --release",
          "--check" in source("hr_link.py") and "--release" in source("hr_link.py"))
    drv = source("hr_drive.py")
    check("hr_drive still has both roles (FEED and DRIVER)",
          "--feed-only" in drv and "--trace" in drv and "--cap" in drv)


def test_the_engine_half():
    print("\nthe engine's half of the HR path survived the purge")
    import k250_play as play
    check("`mirror` is still a launchable pattern", "mirror" in play.PATTERNS)
    check("`_mirror_trace` still exists (the feed's reader)",
          hasattr(play, "_mirror_trace"))
    check("`hr_follow` is gone from the vocabulary",
          "hr_follow" not in play.PATTERNS)
    check("the games send the MA itself — one axis, no unit conversion anywhere",
          'send("speed", ma=' in source("hr_modes.py")
          and "box_ma" not in source("hr_modes.py")
          and "ma_top" not in source("hr_modes.py"))


def main():
    test_files_present_and_parse()
    test_games()
    test_the_link_and_the_feed()
    test_the_engine_half()
    print()
    if FAILS:
        print(f"HR INTACT: FAIL — {len(FAILS)} check(s): {FAILS}")
        return 1
    print("HR INTACT: PASS — all checks")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
