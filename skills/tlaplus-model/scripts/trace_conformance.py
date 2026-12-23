#!/usr/bin/env python3
"""Check that a trace helper writes the format in assets/trace/FORMAT.md.

  trace_conformance.py python|go|typescript|rust    # the helpers that ship with Auspex
  trace_conformance.py --run CMD...                 # your own helper's conformance program

The program does what assets/trace/python/conformance.py does, in its own language: two traces
with the same name, one with eight writers at once, and a try at a null and a fraction. It runs
three times: with AUSPEX_TRACE_DIR, with AUSPEX_TRACE, and with neither, when it must write
nothing. Exit codes: 0 the helper conforms, 1 it doesn't, 2 the program couldn't be built or run.
Standard library only.
"""
from __future__ import annotations

import argparse
import json
import os
import shutil
import subprocess
import sys
import tempfile
from collections.abc import Sequence
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from tla_env import program_path, run_script

HELPERS = Path(__file__).resolve().parent.parent / "assets" / "trace"
OPEN = {"action": "Open", "args": {}, "vars": {"state": "open", "count": 1}}
ENTER = {"action": "Enter", "args": {"who": "ann"},
         "vars": {"inside": ["ann", "bob"], "log": [1, 1, 2], "ok": True,
                  "seats": {"a1": {"by": 'ann "A"\n<é>'}}}}
RUN = "conformance-run"
WRITERS, STEPS_EACH = 8, 25
FILES = ["first_test-2.ndjson", "first_test.ndjson", "many_at_once.ndjson"]


class BuildError(Exception):
    """The helper's program couldn't be built or run."""


# --------------------------------------------------------------------------- building a shipped helper
def tool(name: str) -> str:
    found = program_path(name)
    if not found:
        raise BuildError(f"{name} isn't installed")
    return found


def make(cmd: Sequence[str], cwd: Path, **env: str) -> None:
    r = subprocess.run(cmd, cwd=cwd, env={**os.environ, **env}, capture_output=True, text=True, check=False)
    if r.returncode:
        raise BuildError(f"{Path(cmd[0]).name} failed:\n{r.stdout}{r.stderr}")


def program(work: Path) -> Path:
    return work / ("conformance.exe" if os.name == "nt" else "conformance")


def build_go(work: Path) -> list[str]:
    (work / "auspextrace").mkdir()
    (work / "auspextrace.go").replace(work / "auspextrace" / "auspextrace.go")
    (work / "conformance.go.txt").replace(work / "main.go")
    (work / "go.mod").write_text("module conformance\n\ngo 1.21\n", encoding="utf-8")
    make([tool("go"), "build", "-o", str(program(work)), "."], work, GOTOOLCHAIN="local", GOFLAGS="-mod=mod")
    return [str(program(work))]


def build_rust(work: Path) -> list[str]:
    make([tool("rustc"), "--edition", "2021", "-o", str(program(work)), "conformance.rs"], work)
    return [str(program(work))]


def build_typescript(work: Path) -> list[str]:
    (work / "package.json").write_text('{"type": "module"}\n', encoding="utf-8")
    return [tool("node"), "--experimental-strip-types", "--no-warnings", str(work / "conformance.ts")]


def build_python(work: Path) -> list[str]:
    return [sys.executable, str(work / "conformance.py")]


BUILD = {"python": build_python, "go": build_go, "typescript": build_typescript, "rust": build_rust}


def build(language: str, work: Path) -> list[str]:
    """Copy a shipped helper and its program into `work`, build it, and return the command to run."""
    for f in (HELPERS / language).iterdir():
        if f.is_file():
            shutil.copy2(f, work / f.name)
    return BUILD[language](work)


# --------------------------------------------------------------------------- checking what it wrote
class Conformance:
    def __init__(self, cmd: Sequence[str], helper: str | None, work: Path) -> None:
        self.cmd, self.helper, self.work = cmd, helper, work
        self.here = work / "elsewhere"
        self.here.mkdir()
        self.problems: list[str] = []

    def go(self, **env: str) -> None:
        clean = {k: v for k, v in os.environ.items() if not k.startswith("AUSPEX_TRACE")}
        r = subprocess.run(self.cmd, cwd=self.here, env={**clean, **env}, capture_output=True, text=True,
                           errors="replace", check=False)
        if r.returncode:
            raise BuildError(f"the program failed (exit {r.returncode}):\n{r.stdout}{r.stderr}")

    def steps(self, path: Path, name: str) -> list[dict[str, object]]:
        """The steps in one trace, after a look at its line ends and header."""
        raw = path.read_bytes()
        if not raw.endswith(b"\n") or b"\r" in raw:
            self.problems.append(f"{path.name}: every line must end with \\n alone")
        lines: list[dict[str, object]] = [json.loads(line) for line in raw.decode("utf-8").splitlines()]
        head = lines[0] if lines else {}
        want = {"auspex_trace": 1, "helper": self.helper or head.get("helper"), "name": name, "run": RUN}
        if head != want or not head.get("helper"):
            self.problems.append(f"{path.name}: the header is {head}, want {want}")
        return lines[1:]

    def with_folder(self) -> bool:
        """AUSPEX_TRACE_DIR: one file for each trace, and no step lost between writers."""
        folder = self.work / "traces"
        self.go(AUSPEX_TRACE_DIR=str(folder), AUSPEX_TRACE_RUN=RUN)
        got = sorted(f.name for f in folder.glob("*")) if folder.is_dir() else []
        if got != FILES:
            self.problems.append(f"with AUSPEX_TRACE_DIR it wrote {got}, want {FILES}")
            return False
        for name in FILES[:2]:
            steps = self.steps(folder / name, "first test/é")
            if steps != [OPEN, ENTER]:
                self.problems.append(f"{name}: steps are {steps}, want {[OPEN, ENTER]}")
        self.many_at_once(folder / FILES[2])
        return True

    def many_at_once(self, path: Path) -> None:
        ticks = self.steps(path, "many at once")
        for t in range(WRITERS):
            want = [{"thread": t, "n": n} for n in range(STEPS_EACH)]
            if [args for s in ticks if (args := s["args"]) in want] != want:
                self.problems.append(f"{path.name}: writer {t} lost steps or wrote them out of order")
        if len(ticks) != WRITERS * STEPS_EACH:
            self.problems.append(f"{path.name}: {len(ticks)} steps, want {WRITERS * STEPS_EACH} (a null or "
                                 "a fraction must not be written)")

    def with_one_file(self) -> None:
        """AUSPEX_TRACE: everything in one file, in order."""
        single = self.work / "one.ndjson"
        self.go(AUSPEX_TRACE=str(single), AUSPEX_TRACE_RUN=RUN)
        steps = self.steps(single, "") if single.is_file() else []
        want = WRITERS * STEPS_EACH + 4
        if steps[:4] != [OPEN, ENTER, OPEN, ENTER] or len(steps) != want:
            self.problems.append(f"with AUSPEX_TRACE it wrote {len(steps)} steps to one file, want {want} in "
                                 "order")

    def switched_off(self) -> None:
        before = sorted(p.name for p in self.here.iterdir())
        self.go()
        if sorted(p.name for p in self.here.iterdir()) != before:
            self.problems.append("with neither variable set it still wrote a file")

    def check(self) -> list[str]:
        if self.with_folder():
            self.with_one_file()
            self.switched_off()
        return self.problems


def main(argv: list[str]) -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("language", nargs="?", choices=list(BUILD))
    ap.add_argument("--run", nargs=argparse.REMAINDER, metavar="CMD",
                    help="a conformance program of your own; goes last")
    a = ap.parse_args(argv)
    if bool(a.language) == bool(a.run):
        ap.error("name a shipped helper, or give --run CMD")
    with tempfile.TemporaryDirectory(prefix="auspex-conformance-") as tmp:
        try:
            built = Path(tmp) / "build"
            built.mkdir()
            problems = Conformance(a.run or build(a.language, built), a.language, Path(tmp)).check()
        except (BuildError, OSError, ValueError, KeyError) as e:
            print(f"error: {e}", file=sys.stderr)
            return 2
    for p in problems:
        print(f"  - {p}")
    verdict = "does NOT conform" if problems else "conforms to trace format 1"
    print(f"{a.language or 'helper'}: {verdict}")
    return 1 if problems else 0


if __name__ == "__main__":
    sys.exit(run_script(lambda: main(sys.argv[1:])))
