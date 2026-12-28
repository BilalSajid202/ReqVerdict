"""The project and its editable draft. Draft files live in .reqverdict and hold no approval authority."""

from __future__ import annotations

import copy
import functools
import json
import pathlib
import uuid

from ..codemap import bindings as binding_rules
from ..codemap import index as code_index
from ..core import schema
from ..core.canonical import clone, digest, loads_strict, pretty
from ..core.errors import Internal, Invalid
from ..core.files import FileLock, atomic_write, inside, is_link, walk
from ..importers.staging import Staged
from ..rules import model
from . import policy as policies
from .store import Store, store_folder

FOLDER = ".reqverdict"
_EMPTY = {
    "requirements": {"schema_version": 1, "requirements": [], "unresolved": []},
    "bindings": {"schema_version": 1, "kind": "bindings", "bindings": []},
    "exclusions": {"schema_version": 1, "kind": "exclusions", "exclusions": []},
    "columns": {"schema_version": 1, "kind": "columns", "columns": {"maps": {}, "seen": {}}},
    "suggestions": {"schema_version": 1, "kind": "suggestions", "suggestions": []},
    "policy": policies.DEFAULT,
}


class Project:
    def __init__(self, root: pathlib.Path):
        self.root = root.resolve()
        folder = self.root / FOLDER
        if folder.exists() and is_link(folder):
            raise Invalid("UNSAFE_LINK", f"{FOLDER} is a link.", "Replace it with a real folder.")
        config = self._read("project")
        if config is None:
            raise Invalid("NOT_A_PROJECT", "This folder is not a ReqVerdict project.", "Run 'reqverdict init' in the project folder.")
        self.config = config
        self.folder = store_folder(config["project_id"], self.root)

    @classmethod
    def find(cls, start: pathlib.Path) -> "Project":
        start = start.resolve()
        for folder in (start, *start.parents):
            if (folder / FOLDER / "project.json").is_file():
                return cls(folder)
        return cls(start)

    @staticmethod
    def plan(root: pathlib.Path, name: str | None = None) -> dict[str, str]:
        """The files that init would create. Nothing is written here."""
        root = root.resolve()
        if (root / FOLDER / "project.json").exists():
            raise Invalid("PROJECT_EXISTS", "This folder is already a ReqVerdict project.", "Run 'reqverdict status'.")
        config = {"schema_version": 1, "kind": "project", "project_id": uuid.uuid4().hex, "name": name or root.name or "project"}
        schema.check(config, "project.v1", "project file")
        return {f"{FOLDER}/project.json": pretty(config), f"{FOLDER}/policy.json": pretty(policies.DEFAULT)}

    @classmethod
    def create(cls, root: pathlib.Path, files: dict[str, str]) -> "Project":
        for name, content in files.items():
            path = root / name
            if path.exists():
                raise Invalid("PROJECT_EXISTS", f"{name} already exists.", "Move it, then run init again.")
            atomic_write(path, content)
        return cls(root)

    def _read(self, name: str) -> dict | None:
        path = self.root / FOLDER / f"{name}.json"
        try:
            data = path.read_bytes()
        except FileNotFoundError:
            return None
        except OSError as exc:
            raise Internal("UNREADABLE_INPUT", f"{FOLDER}/{name}.json cannot be read: {exc.strerror}.") from None
        value = loads_strict(data, f"{FOLDER}/{name}.json")
        if isinstance(value, dict) and value.get("schema_version") != 1:
            raise Invalid("UNSUPPORTED_SCHEMA", f"{FOLDER}/{name}.json uses an unsupported schema version.", "Install a matching ReqVerdict version.")
        if name == "policy":
            return policies.check(value)
        if name == "requirements":
            return _check_requirements(value)
        schema.check(value, "project.v1", f"{FOLDER}/{name}.json")
        wanted = {"project": ("project_id", "name"), "bindings": ("bindings",), "exclusions": ("exclusions",), "columns": ("columns",), "suggestions": ("suggestions",)}[name]
        if value["kind"] != name or any(k not in value for k in wanted):
            raise Invalid("SCHEMA_VIOLATION", f"{FOLDER}/{name}.json has the wrong kind or lacks a field.", "Restore the file from version control.")
        return value

    def store(self, *, write: bool = False) -> Store:
        return Store(self.folder, write=write)

    def lock(self) -> FileLock:
        return FileLock(self.folder / "project.lock")

    def draft(self) -> "Draft":
        return Draft(self)

    def files(self, policy: dict) -> list[str]:
        return walk(self.root, policies.excludes(policy))


def _check_requirements(value: dict) -> dict:
    """The draft file can be edited by hand, so it goes through the same validation as an import."""
    if not isinstance(value, dict) or set(value) != {"schema_version", "requirements", "unresolved"} or \
            not isinstance(value["requirements"], list) or not isinstance(value["unresolved"], list):
        raise Invalid("SCHEMA_VIOLATION", "The draft requirements file has an unexpected structure.", "Import the source document again.")
    out, seen = [], set()
    for item in value["requirements"]:
        clean = json.loads(_check_requirement(json.dumps(item, ensure_ascii=False)))
        if clean["id"] in seen:
            raise Invalid("DUPLICATE_ID", f"The draft repeats {clean['id']}.", "Import the source document again.")
        seen.add(clean["id"])
        out.append(clean)
    return value | {"requirements": out}


@functools.lru_cache(maxsize=20_000)
def _check_requirement(text: str) -> str:
    """Remembered by content, so the editor validates only the requirements that changed."""
    item = json.loads(text)
    try:
        raw, sources = _strip(item)
        probe = raw | {"schema_version": 1, "priority": raw["priority"] or "low"}
        probe["criteria"] = raw["criteria"] or [{"id": "X", "kind": "manual", "text": "x"}]
    except (TypeError, KeyError, AttributeError):
        raise Invalid("SCHEMA_VIOLATION", "The draft contains a malformed requirement.", "Import the source document again.") from None
    schema.check(probe, "requirement.v1", "draft requirement")
    clean = model.normalize_requirement(raw, item["source"])
    for criterion, rows in zip(clean["criteria"], sources):
        for row, source in zip(criterion.get("rows", []), rows):
            row["source"] = source
    return json.dumps(clean, ensure_ascii=False)


def _strip(item: dict) -> tuple[dict, list]:
    raw = clone(item)
    source = raw.pop("source")
    if source is not None and not (isinstance(source, dict) and isinstance(source.get("locations", []), list)):
        raise TypeError
    sources = []
    for criterion in raw["criteria"]:
        sources.append([row.pop("source", None) for row in criterion.get("rows", [])])
        for field in ("unit", "output", "tolerance"):
            if criterion.get(field, ...) is None:
                del criterion[field]
    return raw, sources


class Draft:
    """A consistent view of the editable files. `save` refuses to overwrite a change made since loading."""

    def __init__(self, project: Project):
        self.project = project
        self.data = {name: project._read(name) or copy.deepcopy(empty) for name, empty in _EMPTY.items()}
        self._loaded = {name: digest(value) for name, value in self.data.items()}
        self._resolved: dict | None = None
        self._index: dict | None = None

    @property
    def requirements(self) -> list[dict]:
        return self.data["requirements"]["requirements"]

    @property
    def exclusions(self) -> list[dict]:
        return self.data["exclusions"]["exclusions"]

    @property
    def policy(self) -> dict:
        return self.data["policy"]

    def requirement(self, rid: str) -> dict:
        found = next((r for r in self.requirements if r["id"] == rid), None)
        if found is None:
            raise Invalid("UNKNOWN_REQUIREMENT", f"The draft has no requirement {rid}.", "Run 'reqverdict status' to list requirements.")
        return found

    def index(self) -> dict:
        if self._index is None:
            self._index = code_index.build(self.project.root, self.project.files(self.policy), self.policy["source_roots"])
        return self._index

    def bindings(self) -> dict:
        if self._resolved is None:
            self._resolved = binding_rules.resolve(self.requirements, self.data["bindings"], self.index())
        return self._resolved

    def save(self, *names: str) -> None:
        with self.project.lock():
            for name in names:
                current = self.project._read(name) or _EMPTY[name]
                if digest(current) != self._loaded[name]:
                    raise Invalid("DRAFT_CHANGED", f"{FOLDER}/{name}.json changed while you were working.", "Repeat the command.")
            for name in names:
                atomic_write(inside(self.project.root, f"{FOLDER}/{name}.json"), pretty(self.data[name]))
                self._loaded[name] = digest(self.data[name])
        self._resolved = None

    # Import ------------------------------------------------------------------------------------------------------------

    def saved_columns(self, name: str):
        """Look up a remembered mapping, and refuse a header that changed since the last import of the same source (IN-02)."""
        columns = self.data["columns"]["columns"]

        def lookup(signature: str, sheet: str | None) -> dict | None:
            known = {s for key, s in columns["seen"].items() if key.split("\t")[:2] == [name, sheet or ""]}
            if known and signature not in known:
                raise Invalid("HEADER_CHANGED", f"The columns of {name} changed since its last import.",
                              "Review them, then import again with --map or --remap.")
            return columns["maps"].get(signature)
        return lookup

    def stage(self, staged: Staged, *, replaces: str | None = None) -> dict:
        """Combine an import with the draft and describe the result. Nothing is saved (IN-05)."""
        name = replaces or staged.source["file"]
        sheets = set(staged.sheets) if staged.sheets is not None else None

        def owned(requirement: dict) -> bool:
            source = requirement["source"] or {}
            if source.get("file") != name:
                return False
            # Importing one worksheet does not delete what other worksheets supplied.
            return sheets is None or replaces is not None or bool({w.get("sheet") for w in source["locations"]} & sheets)

        kept = [r for r in self.requirements if not owned(r)]
        incoming = {r["id"]: r for r in staged.requirements}
        for other in kept:
            new = incoming.get(other["id"])
            if new and model.meaning_digest(new) != model.meaning_digest(other):
                where = (other["source"] or {}).get("file", "the draft")
                raise Invalid("DUPLICATE_ID", f"{other['id']} already comes from {where} with different content.",
                              f"Import both worksheets together, or use --replaces \"{where}\" if this file supersedes it.")
        merged = [r for r in kept if r["id"] not in incoming] + staged.requirements
        return {"requirements": sorted(merged, key=lambda r: r["id"]), "name": name}

    def apply(self, staged: Staged, plan: dict, baseline: dict | None, *, allow_rejected: bool = False) -> None:
        if staged.rejected and not allow_rejected:
            raise Invalid("ROWS_REJECTED", f"{len(staged.rejected)} rows were rejected, so nothing was imported.",
                          "Correct the source, or accept the loss with --allow-rejected.", details=staged.rejected[:50])
        approved = {r["id"]: r for r in (baseline["requirements"] if baseline else [])}
        for requirement in plan["requirements"]:
            old = approved.get(requirement["id"])
            if old and model.meaning_digest(old) != model.meaning_digest(requirement) and requirement["revision"] <= old["revision"]:
                requirement["revision"] = old["revision"] + 1
            elif old and model.meaning_digest(old) == model.meaning_digest(requirement):
                requirement["revision"] = old["revision"]
        body = self.data["requirements"]
        body["requirements"] = plan["requirements"]
        body["unresolved"] = [u for u in body["unresolved"] if u.get("file") not in (plan["name"], staged.source["file"])] + \
            [{"file": staged.source["file"], **u} for u in staged.unresolved]
        columns = self.data["columns"]["columns"]
        file = staged.source["file"]
        fresh = {(file, e["sheet"] or "") for e in staged.columns}
        columns["seen"] = {k: s for k, s in columns["seen"].items() if tuple(k.split("\t")[:2]) not in fresh}
        for number, entry in enumerate(staged.columns):
            columns["maps"][entry["signature"]] = entry["map"]
            columns["seen"]["\t".join((file, entry["sheet"] or "", str(number)))] = entry["signature"]
        self.save("requirements", "columns")


def diff(old: list[dict], new: list[dict]) -> dict:
    """Compare by business meaning. A pure move changes provenance only."""
    before, after = {r["id"]: r for r in old}, {r["id"]: r for r in new}
    out: dict[str, list] = {"added": [], "revised": [], "deleted": [], "moved": [], "unchanged": []}
    for rid in sorted(set(before) | set(after)):
        a, b = before.get(rid), after.get(rid)
        if a is None:
            out["added"].append(rid)
        elif b is None:
            out["deleted"].append(rid)
        elif model.meaning_digest(a) != model.meaning_digest(b):
            out["revised"].append(rid)
        elif _place(a) != _place(b):
            out["moved"].append(rid)
        else:
            out["unchanged"].append(rid)
    return out


def _place(requirement: dict) -> str:
    source = requirement["source"] or {}
    rows = {c["id"]: {r["id"]: r.get("source") for r in c.get("rows", [])} for c in requirement["criteria"]}
    return digest([source.get("file"), source.get("locations"), rows])


def describe_requirement(requirement: dict) -> list[str]:
    """Readable lines used for review screens and text diffs. The original wording always comes first."""
    out = [f"{requirement['id']} [{requirement['priority'] or 'no priority'}] {requirement['title']}".rstrip(), f"  Wording: {requirement['text']}"]
    for criterion in requirement["criteria"]:
        out.append(f"  {criterion['id']} ({criterion['kind']}) {criterion['text']}".rstrip())
        if criterion["kind"] != "table":
            continue
        for spec in criterion["inputs"]:
            shown = f"{spec['min']} to {spec['max']}" if spec["type"] == "integer" else ", ".join(map(str, model.domain_values(spec)))
            out.append(f"    Input {spec['name']}: {shown} (bounds included)")
        out.append(f"    Unit: {criterion['unit'] or 'MISSING'}" + (f", tolerance {criterion['tolerance']}" if criterion["tolerance"] else ""))
        for row in sorted(criterion["rows"], key=lambda r: r["id"]):
            out.append(f"    {row['id']}: {model.describe_condition(row)} -> {model.describe_expected(row['expected'])}")
        for example in sorted(criterion["examples"], key=lambda e: e["id"]):
            out.append(f"    Example {example['id']}: {example['input']} -> {model.describe_expected(example['expected'])}"
                       + (" (outside the domain)" if example["out_of_domain"] else ""))
    return out
