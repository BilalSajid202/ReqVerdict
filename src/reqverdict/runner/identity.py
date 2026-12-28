"""Content identity of the candidate project (EV-01, EV-02)."""

from __future__ import annotations

import pathlib
import re

from .. import __version__
from ..core.canonical import digest
from ..core.files import hash_file, walk
from ..project import policy as policies
from . import environment, profiles

HARNESS = pathlib.Path(__file__).with_name("harness.py")
_COMPARED = {"content": "CONTENT_CHANGED", "interpreter": "INTERPRETER_CHANGED", "dependencies": "DEPENDENCIES_CHANGED",
             "runner": "RUNNER_CHANGED", "profile": "PROFILE_CHANGED", "baseline": "BASELINE_CHANGED"}


def content(root: pathlib.Path, policy: dict) -> dict[str, str]:
    """Hash every in-scope file, tracked or not. Timestamps are never trusted."""
    return {rel: hash_file(root / rel) for rel in walk(root, policies.excludes(policy))}


def runner_identity() -> str:
    return digest([__version__, hash_file(HARNESS)])


def git_revision(root: pathlib.Path) -> str | None:
    """Read the commit without running git. Informational only, because content digests decide freshness."""
    try:
        folder = root / ".git"
        if folder.is_file():
            folder = (root / folder.read_text("utf-8").removeprefix("gitdir:").strip()).resolve()
        head = (folder / "HEAD").read_text("utf-8").strip()
        if not head.startswith("ref: "):
            return head if re.fullmatch(r"[0-9a-f]{40,64}", head) else None
        name = head[5:]
        common = folder / "commondir"
        bases = [folder] + ([(folder / common.read_text("utf-8").strip()).resolve()] if common.is_file() else [])
        for base in bases:
            if (base / name).is_file():
                return (base / name).read_text("utf-8").strip()
            if (base / "packed-refs").is_file():
                for line in (base / "packed-refs").read_text("utf-8").splitlines():
                    if line.endswith(f" {name}"):
                        return line.split()[0]
    except (OSError, UnicodeError, ValueError):
        pass
    return None


def compared(identity: dict) -> str:
    return digest({k: identity[k] for k in _COMPARED})


class Current:
    """The present state of the project, computed once and compared with each recorded run."""

    def __init__(self, project, baseline: dict):
        self.files = content(project.root, baseline["policy"])
        self.content = digest(self.files)
        self.root = project.root
        self.baseline = baseline["baseline_id"]
        self.runner = runner_identity()
        self.profiles = {n: p for n, p in profiles.load_all(project).items()}
        self._environments: dict[str, dict] = {}

    def changes(self, run: dict) -> list[str]:
        """Codes for everything that differs from the recorded identity. An empty list means the evidence still applies."""
        old = run["identity"]
        profile = self.profiles.get(run["profile"])
        now = {"baseline": self.baseline, "content": self.content, "runner": self.runner,
               "profile": profiles.profile_digest(profile) if profile else None}
        if old["facts"]["runner"] == "container":
            now |= {"interpreter": old["facts"]["image"], "dependencies": old["facts"]["image"]}  # The image ID is itself a content digest.
        else:
            key = digest(old["facts"])
            if key not in self._environments:
                self._environments[key] = environment.local_identity(old["facts"], old["facts"]["python"], self.root, self.files)
            now |= self._environments[key]
        return [code for field, code in _COMPARED.items() if old[field] != now[field]]

    def changed_files(self, run: dict, limit: int = 20) -> list[str]:
        old = run["identity"]["files"]
        return sorted(p for p in set(old) | set(self.files) if old.get(p) != self.files.get(p))[:limit]
