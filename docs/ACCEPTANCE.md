# Acceptance record for 1.0.0rc1

Date: 28 December 2026. All data is synthetic. No real provider key was used and no request left the computer.

**Result: 17 of the 20 acceptance tests passed. Three are partly open, because they need equipment or people that were not available. For that reason this is a release candidate and not version 1.0.**

## Acceptance tests

File names are relative to `tests/`. "VS Code" means the scenarios in `extension/test/suite.js`, which run in real editor windows.

| Test | Result | Evidence |
| --- | --- | --- |
| AT-01 Import | Passed | `importers/test_importers.py`: equivalent sources, missing columns, malformed text, unresolved prose |
| AT-02 Revisions and unsafe files | Passed | `importers/`, `project/test_project.py`: reordered and deleted rows, duplicate IDs, hidden rows, formulas, oversized files, links |
| AT-03 Gaps and overlaps | Passed | `rules/test_analysis.py`: gap at 10001, overlap at 10000, random tables compared with brute force, combination limit |
| AT-04 Approvals | Passed | `project/test_project.py`, `interfaces/test_terminal.py` with a real pseudo-terminal on Linux |
| AT-05 Code index | Passed | `codemap/test_codemap.py`: a module with side effects is never run, dynamic targets stay unresolved |
| AT-06 Generated cases | Passed | `rules/`, `codemap/`, `interfaces/test_cli.py`: repeatable, boundary neighbours, rounding, user tests unchanged |
| AT-07 Runs and weakened tests | Passed | `evidence/test_evidence.py`: thresholds 15000 and 10000, changed assertions, skips, fixtures, partial runs |
| AT-08 Stale evidence | Passed | `evidence/test_evidence.py`: untracked file, dependencies, interrupted run, forged records, manual evidence |
| AT-09 States and reports | Passed | `evidence/`, `interfaces/test_cli.py`: all states, exclusions, empty scope, five equal exports |
| AT-10 Editor and trust | Passed, one version open | VS Code: two folders kept apart, 28 commands refused in Restricted Mode without starting a process. Only VS Code 1.151.1 was tested, not the preceding 1.150 |
| AT-11 Editor workflow | **Partly open** | VS Code: navigation, unsaved files, cancel, stopped core, recovery. Every status is a word. **A screen reader was not tested** |
| AT-12 Interfaces | Passed | `interfaces/`: every exit code, malformed messages, wrong handshake, size limits, cancellation, export paths, partial scope |
| AT-13 Offline installation | Passed | `scripts/offline_scenario.py` in a container without a network, on four Python versions. No network attempt. An isolated run without an engine was refused |
| AT-14 Agent skills | **Partly open** | `skills/`, `acceptance/`: four layouts, every exit code, an instruction hidden in a requirement, no write and no request. **Real Claude Code and Codex sessions were not tested** |
| AT-15 AI preview and influence | Passed | `ai/`, `acceptance/`: test doubles for each provider, nothing sent without confirmation, equal verdicts with AI off, unavailable and enabled |
| AT-16 AI limits and failures | Passed | `ai/test_ai.py`: offline lock, redirects, limits, wrong keys, untrusted certificate, timeouts, hostile answers, no repetition |
| AT-17 Store and files | Passed | `project/`, `evidence/`, `acceptance/`: file names, formula text, simultaneous writes, crash during commit, newer store, restore, purge |
| AT-18 Processes and secrets | Passed | `evidence/`, `runner/`, `acceptance/`: timeouts stop only owned processes, seeded secrets stay out of exports and diagnostics |
| AT-19 Performance and repeatability | Passed on Windows | See below |
| AT-20 Platforms and accessibility | **Partly open** | Windows 11 and Linux x64. **macOS arm64, a native Linux container host and a screen reader were not tested** |

AT-10 is counted as passed because its procedure was completed. The editor version is an open point of the support matrix.

## Test runs

| Platform | Result |
| --- | --- |
| Windows 11, Python 3.12.10, with Docker Desktop | 261 passed, 1 skipped (it needs a POSIX terminal) |
| Linux x64 container, Python 3.12.16 | 259 passed, 3 skipped (they need Docker inside the container) |
| Linux x64 containers, Python 3.11.18, 3.13.18 and 3.14.11 | 257 passed on each, 5 skipped (Docker inside the container, and a missing test package). One test first failed because of the test environment. It was corrected and passed when it was repeated on its own |
| Offline scenario, Linux x64, Python 3.11, 3.12, 3.13 and 3.14 | Passed on each, 0 network attempts |
| Offline bundle on Windows 11 | Digests, installation, image and extension checked |
| VS Code 1.151.1 on Windows 11 | 3 of 3 scenarios passed |

## Measurements

Five warm-up trials and 30 measured trials each, on a laptop with an Intel Core i7-8650U (4 cores), 16 GB RAM, NVMe SSD, Windows 11 and Python 3.12.10. The raw data is in [qualification.json](qualification.json). Run `python scripts/qualify.py` to repeat them.

| Measurement | Median | p95 | Limit (p95) |
| --- | --- | --- | --- |
| Import 1,000 requirements with 5,000 rules (complete command) | 2.32 s | 2.88 s | 10 s |
| Index 1,000 Python files with 10 MiB, nothing cached | 9.05 s | 10.28 s | 15 s |
| Notice a saved change in a project of that size | 0.66 s | 1.24 s | 2 s |
| Cancel a run there, until all its processes ended | 0.35 s | 0.45 s | 10 s |

Ten runs of the same project gave one identical result after times and run IDs were removed. Eight seeded defects gave no false pass. In the editor, the status changes to "historical" as soon as a file is saved.

With 1,000 requirements, 5,000 rules and 25,000 cases, one run took about 4 seconds, an evaluation about 2 seconds and an Excel report about 13 seconds. These are single measurements.

## Findings of the final review

Each of these was corrected and has a test, except where noted.

- A purge could delete a newer failed run while an older pass stayed because a release decision protected it. The old pass could then count again.
- A change inside an installed package was not noticed if its installation record stayed the same.
- A crash or cancel while the project was being copied left no record, so an earlier pass stayed valid.
- A decision table input with a name such as `minimum` was removed from the AI answer format.
- The time for an evaluation grew with the whole run history. Large rule sets and code bases were slow to evaluate, index, copy and export. (Measured, with a test for the history.)
- A refresh in the editor could briefly show a result from before the last save. (No separate test.)

## Still needed before 1.0

1. Test the command line and the editor on macOS arm64, and the isolated runner on a native Linux host.
2. Test every reviewer workflow with a screen reader and with the keyboard only, and look at the views of the extension. The window tests check their content, not their appearance.
3. Run the four skills in real Claude Code and Codex sessions.
4. Test each AI provider that you want to support with a real key. This costs money.
5. Test VS Code 1.150, or raise the minimum version.
6. Hold the pilot with three teams and the offline review with one analyst and one QA engineer (section 12 of the specification).
7. Decide on the publisher, the license, signing and the supported local model server.
