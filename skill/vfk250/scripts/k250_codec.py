"""K250-4S wire codec + constants.

Wire constants, the read-all frame, runtime dir and the pattern-name set (stdlib only).
"""
import os


def runtime_dir() -> str:
    """Where the controller keeps its FIFO / pid / state — NOT the checkout.

    A named pipe inside the source tree breaks anything that copies the tree:
    `shutil.copytree` refuses a FIFO outright, so simply RUNNING the controller made
    the test suite fail. Runtime state does not belong in a source tree anyway, and
    this keeps the checkout clean and readable.
    """
    base = os.environ.get("XDG_CACHE_HOME") or os.path.join(os.path.expanduser("~"),
                                                            ".cache")
    d = os.path.join(base, "k250")
    os.makedirs(d, exist_ok=True)
    return d


ADDR = "AA:BB:CC:11:22:33"          # placeholder: a random static LE address that
                                    # changes on power-cycle. Do not record or hardcode
                                    # it — `find()` matches on name or service UUID.
SVC = "086e0000-7935-0d3a-ca91-bfb0c8c34043"
CHR = "086e0001-7935-0d3a-ca91-bfb0c8c34043"

# what the app sends to sync/read all state (all values empty)
READ_ALL = {"AC": "", "PW": "", "MA": "", "GP": "", "PA": "", "CA": "",
            "MP": "", "SB": "", "BC": "", "CS": "", "FV": "", "ER": "0"}


# ---------------------------------------------------------------------------
# Pattern vocabulary — the SINGLE SOURCE OF TRUTH for pattern NAMES.
# Lives here (dependency-free: stdlib only) so tools that must validate a
# pattern name — the launcher's pre-check, the web bridge's drift check —
# can import it WITHOUT bleak being installed in their interpreter.
# k250_play.py asserts its live PATTERNS table == this set at import time,
# so drift between the two fails loudly on the driver, never mid-scene.
PATTERN_NAMES = frozenset({
    "arc", "ascend", "bounce", "buzzline", "climb", "compress", "cooldown",
    "crawl", "creep", "crescendo", "dice", "dread", "drift", "dual", "edge",
    "edging_continuous", "edging_pulse", "edging_wave", "engulf", "fangs",
    "flat", "flick", "friction", "groove", "heartbeat", "heavy",
    "high_sweep", "jelly", "knead", "lie", "lift",
    "light_pulse", "light_stutter", "map", "metronome", "milker", "mirror",
    "pain_edge", "pain_shocks", "pain_slow_ramp", "pain_stutter",
    "power_sweep", "power_sweep_rich", "pulse", "rain", "ration", "ripple",
    "signature", "sound", "speed_step", "speed_sweep", "stutter",
    "sweep_drop", "sweep_hold_zero", "swell", "switchback", "tease",
    "teasing_continuous", "teasing_pulse", "teasing_stutter", "thrust",
    "tickles", "tide", "trap", "verge",
})
