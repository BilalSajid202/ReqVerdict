import csv
import io
import json
import re
import shutil
import subprocess
import sys

import jsonschema
import pytest
from openpyxl import load_workbook

from helpers import EXAMPLE, GOOD, Answers, ba, qa, row, xlsx
from reqverdict.core import schema
from reqverdict.interfaces.cli import main


class Shell:
    def __init__(self, root, capsys, monkeypatch):
        self.root, self.capsys = root, capsys
        monkeypatch.chdir(root)

    def __call__(self, *argv, ui=None):
        self.capsys.readouterr()
        code = main(list(argv), (ui or Answers(interactive=False)).ui)
        self.out, self.err = self.capsys.readouterr()
        return code

    def json(self, *argv, ui=None):
        code = self(*argv, "--format", "json", ui=ui)
        lines = self.out.splitlines()
        assert len(lines) == 1, self.out
        return code, json.loads(lines[0])


@pytest.fixture
def shell(tmp_path, capsys, monkeypatch):
    root = tmp_path / "p"
    shutil.copytree(EXAMPLE, root, ignore=shutil.ignore_patterns("__pycache__"))
    return Shell(root, capsys, monkeypatch)


def approve(shell):
    assert shell("approve", "rules", ui=ba()) == 0 and shell("approve", "plan", ui=qa()) == 0, shell.err


def pilot(shell, *extra):
    assert shell("init", "--yes") == 0
    assert shell("import", "./BRD.xlsx", "--sheet", "Discounts", *extra, "--yes") == 0
    assert shell("map", "BR-004", "--symbol", "services.discount:calculate_discount") == 0
    approve(shell)
    assert shell("profile", "review", "local", "--python", sys.executable, ui=Answers("Quinn", "yes")) == 0


def test_documented_workflow(shell):
    """Section 7.1, from init to release check, with the defect, its fix and all reports."""
    assert shell("init") == 3 and not (shell.root / ".reqverdict").exists()
    pilot(shell)
    assert shell("analyze") == 0 and shell("cases", "--preview") == 0
    assert "10001" in shell.out and not (shell.root / "tests/reqverdict_generated").exists()
    assert shell("run", "--profile", "local") == 1
    assert shell("verify") == 1
    for part in ("BR-004", "R-02", "Discounts!3", '{"amount_cents":10001}', "expected 1000, observed 0"):
        assert part in shell.out
    code, result = shell.json("verify", "--summary-only")
    assert code == 1 and result == {"schema_version": 1, "operation": "verify", "scope": "baseline", "verdict": "FAILED", "applicable": 1, "verified": 0,
                                    "failed": 1, "unresolved": 0, "codes": ["RULE_MISMATCH"]}
    source = (shell.root / "BRD.xlsx").read_bytes()
    assert shell("report", "--format", "xlsx", "--out", "./reports/rtm.xlsx") == 0
    assert shell.json("release-check")[0] == 1
    path = shell.root / "services/discount.py"
    path.write_text(path.read_text().replace("15000", "10000"))
    assert shell("verify") == 3 and "STALE" in shell.out and "HISTORICAL" in shell.out
    assert shell("run", "--profile", "local") == 0
    code, result = shell.json("release-check")
    assert code == 0 and result["verdict"] == "PASSED"
    assert (shell.root / "BRD.xlsx").read_bytes() == source
    assert shell("history") == 0 and shell("status") == 0 and shell("index") == 0


def test_machine_output_on_errors(shell):
    code, result = shell.json("verify")
    assert code == 2 and result["error"]["code"] == "NOT_A_PROJECT"
    code, result = shell.json("verify", "--summary-only")
    assert (code, result["verdict"], result["codes"]) == (2, "INVALID", ["INVALID_INPUT"])
    code, result = shell.json("nonsense")
    assert code == 2 and result["error"]["code"] == "INVALID_COMMAND"
    pilot(shell)
    from reqverdict.project.draft import Project
    db = Project(shell.root).folder / "store.sqlite3"
    db.write_bytes(b"junk" * 1000)
    code, result = shell.json("verify", "--summary-only")
    assert (code, result["verdict"]) == (4, "ERROR")


def test_summaries_match_the_schema_and_leak_nothing(shell):
    contract = schema.load("summary.v1")
    from reqverdict.evidence.codes import CODES
    assert set(CODES) <= set(contract["properties"]["codes"]["items"]["enum"])
    pilot(shell)
    for command in ("verify", "release-check"):
        shell.json(command, "--summary-only")
        jsonschema.validate(json.loads(shell.out), contract)
        text = shell.out + shell.err
        assert len(shell.out) < 4096 and not re.search(r"BR-004|discount|Orders|10001|services", text)


def test_reads_change_nothing(shell):
    pilot(shell)
    shell("run", "--profile", "local")
    from reqverdict.core.files import Excludes, hash_file, walk
    from reqverdict.project.store import home

    def state():
        return {str(b / p): hash_file(b / p) for b in (shell.root, home()) for p in walk(b, Excludes(["__pycache__"])) if not p.endswith(".lock")}
    before = state()
    for argv in (["verify"], ["release-check"], ["analyze"], ["cases"], ["index"], ["status"], ["history"], ["integrity"], ["map", "--suggest"],
                 ["import", "BRD.csv", "--preview"], ["profile", "list"], ["store", "purge", "--preview"], ["diagnostics"], ["init"]):
        shell(*argv)
    assert state() == before


def test_every_command_has_help(shell):
    from reqverdict.interfaces.cli import build_parser
    names = next(a for a in build_parser()._actions if a.dest == "command").choices
    for name in names:
        with pytest.raises(SystemExit) as caught:
            main([name, "--help"])
        assert caught.value.code == 0
    assert "--yes" not in names["approve"].format_help()


def test_approval_has_no_unattended_path(shell):
    shell("init", "--yes")
    shell("import", "BRD.csv", "--yes")
    assert shell("approve", "rules") == 3 and "INTERACTIVE_REQUIRED" in shell.err
    result = subprocess.run([sys.executable, "-m", "reqverdict", "approve", "rules"], input="Ana\nbusiness-analyst\nok\napprove\n", text=True, capture_output=True)
    assert result.returncode == 3 and "approve" not in result.stdout
    assert shell("approve", "rules", "--yes") == 2


def cells(shell, kind, *extra):
    suffix = {"markdown": "md"}.get(kind, kind)
    out = f"reports/r{len(extra)}.{suffix}"
    assert shell("report", "--format", kind, "--out", out, *extra, ui=Answers("yes")) == 0, shell.err
    return (shell.root / out).read_bytes()


def test_five_exports_agree_and_mask_values(shell):
    pilot(shell)
    shell("run", "--profile", "local")
    book = load_workbook(io.BytesIO(cells(shell, "xlsx")))
    from_xlsx = [(r[0], r[4]) for r in book["Requirements"].iter_rows(min_row=2, values_only=True)]
    data = json.loads(cells(shell, "json"))
    text = cells(shell, "csv").decode("utf-8-sig")
    from_csv = [(r[1], r[5]) for r in csv.reader(io.StringIO(text)) if r and r[0] == "Requirements"]
    page, plain = cells(shell, "html").decode(), cells(shell, "markdown").decode()
    assert from_xlsx == from_csv == [(r["requirement"], r["state"]) for r in data["requirements"]] == [("BR-004", "FAILED")]
    assert '<th scope="row">BR-004</th>' in page and "<td>FAILED</td>" in page and "| BR-004 |" in plain and "| FAILED |" in plain
    assert "<script" not in page and "http://" not in page and "https://" not in page
    for body in (text, page, plain, json.dumps(data)):
        assert "(masked)" in body.replace("\\", "") and "amount_cents = 10001" not in body
    assert "Discounts!3" in text
    shown = json.loads(cells(shell, "json", "--include-values"))
    failed = [c for c in shown["cases"] if c["status"] == "fail"]
    assert {(c["input"], c["expected"], c["observed"]) for c in failed} == {("amount_cents = 10001", 1000, 0), ("amount_cents = 10002", 1000, 0)}
    assert shell("report", "--format", "json", "--out", "reports/z.json", "--include-values") == 3
    assert shell("verify") == 1  # Exports did not make the evidence stale.


@pytest.mark.parametrize("out, code", [("rtm.xlsx", "UNAPPROVED_PATH"), ("../rtm.xlsx", "UNAPPROVED_PATH"), ("reports/../BRD.xlsx", "UNAPPROVED_PATH"),
                                       ("reports/a.csv", "WRONG_EXTENSION"), ("reports", "UNAPPROVED_PATH")])
def test_unapproved_export_paths(shell, out, code):
    pilot(shell)
    before = (shell.root / "BRD.xlsx").read_bytes()
    assert shell("report", "--format", "xlsx", "--out", out, "--force") == 2 and code in shell.err
    assert (shell.root / "BRD.xlsx").read_bytes() == before


def test_formula_text_and_markup_are_neutralized(shell):
    shell("init", "--yes")
    evil = '=HYPERLINK("http://x")<script>alert(1)</script>|\u202e'
    xlsx(shell.root / "e.xlsx", [row(requirement_text="+" + evil[1:]), row("R-02", 10001, 1000000, "10% floor", requirement_text="+" + evil[1:])])
    assert shell("import", "e.xlsx", "--yes") == 0, shell.err
    approve(shell)
    book = load_workbook(io.BytesIO(cells(shell, "xlsx")))
    for sheet in book:
        for line in sheet.iter_rows():
            for cell in line:
                assert cell.data_type != "f"
                if isinstance(cell.value, str):
                    assert cell.value[:1] not in "=+-@" or cell.value == ""
    assert "'+HYPERLINK" in cells(shell, "csv").decode("utf-8-sig")
    page = cells(shell, "html").decode()
    assert "<script>" not in page and "&lt;script&gt;" in page and "\u202e" not in page


def test_import_preview_and_rejections(shell):
    shell("init", "--yes")
    xlsx(shell.root / "bad.xlsx", [GOOD[0], row("R-02", 10001, 1000000, "=A1")])
    code, result = shell.json("import", "bad.xlsx", "--preview")
    assert code == 0 and result["staged"]["accepted"] == 1 and result["staged"]["rejected"][0]["code"] == "FORMULA_REJECTED" and not result["applied"]
    assert shell("import", "bad.xlsx", "--yes") == 2 and "ROWS_REJECTED" in shell.err
    assert shell("import", "bad.xlsx", "--yes", "--allow-rejected") == 0
    assert shell("analyze") == 3 and "GAP" in shell.out


def test_consolidate_command(shell):
    shell("init", "--yes")
    xlsx(shell.root / "r.xlsx", [row(high=10000), row("R-03", 5000, 10000), GOOD[1]])
    shell("import", "r.xlsx", "--yes")
    assert shell("analyze") == 3 and "REDUNDANT" in shell.out
    assert shell("consolidate", "BR-004/AC-01", "R-01", "R-03", "--yes") == 0
    assert shell("analyze") == 0


def test_generated_tests_run_under_pytest(shell):
    pilot(shell)
    assert shell("cases", "--write") == 3
    assert shell("cases", "--write", "--yes") == 0
    result = subprocess.run([sys.executable, "-m", "pytest", "-q", "-p", "no:cacheprovider", "tests/reqverdict_generated"], capture_output=True, text=True,
                            cwd=shell.root)
    assert "2 failed" in result.stdout and "10001" not in result.stderr


def test_exclusion_commands(shell):
    shell("init", "--yes")
    shell("import", "BRD.xlsx", "--sheet", "Discounts", "--sheet", "Shipping", "--yes")
    assert shell("exclude", "BR-005") == 2
    assert shell("exclude", "BR-005", "--reason", "Not sold") == 0
    assert shell("approve", "exclusion", "BR-005", ui=ba()) == 0
    approve(shell)
    assert shell("verify") == 3 and "EXCLUDED  BR-005" in shell.out


def test_unexpected_errors_are_code_4_without_details(shell, monkeypatch):
    from reqverdict.interfaces import cli

    def boom(*a, **k):
        raise RuntimeError("secret customer data")
    monkeypatch.setattr(cli, "evaluate", boom)
    shell("init", "--yes")
    assert shell("verify") == 4 and "secret" not in shell.err
