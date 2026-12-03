#!/usr/bin/env python3
"""HR-107 regression: a stale heart rate must never be shown, or acted on, as current.

What happened: a foreground tool timeout killed the HR chain; `hr-live.json` kept the LAST beat
(107); a model `cat`'d it and told the wearer "your HR is 107". The fix is in three places and
this pins each one:

  * `hr_feed.hr_now()` -- the single reader. Live = `HR 86 (live, 1s old)`. Anything older
    than ~5 s, a stopped feed, or no file at all = `NO LIVE HR (...)`, never a bare number.
  * `hr_feed.mark_stopped()` -- teardown flags the file; `read_hr()` then returns (None, None),
    so `hr_modes` treats it as no HR at all.
  * the file is a small capped ring (60 beats), rebuilt every session: it cannot grow.

No radio, no box; scratch dir only.   Run: python3 tests/test_hr_stale.py
"""
import json
import os
import sys
import tempfile
import time

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from hr_feed_loader import load_feed  # noqa: E402

FAILS = []


def check(name, ok, detail=""):
    print(("  ok    " if ok else "  FAIL  ") + name + (f"   [{detail}]" if detail and not ok else ""))
    if not ok:
        FAILS.append(name)


def main():
    feed = load_feed()
    d = tempfile.mkdtemp(prefix="hr-stale-")
    f = os.path.join(d, "hr-live.json")
    now = time.time()

    print("hr_now: one honest line")
    check("no file -> NO LIVE HR (no sample yet)",
          feed.hr_now(f).startswith("NO LIVE HR (no sample yet"), feed.hr_now(f))
    feed.write_hr(f, 86)
    now = feed.read_sample(f)["t"]            # the beat's own clock, so the ages are exact
    out = feed.hr_now(f, running=True)
    check("fresh beat -> `HR 86 (live, Ns old)`", out.startswith("HR 86 (live, "), out)
    out = feed.hr_now(f, now=now + 4, running=True)
    check("4 s old is still live", out.startswith("HR 86 (live, "), out)
    out = feed.hr_now(f, now=now + 240, running=False)
    check("4 min old, feed gone -> `NO LIVE HR (last 86, 4m old, feed stopped)`",
          out == "NO LIVE HR (last 86, 4m old, feed stopped)", out)
    out = feed.hr_now(f, now=now + 30, running=True)
    check("30 s old with the feed running says the watch is not broadcasting",
          out.startswith("NO LIVE HR (last 86, 30s old") and "Broadcast HR" in out, out)
    for stale in (6, 30, 3600):
        out = feed.hr_now(f, now=now + stale, running=False)
        check(f"{stale}s old is never printed as current", not out.startswith("HR "), out)

    print("\nstopped record: the last beat is kept for diagnosis but is NOT live")
    feed.mark_stopped(f)
    check("read_hr -> (None, None) once stopped", feed.read_hr(f) == (None, None))
    out = feed.hr_now(f)
    check("hr_now says feed stopped even though the beat is 0s old",
          out.startswith("NO LIVE HR (last 86,") and "feed stopped" in out, out)
    check("the stopped record still holds the last beat", feed.read_sample(f)["hr"] == 86)
    feed.write_hr(f, 90)
    check("a new session's first beat clears the stopped flag", feed.read_hr(f)[0] == 90)

    print("\nthe old failure, verbatim: a 107 from minutes ago")
    with open(f, "w") as fh:
        json.dump({"hr": 107, "t": now - 240}, fh)
    out = feed.hr_now(f, running=False)
    check("it reads NO LIVE HR (last 107, 4m old, feed stopped)",
          out == "NO LIVE HR (last 107, 4m old, feed stopped)", out)

    print("\nhr_modes treats stopped / stale / missing as no heart rate")
    scripts = os.path.dirname(feed.__file__)
    sys.path.insert(0, scripts)
    import hr_modes as hm
    hm.TRACE = f
    feed.write_hr(f, 77)
    hr, age = hm.hr_now()
    check("a live beat is read", hr == 77 and age is not None and age <= hm.STALE, f"{hr},{age}")
    feed.mark_stopped(f)
    check("stopped -> (None, None): the game holds the floor", hm.hr_now() == (None, None),
          str(hm.hr_now()))
    check("missing -> (None, None)", (setattr(hm, "TRACE", os.path.join(d, "nope.json")),
                                      hm.hr_now())[1] == (None, None))

    print("\nthe ring: capped at 60, rebuilt each session, no growth")
    ring = []
    for i in range(200):
        ring = (ring + [60 + i % 40])[-feed.RECENT_N:]
        feed.write_hr(f, 60 + i % 40, ring)
    rec = feed.read_sample(f)
    check("60 recent beats, not 200", len(rec["recent"]) == 60 == feed.RECENT_N, str(len(rec["recent"])))
    size = os.path.getsize(f)
    check("the file stays small (< 600 bytes)", size < 600, str(size))
    feed.write_hr(f, 70)                       # a new session writes without a ring
    check("a new session starts a fresh ring (no carry-over)", "recent" not in feed.read_sample(f))

    print()
    if FAILS:
        print(f"HR STALE: FAIL — {len(FAILS)} check(s): {FAILS}")
        return 1
    print("HR STALE: PASS — a stale heart rate is never shown or used as current")
    return 0


if __name__ == "__main__":
    sys.exit(main())
