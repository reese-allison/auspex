#!/usr/bin/env python3
"""Re-verify every model shipped in the plugin.

Each TLA+ pattern must pass with the fix on and fail with the expected exit code with the
fix off or in sanity mode; the trace validation harness must accept the good log and
reject the drifted one; the proof-simplify refinement must hold; the check-suite
examples, including the greenfield lease example, must pass, the lease one under --strict, and
its stage results must still describe its files.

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
from collections.abc import Sequence
from dataclasses import dataclass, field
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "skills" / "tlaplus-model" / "scripts"))
from tla_env import HOST_FLAG

ROOT = Path(__file__).resolve().parent.parent
SCRIPTS = ROOT / "skills" / "tlaplus-model" / "scripts"
FV_SCRIPTS = ROOT / "skills" / "formal-verify" / "scripts"
SUITE_EXAMPLE = ROOT / "skills" / "tlaplus-model" / "assets" / "suite" / "example"
LEASE_EXAMPLE = ROOT / "examples" / "lease"
PATTERNS = ROOT / "skills" / "tlaplus-model" / "assets" / "patterns"
SIMPLIFY = ROOT / "skills" / "proof-simplify" / "assets" / "tla"

PASSES, TRACE_REFUSED, INVARIANT, TEMPORAL = 0, 10, 12, 13  # TLC's exit codes


@dataclass(frozen=True)
class ModelCheck:
    """One TLC run and the exit code it must end with."""

    group: str
    folder: Path
    module: str
    cfg: str
    want: int
    env: dict[str, str] = field(default_factory=dict)


@dataclass(frozen=True)
class ScriptCheck:
    """One run of another script: the exit code it must end with, what it must print and must not."""

    group: str
    name: str
    script: Path
    args: Sequence[str | Path]
    want: int = 0
    prints: Sequence[str] = ()
    lacks: Sequence[str] = ()
    cwd: Path | None = None


def pattern_checks() -> list[ModelCheck]:
    """Each pattern: the fix passes, the bug is found, the sanity check is reached."""
    group = "TLA+ patterns"
    bugs = dict.fromkeys(("LostUpdate", "CacheAside", "IdempotentRetry", "JobLease", "DagScheduler"),
                         INVARIANT)
    bugs.update(BatchPipeline=TEMPORAL, OrderStateMachine=TEMPORAL)  # a liveness and an action property
    return [ModelCheck(group, PATTERNS / m, m, cfg, want)
            for m, bug in bugs.items()
            for cfg, want in (("MC", PASSES), ("MC_bug", bug), ("MC_sanity", INVARIANT))]


def model_checks() -> list[ModelCheck]:
    trace, simplify = "Trace validation", "proof-simplify refinement"
    return [
        *pattern_checks(),
        ModelCheck(trace, PATTERNS / "CacheAside", "TraceCacheAside", "Trace", PASSES,
                   {"TRACE": "trace-ok.ndjson"}),
        ModelCheck(trace, PATTERNS / "CacheAside", "TraceCacheAside", "Trace", TRACE_REFUSED,
                   {"TRACE": "trace-drift.ndjson"}),
        ModelCheck(simplify, SIMPLIFY, "CancelOrder", "MC_current", PASSES),
        ModelCheck(simplify, SIMPLIFY, "CancelOrder", "MC_cas_only", PASSES),
        ModelCheck(simplify, SIMPLIFY, "CancelOrder", "MC_lock_only", TEMPORAL),
        ModelCheck(simplify, SIMPLIFY, "CancelOrderSimple", "MC_refines", PASSES),
    ]


def script_checks(tmp: Path) -> list[ScriptCheck]:
    """The scripts that sit on top of TLC, run on the shipped examples.

    The suites and the mutation run get copies, because the runner retranslates PlusCal in place.
    """
    def copy(source: Path, name: str) -> Path:
        shutil.copytree(source, tmp / name, ignore=shutil.ignore_patterns(".tlc-out", ".tlc-runs"))
        return tmp / name

    suites, on_top = "Check suites", "Mutation and summary scripts"
    replay = "Trace replay (greenfield conform)"
    code = LEASE_EXAMPLE / "code"
    lease = LEASE_EXAMPLE / "formal" / "lease"
    trace_json = lease / "trace.json"
    suite, mutate, replayer = (SCRIPTS / name for name in ("tlc_check.py", "mutate.py", "trace_check.py"))
    # The summary of a known counterexample must name the broken invariant.
    bug_log = next(tmp.glob("*-LostUpdate-MC_bug"), tmp) / "tlc.log"
    return [
        ScriptCheck(suites, "Counter checks.json", suite,
                    ["suite", copy(SUITE_EXAMPLE, "counter") / "checks.json"]),
        ScriptCheck(suites, "Lease example --strict", suite,
                    ["suite", copy(LEASE_EXAMPLE, "lease") / "formal" / "lease" / "checks.json", "--strict"]),
        ScriptCheck(on_top, "Counter mutate.py run", mutate, ["run", "Counter.tla"],
                    prints=["6 caught, 0 survived"], cwd=copy(SUITE_EXAMPLE, "mutate-example")),
        ScriptCheck(on_top, "LostUpdate MC_bug tlc_summarize.py", SCRIPTS / "tlc_summarize.py", [bug_log],
                    want=1, prints=["invariant violated", "| # | Action |"]),
        # The lease code's good trace is accepted, the planted bug is refused at step 9.
        ScriptCheck(replay, "lease trace-ok.ndjson", replayer,
                    [trace_json, code / "trace-ok.ndjson"], prints=["[accepted]"]),
        ScriptCheck(replay, "lease trace-bug.ndjson", replayer,
                    [trace_json, code / "trace-bug.ndjson"], want=1, prints=["step 9 of 10"]),
        ScriptCheck(replay, "lease stage.json is current", FV_SCRIPTS / "stage.py", ["status", lease],
                    prints=["every stage passed"], lacks=["stale"]),
    ]


def run_model(check: ModelCheck, out: Path) -> tuple[bool, str]:
    code = subprocess.run(
        [sys.executable, str(SCRIPTS / "tlc.py"), f"{check.module}.tla", "--config", f"{check.cfg}.cfg",
         "--out", str(out), *([HOST_FLAG] if check.env else [])],  # the trace harness reads a log file
        cwd=check.folder, env={**os.environ, **check.env}, check=False,
        stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
    ).returncode
    ok = code == check.want
    return ok, f"{check.module:<22} {check.cfg:<14} exit {code}" + ("" if ok else f" (want {check.want})")


def run_script(check: ScriptCheck) -> tuple[bool, str]:
    r = subprocess.run([sys.executable, str(check.script), *map(str, check.args)], cwd=check.cwd,
                       env={**os.environ, "PYTHONIOENCODING": "utf-8"}, check=False,
                       capture_output=True, encoding="utf-8", errors="replace")
    missing = [text for text in check.prints if text not in r.stdout]
    unwanted = [text for text in check.lacks if text in r.stdout]
    ok = r.returncode == check.want and not missing and not unwanted
    wanted = " and ".join([str(check.want), *map(repr, check.prints), *(f"no {t!r}" for t in check.lacks)])
    return ok, f"{check.name:<37} exit {r.returncode}" + ("" if ok else f" (want {wanted})")


class Tally:
    """Prints one line per check, under a heading for each group, and counts the failures."""

    def __init__(self) -> None:
        self.group = ""
        self.total = 0
        self.failed = 0

    def heading(self, group: str) -> None:
        if group != self.group:
            print(f"== {group}")
            self.group = group

    def add(self, result: tuple[bool, str]) -> None:
        ok, line = result
        print(f"  {'ok  ' if ok else 'FAIL'}  {line}", flush=True)
        self.total += 1
        self.failed += not ok


def main() -> int:
    tally = Tally()
    with tempfile.TemporaryDirectory(prefix="auspex-verify-") as folder:
        tmp = Path(folder)
        for i, model in enumerate(model_checks()):
            tally.heading(model.group)
            tally.add(run_model(model, tmp / f"{i:02d}-{model.module}-{model.cfg}"))
        for script in script_checks(tmp):
            tally.heading(script.group)
            tally.add(run_script(script))
    print(f"== {tally.total} checks, {f'{tally.failed} FAILED' if tally.failed else 'all passed'}")
    return 1 if tally.failed else 0


if __name__ == "__main__":
    sys.exit(main())
