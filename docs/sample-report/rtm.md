# Requirements traceability matrix: FAILED

## Summary

| Item | Value |
| --- | --- |
| Project | discount |
| Verdict | FAILED |
| Scope | release |
| Baseline | BL-01b07fbf6ebc891a |
| Generated (UTC) | 2026-12-28T13:20:29.352Z |
| Applicable | 1 |
| Verified | 0 |
| Failed | 1 |
| Unresolved | 0 |
| Excluded | 0 |
| Requirements whose decision tables all have an approved binding | 1 of 1 (100.0%) |
| Requirements whose decision tables all have approved cases | 1 of 1 (100.0%) |
| Requirements with complete, current, passing evidence | 0 of 1 (0.0%) |
| Requirements whose manual checks are current and passed | 0 of 0 (undefined, empty scope) |
| Evidence run | RUN-aedc0bf8edc1408f, complete, trust local, not isolated, full scope, ended 2026-12-28T13:20:29.114Z, identity aa7288e74a466f70, commit none |
| Values | Inputs, outcomes and observations are masked |
| Limits | Verified means that the declared cases passed and the table covers its domain. It does not prove every code path. |

## Requirements

| Requirement | Revision | Priority | Text | State | Reason | Next action | Source |
| --- | --- | --- | --- | --- | --- | --- | --- |
| BR-004 | 1 | critical | Orders above USD 100.00 receive a 10 percent discount. | FAILED | The code returned an outcome that the approved rule does not allow. | Compare the code with the cited rule, then run again. | BRD.csv line 2, line 3 |

## Criteria

| Requirement | Criterion | Kind | Text | State | Cases passed | Cases | Tests passed | Tests | Reason |
| --- | --- | --- | --- | --- | --- | --- | --- | --- | --- |
| BR-004 | AC-01 | table |  | FAILED | 8 | 10 | 0 | 0 | The code returned an outcome that the approved rule does not allow. |

## Rules

| Requirement | Criterion | Rule | Condition | Expected outcome | Source |
| --- | --- | --- | --- | --- | --- |
| BR-004 | AC-01 | R-01 | 0 &lt;= amount\_cents &lt;= 10000 | 0 | BRD.csv line 2 |
| BR-004 | AC-01 | R-02 | 10001 &lt;= amount\_cents &lt;= 1000000 | 10% of amount\_cents, round floor | BRD.csv line 3 |

## Cases

| Requirement | Criterion | Rule | Source | Case | Code symbol | Input | Expected | Observed | Status | Reason code | Evidence | Run | Recorded (UTC) |
| --- | --- | --- | --- | --- | --- | --- | --- | --- | --- | --- | --- | --- | --- |
| BR-004 | AC-01 | R-01 | BRD.csv line 2 | C-51ce5dc9b659 | services.discount:calculate\_discount | (masked) | (masked) | (masked) | pass |  | current | RUN-aedc0bf8edc1408f | 2026-12-28T13:20:29.114Z |
| BR-004 | AC-01 | R-01 | BRD.csv line 2 | C-9d54b4df1af1 | services.discount:calculate\_discount | (masked) | (masked) | (masked) | pass |  | current | RUN-aedc0bf8edc1408f | 2026-12-28T13:20:29.114Z |
| BR-004 | AC-01 | R-01 | BRD.csv line 2 | C-8469c9746f27 | services.discount:calculate\_discount | (masked) | (masked) | (masked) | pass |  | current | RUN-aedc0bf8edc1408f | 2026-12-28T13:20:29.114Z |
| BR-004 | AC-01 | R-01 | BRD.csv line 2 | C-2a1cf4b08d88 | services.discount:calculate\_discount | (masked) | (masked) | (masked) | pass |  | current | RUN-aedc0bf8edc1408f | 2026-12-28T13:20:29.114Z |
| BR-004 | AC-01 | R-01 | BRD.csv line 2 | C-1d41ed63ef38 | services.discount:calculate\_discount | (masked) | (masked) | (masked) | pass |  | current | RUN-aedc0bf8edc1408f | 2026-12-28T13:20:29.114Z |
| BR-004 | AC-01 | R-02 | BRD.csv line 3 | C-3d77504a2669 | services.discount:calculate\_discount | (masked) | (masked) | (masked) | fail | VALUE\_MISMATCH | current | RUN-aedc0bf8edc1408f | 2026-12-28T13:20:29.114Z |
| BR-004 | AC-01 | R-02 | BRD.csv line 3 | C-bab24774ec9c | services.discount:calculate\_discount | (masked) | (masked) | (masked) | fail | VALUE\_MISMATCH | current | RUN-aedc0bf8edc1408f | 2026-12-28T13:20:29.114Z |
| BR-004 | AC-01 | R-02 | BRD.csv line 3 | C-f5b00099191f | services.discount:calculate\_discount | (masked) | (masked) | (masked) | pass |  | current | RUN-aedc0bf8edc1408f | 2026-12-28T13:20:29.114Z |
| BR-004 | AC-01 | R-02 | BRD.csv line 3 | C-301a7638219b | services.discount:calculate\_discount | (masked) | (masked) | (masked) | pass |  | current | RUN-aedc0bf8edc1408f | 2026-12-28T13:20:29.114Z |
| BR-004 | AC-01 | R-02 | BRD.csv line 3 | C-f12951af16bf | services.discount:calculate\_discount | (masked) | (masked) | (masked) | pass |  | current | RUN-aedc0bf8edc1408f | 2026-12-28T13:20:29.114Z |

## Tests

None.

## Manual

None.

## Exceptions

None.
