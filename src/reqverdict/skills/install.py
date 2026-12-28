"""Copy the packaged agent skills into a project, after showing a diff. Nothing else on the computer is changed (SK-01)."""

from __future__ import annotations

import difflib
import pathlib
import shutil
from importlib import resources

from ..core.errors import Invalid
from ..core.files import atomic_write, inside
from ..project.draft import Project

HOSTS = {"claude": ".claude/skills", "codex": ".agents/skills"}
FILES = {"claude": ("SKILL.md",), "codex": ("SKILL.md", "agents/openai.yaml")}
SKILLS = ("reqverdict-check", "reqverdict-release")


def payload(host: str) -> dict[str, str]:
    base = resources.files("reqverdict") / "skills" / "assets" / host
    return {f"{HOSTS[host]}/{skill}/{name}": base.joinpath(skill, *name.split("/")).read_text("utf-8").replace("\r\n", "\n") for skill in SKILLS for name in FILES[host]}


def plan(project: Project, hosts: list[str]) -> dict:
    """Each file with its state: new, same or modified. Modified files are never replaced without --force."""
    files = []
    for host in hosts:
        for rel, content in payload(host).items():
            path = inside(project.root, rel)  # Refuses links that lead out of the project.
            if path.exists() and not path.is_file():
                raise Invalid("UNSAFE_LINK", f"{rel} is not a regular file.", "Move it, then install again.")
            old = path.read_bytes().decode("utf-8", "replace").replace("\r\n", "\n") if path.exists() else None
            state = "new" if old is None else "same" if old == content else "modified"
            diff = "".join(difflib.unified_diff((old or "").splitlines(True), content.splitlines(True), f"current/{rel}" if old is not None else "/dev/null", rel))
            files.append({"path": rel, "state": state, "diff": diff, "content": content})
    program = shutil.which("reqverdict")
    problem = None
    if program is None:
        problem = "The reqverdict program is not on PATH, so the skills will report 'unverified'."
    elif pathlib.Path(program).resolve().is_relative_to(project.root):
        problem = f"The reqverdict program on PATH is inside this project ({program}). A skill needs a trusted program outside it."
    return {"files": files, "problem": problem}


def install(project: Project, planned: dict, *, force: bool) -> list[str]:
    changed = [f["path"] for f in planned["files"] if f["state"] == "modified"]
    if changed and not force:
        raise Invalid("FILE_MODIFIED", f"{', '.join(changed)} differs from the packaged skill, so nothing was written.", "Review the diff, then repeat the command with --force to replace it.")
    now = {f["path"]: f["state"] for f in plan(project, list({"claude" if f["path"].startswith(".claude") else "codex" for f in planned["files"]}))["files"]}
    if any(now[f["path"]] != f["state"] for f in planned["files"]):
        raise Invalid("DRAFT_CHANGED", "The skill files changed while you were reading the diff.", "Repeat the command.")
    written = []
    for f in planned["files"]:
        if f["state"] != "same":
            atomic_write(inside(project.root, f["path"]), f["content"])
            written.append(f["path"])
    return written
