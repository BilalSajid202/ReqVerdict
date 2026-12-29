# Pilot and review kit

This kit covers the checks that need people or a paid account. Section 12 of the specification requires them before version 1.0. Write the results in the tables and commit the file. Do not add names of people or customer data.

## 1. Pilot with three teams (about 60 minutes for each team)

Choose teams that already keep acceptance criteria in spreadsheets. Ask each team for one sanitized table and one defect that was missed earlier. The [license](../LICENSE) does not allow use without permission, so give each team written permission first. Install from the offline bundle with [INSTALL.md](INSTALL.md).

1. Start a timer. Create a project, import the table and correct what the import reports. Note the time spent on the spreadsheet.
2. Map the requirement to its function. Note the time.
3. Approve the rules and the plan at a terminal, then run. Stop the timer at the first row that is verified or failed.
4. Put the old defect back into a copy of the code and run again. Note whether it is found.
5. Go through every failed case. Count those that the team rejects as wrong. These are the false positives.
6. Give a failed case to a reviewer who does not program. Ask them to find the source row without help. Note yes or no, and the time.
7. Ask how the team does this today, and how long it takes.

| Measure | Team 1 | Team 2 | Team 3 |
| --- | --- | --- | --- |
| Minutes until the first result | | | |
| Minutes for spreadsheet preparation | | | |
| Minutes for mapping | | | |
| Old defect found | | | |
| False positives, of all failed cases | | | |
| Reviewer found the source alone | | | |
| Minutes with the current workflow | | | |

Decision rule from the specification: if spreadsheet preparation takes most of the time, improve import and mapping before you support more languages.

## 2. Offline review with one analyst and one QA engineer (about 30 minutes)

Disconnect the computer from the network. Use the project in `examples/discount`.

| Step | Who | Expected | Result |
| --- | --- | --- | --- |
| Import `BRD.xlsx`, sheet `Discounts`, and compare it with the workbook | Analyst | Every rule shows its row | |
| `reqverdict approve rules` | Analyst | Asks for a name, a role, a rationale and a typed code | |
| `reqverdict approve plan` | QA engineer | The same | |
| Review a profile and run | QA engineer | 8 passed, 2 failed at 10001 and 10002 | |
| Find the source of a failure in the editor | Analyst | Opens row 3 of the sheet | |
| Correct 15000 to 10000 and run again | QA engineer | The old result becomes stale, then the verdict is PASSED | |
| Export the workbook and read it | Analyst | Understandable without the tool | |

## 3. Screen reader (about 20 minutes)

`extension/test/keyboard.js` already checks that the main path works with the keyboard and that every control has a name. A person must judge whether it is understandable by ear. On Windows start Narrator with `Ctrl+Win+Enter`, on macOS VoiceOver with `Cmd+F5`. Do not use the mouse.

| Task | Expected | Result |
| --- | --- | --- |
| `F1`, then "ReqVerdict: Focus on Release Readiness View" | The verdict is spoken as a word. If the panel was closed, repeat the command | |
| Go through the Requirements view with the arrow keys | Requirement, state, level and reason are spoken | |
| `Enter` on a rule | The source page opens. The cited row is announced as "cited row" | |
| `Enter` on a failed case in Test Evidence | The cursor is on the function. `F8` reads the problem | |
| Change and save the file | The state changes to historical, then stale | |
| Export a report from the Reports view | The path and the confirmation are spoken | |
| Approve rules in the terminal | Every question is spoken before the answer | |
| Open the exported HTML report in a browser | Tables have headers and can be read by row | |

## 4. Live AI provider (about 5 minutes, costs a few cents)

Use your own key. It is asked for at the prompt and is not stored. Repeat this for each provider that you want to support.

```powershell
reqverdict ai configure check --provider anthropic --model <model-id>
```

```powershell
reqverdict ai test check
```

```powershell
reqverdict ai suggest-examples BR-004/AC-01 --profile check
```

| Provider and model | Connection test | Suggestion accepted as valid | Verdict unchanged |
| --- | --- | --- | --- |
| Anthropic | | | |
| OpenAI | | | |
| Local server | | | |

## 5. Decisions of the product owner

| Decision | Choice |
| --- | --- |
| Publisher name for the extension and the package | |
| License | Proprietary, all rights reserved (decided on 29 December 2026) |
| Signing of the bundle and the extension | |
| Local model server that is officially supported | |
| Must reviewer identities be authenticated? | |
