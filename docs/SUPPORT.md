# Support matrix and known limits

"Tested" means that the full test suite or the named scenario ran there for this release candidate. [ACCEPTANCE.md](ACCEPTANCE.md) has the details.

| Part | Tested | Not tested |
| --- | --- | --- |
| Command line | Windows 11 x64 with Python 3.12. Linux x64 with Python 3.11, 3.12, 3.13 and 3.14 | macOS arm64. Other Python versions on Windows |
| Isolated runner | Linux containers with Docker Desktop on Windows 11 | Docker on a native Linux host, other container engines |
| VS Code extension | VS Code 1.151.1 on Windows 11 | VS Code 1.150, Linux and macOS desktops, remote and web windows |
| Agent skills | File layout, commands and output with a local harness | Real Claude Code and Codex sessions |
| AI providers | Test doubles for Anthropic, OpenAI and a local server | Every live provider |
| Accessibility | Every command is in the command palette, and every status is a word | A screen reader |

If isolation is not available, an isolated run is refused. `reqverdict diagnostics` shows whether it is available.

## Limits

- Only Python functions and pytest tests can be checked. Class instances need a pytest test.
- Rules use integers, yes or no values and named choices. Money is counted in the smallest unit, for example cents. Decimal inputs are not supported.
- A run with the `local` profile is not contained. Project code runs with your access rights.
- The local store protects against mistakes and against project code in a container. It does not protect against a person or a program with your own account. For that, use an administrator-managed runner and the `reviewed-runner` trust level.
- Project code that is written to deceive can read the job file of its own run and report a false result for a mapped pytest test. It cannot do this for generated cases, because the expected outcome is never given to it. Review the code that you run.
- Changes inside installed packages are noticed by file size and time, and by the installation record. File contents are not hashed.
- Names and roles in an approval are what the reviewer typed. They are not authenticated.
- Any change in the project makes all evidence stale, also when the change is unrelated.
- "Verified" covers the declared cases. It is not a proof.
- Removal of personal data before an AI request is best effort. The preview is the control.
- Cancelling an AI request that was already sent may still cost money.

## Open decisions for the product owner

- Publisher identity, package name and license. The extension uses the placeholder publisher `reqverdict-unpublished`.
- Signing of the bundle and the extension.
- Which local model server is officially supported.
- Whether reviewer identities must be authenticated in your deployment.
