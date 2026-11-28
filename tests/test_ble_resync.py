"""A malformed notification must not wedge the BLE reader forever.

The reader appended every packet to a buffer and cleared it only when the whole
buffer parsed. One frame that could never parse — a bit of junk on the wire, or a
lost opening brace — therefore stayed in front of every later frame: nothing parsed
again, `last` froze at the last good state, and the driver went on reporting a box
that had moved on. A silently stale reading is exactly what the skill forbids
(the driver must never act on a remembered state).

`_take_object` now re-syncs to the LAST `{` when a frame cannot parse, drops junk
with no brace at all, and caps the buffer. A frame that is merely split across
packets still just waits.

Run: venv/bin/python tests/test_ble_resync.py
"""
import json
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
from k250_ble import K250, _take_object                  # noqa: E402


def main():
    checks, fails = [], []

    def check(label, ok, note=None):
        checks.append((label, ok, note))
        if not ok:
            fails.append(label)

    # a whole object parses, and the buffer is emptied
    obj, rest = _take_object('{"PW": 0}')
    check("a whole object parses", obj == {"PW": 0}, obj)
    check("a whole object leaves nothing behind", rest == "", repr(rest))

    # a frame split across packets must wait, not be discarded
    obj, rest = _take_object('{"AC": 0, "MA"')
    check("a split frame yields nothing yet", obj is None, obj)
    check("a split frame is KEPT for the rest", rest == '{"AC": 0, "MA"', repr(rest))
    obj, rest = _take_object(rest + ': 0}')
    check("the rest of a split frame then parses", obj == {"AC": 0, "MA": 0}, obj)

    # junk with no brace is dropped, not accumulated
    obj, rest = _take_object("\x01\x02nonsense")
    check("brace-less junk is dropped", obj is None and rest == "", repr(rest))

    # THE BUG: junk in front of a good frame. Old code kept the junk forever.
    obj, rest = _take_object('??{"PW": 0}')
    check("junk in front of a good frame still yields the frame", obj == {"PW": 0}, obj)
    check("...and clears the buffer", rest == "", repr(rest))

    # two objects arriving together: the reader must not wedge, latest wins
    obj, rest = _take_object('{"PW": 3}{"PW": 0}')
    check("two objects together do not wedge", obj is not None, obj)
    check("two objects together yield the LAST", obj == {"PW": 0}, obj)

    # a buffer that grows without a parse is capped, so junk cannot eat memory
    obj, rest = _take_object("{" + "x" * 9000)
    check("an over-long unparseable buffer is dropped", obj is None and rest == "", repr(rest))

    # and the reader class actually uses it: a good frame after junk is seen
    class C:
        def start_notify(self, *a):
            pass
    k = K250(C())
    k._on_notify(None, b'\x00garbage')
    k._on_notify(None, b'{"PW": 0}')
    check("K250._on_notify recovers from a junk frame", k.last == {"PW": 0}, k.last)

    # a split frame through the reader still ends up in `last`
    k2 = K250(C())
    k2._on_notify(None, b'{"AC": 0, "M')
    check("K250._on_notify holds a split frame", k2.last is None, k2.last)
    k2._on_notify(None, b'A": 0}')
    check("K250._on_notify completes a split frame", k2.last == {"AC": 0, "MA": 0}, k2.last)

    for label, ok, note in checks:
        print(f"  {'ok  ' if ok else 'FAIL'}  {label}" + (f"  — {note}" if note else ""))
    print()
    if fails:
        print(f"BLE RESYNC: FAIL ({len(fails)} of {len(checks)} checks)")
        return 1
    print(f"BLE RESYNC: PASS — all {len(checks)} checks")
    return 0


if __name__ == "__main__":
    sys.exit(main())
