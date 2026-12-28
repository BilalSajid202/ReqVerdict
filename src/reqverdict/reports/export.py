"""Write one export below an approved output path."""

from __future__ import annotations

import pathlib

from ..core.errors import Invalid
from ..core.files import atomic_write, inside
from ..project.draft import Project
from . import render, tables


def destination(project: Project, policy: dict, kind: str, out: pathlib.Path) -> pathlib.Path:
    """Only approved output folders are allowed. They are outside the evidence identity, so an export never invalidates itself."""
    if kind not in render.FORMATS:
        raise Invalid("UNKNOWN_FORMAT", f"{kind!r} is not a report format.", "Use " + ", ".join(render.FORMATS) + ".")
    path = out if out.is_absolute() else pathlib.Path.cwd() / out
    path = pathlib.Path(*(path.parent.resolve() / path.name).parts)
    allowed = ", ".join(policy["output_paths"])
    if not path.is_relative_to(project.root):
        raise Invalid("UNAPPROVED_PATH", "The report path is outside the project.", f"Write below: {allowed}.")
    rel = path.relative_to(project.root).as_posix()
    path = inside(project.root, rel)
    if not any(rel.startswith(p.strip("/") + "/") for p in policy["output_paths"]):
        raise Invalid("UNAPPROVED_PATH", f"{rel} is not below an approved output path.", f"Write below: {allowed}.")
    if path.suffix.lower() != render.FORMATS[kind]:
        raise Invalid("WRONG_EXTENSION", f"A {kind} report needs the extension {render.FORMATS[kind]}.", "Rename the output file.")
    return path


def export(project: Project, evaluation: dict, kind: str, out: pathlib.Path, *, include_values: bool = False, replace: bool = False) -> dict:
    path = destination(project, evaluation["policy"], kind, out)
    if path.exists() and (not replace or not path.is_file()):
        raise Invalid("FILE_EXISTS", f"{path.name} already exists.", "Choose another name, or replace it with --force.")
    shown = include_values or evaluation["policy"]["share_values"]
    data = render.render(kind, tables.build(evaluation, include_values=shown), evaluation)
    atomic_write(path, data)
    return {"path": path.relative_to(project.root).as_posix(), "format": kind, "bytes": len(data), "values_included": shown, "verdict": evaluation["verdict"]}
