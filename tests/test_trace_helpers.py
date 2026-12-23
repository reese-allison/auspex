"""Every shipped trace helper writes the format in assets/trace/FORMAT.md."""
from __future__ import annotations

import shutil
import sys
import unittest

import support
from support import TempDirCase, run, write

import trace_conformance

CONFORM = support.TLA_SCRIPTS / "trace_conformance.py"
HELPERS = support.ROOT / "skills" / "tlaplus-model" / "assets" / "trace"


class Helpers(TempDirCase):
    def conforms(self, language: str, tool: str | None = None) -> None:
        if tool and not shutil.which(tool):
            self.skipTest(f"{tool} isn't installed")
        r = run(CONFORM, language, env_vars=support.env(GOCACHE=str(self.tmp / "go")))
        self.assertExit(r, 0)

    def test_python(self) -> None:
        self.conforms("python")

    def test_go(self) -> None:
        self.conforms("go", "go")

    def test_typescript(self) -> None:
        self.conforms("typescript", "node")

    def test_rust(self) -> None:
        self.conforms("rust", "rustc")

    def test_a_helper_that_drops_the_header_is_caught(self) -> None:
        text = (HELPERS / "python" / "auspex_trace.py").read_text(encoding="utf-8")
        self.assertIn("path.write_bytes(_header(name)", text)
        write(self.tmp / "auspex_trace.py", text.replace("write_bytes(_header(name)", 'write_bytes(""'))
        write(self.tmp / "conformance.py",
              (HELPERS / "python" / "conformance.py").read_text(encoding="utf-8"))
        r = run(CONFORM, "--run", sys.executable, self.tmp / "conformance.py")
        self.assertExit(r, 1)
        self.assertIn("the header is", r.stdout)

    def broken_helper(self, old: str, new: str) -> str:
        """What the check says about the Python helper after one change to it."""
        text = (HELPERS / "python" / "auspex_trace.py").read_text(encoding="utf-8")
        self.assertIn(old, text)
        write(self.tmp / "auspex_trace.py", text.replace(old, new))
        shutil.copy2(HELPERS / "python" / "conformance.py", self.tmp / "conformance.py")
        r = run(CONFORM, "--run", sys.executable, self.tmp / "conformance.py")
        self.assertExit(r, 1)
        self.assertIn("helper: does NOT conform", r.stdout)
        return r.stdout

    def test_each_rule_of_the_format(self) -> None:
        for old, new, needle in (
            ("while unique in self.used:", "while False:", "with AUSPEX_TRACE_DIR it wrote"),
            ("sort_keys=True)", "sort_keys=True).replace('ann', 'Ann')", "first_test.ndjson: steps are"),
            ('newline="\\n"', 'newline="\\r\\n"', "every line must end with"),
            ('_header("") if f.tell() == 0 else ""', '""', "the header is"),
            ('"args": args or {}', '"args": {**(args or {}), "n": 0} if "n" in (args or {}) else args or {}',
             "writer 0 lost steps"),
        ):
            with self.subTest(needle):
                self.assertIn(needle, self.broken_helper(old, new))

    def test_a_program_that_cannot_be_built_or_run(self) -> None:
        r = run(CONFORM, "--run", sys.executable, "-c", "raise SystemExit(3)")
        self.assertExit(r, 2)
        self.assertIn("the program failed (exit 3)", r.stderr)
        self.assertExit(run(CONFORM), 2)
        for language, needle in (("go", "go isn't installed"), ("rust", "rustc isn't installed")):
            r = run(CONFORM, language, env_vars=support.env(PATH=str(self.tmp)))
            self.assertExit(r, 2)
            self.assertIn(needle, r.stderr)

    def test_a_compiler_error_is_shown(self) -> None:
        with self.assertRaises(trace_conformance.BuildError) as e:
            trace_conformance.make([sys.executable, "-c", "raise SystemExit('no such type')"], self.tmp)
        self.assertIn("no such type", str(e.exception))

    def test_the_example_uses_the_shipped_helper(self) -> None:
        self.assertEqual((support.ROOT / "examples" / "lease" / "code" / "auspex_trace.py").read_bytes(),
                         (HELPERS / "python" / "auspex_trace.py").read_bytes())


if __name__ == "__main__":
    unittest.main()
