"""formal-verify scripts: correspondence_check.py and doctor.py."""
from __future__ import annotations

import io
import json
import re
import subprocess
import unittest
from pathlib import Path
from unittest import mock
from xml.etree import ElementTree

import support
from support import Json, TempDirCase, run, write

import correspondence_check as cc
import graph_svg
from code_functions import find_function

CHECK = support.FV_SCRIPTS / "correspondence_check.py"
GRAPH_SVG = support.FV_SCRIPTS / "graph_svg.py"
DOCTOR = support.FV_SCRIPTS / "doctor.py"


# File name: source, the function asked for, and its lines.
FUNCTIONS = {
    "a.go": ("""func Free() {
}

func (s *Server) Request(w string) (int, error) {
	if w == "}" {
		return 0, nil
	}
	return 1, nil
}

func (b *Bucket) Request() {}
""", "Server.Request", (4, 9)),
    "a.ts": ("""export class Server {
  private n = 0;
  async request(w: string): Promise<number> {
    if (w) { return 1; }
    return this.request(w);
  }
}
export const free = (x: number) => {
  return x;
};
""", "Server.request", (3, 6)),
    "b.ts": ("export const free = (x: number) => {\n  return x;\n};\nfree(1);\n", "free", (1, 3)),
    "a.rs": ("""pub struct Server {
    n: i64,
}

impl Server {
    pub fn request(&mut self) -> i64 {
        self.n
    }
}

pub fn request() {}
""", "Server.request", (6, 8)),
    "A.java": ("""class Server {
  int request(String w) {
    return other.request(w);
  }
}
""", "Server.request", (2, 4)),
    "a.py": ("""class Server:
    @locked
    def request(self):
        def inner(): pass
        return 1

def request(): pass
""", "Server.request", (2, 5)),
    "a.rb": ("class Server\n  def request(w)\n    1\n  end\nend\n", "Server.request", (2, 4)),
    "broken.py": ("def request(:\n", "request", None),
}


class Correspondence(TempDirCase):
    def setUp(self) -> None:
        super().setUp()
        self.root = self.tmp / "repo root"
        write(self.root / "code" / "my app.py", "".join(f"line {i}\n" for i in range(1, 31)))
        write(self.root / "code" / "lease.py", "".join(f"line {i}\n" for i in range(1, 31)))
        self.formal = self.root / "formal"

    def check(self, *extra: str | Path) -> subprocess.CompletedProcess[str]:
        r = run(CHECK, self.formal, "--root", self.root, *extra)
        self.assertNoTraceback(r)
        return r

    def test_not_a_directory(self) -> None:
        r = run(CHECK, self.tmp / "nope")
        self.assertExit(r, 2)
        self.assertIn("not a directory", r.stderr)

    def test_all_resolve(self) -> None:
        write(self.formal / "Lease.tla", "\\* src: code/lease.py:10-20\nGrant == TRUE\n"
                                         "\\* src: code/lease.py\nExpire == TRUE\n")
        write(self.formal / "CORRESPONDENCE.md",
              "| Grant | `code/lease.py:10-12` |\n| spec | `Lease.tla:3` |\n")
        r = self.check()
        self.assertExit(r, 0)
        self.assertIn("0 broken", r.stdout)

    def test_missing_file_and_past_end(self) -> None:
        write(self.formal / "Lease.tla", "\\* src: code/gone.py:1-2\n\\* src: code/lease.py:25-40\n")
        r = self.check("--json")
        self.assertExit(r, 1)
        doc = json.loads(r.stdout)
        problems = sorted(b["problem"] for b in doc["broken"])
        self.assertEqual(problems, ["file missing", "line 40 past end of file (30 lines)"])

    def test_bad_line_range(self) -> None:
        write(self.formal / "Lease.tla", "\\* src: code/lease.py:20-10\n\\* src: code/lease.py:0\n")
        r = self.check("--json")
        self.assertExit(r, 1)
        self.assertEqual(len(json.loads(r.stdout)["broken"]), 2)

    def test_windows_style_paths(self) -> None:
        write(self.formal / "Lease.tla", "\\* src: code\\lease.py:10-20\n")
        write(self.formal / "CORRESPONDENCE.md", "| Grant | `code\\gone.py:1` |\n")
        r = self.check("--json")
        self.assertExit(r, 1)
        doc = json.loads(r.stdout)
        self.assertEqual(doc["pointers"], 2)
        self.assertEqual([b["target"] for b in doc["broken"]], ["code/gone.py"])

    def test_cells_only_in_correspondence_files(self) -> None:
        write(self.formal / "notes.md", "see `code/gone.py:1`\n")
        r = self.check()
        # notes.md isn't a correspondence file, so nothing was found, and nothing checked is a failure.
        self.assertExit(r, 1)
        self.assertIn("0 pointers", r.stdout)
        self.assertIn("no pointers to code found", r.stdout)

    def test_rows_left_blank_at_handoff_are_flagged(self) -> None:
        write(self.formal / "Lease.tla", "\\* src: code/lease.py:1\n")
        write(self.formal / "CORRESPONDENCE.md",
              "| Grant | `code/lease.py:` |\n| Write | `code/lease.py:3-4` |\n")
        r = self.check("--json")
        self.assertExit(r, 1)
        doc = json.loads(r.stdout)
        self.assertEqual(doc["broken"], [])
        self.assertEqual([u["target"] for u in doc["unfilled"]], ["code/lease.py"])

    def test_since_outside_git_warns_but_still_checks(self) -> None:
        write(self.formal / "Lease.tla", "\\* src: code/lease.py:1\n")
        r = self.check("--since", "HEAD~1")
        self.assertExit(r, 0)
        self.assertIn("git diff failed", r.stderr)
        self.assertIn("can't tell which mapped files changed since HEAD~1", r.stdout)

    def test_functions_are_found_by_name(self) -> None:
        for name, (text, dotted, want) in FUNCTIONS.items():
            with self.subTest(name):
                self.assertEqual(find_function(write(self.tmp / name, text), dotted), [want] if want else [])

    def test_pointer_by_function_name(self) -> None:
        write(self.root / "code" / "s.py", FUNCTIONS["a.py"][0])
        write(self.formal / "CORRESPONDENCE.md",
              "| Grant | `code/s.py#Server.request` |\n| R | `code/s.py#request` |\n"
                                                 "| Gone | `code/s.py#Server.refuse` |\n")
        r = self.check("--json")
        self.assertExit(r, 1)
        self.assertEqual([b["problem"][:27] for b in json.loads(r.stdout)["broken"]],
                         ["request is defined 2 times ", "Server.refuse is defined 0 "])

    def test_rewritten_code_is_seen(self) -> None:
        src = write(self.root / "code" / "s.py", FUNCTIONS["a.py"][0])
        write(self.formal / "CORRESPONDENCE.md", "| Grant | `code/s.py#Server.request` |\n")
        kept = self.tmp / "code.json"
        self.assertExit(self.check("--record", kept), 0)
        write(src, "import os\n\n" + FUNCTIONS["a.py"][0])  # moved, not changed
        self.assertExit(self.check("--compare", kept), 0)
        write(src, FUNCTIONS["a.py"][0].replace("return 1", "return 2"))
        r = self.check("--compare", kept)
        self.assertExit(r, 1)
        self.assertIn("REWRITTEN code/s.py#Server.request", r.stdout)

    def handoff(self, *rows: str) -> subprocess.CompletedProcess[str]:
        write(self.formal / "Tiny.tla", support.TINY_SPEC)
        head = "| Model element | Code | Kind |\n|---|---|---|\n"
        write(self.formal / "CORRESPONDENCE.md", head + "\n".join(rows) + "\n")
        return self.check("--handoff")

    def test_handoff_passes_before_the_code_exists(self) -> None:
        self.assertExit(self.handoff("| `Inc` | `app/new.py#C.inc` | action |",
                                     "| `Reset` | `app/new.py:` | action |",
                                     "| `x` | `C.x` | variable |"), 0)

    def test_handoff_needs_every_action_and_variable(self) -> None:
        r = self.handoff("| `Inc` | someone will do it | action |", "| `Reset` | | action |")
        self.assertExit(r, 1)
        for needle in ("no row for the variable x", "Inc needs the function", "Reset has no code cell"):
            self.assertIn(needle, r.stdout)

    def test_code_that_is_built_in_steps(self) -> None:
        kept = self.tmp / "code.json"
        rows = ("| `Get` | `src/cache.py#Cache.get` | action |",
                "| `Put` | `src/cache.py#Cache.put` | action |", "| `Drop` | `src\\drop.py:` | action |",
                "| `Old` | `src/old.py:1-2` | action |")
        write(self.formal / "CORRESPONDENCE.md", "\n".join(rows) + "\n")
        write(self.root / "src" / "cache.py", "class Cache:\n    def get(self): pass\n")
        self.assertExit(self.check(), 1)
        r = self.check("--partial", "--record", kept, "--json")
        self.assertExit(r, 0)
        doc = json.loads(r.stdout)
        self.assertEqual(doc["not_built"], ["src/cache.py#Cache.put", "src/drop.py", "src/old.py:1-2"])
        self.assertEqual(doc["actions_not_built"], ["Put", "Drop", "Old"])
        self.assertIn("NOT BUILT YET src/drop.py", self.check("--partial").stdout)

        write(self.root / "src" / "cache.py", "class Cache:\n    def put(self): pass\n")  # get was there
        r = self.check("--partial", "--compare", kept)
        self.assertExit(r, 1)
        self.assertIn("Cache.get (it was there when", r.stdout)

    def test_code_that_never_logs_its_action(self) -> None:
        write(self.root / "code" / "s.py", FUNCTIONS["a.py"][0])
        write(self.formal / "trace.json", '{"spec": "Tiny.tla"}')
        write(self.formal / "CORRESPONDENCE.md", "| `Inc` | `code/s.py#Server.request` | action |\n")
        r = self.check()
        self.assertExit(r, 1)
        self.assertIn("never logs the action Inc", r.stdout)

    def test_lease_example(self) -> None:
        lease = support.ROOT / "examples" / "lease"
        r = run(CHECK, lease / "formal", "--root", lease)
        self.assertExit(r, 0)

    def problems(self) -> list[str]:
        report = cc.check(self.formal, self.root)
        self.assertEqual(report.ok, not report.broken and not report.unfilled and bool(report.targets))
        return [why for _, why in report.broken]

    def test_line_ranges_at_the_edges(self) -> None:
        for lines, want in (("1-30", []), ("30", []), ("30-30", []), ("", []),
                            ("0-3", ["bad line range (lines count from 1, start before end)"]),
                            ("5-4", ["bad line range (lines count from 1, start before end)"]),
                            ("31", ["line 31 past end of file (30 lines)"])):
            with self.subTest(lines):
                write(self.formal / "Lease.tla", f"\\* src: code/lease.py{':' if lines else ''}{lines}\n")
                self.assertEqual(self.problems(), want)

    def test_two_ranges_with_the_same_first_line_are_both_checked(self) -> None:
        write(self.formal / "CORRESPONDENCE.md", "| A | `code/lease.py:3-4` `code/lease.py:3-99` |\n")
        self.assertEqual(self.problems(), ["line 99 past end of file (30 lines)"])
        self.assertIn("CORRESPONDENCE.md:1 -> code/lease.py:3-99 (line 99 past", self.check().stdout)

    def test_a_src_comment_that_cannot_be_read_is_not_skipped(self) -> None:
        write(self.formal / "Lease.tla",
              "\\* src: code/my app.py:1-2\nGrant == TRUE\n\\* src: code/lease.py:1\n")
        self.assertEqual(len(self.problems()), 1)
        write(self.formal / "Lease.tla", "\\* see src: notes\n\\* src: code/lease.py:1\n")
        self.assertEqual(self.problems(), [])
        write(self.formal / "notes.md", "// src: whatever this is\n| A | `code/lease.py:` |\n")  # prose
        write(self.formal / "notes.txt", "src: code/gone.py:1\n")  # not a model file
        self.assertEqual(self.problems(), [])
        self.assertEqual(cc.check(self.formal, self.root).unfilled, [])

    def test_pointers_to_model_files_are_not_code(self) -> None:
        write(self.formal / "CORRESPONDENCE.md", "| A | `Lease.tla:3` | `MC.cfg:1` | `Lease.qnt:2` |\n")
        report = cc.check(self.formal, self.root)
        self.assertEqual((len(report.pointers), report.targets, report.ok), (3, set(), False))

    def test_since_lists_mapped_files_that_changed(self) -> None:
        git = ["git", "-C", str(self.root), "-c", "user.name=t", "-c", "user.email=t@example.invalid"]
        write(self.formal / "Lease.tla", "\\* src: code/lease.py:1\n")
        for step in (["init", "-q"], ["add", "."], ["commit", "-qm", "one"]):
            subprocess.run([*git, *step], check=True)
        write(self.root / "code" / "lease.py", "changed\n")
        write(self.root / "code" / "my app.py", "changed, but not mapped\n")
        subprocess.run([*git, "commit", "-qam", "two"], check=True)
        r = self.check("--since", "HEAD~1")
        self.assertExit(r, 0)
        self.assertIn("1 mapped files changed since HEAD~1\n  CHANGED code/lease.py", r.stdout)
        self.assertEqual(json.loads(self.check("--since", "HEAD~1", "--json").stdout)["changed_since"],
                         ["code/lease.py"])
        self.assertEqual(cc.changed_since("HEAD~1", self.root, set()), [])

    def test_since_without_git(self) -> None:
        with mock.patch("shutil.which", return_value=None), \
                mock.patch("sys.stderr", new_callable=io.StringIO):
            self.assertIsNone(cc.changed_since("HEAD", self.root, {"code/lease.py"}))


GRAPH: Json = {
    "title": "A -> B <3", "nodes": [{"id": 1, "label": "one"}, {"id": 2, "note": "Running"}, {"id": 3}],
    "edges": [{"from": 1, "to": 2, "label": "dep"}, {"from": 2, "to": 3}, {"from": 3, "to": 1},
              {"from": 1, "to": 3}, {"from": 3, "to": 3}],
    "highlight": {"nodes": [2], "edges": [[1, 2]]}, "steps": {"2": 4}}


class Graph(TempDirCase):
    def draw(self, doc: object) -> str:
        return graph_svg.render(graph_svg.read_graph(doc))

    def test_both_directions(self) -> None:
        for direction in ("LR", "TB"):
            with self.subTest(direction):
                root = ElementTree.fromstring(self.draw({**GRAPH, "direction": direction}))
                self.assertEqual(len(root.findall("svg/rect")), 3)
                self.assertEqual(len(root.findall("svg/path")), 5)
                self.assertEqual(root.findtext("figcaption"), "A -> B <3")

    def test_layers_follow_the_longest_path_and_break_cycles(self) -> None:
        layer, back = graph_svg.layers_of(["1", "2", "3"], [("1", "2"), ("2", "3"), ("3", "1"), ("1", "3")])
        self.assertEqual((layer, back), ({"1": 0, "2": 1, "3": 2}, {("3", "1")}))

    def test_the_counterexample_is_marked(self) -> None:
        out = self.draw(GRAPH)
        self.assertEqual(out.count("url(#fv-arrow-bad)"), 1)
        self.assertIn('stroke-width="2.2"', out)
        self.assertIn('font-weight="700" fill="#fff">4</text>', out)

    def test_nodes_are_placed_near_what_leads_to_them(self) -> None:
        edges = [("a", "x"), ("b", "y")]
        layer, _ = graph_svg.layers_of(["a", "b", "y", "x"], edges)
        _, place = graph_svg.order_layers(layer, edges)
        self.assertEqual((place["x"], place["y"]), (0, 1))

    def test_bad_input_is_explained(self) -> None:
        for doc, needle in (([], "must be a JSON object"), ({}, '"nodes" must be a list'),
                            ({"nodes": []}, "no nodes"), ({"nodes": [{}]}, 'each node needs "id"'),
                            ({"nodes": [{"id": 1}], "edges": [{"from": 1}]}, 'each edge needs "to"'),
                            ({"nodes": [{"id": 1}], "edges": [{"from": 1, "to": 9}]}, "an edge names 9"),
                            ({"nodes": [{"id": 1}], "steps": []}, '"steps" must be'),
                            ({"nodes": [{"id": 1}], "highlight": {"nodes": 1}}, "must be a list"),
                            ({"nodes": [{"id": 1}], "highlight": {"edges": [[1]]}}, "[from, to] pair")):
            with self.subTest(needle), self.assertRaises(graph_svg.GraphError) as e:
                self.draw(doc)
            self.assertIn(needle, str(e.exception))

    def test_command_line(self) -> None:
        doc = write(self.tmp / "g.json", json.dumps({"nodes": [{"id": "a", "label": "a \u2192 b"}]},
                                                    ensure_ascii=False))
        r = run(GRAPH_SVG, doc, env_vars=support.env(PYTHONIOENCODING="cp1252"))
        self.assertExit(r, 0)
        self.assertIn("a &#8594; b", r.stdout)
        self.assertExit(run(GRAPH_SVG, "-", stdin='{"nodes": [{"id": "a"}]}'), 0)
        for args in ([], [self.tmp / "gone.json"], [write(self.tmp / "bad.json", "{")]):
            r = run(GRAPH_SVG, *args)
            self.assertExit(r, 2)
            self.assertNoTraceback(r)


class Doctor(TempDirCase):
    def test_empty_tools_dir(self) -> None:
        tools = self.tmp / "tools dir"
        tools.mkdir()
        r = run(DOCTOR, tools, env_vars=support.env(PATH=str(tools)))
        self.assertExit(r, 1)
        self.assertIn("Missing and required: java, tla2tools.jar, CommunityModules", r.stdout)
        self.assertNoTraceback(r)
        self.assertIn(f"Tools dir: {tools}", r.stdout)
        for name in ("java", "tla2tools.jar", "CommunityModules", "git"):
            self.assertRegex(r.stdout, rf"miss\s+{name}")
        self.assertRegex(r.stdout, r"ok\s+python")

    def test_jars_found(self) -> None:
        tools = self.tmp / "tools"
        write(tools / "tla2tools.jar", "")
        write(tools / "CommunityModules-deps.jar", "")
        r = run(DOCTOR, tools)
        self.assertRegex(r.stdout, r"ok\s+tla2tools.jar")
        self.assertRegex(r.stdout, r"ok\s+CommunityModules")
        self.assertEqual(r.stdout.count("not the pinned build"), 2)

    def test_a_jar_a_variable_names(self) -> None:
        tla, community = write(self.tmp / "a.jar", ""), write(self.tmp / "b.jar", "")
        r = run(DOCTOR, self.tmp / "tools", env_vars=support.env(
            TLA2TOOLS_JAR=str(tla), COMMUNITY_MODULES_JAR=str(community)))
        self.assertRegex(r.stdout, r"ok\s+tla2tools.jar .*a.jar")
        self.assertRegex(r.stdout, r"ok\s+CommunityModules .*b.jar")
        r = run(DOCTOR, self.tmp / "tools", env_vars=support.env(TLA2TOOLS_JAR=str(tla)))
        self.assertRegex(r.stdout, r"miss\s+CommunityModules .*COMMUNITY_MODULES_JAR")

    def test_tla2tools_env_is_honoured_like_tlc_py(self) -> None:
        jar = write(self.tmp / "elsewhere" / "tla2tools.jar", "")
        r = run(DOCTOR, self.tmp / "empty", env_vars=support.env(TLA2TOOLS=str(jar)))
        self.assertRegex(r.stdout, rf"ok\s+tla2tools.jar\s+{re.escape(str(jar))}")

    def test_default_tools_dir_from_env(self) -> None:
        r = run(DOCTOR, env_vars=support.env(AUSPEX_TOOLS=str(self.tmp)))
        self.assertIn(f"Tools dir: {self.tmp}", r.stdout)


if __name__ == "__main__":
    unittest.main()
