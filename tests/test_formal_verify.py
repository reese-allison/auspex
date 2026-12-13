"""formal-verify scripts: correspondence_check.py and doctor.py."""
from __future__ import annotations

import json
import re
import unittest

import support
from support import TempDirCase, run, write

CHECK = support.FV_SCRIPTS / "correspondence_check.py"
DOCTOR = support.FV_SCRIPTS / "doctor.py"


class Correspondence(TempDirCase):
    def setUp(self):
        super().setUp()
        self.root = self.tmp / "repo root"
        write(self.root / "code" / "my app.py", "".join(f"line {i}\n" for i in range(1, 31)))
        write(self.root / "code" / "lease.py", "".join(f"line {i}\n" for i in range(1, 31)))
        self.formal = self.root / "formal"

    def check(self, *extra):
        r = run(CHECK, self.formal, "--root", self.root, *extra)
        self.assertNoTraceback(r)
        return r

    def test_not_a_directory(self):
        r = run(CHECK, self.tmp / "nope")
        self.assertExit(r, 2)
        self.assertIn("not a directory", r.stderr)

    def test_all_resolve(self):
        write(self.formal / "Lease.tla", "\\* src: code/lease.py:10-20\nGrant == TRUE\n"
                                         "\\* src: code/lease.py\nExpire == TRUE\n")
        write(self.formal / "CORRESPONDENCE.md", "| Grant | `code/lease.py:10-12` |\n| spec | `Lease.tla:3` |\n")
        r = self.check()
        self.assertExit(r, 0)
        self.assertIn("0 broken", r.stdout)

    def test_missing_file_and_past_end(self):
        write(self.formal / "Lease.tla", "\\* src: code/gone.py:1-2\n\\* src: code/lease.py:25-40\n")
        r = self.check("--json")
        self.assertExit(r, 1)
        doc = json.loads(r.stdout)
        problems = sorted(b["problem"] for b in doc["broken"])
        self.assertEqual(problems, ["file missing", "line 40 past end of file (30 lines)"])

    def test_bad_line_range(self):
        write(self.formal / "Lease.tla", "\\* src: code/lease.py:20-10\n\\* src: code/lease.py:0\n")
        r = self.check("--json")
        self.assertExit(r, 1)
        self.assertEqual(len(json.loads(r.stdout)["broken"]), 2)

    def test_windows_style_paths(self):
        write(self.formal / "Lease.tla", "\\* src: code\\lease.py:10-20\n")
        write(self.formal / "CORRESPONDENCE.md", "| Grant | `code\\gone.py:1` |\n")
        r = self.check("--json")
        self.assertExit(r, 1)
        doc = json.loads(r.stdout)
        self.assertEqual(doc["pointers"], 2)
        self.assertEqual([b["target"] for b in doc["broken"]], ["code/gone.py"])

    def test_cells_only_in_correspondence_files(self):
        write(self.formal / "notes.md", "see `code/gone.py:1`\n")
        r = self.check()
        # notes.md isn't a correspondence file, so nothing was found, and nothing checked is a failure.
        self.assertExit(r, 1)
        self.assertIn("0 pointers", r.stdout)
        self.assertIn("no pointers to code found", r.stdout)

    def test_rows_left_blank_at_handoff_are_flagged(self):
        write(self.formal / "Lease.tla", "\\* src: code/lease.py:1\n")
        write(self.formal / "CORRESPONDENCE.md", "| Grant | `code/lease.py:` |\n| Write | `code/lease.py:3-4` |\n")
        r = self.check("--json")
        self.assertExit(r, 1)
        doc = json.loads(r.stdout)
        self.assertEqual(doc["broken"], [])
        self.assertEqual([u["target"] for u in doc["unfilled"]], ["code/lease.py"])

    def test_since_outside_git_warns_but_still_checks(self):
        write(self.formal / "Lease.tla", "\\* src: code/lease.py:1\n")
        r = self.check("--since", "HEAD~1")
        self.assertExit(r, 0)
        self.assertIn("git diff failed", r.stderr)
        self.assertIn("0 mapped files changed since HEAD~1", r.stdout)

    def test_lease_example(self):
        lease = support.ROOT / "examples" / "lease"
        r = run(CHECK, lease / "formal", "--root", lease)
        self.assertExit(r, 0)


class Doctor(TempDirCase):
    def test_empty_tools_dir(self):
        tools = self.tmp / "tools dir"
        tools.mkdir()
        r = run(DOCTOR, tools, env_vars=support.env(PATH=str(tools)))
        self.assertExit(r, 0)
        self.assertNoTraceback(r)
        self.assertIn(f"Tools dir: {tools}", r.stdout)
        for name in ("java", "tla2tools.jar", "CommunityModules", "git"):
            self.assertRegex(r.stdout, rf"miss\s+{name}")
        self.assertRegex(r.stdout, r"ok\s+python")

    def test_jars_found(self):
        tools = self.tmp / "tools"
        write(tools / "tla2tools.jar", "")
        write(tools / "CommunityModules-deps.jar", "")
        r = run(DOCTOR, tools)
        self.assertRegex(r.stdout, r"ok\s+tla2tools.jar")
        self.assertRegex(r.stdout, r"ok\s+CommunityModules")

    def test_tla2tools_env_is_honoured_like_tlc_py(self):
        jar = write(self.tmp / "elsewhere" / "tla2tools.jar", "")
        r = run(DOCTOR, self.tmp / "empty", env_vars=support.env(TLA2TOOLS=str(jar)))
        self.assertRegex(r.stdout, rf"ok\s+tla2tools.jar\s+{re.escape(str(jar))}")

    def test_default_tools_dir_from_env(self):
        r = run(DOCTOR, env_vars=support.env(AUSPEX_TOOLS=str(self.tmp)))
        self.assertIn(f"Tools dir: {self.tmp}", r.stdout)


if __name__ == "__main__":
    unittest.main()
