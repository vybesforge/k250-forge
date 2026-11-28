#!/usr/bin/env python3
"""No-radio regression tests for controller ownership and probe parsing."""
import asyncio
import importlib.util
import os
from pathlib import Path
import subprocess
import sys
import tempfile
from types import SimpleNamespace
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
import k250_ctl as ctl

with tempfile.TemporaryDirectory(dir=os.environ.get('TMPDIR')) as td:
    env = dict(os.environ, XDG_CACHE_HOME=td)
    r = subprocess.run([sys.executable, str(ROOT/'k250_ctl.py'), '--address', 'invalid', 'status'], env=env, capture_output=True, text=True, timeout=5)
    assert r.returncode == 2 and 'unrecognized arguments' in r.stderr
    assert not (Path(td)/'k250'/'ctl.pid').exists()
    assert not (Path(td)/'k250'/'ctl.fifo').exists()
    print('PASS unsupported CLI fails before controller creation')
    old = ctl.RUNTIME
    ctl.RUNTIME = td
    lock = ctl.acquire_controller_lock()
    try:
        try:
            ctl.acquire_controller_lock()
        except RuntimeError:
            pass
        else:
            raise AssertionError('duplicate lock accepted')
    finally:
        lock.close()
    second = ctl.acquire_controller_lock()
    second.close()
    ctl.RUNTIME = old
    print('PASS singleton excludes duplicate and releases cleanly')

async def checks():
    for output, expected in [(b'NOBOX\n',(False,None,None)), (b'BOX\n',(False,None,None)), (b'noise\nBOX AA:BB:CC:DD:EE:FF -55\n',(True,-55,'AA:BB:CC:DD:EE:FF'))]:
        with patch('subprocess.run', return_value=SimpleNamespace(stdout=output)):
            assert await ctl.probe_box_via_subprocess() == expected
    print('PASS NOBOX never parsed as BOX; valid row parsed')
    stopped=[]
    async def job():
        try:
            await asyncio.sleep(60)
        finally:
            stopped.append(True)
    task=asyncio.create_task(job())
    await asyncio.sleep(0)
    pl=SimpleNamespace(stop=False)
    ctl.RUN.update(task=task, pl=pl, key='test')
    await ctl.cancel_active_job()
    assert pl.stop and task.done() and stopped and ctl.RUN['task'] is None
    q=asyncio.Queue()
    q.put_nowait('{"PW":"50"}')
    ctl.discard_pending(q)
    assert q.empty()
    print('PASS disconnect cancels old producer and discards queued power')

asyncio.run(checks())
print('ALL ownership regressions PASS (no radio)')
