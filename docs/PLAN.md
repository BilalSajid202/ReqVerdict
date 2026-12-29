# ReqVerdict implementation plan

Source of truth: [ReqVerdict-SRS.md](../ReqVerdict-SRS.md). Each milestone is tested, committed and pushed to `main`.

| Milestone | Scope | Requirement IDs | Exit check |
| --- | --- | --- | --- |
| M1 | Schemas, normalized model, XLSX/CSV/Markdown/JSON import, rule analysis, case generation | IN-01–04, IN-06, RU-01–04, TS-03–04 | Equivalent sources give identical cases. Gap at 10001 and overlap at 10000 give exact witnesses. |
| M2 | Project store, staged diffs, AST index, bindings, approvals, immutable baselines | IN-05, RU-05–06, TS-01–02, TS-05, OP-02–03 | Unattended approval refused. An edit after approval blocks release. |
| M3 | Snapshot identity, local and container runners, evidence, evaluator | TS-06, TS-08–10, EV-01–04, EV-07, OP-01, OP-05 | Threshold 15000 fails C-03. Changed inputs make evidence stale. |
| M4 | Full CLI, test integrity, reports, release check, retention, diagnostics | TS-07, EV-05–06, IF-01–02, IF-04, OP-04, OP-06–07 | The section 7.1 workflow runs end to end. |
| M5 | JSON-RPC core server, VS Code extension | IF-03, VS-01–08 | Extension and CLI return the same verdict. |
| M6 | Claude Code and Codex skills, optional AI adapters | SK-01–04, AI-01–08 | Verdicts unchanged with AI off, failing or enabled. |
| M7 | Offline bundle, platform matrix, performance, support documents | IF-05, NF-01–05 | Bundle installs with the network denied. |
| Final | AT-01 to AT-20, adversarial logic review | All | Results recorded in `docs/ACCEPTANCE.md`, including what could not be tested here. |

## Decisions that shape the logic

1. **The candidate never sees expected values.** The runner child process gets case IDs and inputs only. The trusted parent compares outcomes.
2. **Evidence is bound to content, not time.** Every file in the project outside the reviewer-approved exclusions is hashed. Execution happens in a copied snapshot that omits excluded files, so an excluded file cannot influence a result unseen.
3. **Any content change makes all evidence in the project stale.** SRS EV-02 requires this whenever dependency impact is unresolved. Python imports are dynamic, so version 1.0 always takes the conservative option.
4. **The latest attempt wins, even when it crashed.** A run records its scope before it starts, so an interrupted run supersedes earlier passes.
5. **Approvals need a real terminal.** There is no approval flag and no approval RPC method. The editor opens a terminal for approval.
6. **Protected records live outside the repository**, in a store keyed by project ID and root path.
7. **One evaluator** serves the CLI, the RPC server, reports and skills.
8. **`acceptance` profiles require containment.** Without a container engine the run is refused. It never falls back to the uncontained runner.

9. **AI requests use the Python standard library, not the provider SDKs.** The user confirms the exact bytes and the exact destination. SDKs retry, follow redirects and read proxies and credentials from the environment by default, and they would add dependencies to an offline product. `ai/transport.py` is the only module that opens a connection. The cost is that wire format changes must be tracked by hand in `ai/providers.py`.
10. **The index caches results by file content** inside one process, so the editor reparses only what changed.
11. **The Claude Code skill differs from the sample in section 8.1 of the specification.** The sample says "executable at the project root". Real sessions then searched the project for a program and never ran the check. That also contradicts SK-02, which requires a program from outside the project. The skill now names the installed command, forbids a search in the project and lists the exit codes.

## Conservative readings of ambiguous requirements

- A redundant row blocks rule approval until it is corrected or consolidated (RU-03).
- An import with rejected rows cannot be applied unless the user explicitly accepts the rejections.
- Reports are written only under approved output paths. Those paths are excluded from the snapshot, so exporting a report cannot invalidate its own evidence.
- Example values are masked in exports unless the approved policy says the fixtures are synthetic, or a person confirms at a terminal.

## Repository layout

```text
src/reqverdict/
  core/         errors, canonical JSON, schema validation, safety limits
  schemas/      versioned JSON schemas
  rules/        model, gap and overlap analysis, wording checks, case generation
  importers/    XLSX, CSV, Markdown and JSON staging
  codemap/      AST index, bindings, test integrity, generated pytest files
  project/      drafts, protected store, policy, approvals, baselines
  runner/       snapshot identity, local and container execution, child harness
  evidence/     evaluation, reason codes, manual evidence, decisions, retention
  reports/      XLSX, CSV, JSON, Markdown and HTML exports
  interfaces/   command line and JSON-RPC server
  ai/           optional provider adapters
  skills/       Claude Code and Codex assets
extension/      VS Code extension (TypeScript)
runner-image/   container image for isolated runs
examples/       synthetic project and workbook
scripts/        release and qualification scripts
tests/          one directory per subpackage
docs/           user documents, acceptance record and sample report
```

Dependencies point downward only: `interfaces` → `reports`, `evidence`, `runner` → `project`, `codemap` → `importers`, `rules` → `core`. A test enforces this.
