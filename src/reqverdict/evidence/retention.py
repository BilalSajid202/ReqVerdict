"""Retention, backup, restore and the diagnostic bundle (OP-04, OP-07)."""

from __future__ import annotations

import contextlib
import datetime as dt
import json
import pathlib
import platform
import shutil
import sqlite3
import tempfile
import zipfile

from .. import __version__
from ..core.canonical import digest_bytes, iso, loads_strict, parse_iso, pretty, utc_now
from ..core.errors import Incomplete, Internal, Invalid
from ..core.files import FileLock, hash_file, relative_parts
from ..core.interaction import Interaction
from ..project.draft import Project
from ..project.store import SCHEMA_VERSION, Store

_BACKUP_LIMIT = 1024 * 1024 * 1024


def purge_plan(project: Project, store: Store, now: dt.datetime | None = None) -> dict:
    """Runs and manual checks past their retention. Anything linked to a recorded decision stays."""
    baseline = store.baseline()
    policy = baseline["policy"] if baseline else project.draft().policy
    # A run that is young enough to count is never purged. Otherwise an older pass that a decision protects could replace a deleted failure.
    days = max(policy["retention_days"], -(-policy["max_evidence_age_hours"] // 24))
    limit = (now or utc_now()) - dt.timedelta(days=days)
    linked = {run for d in store.rows("SELECT runs FROM decisions") for run in json.loads(d["runs"])}
    runs = [r for r in store.runs() if parse_iso(r["ended_utc"] or r["started_utc"]) < limit]
    decided = {d["baseline"] for d in store.rows("SELECT DISTINCT baseline FROM decisions")}
    manual = [m for m in store.rows("SELECT id, baseline, expires_utc, recorded_utc FROM manual")
              if max(parse_iso(m["expires_utc"]), parse_iso(m["recorded_utc"])) < limit and m["baseline"] not in decided]
    return {"retention_days": days, "runs": [r["id"] for r in runs if r["id"] not in linked], "manual": [m["id"] for m in manual],
            "protected": [r["id"] for r in runs if r["id"] in linked]}


def purge(project: Project, ui: Interaction, now: dt.datetime | None = None) -> dict:
    ui.require_human("Purging evidence")
    with project.store(write=True) as store, store.run_lock():
        plan = purge_plan(project, store, now)
        ui.show(f"{len(plan['runs'])} runs and {len(plan['manual'])} manual checks are older than {plan['retention_days']} days. "
                f"{len(plan['protected'])} older runs stay because a release decision uses them.")
        if not plan["runs"] and not plan["manual"]:
            return plan
        if not ui.confirm("Permanently delete the listed records? This cannot be undone."):
            raise Incomplete("NOT_CONFIRMED", "Nothing was deleted.")
        with store.transaction() as db:
            db.executemany("DELETE FROM observations WHERE run = ?", [(r,) for r in plan["runs"]])
            db.executemany("DELETE FROM runs WHERE id = ?", [(r,) for r in plan["runs"]])
            db.executemany("DELETE FROM manual WHERE id = ?", [(m,) for m in plan["manual"]])
    return plan


def backup(project: Project, target: pathlib.Path) -> dict:
    """One archive with a digest for each file. Execution profiles are machine specific and stay out."""
    if target.exists():
        raise Invalid("FILE_EXISTS", f"{target.name} already exists.", "Choose a new file name.")
    if target.resolve().is_relative_to(project.root):
        raise Invalid("UNAPPROVED_PATH", "A backup inside the project would expose protected records to project code.", "Choose a folder outside the project.")
    with project.store() as store, tempfile.TemporaryDirectory() as temporary:
        folder = pathlib.Path(temporary)
        store.snapshot_to(folder)
        files = {p.relative_to(folder).as_posix(): p for p in sorted(folder.rglob("*")) if p.is_file()}
        manifest = {"schema_version": 1, "kind": "store-backup", "store_schema": SCHEMA_VERSION, "project_id": project.config["project_id"],
                    "created_utc": iso(), "files": {n: hash_file(p) for n, p in files.items()}}
        with zipfile.ZipFile(target, "x", zipfile.ZIP_DEFLATED) as archive:
            archive.writestr("manifest.json", pretty(manifest))
            for name, path in files.items():
                archive.write(path, name)
    return {"file": str(target), "files": len(files)}


def restore(project: Project, ui: Interaction, source: pathlib.Path) -> dict:
    """Validate everything in a separate folder, then swap. The replaced store is kept."""
    ui.require_human("Restoring a backup")
    parent = project.folder.parent
    parent.mkdir(parents=True, exist_ok=True)
    staging = pathlib.Path(tempfile.mkdtemp(prefix=".restore-", dir=parent))
    try:
        manifest = _unpack(source, staging)
        if manifest.get("project_id") != project.config["project_id"]:
            raise Invalid("WRONG_PROJECT", "The backup belongs to another project.", "Choose the backup of this project.")
        with contextlib.closing(Store(staging, write=False)) as check:
            runs, baselines = len(check.runs()), check.baseline_ids()
            for name in baselines:
                for blob in check.baseline(name)["tests"].values():
                    check.blob(blob)
        ui.show(f"Backup from {manifest['created_utc']}: {len(baselines)} baselines and {runs} runs.\nIt replaces the current store. The current one is kept as a copy.")
        if not ui.confirm("Restore this backup?"):
            raise Incomplete("NOT_CONFIRMED", "Nothing was changed.")
        kept = None
        if project.folder.exists():
            with FileLock(project.folder / "run.lock", "RUN_IN_PROGRESS", "A run is in progress."):
                pass  # Released before the rename, because Windows cannot move a folder with an open file.
            kept = parent / f"{project.folder.name}.replaced-{iso().replace(':', '').replace('.', '')}"
            if (project.folder / "profiles.json").is_file():
                shutil.copyfile(project.folder / "profiles.json", staging / "profiles.json")
            project.folder.rename(kept)
        staging.rename(project.folder)
        return {"baselines": len(baselines), "runs": runs, "replaced": kept.name if kept else None}
    except PermissionError:
        raise Internal("STORE_IN_USE", "Another process is using the store.", "Close the editor extension, then try again.") from None
    finally:
        shutil.rmtree(staging, ignore_errors=True)


def _unpack(source: pathlib.Path, target: pathlib.Path) -> dict:
    try:
        with zipfile.ZipFile(source) as archive:
            manifest = loads_strict(archive.read("manifest.json"), "backup manifest")
            files = manifest["files"]
            if manifest["kind"] != "store-backup" or manifest["store_schema"] > SCHEMA_VERSION:
                raise Invalid("UNSUPPORTED_SCHEMA", "The backup needs a newer ReqVerdict version.", "Install it, then restore.")
            if sorted(archive.namelist()) != sorted(["manifest.json", *files]) or sum(i.file_size for i in archive.infolist()) > _BACKUP_LIMIT:
                raise Invalid("BACKUP_CORRUPT", "The backup's contents do not match its manifest.", "Use another backup.")
            for name, value in files.items():
                data = archive.read(name)
                if digest_bytes(data) != value:
                    raise Invalid("BACKUP_CORRUPT", f"{name} was changed after the backup.", "Use another backup.")
                path = target.joinpath(*relative_parts(name))
                path.parent.mkdir(parents=True, exist_ok=True)
                path.write_bytes(data)
            return manifest
    except (OSError, zipfile.BadZipFile, KeyError, TypeError, AttributeError):
        raise Invalid("BACKUP_CORRUPT", "The file is not a ReqVerdict backup.", "Use another backup.") from None


def diagnostics(project: Project | None, containment: dict) -> dict:
    """Versions and counts only. No names, paths, source, wording, values or credentials."""
    from importlib import metadata
    out: dict = {"schema_version": 1, "kind": "diagnostics", "reqverdict": __version__, "python": platform.python_version(),
                 "implementation": platform.python_implementation(), "system": platform.system(), "release": platform.release(), "machine": platform.machine(),
                 "sqlite": sqlite3.sqlite_version, "packages": {n: metadata.version(n) for n in ("openpyxl", "pytest")}, "containment": containment["supported"]}
    if project is None:
        return out
    try:
        draft = project.draft()
        out["draft"] = {"requirements": len(draft.requirements), "bindings": len(draft.data["bindings"]["bindings"]), "exclusions": len(draft.exclusions)}
        with project.store() as store:
            runs = store.runs()
            out["store"] = {"schema": SCHEMA_VERSION, "baselines": len(store.baseline_ids()), "runs": len(runs),
                            "run_states": {s: sum(r["status"] == s for r in runs) for s in ("complete", "failed", "cancelled", "interrupted", "running")},
                            "failure_codes": sorted({r["reason"] for r in runs if r["status"] == "failed" and r["reason"] and r["reason"].isupper()})}
    except (Invalid, Internal) as exc:
        out["error"] = exc.code
    return out
