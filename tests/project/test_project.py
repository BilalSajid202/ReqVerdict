import json
import sqlite3
import subprocess
import sys

import pytest

from helpers import GOOD, Answers, approve, ba, bring, make_project, qa, row, xlsx
from reqverdict.core.errors import Cancelled, Incomplete, Internal, Invalid, RVError
from reqverdict.core.files import Excludes, FileLock, inside, walk
from reqverdict.project import approvals, policy
from reqverdict.project.draft import Project
from reqverdict.project.store import Store


def raises(code, call, *args, kind=RVError, **kw):
    with pytest.raises(kind) as caught:
        call(*args, **kw)
    assert caught.value.code == code, caught.value.message
    return caught.value


def test_reads_never_create_the_store(tmp_path, protected_home):
    project = make_project(tmp_path / "p", source=None)
    with project.store() as store:
        assert store.baseline() is None and store.runs() == []
    assert list(protected_home.iterdir()) == []


def test_approval_flow_issues_an_immutable_baseline(tmp_path):
    project = make_project(tmp_path / "p")
    raises("RULES_NOT_APPROVED", approvals.approve_plan, project, qa().ui)
    screen = ba()
    approvals.approve_rules(project, screen.ui)
    assert "Orders above USD 100.00" in screen.text and "R-02: 10001 <= amount_cents" in screen.text
    baseline = approvals.approve_plan(project, qa().ui)["baseline"]
    with project.store() as store:
        loaded = store.baseline()
        assert loaded["baseline_id"] == baseline and loaded["approvals"]["plan"]["reviewer"] == "Quinn"
        assert approvals.pending(project.draft(), store, loaded)["requirements"] == {}
        path = store.folder / "baselines" / f"{baseline}.json"
        path.write_text(path.read_text("utf-8").replace("10000", "15000"), "utf-8")
        raises("BASELINE_CORRUPT", store.baseline)


def test_agents_scripts_and_wrong_roles_cannot_approve(tmp_path):
    project = make_project(tmp_path / "p")
    good = ["Ana", "business-analyst", "fine", "@"]
    raises("AGENT_NOT_ALLOWED", approvals.approve_rules, project, Answers(*good, environment={"CLAUDECODE": "1"}).ui)
    raises("INTERACTIVE_REQUIRED", approvals.approve_rules, project, Answers(*good, interactive=False).ui)
    raises("WRONG_ROLE", approvals.approve_rules, project, Answers("Dev", "developer", "x", "@").ui)
    raises("NOT_CONFIRMED", approvals.approve_rules, project, ba("yes").ui)
    raises("CANCELLED", approvals.approve_rules, project, Answers("Ana").ui, kind=Cancelled)
    with project.store() as store:
        assert store.rows("SELECT * FROM approvals") == []


def test_rejection_withdraws_an_approval(tmp_path):
    project = make_project(tmp_path / "p")
    approvals.approve_rules(project, ba().ui)
    approvals.approve_rules(project, ba("reject").ui)
    raises("RULES_NOT_APPROVED", approvals.approve_plan, project, qa().ui)


def test_conflicting_rules_cannot_be_approved(tmp_path):
    project = make_project(tmp_path / "p", source=None)
    bring(project, xlsx(tmp_path / "p" / "b.xlsx", [row(), row("R-02", 10000, 1000000, "10% floor")]))
    raises("RULES_BLOCKED", approvals.approve_rules, project, ba().ui)


def test_changes_after_approval_are_pending(tmp_path):
    project = make_project(tmp_path / "p")
    baseline = approve(project)

    def pending():
        with project.store() as store:
            return approvals.pending(project.draft(), store, store.baseline())
    source = tmp_path / "p" / "BRD.csv"
    text = source.read_text("utf-8")
    source.write_text(text.replace("× 10 ", "× 20 "), "utf-8")
    bring(project, source)
    assert pending()["requirements"] == {"BR-004": ["RULES_CHANGED"]}
    assert project.draft().requirement("BR-004")["revision"] == 2
    lines = text.splitlines()
    source.write_text("\n".join([lines[0], lines[2], lines[1]]) + "\n", "utf-8")
    bring(project, source)
    assert pending()["requirements"] == {} and pending()["changes"]["moved"] == ["BR-004"]
    code = tmp_path / "p" / "services" / "discount.py"
    code.write_text(code.read_text().replace("# @requirement BR-004", "#"))
    assert pending()["requirements"] == {"BR-004": ["BINDING_CHANGED"]}
    with project.store() as store:
        assert store.baseline()["baseline_id"] == baseline


def test_import_scope_moves_and_deletions(tmp_path):
    project = make_project(tmp_path / "p", source="BRD.xlsx", sheets=["Discounts"])
    root = tmp_path / "p"
    bring(project, root / "BRD.xlsx", sheets=["Shipping"])
    assert [r["id"] for r in project.draft().requirements] == ["BR-004", "BR-005"]
    changed = xlsx(root / "v2.xlsx", [row("R-01", op=5), GOOD[1]])
    raises("DUPLICATE_ID", bring, project, changed)
    bring(project, changed, replaces="BRD.xlsx")
    assert [r["id"] for r in project.draft().requirements] == ["BR-004"]
    bad = xlsx(root / "v2.xlsx", [row(), row("R-02", 10001, 1000000, "10%")])
    raises("ROWS_REJECTED", bring, project, bad)


def test_changed_header_needs_a_new_mapping(tmp_path):
    project = make_project(tmp_path / "p", source=None)
    from helpers import HEADER
    header = ["Req", *HEADER[1:]]
    path = xlsx(tmp_path / "p" / "b.xlsx", header=header)
    bring(project, path, columns={"requirement_id": "Req"})
    bring(project, path)
    xlsx(path, header=["Reference", *HEADER[1:]])
    raises("HEADER_CHANGED", bring, project, path)
    bring(project, path, columns={"requirement_id": "Reference"})


def test_tampered_draft_is_validated(tmp_path):
    project = make_project(tmp_path / "p")
    path = tmp_path / "p" / ".reqverdict" / "requirements.json"
    data = json.loads(path.read_text("utf-8"))
    data["requirements"][0]["criteria"][0]["rows"][0]["expected"] = {"eval": "1"}
    path.write_text(json.dumps(data))
    raises("SCHEMA_VIOLATION", project.draft)


def test_concurrent_draft_edits_do_not_overwrite(tmp_path):
    project = make_project(tmp_path / "p")
    first, second = project.draft(), project.draft()
    first.data["exclusions"]["exclusions"].append({"requirement": "BR-004", "reason": "a"})
    first.save("exclusions")
    second.data["exclusions"]["exclusions"].append({"requirement": "BR-004", "reason": "b"})
    raises("DRAFT_CHANGED", second.save, "exclusions")


def test_store_is_keyed_by_root_and_kept_outside(tmp_path, monkeypatch):
    project = make_project(tmp_path / "p")
    copy = tmp_path / "q" / ".reqverdict"
    copy.mkdir(parents=True)
    (copy / "project.json").write_bytes((tmp_path / "p/.reqverdict/project.json").read_bytes())
    assert Project(tmp_path / "q").folder != project.folder
    monkeypatch.setenv("REQVERDICT_HOME", str(tmp_path / "p" / "x"))
    raises("INVALID_HOME", Project, tmp_path / "p")


def test_newer_and_corrupt_stores_are_refused_unchanged(tmp_path):
    folder = tmp_path / "s"
    Store(folder, write=True).close()
    db = sqlite3.connect(folder / "store.sqlite3")
    db.execute("PRAGMA user_version = 99")
    db.close()
    before = (folder / "store.sqlite3").read_bytes()
    raises("STORE_TOO_NEW", Store, folder, write=True)
    assert (folder / "store.sqlite3").read_bytes() == before
    (folder / "store.sqlite3").write_bytes(b"garbage" * 500)
    raises("STORE_CORRUPT", Store, folder, write=False, kind=Internal)


def test_upgrade_makes_a_backup_first(tmp_path, monkeypatch):
    from reqverdict.project import store as module
    folder = tmp_path / "s"
    Store(folder, write=True).close()
    monkeypatch.setattr(module, "SCHEMA_VERSION", 2)
    monkeypatch.setattr(module, "MIGRATIONS", {1: "CREATE TABLE extra (x);"})
    raises("STORE_OUTDATED", Store, folder, write=False)
    with Store(folder, write=True) as upgraded:
        assert upgraded.rows("SELECT * FROM extra") == [] and len(list((folder / "backups").iterdir())) == 1
    monkeypatch.setattr(module, "SCHEMA_VERSION", 3)
    monkeypatch.setattr(module, "MIGRATIONS", {2: "CREATE TABLE more (x); SYNTAX ERROR;"})
    raises("STORE_CORRUPT", Store, folder, write=True)
    db = sqlite3.connect(folder / "store.sqlite3")
    assert db.execute("PRAGMA user_version").fetchone()[0] == 2
    assert not db.execute("SELECT 1 FROM sqlite_master WHERE name = 'more'").fetchall()


@pytest.mark.parametrize("path", ["../x", "/x", "a/../../x", "C:/x", "a\\..\\..\\x", "con", "a/NUL.txt", "a:b", "x. ", "", "\\\\server\\share"])
def test_unsafe_paths(tmp_path, path):
    raises("UNSAFE_PATH", inside, tmp_path, path)


def test_links_are_refused(tmp_path):
    (tmp_path / "out").mkdir()
    (tmp_path / "p").mkdir()
    link = tmp_path / "p" / "l"
    if sys.platform == "win32":
        subprocess.run(["cmd", "/c", "mklink", "/J", str(link), str(tmp_path / "out")], check=True, capture_output=True)
    else:
        link.symlink_to(tmp_path / "out")
    raises("UNSAFE_LINK", walk, tmp_path / "p", Excludes([]))
    raises("UNSAFE_PATH", inside, tmp_path / "p", "l/x")
    assert walk(tmp_path / "p", Excludes(["l"])) == []


def test_excludes():
    rules = policy.excludes(policy.DEFAULT)
    assert all(rules.match(p) for p in ("a/__pycache__", "x.pyc", "reports", ".git", ".reqverdict"))
    assert not any(rules.match(p) for p in ("src/reports", "a.py", "reports.py"))


@pytest.mark.parametrize("change", [{"output_paths": ["."]}, {"output_paths": ["src"]}, {"exclude_paths": ["*.py"]}, {"exclude_paths": ["*"]},
                                    {"extra": 1}, {"max_evidence_age_hours": 0}, {"output_paths": ["../x"]}])
def test_unsafe_policies(change):
    with pytest.raises(Invalid):
        policy.check(policy.DEFAULT | change)


def test_lock_is_exclusive(tmp_path):
    with FileLock(tmp_path / "l"):
        assert not FileLock(tmp_path / "l").try_acquire()
    other = FileLock(tmp_path / "l")
    assert other.try_acquire()
    other.release()


def test_exclusion_needs_its_own_approval(tmp_path):
    project = make_project(tmp_path / "p", source="BRD.xlsx", sheets=["Discounts", "Shipping"])
    draft = project.draft()
    draft.data["exclusions"]["exclusions"].append({"requirement": "BR-005", "reason": "Not sold yet"})
    draft.save("exclusions")
    with project.store() as store:
        assert approvals.approved_exclusions(project.draft(), store) == []
    approvals.approve_exclusion(project, ba().ui, "BR-005")
    approve(project)
    with project.store() as store:
        baseline = store.baseline()
        assert baseline["exclusions"][0]["requirement"] == "BR-005" and {c["criterion"] for c in baseline["cases"]} == {"BR-004/AC-01"}
        assert approvals.pending(project.draft(), store, baseline)["requirements"] == {}
