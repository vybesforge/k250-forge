#!/usr/bin/env python3
"""hr_link: the ORDER guard must actually fire, and --check must never link anything.

The guard is the whole point of the helper — linking the strap before the block claims the
adapter's discovery and makes the block's own scan fail. If this test goes red, models will
start hitting that trap again.
"""
import os
import sys
import unittest
import uuid
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "skill" / "vfk250" / "scripts"))
os.environ.setdefault("K250_HR_ADDR", "F0:99:19:73:25:6C")

import hr_link  # noqa: E402


def _unmatchable() -> str:
    """A driver name no command line can contain — so `ps` can't self-match it.

    A LITERAL bogus name is useless here: `ps -eo cmd` lists the test process itself, whose
    command line contains that literal.
    """
    return "zz-" + uuid.uuid4().hex + ".py"


class HrLinkTest(unittest.TestCase):
    def setUp(self):
        self._drivers = hr_link.BOX_DRIVERS
        self._connected = hr_link.connected

    def tearDown(self):
        hr_link.BOX_DRIVERS = self._drivers
        hr_link.connected = self._connected

    def test_bogus_driver_list_reads_as_no_block(self):
        hr_link.BOX_DRIVERS = (_unmatchable(),)
        self.assertFalse(hr_link.box_running())

    def test_a_present_name_reads_as_a_block(self):
        hr_link.BOX_DRIVERS = ("ps",)          # always present in `ps -eo cmd`
        self.assertTrue(hr_link.box_running())

    def test_no_block_refuses_and_never_touches_the_strap(self):
        hr_link.BOX_DRIVERS = (_unmatchable(),)
        touched = []
        hr_link.connected = lambda a: touched.append(a) or False
        self.assertEqual(hr_link.main([]), 3)
        self.assertEqual(touched, [], "must REFUSE before it tries to link anything")

    def test_check_is_read_only(self):
        hr_link.connected = lambda a: False
        self.assertEqual(hr_link.main(["--check"]), 0)

    def test_already_linked_is_a_noop(self):
        """A block is up and the strap is already linked -> nothing to do, exit 0.

        `stray_holders` and `holder` ARE stubbed: both read real state (the process table and the
        pidfile), so any live session -- a warm one holds hr_link on purpose -- makes this
        refuse instead of no-op, and the test fails for reasons unrelated to the code under
        test. Caught by running the suite mid-session, with the box warm.
        """
        keep = (hr_link.BOX_DRIVERS, hr_link.connected, hr_link.stray_holders, hr_link.holder)
        hr_link.BOX_DRIVERS = ("ps",)          # a block is up
        hr_link.connected = lambda a: True
        hr_link.stray_holders = lambda: []
        hr_link.holder = lambda: None           # ...and no pidfile holder either
        try:
            self.assertEqual(hr_link.main([]), 0)
        finally:
            (hr_link.BOX_DRIVERS, hr_link.connected, hr_link.stray_holders,
             hr_link.holder) = keep

    def test_a_check_probe_is_not_a_holder(self):
        """`--check` is documented safe to run at ANY time, so it must never read as a holder.

        It did. A wrapper that polls `--check` while hr_link starts made hr_link REFUSE against
        its own probe ("another hr_link (pids [..]) already holds the adapter") -- and the probe
        is exactly the thing you reach for when a link will not come up.
        """
        real = hr_link._run
        hr_link._run = lambda cmd: (
            "  111 python3 /x/scripts/hr_link.py\n"                  # a real holder
            "  222 python3 /x/scripts/hr_link.py --check\n"           # a probe
            "  333 python3 /x/scripts/hr_link.py --release\n"         # a release
            "  444 bash -c 'python3 /x/scripts/hr_link.py'\n"         # a shell wrapper
        )
        try:
            found = hr_link.stray_holders()
        finally:
            hr_link._run = real
        self.assertEqual(found, [111], f"{found} — only a real holder counts")


if __name__ == "__main__":
    unittest.main(verbosity=2)
