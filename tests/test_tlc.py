"""tlc.py: tool lookup, argument handling, exit codes and output files."""
from __future__ import annotations

import os
import types
import unittest
from pathlib import Path
from unittest import mock

import support
from support import TINY_CFG, TINY_SPEC, TempDirCase, needs_tlc, run, write

import tlc

TLC = support.TLA_SCRIPTS / "tlc.py"


class ToolsDir(unittest.TestCase):
    def fake_os(self, name: str, environ: dict) -> types.SimpleNamespace:
        return types.SimpleNamespace(name=name, environ=environ, pathsep=";" if name == "nt" else ":")

    def test_auspex_tools_wins(self):
        with mock.patch.object(tlc, "os", self.fake_os("posix", {"AUSPEX_TOOLS": "/a b/tools",
                                                                  "PROOF_SKILLS_TOOLS": "/old"})):
            self.assertEqual(tlc.tools_dir(), Path("/a b/tools"))

    def test_old_variable_still_read(self):
        with mock.patch.object(tlc, "os", self.fake_os("posix", {"PROOF_SKILLS_TOOLS": "/old"})):
            self.assertEqual(tlc.tools_dir(), Path("/old"))

    def test_xdg_cache(self):
        with mock.patch.object(tlc, "os", self.fake_os("posix", {"XDG_CACHE_HOME": "/xdg"})):
            self.assertEqual(tlc.tools_dir(), Path("/xdg") / "auspex")

    def test_windows_uses_localappdata(self):
        fake = self.fake_os("nt", {"LOCALAPPDATA": r"C:\Users\Some One\AppData\Local"})
        with mock.patch.object(tlc, "os", fake):
            got = str(tlc.tools_dir())
        self.assertTrue(got.startswith(r"C:\Users\Some One\AppData\Local"), got)
        self.assertTrue(got.endswith("auspex"), got)


class Classpath(TempDirCase):
    def test_missing_jar(self):
        with mock.patch.dict(os.environ, {}, clear=False):
            os.environ.pop("TLA2TOOLS", None)
            self.assertIsNone(tlc.classpath(self.tmp))

    def test_jar_and_community_modules(self):
        write(self.tmp / "tla2tools.jar", "")
        write(self.tmp / "CommunityModules-deps.jar", "")
        with mock.patch.dict(os.environ, {}, clear=False):
            os.environ.pop("TLA2TOOLS", None)
            cp = tlc.classpath(self.tmp)
        self.assertEqual(cp.split(os.pathsep),
                         [str(self.tmp / "tla2tools.jar"), str(self.tmp / "CommunityModules-deps.jar")])

    def test_tla2tools_env_overrides(self):
        jar = write(self.tmp / "other place" / "tla2tools.jar", "")
        with mock.patch.dict(os.environ, {"TLA2TOOLS": str(jar)}):
            self.assertEqual(tlc.classpath(self.tmp / "empty"), str(jar))

    def test_windows_separator(self):
        write(self.tmp / "tla2tools.jar", "")
        write(self.tmp / "CommunityModules-deps.jar", "")
        fake = types.SimpleNamespace(name="nt", environ={}, pathsep=";")
        with mock.patch.object(tlc, "os", fake):
            self.assertEqual(tlc.classpath(self.tmp).count(";"), 1)


class FindJava(TempDirCase):
    def test_none_when_nothing_found(self):
        with mock.patch.object(tlc.shutil, "which", return_value=None):
            self.assertIsNone(tlc.find_java(self.tmp))

    def test_portable_jre(self):
        exe = "java.exe" if os.name == "nt" else "java"
        java = write(self.tmp / "jre" / "jdk-21" / "bin" / exe, "")
        with mock.patch.object(tlc.shutil, "which", return_value=None):
            self.assertEqual(tlc.find_java(self.tmp), str(java))

    def test_java_on_path_that_fails_falls_back(self):
        with mock.patch.object(tlc.shutil, "which", return_value="/no/such/java"):
            self.assertIsNone(tlc.find_java(self.tmp))


class ResolveConfig(TempDirCase):
    def test_default_is_next_to_spec(self):
        self.assertEqual(tlc.resolve_config(None, self.tmp, "Spec"), self.tmp / "Spec.cfg")

    def test_relative_prefers_spec_dir(self):
        write(self.tmp / "MC.cfg", "")
        self.assertEqual(tlc.resolve_config("MC.cfg", self.tmp, "Spec"), self.tmp / "MC.cfg")

    def test_relative_falls_back_to_cwd(self):
        got = tlc.resolve_config("elsewhere.cfg", self.tmp, "Spec")
        self.assertEqual(got, Path.cwd() / "elsewhere.cfg")

    def test_absolute(self):
        p = self.tmp / "abs dir" / "X.cfg"
        self.assertEqual(tlc.resolve_config(str(p), self.tmp, "Spec"), p)


class ParseArgs(unittest.TestCase):
    def test_extra_args_after_double_dash(self):
        ns, extra = tlc.parse_args(["S.tla", "--config", "M.cfg", "--", "-simulate", "num=5"])
        self.assertEqual((ns.spec, ns.config), ("S.tla", "M.cfg"))
        self.assertEqual(extra, ["-simulate", "num=5"])


class CommandLineWithoutTLC(TempDirCase):
    def test_help_exits_0(self):
        self.assertExit(run(TLC, "--help"), 0)

    def test_bad_option_exits_2(self):
        r = run(TLC, "X.tla", "--nope")
        self.assertExit(r, 2)
        self.assertNoTraceback(r)

    def test_missing_spec_exits_2(self):
        r = run(TLC, self.tmp / "Nope.tla")
        self.assertExit(r, 2)
        self.assertIn("spec not found", r.stderr)

    def test_no_java_exits_2(self):
        spec = write(self.tmp / "Tiny.tla", TINY_SPEC)
        empty = self.tmp / "no tools"
        empty.mkdir()
        r = run(TLC, spec, env_vars=support.env(AUSPEX_TOOLS=str(empty), PATH=str(empty)))
        self.assertExit(r, 2)
        self.assertIn("no Java found", r.stderr)
        self.assertNoTraceback(r)

    @unittest.skipUnless(support.JAVA, "needs Java")
    def test_no_jar_exits_2(self):
        spec = write(self.tmp / "Tiny.tla", TINY_SPEC)
        empty = self.tmp / "no tools"
        empty.mkdir()
        r = run(TLC, spec, env_vars=support.env(AUSPEX_TOOLS=str(empty)))
        self.assertExit(r, 2)
        self.assertIn("tla2tools.jar not found", r.stderr)
        self.assertIn(str(empty / "tla2tools.jar"), r.stderr)

    @unittest.skipUnless(support.JAVA, "needs Java")
    def test_tla2tools_pointing_nowhere_names_that_path(self):
        spec = write(self.tmp / "Tiny.tla", TINY_SPEC)
        missing = self.tmp / "gone" / "tla2tools.jar"
        r = run(TLC, spec, env_vars=support.env(TLA2TOOLS=str(missing)))
        self.assertExit(r, 2)
        self.assertIn(f"TLA2TOOLS points at {missing}", r.stderr)


@needs_tlc
class CommandLineWithTLC(TempDirCase):
    def setUp(self):
        super().setUp()
        self.dir = self.tmp / "spec dir"
        write(self.dir / "Tiny.tla", TINY_SPEC)
        write(self.dir / "MC.cfg", TINY_CFG)
        write(self.dir / "Witness.cfg", "SPECIFICATION Spec\nCONSTANT N = 2\nINVARIANT W_Top\n")

    def test_pass_exits_0(self):
        out = self.tmp / "out dir"
        r = run(TLC, self.dir / "Tiny.tla", "--config", "MC.cfg", "--out", out)
        self.assertExit(r, 0)
        self.assertIn("RESULT: exit 0 - no violation", r.stdout)
        self.assertTrue((out / "tlc.log").is_file())
        self.assertFalse((out / "trace.md").exists())
        self.assertFalse((out / "states").exists())

    def test_invariant_violation_exits_12_with_trace(self):
        out = self.tmp / "out dir"
        r = run(TLC, self.dir / "Tiny.tla", "--config", "Witness.cfg", "--out", out)
        self.assertExit(r, 12)
        self.assertIn("invariant violated", r.stdout)
        trace = (out / "trace.md").read_text(encoding="utf-8")
        self.assertIn("| # | Action | Code | Changed |", trace)
        self.assertIn("code/tiny.py:1-2", trace)  # the src: tag on Inc
        self.assertIn("⚠", trace)
        self.assertEqual(list(self.dir.glob("*_TTrace_*")), [])

    def test_trace_survives_a_console_without_utf8(self):
        # A Windows pipe uses a code page such as cp1252, which has no warning sign.
        out = self.tmp / "out"
        r = run(TLC, self.dir / "Tiny.tla", "--config", "Witness.cfg", "--out", out,
                env_vars=support.env(PYTHONIOENCODING="cp1252"))
        self.assertExit(r, 12)
        self.assertNoTraceback(r)
        self.assertIn("TRACE:", r.stdout)
        self.assertIn("⚠", (out / "trace.md").read_text(encoding="utf-8"))

    def test_parse_error_exits_150(self):
        write(self.dir / "Broken.tla", "---- MODULE Broken ----\nVARIABLE x\nInit == x = \n====\n")
        r = run(TLC, self.dir / "Broken.tla", "--config", "MC.cfg")
        self.assertExit(r, 150)
        self.assertIn("RESULT: parse/semantic error (SANY)", r.stdout)

    def test_sany_only(self):
        r = run(TLC, self.dir / "Tiny.tla", "--sany-only")
        self.assertExit(r, 0)
        self.assertIn("RESULT: SANY ok", r.stdout)

    def test_missing_config_exits_2(self):
        r = run(TLC, self.dir / "Tiny.tla", "--config", "Nope.cfg")
        self.assertExit(r, 2)
        self.assertIn("config not found", r.stderr)

    def test_extra_args_are_passed_to_tlc(self):
        r = run(TLC, self.dir / "Tiny.tla", "--config", "MC.cfg", "--out", self.tmp / "o",
                "--", "-simulate", "num=3", "-depth", "5")
        self.assertExit(r, 0)
        self.assertIn("simulat", (self.tmp / "o" / "tlc.log").read_text(encoding="utf-8").lower())


if __name__ == "__main__":
    unittest.main()
