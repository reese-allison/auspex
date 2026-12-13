"""Trace helper for Auspex's conform stage. Copy this file into the project.

Call step() at each point in the code that matches a spec action, right after the change
takes effect (inside the lock, after the write commits):

    from auspex_trace import step
    step("Grant", {"w": worker_id}, holder=worker_id, token=new_token)

It does nothing unless a trace file is set. Two ways to set one:

- AUSPEX_TRACE=run.ndjson: every step goes to that one file. Fine for one scenario.
- AUSPEX_TRACE_DIR=traces/: each test starts its own file with new_trace("test_name"),
  usually from a fixture or setUp. A trace must be one history from the spec's initial
  state, so a test suite that builds a fresh object per test needs one file per test.

Each call appends one JSON line: {"action": ..., "args": {...}, "vars": {...}}.
trace_check.py replays those lines against the spec (pass it the folder or the files).

- args are the action's parameters, by the names the spec uses.
- vars are spec variables the code can see after the step. Leave out what it can't see;
  the checker then tries every value the spec allows.
- Sets are written as sorted lists; list the variable under "sets" in trace.json.

Steps from several threads are written under one lock, in the order step() is called, so
call it inside the code's own critical section. Across processes, give each process its own
file and merge them by a sequence number you log yourself.

Plain Python 3.9+, standard library only.
"""
from __future__ import annotations

import json
import os
import re
import threading

_lock = threading.Lock()
_current: str | None = None


def _plain(value):
    if isinstance(value, (set, frozenset)):
        return sorted(value, key=repr)
    if isinstance(value, tuple):
        return list(value)
    raise TypeError(f"auspex_trace can't write {type(value).__name__}; convert it first")


def new_trace(name: str) -> str | None:
    """Start a fresh trace file named after `name` in AUSPEX_TRACE_DIR.

    Later steps go to that file until the next new_trace(). Returns the path, or None when
    AUSPEX_TRACE_DIR is not set (then step() falls back to AUSPEX_TRACE).
    """
    global _current
    folder = os.environ.get("AUSPEX_TRACE_DIR")
    if not folder:
        _current = None
        return None
    safe = re.sub(r"[^A-Za-z0-9_.-]+", "_", name).strip("._") or "trace"
    os.makedirs(folder, exist_ok=True)
    path = os.path.join(folder, safe + ".ndjson")
    with _lock:
        open(path, "w", encoding="utf-8").close()
        _current = path
    return path


def _path() -> str | None:
    return _current or os.environ.get("AUSPEX_TRACE") or None


def enabled() -> bool:
    return bool(_path())


def step(action: str, args: dict | None = None, **spec_vars) -> None:
    path = _path()
    if not path:
        return
    line = json.dumps({"action": action, "args": args or {}, "vars": spec_vars},
                      default=_plain, sort_keys=True)
    with _lock:
        with open(path, "a", encoding="utf-8") as f:
            f.write(line + "\n")
