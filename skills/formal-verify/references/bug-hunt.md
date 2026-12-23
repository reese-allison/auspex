# Bug hunt: find races and unsafe behavior in existing code

The other workflows reuse these steps by number.

**You need** a repository and a named area, or enough context to pick one. If the user gives no area, do a
10-minute triage pass: grep for shared mutable state (locks, `async`/`await`, goroutines, channels, threads,
queues, caches, retries, `setTimeout`, DB transactions, `SELECT … FOR UPDATE`, compare-and-swap, event emitters,
webhook handlers, schedulers, graph/DAG code). Propose the top three concerns with a one-line risk each and let
the user pick, or pick the highest-risk one if they said "just go".

## Steps

Each step exists because skipping it is how formal-methods efforts fail in practice.

1. **Scope one concern.** Pick one shared resource or protocol ("cache fill vs. invalidation", "job claim vs.
   lease expiry", "DAG executor dispatch"). Rank candidates by blast radius × concurrency. Write a short scope
   note (in scope, abstracted, out of scope). A whole-system model never converges; a 150-line spec of one
   concern finds the bug.
2. **Harvest properties before modeling.** Pull invariants from docs, comments, issue trackers, past fix
   commits, and API contracts. Cite a source for each (`README.md:40`, `#1234`). Split them into
   *protocol-level* properties (any correct implementation must satisfy them) and *code-level* ones. Freeze the
   protocol-level set in its own file, `Properties.tla`, and don't weaken it later without the user's explicit
   OK. Agents that edit their own success criteria "find" no bugs.
3. **Choose the tool.** Use `choosing-tools.md`. Default: TLA+ (TLC) for anything with interleavings; Apalache
   or Quint when bounds must be large; a property-based test when the logic is sequential.
4. **Build the correspondence map as you model.** Every model action/function gets a row pointing to
   `file#function` in the source and stating what was abstracted (`correspondence.md`, template in
   `../assets/CORRESPONDENCE.md`). It turns a counterexample into a code-level explanation, and drift checks
   read it.
5. **Model and check** with the `tlaplus-model` skill. Always run its sanity checks. A spec that cannot fail
   proves nothing.
6. **Reproduce every counterexample in real code** before calling it a bug (`reproduce-and-fix.md`). Write a
   deterministic reproduction that forces the trace's interleaving (barriers, injected delays, fake clocks,
   controllable executors). Run it against the **unchanged** code and save the failing log first. It must fail
   on the property assertion, not on an API or signature change. Honor the user's stated deliverable: if they
   said "no more unit tests", put the reproduction in `formal/<concern>/repro/` as a script instead of adding it
   to their test suite. If it will not reproduce, fix the model, not the verdict. Record unreproduced traces as
   *suspected*, never as bugs.
7. **Fix, then re-verify.** Fix the code, mirror the fix in the model, re-run the model and the new test.
   Mutation-check the fix: revert it in the model and confirm the property fails again. This proves the property
   actually guards the bug. Ask before this step if the fix is non-obvious, touches public API, or has several
   reasonable designs.
8. **Record and report.** Keep a log of every check you cite in `formal/<concern>/evidence/`: TLC output,
   coverage, `correspondence_check.py`, mutation runs, and test runs before and after the fix. Report other
   problems you noticed along the way (for example, an input the code silently mishandles) as separate findings,
   and do not fix them without asking. Then publish the report (next section). Offer a simplification and a CI
   guard as follow-ups.

**Match the depth to the question.** One scoped model, the sanity checks, one reproduction, and the report is
the floor. Add a second checker (for example, Apalache after TLC) only when the user asks for larger bounds, or
when the bounded result leaves a real doubt.

**Budget.** A first model should check in minutes, not hours. If TLC runs over about 10 minutes at the smallest
meaningful bounds, the model is too detailed: abstract more before scaling up. Stop and report partial results
if a concern is not converging after several modeling rounds; say what blocked it.

**Done** when every finding is *confirmed* (reproduced, and fixed or a fix proposed), *suspected*
(counterexample, no reproduction yet; say why), or *refuted* (model error found and fixed), and the report is
published.

## The report

Results go to the user as a published Artifact page, not as terminal scroll. `report-artifact.md` has the
required content. In short:

1. Write `formal/findings.json` (schema: `../assets/findings.schema.json`).
2. Load the `artifact-design` skill (page contract, theming, layout), and `artifact-diagramming` too. Any
   concern with a shape (a graph, DAG, state machine, or protocol topology) gets a diagram with the
   counterexample highlighted: `../scripts/graph_svg.py` draws one from a small JSON file.
3. Build one HTML page from `findings.json`: verdict summary first, then one section per finding (property
   violated, minimal trace, code mapping, reproduction test, fix), then what was verified, the trust base, and
   the exact commands to re-run.
4. Publish with the Artifact tool and save a copy as `formal/reports/<concern>.html`. Reuse that path every time,
   so the URL stays stable.

If no Artifact tool exists in this environment, write the same page to `formal/reports/<concern>.html` and say
so. When running as a subagent that may not publish or write report files, put the report's content (verdict,
findings with traces, what was verified with bounds, trust base, re-run commands) in the final message, so the
parent session can publish it.
