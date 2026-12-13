#!/usr/bin/env python3
"""TLC check-suite runner for tlaplus-model (merged from tla-skill).

Runs a suite of TLC checks in which some checks MUST fail (reachability
witnesses, planted bugs) and audits the suite so a clean TLC run can't be
mistaken for evidence when it isn't.

Usage:
  python tlc_check.py suite checks.json [--jar PATH] [--workers N] [--json OUT]
  python tlc_check.py run Spec.tla [--cfg Spec.cfg] [--expect pass] [--jar PATH]

Standard library only. Exit status 0 means every expectation held and the audit
passed. 1 means it didn't. 2 means a usage or setup error.
"""
from __future__ import annotations

import argparse
import datetime as _dt
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

SKILL_DIR = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(Path(__file__).resolve().parent))
from tlc import find_java, tools_dir  # noqa: E402  (shared with tlc.py and setup_tla.py)

TOOLS = tools_dir()
JAVA = find_java(TOOLS) or "java"
DOWNLOAD_HINT = (
    "Run scripts/setup_tla.py (ask the user before downloading), or pass --jar or set TLA2TOOLS_JAR."
)

# Exit codes from tlc2/output/EC.java (ExitStatus)
EXIT_CLASS = {
    0: "pass",
    10: "assumption",
    11: "deadlock",
    12: "safety",
    13: "liveness",
    14: "assert",
    75: "eval_error",
    76: "eval_error",
    77: "eval_error",
    150: "parse_error",
    151: "config_error",
}
VIOLATIONS = {"assumption", "deadlock", "safety", "liveness", "assert"}
# "action" is for a mutant aimed at an action property ([][A]_v). TLC reports those with the
# same exit code as a temporal property (13), so it is judged like "liveness".
EXPECT_VALUES = VIOLATIONS | {"pass", "violation", "action"}
KINDS = {"main", "witness", "mutant"}

CFG_KEYWORDS = {
    "SPECIFICATION", "INIT", "NEXT", "INVARIANT", "INVARIANTS", "PROPERTY",
    "PROPERTIES", "CONSTANT", "CONSTANTS", "CONSTRAINT", "CONSTRAINTS",
    "ACTION_CONSTRAINT", "ACTION_CONSTRAINTS", "SYMMETRY", "VIEW", "ALIAS",
    "CHECK_DEADLOCK", "POSTCONDITION",
}


# --------------------------------------------------------------------------- utils
def die(msg: str) -> None:
    print(msg, file=sys.stderr)
    sys.exit(2)


def find_jar(explicit: str | None, spec_dir: Path) -> Path:
    candidates = []
    if explicit:
        candidates.append(Path(explicit))
    for var in ("TLA2TOOLS_JAR", "TLA2TOOLS"):
        if os.environ.get(var):
            candidates.append(Path(os.environ[var]))
    candidates += [
        spec_dir / "tla2tools.jar",
        TOOLS / "tla2tools.jar",          # where setup_tla.py installs it
        SKILL_DIR / "tla2tools.jar",
        Path.home() / ".tlaplus" / "tla2tools.jar",
    ]
    for c in candidates:
        if c.is_file():
            return c.resolve()
    die(f"error: tla2tools.jar not found (looked in: {', '.join(map(str, candidates))}).\n{DOWNLOAD_HINT}")


def classpath(jar: Path) -> str:
    """tla2tools.jar plus CommunityModules-deps.jar when it sits beside it or in the tools dir."""
    parts = [str(jar)]
    for deps in (jar.parent / "CommunityModules-deps.jar", TOOLS / "CommunityModules-deps.jar"):
        if deps.is_file():
            parts.append(str(deps))
            break
    return os.pathsep.join(parts)


def has_pluscal(text: str) -> bool:
    return re.search(r"--(fair\s+)?algorithm\b", text) is not None


def strip_cfg_comments(text: str) -> str:
    text = re.sub(r"\(\*.*?\*\)", " ", text, flags=re.S)
    return re.sub(r"\\\*[^\n]*", " ", text)


def parse_cfg(text: str) -> dict[str, list[str]]:
    """Map each cfg keyword (normalized to singular) to the words after it."""
    norm = {"INVARIANTS": "INVARIANT", "PROPERTIES": "PROPERTY", "CONSTANTS": "CONSTANT",
            "CONSTRAINTS": "CONSTRAINT", "ACTION_CONSTRAINTS": "ACTION_CONSTRAINT"}
    sections: dict[str, list[str]] = {}
    current = None
    for word in re.findall(r"[A-Za-z_][A-Za-z0-9_!]*|<-|=|\S", strip_cfg_comments(text)):
        if word in CFG_KEYWORDS:
            current = norm.get(word, word)
            sections.setdefault(current, [])
        elif current:
            sections[current].append(word)
    return sections


def split_top_level(s: str) -> list[str]:
    """Split on commas that aren't inside brackets, so {<<1, 2>>, <<3, 4>>} has two items."""
    parts, depth, cur, i = [], 0, "", 0
    while i < len(s):
        two = s[i:i + 2]
        if two in ("<<", ">>"):  # tuple brackets; a lone > is part of |-> in a record
            depth += 1 if two == "<<" else -1
            cur += two
            i += 2
            continue
        c = s[i]
        if c in "{[(":
            depth += 1
        elif c in "}])":
            depth -= 1
        if c == "," and depth == 0:
            parts.append(cur)
            cur = ""
        else:
            cur += c
        i += 1
    parts.append(cur)
    return parts


def cfg_constants(text: str) -> frozenset[str]:
    """The CONSTANT assignments of a cfg as normalized "Name=value" strings.

    Two checks run at the same bounds when these sets are equal. Set values are
    compared without regard to element order, so {p1, p2} equals {p2, p1}.
    """
    words = parse_cfg(text).get("CONSTANT", [])
    out, i = [], 0
    while i < len(words):
        if i + 1 < len(words) and words[i + 1] in ("=", "<-"):
            name, op, j = words[i], words[i + 1], i + 2
            value = []
            while j < len(words) and not (j + 1 < len(words) and words[j + 1] in ("=", "<-")
                                          and re.fullmatch(r"[A-Za-z_]\w*", words[j])
                                          and (not value or value[-1] not in ("{", ","))):
                value.append(words[j])
                j += 1
            v = "".join(value)
            if v.startswith("{") and v.endswith("}"):
                items = [x for x in split_top_level(v[1:-1]) if x]
                v = "{" + ",".join(sorted(items)) + "}"
            out.append(f"{name}{op}{v}")
            i = j
        else:
            i += 1
    return frozenset(out)


CITE_TAG = re.compile(r"@cite\s+([^\s*)][^\n*)]*)")
ID_FORM = re.compile(r"^[A-Za-z]+-\d+$")


def find_cites(spec_text: str, name: str) -> list[str] | None:
    """The @cite entries attached to operator `name`, or None if it isn't defined.

    A cite counts when it sits in the comment lines directly above the definition, on
    the definition line, or in its body (up to the next blank line).
    """
    lines = spec_text.splitlines()
    pat = re.compile(rf"^\s*{re.escape(name)}\s*(\(.*\))?\s*==")
    for i, line in enumerate(lines):
        if not pat.match(line):
            continue
        start = i
        while start > 0 and re.match(r"^\s*(\\\*|\(\*|\*)", lines[start - 1]):
            start -= 1
        end = i
        while end + 1 < len(lines) and lines[end + 1].strip():
            end += 1
        cites = []
        for chunk in lines[start:end + 1]:
            for m in CITE_TAG.finditer(chunk):
                cites += [c.strip() for c in re.split(r"[,\s]+", m.group(1)) if c.strip()]
        return cites
    return None


def requirement_ids(folder: Path) -> set[str]:
    """IDs that have a requirement page: the file stem of every Markdown file, upper-cased."""
    return {p.stem.upper() for p in folder.rglob("*.md")}


def cfg_names(sections: dict[str, list[str]], key: str) -> list[str]:
    return [w for w in sections.get(key, []) if re.fullmatch(r"[A-Za-z_][A-Za-z0-9_]*", w)]


def run_cmd(cmd: list[str], cwd: Path, timeout: int) -> tuple[int, str]:
    try:
        p = subprocess.run(cmd, cwd=cwd, stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
                           timeout=timeout)
        return p.returncode, p.stdout.decode("utf-8", errors="replace")
    except subprocess.TimeoutExpired as e:
        out = (e.stdout or b"").decode("utf-8", errors="replace")
        return -1, out + f"\n[tlc_check] TIMEOUT after {timeout}s\n"
    except FileNotFoundError:
        die("error: Java not found. Install a JDK 11+ or run scripts/setup_tla.py --with-jre.")


def translate(jar: Path, spec: Path, java_opts: list[str]) -> tuple[bool, str]:
    code, out = run_cmd([JAVA, *java_opts, "-cp", classpath(jar), "pcal.trans", "-nocfg", spec.name],
                        spec.parent, 300)
    # pcal.trans exits non-zero on failure. Don't search the output for "error": a spec
    # called ErrorFlow.tla prints "New file ErrorFlow.tla written." when it succeeds.
    ok = code == 0 and "Unrecoverable error" not in out
    return ok, out


def classify(code: int, out: str) -> str:
    if code == -1:
        return "timeout"
    if code in EXIT_CLASS:
        return EXIT_CLASS[code]
    # Fallback on message text (older jars / unexpected codes)
    if "Model checking completed. No error has been found." in out:
        return "pass"
    if "Deadlock reached." in out:
        return "deadlock"
    if re.search(r"Invariant \S+ is violated", out):
        return "safety"
    if re.search(r"Temporal propert(y|ies) .* violated", out):
        return "liveness"
    if re.search(r"Assumption .* is false", out):
        return "assumption"
    if "Parse Error" in out or "parse error" in out.lower():
        return "parse_error"
    return "error"


def distinct_states(out: str) -> int | None:
    m = re.findall(r"([\d,]+) distinct states found", out)
    return int(m[-1].replace(",", "")) if m else None


def violated_names(out: str) -> list[str]:
    names = re.findall(r"Invariant (\S+) is violated", out)
    names += re.findall(r"Temporal property (\S+) was violated", out)
    for grp in re.findall(r"Temporal properties (.+?) were violated", out):
        names += [n.strip() for n in re.split(r",|\band\b", grp) if n.strip()]
    names += re.findall(r"Action property (\S+)", out)
    return names


def expectation_met(expect: str, result: str) -> bool:
    if expect == "violation":
        return result in VIOLATIONS
    if expect == "action":
        return result == "liveness"
    return expect == result


# --------------------------------------------------------------------------- core
def str_list(value, what: str) -> list[str]:
    """A list of strings from the manifest. One string alone counts as a list of one."""
    if isinstance(value, str):
        return [value]
    if not isinstance(value, list) or not all(isinstance(x, str) for x in value):
        die(f"error: {what} must be a list of strings")
    return value


class Check:
    def __init__(self, d: dict, idx: int):
        if not isinstance(d, dict):
            die(f"error: check {idx} must be a JSON object, not {type(d).__name__}")
        self.raw = d
        self.idx = idx
        self.name = d.get("name") or f"check-{idx}"
        self.kind = d.get("kind", "main")
        if self.kind not in KINDS | {"single"}:
            die(f"error: check '{self.name}': kind must be one of {sorted(KINDS)}, not {self.kind!r}")
        self.expect = d.get("expect", "pass")
        if self.expect not in EXPECT_VALUES:
            die(f"error: check '{self.name}': expect must be one of {sorted(EXPECT_VALUES)}")
        self.cfg = d.get("cfg")
        self.cfg_text = d.get("cfg_text")
        self.cfg_append = str_list(d.get("cfg_append", []), f"check '{self.name}': cfg_append")
        self.mutate = d.get("mutate", [])
        if not isinstance(self.mutate, list) or not all(
                isinstance(m, dict) and isinstance(m.get("old"), str) and isinstance(m.get("new"), str)
                for m in self.mutate):
            die(f"error: check '{self.name}': mutate must be a list of "
                '{"old": "...", "new": "..."} objects (with an optional "file")')
        self.targets = d.get("targets")
        self.expect_property = d.get("expect_property")
        self.min_states = d.get("min_distinct_states")
        try:
            self.timeout = int(d.get("timeout", 900))
        except (TypeError, ValueError):
            die(f"error: check '{self.name}': timeout must be a whole number of seconds")
        self.deadlock_reason = d.get("deadlock_off_reason")
        self.extra_args = str_list(d.get("tlc_args", []), f"check '{self.name}': tlc_args")
        self.retranslate = False  # set by mutate.py to translate PlusCal for an unmutated run
        if self.cfg is None and self.cfg_text is None:
            die(f"error: check '{self.name}' needs 'cfg' or 'cfg_text'")
        if "-deadlock" in self.extra_args:
            die(f"error: check '{self.name}' passes -deadlock. Use CHECK_DEADLOCK FALSE "
                     "in its cfg plus 'deadlock_off_reason' instead, so the choice is recorded.")


def effective_cfg(check: Check, spec_dir: Path) -> str:
    if check.cfg_text is not None:
        text = check.cfg_text
    else:
        text = (spec_dir / check.cfg).read_text(encoding="utf-8")
    if check.cfg_append:
        text = text.rstrip("\n") + "\n" + "\n".join(check.cfg_append) + "\n"
    return text


def run_check(check: Check, spec: Path, jar: Path, workers: str, java_opts: list[str],
              log_dir: Path) -> dict:
    spec_dir = spec.parent
    cfg_text = effective_cfg(check, spec_dir)
    tmp_kwargs = {"ignore_cleanup_errors": True} if sys.version_info >= (3, 10) else {}
    with tempfile.TemporaryDirectory(prefix="tlc_check_", **tmp_kwargs) as tmp:
        work = Path(tmp)
        for f in spec_dir.iterdir():
            if f.is_file() and f.suffix in (".tla", ".cfg"):
                shutil.copy2(f, work / f.name)
        log = []
        # mutations
        for m in check.mutate:
            target = work / m.get("file", spec.name)
            text = target.read_text(encoding="utf-8")
            n = text.count(m["old"])
            if n != 1:
                return {"name": check.name, "kind": check.kind, "expect": check.expect,
                        "result": "setup_error", "ok": False,
                        "note": f"mutation text occurs {n} times in {target.name} (must be exactly 1): {m['old']!r}"}
            target.write_text(text.replace(m["old"], m["new"]), encoding="utf-8")
        mutated_spec = work / spec.name
        if (check.mutate or check.retranslate) and has_pluscal(mutated_spec.read_text(encoding="utf-8")):
            ok, out = translate(jar, mutated_spec, java_opts)
            log.append(out)
            if not ok:
                return {"name": check.name, "kind": check.kind, "expect": check.expect,
                        "result": "translate_error", "ok": False,
                        "note": "PlusCal translation of the mutant failed", "log": out}
        cfg_path = work / "_check.cfg"
        cfg_path.write_text(cfg_text, encoding="utf-8")
        cmd = [JAVA, "-XX:+UseParallelGC", *java_opts, "-cp", classpath(jar), "tlc2.TLC",
               "-config", cfg_path.name, "-workers", workers, "-metadir", str(work / "_states"),
               *check.extra_args, spec.stem]
        code, out = run_cmd(cmd, work, check.timeout)
        log.append(out)
    full_log = "\n".join(log)
    safe = re.sub(r"[^A-Za-z0-9_.-]+", "_", check.name)[:80]
    # The number keeps two names that differ only in punctuation from sharing a log.
    log_path = log_dir / f"{getattr(check, 'idx', 0):02d}-{safe}.log"
    log_path.write_text(full_log, encoding="utf-8")

    result = classify(code, out)
    states = distinct_states(out)
    names = violated_names(out)
    ok = expectation_met(check.expect, result)
    notes = []
    # Some older TLC versions don't name a violated temporal property; only judge a
    # liveness failure by name when TLC gave one.
    if ok and check.expect_property and check.expect_property not in names \
            and (result == "safety" or (result == "liveness" and names)):
        ok = False
        notes.append(f"violated {names or 'unknown'}, expected {check.expect_property}")
    # A mutant's `targets` claims which property catches it. When TLC named what broke and
    # no target is among the names, the claim is wrong, so the mutant doesn't count for it.
    tl = target_list(check.targets)
    if ok and check.kind == "mutant" and tl and not check.expect_property and names \
            and result in ("safety", "liveness") and not set(tl) & set(names):
        ok = False
        notes.append(f"violated {names}, but targets says {tl}: fix targets or the mutant")
    if ok and check.min_states is not None and (states is None or states < check.min_states):
        ok = False
        notes.append(f"only {states} distinct states (< {check.min_states}): model too small to mean much")
    if not ok and result in ("eval_error", "parse_error", "config_error", "error", "timeout"):
        notes.append("TLC did not finish a real check: an error is never the expected failure")
    if not ok and check.kind == "witness" and result == "pass":
        notes.append("WITNESS NOT REACHED: the model never exercises this case")
    if not ok and check.kind == "mutant" and result == "pass":
        notes.append("MUTANT SURVIVED: the properties don't catch this planted bug")
    return {"name": check.name, "kind": check.kind, "expect": check.expect, "result": result,
            "exit_code": code, "ok": ok, "distinct_states": states, "violated": names,
            "targets": check.targets, "cfg_text": cfg_text, "log_file": str(log_path),
            "note": "; ".join(notes)}


def target_list(targets) -> list[str]:
    """`targets` names one property, or a list of them (mutate.py writes a list for fairness
    mutants; for the rest, copy the property that `mutate.py run` shows catching it)."""
    if isinstance(targets, str):
        return [targets]
    return [t for t in targets if isinstance(t, str)] if isinstance(targets, list) else []


def audit(manifest: dict, checks: list[Check], results: list[dict]) -> list[str]:
    """Suite-level rules. Each returns a problem unless waived."""
    waivers = manifest.get("waivers", {})
    problems = []

    def need(key: str, cond: bool, msg: str):
        if not cond:
            if key in waivers:
                return
            problems.append(f"{msg} (waive with \"waivers\": {{\"{key}\": \"<reason>\"}})")

    by_name = {r["name"]: r for r in results}
    passing_main = [r for r in results if r["ok"] and r["expect"] == "pass"]

    need("witness", any(c.kind == "witness" for c in checks),
         "no reachability witness: nothing shows the model reaches its hard cases")
    need("mutant", any(c.kind == "mutant" for c in checks),
         "no planted-bug mutant: nothing shows the properties can catch a bug")
    need("liveness", any(cfg_names(parse_cfg(r["cfg_text"]), "PROPERTY") for r in passing_main),
         "no passing check includes a PROPERTY: liveness/termination is unchecked")
    failed_main = [c.name for c in checks if c.kind == "main" and c.expect == "pass" and not by_name[c.name]["ok"]]
    if failed_main:
        problems.append(f"main check failed ({', '.join(failed_main)}): fix the spec or the design first; "
                        "until it passes, the witness and mutant results above don't show much")
    need("passing_main", bool(passing_main),
         "no check that should pass did pass: nothing establishes the real claim")

    purpose = manifest.get("purpose")
    if not purpose or not purpose.get("statement"):
        need("purpose", False, "no purpose statement: nothing records why the algorithm exists")
    else:
        for prop in purpose.get("properties", []):
            covered = any(prop in cfg_names(parse_cfg(r["cfg_text"]), "INVARIANT")
                          + cfg_names(parse_cfg(r["cfg_text"]), "PROPERTY") for r in passing_main)
            need(f"purpose:{prop}", covered,
                 f"purpose property {prop} isn't checked by any passing check")
            targeted = any(c.kind == "mutant" and prop in target_list(c.targets) and by_name[c.name]["ok"]
                           for c in checks)
            need(f"purpose_mutant:{prop}", targeted,
                 f"no caught mutant targets purpose property {prop}")
        need("purpose_properties", bool(purpose.get("properties")),
             "purpose lists no properties")

    # Same bounds: a witness or mutant only speaks for a main run that uses the same
    # constants. A mutant caught in a bigger model, or a witness reached in a different
    # one, says nothing about the model the real claim was checked in.
    main_bounds = {cfg_constants(r["cfg_text"]) for r in passing_main}
    for c, r in zip(checks, results):
        # Skip while a main check fails (that problem is already reported) and for checks
        # that never ran (a setup error has no cfg to compare).
        if failed_main or not r.get("cfg_text"):
            continue
        if c.kind in ("witness", "mutant") and main_bounds:
            need(f"same_bounds:{c.name}", cfg_constants(r.get("cfg_text", "")) in main_bounds,
                 f"'{c.name}' runs with different constants from every passing main check, "
                 "so it doesn't show anything about the checked model")

    problems += cite_problems(manifest, checks, results, passing_main, need)

    for c, r in zip(checks, results):
        s = parse_cfg(r.get("cfg_text", ""))
        dl = [w.upper() for w in s.get("CHECK_DEADLOCK", [])]
        if "FALSE" in dl and not c.deadlock_reason:
            problems.append(f"'{c.name}': CHECK_DEADLOCK FALSE without 'deadlock_off_reason'")
        if cfg_names(s, "PROPERTY") and (s.get("SYMMETRY") or s.get("CONSTRAINT")):
            problems.append(f"'{c.name}': PROPERTY combined with SYMMETRY/CONSTRAINT: liveness "
                            "results are unreliable. Use a separate liveness model")
    return problems


def cite_problems(manifest: dict, checks: list[Check], results: list[dict],
                  passing_main: list[dict], need) -> list[str]:
    """Cite check, on when the manifest has a "cites" section.

    Every invariant and property that a passing main check relies on (TypeOK aside) and
    every purpose property must carry `\\* @cite REQ-n` (or ADR-n, a raw/ path or a URL)
    next to its definition, or an entry in cites.map for operators the spec can't
    annotate (such as PlusCal's generated Termination). With cites.requirements set,
    every ID must have a page (REQ-1.md) in that folder.
    """
    conf = manifest.get("cites")
    if not conf:
        return []
    base = Path(manifest.get("_dir", "."))
    spec_text = (base / manifest["spec"]).read_text(encoding="utf-8")
    names: list[str] = []
    for r in passing_main:
        s = parse_cfg(r["cfg_text"])
        names += cfg_names(s, "INVARIANT") + cfg_names(s, "PROPERTY")
    names += (manifest.get("purpose") or {}).get("properties", [])
    names = [n for n in dict.fromkeys(names) if not n.startswith("TypeOK")]
    manual = conf.get("map", {})
    reqs = (base / conf["requirements"]).resolve() if conf.get("requirements") else None
    known = requirement_ids(reqs) if reqs and reqs.is_dir() else None
    problems = []
    if reqs and known is None:
        problems.append(f"cites.requirements points at {reqs}, which isn't a folder")
    for n in names:
        found = find_cites(spec_text, n)
        cites = list(manual.get(n, [])) + (found or [])
        if found is None and n not in manual:
            need(f"cite:{n}", False, f"{n} is checked but not defined in {manifest['spec']}, "
                 "so it can't carry a cite (add it to cites.map)")
            continue
        need(f"cite:{n}", bool(cites), f"{n} has no @cite: say which requirement or decision it encodes")
        for c in cites:
            if known is not None and ID_FORM.match(c) and c.upper() not in known:
                problems.append(f"{n} cites {c}, which has no page in {reqs}")
            elif "/" in c and "://" not in c and reqs is not None and not (reqs.parent / c).exists():
                problems.append(f"{n} cites {c}, which doesn't exist under {reqs.parent}")
    return problems


def print_report(spec: Path, results: list[dict], problems: list[str], waivers: dict,
                 log_dir: Path) -> bool:
    print(f"\n=== TLC check suite: {spec.name} ===")
    w = max([len(r["name"]) for r in results] + [10])
    for r in results:
        mark = "OK  " if r["ok"] else "FAIL"
        st = r.get("distinct_states")
        st_s = f"{st} states" if st is not None else ""
        got = r["result"]
        if got == "liveness" and r["expect"] == "action":
            got = "action"  # TLC's exit code is the same for both; show what was asked for
        print(f"[{mark}] {r['name']:<{w}}  kind={r['kind']:<8} expect={r['expect']:<9} "
              f"got={got:<12} {st_s}")
        if r.get("violated"):
            print(f"        violated: {', '.join(r['violated'])}")
        if r.get("note"):
            print(f"        -> {r['note']}")
        if not r["ok"] and r.get("log_file"):
            print(f"        log: {r['log_file']}")
    if waivers:
        print("\nWaivers (report these to the user):")
        for k, v in waivers.items():
            print(f"  - {k}: {v}")
    if problems:
        print("\nAudit problems:")
        for p in problems:
            print(f"  - {p}")
    ok = all(r["ok"] for r in results) and not problems
    print(f"\nLogs: {log_dir}")
    print("SUITE PASSED: the expectations held. Report what was checked, at which sizes, and what was not."
          if ok else "SUITE FAILED: don't report the spec as checked until this is resolved.")
    return ok


def make_log_dir(spec: Path, override: str | None) -> Path:
    if override:
        d = Path(override)
    else:
        stamp = _dt.datetime.now().strftime("%Y%m%d-%H%M%S")
        d = spec.parent / ".tlc-runs" / stamp
    d.mkdir(parents=True, exist_ok=True)
    return d


def prepare(spec: Path, jar: Path, java_opts: list[str], no_translate: bool):
    text = spec.read_text(encoding="utf-8")
    if has_pluscal(text) and not no_translate:
        ok, out = translate(jar, spec, java_opts)
        if not ok:
            print(out)
            die("error: PlusCal translation failed (see output above)")
        print(f"Translated PlusCal in {spec.name} (with -nocfg; a {spec.stem}.old backup was written).")


def load_manifest(path: str) -> tuple[Path, dict]:
    mpath = Path(path).resolve()
    if not mpath.is_file():
        die(f"error: manifest not found: {mpath}")
    try:
        manifest = json.loads(mpath.read_text(encoding="utf-8"))
    except (json.JSONDecodeError, UnicodeDecodeError) as e:
        die(f"error: {mpath} is not valid JSON: {e}")
    if not isinstance(manifest, dict):
        die(f"error: {mpath} must hold a JSON object with \"spec\" and \"checks\"")
    if not isinstance(manifest.get("spec"), str) or not manifest["spec"]:
        die(f"error: {mpath} needs \"spec\": the .tla file, relative to the manifest")
    if not isinstance(manifest.get("checks", []), list):
        die(f"error: {mpath}: \"checks\" must be a list")
    for key in ("waivers", "cites", "purpose"):
        if manifest.get(key) is not None and not isinstance(manifest[key], dict):
            die(f"error: {mpath}: \"{key}\" must be a JSON object")
    manifest["_dir"] = str(mpath.parent)
    return mpath, manifest


def check_files(checks: list[Check], spec: Path) -> None:
    """Stop before running anything if a check names a cfg or mutation file that isn't there."""
    seen: set[str] = set()
    for c in checks:
        if c.name in seen:
            die(f"error: two checks are named '{c.name}'; give each a different name")
        seen.add(c.name)
        if c.cfg_text is None and not (spec.parent / c.cfg).is_file():
            die(f"error: check '{c.name}': cfg not found: {spec.parent / c.cfg}")
        for m in c.mutate:
            target = spec.parent / m.get("file", spec.name)
            if not target.is_file() or target.suffix not in (".tla", ".cfg"):
                die(f"error: check '{c.name}': mutation file not found next to the spec: {target}")


def cmd_suite(a) -> int:
    mpath, manifest = load_manifest(a.manifest)
    spec = (mpath.parent / manifest["spec"]).resolve()
    if not spec.is_file():
        die(f"error: spec not found: {spec}")
    jar = find_jar(a.jar or manifest.get("jar"), spec.parent)
    java_opts = a.java_opt or manifest.get("java_opts", [])
    checks = [Check(d, i) for i, d in enumerate(manifest.get("checks", []), 1)]
    if not checks:
        die("error: manifest has no checks")
    check_files(checks, spec)
    prepare(spec, jar, java_opts, a.no_translate)
    log_dir = make_log_dir(spec, a.log_dir)
    results = []
    for c in checks:
        print(f"... {c.name}", flush=True)
        results.append(run_check(c, spec, jar, a.workers, java_opts, log_dir))
    problems = audit(manifest, checks, results)
    ok = print_report(spec, results, problems, manifest.get("waivers", {}), log_dir)
    if a.json:
        Path(a.json).write_text(json.dumps({"spec": str(spec), "ok": ok, "results": results,
                                            "audit_problems": problems,
                                            "waivers": manifest.get("waivers", {})}, indent=2),
                                encoding="utf-8")
    return 0 if ok else 1


def cmd_run(a) -> int:
    spec = Path(a.spec).resolve()
    if not spec.is_file():
        die(f"error: spec not found: {spec}")
    jar = find_jar(a.jar, spec.parent)
    java_opts = a.java_opt or []
    cfg = a.cfg or f"{spec.stem}.cfg"
    check = Check({"name": f"{spec.stem} ({Path(cfg).name})", "kind": "single", "cfg": cfg,
                   "expect": a.expect, "timeout": a.timeout}, 1)
    check_files([check], spec)
    prepare(spec, jar, java_opts, a.no_translate)
    log_dir = make_log_dir(spec, a.log_dir)
    r = run_check(check, spec, jar, a.workers, java_opts, log_dir)
    s = parse_cfg(r["cfg_text"])
    warn = []
    if [w.upper() for w in s.get("CHECK_DEADLOCK", [])] == ["FALSE"]:
        warn.append("deadlock checking is OFF in this cfg")
    if not cfg_names(s, "PROPERTY"):
        warn.append("no PROPERTY: liveness/termination not checked")
    if set(cfg_names(s, "INVARIANT")) <= {"TypeOK", "TypeInvariant", "TypeOk"}:
        warn.append("only type invariants: nothing about behavior is checked")
    print_report(spec, [r], [], {}, log_dir)
    for wmsg in warn:
        print(f"warning: {wmsg}")
    if r["ok"] and a.expect == "pass":
        print("note: a single passing run is not evidence by itself. Add witnesses and mutants (suite mode).")
    return 0 if r["ok"] else 1


def main() -> int:
    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = p.add_subparsers(dest="cmd", required=True)
    common = argparse.ArgumentParser(add_help=False)
    common.add_argument("--jar", help="path to tla2tools.jar")
    common.add_argument("--workers", default="auto", help="TLC worker threads (default auto)")
    common.add_argument("--java-opt", action="append", help="extra JVM option, e.g. -Xmx4g (repeatable)")
    common.add_argument("--no-translate", action="store_true", help="skip PlusCal translation of the main spec")
    common.add_argument("--log-dir", help="where to write TLC logs (default <spec dir>/.tlc-runs/<time>)")

    s = sub.add_parser("suite", parents=[common], help="run a JSON manifest of checks")
    s.add_argument("manifest")
    s.add_argument("--json", help="also write a JSON report here")
    s.set_defaults(func=cmd_suite)

    r = sub.add_parser("run", parents=[common], help="run one TLC check")
    r.add_argument("spec")
    r.add_argument("--cfg")
    r.add_argument("--expect", default="pass", choices=sorted(EXPECT_VALUES))
    r.add_argument("--timeout", type=int, default=900)
    r.set_defaults(func=cmd_run)

    a = p.parse_args()
    return a.func(a)


if __name__ == "__main__":
    sys.exit(main())
