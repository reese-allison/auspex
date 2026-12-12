"""Trace helper for Auspex's conform stage. Copy this file into the project.

Call step() at each point in the code that matches a spec action, right after the change
takes effect (inside the lock, after the write commits):

    from auspex_trace import step
    step("Grant", {"w": worker_id}, holder=worker_id, token=new_token)

It does nothing unless the AUSPEX_TRACE environment variable names a file. When it does,
each call appends one JSON line: {"action": ..., "args": {...}, "vars": {...}}.
trace_check.py replays those lines against the spec.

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
import threading

_lock = threading.Lock()


def _plain(value):
    if isinstance(value, (set, frozenset)):
        return sorted(value, key=repr)
    if isinstance(value, tuple):
        return list(value)
    raise TypeError(f"auspex_trace can't write {type(value).__name__}; convert it first")


def enabled() -> bool:
    return bool(os.environ.get("AUSPEX_TRACE"))


def step(action: str, args: dict | None = None, **spec_vars) -> None:
    path = os.environ.get("AUSPEX_TRACE")
    if not path:
        return
    line = json.dumps({"action": action, "args": args or {}, "vars": spec_vars},
                      default=_plain, sort_keys=True)
    with _lock:
        with open(path, "a", encoding="utf-8") as f:
            f.write(line + "\n")
