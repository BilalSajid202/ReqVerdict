# User guide

All examples use `examples/discount`, a synthetic project with one deliberate defect. Run the commands in that folder. Add `--project <folder>` to work from elsewhere.

## 1. Write the rules

One row is one rule. The Excel template is `BRD.xlsx`.

| Column | Meaning | Example |
| --- | --- | --- |
| `requirement_id`, `requirement_text`, `priority` | The requirement. Priority is `critical`, `high`, `medium` or `low`. | `BR-004` |
| `criterion_id`, `rule_id` | The decision table and the row in it | `AC-01`, `R-02` |
| `domain` | Every value the input can have | `0..1000000` |
| `input_name`, `lower`, `upper` | The input and the range of this rule. Both ends are included. | `amount_cents`, `10001`, `1000000` |
| `unit` | The unit of the value | `USD_cent` |
| `operation` | The outcome: a constant, or a percentage with its rounding | `0`, `10% floor` |

ReqVerdict never guesses. A formula, a hidden row, a merged cell, an ambiguous date or a percentage without rounding is reported.

## 2. Import and check

```powershell
reqverdict init
reqverdict import ./BRD.xlsx --sheet Discounts
reqverdict analyze
```

`init` and `import` show what they will write and then ask. `analyze` names the exact value of a gap or overlap, for example "10001 has no rule". A blocking finding must be corrected in the document. Import it again afterwards.

## 3. Map the rules to code

```powershell
reqverdict map --suggest
reqverdict map BR-004 --symbol services.discount:calculate_discount
reqverdict cases --preview
```

Alternatively, write `# @requirement BR-004` above the function. Use `--test tests/test_discount.py::test_small_order` to require an existing pytest test as well.

## 4. Approve

```powershell
reqverdict approve rules
reqverdict approve plan
reqverdict profile review local
```

Approval needs a person at a terminal. It asks for a name, a role and a typed phrase. A business analyst (`business-analyst`) approves the rules. A QA reviewer (`qa-reviewer`) approves the plan, which fixes the code bindings, the cases and the protected tests as a baseline. An agent, a script or the editor cannot approve.

A profile says how project code runs:

- `local` uses your own Python interpreter. The code has your access rights and your network.
- `container` uses a local Docker image without a network, without your environment variables and with a read-only copy of the project. If the engine is not available, the run is refused. There is no fallback.

## 5. Run and read the result

```powershell
reqverdict run --profile local
reqverdict verify
reqverdict release-check
```

The example fails for 10001, because the code uses 15000 as its threshold. Change it to 10000 in `services/discount.py` and run `verify`. The old result is now stale. Run again, and the requirement is verified.

- Any change to a project file makes the evidence stale, including untracked files and dependencies. Folders that the approved policy excludes are not copied into a run, so they cannot influence it.
- Evidence expires after 24 hours by default.
- The newest attempt counts, even if it crashed.
- "Verified" means that the declared cases passed and that the table covers its domain. It does not prove every code path.

## 6. Report

```powershell
reqverdict report --format xlsx --out ./reports/rtm.xlsx
```

Formats are `xlsx`, `csv`, `json`, `markdown` and `html`. Inputs and outcomes are masked unless the approved policy marks them as synthetic, or you confirm `--include-values` at a terminal. Reports can be written only below the output folders of the policy.

## Exit codes

| Code | Meaning |
| --- | --- |
| 0 | Passed, or the command succeeded |
| 1 | A requirement failed |
| 2 | Invalid input or configuration |
| 3 | Incomplete: something is missing, stale, unapproved or needs a person |
| 4 | Internal error, or a required tool such as the container engine is not available |
| 130 | Cancelled |

`--format json` prints one JSON object. `verify` and `release-check` accept `--summary-only`, which prints only counts and fixed codes and is safe for other tools to read.

## Policy

The draft policy is `.reqverdict/policy.json`. A change takes effect when the next plan is approved.

| Setting | Default | Meaning |
| --- | --- | --- |
| `require_isolation` | `false` | Accept container runs only |
| `required_trust` | `local` | `reviewed-runner` accepts only a runner that an administrator manages |
| `max_evidence_age_hours` | `24` | Age at which evidence expires |
| `share_values` | `false` | Show inputs and outcomes in reports |
| `exclude_paths` | caches, `.git`, virtual environments | Not part of the evidence and not available to a run |
| `output_paths` | `reports` | Folders for reports |
| `test_timeout_seconds`, `run_timeout_seconds` | `300`, `1800` | Time limits |
| `retention_days` | `90` | How long detailed runs are kept before `store purge` offers them |

## Agent skills

`reqverdict skills install` copies two skills for Claude Code and two for Codex into the project after showing a diff. They run only when you ask for them. Each runs one read-only summary command. They grant no permission.

## Optional AI assistance

AI is off. To use it, configure a profile with your own provider account. There is no default provider or model.

```powershell
reqverdict ai configure work --provider anthropic --model <model-id>
reqverdict ai test work
reqverdict ai suggest-examples BR-004/AC-01 --profile work
```

- Actions: `draft-criteria`, `suggest-mapping`, `suggest-examples` and `explain-finding`.
- Before each request you see the destination, the data categories and the exact payload, and you confirm. A request is sent once. Nothing is retried, redirected or sent to another provider.
- The command line asks for the key each time and does not store it. The VS Code extension keeps it in the secret storage of VS Code.
- Suggestions are validated locally. Suggested examples contain inputs only, and the outcome comes from your table. What you accept goes into the draft and needs the normal approvals.
- Limits: 4,000 input tokens, 1,000 output tokens, 30 seconds and 20 requests a day. Reasoning models count their reasoning as output, so you may need `--max-output`. `--daily-cost` also needs prices.
- `--provider local --endpoint http://127.0.0.1:<port>/v1/chat/completions` uses a model server on the same computer. ReqVerdict cannot check whether that server uses the network.

An administrator can lock all external requests with `{"schema_version": 1, "offline_lock": true}` in `/etc/reqverdict/admin.json` or `%ProgramData%\ReqVerdict\admin.json`. Users can add a lock with `REQVERDICT_OFFLINE=1`. They cannot remove the lock of the administrator.
