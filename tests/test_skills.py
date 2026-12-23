"""The skills' headers, read the way a strict YAML reader does.

A header the CLI forgives can still be refused elsewhere: an unquoted description with `once?"): it`
in it reads as a second key. `claude plugin validate` doesn't notice.
"""
from __future__ import annotations

import importlib
import importlib.util
import json
import re
import unittest
from pathlib import Path

import support
from support import Json

HAVE_YAML = importlib.util.find_spec("yaml") is not None
SKILLS = sorted((support.ROOT / "skills").glob("*/SKILL.md"))
COMMANDS = sorted((support.ROOT / "commands").glob("*.md"))
MAX_DESCRIPTION, MAX_NAME = 1024, 64  # what skill readers accept
# Files of the project an agent works on, and one of another plugin's skill.
THEIRS = ("SPEC.md", "SCOPE.md", "CORRESPONDENCE.md", "REQ-1.md", "README.md", "trace.md", "log.md")



@unittest.skipUnless(HAVE_YAML, "needs PyYAML (scripts/check.py fast and full refuse to run without it)")
class Headers(unittest.TestCase):
    def setUp(self) -> None:
        self.yaml = importlib.import_module("yaml")

    def header(self, text: str) -> Json:
        m = re.match(r"\A---\n(.*?)\n---\n", text, re.S)
        assert m, "no header"
        doc: Json = self.yaml.safe_load(m.group(1))
        return doc

    def test_every_skill(self) -> None:
        names = [p.parent.name for p in SKILLS]
        self.assertEqual(names, ["formal-verify", "proof-simplify", "tlaplus-model"])
        for page in SKILLS:
            with self.subTest(page.parent.name):
                doc = self.header(page.read_text(encoding="utf-8"))
                self.assertEqual(sorted(doc), ["description", "name"])
                self.assertEqual(doc["name"], page.parent.name)
                self.assertRegex(doc["name"], rf"^[a-z0-9-]{{1,{MAX_NAME}}}$")
                self.assertIsInstance(doc["description"], str)
                self.assertLessEqual(len(doc["description"]), MAX_DESCRIPTION)
                self.assertGreater(len(doc["description"]), 100)
                self.assertNotRegex(doc["description"], r"[<>]")

    def test_every_command(self) -> None:
        for page in COMMANDS:
            self.assertIn("description", self.header(page.read_text(encoding="utf-8")), page.name)

    def test_the_old_header_would_have_failed(self) -> None:
        with self.assertRaises(self.yaml.YAMLError):
            self.header('---\nname: x\ndescription: for a design ("can two win?"): it specs it\n---\n')


def pages() -> list[Path]:
    """Every text an agent reads."""
    return sorted([*(support.ROOT / "skills").rglob("*.md"), *COMMANDS])


class Texts(unittest.TestCase):
    def test_every_file_a_page_names_is_there(self) -> None:
        """A page names a file from its own folder, its skill's folder or the skills folder, or with a word
        that stands for one of them."""
        named = re.compile(r"[\w.<>/${}-]*\b(?:references|assets|scripts)/[\w./-]+\.(?:md|py|json|tla)\b"
                           r"|`[\w-]+\.md`")
        skills = support.ROOT / "skills"
        for page in pages():
            home = skills / page.relative_to(skills).parts[0] if page not in COMMANDS else support.ROOT
            for m in named.finditer(page.read_text(encoding="utf-8")):
                name = m.group().strip("`")
                for word, folder in (("${CLAUDE_SKILL_DIR}", home), ("<skill>", skills / "formal-verify"),
                                     ("${CLAUDE_PLUGIN_ROOT}", support.ROOT)):
                    name = name.replace(word, folder.as_posix())
                with self.subTest(f"{page.name}: {m.group()}"):
                    there = [p for p in (page.parent, home, skills, support.ROOT) if (p / name).is_file()]
                    self.assertTrue(there or name in THEIRS)

    def test_a_reference_file_uses_no_variable_that_is_only_filled_in_elsewhere(self) -> None:
        """Claude Code fills in ${CLAUDE_SKILL_DIR} in SKILL.md, and in no file that page points at."""
        for page in pages():
            if page.name != "SKILL.md" and page not in COMMANDS:
                self.assertNotIn("${CLAUDE_", page.read_text(encoding="utf-8"), page.name)


class Packaging(unittest.TestCase):
    def test_the_marketplace_offers_this_plugin(self) -> None:
        folder = support.ROOT / ".claude-plugin"
        shop: Json = json.loads((folder / "marketplace.json").read_text(encoding="utf-8"))
        plugin: Json = json.loads((folder / "plugin.json").read_text(encoding="utf-8"))
        self.assertEqual([(p["name"], p["source"]) for p in shop["plugins"]], [(plugin["name"], "./")])

    def test_the_sample_ci_job_pins_a_version_that_has_these_scripts(self) -> None:
        text = (support.FV_SCRIPTS.parent / "references" / "ci-and-drift.md").read_text(encoding="utf-8")
        self.assertRegex(text, r"ref: v\d+\.\d+\.\d+, path: \.auspex")
        for folder, script in re.findall(r"\$(TLA|FV)/(\w+\.py)", text):
            place = support.FV_SCRIPTS if folder == "FV" else support.ROOT / "skills/tlaplus-model/scripts"
            self.assertTrue((place / script).is_file(), script)


if __name__ == "__main__":
    unittest.main()
