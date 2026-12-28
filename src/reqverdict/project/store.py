"""Protected per-project store outside the repository: SQLite evidence, immutable baselines and test blobs (OP-02, OP-03)."""

from __future__ import annotations

import contextlib
import json
import os
import pathlib
import shutil
import sqlite3
from typing import Iterator

from ..core.canonical import canonical, digest, digest_bytes, iso, loads_strict, pretty
from ..core.errors import Internal, Invalid
from ..core.files import FileLock, atomic_write

SCHEMA_VERSION = 1
_SCHEMA = """
CREATE TABLE approvals (
  id INTEGER PRIMARY KEY, kind TEXT NOT NULL, subject TEXT NOT NULL, decision TEXT NOT NULL CHECK (decision IN ('approved', 'rejected')),
  reviewer TEXT NOT NULL, role TEXT NOT NULL, utc TEXT NOT NULL, rationale TEXT NOT NULL, detail TEXT NOT NULL);
CREATE TABLE baselines (seq INTEGER PRIMARY KEY, id TEXT NOT NULL UNIQUE, digest TEXT NOT NULL, created_utc TEXT NOT NULL);
CREATE TABLE runs (
  seq INTEGER PRIMARY KEY, id TEXT NOT NULL UNIQUE, baseline TEXT NOT NULL, profile TEXT NOT NULL, trust TEXT NOT NULL, isolated INTEGER NOT NULL,
  identity TEXT NOT NULL, identity_digest TEXT NOT NULL, scope TEXT NOT NULL, full INTEGER NOT NULL,
  status TEXT NOT NULL CHECK (status IN ('running', 'complete', 'failed', 'cancelled', 'interrupted')),
  started_utc TEXT NOT NULL, ended_utc TEXT, reason TEXT, counts TEXT, record_digest TEXT);
CREATE TABLE observations (
  run TEXT NOT NULL REFERENCES runs(id) ON DELETE CASCADE, layer TEXT NOT NULL, binding TEXT NOT NULL, item TEXT NOT NULL,
  criterion TEXT NOT NULL, status TEXT NOT NULL, code TEXT, observed TEXT, duration_ms INTEGER, PRIMARY KEY (run, layer, binding, item, criterion));
CREATE TABLE manual (
  seq INTEGER PRIMARY KEY, id TEXT NOT NULL UNIQUE, baseline TEXT NOT NULL, criterion TEXT NOT NULL, content_digest TEXT NOT NULL,
  outcome TEXT NOT NULL CHECK (outcome IN ('pass', 'fail')), reviewer TEXT NOT NULL, role TEXT NOT NULL, observation TEXT NOT NULL,
  artifact TEXT, artifact_digest TEXT, recorded_utc TEXT NOT NULL, expires_utc TEXT NOT NULL);
CREATE TABLE decisions (
  seq INTEGER PRIMARY KEY, id TEXT NOT NULL UNIQUE, baseline TEXT NOT NULL, verdict TEXT NOT NULL, decision TEXT NOT NULL, reviewer TEXT NOT NULL,
  role TEXT NOT NULL, utc TEXT NOT NULL, rationale TEXT NOT NULL, runs TEXT NOT NULL, evaluation TEXT NOT NULL);
CREATE INDEX observation_item ON observations (item, binding);
"""
# Each entry upgrades from that version to the next one. Upgrades run inside one transaction, after a backup.
MIGRATIONS: dict[int, str] = {}


def home() -> pathlib.Path:
    """A plain folder in the user profile. Packaged Python on Windows redirects AppData, which would hide the store."""
    override = os.environ.get("REQVERDICT_HOME")
    path = pathlib.Path(override) if override else pathlib.Path.home() / ".reqverdict"
    if not path.is_absolute():
        raise Invalid("INVALID_HOME", "REQVERDICT_HOME must be an absolute path.", "Set it to a folder outside the project.")
    return path


def store_folder(project_id: str, root: pathlib.Path) -> pathlib.Path:
    """The root is part of the key, so a copied project file cannot read another project's evidence."""
    base = home()
    if base.resolve().is_relative_to(root.resolve()):
        raise Invalid("INVALID_HOME", "The protected store is inside the project.", "Set REQVERDICT_HOME to a folder outside the project.")
    return base / "projects" / f"{project_id}-{digest(os.path.normcase(str(root.resolve())))[:12]}"


class Store:
    def __init__(self, folder: pathlib.Path, *, write: bool):
        self.folder, self.write = folder, write
        self.path = folder / "store.sqlite3"
        self._db = self._connect()

    def _connect(self) -> sqlite3.Connection:
        if not self.write and not self.path.exists():
            db = sqlite3.connect(":memory:", isolation_level=None)  # Reads never create files.
            db.executescript(_SCHEMA)
            db.row_factory = sqlite3.Row
            return db
        if self.write:
            self.folder.mkdir(parents=True, exist_ok=True)
        mode = "rwc" if self.write else "ro"
        try:
            db = sqlite3.connect(f"{self.path.absolute().as_uri()}?mode={mode}", uri=True, isolation_level=None, timeout=10)
            db.row_factory = sqlite3.Row
            version = db.execute("PRAGMA user_version").fetchone()[0]
            if version > SCHEMA_VERSION:
                db.close()
                raise Internal("STORE_TOO_NEW", f"The evidence store uses schema {version}. This version supports {SCHEMA_VERSION}.",
                               "Install the newer ReqVerdict. The store was not changed.")
            if version == 0 and db.execute("SELECT count(*) FROM sqlite_master").fetchone()[0]:
                db.close()
                raise Internal("STORE_CORRUPT", "The evidence store has no schema version.", "Restore a backup.")
            if self.write:
                db.execute("PRAGMA foreign_keys = ON")
                db.execute("PRAGMA synchronous = FULL")
                if version < SCHEMA_VERSION:
                    self._upgrade(db, version)
            elif version < SCHEMA_VERSION:
                db.close()
                raise Internal("STORE_OUTDATED", "The evidence store needs an upgrade.", "Run 'reqverdict store upgrade'.")
            return db
        except sqlite3.DatabaseError as exc:
            raise Internal("STORE_CORRUPT", f"The evidence store cannot be read: {exc}.", "Restore a backup with 'reqverdict store restore'.") from None

    def _upgrade(self, db: sqlite3.Connection, version: int) -> None:
        with FileLock(self.folder / "upgrade.lock"):
            version = db.execute("PRAGMA user_version").fetchone()[0]
            if version == SCHEMA_VERSION:
                return
            if version:
                backup = self.folder / "backups" / f"schema-{version}-{iso().replace(':', '')}.sqlite3"
                backup.parent.mkdir(exist_ok=True)
                with contextlib.closing(sqlite3.connect(backup)) as target:
                    db.backup(target)
            script = _SCHEMA if version == 0 else "".join(MIGRATIONS[v] for v in range(version, SCHEMA_VERSION))
            try:
                db.executescript(f"BEGIN IMMEDIATE;{script};PRAGMA user_version = {SCHEMA_VERSION};COMMIT;")
            except sqlite3.DatabaseError:
                if db.in_transaction:
                    db.execute("ROLLBACK")
                raise

    def close(self) -> None:
        self._db.close()

    def __enter__(self) -> "Store":
        return self

    def __exit__(self, *_: object) -> None:
        self.close()

    @contextlib.contextmanager
    def transaction(self) -> Iterator[sqlite3.Connection]:
        if not self.write:
            raise Internal("READ_ONLY", "This operation cannot change the store.")
        try:
            self._db.execute("BEGIN IMMEDIATE")
            yield self._db
            self._db.execute("COMMIT")
        except BaseException as exc:
            if self._db.in_transaction:
                self._db.execute("ROLLBACK")
            if isinstance(exc, sqlite3.Error):
                raise Internal("STORE_WRITE_FAILED", f"The evidence store could not be updated: {exc}.", "Nothing was recorded. Try again.") from None
            raise

    def rows(self, sql: str, *args: object) -> list[dict]:
        try:
            return [dict(r) for r in self._db.execute(sql, args)]
        except sqlite3.DatabaseError as exc:
            raise Internal("STORE_CORRUPT", f"The evidence store cannot be read: {exc}.", "Restore a backup with 'reqverdict store restore'.") from None

    def run_lock(self) -> FileLock:
        return FileLock(self.folder / "run.lock", "RUN_IN_PROGRESS", "Another run is in progress for this project.")

    # Approvals ---------------------------------------------------------------------------------------------------------

    def approve(self, kind: str, subject: str, who: dict, decision: str = "approved", detail: dict | None = None) -> dict:
        record = {"kind": kind, "subject": subject, "decision": decision, "reviewer": who["reviewer"], "role": who["role"],
                  "utc": iso(), "rationale": who["rationale"], "detail": canonical(detail or {})}
        with self.transaction() as db:
            db.execute("INSERT INTO approvals (kind, subject, decision, reviewer, role, utc, rationale, detail) "
                       "VALUES (:kind, :subject, :decision, :reviewer, :role, :utc, :rationale, :detail)", record)
        return record

    def approval(self, kind: str, subject: str) -> dict | None:
        """The latest decision wins, so a later rejection withdraws an approval."""
        found = self.rows("SELECT * FROM approvals WHERE kind = ? AND subject = ? ORDER BY id DESC LIMIT 1", kind, subject)
        return found[0] if found and found[0]["decision"] == "approved" else None

    # Baselines ---------------------------------------------------------------------------------------------------------

    def issue_baseline(self, body: dict) -> dict:
        value = digest(body)
        baseline = {"baseline_id": f"BL-{value[:16]}", **body}
        path = self.folder / "baselines" / f"{baseline['baseline_id']}.json"
        if not path.exists():
            atomic_write(path, pretty(baseline))
        with self.transaction() as db:
            db.execute("INSERT INTO baselines (id, digest, created_utc) VALUES (?, ?, ?)", (baseline["baseline_id"], value, body["created_utc"]))
        return baseline

    def baseline_ids(self) -> list[str]:
        return [r["id"] for r in self.rows("SELECT id FROM baselines ORDER BY seq")]

    def baseline(self, baseline_id: str | None = None) -> dict | None:
        """Load the active baseline, or a named one, and verify its digest."""
        known = self.rows("SELECT * FROM baselines ORDER BY seq DESC")
        if baseline_id:
            known = [r for r in known if r["id"] == baseline_id]
            if not known:
                raise Invalid("UNKNOWN_BASELINE", f"There is no baseline {baseline_id}.", "Run 'reqverdict baseline list'.")
        if not known:
            return None
        entry = known[0]
        try:
            baseline = loads_strict((self.folder / "baselines" / f"{entry['id']}.json").read_bytes(), "baseline")
            body = {k: v for k, v in baseline.items() if k != "baseline_id"}
            intact = baseline["baseline_id"] == entry["id"] and digest(body) == entry["digest"]
        except (OSError, Invalid, KeyError, AttributeError):
            intact = False
        if not intact:
            raise Internal("BASELINE_CORRUPT", f"Baseline {entry['id']} is missing or was changed.", "Restore a backup with 'reqverdict store restore'.")
        return baseline

    # Blobs -------------------------------------------------------------------------------------------------------------

    def put_blob(self, data: bytes) -> str:
        name = digest_bytes(data)
        path = self.folder / "blobs" / name
        if not path.exists():
            atomic_write(path, data)
        return name

    def blob(self, name: str) -> bytes:
        try:
            data = (self.folder / "blobs" / name).read_bytes()
        except OSError:
            data = b""
        if digest_bytes(data) != name:
            raise Internal("PROTECTED_TEST_CORRUPT", "A protected test file is missing or was changed.", "Restore a backup with 'reqverdict store restore'.")
        return data

    # Runs --------------------------------------------------------------------------------------------------------------

    def begin_run(self, run: dict) -> None:
        """Record the attempt before anything executes, so a crash still supersedes older passes."""
        with self.transaction() as db:
            db.execute("UPDATE runs SET status = 'interrupted', reason = 'The process stopped before the run finished.' WHERE status = 'running'")
            db.execute("INSERT INTO runs (id, baseline, profile, trust, isolated, identity, identity_digest, scope, full, status, started_utc) VALUES "
                       "(:id, :baseline, :profile, :trust, :isolated, :identity, :identity_digest, :scope, :full, 'running', :started_utc)",
                       run | {"identity": canonical(run["identity"]), "scope": canonical(run["scope"])})

    def identify_run(self, run_id: str, identity: dict, identity_digest: str) -> None:
        with self.transaction() as db:
            db.execute("UPDATE runs SET identity = ?, identity_digest = ? WHERE id = ? AND status = 'running'", (canonical(identity), identity_digest, run_id))

    def finish_run(self, run_id: str, status: str, reason: str | None, counts: dict, observations: list[dict]) -> None:
        """Observations and the completion marker commit together or not at all."""
        rows = [{"run": run_id, "code": None, "observed": None, "duration_ms": None} | o for o in observations]
        for row in rows:
            row["observed"] = None if row["observed"] is None else canonical(row["observed"])
        with self.transaction() as db:
            db.executemany("INSERT INTO observations (run, layer, binding, item, criterion, status, code, observed, duration_ms) VALUES "
                           "(:run, :layer, :binding, :item, :criterion, :status, :code, :observed, :duration_ms)", rows)
            changed = db.execute("UPDATE runs SET status = ?, reason = ?, ended_utc = ?, counts = ?, record_digest = ? WHERE id = ? AND status = 'running'",
                                 (status, reason, iso(), canonical(counts), _records_digest(rows), run_id)).rowcount
            if changed != 1:
                raise Internal("RUN_SUPERSEDED", "The run was closed by another process, so its results were discarded.", "Run again.")

    def runs(self) -> list[dict]:
        out = []
        for row in self.rows("SELECT seq, id, baseline, profile, trust, isolated, identity_digest, scope, full, status, started_utc, ended_utc, reason, counts, "
                             "record_digest FROM runs ORDER BY seq"):
            run = _Run(row, store=self)
            for field in ("scope", "counts"):
                run[field] = json.loads(run[field]) if run[field] else None
            out.append(run)
        return out

    def unstable(self, identity_digest: str) -> dict[tuple, dict[str, str]]:
        """Items that gave different results in complete runs with identical inputs, with the status in each run."""
        # CROSS JOIN makes SQLite pick the few matching runs first. It would otherwise scan the whole history.
        same = "FROM runs r CROSS JOIN observations o ON o.run = r.id WHERE r.status = 'complete' AND r.identity_digest = ?"
        out = {}
        for item in self.rows(f"SELECT o.layer, o.binding, o.item, o.criterion {same} GROUP BY 1, 2, 3, 4 HAVING MIN(o.status) <> MAX(o.status)", identity_digest):
            key = tuple(item.values())
            out[key] = {r["run"]: r["status"] for r in self.rows(
                f"SELECT o.run, o.status {same} AND o.layer = ? AND o.binding = ? AND o.item = ? AND o.criterion = ?", identity_digest, *key)}
        return out

    def observations(self, run: dict) -> list[dict]:
        rows = self.rows("SELECT layer, binding, item, criterion, status, code, observed, duration_ms FROM observations WHERE run = ?", run["id"])
        if run["status"] == "complete" and _records_digest(rows) != run["record_digest"]:
            raise Internal("EVIDENCE_CORRUPT", f"The records of run {run['id']} do not match its completion marker.", "Run again.")
        for row in rows:
            row["observed"] = json.loads(row["observed"]) if row["observed"] else None
        return rows

    # Backup ------------------------------------------------------------------------------------------------------------

    def snapshot_to(self, target: pathlib.Path) -> None:
        with contextlib.closing(sqlite3.connect(target / "store.sqlite3")) as copy:
            self._db.backup(copy)
        for name in ("baselines", "blobs"):
            if (self.folder / name).is_dir():
                shutil.copytree(self.folder / name, target / name)


class _Run(dict):
    """A run row. The identity lists every project file, so it is read only when it is needed."""

    def __init__(self, row: dict, store: Store):
        super().__init__(row)
        self._store = store

    def __missing__(self, key: str) -> object:
        if key != "identity":
            raise KeyError(key)
        self[key] = json.loads(self._store.rows("SELECT identity FROM runs WHERE id = ?", self["id"])[0]["identity"])
        return self[key]


def _records_digest(rows: list[dict]) -> str:
    fields = ("layer", "binding", "item", "criterion", "status", "code", "observed", "duration_ms")
    return digest(sorted([[r[f] for f in fields] for r in rows], key=canonical))
