# Sources and coverage

The skill is based on Hillel Wayne's *Practical TLA+: Planning Driven Development* (Apress, 2018;
ISBN 978-1-4842-3828-8). No copy of the book was available, and none was used: no book text, and no
unauthorized copies. Every lesson is paraphrased from the public sources below.

## Sources used

| Source | URL | Used for |
|---|---|---|
| Chapter list | https://www.schweitzer-online.de/en/buch/Wayne/Practical-TLAplus/9781484238288/A46259616/ (bookseller page; Springer/Apress/O'Reilly pages were login-walled or refused automated access) | Part, chapter and appendix titles |
| Book example code (v1.0) | https://github.com/Apress/practical-tla-plus | All 36 `.tla` files in Chapters 1–3, 5–11 and `PT`, plus `errata.md` |
| Author's announcement | https://hillelwayne.com/post/practical-tla/ | Book structure; says learntla.com supersedes the book |
| learntla.com (author's free site) | https://learntla.com/ | Core: setup, operators, PlusCal, invariants, constants, functions, nondeterminism, concurrency, temporal properties, action properties. Topics: tips, toolbox, CLI, auxiliary variables, unbound models, optimization, message queues, state machines |
| TLC flags | https://github.com/tlaplus/tlaplus/blob/master/general/docs/current-tools.md | Command-line options, `-deadlock` semantics, cfg keywords |
| TLC exit codes and messages | https://github.com/tlaplus/tlaplus/blob/master/tlatools/org.lamport.tlatools/src/tlc2/output/EC.java and `MP.java` | Exit-code classification and output strings in the runner |
| Lamport's tools pages | https://lamport.azurewebsites.net/tla/tools.html, https://lamport.azurewebsites.net/tla/standalone-tools.html | Command forms |
| PlusCal translator help (Toolbox docs) | https://dl.tlapl.us/tlatoolbox/doc/pluscal/pluscal.html | `-nocfg`, `-termination` |
| TLA+ community wiki | https://docs.tlapl.us/using:tlc:config_file | cfg syntax, symmetry not usable with liveness |
| Releases | https://github.com/tlaplus/tlaplus/releases | `tla2tools.jar` download |

## Coverage by chapter

| Chapter | Example code | learntla | Coverage |
|---|---|---|---|
| 1 An Example | yes | yes | good |
| 2 PlusCal | yes | yes | good |
| 3 Operators and Functions | yes | yes | good |
| 4 Constants, Models, and Imports | **no folder** in the repo | constants and CLI pages (Modules page not read) | **partial** |
| 5 Concurrency | yes | yes | good |
| 6 Temporal Logic | yes | yes | good |
| 7 Algorithms | yes | **no matching page** | **partial**: code and errata only |
| 8 Data Structures | yes | functions page only | **partial** |
| 9 State Machines | yes | FSM and aux-var topics | good |
| 10 Ambiguity and Feature Interaction | yes (one spec) | **none** | **thin**: inferred from code and title |
| 11 Case Study: MapReduce | yes | message-queue and aux-var topics only | **partial** |
| App. A Mathematics | none | not read | **not covered** |
| App. B PT library | `PT/PT.tla` | n/a | good |
| App. C PlusCal to TLA+ | none | "TLA+" page not read | **partial**: from tool docs |

## Not verified

- The PlusCal manual PDFs (p-manual, c-manual) couldn't be read, so translator flags beyond `-nocfg`/`-termination` aren't documented here. Check `pcal.trans -h`.
- Exit codes come from the `master` branch source. Codes 0, 11, 12, 13 and 151, the output strings, `-nocfg`, and the translator's generated `Termination` and `Terminating` were confirmed by running `scripts/tlc_check.py` on `assets/suite/example/` with the v1.7.4 jar (sha1 bee4a54f…). Codes 10, 14 and 75–77 were not exercised.
- Section headings inside chapters weren't available from any public page. The chapter rules are organized by chapter title and the chapter's example code, not by the book's sections.
