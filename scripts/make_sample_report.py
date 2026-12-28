"""Regenerate docs/sample-report from the synthetic example, with its deliberate defect."""

from __future__ import annotations

import os
import pathlib
import shutil
import sys
import tempfile

ROOT = pathlib.Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT / "src"), str(ROOT / "tests")]

with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as base:
    os.environ["REQVERDICT_HOME"] = str(pathlib.Path(base) / "home")
    from helpers import Answers, approve, make_project
    from reqverdict.interfaces.cli import main
    from reqverdict.runner import execute, profiles

    project = make_project(pathlib.Path(base) / "discount")
    approve(project)
    profiles.review(project, Answers("Quinn", "yes").ui, "local", None, sys.executable, None)
    execute.run(project, "local")
    os.chdir(project.root)
    target = ROOT / "docs/sample-report"
    target.mkdir(parents=True, exist_ok=True)
    for kind, suffix in (("xlsx", "xlsx"), ("csv", "csv"), ("json", "json"), ("markdown", "md"), ("html", "html")):
        assert main(["report", "--format", kind, "--out", f"./reports/rtm.{suffix}"]) == 0
        shutil.copy(project.root / f"reports/rtm.{suffix}", target)
    os.chdir(ROOT)
