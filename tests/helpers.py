"""Shared builders. All data is synthetic."""

from __future__ import annotations

import pathlib

from openpyxl import Workbook

from reqverdict.importers import import_file
from reqverdict.rules import model

ROOT = pathlib.Path(__file__).parents[1]
EXAMPLE = ROOT / "examples" / "discount"
HEADER = ["requirement_id", "requirement_text", "priority", "criterion_id", "rule_id", "domain", "input_name", "lower", "upper",
          "unit", "operation"]
TEXT = "Orders above USD 100.00 receive a 10 percent discount."


def row(rule="R-01", low=0, high=10000, op=0, **over):
    values = dict(zip(HEADER, ["BR-004", TEXT, "critical", "AC-01", rule, "0..1000000", "amount_cents", low, high, "USD_cent", op]))
    return [(values | over)[h] for h in HEADER]


GOOD = [row(), row("R-02", 10001, 1000000, "10% floor")]


def xlsx(path: pathlib.Path, rows=GOOD, header=HEADER, sheet="Discounts", edit=None) -> pathlib.Path:
    book = Workbook()
    page = book.active
    page.title = sheet
    page.append(header)
    for item in rows:
        page.append(item)
    if edit:
        edit(book, page)
    book.save(path)
    return path


def load(path: pathlib.Path, **options):
    return import_file(path, name=path.name, **options)


def table(rows, low=0, high=1_000_000, **over):
    """A normalized one-input requirement. rows: (id, min, max, expected)."""
    criterion = {"id": "AC-01", "kind": "table", "input": {"name": "x", "type": "integer", "min": low, "max": high}, "unit": "none",
                 "rows": [{"id": i, "min": a, "max": b, "expected": e} for i, a, b, e in rows]} | over
    return requirement(criterion)


def requirement(*criteria, rid="BR-1", text="A rule.", priority="high"):
    return model.normalize_requirement({"id": rid, "revision": 1, "priority": priority, "text": text, "criteria": list(criteria)})


def codes(findings, severity="blocking"):
    return [f["code"] for f in findings if f["severity"] == severity]


class Answers:
    """Scripted reviewer. '@' stands for the exact confirmation phrase that the prompt asks for."""

    def __init__(self, *answers, interactive=True, environment=None):
        import re

        from reqverdict.core.interaction import Interaction
        self.screen, self.left = [], list(answers)

        def ask(prompt):
            self.screen.append(prompt)
            if not self.left:
                raise EOFError
            answer = self.left.pop(0)
            return re.search(r"'(approve \w+)'", prompt).group(1) if answer == "@" else answer
        self.ui = Interaction(ask, self.screen.append, lambda: interactive, environment or {})

    @property
    def text(self):
        return "\n".join(self.screen)


def ba(final="@"):
    return Answers("Ana", "business-analyst", "matches the BRD", final)


def qa(final="@"):
    return Answers("Quinn", "qa-reviewer", "cases look right", final)


def make_project(root, source="BRD.csv", sheets=None):
    import shutil

    from reqverdict.project.draft import Project
    shutil.copytree(EXAMPLE, root, ignore=shutil.ignore_patterns("__pycache__", ".pytest_cache", ".reqverdict", "reports"))
    project = Project.create(root, Project.plan(root))
    if source:
        bring(project, root / source, sheets=sheets)
    return project


def bring(project, path, *, sheets=None, replaces=None, allow_rejected=False, columns=None):
    draft = project.draft()
    staged = import_file(path, name=path.name, sheets=sheets, columns=columns, saved_columns=draft.saved_columns(path.name))
    plan = draft.stage(staged, replaces=replaces)
    with project.store() as store:
        draft.apply(staged, plan, store.baseline(), allow_rejected=allow_rejected)
    return staged


def approve(project):
    from reqverdict.project import approvals
    approvals.approve_rules(project, ba().ui)
    return approvals.approve_plan(project, qa().ui)["baseline"]
