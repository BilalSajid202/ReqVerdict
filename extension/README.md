# ReqVerdict for VS Code

ReqVerdict checks Python code against approved business rules and shows which requirements are verified. It works offline.

## Before you start

1. Install the ReqVerdict core from your release files. The release instructions show the offline command.
2. If the `reqverdict` program is not on `PATH`, set **ReqVerdict: Core Path** to its absolute path. The extension never downloads a program.
3. Open the project folder and trust the workspace. In Restricted Mode the extension starts no process.

## First run

Use the command palette. Every command starts with "ReqVerdict".

1. **Create Project (Terminal)** shows the files, then creates them.
2. **Import Requirements Document** shows a preview, then saves a draft.
3. **Review Rules** lists gaps, overlaps and unclear wording. Correct the document and import it again until nothing blocks.
4. **Map Criterion to Code** connects a decision table to a Python function.
5. **Approve Rules (Terminal)** and **Approve Plan and Baseline (Terminal)** ask for a name, a role and a typed confirmation. Buttons cannot approve anything.
6. **Review Execution Profile (Terminal)** records how code may run.
7. **Run All** executes the approved cases. Results appear in the Test Explorer and in the ReqVerdict views.
8. **Export Traceability Matrix** writes a report below an approved folder.

## Reading the views

- Every status is a word. Icons only repeat it.
- "Historical" means that the running core has not confirmed the result for the current files. It is not a verdict.
- "UNVERIFIED" means that unsaved changes exist. Evidence covers saved files only.
- A workbook source opens as a read-only row preview. Sources without an exact line show the criterion instead.

## Recovery

If the core is missing or stopped, the last result stays visible as historical. Correct the path or the installation, then run **Restart Core**. If the versions do not match, install the extension and the core from the same release.

## Automatic rerun

Automatic rerun is off. **Toggle Automatic Rerun in This Workspace** turns it on for you only. It executes project code after each save.
