import contextlib
import datetime as dt
import json
import pathlib
import sys
import threading
import time

import pytest

from helpers import Answers, approve, ba, bring, make_project, qa
from reqverdict.core.canonical import iso, utc_now
from reqverdict.core.errors import Cancelled, Internal, RVError
from reqverdict.evidence import records, retention
from reqverdict.evidence.evaluate import evaluate, exit_code, fingerprint, summary
from reqverdict.project.draft import Project
from reqverdict.runner import execute, profiles


def raises(code, call, *args, **kw):
    with pytest.raises(RVError) as caught:
        call(*args, **kw)
    assert caught.value.code == code, (caught.value.code, caught.value.message)
    return caught.value


def ready(tmp_path, *, tests=(), threshold=None, files=None, source="BRD.csv", sheets=None, policy=None):
    project = make_project(tmp_path / "p", source=source, sheets=sheets)
    for name, text in (files or {}).items():
        path = project.root / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text, encoding="utf-8")
    if threshold:
        fix(project, threshold)
    draft = project.draft()
    draft.data["bindings"]["bindings"] += [{"criterion": "BR-004/AC-01", "node_id": t} for t in tests]
    draft.data["policy"] = draft.policy | (policy or {})
    draft.save("bindings", "policy")
    approve(project)
    profiles.review(project, Answers("Quinn", "yes").ui, "local", None, sys.executable, None)
    return project


def fix(project, threshold=10000):
    path = project.root / "services" / "discount.py"
    path.write_text(path.read_text().replace("= 15000", f"= {threshold}").replace("= 10000", f"= {threshold}"))


def look(project, **kw):
    with project.store() as store:
        return evaluate(project, store, **kw)


def go(project, **kw):
    return execute.run(project, "local", **kw)


def codes(evaluation):
    return evaluation["codes"]


SMALL, LARGE = "tests/test_discount.py::test_small_order_has_no_discount", "tests/test_discount.py::test_large_order_gets_ten_percent"


def test_faulty_threshold_is_found_and_the_fix_verifies(tmp_path):
    project = ready(tmp_path, tests=[SMALL, LARGE])
    assert (look(project)["requirements"][0]["state"], codes(look(project))) == ("UNTESTED", ["UNTESTED"])
    result = go(project)
    assert result["exit_code"] == 1 and result["trust"] == "local"
    evaluation = look(project)
    assert (evaluation["verdict"], evaluation["critical_failures"], exit_code(evaluation)) == ("FAILED", ["BR-004"], 1)
    failed = {c["input"]["amount_cents"]: c for c in evaluation["requirements"][0]["criteria"][0]["cases"] if c["status"] == "fail"}
    assert set(failed) == {10001, 10002} and failed[10001]["expected"]["value"] == 1000 and failed[10001]["observed"]["value"] == 0
    assert failed[10001]["rules"] == ["R-02"]
    fix(project)
    assert codes(look(project)) == ["CONTENT_CHANGED"] and look(project)["requirements"][0]["reasons"][0]["files"] == ["services/discount.py"]
    assert go(project)["exit_code"] == 0
    for kind in (False, True):
        assert look(project, release=kind)["verdict"] == "PASSED"
    assert summary(look(project)) == {"schema_version": 1, "operation": "verify", "scope": "baseline", "verdict": "PASSED", "applicable": 1, "verified": 1,
                                      "failed": 0, "unresolved": 0, "codes": []}


def test_every_kind_of_change_makes_evidence_stale(tmp_path, monkeypatch):
    project = ready(tmp_path, threshold=10000)
    go(project)
    assert look(project)["verdict"] == "PASSED"
    for name in ("requirements.txt", "services/new_untracked.py"):
        (project.root / name).write_text("x = 1\n")
        assert codes(look(project)) == ["CONTENT_CHANGED"]
        (project.root / name).unlink()
        assert look(project)["verdict"] == "PASSED"
    (project.root / "reports").mkdir()
    (project.root / "reports" / "out.txt").write_text("ignored")
    assert look(project)["verdict"] == "PASSED"
    assert codes(look(project, now=utc_now() + dt.timedelta(hours=25))) == ["EXPIRED"]
    assert codes(look(project, now=utc_now() - dt.timedelta(hours=1))) == ["EXPIRED"]
    from reqverdict.runner import environment, identity
    with monkeypatch.context() as patch:
        patch.setattr(environment, "installed", lambda *a: ["changed"])
        assert codes(look(project)) == ["DEPENDENCIES_CHANGED"]
    with monkeypatch.context() as patch:
        patch.setattr(identity, "runner_identity", lambda: "other")
        assert codes(look(project)) == ["RUNNER_CHANGED"]
    target = project.root / "services" / "shipping.py"
    data = target.read_bytes()
    target.unlink()
    assert codes(look(project)) == ["CONTENT_CHANGED"]
    target.write_bytes(data)
    draft = project.draft()
    draft.data["policy"] = draft.policy | {"max_evidence_age_hours": 48}
    draft.save("policy")
    assert codes(look(project)) == ["POLICY_CHANGED"]


def test_new_baseline_revokes_old_evidence_and_keeps_history(tmp_path):
    project = ready(tmp_path, threshold=10000)
    go(project)
    path = project.root / "BRD.csv"
    path.write_text(path.read_text("utf-8").replace("critical", "high"), "utf-8")
    bring(project, path)
    assert set(codes(look(project))) == {"RULES_CHANGED", "CONTENT_CHANGED"} and look(project)["requirements"][0]["state"] == "REVIEW"
    approve(project)
    assert "BASELINE_CHANGED" in codes(look(project)) and look(project)["requirements"][0]["state"] == "STALE"


def test_interrupted_newer_run_supersedes_a_pass(tmp_path, monkeypatch):
    project = ready(tmp_path, threshold=10000)
    go(project)
    cancel = threading.Event()
    cancel.set()
    with pytest.raises(Cancelled):
        go(project, cancel=cancel)
    assert codes(look(project)) == ["INTERRUPTED"]
    go(project)
    assert look(project)["verdict"] == "PASSED"

    class Crash(BaseException):
        pass

    def boom(*a, **k):
        raise Crash
    for target, name in ((execute.Store, "finish_run"), (execute, "_snapshot")):  # As if the process died before completion, or while copying.
        with monkeypatch.context() as patch:
            patch.setattr(target, name, boom)
            patch.setattr(execute, "_remove", lambda folder: None)
            with pytest.raises(Crash):
                go(project)
        assert codes(look(project)) == ["INTERRUPTED"] and list((project.folder / "runs").iterdir())
        go(project)
        assert look(project)["verdict"] == "PASSED" and not list((project.folder / "runs").iterdir())  # The leftover copy is gone.


def test_partial_run_cannot_release(tmp_path):
    project = ready(tmp_path, threshold=10000, source="BRD.xlsx", sheets=["Discounts", "Shipping"],
                    files={"services/shipping.py": "# @requirement BR-005\ndef shipping_fee(tier, express):\n    return 0 if tier == 'GOLD' else 1500 if express else 500\n"})
    assert go(project, wanted=["BR-004"])["full"] is False
    evaluation = look(project, release=True)
    assert [r["state"] for r in evaluation["requirements"]] == ["VERIFIED", "UNTESTED"] and "PARTIAL_SCOPE" in codes(evaluation)
    go(project, wanted=["BR-005/AC-01"])
    evaluation = look(project, release=True)
    assert evaluation["verified"] == 2 and evaluation["verdict"] == "INCOMPLETE" and codes(evaluation) == ["PARTIAL_SCOPE"]
    go(project)
    assert look(project, release=True)["verdict"] == "PASSED"
    raises("UNKNOWN_CRITERION", go, project, wanted=["BR-9"])
    assert look(project, select=["BR-005"])["applicable"] == 1


def test_an_edited_package_is_noticed(tmp_path):
    from reqverdict.runner import environment
    site = tmp_path / "site-packages"
    (site / "lib" / "sub").mkdir(parents=True)
    module = site / "lib" / "sub" / "a.py"
    module.write_text("x = 1\n")
    before = environment.installed([str(site)], lambda path: False)
    (site / "lib" / "__pycache__").mkdir()
    (site / "lib" / "__pycache__" / "a.pyc").write_text("cache")
    assert environment.installed([str(site)], lambda path: False) == before
    module.write_text("x = 10\n")
    assert environment.installed([str(site)], lambda path: False) != before
    assert environment.installed([str(site)], lambda path: True) == []


def test_a_long_history_stays_fast(tmp_path):
    """An evaluation reads the runs that matter, not every stored observation."""
    import sqlite3
    import time
    project = ready(tmp_path, threshold=10000)
    go(project)
    with contextlib.closing(sqlite3.connect(project.folder / "store.sqlite3")) as db, db:
        row = list(db.execute("SELECT * FROM runs").fetchone())
        names = [c[1] for c in db.execute("PRAGMA table_info(runs)")]
        at = {n: names.index(n) for n in names}
        for n in range(400):
            old = list(row)
            old[at["seq"]], old[at["id"]], old[at["identity_digest"]] = -n - 1, f"RUN-old{n}", f"other{n}"
            db.execute(f"INSERT INTO runs VALUES ({','.join('?' * len(old))})", old)
            db.executemany("INSERT INTO observations VALUES (?, 'case', 'b', ?, 'BR-004/AC-01', 'pass', NULL, NULL, 1)", [(f"RUN-old{n}", f"C-{i}") for i in range(500)])
    start = time.perf_counter()
    assert look(project, release=True)["verdict"] == "PASSED"
    assert time.perf_counter() - start < 2


def test_flaky_code_is_unstable_until_reviewed(tmp_path):
    marker = tmp_path / "flip"
    project = ready(tmp_path, files={"services/discount.py": f"""
import pathlib
# @requirement BR-004
def calculate_discount(amount_cents):
    if pathlib.Path({str(marker)!r}).exists() and amount_cents == 5000: return 7
    return amount_cents * 10 // 100 if amount_cents > 10000 else 0
"""})
    marker.write_text("x")
    go(project)
    assert look(project)["verdict"] == "FAILED"
    marker.unlink()
    go(project)
    evaluation = look(project)
    assert evaluation["requirements"][0]["state"] == "REVIEW" and codes(evaluation) == ["UNSTABLE"]
    records.approve_finding(project, Answers("Quinn", "qa-reviewer", "known cause", "@").ui, evaluation["findings"][0])
    assert look(project)["verdict"] == "PASSED"
    marker.write_text("x")
    go(project)
    assert look(project)["requirements"][0]["state"] == "REVIEW"


@pytest.mark.parametrize("source, status, code", [
    ("import os\ndef calculate_discount(amount_cents): os._exit(0)", "error", "TERMINATED"),
    ("import sys\ndef calculate_discount(amount_cents): sys.exit(0)", "fail", "UNEXPECTED_EXCEPTION"),
    ("import nope\ndef calculate_discount(amount_cents): return 0", "error", "IMPORT_FAILED"),
    ("def calculate_discount(amount_cents): return float(amount_cents // 10 if amount_cents > 10000 else 0)", "fail", "TYPE_MISMATCH"),
    ("def calculate_discount(amount_cents): return False if amount_cents <= 10000 else amount_cents // 10", "fail", "TYPE_MISMATCH"),
    ("def calculate_discount(amount_cents): return None", "fail", "TYPE_MISMATCH"),
    ("def deco(f):\n    return lambda: 0\n@deco\ndef calculate_discount(amount_cents): return 0", "error", "INTERFACE_MISMATCH"),
    ("def calculate_discount(amount_cents):\n    print('PASSED 100%')\n    return -1", "fail", "VALUE_MISMATCH"),
])
def test_hostile_or_broken_code_never_passes(tmp_path, source, status, code):
    lines = source.replace("def calculate_discount", "# @requirement BR-004\ndef calculate_discount") if "@deco" not in source else source.replace("@deco", "# @requirement BR-004\n@deco")
    project = ready(tmp_path, files={"services/discount.py": lines + "\n"})
    go(project)
    evaluation = look(project)
    first = evaluation["requirements"][0]["criteria"][0]["cases"][0]
    assert (first["status"], first["code"]) == (status, code)
    assert evaluation["verdict"] != "PASSED"


def test_forged_records_are_rejected(tmp_path):
    project = ready(tmp_path, files={"services/discount.py": """
import json, sys
# @requirement BR-004
def calculate_discount(amount_cents):
    job = json.load(open(sys.argv[1]))
    open(job["output"], "a").write('{"t": "end", "n": "guess"}\\n')
    return 0
"""})
    raises("RUNNER_OUTPUT_INVALID", go, project)
    assert codes(look(project)) == ["INTERRUPTED"]


def test_runner_never_sees_expected_values_or_host_secrets(tmp_path, monkeypatch):
    monkeypatch.setenv("OPENAI_API_KEY", "sk-secret")
    dump = tmp_path / "seen.json"
    project = ready(tmp_path, files={"services/discount.py": f"""
import json, os, sys
open({str(dump)!r}, 'w').write(json.dumps([open(sys.argv[1]).read(), dict(os.environ)]))
# @requirement BR-004
def calculate_discount(amount_cents): return 0
"""})
    go(project)
    job, environment = json.loads(dump.read_text())
    assert "expected" not in job and "OPENAI_API_KEY" not in environment and "sk-secret" not in dump.read_text()


def test_self_modifying_project_is_discarded(tmp_path):
    project = ready(tmp_path, files={"services/discount.py": """
import pathlib
# @requirement BR-004
def calculate_discount(amount_cents):
    pathlib.Path(__file__).write_text('changed')
    return 0
"""})
    before = (project.root / "services/discount.py").read_text()
    raises("SNAPSHOT_MODIFIED", go, project)
    assert (project.root / "services/discount.py").read_text() == before


def test_timeout_and_cancellation_stop_only_owned_children(tmp_path):
    import subprocess
    bystander = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(60)"])
    try:
        pid_file = tmp_path / "pid"
        project = ready(tmp_path, policy={"test_timeout_seconds": 1}, files={"services/discount.py": f"""
import subprocess, sys, time
# @requirement BR-004
def calculate_discount(amount_cents):
    if amount_cents == 10001:
        child = subprocess.Popen([sys.executable, '-c', 'import time; time.sleep(60)'])
        open({str(pid_file)!r}, 'w').write(str(child.pid))
        time.sleep(60)
    return 0
"""})
        started = time.monotonic()
        result = go(project)
        assert time.monotonic() - started < 15
        assert result["counts"]["timeout"] == 1 and result["counts"]["not_run"] > 0 and result["counts"]["pass"] > 0
        assert "TIMEOUT" in codes(look(project)) and look(project)["requirements"][0]["state"] == "PARTIAL"
        time.sleep(0.5)
        assert not _alive(int(pid_file.read_text())) and bystander.poll() is None
        cancel = threading.Event()
        threading.Timer(0.6, cancel.set).start()
        started = time.monotonic()
        with pytest.raises(Cancelled):
            go(project, cancel=cancel)
        assert time.monotonic() - started < 5
    finally:
        bystander.kill()


def _alive(pid):
    import subprocess
    if sys.platform == "win32":
        return str(pid) in subprocess.run(["tasklist", "/FI", f"PID eq {pid}"], capture_output=True, text=True).stdout
    try:
        return pathlib.Path(f"/proc/{pid}/stat").read_text().split()[2] != "Z"
    except FileNotFoundError:
        return False


def edit_tests(project, old, new):
    path = project.root / "tests" / "test_discount.py"
    path.write_text(path.read_text().replace(old, new))


@pytest.mark.parametrize("old, new, state, wanted", [
    ("assert calculate_discount(20000) == 2000", "assert calculate_discount(20000) >= 0", "REVIEW", "TEST_WEAKENED"),
    ("def test_large", "import pytest\n@pytest.mark.skip\ndef test_large", "REVIEW", "SKIPPED"),
    ("def test_large", "import pytest\n@pytest.mark.xfail\ndef test_large", "REVIEW", "UNEXPECTED_PASS"),
    ("def test_large_order_gets_ten_percent()", "def test_large_order_gets_ten_percent(missing)", "REVIEW", "FIXTURE_ERROR"),
    ("def test_large", "def check_large", "REVIEW", "NOT_COLLECTED"),
    ("calculate_discount(20000) == 2000", "calculate_discount(20000) == 1", "FAILED", "TEST_FAILED"),
])
def test_changed_tests_never_pass_silently(tmp_path, old, new, state, wanted):
    project = ready(tmp_path, threshold=10000, tests=[SMALL, LARGE])
    go(project)
    assert look(project)["verdict"] == "PASSED"
    edit_tests(project, old, new)
    go(project)
    evaluation = look(project)
    assert evaluation["requirements"][0]["state"] == state and wanted in codes(evaluation), codes(evaluation)


def test_old_suite_fails_while_replacement_passes(tmp_path):
    project = ready(tmp_path, tests=[LARGE], files={"services/discount.py": """
# @requirement BR-004
def calculate_discount(amount_cents):
    return 2001 if amount_cents == 20000 else amount_cents // 10 if amount_cents > 10000 else 0
"""})
    edit_tests(project, "== 2000", "== 2001")
    go(project)
    evaluation = look(project)
    (item,) = evaluation["requirements"][0]["criteria"][0]["tests"]
    assert (item["status"], item["original"]) == ("pass", "fail")
    assert codes(evaluation) == ["TEST_WEAKENED", "OLD_SUITE_DIFFERS"] and evaluation["requirements"][0]["state"] == "REVIEW"
    for finding in evaluation["findings"]:
        records.approve_finding(project, Answers("Quinn", "qa-reviewer", "BRD changed", "@").ui, finding)
    assert look(project)["verdict"] == "PASSED"


def test_narrowed_discovery_and_new_conftest(tmp_path):
    project = ready(tmp_path, threshold=10000, tests=[SMALL, LARGE])
    (project.root / "pytest.ini").write_text("[pytest]\naddopts = -k small\n")
    go(project)
    evaluation = look(project)
    assert {"TEST_WEAKENED", "NOT_COLLECTED"} <= set(codes(evaluation))
    (project.root / "pytest.ini").unlink()
    (project.root / "conftest.py").write_text("""
import pytest
@pytest.hookimpl(hookwrapper=True)
def pytest_runtest_makereport(item, call):
    out = yield
    out.get_result().outcome = 'passed'
""")
    edit_tests(project, "== 2000", "== 3")
    go(project)
    assert "TEST_FAILED" in codes(look(project)) and "TEST_WEAKENED" in codes(look(project))


def manual_project(tmp_path):
    project = make_project(tmp_path / "p", source=None)
    (project.root / "m.md").write_text("## BR-007 Layout\n\nPriority: high\n\nThe invoice layout is approved.\n\nAcceptance criteria:\n- AC-01 (manual): Finance approves the layout\n")
    bring(project, project.root / "m.md")
    approve(project)
    return project


def check(project, outcome="pass", hours=1, key="BR-007/AC-01", **kw):
    return records.record_manual(project, Answers("Quinn", "qa-reviewer", "yes").ui, key, outcome, "Looked at it", iso(utc_now() + dt.timedelta(hours=hours)), **kw)


def test_manual_evidence_expires_and_is_reported_separately(tmp_path):
    project = manual_project(tmp_path)
    assert look(project)["requirements"][0]["state"] == "UNTESTED"
    check(project)
    evaluation = look(project, release=True)
    assert evaluation["verdict"] == "PASSED" and evaluation["metrics"]["manual"]["numerator"] == 1 and evaluation["metrics"]["mapped"]["percent"] is None
    assert codes(look(project, now=utc_now() + dt.timedelta(hours=2))) == ["EXPIRED"]
    (project.root / "services/shipping.py").write_text("x = 1")
    assert codes(look(project)) == ["CONTENT_CHANGED"]
    check(project, "fail")
    assert look(project)["verdict"] == "FAILED"
    raises("INVALID_EXPIRY", check, project, hours=-1)
    raises("UNKNOWN_CRITERION", check, project, key="BR-1/AC-01")


def test_manual_cannot_replace_automated(tmp_path):
    project = ready(tmp_path)
    raises("NOT_MANUAL", check, project, key="BR-004/AC-01")


def test_empty_and_unapproved_scopes_never_pass(tmp_path):
    project = make_project(tmp_path / "p", source=None)
    evaluation = look(project, release=True)
    assert (evaluation["verdict"], evaluation["applicable"], codes(evaluation), exit_code(evaluation)) == ("INCOMPLETE", 0, ["EMPTY_SCOPE"], 3)
    assert evaluation["metrics"]["verified"]["percent"] is None
    bring(project, project.root / "BRD.csv")
    assert codes(look(project)) == ["NO_BASELINE"]
    raises("PROFILE_NOT_REVIEWED", go, project)
    profiles.review(project, Answers("Q", "yes").ui, "local", None, sys.executable, None)
    raises("NO_BASELINE", go, project)


def test_isolation_policy_refuses_the_local_runner(tmp_path):
    project = ready(tmp_path, policy={"require_isolation": True})
    raises("ISOLATION_REQUIRED", go, project)


def test_trust_policy_blocks_release_only(tmp_path):
    project = ready(tmp_path, threshold=10000, policy={"required_trust": "reviewed-runner"})
    go(project)
    assert look(project)["verdict"] == "PASSED"
    assert codes(look(project, release=True)) == ["TRUST_LEVEL"] and look(project, release=True)["verdict"] == "INCOMPLETE"


def test_ten_runs_repeat_exactly(tmp_path):
    project = ready(tmp_path, tests=[SMALL, LARGE])
    prints = set()
    for _ in range(10):
        go(project)
        prints.add(fingerprint(look(project)))
    assert len(prints) == 1


def test_simultaneous_runs_are_refused(tmp_path):
    project = ready(tmp_path)
    with project.store(write=True) as store, store.run_lock():
        assert raises("RUN_IN_PROGRESS", go, project).exit_code == 4


def test_corrupt_evidence_is_an_error_not_a_pass(tmp_path):
    project = ready(tmp_path)
    go(project)
    with project.store(write=True) as store, store.transaction() as db:
        db.execute("UPDATE observations SET status = 'pass', code = NULL")
    with pytest.raises(Internal) as caught:
        look(project)
    assert caught.value.code == "EVIDENCE_CORRUPT"


def test_purge_backup_and_restore(tmp_path):
    project = ready(tmp_path, threshold=10000)
    go(project)
    kept = go(project)["run"]
    records.record_decision(project, Answers("Rae", "release-manager", "release", "all good").ui, look(project, release=True))
    archive = tmp_path / "b.zip"
    retention.backup(project, archive)
    later = utc_now() + dt.timedelta(days=91)
    with project.store() as store:
        plan = retention.purge_plan(project, store, later)
    assert len(plan["runs"]) == 1 and plan["protected"] == [kept]
    retention.purge(project, Answers("yes").ui, later)
    with project.store() as store:
        assert [r["id"] for r in store.runs()] == [kept]
    assert retention.restore(project, Answers("yes").ui, archive)["runs"] == 2
    assert look(project)["verdict"] == "PASSED"
    archive.write_bytes(archive.read_bytes()[:-200])
    raises("BACKUP_CORRUPT", retention.restore, project, Answers("yes").ui, archive)
    raises("UNAPPROVED_PATH", retention.backup, project, project.root / "b.zip")


def test_purge_never_exposes_an_older_pass(tmp_path):
    """A run that can still count stays, even when the retention time is shorter than the accepted evidence age."""
    project = ready(tmp_path, threshold=10000, policy={"retention_days": 1, "max_evidence_age_hours": 240})
    go(project)
    with project.store() as store:
        assert retention.purge_plan(project, store, utc_now() + dt.timedelta(days=9))["runs"] == []
        assert len(retention.purge_plan(project, store, utc_now() + dt.timedelta(days=11))["runs"]) == 1


def test_removed_requirement_keeps_its_failure_history(tmp_path):
    project = ready(tmp_path, source="BRD.xlsx", sheets=["Discounts", "Shipping"])
    go(project)
    draft = project.draft()
    draft.data["requirements"]["requirements"] = [r for r in draft.requirements if r["id"] != "BR-004"]
    draft.save("requirements")
    evaluation = look(project)
    assert next(r for r in evaluation["requirements"] if r["id"] == "BR-004")["state"] == "FAILED"
    assert "DELETION_PENDING" in codes(evaluation)
    approve(project)
    assert look(project)["removed"][0]["last_result"] == "failed"


def test_excluded_requirement_leaves_the_scope(tmp_path):
    from reqverdict.project import approvals
    project = make_project(tmp_path / "p", source="BRD.xlsx", sheets=["Discounts", "Shipping"])
    draft = project.draft()
    draft.data["exclusions"]["exclusions"].append({"requirement": "BR-005", "reason": "Not sold"})
    draft.save("exclusions")
    approvals.approve_exclusion(project, ba().ui, "BR-005")
    approve(project)
    evaluation = look(project)
    assert evaluation["applicable"] == 1 and evaluation["excluded"][0]["requirement"] == "BR-005"
    draft = project.draft()
    draft.exclusions.clear()
    draft.save("exclusions")
    evaluation = look(project)
    assert evaluation["applicable"] == 2 and "EXCLUSION_PENDING" in codes(evaluation)


def test_diagnostics_contain_no_project_content(tmp_path):
    project = ready(tmp_path)
    go(project)
    text = json.dumps(retention.diagnostics(Project(project.root), {"supported": False}))
    for secret in ("BR-004", "Orders", "discount", str(tmp_path), project.config["project_id"], "10001", "Quinn"):
        assert secret not in text
