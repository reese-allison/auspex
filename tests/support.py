"""Shared helpers and small fixtures for the script tests.

Tests that need TLC look for Java and tla2tools.jar where tlc.py does: $AUSPEX_TOOLS, else
the user cache that setup_tla.py installs to. Without them those tests are skipped. Run
everything with:

    AUSPEX_TOOLS=/path/to/tools python3 -m unittest discover -s tests
"""
from __future__ import annotations

import json
import os
import shutil
import subprocess
import sys
import tempfile
import unittest
from collections.abc import Sequence
from pathlib import Path
from typing import Any

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "scripts"))
sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "skills" / "formal-verify" / "scripts"))
sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "skills" / "tlaplus-model" / "scripts"))
import tla_env

ROOT = Path(__file__).resolve().parent.parent
TLA_SCRIPTS = ROOT / "skills" / "tlaplus-model" / "scripts"
FV_SCRIPTS = ROOT / "skills" / "formal-verify" / "scripts"

Json = dict[str, Any]  # test data is JSON, read field by field

TOOLS = tla_env.tools_dir()
JAVA = tla_env.find_java(TOOLS)
JAR = TOOLS / tla_env.TLC_JAR
COMMUNITY_JAR = TOOLS / tla_env.COMMUNITY_JAR
HAVE_TLC = bool(JAVA) and JAR.is_file()
HAVE_COMMUNITY = HAVE_TLC and COMMUNITY_JAR.is_file()

needs_tlc = unittest.skipUnless(HAVE_TLC, f"needs Java and tla2tools.jar in {TOOLS} (set AUSPEX_TOOLS)")
needs_community = unittest.skipUnless(
    HAVE_COMMUNITY, f"needs Java, tla2tools.jar and CommunityModules-deps.jar in {TOOLS}")

# Variables that change where the scripts look for tools; tests set them explicitly.
TOOL_VARS = ("AUSPEX_TOOLS", "PROOF_SKILLS_TOOLS", "TLA2TOOLS", "TLA2TOOLS_JAR", "COMMUNITY_MODULES_JAR",
             "AUSPEX_TRACE", "PYTHONIOENCODING")


def env(**extra: str) -> dict[str, str]:
    """os.environ with the tool variables cleared, AUSPEX_TOOLS set, and `extra` on top."""
    e = {k: v for k, v in os.environ.items() if k not in TOOL_VARS}
    e["AUSPEX_TOOLS"] = str(TOOLS)
    e.update(extra)
    return e


def run(script: Path, *args: str | Path, cwd: Path | None = None, env_vars: dict[str, str] | None = None,
        timeout: int = 600, stdin: str | None = None) -> subprocess.CompletedProcess[str]:
    """Run a script with this Python and capture its output as text."""
    return subprocess.run([sys.executable, str(script), *map(str, args)], cwd=cwd,
                          env=env_vars if env_vars is not None else env(),
                          capture_output=True, text=True, encoding="utf-8", errors="replace",
                          timeout=timeout, input=stdin, check=False)


def write_trace(path: Path, lines: Sequence[str]) -> Path:
    return write(path, "".join(line + "\n" for line in lines))


def write(path: Path, text: str) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8")
    return path


def link(path: Path, target: str | Path) -> Path:
    """A symlink, or a skipped test where the system won't make one (Windows without the right)."""
    path.parent.mkdir(parents=True, exist_ok=True)
    try:
        path.symlink_to(target)
    except OSError as e:
        raise unittest.SkipTest(f"can't make a symlink here: {e}") from e
    return path


class TempDirCase(unittest.TestCase):
    """Each test gets a fresh folder whose name has a space in it, so every path the
    scripts handle has one too."""

    def setUp(self) -> None:
        super().setUp()
        self.tmp = Path(tempfile.mkdtemp(prefix="auspex test "))
        self.addCleanup(shutil.rmtree, self.tmp, ignore_errors=True)

    def out(self, r: subprocess.CompletedProcess[str]) -> str:
        return r.stdout + r.stderr

    def assertExit(self, r: subprocess.CompletedProcess[str], code: int) -> None:
        self.assertEqual(r.returncode, code, f"want exit {code}\n--- output ---\n{self.out(r)}")

    def assertNoTraceback(self, r: subprocess.CompletedProcess[str]) -> None:
        self.assertNotIn("Traceback (most recent call last)", self.out(r), self.out(r))


# --------------------------------------------------------------------------- fixtures
# A counter that climbs to N and resets. Bounded and ReachesTop hold; W_Top is reachable
# (a witness); W_Never is never violated (a witness that is never reached).
TINY_SPEC = r"""---- MODULE Tiny ----
EXTENDS Naturals
CONSTANT N
VARIABLE x
vars == <<x>>

Init == x = 0

\* src: code/tiny.py:1-2
Inc ==
    /\ x < N
    /\ x' = x + 1

Reset ==
    /\ x = N
    /\ x' = 0

Next == Inc \/ Reset
Spec == Init /\ [][Next]_vars /\ WF_vars(Next)

\* @cite REQ-1
Bounded == x <= N

\* @cite REQ-2
ReachesTop == []<>(x = N)

W_Top == x /= N
W_Never == x <= N
====
"""

TINY_CFG = """SPECIFICATION Spec
CONSTANT N = 2
INVARIANT Bounded
PROPERTY ReachesTop
"""


def tiny_manifest() -> Json:
    """A suite for Tiny that passes: a main run, a witness and two caught mutants."""
    return {
        "spec": "Tiny.tla",
        "purpose": {"statement": "x stays within N and keeps coming back to N.",
                    "properties": ["Bounded", "ReachesTop"]},
        "cites": {"requirements": "req", "map": {}},
        "waivers": {},
        "checks": [
            {"name": "main", "kind": "main", "cfg": "MC.cfg", "expect": "pass"},
            {"name": "witness top", "kind": "witness",
             "cfg_text": "SPECIFICATION Spec\nCONSTANT N = 2\nINVARIANT W_Top\n",
             "expect": "safety", "expect_property": "W_Top"},
            {"name": "mutant boundary", "kind": "mutant", "cfg": "MC.cfg",
             "mutate": [{"old": "/\\ x < N", "new": "/\\ x <= N"}],
             "expect": "safety", "expect_property": "Bounded", "targets": "Bounded"},
            {"name": "mutant unfair", "kind": "mutant", "cfg": "MC.cfg",
             "mutate": [{"old": "WF_vars(Next)", "new": "TRUE"}],
             "expect": "liveness", "targets": "ReachesTop"},
        ],
    }


def make_tiny(folder: Path, manifest: Json | None = None) -> Path:
    """Write Tiny.tla, MC.cfg, a req/ folder and checks.json into folder; return checks.json."""
    write(folder / "Tiny.tla", TINY_SPEC)
    write(folder / "MC.cfg", TINY_CFG)
    write(folder / "req" / "REQ-1.md", "# REQ-1\nx never passes N.\n")
    write(folder / "req" / "REQ-2.md", "# REQ-2\nx keeps reaching N.\n")
    return write(folder / "checks.json", json.dumps(manifest or tiny_manifest(), indent=2))


# A door that people walk through. Used for trace replay.
DOOR_SPEC = r"""---- MODULE Door ----
EXTENDS Naturals
CONSTANT People
VARIABLES state, opens, inside
vars == <<state, opens, inside>>

Init == state = "closed" /\ opens = 0 /\ inside = {}

Open ==
    /\ state = "closed"
    /\ state' = "open"
    /\ opens' = opens + 1
    /\ UNCHANGED inside

Close ==
    /\ state = "open"
    /\ state' = "closed"
    /\ UNCHANGED <<opens, inside>>

Enter(p) ==
    /\ state = "open"
    /\ p \in People
    /\ inside' = inside \cup {p}
    /\ UNCHANGED <<state, opens>>

Next == Open \/ Close \/ \E p \in People : Enter(p)
Spec == Init /\ [][Next]_vars
====
"""

DOOR_TRACE_CFG: Json = {
    "spec": "Door.tla",
    "constants": {"People": "{\"ann\", \"bob\"}"},
    "sets": ["inside"],
}


def ev(action: str, args: Json | None = None, **vars_: object) -> str:
    return json.dumps({"action": action, "args": args or {}, "vars": vars_})
