#!/usr/bin/env python3
"""The CLI surface: one dispatcher, five aliases, and the verbs they must agree on.

`scripts/k250` is a bash front door in front of `k250_control.py`, and there are two ways
for that to rot silently:

  * a verb is ADDED to `k250_control.py` and the dispatcher keeps rejecting it — the
    caller sees "not a command" for something that works, which reads as a broken box;
  * the dispatcher's help is printed by a LINE RANGE, so editing the header comment
    changes what `--help` says (it once would have printed `set -u` at the reader).

So this pins the two lists against each other, checks the aliases still point at the verb
their name promises, and checks the two contracts a caller depends on: `--help` works
without a venv, and an unknown verb exits 2 — never 0, never mimicking a zero.

No BLE, no box, no writes: every path it exercises returns before the interpreter is
resolved.

Run: python3 tests/test_cli_surface.py
"""
import os
import re
import subprocess
import sys
import tempfile

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
SCRIPTS = os.path.join(ROOT, "skill", "vfk250", "scripts")
DISPATCH = os.path.join(SCRIPTS, "k250")
ALIASES = {"k250-zero": "zero", "k250-resume": "resume", "k250-level": "level",
           "k250-speed": "speed", "k250-pattern": "pattern"}

SCRATCH = tempfile.mkdtemp(prefix="k250-cli-test-")
FAILS = []


def check(name, cond, detail=""):
    print(("  ok    " if cond else "  FAIL  ") + name +
          (f"   [{detail}]" if detail and not cond else ""))
    if not cond:
        FAILS.append(name)


def run(*argv):
    env = dict(os.environ, XDG_CACHE_HOME=SCRATCH)
    p = subprocess.run(argv, capture_output=True, text=True, env=env, timeout=30)
    return p.returncode, p.stdout + p.stderr


def verbs_from_control():
    src = open(os.path.join(SCRIPTS, "k250_control.py"), encoding="utf-8").read()
    m = re.search(r'add_argument\("cmd",\s*choices=\[([^\]]+)\]', src)
    assert m, "k250_control.py: cannot find the cmd choices"
    return sorted(re.findall(r'"([a-z]+)"', m.group(1)))


def verbs_from_dispatcher():
    src = open(DISPATCH, encoding="utf-8").read()
    m = re.search(r"^  ([a-z|]+)\)\s*shift ;;", src, re.M)
    assert m, "k250: cannot find the verb case"
    return sorted(m.group(1).split("|"))


def main():
    print("the dispatcher exists and is runnable")
    check("scripts/k250 is present", os.path.exists(DISPATCH))
    check("scripts/k250 is executable", os.access(DISPATCH, os.X_OK))

    print("\nthe two verb lists agree (drift here reads as a broken box)")
    control, dispatch = verbs_from_control(), verbs_from_dispatcher()
    check(f"same verbs: {dispatch}", control == dispatch,
          f"k250_control={control} dispatcher={dispatch}")
    check("the dead `pause` alias is gone from both",
          "pause" not in control and "pause" not in dispatch)

    print("\nthe aliases point at the verb their name promises")
    for alias, verb in sorted(ALIASES.items()):
        p = os.path.join(SCRIPTS, alias)
        if not os.path.exists(p):
            check(f"{alias} exists", False)
            continue
        src = open(p, encoding="utf-8").read()
        check(f"{alias} is executable", os.access(p, os.X_OK))
        check(f"{alias} dispatches `{verb}`",
              re.search(rf'/k250" {verb} "\$@"', src) is not None, src.strip()[-60:])
        check(f"{alias} is a thin alias, not a second implementation",
              len(src.split("\n")) <= 6 and "k250_control.py" not in src)

    print("\n--help works with no venv and no box in the picture")
    rc, out = run(DISPATCH, "--help")
    check("`k250 --help` exits 0", rc == 0, f"rc={rc}")
    missing = [v for v in control if v not in out]
    check("every verb appears in the help text", not missing, f"missing: {missing}")
    check("the help text is the header, not script code",
          "set -u" not in out and "BASH_SOURCE" not in out, out[:120])
    check("it warns that zero is not stop", "ZERO IS NOT STOP" in out.upper())

    print("\nan unknown verb exits 2 -- never 0, never a pretend zero")
    rc, out = run(DISPATCH, "pause")
    check("`k250 pause` exits 2", rc == 2, f"rc={rc}")
    check("it says so rather than doing something", "not a command" in out, out[:120])
    rc, out = run(DISPATCH, "definitely-not-a-verb")
    check("`k250 <nonsense>` exits 2", rc == 2, f"rc={rc}")

    print()
    if FAILS:
        print(f"CLI SURFACE: FAIL — {len(FAILS)} check(s): {FAILS}")
        return 1
    print("CLI SURFACE: PASS — all checks")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
