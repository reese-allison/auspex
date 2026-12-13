#!/usr/bin/env python3
"""Plant bugs in a spec with a fixed set of operators, to find properties that catch nothing.

A spec whose properties pass is only as good as the bugs those properties would catch.
This script makes one mutant per site with each operator below, runs TLC on each, and
reports which property caught which mutant. A property no mutant breaks may be vacuous.
A mutant nothing catches is either harmless (it changes nothing that matters) or a gap
in the properties: read each survivor and decide which.

Operators, applied to the spec's behavior only (never to the properties being checked,
`TypeOK`, witnesses named `W_*`, or a PlusCal `define` block):

  guard     drop one enabling condition: a PlusCal `await`/`when` becomes TRUE, or any
            unprimed conjunct of a TLA+ action becomes TRUE (an action is an operator that
            primes a variable or has an UNCHANGED)
  assign    lose one update: a PlusCal `x := e` becomes `skip`, a TLA+ `x' = e` becomes
            `x' = x`
  compare   move a boundary: < and <=, > and >= swap (also \\leq, \\geq, =<)
  fairness  drop fairness: `fair process` -> `process`, `fair+` -> `fair`,
            `--fair algorithm` -> `--algorithm`, `WF_v(A)` or `SF_v(A)` -> TRUE

For a PlusCal spec only the algorithm is mutated, and each mutant is retranslated.

Usage:
  python mutate.py list   Spec.tla [--cfg Spec.cfg] [--ops guard,assign,compare,fairness]
  python mutate.py checks Spec.tla [--cfg Spec.cfg] [--out mutants.json]   # tlc_check entries
  python mutate.py run    Spec.tla [--cfg Spec.cfg] [--timeout 300] [--json out.json]

`run` first checks that the unmutated spec passes with the cfg. It exits 0 when every
property in the cfg (type invariants aside) is broken by at least one mutant, and 1
otherwise, including when the unmutated spec fails or the cfg has no such property.
Survivors are listed but don't fail the run. TLC stops at the first property it finds
broken, so a mutant caught by one property may break others too: for each property that no
mutant broke, `run` re-checks the caught mutants with that property alone before calling it
unbroken.

Standard library only.
"""
from __future__ import annotations

import argparse
import json
import re
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import tlc_check as tc  # noqa: E402

OPS = ("guard", "assign", "compare", "fairness")
TYPE_NAMES = re.compile(r"^(TypeOK|TypeOk|TypeInvariant|TypeInv)\b")
DEF_START = re.compile(r"^(\s*)([A-Za-z_]\w*)\s*(\([^)]*\))?\s*==")
SECTION = re.compile(r"^\s*(VARIABLES?|CONSTANTS?|ASSUME|THEOREM|LEMMA|EXTENDS|INSTANCE|-{4,}|={4,})\b")
PLUSCAL_KEYWORD = re.compile(r"^\s*(\(\*\s*)?(--(fair\s+)?algorithm|end\s+define|(fair\+?\s+)?process|"
                             r"procedure|begin|variables?|macro|end\s+algorithm)\b")
CONJ = r"^(\s*(?:[A-Za-z_]\w*(?:\([^)]*\))?\s*==\s*)?/\\\s+)(.+?)\s*$"
COMPARE = [
    (re.compile(r"(?<![<=\-|/\\])<(?![<=>\-:])"), "<="),
    (re.compile(r"(?<![<=])<=(?![>])"), "<"),
    (re.compile(r"(?<![<=])=<(?![>=])"), "<"),
    (re.compile(r"\\leq\b"), "<"),
    (re.compile(r"(?<![>=\-|<:])>(?![>=])"), ">="),
    (re.compile(r"(?<![>=\-])>="), ">"),
    (re.compile(r"\\geq\b"), ">"),
]


class Mutant:
    def __init__(self, op: str, line: int, old: str, new: str, before: str, after: str):
        self.op, self.line, self.old, self.new = op, line, old, new
        self.before, self.after = before.strip(), after.strip()
        self.id = ""

    def label(self) -> str:
        return f"{self.id} {self.op} line {self.line}: {self.before} -> {self.after}"


def code_part(line: str) -> str:
    """The line without a trailing \\* comment (strings aren't split; rare in specs)."""
    i = line.find("\\*")
    return line if i < 0 else line[:i]


def balanced_end(s: str, i: int) -> int:
    """Index just past the parenthesis that closes the one at s[i]."""
    depth = 0
    for j in range(i, len(s)):
        if s[j] == "(":
            depth += 1
        elif s[j] == ")":
            depth -= 1
            if depth == 0:
                return j + 1
    return -1


def protected_names(cfg_text: str) -> set[str]:
    s = tc.parse_cfg(cfg_text) if cfg_text else {}
    return set(tc.cfg_names(s, "INVARIANT") + tc.cfg_names(s, "PROPERTY"))


def regions(lines: list[str], pluscal: bool) -> list[bool]:
    """Which lines may be mutated."""
    ok = [False] * len(lines)
    if pluscal:
        inside, in_define = False, False
        for i, l in enumerate(lines):
            if re.search(r"--(fair\s+)?algorithm\b", l):
                inside = True
            if inside and re.match(r"\s*define\b", l):
                in_define = True
            ok[i] = inside and not in_define
            if in_define and re.match(r"\s*end\s+define", l):
                in_define = False
            if re.search(r"\bend\s+algorithm\b", l):
                inside = False
        return ok
    in_comment = False
    for i, l in enumerate(lines):
        opens, closes = l.count("(*"), l.count("*)")
        was = in_comment
        if opens > closes:
            in_comment = True
        elif closes > opens:
            in_comment = False
        ok[i] = not was and not in_comment and opens == 0
    return ok


def definitions(lines: list[str]) -> list[tuple[str | None, bool]]:
    """For each line: the operator it belongs to, and whether that operator is an action."""
    owner: list[str | None] = [None] * len(lines)
    cur, cur_indent = None, 0
    for i, l in enumerate(lines):
        m = DEF_START.match(l)
        if m and (cur is None or len(m.group(1)) <= cur_indent):
            cur, cur_indent = m.group(2), len(m.group(1))
        elif SECTION.match(l) or PLUSCAL_KEYWORD.match(l):
            cur = None
        owner[i] = cur
    primed: dict[str, bool] = {}
    for i, l in enumerate(lines):
        if owner[i]:
            # An action primes a variable, or says UNCHANGED (a guarded step that changes
            # nothing, like a refusal, is still an action worth mutating).
            code = code_part(l)
            primed[owner[i]] = primed.get(owner[i], False) or bool(re.search(r"\w'", code)) \
                or "UNCHANGED" in code
    return [(o, primed.get(o, False) if o else False) for o in owner]


def first_conjunct(expr: str) -> tuple[str, str]:
    """Split `A /\\ B /\\ C` into ("A", " /\\ B /\\ C") at bracket depth 0."""
    depth, in_str = 0, False
    for j, c in enumerate(expr):
        if c == '"':
            in_str = not in_str
        if in_str:
            continue
        if c in "([{":
            depth += 1
        elif c in ")]}":
            depth -= 1
        elif depth == 0 and expr.startswith("/\\", j) and j > 0:
            k = j
            while k > 0 and expr[k - 1] == " ":
                k -= 1
            return expr[:k], expr[k:]
    return expr.rstrip(), ""


def all_conjuncts(expr: str) -> list[str]:
    """Split `A /\\ B /\\ C` into ["A", "B", "C"] at bracket depth 0."""
    parts = []
    while True:
        head, tail = first_conjunct(expr)
        parts.append(head)
        if not tail:
            return parts
        expr = tail.lstrip()[2:].lstrip()


def make_unique(text: str, lines: list[str], i: int, new_line: str) -> tuple[str, str] | None:
    """Grow the replaced text upward until it occurs once in the file."""
    for back in range(0, 4):
        if i - back < 0:
            break
        old = "\n".join(lines[i - back:i + 1])
        if text.count(old) == 1:
            new = "\n".join(lines[i - back:i] + [new_line])
            return old, new
    return None


def find_mutants(spec_text: str, cfg_text: str, ops: tuple[str, ...]) -> list[Mutant]:
    lines = spec_text.split("\n")
    pluscal = tc.has_pluscal(spec_text)
    allowed = regions(lines, pluscal)
    owners = definitions(lines)
    keep_out = protected_names(cfg_text)
    out: list[Mutant] = []

    def add(op: str, i: int, new_line: str):
        u = make_unique(spec_text, lines, i, new_line)
        if u:
            out.append(Mutant(op, i + 1, u[0], u[1], lines[i], new_line))

    for i, line in enumerate(lines):
        if not allowed[i]:
            continue
        owner, is_action = owners[i]
        if owner and (owner in keep_out or TYPE_NAMES.match(owner) or owner.startswith("W_")):
            continue
        code = code_part(line)
        rest = line[len(code):]

        if "fairness" in ops:
            for pat, rep in ((r"\bfair\+\s+process\b", "fair process"), (r"\bfair\s+process\b", "process"),
                             (r"--fair\s+algorithm\b", "--algorithm")):
                m = re.search(pat, code)
                if m:
                    add("fairness", i, code[:m.start()] + rep + code[m.end():] + rest)
                    break
            for m in re.finditer(r"\b[WS]F_[\w<>,\s]*?\(", code):
                end = balanced_end(code, m.end() - 1)
                if end > 0:
                    add("fairness", i, code[:m.start()] + "TRUE" + code[end:] + rest)

        if "guard" in ops:
            if pluscal:
                m = re.search(r"\b(await|when)\s+(.+?);", code)
                if m and m.group(2).strip() != "TRUE":
                    add("guard", i, code[:m.start(2)] + "TRUE" + code[m.end(2):] + rest)
            elif is_action:
                m = re.match(CONJ, code)
                if m and i + 1 < len(lines):
                    nxt = lines[i + 1]
                    col = len(m.group(1)) - 3
                    cont = nxt.strip() and len(nxt) - len(nxt.lstrip()) > col + 1 \
                        and not nxt.lstrip().startswith(("/\\", "\\/"))
                    # Each unprimed conjunct on the line is a guard: `/\ A /\ B` gives one
                    # mutant that drops A and one that drops B.
                    parts = all_conjuncts(m.group(2)) if not cont else []
                    for k, head in enumerate(parts):
                        h = head.strip()
                        if "'" in h or "UNCHANGED" in h or h == "TRUE" \
                                or re.match(r"^(\\E|\\A|IF|CASE|LET|\\/|/\\)", h):
                            continue
                        lead = head[:len(head) - len(head.lstrip())]
                        new = parts[:k] + [lead + "TRUE"] + parts[k + 1:]
                        add("guard", i, m.group(1) + " /\\ ".join(x.strip() if j else x for j, x in enumerate(new)) + rest)

        if "assign" in ops:
            if pluscal:
                if "||" not in code:
                    m = re.search(r"(?<![:\w])([A-Za-z_]\w*(?:\[[^\]]*\])?)\s*:=\s*[^;]+(?=;)", code)
                    if m:
                        add("assign", i, code[:m.start()] + "skip" + code[m.end():] + rest)
            elif is_action:
                m = re.match(CONJ, code)
                a = re.match(r"([A-Za-z_]\w*)'\s*=\s*(.+)$", first_conjunct(m.group(2))[0]) if m else None
                if a and a.group(2).strip() != a.group(1):
                    tail = first_conjunct(m.group(2))[1]
                    add("assign", i, f"{m.group(1)}{a.group(1)}' = {a.group(1)}{tail}" + rest)

        if "compare" in ops and (pluscal or is_action):
            for pat, rep in COMPARE:
                for m in pat.finditer(code):
                    add("compare", i, code[:m.start()] + rep + code[m.end():] + rest)

    seen, uniq = set(), []
    for m in out:
        if (m.old, m.new) not in seen:
            seen.add((m.old, m.new))
            uniq.append(m)
    for n, m in enumerate(uniq, 1):
        m.id = f"m{n}"
    return uniq


def check_entry(m: Mutant, cfg: str, liveness_props: list[str]) -> dict:
    d = {"name": f"mutant {m.label()}", "kind": "mutant", "cfg": cfg,
         "mutate": [{"old": m.old, "new": m.new}], "expect": "violation"}
    if m.op == "fairness":
        d["expect"] = "liveness"
        if liveness_props:
            d["targets"] = liveness_props[0] if len(liveness_props) == 1 else liveness_props
    return d


def load(a) -> tuple[Path, str, str, list[Mutant]]:
    spec = Path(a.spec).resolve()
    if not spec.is_file():
        tc.die(f"error: spec not found: {spec}")
    cfg = a.cfg or f"{spec.stem}.cfg"
    cfg_path = spec.parent / cfg
    cfg_text = cfg_path.read_text(encoding="utf-8") if cfg_path.is_file() else ""
    ops = tuple(o for o in a.ops.split(",") if o)
    bad = set(ops) - set(OPS)
    if bad:
        tc.die(f"error: unknown operator(s) {sorted(bad)}; choose from {list(OPS)}")
    return spec, cfg, cfg_text, find_mutants(spec.read_text(encoding="utf-8"), cfg_text, ops)


def cmd_list(a) -> int:
    _, _, _, muts = load(a)
    for m in muts:
        print(m.label())
    print(f"{len(muts)} mutants")
    return 0


def cmd_checks(a) -> int:
    _, cfg, cfg_text, muts = load(a)
    props = tc.cfg_names(tc.parse_cfg(cfg_text), "PROPERTY") if cfg_text else []
    entries = [check_entry(m, cfg, props) for m in muts]
    text = json.dumps(entries, indent=2) + "\n"
    if a.out:
        Path(a.out).write_text(text, encoding="utf-8")
        print(f"wrote {len(entries)} mutant checks to {a.out}; add the ones you keep to checks.json")
    else:
        sys.stdout.write(text)
    return 0


def cfg_with_only(cfg_text: str, sections: dict[str, list[str]], prop: str) -> str:
    """The cfg text with its INVARIANT and PROPERTY sections replaced by `prop` alone.

    Works on lines, not tokens, so constant values (strings with spaces) stay as written.
    """
    out, skipping = [], False
    for line in tc.strip_cfg_comments(cfg_text).splitlines():
        first = line.split()[0] if line.split() else ""
        if first in tc.CFG_KEYWORDS:
            skipping = first in ("INVARIANT", "INVARIANTS", "PROPERTY", "PROPERTIES")
        if not skipping:
            out.append(line)
    kind = "INVARIANT" if prop in tc.cfg_names(sections, "INVARIANT") else "PROPERTY"
    out.append(f"{kind} {prop}")
    return "\n".join(out) + "\n"


def cmd_run(a) -> int:
    spec, cfg, cfg_text, muts = load(a)
    if not cfg_text:
        tc.die(f"error: cfg not found: {spec.parent / cfg}")
    if not muts:
        print("no mutation sites found")
        return 1
    s = tc.parse_cfg(cfg_text)
    props = [n for n in tc.cfg_names(s, "INVARIANT") + tc.cfg_names(s, "PROPERTY") if not TYPE_NAMES.match(n)]
    if not props:
        print(f"RESULT: {cfg} checks no invariant or property besides type invariants, "
              "so there is nothing for a mutant to break.")
        return 1
    jar = tc.find_jar(a.jar, spec.parent)
    log_dir = tc.make_log_dir(spec, a.log_dir)
    # The unmutated spec must pass first. If it already breaks a property, every mutant
    # breaks it too, and each one would be counted as caught.
    print("... unmutated spec", flush=True)
    base = tc.Check({"name": "unmutated", "kind": "main", "cfg": cfg, "expect": "pass",
                     "timeout": a.timeout}, 1)
    base.retranslate = True
    b = tc.run_check(base, spec, jar, a.workers, [], log_dir)
    if not b["ok"]:
        what = ", ".join(b.get("violated") or []) or b["result"]
        print(f"RESULT: the unmutated spec doesn't pass with {cfg} (got {what}), so mutants "
              f"can't show anything. Fix the spec or cfg first. Log: {b.get('log_file', log_dir)}")
        return 1
    kills: dict[str, list[str]] = {p: [] for p in props}
    rows = []
    for m in muts:
        print(f"... {m.label()}", flush=True)
        chk = tc.Check({"name": f"{m.id}-{m.op}-line{m.line}", "kind": "mutant", "cfg": cfg,
                        "mutate": [{"old": m.old, "new": m.new}], "expect": "violation",
                        "timeout": a.timeout}, 1)
        r = tc.run_check(chk, spec, jar, a.workers, [], log_dir)
        res = r["result"]
        names = r.get("violated") or []
        for n in names:
            kills.setdefault(n, []).append(m.id)
        if res in ("translate_error", "parse_error", "setup_error", "config_error"):
            status = "invalid"
        elif res == "pass":
            status = "SURVIVED"
        elif res in ("eval_error", "error", "timeout"):
            status = "error"
        else:
            status = "caught"
        rows.append({"id": m.id, "op": m.op, "line": m.line, "before": m.before, "after": m.after,
                     "result": res, "violated": names, "status": status, "log_file": r.get("log_file")})

    # TLC stops at the first property a mutant breaks, so a property that is always checked
    # after another one can look "never broken". Before calling a property unbroken, re-run
    # the caught mutants with that property alone in the cfg.
    for p in [p for p in props if not kills[p]]:
        alone = cfg_with_only(cfg_text, s, p)
        for r in rows:
            if r["status"] != "caught":
                continue
            m = next(x for x in muts if x.id == r["id"])
            print(f"... {m.id} again, checking only {p}", flush=True)
            chk = tc.Check({"name": f"{m.id}-only-{p}", "kind": "mutant", "cfg_text": alone,
                            "mutate": [{"old": m.old, "new": m.new}], "expect": "violation",
                            "timeout": a.timeout}, 1)
            rr = tc.run_check(chk, spec, jar, a.workers, [], log_dir)
            if p in (rr.get("violated") or []) or (rr["result"] == "liveness" and not rr.get("violated")):
                kills[p].append(m.id)
                r.setdefault("also_breaks", []).append(p)

    w = max(len(r["id"]) for r in rows)
    print(f"\n=== Mutation run: {spec.name} with {cfg} ===")
    for r in rows:
        what = ", ".join(r["violated"]) or r["result"]
        if r.get("also_breaks"):
            what += f" (alone, also breaks {', '.join(r['also_breaks'])})"
        print(f"[{r['status']:<8}] {r['id']:<{w}} {r['op']:<8} line {r['line']:<4} {what}")
        print(f"            {r['before']}  ->  {r['after']}")
    caught = [r for r in rows if r["status"] == "caught"]
    survivors = [r for r in rows if r["status"] == "SURVIVED"]
    print(f"\n{len(caught)} caught, {len(survivors)} survived, "
          f"{sum(r['status'] == 'invalid' for r in rows)} invalid, {sum(r['status'] == 'error' for r in rows)} errors")
    print("\nWhich property caught which mutants:")
    for p in props:
        print(f"  {p:<24} {', '.join(kills[p]) or 'NOTHING: no mutant breaks it, so it may be vacuous'}")
    others = {k: v for k, v in kills.items() if k not in props}
    for k, v in others.items():
        print(f"  {k:<24} {', '.join(v)}  (type invariant or not in the cfg)")
    deadlocks = [r["id"] for r in rows if r["result"] == "deadlock"]
    if deadlocks:
        print(f"  {'(deadlock)':<24} {', '.join(deadlocks)}")
    if survivors:
        print("\nRead each survivor: if it changes behavior that matters, a property is missing; "
              "if not, it's harmless.")
    weak = [p for p in props if not kills[p]]
    if a.json:
        Path(a.json).write_text(json.dumps({"spec": str(spec), "cfg": cfg, "mutants": rows,
                                            "kills": kills, "unbroken": weak}, indent=2), encoding="utf-8")
    print(f"\nLogs: {log_dir}")
    if weak:
        print(f"RESULT: {len(weak)} propert{'y' if len(weak) == 1 else 'ies'} never broken: {', '.join(weak)}")
        return 1
    print("RESULT: every property was broken by at least one mutant.")
    return 0


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = ap.add_subparsers(dest="cmd", required=True)
    for name in ("list", "checks", "run"):
        p = sub.add_parser(name)
        p.add_argument("spec")
        p.add_argument("--cfg", help="defaults to <Spec>.cfg next to the spec")
        p.add_argument("--ops", default=",".join(OPS), help="comma-separated operators to use")
        if name == "checks":
            p.add_argument("--out", help="write the JSON entries here instead of stdout")
        if name == "run":
            p.add_argument("--timeout", type=int, default=300, help="seconds per mutant")
            p.add_argument("--workers", default="auto")
            p.add_argument("--jar")
            p.add_argument("--log-dir")
            p.add_argument("--json", help="write the results here")
    a = ap.parse_args()
    return {"list": cmd_list, "checks": cmd_checks, "run": cmd_run}[a.cmd](a)


if __name__ == "__main__":
    sys.exit(main())
