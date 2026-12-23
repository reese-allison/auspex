"""A small in-memory lease server, bucket and worker, written from the lease handoff
(../formal/lease/CORRESPONDENCE.md). Each step() call matches a spec action.

Set LEASE_SKIP_FENCING=1 to plant the bug the spec's fencing property guards against.
"""
from __future__ import annotations

import os
import threading

from auspex_trace import step

NONE = "none"


class LeaseServer:
    def __init__(self, term: float):
        self.term = term
        self.holder = NONE
        self.token = 0
        self.expires_at = 0.0
        self.pending: set[str] = set()
        self._lock = threading.Lock()

    def request(self, worker: str, now: float) -> int | None:
        """Ask for the lease. Returns the fencing token, or None if refused."""
        with self._lock:
            self.pending.add(worker)
            step("Request", {"w": worker}, pending=self.pending)
            if self.holder != NONE and now >= self.expires_at:
                self.holder = NONE  # the term ran out; the holder is not told (Expire)
            if self.holder == NONE:
                self.holder = worker
                self.token += 1
                self.expires_at = now + self.term
                self.pending.discard(worker)
                step("Grant", {"w": worker}, holder=self.holder, token=self.token, pending=self.pending)
                return self.token
            self.pending.discard(worker)
            step("Refuse", {"w": worker}, pending=self.pending)
            return None

    def release(self, worker: str) -> None:
        with self._lock:
            if self.holder == worker:
                self.holder = NONE
            step("Release", {"w": worker}, holder=self.holder)


class Bucket:
    def __init__(self) -> None:
        self.log: list[int] = []
        self.last_token = 0
        self._lock = threading.Lock()

    def write(self, worker: str, token: int) -> bool:
        """Write with a fencing token. False means the bucket refused a stale token."""
        skip = os.environ.get("LEASE_SKIP_FENCING") == "1"
        with self._lock:
            if skip or token >= self.last_token:
                self.log.append(token)
                self.last_token = token
                step("Write", {"w": worker}, log=self.log, lastToken=self.last_token)
                return True
            step("Write", {"w": worker}, log=self.log, lastToken=self.last_token)
            return False
