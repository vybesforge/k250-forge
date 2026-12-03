#!/usr/bin/env python3
"""test_hr_modes.py — the HR game loop, with no radio and no box.

Checks the parts that must not lie:
  * every mode's POWER stays inside the caller's cap and its MA inside the box axis
  * the MA map runs the right way (more beats -> higher box MA, and the driver's
    `speed` units are the inverse of its own scaling)
  * the control channel is acked (a running driver) vs refused (nobody listening) —
    the difference between "the driver did it" and "nothing was sent"
  * the HR trace is read fresh, and a stale trace is detectable

Prints a verdict and exits non-zero on failure. Run with any python3 (no deps).
"""
import json
import os
import sys
import tempfile
import threading
import time

HERE = os.path.dirname(os.path.abspath(__file__))
SCRIPTS = os.path.join(HERE, "..", "skill", "vfk250", "scripts")
sys.path.insert(0, os.path.abspath(SCRIPTS))

fails = []


def check(name, ok, detail=""):
    print(f"  {'ok  ' if ok else 'FAIL'} {name}" + (f"  ({detail})" if detail and not ok else ""))
    if not ok:
        fails.append(name)


# ---------------------------------------------------------------- ack writer
class FakeDriver(threading.Thread):
    """Writes control-ack.json as a live driver would: reads control.json, acks its seq."""

    def __init__(self, runtime, run=True):
        super().__init__(daemon=True)
        self.runtime = runtime
        self.run_enabled = run
        self.seen = []
        self._stop = False

    def run(self):
        ctl = os.path.join(self.runtime, "control.json")
        ack = os.path.join(self.runtime, "control-ack.json")
        last = None
        while not self._stop:
            try:
                with open(ctl) as f:
                    msg = json.load(f)
                if self.run_enabled and msg.get("seq") != last:
                    last = msg.get("seq")
                    self.seen.append(msg)
                    with open(ack + ".tmp", "w") as f:
                        json.dump({"seq": msg["seq"], "cmd": msg.get("cmd"),
                                   "state": msg.get("cmd"), "pid": 1}, f)
                    os.replace(ack + ".tmp", ack)
            except Exception:
                pass
            time.sleep(0.02)

    def stop(self):
        self._stop = True


def main():
    tmp = tempfile.mkdtemp(prefix="hr-test-")
    os.environ["XDG_CACHE_HOME"] = tmp
    runtime = os.path.join(tmp, "k250")
    os.makedirs(runtime, exist_ok=True)

    import hr_modes as hm
    import hr_drive as hd

    print("hr_modes — mode bounds (cap=50, baseline=80):")
    for name, fn in hm.MODES.items():
        st = {}
        ok = True
        for hr in range(55, 185, 3):
            pw, ma = fn(st, hr, base=80.0, cap=50.0)
            if not (0.0 <= pw <= 50.0 + 1e-9):
                ok = False
                check(f"{name}: PW in [0,cap] @HR{hr}", False, f"pw={pw:.1f}")
                break
            if not (1 <= round(ma) <= 99):
                ok = False
                check(f"{name}: MA in [1,99] @HR{hr}", False, f"ma={ma:.1f}")
                break
        if ok:
            check(f"{name}: PW<=50 and MA in [1,99] across 55..185 bpm", True)

    print("\nhr_modes — MA mapping direction:")
    vals = [hm.beats_to_ma(b) for b in (0.3, 1.0, 2.0, 3.5)]
    check("beats_to_ma rises with beats", all(a < b for a, b in zip(vals, vals[1:])), str(vals))
    su = [hm._ma_band(m) for m in (0, 1, 50, 99, 400)]
    check("MA is clamped to 1..99 (the games never take either end), not rescaled",
          su == [1, 1, 50, 99, 99], str(su))

    print("\nhr_modes — the live cap file (re-read every tick, clamped to the ceiling):")
    f = os.path.join(tempfile.mkdtemp(prefix="cap-"), "session.json")

    def put(text):
        with open(f, "w") as fh:
            fh.write(text)

    check("missing file -> the ceiling", hm.live_cap(90, f) == 90)
    put(json.dumps({"cap": 50}))
    check("{'cap': 50} -> 50", hm.live_cap(90, f) == 50)
    put(json.dumps({"cap": 200}))
    check("a file ABOVE the ceiling is CLAMPED to it", hm.live_cap(90, f) == 90)
    put("nonsense")
    check("garbage -> the ceiling (the safe direction)", hm.live_cap(90, f) == 90)
    put(json.dumps({"watch_mac": "F0:99:19:73:25:6C"}))
    check("no 'cap' key -> the ceiling", hm.live_cap(90, f) == 90)
    _real = hm.SESSION
    hm.SESSION = os.path.join(tempfile.mkdtemp(prefix="cap-"), "absent.json")
    check("no capfile argument -> the default state file, absent -> the ceiling",
          hm.live_cap(90) == 90)
    hm.SESSION = _real

    # The whole point: a change lands MID-RUN. Drive run_mode with a fake shell and flip the
    # file under it.
    caps = []
    real_send, real_hr = hm.send, hm.hr_now
    hm.send = lambda pw=None, ma=None, cap=0.0: (caps.append(cap), True)[1]
    hm.hr_now = lambda: (90.0, 0.0)
    put(json.dumps({"cap": 60}))

    def flip():
        time.sleep(0.6)
        put(json.dumps({"cap": 20}))

    threading.Thread(target=flip, daemon=True).start()
    try:
        hm.run_mode("mixed", 1.4, 90.0, calib=False, capfile=f)
    finally:
        hm.send, hm.hr_now = real_send, real_hr
    check("the cap came DOWN mid-run without a restart", 60 in caps and 20 in caps,
          str(sorted(set(caps))))
    check("and never exceeded the wearer's ceiling", max(caps) <= 90.0, str(max(caps)))

    # A stale feed must not be SILENT: the wearer feels the floor and needs to know why.
    print("\nhr_modes — a dead feed is announced, not silent:")
    sent, msgs = [], []
    real_send, real_hr, real_log = hm.send, hm.hr_now, hm.log
    hm.send = lambda pw=None, ma=None, cap=0.0: (sent.append(pw), True)[1]
    hm.hr_now = lambda: (95.0, 99.0)          # a sample 99 s old -> STALE
    hm.log = msgs.append
    try:
        hm.run_mode("mixed", 1.1, 40.0, calib=False)
    finally:
        hm.send, hm.hr_now, hm.log = real_send, real_hr, real_log
    check("it SAYS the feed went stale", any("STALE" in m for m in msgs), str(msgs[-2:]))
    check("it says how to fix it", any("Broadcast HR" in m for m in msgs), str(msgs[-2:]))
    check("and it holds at the FLOOR, never at the cap",
          all(p is None or p in (hm.PW_FLOOR, hm.REST_PW) for p in sent), str(sent))

    print("\nhr_modes — a new scene does NOT send resume:")
    cmds = []
    real_csend, real_send2, real_hr2 = hm.k250_control.send, hm.send, hm.hr_now
    hm.k250_control.send = lambda cmd, **k: (cmds.append(cmd), True)[1]
    hm.send = lambda pw=None, ma=None, cap=0.0: True
    hm.hr_now = lambda: (95.0, 0.0)
    try:
        hm.run_mode("mixed", 1.0, 40.0, calib=False)
    finally:
        hm.k250_control.send, hm.send, hm.hr_now = real_csend, real_send2, real_hr2
    check("resume is not issued", "resume" not in cmds, str(cmds[:5]))

    print("\nhr_modes — control channel is acked vs refused:")
    send_msg = {}

    def capture():
        fdrv = FakeDriver(runtime)
        fdrv.start()
        time.sleep(0.05)
        ok = hm.send(pw=20.0, ma=40, cap=50.0)
        time.sleep(0.05)
        fdrv.stop()
        send_msg["ok"] = ok
        send_msg["seen"] = list(fdrv.seen)

    capture()
    check("acked against a live driver -> True", send_msg["ok"] is True, str(send_msg["ok"]))
    cmds = [m.get("cmd") for m in send_msg.get("seen", [])]
    check("both level and speed were delivered (not clobbered by one slot)",
          "level" in cmds and "speed" in cmds, str(cmds))
    sp = [m for m in send_msg.get("seen", []) if m.get("cmd") == "speed"]
    check("the games send the MA itself — one axis, nothing to convert",
          bool(sp) and sp[-1].get("ma") == 40.0 and sp[-1].get("box_ma") is None,
          str(sp[-1] if sp else None))

    for p in ("control.json", "control-ack.json"):
        try:
            os.remove(os.path.join(runtime, p))
        except FileNotFoundError:
            pass
    hm.ACK_TIMEOUT = 0.3
    check("no driver -> send() returns False (the abort path)",
          hm.send(pw=20.0, cap=50.0) is False)

    print("\nhr_modes — latest HR file + staleness:")
    from hr_feed import write_hr, read_hr
    trace = os.path.join(tmp, "hr-live.json")
    write_hr(trace, 77)
    write_hr(trace, 88)                       # must REPLACE, not append
    hm.TRACE = trace
    hr, age = hm.hr_now()
    check("fresh file parses the latest sample", hr == 88 and age is not None and age <= hm.STALE,
          f"{hr},{age}")
    with open(trace, encoding="utf-8") as f:
        body = f.read()
    check("the file holds one JSON object, not a growing log",
          body.count('"hr"') == 1 and "\n{" not in body, body[:80])
    # stale: write a sample in the past via the raw file
    import json as _json
    tmpf = trace + ".tmp"
    with open(tmpf, "w", encoding="utf-8") as f:
        _json.dump({"hr": 90, "t": time.time() - 60.0}, f)
    os.replace(tmpf, trace)
    hr, age = hm.hr_now()
    check("stale sample is detectable", age is not None and age > hm.STALE, f"{age}")
    hr2, age2 = read_hr(trace)
    check("read_hr agrees with hr_now", hr2 == hr and age2 is not None and age2 > hm.STALE,
          f"{hr2},{age2}")

    print("\nhr_drive — refusals (no MAC guessing, no capping by default):")
    os.environ.pop("K250_HR_ADDR", None)
    os.environ.pop("GARMIN_HR_ADDR", None)
    hd.ADDR_FILE = os.path.join(tmp, "no-such-watch.addr")   # never read a real one
    check("feed-only without --trace -> exit 2",
          hd.main(["--feed-only"]) == 2)
    check("drive mode without --cap -> exit 2 (fail closed)",
          hd.main(["--trace", trace]) == 2)
    check("bad cap -> exit 2", hd.main(["--cap", "150"]) == 2)
    try:
        hd.resolve_addr()
        check("resolve_addr refuses with no address", False, "returned instead of exiting")
    except SystemExit:
        check("resolve_addr refuses with no address", True)

    print()
    if fails:
        print(f"FAILED ({len(fails)}): " + ", ".join(fails))
        return 1
    print("ALL CHECKS PASSED")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
