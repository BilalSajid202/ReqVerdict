# ReqVerdict

ReqVerdict checks Python code against business rules that people have approved. You give it a decision table in Excel, CSV, Markdown or JSON. It finds gaps and overlaps in the rules, generates boundary cases, runs them against your functions and reports which requirements are verified, failed or unresolved.

It works offline. The core needs no account, no telemetry and no AI. Optional AI assistance is off until you configure it, and it can never change a verdict.

**Status: 1.0.0rc1, a release candidate.** [docs/ACCEPTANCE.md](docs/ACCEPTANCE.md) lists what has been tested and what has not.

## Quick start

You need Python 3.11 to 3.14.

```powershell
python -m venv .venv
.venv\Scripts\python -m pip install -e .
cd examples\discount
..\..\.venv\Scripts\reqverdict init
```

Continue with the [user guide](docs/GUIDE.md). For a computer without a network, use the [offline installation](docs/INSTALL.md).

## Documents

| Document | Content |
| --- | --- |
| [docs/GUIDE.md](docs/GUIDE.md) | From a spreadsheet to a verified requirement, commands, exit codes and settings |
| [docs/INSTALL.md](docs/INSTALL.md) | Offline installation, the runner image, the VS Code extension and the agent skills |
| [docs/SUPPORT.md](docs/SUPPORT.md) | Supported platforms, known limits and open decisions |
| [docs/RECOVERY.md](docs/RECOVERY.md) | Backup, restore, interrupted runs and lost evidence |
| [docs/ACCEPTANCE.md](docs/ACCEPTANCE.md) | Acceptance results and measurements |
| [docs/PILOT.md](docs/PILOT.md) | Instructions for the checks that need people: pilot, offline review, screen reader, live AI |
| [docs/PLAN.md](docs/PLAN.md) | Design decisions and code structure |
| [docs/sample-report](docs/sample-report/rtm.md) | A generated traceability report with a real failure |
| [ReqVerdict-SRS.md](ReqVerdict-SRS.md) | The specification |

## Development

```powershell
python -m pip install -e ".[dev]"
python -m pytest -n 4
```

Tests that need Docker are skipped when the engine or the runner image is missing. In `extension/`, `npm ci` and `npm test` run the editor tests in real VS Code windows. `python scripts/build_release.py` builds the offline bundle.

Proprietary. All rights reserved. You need written permission to use, copy, change or distribute this software. See [LICENSE](LICENSE).
