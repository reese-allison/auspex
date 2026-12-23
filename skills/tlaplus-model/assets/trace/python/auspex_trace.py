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

Each file starts with a header line; each call then appends one JSON line:
{"action": ..., "args": {...}, "vars": {...}} (format 1, see FORMAT.md beside the helpers).
trace_check.py replays those lines against the spec; its --run option sets both variables.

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
from pathlib import Path


class _Target:
    """The file steps go to after new_trace(), and the lock every writer takes."""

    def __init__(self) -> None:
        self.lock = threading.Lock()
        self.path: Path | None = None
        self.used: set[str] = set()

    def unused(self, name: str) -> str:
        """`name`, or `name-2` and so on when this process already wrote a trace by that name."""
        n, unique = 1, name
        while unique in self.used:
            n += 1
            unique = f"{name}-{n}"
        self.used.add(unique)
        return unique


_target = _Target()


def _plain(value: object) -> list[object]:
    if isinstance(value, (set, frozenset)):
        return sorted(value, key=repr)
    raise TypeError(f"auspex_trace can't write {type(value).__name__}; convert it first")


def _refuse(value: object) -> None:
    """TLA+ has no null and no fractions, so refuse them here rather than in the replay."""
    if value is None or isinstance(value, float):
        raise TypeError(f"auspex_trace can't write {value!r}: use a string or a whole number")
    if isinstance(value, dict):
        value = list(value.values())
    if isinstance(value, (list, tuple, set, frozenset)):
        for item in value:
            _refuse(item)


def _header(name: str) -> str:
    return json.dumps({"auspex_trace": 1, "helper": "python", "name": name,
                       "run": os.environ.get("AUSPEX_TRACE_RUN", "")}) + "\n"


def new_trace(name: str) -> str | None:
    """Start a fresh trace file named after `name` in AUSPEX_TRACE_DIR.

    Later steps go to that file until the next new_trace(). Returns the path, or None when
    AUSPEX_TRACE_DIR is not set (then step() falls back to AUSPEX_TRACE).
    """
    folder = os.environ.get("AUSPEX_TRACE_DIR")
    if not folder:
        _target.path = None
        return None
    safe = re.sub(r"[^A-Za-z0-9_.-]+", "_", name).strip("._") or "trace"
    with _target.lock:
        path = Path(folder) / f"{_target.unused(safe)}.ndjson"
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(_header(name).encode("utf-8"))
        _target.path = path
    return str(path)


def _path() -> Path | None:
    single = os.environ.get("AUSPEX_TRACE")
    return _target.path or (Path(single) if single else None)


def enabled() -> bool:
    return _path() is not None


def step(action: str, args: dict[str, object] | None = None, **spec_vars: object) -> None:
    path = _path()
    if not path:
        return
    _refuse([args or {}, spec_vars])
    line = json.dumps({"action": action, "args": args or {}, "vars": spec_vars},
                      default=_plain, sort_keys=True)
    with _target.lock, path.open("a", encoding="utf-8", newline="\n") as f:
        f.write((_header("") if f.tell() == 0 else "") + line + "\n")
