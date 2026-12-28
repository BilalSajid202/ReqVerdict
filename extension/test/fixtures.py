"""Prepare approved synthetic projects for the editor tests: python fixtures.py <folder> <name>..."""
import pathlib
import sys

ROOT = pathlib.Path(__file__).resolve().parents[2]
sys.path[:0] = [str(ROOT / "tests"), str(ROOT / "src")]

from helpers import Answers, approve, make_project  # noqa: E402
from reqverdict.runner import profiles  # noqa: E402

base = pathlib.Path(sys.argv[1])
for name in sys.argv[2:]:
    project = make_project(base / name, "BRD.xlsx", ["Discounts"])
    if name != "beta":
        approve(project)
        profiles.review(project, Answers("Quinn", "yes").ui, "local", None, sys.executable, None)
