#!/usr/bin/env python3
"""Re-verify every model shipped in the plugin.

Each TLA+ pattern must pass with the fix on and fail with the expected exit code with the
fix off or in sanity mode; the trace validation harness must accept the good log and
reject the drifted one; the proof-simplify refinement must hold; the check-suite
examples, including the greenfield lease example, must pass.

  python scripts/verify_assets.py

Needs Java 11+ (or a portable JRE from setup_tla.py --with-jre) and tla2tools.jar via
skills/tlaplus-model/scripts/setup_tla.py. Works on Windows, macOS and Linux.
"""
from __future__ import annotations

import os
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
SK = ROOT / "skills"
TLC = SK / "tlaplus-model" / "scripts" / "tlc.py"
SUITE = SK / "tlaplus-model" / "scripts" / "tlc_check.py"
MUTATE = SK / "tlaplus-model" / "scripts" / "mutate.py"
SUMMARIZE = SK / "tlaplus-model" / "scripts" / "tlc_summarize.py"
TRACE_CHECK = SK / "tlaplus-model" / "scripts" / "trace_check.py"
SUITE_EXAMPLE = SK / "tlaplus-model" / "assets" / "suite" / "example"
LEASE_EXAMPLE = ROOT / "examples" / "lease"
PATTERNS = SK / "tlaplus-model" / "assets" / "patterns"
SIMPLIFY = SK / "proof-simplify" / "assets" / "tla"

# (directory, module, config, expected exit code, extra environment)
CHECKS: list[tuple[str, Path, str, str, int, dict[str, str]]] = []


def add(group: str, d: Path, mod: str, cfg: str, want: int, env: dict[str, str] | None = None):
    CHECKS.append((group, d, mod, cfg, want, env or {}))


for m in ("LostUpdate", "CacheAside", "IdempotentRetry", "JobLease", "DagScheduler"):
    add("TLA+ patterns", PATTERNS / m, m, "MC", 0)
    add("TLA+ patterns", PATTERNS / m, m, "MC_bug", 12)
    add("TLA+ patterns", PATTERNS / m, m, "MC_sanity", 12)
for m in ("BatchPipeline", "OrderStateMachine"):  # bug is liveness / action property
    add("TLA+ patterns", PATTERNS / m, m, "MC", 0)
    add("TLA+ patterns", PATTERNS / m, m, "MC_bug", 13)
    add("TLA+ patterns", PATTERNS / m, m, "MC_sanity", 12)
add("Trace validation", PATTERNS / "CacheAside", "TraceCacheAside", "Trace", 0,
    {"TRACE": "trace-ok.ndjson"})
add("Trace validation", PATTERNS / "CacheAside", "TraceCacheAside", "Trace", 10,
    {"TRACE": "trace-drift.ndjson"})
add("proof-simplify refinement", SIMPLIFY, "CancelOrder", "MC_current", 0)
add("proof-simplify refinement", SIMPLIFY, "CancelOrder", "MC_cas_only", 0)
add("proof-simplify refinement", SIMPLIFY, "CancelOrder", "MC_lock_only", 13)
add("proof-simplify refinement", SIMPLIFY, "CancelOrderSimple", "MC_refines", 0)


def main() -> int:
    failed = 0
    group = None
    with tempfile.TemporaryDirectory(prefix="auspex-verify-") as tmp:
        for i, (g, d, mod, cfg, want, env) in enumerate(CHECKS):
            if g != group:
                print(f"== {g}")
                group = g
            out = Path(tmp) / f"{i:02d}-{mod}-{cfg}"
            got = subprocess.run(
                [sys.executable, str(TLC), f"{mod}.tla", "--config", f"{cfg}.cfg", "--out", str(out)],
                cwd=d, env={**os.environ, **env},
                stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
            ).returncode
            if got == want:
                print(f"  ok    {mod:<22} {cfg:<14} exit {got}")
            else:
                print(f"  FAIL  {mod:<22} {cfg:<14} exit {got} (want {want})")
                failed += 1
        # The check suites: witnesses and mutants must fail, the main runs must pass.
        # They run in copies because the runner retranslates PlusCal in place.
        print("== Check suites")
        for name, src, rel in (
            ("Counter checks.json", SUITE_EXAMPLE, "checks.json"),
            ("Lease example checks.json", LEASE_EXAMPLE, "formal/lease/checks.json"),
        ):
            copy = Path(tmp) / name.split()[0].lower()
            shutil.copytree(src, copy, ignore=shutil.ignore_patterns(".tlc-out", ".tlc-runs"))
            got = subprocess.run(
                [sys.executable, str(SUITE), "suite", str(copy / rel)],
                stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
            ).returncode
            if got == 0:
                print(f"  ok    {name:<37} exit {got}")
            else:
                print(f"  FAIL  {name:<37} exit {got} (want 0)")
                failed += 1
        # The mutation run: every planted bug in the example must be caught.
        print("== Mutation and summary scripts")
        mcopy = Path(tmp) / "mutate-example"
        shutil.copytree(SUITE_EXAMPLE, mcopy)
        r = subprocess.run([sys.executable, str(MUTATE), "run", "Counter.tla"], cwd=mcopy,
                           capture_output=True, text=True)
        ok = r.returncode == 0 and "6 caught, 0 survived" in r.stdout
        print(f"  {'ok  ' if ok else 'FAIL'}  {'Counter mutate.py run':<37} exit {r.returncode}"
              + ("" if ok else " (want 0 and 6 caught)"))
        failed += not ok
        # The summary of a known counterexample must name the broken invariant.
        bug = next(Path(tmp).glob("*-LostUpdate-MC_bug"), None)
        log = bug / "tlc.log" if bug else None
        if log and log.is_file():
            r = subprocess.run([sys.executable, str(SUMMARIZE), str(log)], capture_output=True, text=True)
            ok = r.returncode == 1 and "invariant violated" in r.stdout and "| # | Action |" in r.stdout
        else:
            ok, r = False, None
        code = r.returncode if r else "none"
        print(f"  {'ok  ' if ok else 'FAIL'}  {'LostUpdate MC_bug tlc_summarize.py':<37} exit {code}"
              + ("" if ok else " (want 1, the invariant and a table)"))
        failed += not ok
        # Conform: the lease code's good trace is accepted, the planted bug is refused at step 9.
        print("== Trace replay (greenfield conform)")
        lf = LEASE_EXAMPLE / "formal" / "lease"
        for trace, want, needle in (("trace-ok.ndjson", 0, "[accepted]"),
                                    ("trace-bug.ndjson", 1, "step 9 of 10")):
            r = subprocess.run([sys.executable, str(TRACE_CHECK), str(lf / "trace.json"),
                                str(LEASE_EXAMPLE / "code" / trace)], capture_output=True, text=True)
            ok = r.returncode == want and needle in r.stdout
            print(f"  {'ok  ' if ok else 'FAIL'}  {'lease ' + trace:<37} exit {r.returncode}"
                  + ("" if ok else f" (want {want} and '{needle}')"))
            failed += not ok
    total = len(CHECKS) + 6
    for f in SK.rglob("*_TTrace_*.tla"):
        f.unlink(missing_ok=True)
    print(f"== {total} checks, {'all passed' if not failed else f'{failed} FAILED'}")
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main())
