"""Seed test from the lease handoff: a worker pauses past its term, the next holder
writes, then the paused worker wakes up and writes with its old token.

    AUSPEX_TRACE=run.ndjson python scenario.py
"""
from __future__ import annotations

import os
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from lease import Bucket, LeaseServer  # noqa: E402


def main() -> int:
    server, bucket = LeaseServer(term=10), Bucket()
    t1 = server.request("w1", now=0)          # w1 gets token 1
    assert t1 == 1
    assert bucket.write("w1", t1)              # w1 writes
    # w1 pauses past its term (no call: the code can't see this happen)
    assert server.request("w2", now=0) is None  # w2 is refused while w1's lease is live
    t2 = server.request("w2", now=15)         # the term has run out: w2 gets token 2
    assert t2 == 2
    assert bucket.write("w2", t2)              # w2 writes
    ok = bucket.write("w1", t1)                # w1 wakes up and writes with token 1
    server.release("w2")
    expected = os.environ.get("LEASE_SKIP_FENCING") == "1"
    if ok != expected:
        print("stale write was", "accepted" if ok else "refused")
        return 1
    print("bucket log:", bucket.log)
    return 0


if __name__ == "__main__":
    sys.exit(main())
