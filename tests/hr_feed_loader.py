"""Shared by the HR tests: import hr_feed from whichever layout (repo or skill) we are in."""
import importlib.util
from pathlib import Path

_R = Path(__file__).resolve().parent.parent
_S = _R / "scripts" if (_R / "scripts" / "hr_feed.py").exists() else _R / "skill" / "vfk250" / "scripts"


def load_feed():
    spec = importlib.util.spec_from_file_location("hr_feed_t", _S / "hr_feed.py")
    m = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(m)
    return m
