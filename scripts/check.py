#!/usr/bin/env python3
"""Run every check this repo has. CI runs this same command.

  python3 scripts/check.py [fast|full|compat] [--only STEP ...] [--list]

  fast    lint, types, dead code, Python 3.9 rules, unit tests that need no Java (default)
  full    fast, plus the tests that run TLC, scripts/verify_assets.py and the coverage floor
  compat  every test and the asset check, with nothing installed: for the oldest Python

fast and full need the tools in requirements-dev.txt:

  python3 -m pip install --require-hashes -r requirements-dev.txt

full and compat need Java and the TLA+ jars (skills/tlaplus-model/scripts/setup_tla.py); they
fail without them, so a run that skipped the TLC tests can't pass for one that ran them.

Exit code: 0 when every step passed, 1 when one failed, 2 on a usage or setup error.
Works on Windows, macOS and Linux.
"""
from __future__ import annotations

import argparse
import ast
import importlib.util
import io
import json
import os
import subprocess
import sys
import tempfile
import time
import tokenize
from collections.abc import Iterator, Sequence
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass
from pathlib import Path
from typing import Callable

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "skills" / "tlaplus-model" / "scripts"))
from tla_env import COMMUNITY_JAR, TLC_JAR, SetupError, find_java, tolerant_output, tools_dir

ROOT = Path(__file__).resolve().parent.parent
TLA_SCRIPTS = ROOT / "skills" / "tlaplus-model" / "scripts"
FV_SCRIPTS = ROOT / "skills" / "formal-verify" / "scripts"
TRACE_HELPER = ROOT / "skills" / "tlaplus-model" / "assets" / "trace" / "python"
LEASE_CODE = ROOT / "examples" / "lease" / "code"
EVALS = ROOT / "evals"
TESTS = ROOT / "tests"

SHIPPED = (TLA_SCRIPTS, FV_SCRIPTS, TRACE_HELPER)
CODE = (*SHIPPED, ROOT / "scripts", LEASE_CODE, EVALS / "make_cases.py", EVALS / "triggers")
OLDEST_PYTHON = (3, 9)
AT_ONCE = 2  # test files run side by side; each one starts TLC, which takes several cores itself
SLOW_TESTS = ("test_dishonest.py", "test_stage.py", "test_evals.py")
COVERAGE_FLOOR = 90.0  # percent of lines and branches, for each file on its own
MISSING_TOOL = ("{0} isn't installed for {1}. Run: {1} -m pip install --require-hashes "
                "-r requirements-dev.txt")
SUPPRESSIONS = ("noqa", "type: ignore", "pragma: no cover", "pragma: no branch", "ruff: ", "mypy: ", "nosec")

@dataclass(frozen=True)
class Result:
    ok: bool
    output: str


def run(cmd: Sequence[str | Path], env: dict[str, str] | None = None) -> Result:
    """Run one command from the repo root and collect everything it prints."""
    r = subprocess.run([str(c) for c in cmd], cwd=ROOT, env=env, check=False, stdout=subprocess.PIPE,
                       stderr=subprocess.STDOUT, encoding="utf-8", errors="replace")
    return Result(r.returncode == 0, r.stdout)


def tool(module: str, *args: str | Path, env: dict[str, str] | None = None) -> Result:
    """Run a development tool as a module of this Python."""
    r = run([sys.executable, "-m", module, *args], env)
    if f"No module named {module}" in r.output:
        raise SetupError(MISSING_TOOL.format(module, sys.executable))
    return r


def vermin(*args: str | Path) -> Result:
    """vermin has no `python -m` form, and its own script may not be on PATH."""
    r = run([sys.executable, "-c", "import vermin; vermin.main()", *args])
    if "No module named 'vermin'" in r.output:
        raise SetupError(MISSING_TOOL.format("vermin", sys.executable))
    return r


def together(results: Sequence[Result]) -> Result:
    return Result(all(r.ok for r in results), "\n".join(r.output for r in results if not r.ok))


def python_files(places: Sequence[Path]) -> Iterator[Path]:
    for place in places:
        yield from [place] if place.is_file() else sorted(place.glob("*.py"))


# --------------------------------------------------------------------------- the steps
def lint() -> Result:
    return tool("ruff", "check", "--output-format", "concise", ROOT)


def suppressions() -> Result:
    """No comment may switch a check off. Exceptions go in pyproject.toml with a reason."""
    found = []
    for path in python_files([*CODE, TESTS]):
        source = io.StringIO(path.read_text(encoding="utf-8"))
        found += [f"{path.relative_to(ROOT)}:{t.start[0]}: {t.string.strip()}"
                  for t in tokenize.generate_tokens(source.readline)
                  if t.type == tokenize.COMMENT and any(s in t.string.lower() for s in SUPPRESSIONS)]
    return Result(not found, "\n".join(found))


def types() -> Result:
    # The lease example carries its own copy of auspex_trace.py, so it is checked separately.
    return together([
        tool("mypy", *SHIPPED, ROOT / "scripts", TESTS),
        tool("mypy", LEASE_CODE),
        tool("mypy", EVALS / "make_cases.py", EVALS / "triggers"),
    ])


def dead_code() -> Result:
    # Without the tests, so a function that only a test still calls counts as dead.
    return tool("vulture", *CODE)


def python39() -> Result:
    """The scripts must parse under the oldest Python's grammar and use only what it ships."""
    problems = []
    files = list(python_files([*CODE, TESTS]))
    for path in files:
        try:
            ast.parse(path.read_text(encoding="utf-8"), str(path), feature_version=OLDEST_PYTHON)
        except SyntaxError as e:
            problems.append(f"{path.relative_to(ROOT)}:{e.lineno}: {e.msg}")
    target = ".".join(map(str, OLDEST_PYTHON))
    api = vermin(f"--target={target}-", "--no-tips", "--violations", *files)
    return together([Result(not problems, "\n".join(problems)), api])


def need_yaml() -> None:
    """The tests of the skill headers skip without PyYAML, and a skipped test must not look like a
    passed one."""
    if importlib.util.find_spec("yaml") is None:
        raise SetupError(MISSING_TOOL.format("pyyaml", sys.executable))


def unit() -> Result:
    """The tests that need no Java: an empty tools folder makes the TLC ones skip."""
    need_yaml()
    with tempfile.TemporaryDirectory(prefix="auspex-no-tools-") as empty:
        return run([sys.executable, "-m", "unittest", "discover", "-s", TESTS],
                   {**os.environ, "AUSPEX_TOOLS": empty})


def need_tlc() -> None:
    tools = tools_dir()
    missing = [n for n in (TLC_JAR, COMMUNITY_JAR) if not (tools / n).is_file()]
    if not find_java(tools):
        missing.insert(0, "Java 11+")
    if missing:
        raise SetupError(f"this needs {', '.join(missing)} (tools folder: {tools}). Run "
                         "skills/tlaplus-model/scripts/setup_tla.py, or set AUSPEX_TOOLS")


def side_by_side(commands: Sequence[Sequence[str | Path]], env: dict[str, str] | None = None) -> Result:
    """Run commands that don't depend on each other, AT_ONCE at a time, in the order given."""
    with ThreadPoolExecutor(AT_ONCE) as pool:
        return together(list(pool.map(lambda cmd: run([sys.executable, *cmd], env), commands)))


def test_files() -> list[Sequence[str | Path]]:
    """One command for each test file, the slow ones first so that they don't come last alone."""
    names = sorted((p.name for p in TESTS.glob("test_*.py")), key=lambda n: (n not in SLOW_TESTS, n))
    return [["-m", "unittest", "discover", "-s", TESTS, "-p", name] for name in names]


ASSET_CHECK = (ROOT / "scripts" / "verify_assets.py",)


def tests() -> Result:
    need_tlc()
    return side_by_side(test_files())


def assets() -> Result:
    need_tlc()
    return run([sys.executable, *ASSET_CHECK])


def coverage() -> Result:
    """Every test and the asset check under coverage, then the floor for each file."""
    need_yaml()
    need_tlc()
    with tempfile.TemporaryDirectory(prefix="auspex-coverage-") as tmp:
        env = {**os.environ, "COVERAGE_FILE": str(Path(tmp) / "data")}
        tool("coverage", "--version", env=env)  # stops here when it isn't installed
        slow, *rest = test_files()
        ran = side_by_side([["-m", "coverage", "run", *cmd] for cmd in (slow, ASSET_CHECK, *rest)], env)
        if not ran.ok:
            return ran
        report = Path(tmp) / "coverage.json"
        made = together([tool("coverage", "combine", "--quiet", env=env),
                         tool("coverage", "json", "--quiet", "-o", report, env=env)])
        if not made.ok:
            return made
        low = below_floor(json.loads(report.read_text(encoding="utf-8")))
        table = tool("coverage", "report", env=env).output
    return Result(not low, "\n".join([table, *low]))


def below_floor(report: dict[str, dict[str, dict[str, dict[str, float]]]]) -> list[str]:
    """The files whose line and branch coverage together is under COVERAGE_FLOOR."""
    percent = {name: f["summary"]["percent_covered"] for name, f in report["files"].items()}
    return [f"{name}: {p:.1f}% covered, the floor is {COVERAGE_FLOOR:.0f}%"
            for name, p in sorted(percent.items()) if p < COVERAGE_FLOOR]


# --------------------------------------------------------------------------- choosing and running
STEPS: dict[str, tuple[str, Callable[[], Result]]] = {
    "lint": ("ruff, with a complexity limit of 10 for each function", lint),
    "suppressions": ("no comment switches a check off", suppressions),
    "types": ("mypy --strict, and no explicit Any", types),
    "dead-code": ("vulture", dead_code),
    "python39": ("Python 3.9 grammar and standard library", python39),
    "unit": ("unit tests that need no Java", unit),
    "tests": ("every test, TLC ones included", tests),
    "assets": ("scripts/verify_assets.py", assets),
    "coverage": (f"every test and the asset check, {COVERAGE_FLOOR:.0f}% of each file covered", coverage),
}
STATIC = ("lint", "suppressions", "types", "dead-code", "python39")
TIERS = {"fast": (*STATIC, "unit"), "full": (*STATIC, "coverage"), "compat": ("tests", "assets")}


def run_steps(names: Sequence[str]) -> int:
    failed = []
    for name in names:
        what, step = STEPS[name]
        print(f"... {name}: {what}", flush=True)
        started = time.monotonic()
        try:
            result = step()
        except SetupError as e:
            print(f"error: {name}: {e}", file=sys.stderr)
            return 2
        print(f"[{'ok  ' if result.ok else 'FAIL'}] {name} ({time.monotonic() - started:.0f}s)", flush=True)
        if not result.ok:
            failed.append(name)
            print(result.output.rstrip(), flush=True)
    print(f"== {len(names)} steps, {'all passed' if not failed else 'FAILED: ' + ', '.join(failed)}")
    return 1 if failed else 0


def main(argv: list[str]) -> int:
    tolerant_output()
    ap = argparse.ArgumentParser(prog="check.py", description=__doc__,
                                 formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("tier", nargs="?", default="fast", choices=sorted(TIERS))
    ap.add_argument("--only", nargs="+", choices=list(STEPS), metavar="STEP", help="run just these steps")
    ap.add_argument("--list", action="store_true", help="show the steps and stop")
    a = ap.parse_args(argv)
    if a.list:
        for name, (what, _) in STEPS.items():
            print(f"{name:<13} {what} ({', '.join(t for t, s in TIERS.items() if name in s)})")
        return 0
    return run_steps(a.only or TIERS[a.tier])


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
