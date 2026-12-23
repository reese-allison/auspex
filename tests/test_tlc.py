"""tlc.py: tool lookup, argument handling, exit codes and output files."""
from __future__ import annotations

import contextlib
import io
import os
import types
import unittest
from pathlib import Path
from unittest import mock

import support
from support import TINY_CFG, TINY_SPEC, TempDirCase, link, needs_tlc, run, write

import tla_env
import tla_text
import tlc
import tlc_check

TLC = support.TLA_SCRIPTS / "tlc.py"


class ToolsDir(unittest.TestCase):
    def fake_os(self, name: str, environ: dict[str, str]) -> types.SimpleNamespace:
        return types.SimpleNamespace(name=name, environ=environ, pathsep=";" if name == "nt" else ":")

    def test_auspex_tools_wins(self) -> None:
        with mock.patch.object(tla_env, "os", self.fake_os("posix", {"AUSPEX_TOOLS": "/a b/tools",
                                                                  "PROOF_SKILLS_TOOLS": "/old"})):
            self.assertEqual(tla_env.tools_dir(), Path("/a b/tools"))

    def test_old_variable_still_read(self) -> None:
        with mock.patch.object(tla_env, "os", self.fake_os("posix", {"PROOF_SKILLS_TOOLS": "/old"})):
            self.assertEqual(tla_env.tools_dir(), Path("/old"))

    def test_xdg_cache(self) -> None:
        with mock.patch.object(tla_env, "os", self.fake_os("posix", {"XDG_CACHE_HOME": "/xdg"})):
            self.assertEqual(tla_env.tools_dir(), Path("/xdg") / "auspex")

    def test_windows_uses_localappdata(self) -> None:
        fake = self.fake_os("nt", {"LOCALAPPDATA": r"C:\Users\Some One\AppData\Local"})
        with mock.patch.object(tla_env, "os", fake):
            got = str(tla_env.tools_dir())
        self.assertTrue(got.startswith(r"C:\Users\Some One\AppData\Local"), got)
        self.assertTrue(got.endswith("auspex"), got)


class Classpath(TempDirCase):
    def setUp(self) -> None:
        super().setUp()
        self.jar = write(self.tmp / "tla2tools.jar", "")

    def test_jar_alone(self) -> None:
        self.assertEqual(tla_env.classpath(self.jar, self.tmp), str(self.jar))

    def test_community_modules_from_the_first_folder_that_has_them(self) -> None:
        deps = write(self.tmp / "b" / "CommunityModules-deps.jar", "")
        write(self.tmp / "c" / "CommunityModules-deps.jar", "")
        cp = tla_env.classpath(self.jar, self.tmp / "a", self.tmp / "b", self.tmp / "c")
        self.assertEqual(cp.split(os.pathsep), [str(self.jar), str(deps)])

    def test_windows_separator(self) -> None:
        write(self.tmp / "CommunityModules-deps.jar", "")
        fake = types.SimpleNamespace(name="nt", environ={}, pathsep=";")
        with mock.patch.object(tla_env, "os", fake):
            self.assertEqual(tla_env.classpath(self.jar, self.tmp).count(";"), 1)

    def test_the_variable_names_the_file(self) -> None:
        write(self.tmp / "CommunityModules-deps.jar", "")
        mine = write(self.tmp / "mine.jar", "")
        with mock.patch.dict(os.environ, {"COMMUNITY_MODULES_JAR": str(mine)}):
            self.assertEqual(tla_env.classpath(self.jar, self.tmp), f"{self.jar}{os.pathsep}{mine}")
            mine.unlink()
            with self.assertRaisesRegex(tla_env.SetupError, "COMMUNITY_MODULES_JAR points at .*mine.jar"):
                tla_env.classpath(self.jar, self.tmp)

    def test_tla2tools_env_overrides(self) -> None:
        with mock.patch.dict(os.environ, {"TLA2TOOLS": str(self.jar), "TLA2TOOLS_JAR": ""}):
            self.assertEqual(tla_env.jar_path(self.tmp / "empty"), self.jar)
            # Both names have one meaning in every script.
            with mock.patch.dict(os.environ, {"TLA2TOOLS_JAR": "/x/other.jar"}):
                self.assertEqual(tla_env.jar_path(self.tmp / "empty"), Path("/x/other.jar"))
                self.assertRaises(tla_env.SetupError, tlc_check.find_jar, None)

    def test_logs_of_a_run_stay_out_of_git(self) -> None:
        for folder in (self.tmp / ".tlc-runs" / "mutate", self.tmp / ".tlc-out" / "MC"):
            tla_env.make_run_folder(folder)
            self.assertTrue(folder.is_dir())
            self.assertEqual((folder.parent / ".gitignore").read_text(encoding="utf-8"), "*\n")
        tla_env.make_run_folder(self.tmp / "evidence")
        self.assertEqual(list((self.tmp / "evidence").iterdir()), [])


class FindJava(TempDirCase):
    def test_none_when_nothing_found(self) -> None:
        with mock.patch("shutil.which", return_value=None):
            self.assertIsNone(tla_env.find_java(self.tmp))

    def test_portable_jre(self) -> None:
        exe = "java.exe" if os.name == "nt" else "java"
        java = write(self.tmp / "jre" / "jdk-21" / "bin" / exe, "")
        with mock.patch("shutil.which", return_value=None):
            self.assertEqual(tla_env.find_java(self.tmp), str(java))

    def test_java_on_path_that_fails_falls_back(self) -> None:
        with mock.patch("shutil.which", return_value="/no/such/java"):
            self.assertIsNone(tla_env.find_java(self.tmp))


    def answers(self, printed: str) -> mock.Mock:
        done = types.SimpleNamespace(returncode=0, stdout="", stderr=printed)
        return mock.Mock(return_value=done)

    def test_the_version_is_read(self) -> None:
        for printed, want in (('openjdk version "21.0.13.1" 2026-11-17', 21), ('java version "1.8.0_472"', 8),
                              ('Picked up X\nopenjdk version "25-ea" 2026-09-16', 25), ("hello", 0)):
            with mock.patch("subprocess.run", self.answers(printed)):
                self.assertEqual(tla_env.java_version("java"), want)

    def test_an_old_java_is_not_taken_and_is_named(self) -> None:
        java = str(self.tmp / "java")
        with mock.patch("shutil.which", return_value=java), \
                mock.patch("subprocess.run", self.answers('java version "1.8.0_472"')):
            self.assertIsNone(tla_env.find_java(self.tmp))
            self.assertIn("Java 8 is on PATH, and TLC needs 11 or newer", tla_env.no_java())
        with mock.patch("shutil.which", return_value=None):
            self.assertIn("no Java 11+ found", tla_env.no_java())

    def test_a_program_in_the_current_folder_is_not_taken(self) -> None:
        with mock.patch("shutil.which", return_value=".\\java.EXE"):
            self.assertIsNone(tla_env.program_path("java"))
            self.assertIsNone(tla_env.find_java(self.tmp))


class ParserOutput(TempDirCase):
    def test_java_that_cannot_start_the_tools(self) -> None:
        spec = tla_text.Spec(write(self.tmp / "Tiny.tla", TINY_SPEC))
        for said in ("Error: LinkageError\n\tjava.lang.UnsupportedClassVersionError: tla2sany/SANY has been",
                     "Error: Could not find or load main class tla2sany.SANY"):
            with self.assertRaisesRegex(tla_env.SetupError, "Java can't start the TLA"):
                tlc.check_loaded(said, spec, self.tmp, allow_host=False)

    def test_a_module_from_another_place(self) -> None:
        spec = tla_text.Spec(write(self.tmp / "Tiny.tla", TINY_SPEC))
        jar = "/x/tlc-1/Naturals.tla (jar:file:/x/tla2tools.jar!/tla2sany/StandardModules/Naturals.tla)"
        good = f"Parsing file {self.tmp / 'Tiny.tla'}\nParsing file {jar}\n"
        tlc.check_loaded(good, spec, self.tmp, allow_host=False)
        for bad in (f"Parsing file {self.tmp / 'x' / 'Tiny.tla'}\n", "Parsing file /elsewhere/Naturals.tla\n",
                    jar.replace("Naturals", "IOUtils").join(["Parsing file ", "\n"])):
            with self.subTest(bad), self.assertRaisesRegex(tla_env.SetupError, "parser loads"):
                tlc.check_loaded(good + bad, spec, self.tmp, allow_host=False)


class Links(TempDirCase):
    """A cloned repo can hold links to any file of the user's; nothing may be written through one."""

    def setUp(self) -> None:
        super().setUp()
        self.folder = self.tmp / "formal" / "x"
        self.folder.mkdir(parents=True)

    def test_a_plain_path(self) -> None:
        for path in (self.folder / "log.md", self.folder / "a" / "b.json", self.tmp / "other", self.folder):
            self.assertEqual(tla_env.inside(self.folder, path), path)

    def test_a_link_on_the_way(self) -> None:
        link(self.folder / "log.md", "../../.bashrc")  # it leads nowhere yet
        link(self.folder / "evidence", "../../docs")
        link(self.folder / "same", ".")
        for path in ("log.md", "evidence", "evidence/traces/a.ndjson", "same"):
            with self.assertRaisesRegex(tla_env.SetupError, "is a link"):
                tla_env.inside(self.folder, self.folder / path)

    def test_a_link_above_the_folder_is_the_users_own(self) -> None:
        way = link(self.tmp / "short", self.folder)
        self.assertEqual(tla_env.inside(self.folder, way / "log.md"), way / "log.md")
        link(self.folder / "log.md", "../y")
        with self.assertRaisesRegex(tla_env.SetupError, "is a link"):
            tla_env.inside(self.folder, way / "log.md")


class RunScript(unittest.TestCase):
    def ends(self, error: Exception) -> tuple[int, str]:
        with contextlib.redirect_stderr(io.StringIO()) as err:
            return tla_env.run_script(mock.Mock(side_effect=error)), err.getvalue()

    def test_a_crash_is_not_a_verdict(self) -> None:
        code, printed = self.ends(ZeroDivisionError("oops"))
        self.assertEqual(code, 2)
        self.assertIn("ZeroDivisionError: oops", printed)

    def test_a_setup_error_is_one_line(self) -> None:
        self.assertEqual(self.ends(tla_env.SetupError("no such folder")), (2, "error: no such folder\n"))
        self.assertEqual(self.ends(tla_env.SetupError("error: no folder")), (2, "error: no folder\n"))

    def test_the_answer_is_passed_on(self) -> None:
        self.assertEqual(tla_env.run_script(lambda: 1), 1)


class ResolveConfig(TempDirCase):
    def test_default_is_next_to_spec(self) -> None:
        self.assertEqual(tlc.resolve_config(None, self.tmp, "Spec"), self.tmp / "Spec.cfg")

    def test_relative_prefers_spec_dir(self) -> None:
        write(self.tmp / "MC.cfg", "")
        self.assertEqual(tlc.resolve_config("MC.cfg", self.tmp, "Spec"), self.tmp / "MC.cfg")

    def test_relative_falls_back_to_cwd(self) -> None:
        got = tlc.resolve_config("elsewhere.cfg", self.tmp, "Spec")
        self.assertEqual(got, Path.cwd() / "elsewhere.cfg")

    def test_absolute(self) -> None:
        p = self.tmp / "abs dir" / "X.cfg"
        self.assertEqual(tlc.resolve_config(str(p), self.tmp, "Spec"), p)


class ParseArgs(unittest.TestCase):
    def test_extra_args_after_double_dash(self) -> None:
        ns, extra = tlc.parse_args(["S.tla", "--config", "M.cfg", "--", "-simulate", "num=5"])
        self.assertEqual((ns.spec, ns.config), ("S.tla", "M.cfg"))
        self.assertEqual(extra, ["-simulate", "num=5"])


class CommandLineWithoutTLC(TempDirCase):
    def test_help_exits_0(self) -> None:
        self.assertExit(run(TLC, "--help"), 0)

    def test_bad_option_exits_2(self) -> None:
        r = run(TLC, "X.tla", "--nope")
        self.assertExit(r, 2)
        self.assertNoTraceback(r)

    def test_missing_spec_exits_2(self) -> None:
        r = run(TLC, self.tmp / "Nope.tla")
        self.assertExit(r, 2)
        self.assertIn("spec not found", r.stderr)

    def test_no_java_exits_2(self) -> None:
        spec = write(self.tmp / "Tiny.tla", TINY_SPEC)
        empty = self.tmp / "no tools"
        empty.mkdir()
        r = run(TLC, spec, env_vars=support.env(AUSPEX_TOOLS=str(empty), PATH=str(empty)))
        self.assertExit(r, 2)
        self.assertIn("no Java 11+ found", r.stderr)
        self.assertNoTraceback(r)

    @unittest.skipUnless(support.JAVA, "needs Java")
    def test_no_jar_exits_2(self) -> None:
        spec = write(self.tmp / "Tiny.tla", TINY_SPEC)
        empty = self.tmp / "no tools"
        empty.mkdir()
        r = run(TLC, spec, env_vars=support.env(AUSPEX_TOOLS=str(empty)))
        self.assertExit(r, 2)
        self.assertIn("tla2tools.jar not found", r.stderr)
        self.assertIn(str(empty / "tla2tools.jar"), r.stderr)

    @unittest.skipUnless(support.JAVA, "needs Java")
    def test_tla2tools_pointing_nowhere_names_that_path(self) -> None:
        spec = write(self.tmp / "Tiny.tla", TINY_SPEC)
        missing = self.tmp / "gone" / "tla2tools.jar"
        r = run(TLC, spec, env_vars=support.env(TLA2TOOLS=str(missing)))
        self.assertExit(r, 2)
        self.assertIn(f"TLA2TOOLS points at {missing}", r.stderr)


@needs_tlc
class CommandLineWithTLC(TempDirCase):
    def setUp(self) -> None:
        super().setUp()
        self.dir = self.tmp / "spec dir"
        write(self.dir / "Tiny.tla", TINY_SPEC)
        write(self.dir / "MC.cfg", TINY_CFG)
        write(self.dir / "Witness.cfg", "SPECIFICATION Spec\nCONSTANT N = 2\nINVARIANT W_Top\n")

    def test_pass_exits_0(self) -> None:
        out = self.tmp / "out dir"
        r = run(TLC, self.dir / "Tiny.tla", "--config", "MC.cfg", "--out", out)
        self.assertExit(r, 0)
        self.assertIn("RESULT: exit 0 - no violation", r.stdout)
        self.assertTrue((out / "tlc.log").is_file())
        self.assertFalse((out / "trace.md").exists())
        self.assertFalse((out / "states").exists())

    def test_invariant_violation_exits_12_with_trace(self) -> None:
        out = self.tmp / "out dir"
        r = run(TLC, self.dir / "Tiny.tla", "--config", "Witness.cfg", "--out", out)
        self.assertExit(r, 12)
        self.assertIn("invariant violated", r.stdout)
        trace = (out / "trace.md").read_text(encoding="utf-8")
        self.assertIn("| # | Action | Code | Changed |", trace)
        self.assertIn("code/tiny.py:1-2", trace)  # the src: tag on Inc
        self.assertIn("⚠", trace)
        self.assertEqual(list(self.dir.glob("*_TTrace_*")), [])

    def test_trace_survives_a_console_without_utf8(self) -> None:
        # A Windows pipe uses a code page such as cp1252, which has no warning sign.
        out = self.tmp / "out"
        r = run(TLC, self.dir / "Tiny.tla", "--config", "Witness.cfg", "--out", out,
                env_vars=support.env(PYTHONIOENCODING="cp1252"))
        self.assertExit(r, 12)
        self.assertNoTraceback(r)
        self.assertIn("TRACE:", r.stdout)
        self.assertIn("⚠", (out / "trace.md").read_text(encoding="utf-8"))

    def test_parse_error_exits_150(self) -> None:
        write(self.dir / "Broken.tla", "---- MODULE Broken ----\nVARIABLE x\nInit == x = \n====\n")
        r = run(TLC, self.dir / "Broken.tla", "--config", "MC.cfg")
        self.assertExit(r, 150)
        self.assertIn("RESULT: parse/semantic error (SANY)", r.stdout)

    def test_a_formula_of_the_wrong_level(self) -> None:
        write(self.dir / "Tiny.tla", TINY_SPEC.replace("Bounded == x <= N", "Bounded == (x' <= N)'"))
        r = run(TLC, self.dir / "Tiny.tla", "--sany-only")
        self.assertExit(r, 150)
        self.assertIn("Level error", r.stdout)
        self.assertNotIn("Linting of", r.stdout)

    def test_sany_only(self) -> None:
        r = run(TLC, self.dir / "Tiny.tla", "--sany-only")
        self.assertExit(r, 0)
        self.assertIn("RESULT: SANY ok", r.stdout)

    def test_missing_config_exits_2(self) -> None:
        r = run(TLC, self.dir / "Tiny.tla", "--config", "Nope.cfg")
        self.assertExit(r, 2)
        self.assertIn("config not found", r.stderr)

    def test_extra_args_are_passed_to_tlc(self) -> None:
        r = run(TLC, self.dir / "Tiny.tla", "--config", "MC.cfg", "--out", self.tmp / "o",
                "--", "-simulate", "num=3", "-depth", "5")
        self.assertExit(r, 0)
        self.assertIn("simulat", (self.tmp / "o" / "tlc.log").read_text(encoding="utf-8").lower())


if __name__ == "__main__":
    unittest.main()
