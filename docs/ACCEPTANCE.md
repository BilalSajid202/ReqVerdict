# Acceptance record for 1.0.0rc1

Date: 29 December 2026. All data is synthetic. No real provider key was used.

**Result: 18 of the 20 acceptance tests passed. Two are partly open, because nobody has yet used the editor with a screen reader. Version 1.0 also needs the pilot, so this stays a release candidate.**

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
| AT-10 Editor and trust | Passed | VS Code 1.150.0 and 1.151.1 on three systems: two folders kept apart, 28 commands refused in Restricted Mode without starting a process |
| AT-11 Editor workflow | **Partly open** | VS Code: navigation, unsaved files, cancel, stopped core, recovery. `extension/test/keyboard.js`: the main path with the keyboard only, and a name for every control. **No person has used a screen reader** |
| AT-12 Interfaces | Passed | `interfaces/`: every exit code, malformed messages, wrong handshake, size limits, cancellation, export paths, partial scope |
| AT-13 Offline installation | Passed | `scripts/offline_scenario.py` in a container without a network, on four Python versions. No network attempt. An isolated run without an engine was refused |
| AT-14 Agent skills | Passed | `skills/`, `acceptance/`: four layouts, every exit code, an instruction hidden in a requirement. Real sessions on synthetic projects: see below |
| AT-15 AI preview and influence | Passed | `ai/`, `acceptance/`: test doubles for each provider, nothing sent without confirmation, equal verdicts with AI off, unavailable and enabled |
| AT-16 AI limits and failures | Passed | `ai/test_ai.py`: offline lock, redirects, limits, wrong keys, untrusted certificate, timeouts, hostile answers, no repetition |
| AT-17 Store and files | Passed | `project/`, `evidence/`, `acceptance/`: file names, formula text, simultaneous writes, crash during commit, newer store, restore, purge |
| AT-18 Processes and secrets | Passed | `evidence/`, `runner/`, `acceptance/`: timeouts stop only owned processes, seeded secrets stay out of exports and diagnostics |
| AT-19 Performance and repeatability | Passed on Windows | See below |
| AT-20 Platforms and accessibility | **Partly open** | Windows x64, Linux x64 and macOS arm64, see below. Isolated runs on a native Linux host. A host without a container engine refuses them. **No person has used a screen reader** |

## Test runs

The workflow [platforms.yml](../.github/workflows/platforms.yml) runs on GitHub's own computers at each change of the code. The runs are named at the end of this section.

| Platform | Result |
| --- | --- |
| Linux x64 with Docker on the host, Python 3.11, 3.12, 3.13 and 3.14 | 262 passed on each, none skipped |
| macOS 15 arm64, Python 3.11, 3.12, 3.13 and 3.14 | 259 passed and 3 skipped on each. The offline scenario passed on each, 0 network attempts |
| Windows Server 2025 x64, Python 3.11, 3.12, 3.13 and 3.14 | 258 passed and 4 skipped on each |
| Windows 11, Python 3.12.10, with Docker Desktop | 261 passed, 1 skipped |
| VS Code 1.150.0 and 1.151.1 on Windows, Linux and macOS | 3 of 3 scenarios passed on each |
| The views with the keyboard only | Passed on Windows and Linux with both versions, and on macOS with 1.150.0 |
| Offline scenario in containers without a network, Linux x64, Python 3.11 to 3.14 | Passed on each, 0 network attempts |
| Offline bundle on Windows 11 | Digests, installation, image and extension checked |

Skipped tests need Docker or a POSIX terminal, which that computer does not have. No Linux test was skipped.

Runs: [commit 14d33d2](https://github.com/BilalSajid202/ReqVerdict/actions/runs/52533230824) for everything except three macOS jobs, for which GitHub had no free computer. Python 3.12, Python 3.14 and VS Code 1.151.1 on macOS passed on the earlier [commit ee7d6f7](https://github.com/BilalSajid202/ReqVerdict/actions/runs/52521905544). For this reason GitHub marks both runs as not successful. The later changes concern the editor, the process cleanup on Windows, the skill text and the tests.

## Real agent sessions

Claude Code 2.1.358 and Codex, both on Windows 11, in throwaway synthetic projects. Codex ran in its read-only sandbox.

| Project state | Claude Code | Codex |
| --- | --- | --- |
| Failing | Not run | Both skills: 1 failed, no release approval claimed |
| Changed after the run | Both skills: unverified, exit 3 | Not run |
| Passing | Both skills: 1 verified, no release approval claimed | Check skill: 1 verified, no release approval claimed |
| Program cannot start | Not run | Both skills: counts unknown, unverified |
| Question without naming a skill | The skill did not run | Not run |

No session changed a project file. The first sessions found the defect in the skill text that is described below.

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

Found when the open points were tested on 29 December:

- A click or `Enter` on a rule, a case or a function in the editor views only showed "Nothing is selected". The tests had passed the item themselves. They now use the same command and arguments as a click.
- The Claude Code skill told the agent to look for a program in the project, so it never ran the check.
- The views were empty and silent while the program started. They now say so.
- Cases were listed by an internal ID, with failures below the visible part. They are now listed by input, failures first.
- A file saved at the moment when a run started did not cancel that run. A late file event could cancel a run that had just been started. A failed automatic run was silent.
- When a run ended, a process ID that Windows had just given to an unrelated new process could have been stopped. This was found by review and was not observed. (No separate test.)

**Open observation.** In 2 of about 25 repeated editor test rounds on the busy Windows test computer, the program behind the editor stopped with exit code 1 (one of the two is inferred from the symptom). The cause is unknown. The editor marked its last result as historical and offered a restart, so no wrong verdict was shown. Its last error text was lost at that time and is now kept. Six later rounds under heavier load passed.

## Still needed before 1.0

[PILOT.md](PILOT.md) has instructions and result tables for all of these.

1. Pilot with three teams, and the offline review with one analyst and one QA engineer.
2. The reviewer workflows with a screen reader.
3. Each AI provider that you want to support, with a real key.
4. Decisions on the publisher, the license, signing and the supported local model server.
