"""Reviewed execution profiles. They live in the protected store, so a workspace can never supply one (VS-02)."""

from __future__ import annotations

import os
import pathlib
import shutil
import subprocess
import sys

from ..core import schema
from ..core.canonical import digest, iso, loads_strict, pretty
from ..core.errors import Incomplete, Internal, Invalid
from ..core.files import atomic_write
from ..core.interaction import Interaction
from ..project.draft import Project

DEFAULT_IMAGE = "reqverdict-runner:3.12"


def _path(project: Project) -> pathlib.Path:
    return project.folder / "profiles.json"


def load_all(project: Project) -> dict[str, dict]:
    try:
        data = _path(project).read_bytes()
    except FileNotFoundError:
        return {}
    return schema.check(loads_strict(data, "profiles file"), "profiles.v1", "profiles file")["profiles"]


def load(project: Project, name: str) -> dict:
    profile = load_all(project).get(name)
    if profile is None:
        raise Invalid("PROFILE_NOT_REVIEWED", f"There is no reviewed execution profile named {name!r}.",
                      f"Run 'reqverdict profile review {name}' in a terminal.")
    return profile


def profile_digest(profile: dict) -> str:
    return digest({k: v for k, v in profile.items() if k not in ("reviewer", "reviewed_utc")})


def docker_path(project: Project) -> str | None:
    """The engine client must come from outside the candidate tree."""
    found = shutil.which("docker")
    if not found:
        return None
    path = pathlib.Path(found).resolve()
    return None if path.is_relative_to(project.root) else str(path)


def container_status(project: Project) -> dict:
    """Report containment support explicitly (NF-04)."""
    docker = docker_path(project)
    if not docker:
        return {"supported": False, "reason": "No container engine was found."}
    try:
        result = subprocess.run([docker, "version", "--format", "{{.Server.Os}}"], capture_output=True, text=True, timeout=20, stdin=subprocess.DEVNULL,
                                creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
    except (OSError, subprocess.TimeoutExpired):
        return {"supported": False, "reason": "The container engine did not answer."}
    if result.returncode or result.stdout.strip() != "linux":
        return {"supported": False, "reason": "The container engine is stopped or does not run Linux containers."}
    return {"supported": True, "reason": "Linux containers are available."}


def image_id(project: Project, reference: str) -> str:
    docker = docker_path(project)
    if not docker:
        raise Internal("CONTAINMENT_UNAVAILABLE", "No container engine was found.", "Install and start one. Nothing was run.")
    if reference.startswith("-"):
        raise Invalid("INVALID_IMAGE", "The image name is not valid.")
    result = subprocess.run([docker, "image", "inspect", "--format", "{{.Id}}", reference], capture_output=True, text=True, timeout=60,
                            stdin=subprocess.DEVNULL, creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
    value = result.stdout.strip()
    if result.returncode or not value.startswith("sha256:"):
        raise Internal("IMAGE_NOT_FOUND", f"The runner image {reference} is not available locally.",
                       "Build or load it first. Images are never downloaded automatically.")
    return value


def review(project: Project, ui: Interaction, name: str, runner: str | None, python: str | None, image: str | None) -> dict:
    ui.require_human("Profile review")
    if not name.replace("-", "").replace("_", "").isalnum() or len(name) > 40:
        raise Invalid("INVALID_PROFILE", "Use letters, digits, '-' and '_' in a profile name.")
    runner = runner or ("local" if name == "local" else "container")
    if runner == "container":
        reference = image or DEFAULT_IMAGE
        profile = {"runner": "container", "image": image_id(project, reference), "image_name": reference}
        ui.show(f"Profile {name}: container image {reference}\n  {profile['image']}\n  Network denied, read-only project, no host environment.")
    elif runner == "local":
        chosen = pathlib.Path(python or sys.executable)
        if not chosen.is_absolute() or not chosen.is_file():
            raise Invalid("INVALID_PROFILE", "The interpreter must be an absolute path to a file.", "Use --python with a full path.")
        profile = {"runner": "local", "python": os.path.normpath(chosen)}
        ui.show(f"Profile {name}: {profile['python']}\n  WARNING This runner is not contained. Project code runs with your account's access and network.")
        if chosen.is_relative_to(project.root):
            ui.show("  WARNING The interpreter is inside the project, so the project can replace it.")
    else:
        raise Invalid("INVALID_PROFILE", f"Unknown runner {runner!r}.", "Use local or container.")
    reviewer = ui.ask_required("Your name or label: ")
    if not ui.confirm("Allow this profile to run project code?"):
        raise Incomplete("NOT_CONFIRMED", "The profile was not saved.", "Run the command again to review it.")
    profile |= {"reviewer": reviewer, "reviewed_utc": iso()}
    with project.lock():
        everything = load_all(project) | {name: profile}
        atomic_write(_path(project), pretty({"schema_version": 1, "profiles": everything}))
    return profile
