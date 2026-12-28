# Recovery

ReqVerdict keeps the editable draft in the project, in `.reqverdict/`. Approvals, baselines and evidence are in a protected store in your home folder, `~/.reqverdict`, or in `REQVERDICT_HOME`. The store belongs to one project ID and one folder path.

## Back up and restore

```powershell
reqverdict store backup D:\Backups\discount.zip
```

```powershell
reqverdict store restore D:\Backups\discount.zip
```

Restore checks the archive and asks for confirmation. It keeps the replaced store next to the new one. Back up before you move a project to another folder or computer, then restore there.

## Problems

| What you see | Cause | What to do |
| --- | --- | --- |
| `STALE` | A file, a dependency, the interpreter or the policy changed after the run | Run again |
| A run is shown as interrupted | The program or the computer stopped during a run | Run again. The interrupted run replaced earlier evidence on purpose |
| `BUSY`, `RUN_IN_PROGRESS` or `STORE_IN_USE` | Another process is working with this project | Wait for it, or close the editor or the other command. The lock ends with the process |
| `NO_BASELINE` after moving the project | The store belongs to the old path | Restore a backup, or approve again |
| `STORE_CORRUPT` | Disk error or a manual change | Restore the last backup. A corrupt store never gives a pass |
| `STORE_TOO_NEW` | A newer version wrote it | Install that version. The older one changes nothing |
| `CONTAINMENT_UNAVAILABLE` | The container engine is not running | Start it. ReqVerdict does not use another runner instead |
| `HEADER_CHANGED` | The columns of a document changed | Check them, then import with `--map` or `--remap` |
| The editor shows "historical" | The core stopped or is missing | Correct **ReqVerdict: Core Path**, then **Restart Core** |

## Upgrade

`reqverdict store upgrade` writes a backup first. If it fails, the old store stays in place.

## Delete old runs

`reqverdict store purge --preview` lists runs that are older than the retention time. `reqverdict store purge` deletes them after you confirm. Baselines, and runs that a recorded release decision refers to, are kept.

## Diagnostics

`reqverdict diagnostics` prints versions, the platform, counts and error codes. It contains no project content, no paths and no names. Read it before you send it to anyone.
