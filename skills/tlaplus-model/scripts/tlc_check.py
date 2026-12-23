#!/usr/bin/env python3
"""TLC check-suite runner.

Runs a suite of TLC checks in which some checks MUST fail (reachability
witnesses, planted bugs) and audits the suite so a clean TLC run can't be
mistaken for evidence when it isn't.

Usage:
  python tlc_check.py suite checks.json [--strict] [--approved FILE] [--evidence DIR] [--json OUT]
  python tlc_check.py run Spec.tla [--cfg Spec.cfg] [--expect pass]

The rules in suite_audit.py always apply; a waiver with a reason lets one go. --strict adds
suite_strict.py: only waivers a person approved, no property that can't fail, no model too
small to matter. What it can refuse without TLC, it refuses before the first run. An approved.json
beside the manifest is always held to. --evidence keeps the logs and suite.json in DIR instead of a
dated folder under .tlc-runs/.

Standard library only. Exit status 0 means every expectation held and the audit
passed. 1 means it didn't. 2 means a usage or setup error, or a crash: nothing was judged.
Lines that start with "... " tell how far the run is.
"""
from __future__ import annotations

import argparse
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import time
from collections.abc import Callable, Sequence
from dataclasses import dataclass, replace
from datetime import datetime, timezone
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from kept_runs import SUITE_FILE, Kept, made_by, sha
from setup_tla import unpinned
from suite_approved import Approved, Difference, differences, load_approved
from suite_audit import Audit, CheckResult, Problem, foreseen, is_claim
from suite_manifest import EXPECT_VALUES, Check, Manifest, check_files, effective_cfg, load_manifest
from suite_report import SuiteReport, input_digests, tool_info
from suite_strict import MODULE, Generated, Strict
from tla_cfg import cfg_names, cfg_with_only, checked_names, claims, parse_cfg
from tla_env import (
    HOST_FLAG,
    SetupError,
    add_host_flag,
    classpath,
    find_java,
    inside,
    jar_path,
    make_run_folder,
    no_java,
    run_script,
    scratch_dir,
    tolerant_output,
    tools_dir,
)
from tla_text import Spec, host_note
from tlc import check_loaded, warn_unpinned
from tlc_output import (
    OVER_STEPS,
    TIMEOUT,
    VIOLATIONS,
    action_counts,
    broken_at_start,
    classify,
    distinct_states,
    states_left,
    violated_names,
)

DOWNLOAD_HINT = (
    "Run scripts/setup_tla.py (ask the user before downloading), or pass --jar or set TLA2TOOLS_JAR."
)
TRANSLATE_TIMEOUT = 300
MAX_OUTPUT = 200_000_000  # bytes one run may print
MINUTE = 60
UNEXPECTED_PASS = {
    "witness": "WITNESS NOT REACHED: the model never exercises this case",
    "mutant": "MUTANT SURVIVED: the properties don't catch this planted bug",
}
NO_REAL_CHECK = {"eval_error", "parse_error", "config_error", "error", "timeout"}
GENERATED_FROM = 900  # numbers above this are checks strict mode wrote itself
# What names this machine or its settings is left out of a log, which may be kept as evidence.
MACHINE_LINES = ("Picked up ", "Parsing file ", "Semantic processing of ")
# What -coverage prints: every minute a table, with a line for each expression. Nothing reads those lines, and
# they made logs of a megabyte. The lines for each action and variable stay, from the last table.
TABLE, TABLE_END = "The coverage statistics at ", "End of statistics."
EXPRESSION = re.compile(r"^ *\|*line \d+, col \d+ to line \d+, col \d+ of module \w+: \d+")
MACHINE_PART = re.compile(r"^(Running .+?) with \d+ workers? on .*$")


# --------------------------------------------------------------------------- running TLC
def find_jar(explicit: str | None) -> Path:
    """The TLC jar. One that lies beside the spec is not looked for: it could be anyone's."""
    jar = Path(explicit) if explicit else jar_path(tools_dir())
    if not jar.is_file():
        raise SetupError(f"{jar} not found. {DOWNLOAD_HINT}")
    return jar.resolve()


def run_limited(cmd: Sequence[str], folder: Path, timeout: int) -> tuple[int, str]:
    """Run a command, and give its exit code and what it printed. One that runs too long or prints without
    end is stopped, and its code is TIMEOUT: it gave no verdict."""
    began, minutes, stopped = time.monotonic(), 0, ""
    with tempfile.TemporaryFile() as out, \
            subprocess.Popen(cmd, cwd=folder, stdout=out, stderr=subprocess.STDOUT) as p:
        while not stopped:
            try:
                p.wait(min(1, timeout))
                break
            except subprocess.TimeoutExpired:
                seconds = time.monotonic() - began
            if seconds > timeout:
                stopped = f"TIMEOUT after {timeout}s"
            elif os.fstat(out.fileno()).st_size > MAX_OUTPUT:
                stopped = f"STOPPED after {MAX_OUTPUT} bytes of output"
            elif seconds > (minutes + 1) * MINUTE:
                minutes += 1
                print(f"... still running after {minutes} min", flush=True)
        p.kill()
        p.wait()
        out.seek(0)
        text = out.read(MAX_OUTPUT).decode("utf-8", errors="replace")
    return (TIMEOUT, f"{text}\n[tlc_check] {stopped}\n") if stopped else (p.returncode, text)


@dataclass(frozen=True)
class Runner:
    """How to start TLC, and where its logs go."""

    java: str
    jar: Path
    log_dir: Path
    workers: str = "auto"
    java_opts: Sequence[str] = ()
    allow_host: bool = False  # may a spec load modules that run commands or touch files?

    def classpath(self) -> str:
        return classpath(self.jar, self.jar.parent, tools_dir())

    def java_run(self, args: Sequence[str], folder: Path, timeout: int) -> tuple[int, str]:
        return run_limited([self.java, *self.java_opts, "-cp", self.classpath(), *args], folder, timeout)

    def parse(self, spec: Path) -> str:
        """What SANY prints about `spec`. It evaluates nothing."""
        return self.java_run(["tla2sany.SANY", spec.name], spec.parent, TRANSLATE_TIMEOUT)[1]

    def translate(self, spec: Path) -> tuple[bool, str]:
        """Translate the PlusCal in `spec`, in place."""
        old = inside(spec.parent, spec.with_suffix(".old"))  # the translator keeps the spec as it was there
        code, out = self.java_run(["pcal.trans", "-nocfg", spec.name], spec.parent, TRANSLATE_TIMEOUT)
        # pcal.trans exits non-zero on failure. Don't search the output for "error": a spec
        # called ErrorFlow.tla prints "New file ErrorFlow.tla written." when it succeeds.
        ok = code == 0 and "Unrecoverable error" not in out
        if ok:
            old.unlink(missing_ok=True)
        return ok, out

    def model_check(self, folder: Path, check: Check, module: str, cfg: Path) -> tuple[int, str]:
        return self.java_run(["-XX:+UseParallelGC", "tlc2.TLC", "-config", cfg.name, "-workers", self.workers,
                              "-metadir", str(folder / "_states"), *check.tlc_args, module],
                             folder, check.timeout)


def has_pluscal(text: str) -> bool:
    return re.search(r"--(fair\s+)?algorithm\b", text) is not None


def plant(check: Check, work: Path, spec_name: str) -> str | None:
    """Apply the check's mutations to the copy in `work`. Returns what went wrong, if anything."""
    for m in check.mutate:
        target = work / (m.file or spec_name)
        text = target.read_text(encoding="utf-8")
        n = text.count(m.old)
        if n != 1:
            return f"mutation text occurs {n} times in {target.name} (must be exactly 1): {m.old!r}"
        target.write_text(text.replace(m.old, m.new), encoding="utf-8")
    return None


def edited_properties(before: Spec, now: Spec, cfg_text: str, rebuilt: set[str]) -> list[str]:
    """The checked properties whose meaning a mutation changed, directly or in what they rest on."""
    def texts(spec: Spec, name: str) -> list[str]:
        return [d.text for d in spec.defs.get(name, [])]

    return [n for n in checked_names(parse_cfg(cfg_text))
            if any(texts(before, x) != texts(now, x) for x in (before.closure(n) | now.closure(n)) - rebuilt)]


def unfit(check: Check, spec: Path, copy: Path, cfg_text: str, runner: Runner) -> str | None:
    """Why the spec TLC is about to read must not be run, or None."""
    try:
        now = Spec(copy)
        if check.mutate and not check.own_edit:
            check_loaded(runner.parse(copy), now, copy.parent, allow_host=runner.allow_host)
    except SetupError as e:
        return str(e)
    hosts = now.host_modules()
    if hosts and not runner.allow_host:
        return host_note(hosts)
    if not check.mutate:
        return None
    # Retranslating PlusCal rebuilds `vars`, which is not an edit to the property.
    rebuilt = {"vars", "ProcSet"} if has_pluscal(copy.read_text(encoding="utf-8")) else set()
    edited = edited_properties(Spec(spec), now, cfg_text, rebuilt)
    if edited:
        return (f"the mutation edits {', '.join(edited)} or something it rests on: a mutant must change the "
                "behavior and leave the properties alone")
    return None


def unnamed_properties(cfg_text: str, tlc: Callable[[str], tuple[int, str]]) -> list[str]:
    """Which temporal properties broke, for a TLC build that says only that some did.

    With one in the cfg there is no doubt. With more, each one is checked alone.
    """
    temporal = cfg_names(parse_cfg(cfg_text), "PROPERTY")
    if len(temporal) == 1:
        return temporal
    return [p for p in temporal if classify(*tlc(cfg_with_only(cfg_text, p))) in OVER_STEPS]


class RefusedError(Exception):
    """A check that can't be run as it stands. `result` is setup_error or translate_error."""

    def __init__(self, result: str, note: str, log: str = "") -> None:
        super().__init__(note)
        self.result, self.note, self.log = result, note, log


def prepare(check: Check, spec: Path, work: Path, cfg_text: str, runner: Runner) -> str:
    """Copy the spec folder to `work`, plant the check's bug there and see whether it may run.
    Returns what the PlusCal translator printed, if it had to run."""
    for f in spec.parent.iterdir():
        if f.is_file() and f.suffix in (".tla", ".cfg"):
            shutil.copy2(f, work / f.name)
    copy = work / spec.name
    problem = plant(check, work, spec.name)
    if problem:
        raise RefusedError("setup_error", problem)
    printed = ""
    if (check.mutate or check.retranslate) and has_pluscal(copy.read_text(encoding="utf-8")):
        translated, printed = runner.translate(copy)
        if not translated:
            raise RefusedError("translate_error", "PlusCal translation of the mutant failed", printed)
    problem = unfit(check, spec, copy, cfg_text, runner)
    if problem:
        raise RefusedError("setup_error", problem)
    return printed


def run_check(check: Check, spec: Path, runner: Runner, kept: Kept | None = None) -> CheckResult:
    """Run one check in a temporary copy of the spec folder and judge the result, unless `kept` has it."""
    if kept is None:
        return run_tlc(check, spec, runner)
    known = kept.find(check)
    if known is None:
        known = run_tlc(check, spec, runner)
        kept.add(known)
    return known


def run_tlc(check: Check, spec: Path, runner: Runner) -> CheckResult:
    began = time.monotonic()
    cfg_text = effective_cfg(check, spec.parent)
    with scratch_dir("tlc_check_") as work:
        def tlc(text: str) -> tuple[int, str]:
            cfg = work / "_check.cfg"
            cfg.write_text(text, encoding="utf-8")
            return runner.model_check(work, check, spec.stem, cfg)

        try:
            printed = prepare(check, spec, work, cfg_text, runner)
        except RefusedError as e:
            return CheckResult(check, e.result, ok=False, note=e.note,
                               log_file=save_log(check, e.log, runner, work) if e.log else "")
        code, out = tlc(cfg_text)
        result, names = classify(code, out), violated_names(out)
        if result in OVER_STEPS and not names:
            names = unnamed_properties(cfg_text, tlc)
        log_file = save_log(check, "\n".join(filter(None, (printed, out))), runner, work)
    states = distinct_states(out)
    ok, note = judge(check, result, states, names, unexplored=states_left(out))
    return CheckResult(check, result, ok, note, code, states, names, cfg_text, log_file, broken_at_start(out),
                       action_counts(out), round(time.monotonic() - began, 1))


def save_log(check: Check, log: str, runner: Runner, work: Path) -> str:
    safe = re.sub(r"[^A-Za-z0-9_.-]+", "_", check.name)[:48].strip("_")
    # The number keeps two names that differ only in punctuation from sharing a log.
    path = runner.log_dir / f"{check.index:02d}-{safe}.log"
    lines = [MACHINE_PART.sub(r"\1", line) for line in without_bulk(log.replace(str(work), ".").splitlines())]
    path.unlink(missing_ok=True)  # it may be a link
    path.write_text("".join(f"{line}\n" for line in lines if not line.startswith(MACHINE_LINES)),
                    encoding="utf-8")
    return str(path)


def without_bulk(lines: list[str]) -> list[str]:
    """The lines of a log, less TLC's count for each expression and all its coverage tables but the last."""
    tables = [i for i, line in enumerate(lines) if line.startswith(TABLE)]
    out, skipping = [], False
    for i, line in enumerate(lines):
        skipping = skipping or i in tables[:-1]
        if not skipping and not EXPRESSION.match(line):
            out.append(line)
        skipping = skipping and not line.startswith(TABLE_END) and i + 1 not in tables[-1:]
    return out


# --------------------------------------------------------------------------- judging a run
def expectation_met(expect: str, result: str) -> bool:
    if expect == "violation":
        return result in VIOLATIONS
    if expect in OVER_STEPS:
        return result in OVER_STEPS
    return expect == result


def wrong_failure(check: Check, result: str, names: list[str]) -> str | None:
    """The check failed as expected, but did the property it names break?"""
    if result not in VIOLATIONS:
        return None
    got = names or result
    if check.expect_property:
        return None if check.expect_property in names else f"violated {got}, expected {check.expect_property}"
    # A mutant's `targets` claims which property catches it. When something else broke, the
    # claim is wrong, so the mutant doesn't count for that property.
    if check.kind == "mutant" and check.targets and not set(check.targets) & set(names):
        return f"violated {got}, but targets says {list(check.targets)}: fix targets or the mutant"
    return None


def says_nothing(states: int | None, unexplored: int) -> str | None:
    """Why a run that ended without an error still shows nothing."""
    if states == 0:
        return "the model has no initial state, so everything holds of it"
    if unexplored:
        return f"TLC stopped with {unexplored} states left to explore, so nothing was shown"
    return None


def judge(check: Check, result: str, states: int | None, names: list[str],
          unexplored: int = 0) -> tuple[bool, str]:
    """Whether the run shows what the check says it must, and if not, why."""
    empty = says_nothing(states, unexplored) if result == "pass" else None
    if empty:
        return False, empty
    if not expectation_met(check.expect, result):
        if result in NO_REAL_CHECK:
            return False, "TLC did not finish a real check: an error is never the expected failure"
        return False, UNEXPECTED_PASS.get(check.kind, "") if result == "pass" else ""
    wrong = wrong_failure(check, result, names)
    if wrong:
        return False, wrong
    if check.min_distinct_states is not None and (states or 0) < check.min_distinct_states:
        return False, (f"only {states} distinct states (< {check.min_distinct_states}): "
                       "model too small to mean much")
    return True, ""


# --------------------------------------------------------------------------- report
def print_result(r: CheckResult, width: int) -> None:
    check = r.check
    states = f"{r.distinct_states} states" if r.distinct_states is not None else ""
    print(f"[{'OK  ' if r.ok else 'FAIL'}] {check.name:<{width}}  kind={check.kind:<8} "
          f"expect={check.expect:<9} got={r.result:<12} {states}")
    if r.violated:
        print(f"        violated: {', '.join(r.violated)}")
    if r.note:
        print(f"        -> {r.note}")
    if not r.ok and r.log_file:
        print(f"        log: {r.log_file}")


def print_report(spec: Path, results: Sequence[CheckResult], problems: list[str], waivers: dict[str, str],
                 log_dir: Path) -> bool:
    print(f"\n=== TLC check suite: {spec.name} ===")
    width = max([len(r.check.name) for r in results] + [10])
    for r in results:
        print_result(r, width)
    if waivers:
        print("\nWaivers (report these to the user):")
        for k, v in waivers.items():
            print(f"  - {k}: {v}")
    if problems:
        print("\nAudit problems:")
        for p in problems:
            print(f"  - {p}")
    if not results:
        print("\nNo check was run: this is wrong whatever TLC finds.")
    ok = all(r.ok for r in results) and not problems
    print(f"\nLogs: {log_dir}")
    print("SUITE PASSED: the expectations held. Report what was checked, at which sizes, and what was not."
          if ok else "SUITE FAILED: don't report the spec as checked until this is resolved.")
    return ok


def make_log_dir(home: Path, override: str | None, evidence: str | None = None) -> Path:
    """`home` is the folder of the suite: what lies in it came with the repo, links too."""
    d = Path(evidence or override or home / ".tlc-runs" / time.strftime("%Y%m%d-%H%M%S"))
    inside(home, d)  # not what it returns: a full path would end up in the evidence, which people commit
    make_run_folder(d)
    return d


# --------------------------------------------------------------------------- commands
def make_runner(a: argparse.Namespace, spec: Path, jar: str | None = None,
                java_opts: Sequence[str] = (), home: Path | None = None) -> Runner:
    """See whether the spec may run at all, find Java and the jar, translate the spec's PlusCal,
    and open a log folder. `home` is the manifest's folder, where there is one."""
    hosts = Spec(spec).host_modules()
    if hosts and not a.allow_host_access:
        raise SetupError(f"error: {host_note(hosts)}")
    found = find_jar(a.jar or jar)
    java = find_java(tools_dir())
    if not java:
        raise SetupError(no_java())
    log_dir = make_log_dir(home or spec.parent, a.log_dir, getattr(a, "evidence", None))
    runner = Runner(java, found, log_dir, a.workers, a.java_opt or java_opts, a.allow_host_access)
    warn_unpinned(runner.classpath())
    if has_pluscal(spec.read_text(encoding="utf-8")) and not a.no_translate:
        ok, out = runner.translate(spec)
        if not ok:
            print(out)
            raise SetupError("error: PlusCal translation failed (see output above)")
        print(f"Translated PlusCal in {spec.name} (with -nocfg).")
    check_loaded(runner.parse(spec), Spec(spec), spec.parent, allow_host=runner.allow_host)
    return runner


def find_approved(manifest: Manifest, given: str | None) -> tuple[Path | None, Approved | None]:
    """The approved.json to hold the suite to: the one given, or the one beside the manifest."""
    path = Path(given) if given else manifest.path.parent / "approved.json"
    return (path, load_approved(path)) if given or path.is_file() else (None, None)


def with_coverage(check: Check) -> Check:
    """A main check also counts how often each action was taken, so one that never is shows up."""
    if not is_claim(check) or "-coverage" in check.tlc_args:
        return check
    return replace(check, tlc_args=[*check.tlc_args, "-coverage", "1"])


class GeneratedRuns:
    """Runs the modules strict mode writes: each one extends the spec, in a folder of its own."""

    def __init__(self, spec: Path, runner: Runner, kept: Kept | None = None) -> None:
        self.spec, self.runner, self.kept, self.count = spec, runner, kept, 0

    def __call__(self, name: str, module: str, cfg_text: str, expect: str) -> CheckResult:
        self.count += 1
        check = Check(name=f"generated: {name}", kind="single", cfg_text=cfg_text, expect=expect,
                      index=GENERATED_FROM + self.count)
        print(f"... {check.name}: {expect} expected", flush=True)
        with scratch_dir("auspex-gen-") as work:
            for f in self.spec.parent.glob("*.tla"):
                shutil.copy2(f, work / f.name)
            root = work / f"{MODULE}.tla"
            root.write_text(module, encoding="utf-8")
            return run_check(check, root, self.runner, self.kept)


def refused_before(strict: Strict, frozen: list[Difference]) -> list[Problem]:
    """What strict mode refuses without running TLC. What waits for a person is said, and doesn't stop the
    checks."""
    for message in [p.message for p in strict.waiting()] + [d.message for d in frozen]:
        print(f"... {message}: the suite fails until a person approves this", flush=True)
    return strict.before_running()


def refuse_unsafe(manifest: Manifest) -> None:
    unsafe = manifest.unsafe_settings()
    if unsafe:
        raise SetupError(f"error: {manifest.path.name} sets {', '.join(unsafe)}, which can run any program. "
                         f"Pass {HOST_FLAG} if you trust it.")


def run_checks(manifest: Manifest, runner: Runner, inputs: dict[str, str],
               kept: Kept | None = None) -> tuple[list[CheckResult], list[str]]:
    """Run every check. Also gives the ones during which a file of the suite changed, even if it was put
    back later: the runs after that one read something else."""
    results, changed = [], []
    began = time.monotonic()
    for i, c in enumerate(manifest.checks, 1):
        spent = f" ({round(time.monotonic() - began)}s so far)" if i > 1 else ""
        check = with_coverage(c)
        spent = " (the last run has its verdict, and no file changed)" if kept and kept.find(check) else spent
        print(f"... check {i} of {len(manifest.checks)}: {c.name}{spent}", flush=True)
        results.append(run_check(check, manifest.spec, runner, kept))
        if input_digests(manifest) != inputs:
            changed.append(c.name)
    return results, changed


def kept_verdicts(a: argparse.Namespace, manifest: Manifest, runner: Runner,
                  inputs: dict[str, str]) -> Kept | None:
    """With --resume, what a stopped run of this same suite already found. Old logs go, except the ones that
    belong to it."""
    home = manifest.path.parent
    jars = map(Path, runner.classpath().split(os.pathsep))
    made_from = sha(json.dumps([inputs, made_by(jars), list(runner.java_opts), a.allow_host_access]))
    kept = Kept(inside(home, home / SUITE_FILE), made_from) if a.resume else None
    logs = kept.logs() if kept else set()
    for old in runner.log_dir.glob("[0-9][0-9]*-*.log") if a.evidence else ():
        if old.resolve() not in logs:
            old.unlink()
    return kept


def cmd_suite(a: argparse.Namespace) -> int:
    began, started = time.monotonic(), datetime.now(timezone.utc).isoformat(timespec="seconds")
    manifest = load_manifest(Path(a.manifest))
    if not a.allow_host_access:
        refuse_unsafe(manifest)
    approved_path, approved = find_approved(manifest, a.approved)
    home = manifest.path.parent
    runner = make_runner(a, manifest.spec, manifest.jar, manifest.java_opts, home)
    out = inside(home, Path(a.json or runner.log_dir / "suite.json")) if a.json or a.evidence else None
    report = judge_suite(a, manifest, runner, approved)
    report.started, report.approved = started, approved_path
    report.seconds = round(time.monotonic() - began, 1)
    print_report(manifest.spec, report.audit.results, report.problems, manifest.waivers, runner.log_dir)
    if uncited := report.audit.uncited_requirements():
        print(f"note: no checked property cites {', '.join(uncited)}. Fine if this spec isn't about them.")
    if out:
        report.write(out)
    return 0 if report.ok else 1


def judge_suite(a: argparse.Namespace, manifest: Manifest, runner: Runner,
                approved: Approved | None) -> SuiteReport:
    """Run the checks and hold them to the rules; the strict ones that need no run come first."""
    inputs = input_digests(manifest)
    kept = kept_verdicts(a, manifest, runner, inputs)

    def hold(results: list[CheckResult]) -> tuple[Audit, list[Difference], Strict]:
        audit = Audit(manifest, results)
        stale = a.no_translate and has_pluscal(manifest.spec.read_text(encoding="utf-8"))
        return audit, differences(approved, audit) if approved else [], Strict(
            audit, approved, translated=not stale,
            unpinned=unpinned(map(Path, runner.classpath().split(os.pathsep))))

    def report(audit: Audit, problems: list[str], frozen: list[Difference], strict: list[Problem],
               generated: list[Generated]) -> SuiteReport:
        return SuiteReport(audit, a.strict, "", 0, tool_info(runner.classpath(), audit.results), inputs,
                           problems, None, frozen, strict, generated)

    if a.strict:
        _, frozen, strict = hold(foreseen(manifest))
        refused = refused_before(strict, frozen)
        if refused:
            return report(Audit(manifest, []), [p.with_key() for p in refused], [], refused, [])
    results, changed = run_checks(manifest, runner, inputs, kept)
    audit, frozen, strict = hold(results)
    found = strict.problems(GeneratedRuns(manifest.spec, runner, kept)) if a.strict else []
    problems = [p.with_key() for p in found] if a.strict else audit.problems()
    problems += [d.message for d in frozen]
    if changed or input_digests(manifest) != inputs:
        problems.append("a spec, config or requirement file changed while the suite ran"
                        + (f" (first during '{changed[0]}')" if changed else "") + ": run it again")
    return report(audit, problems, frozen, found, strict.generated)


def cfg_warnings(cfg_text: str) -> list[str]:
    s = parse_cfg(cfg_text)
    warnings = []
    if [w.upper() for w in s.get("CHECK_DEADLOCK", [])] == ["FALSE"]:
        warnings.append("deadlock checking is OFF in this cfg")
    if not cfg_names(s, "PROPERTY"):
        warnings.append("no PROPERTY: liveness/termination not checked")
    if not set(claims(cfg_text)) & set(cfg_names(s, "INVARIANT")):
        warnings.append("only type invariants: nothing about behavior is checked")
    return warnings


def cmd_run(a: argparse.Namespace) -> int:
    spec = Path(a.spec).resolve()
    if not spec.is_file():
        raise SetupError(f"error: spec not found: {spec}")
    cfg = a.cfg or f"{spec.stem}.cfg"
    check = Check(name=f"{spec.stem} ({Path(cfg).name})", kind="single", cfg=cfg, expect=a.expect,
                  timeout=a.timeout)
    check_files([check], spec)
    runner = make_runner(a, spec)
    r = run_check(check, spec, runner)
    print_report(spec, [r], [], {}, runner.log_dir)
    for warning in cfg_warnings(r.cfg_text):
        print(f"warning: {warning}")
    if r.ok and a.expect == "pass":
        print("note: a single passing run is not evidence by itself. Add witnesses and mutants (suite mode).")
    return 0 if r.ok else 1


def main() -> int:
    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = p.add_subparsers(dest="cmd", required=True)
    common = argparse.ArgumentParser(add_help=False)
    common.add_argument("--jar", help="path to tla2tools.jar")
    common.add_argument("--workers", default="auto", help="TLC worker threads (default auto)")
    common.add_argument("--java-opt", action="append", help="extra JVM option, e.g. -Xmx4g (repeatable)")
    common.add_argument("--no-translate", action="store_true",
                        help="skip PlusCal translation of the main spec")
    add_host_flag(common)
    common.add_argument("--log-dir", help="where to write TLC logs (default .tlc-runs/<time> beside the "
                        "manifest, or the spec for `run`)")

    s = sub.add_parser("suite", parents=[common], help="run a JSON manifest of checks")
    s.add_argument("manifest")
    s.add_argument("--json", help="also write a JSON report here")
    s.add_argument("--strict", action="store_true", help="refuse waivers nobody approved, properties that "
                   "can't fail and models too small to matter (see suite_strict.py)")
    s.add_argument("--approved", help="the approved.json to hold the suite to (default: beside the manifest)")
    s.add_argument("--evidence", metavar="DIR", help="keep logs and suite.json in DIR")
    s.add_argument("--resume", action="store_true", help="keep each verdict as it comes, and take the ones "
                   f"{SUITE_FILE.as_posix()} has from a run of the same files that was stopped")

    r = sub.add_parser("run", parents=[common], help="run one TLC check")
    r.add_argument("spec")
    r.add_argument("--cfg")
    r.add_argument("--expect", default="pass", choices=sorted(EXPECT_VALUES))
    r.add_argument("--timeout", type=int, default=900)

    a = p.parse_args()
    tolerant_output()
    return run_script(lambda: cmd_suite(a) if a.cmd == "suite" else cmd_run(a))


if __name__ == "__main__":
    sys.exit(main())
