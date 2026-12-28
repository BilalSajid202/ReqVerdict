import json
import shutil
import subprocess
import sys

import pytest

from helpers import Answers, approve, make_project
from reqverdict.core.errors import Internal
from reqverdict.evidence.evaluate import evaluate
from reqverdict.runner import execute, profiles
from reqverdict.runner.judge import judge

INT = {"type": "integer", "value": 10}


@pytest.mark.parametrize("expected, observed, tolerance, status", [
    (INT, INT, None, "pass"), (INT, {"type": "boolean", "value": True}, None, "fail"), (INT, {"type": "float", "value": "10.0"}, None, "fail"),
    (INT, {"type": "float", "value": "10.4"}, "0.5", "pass"), (INT, {"type": "float", "value": "10.6"}, "0.5", "fail"), (INT, {"type": "float", "value": "nan"}, "1", "fail"),
    (INT, {"type": "float", "value": "inf"}, "1", "fail"), (INT, {"type": "boolean", "value": True}, "100", "fail"),
    ({"type": "decimal", "value": "1.5"}, {"type": "decimal", "value": "1.50"}, None, "pass"), ({"type": "decimal", "value": "2"}, {"type": "integer", "value": 2}, None, "pass"),
    ({"type": "decimal", "value": "1.5"}, {"type": "float", "value": "1.5"}, None, "fail"), ({"type": "boolean", "value": False}, {"type": "integer", "value": 0}, None, "fail"),
    ({"type": "raises", "value": "ValueError"}, {"type": "raises", "value": "Bad", "names": ["Bad", "ValueError"]}, None, "pass"),
    ({"type": "raises", "value": "ValueError"}, {"type": "raises", "value": "KeyError", "names": ["KeyError"]}, None, "fail"),
    ({"type": "raises", "value": "ValueError"}, INT, None, "fail"), (INT, {"type": "raises", "value": "ValueError", "names": ["ValueError"]}, "5", "fail"),
    ({"type": "string", "value": "1"}, {"type": "integer", "value": 1}, None, "fail"), ({"type": "string", "value": "a"}, {"type": "none"}, None, "fail"),
])
def test_judge(expected, observed, tolerance, status):
    assert judge(expected, observed, tolerance)[0] == status


def docker_ready():
    if not shutil.which("docker"):
        return False
    try:
        return subprocess.run(["docker", "image", "inspect", profiles.DEFAULT_IMAGE], capture_output=True, timeout=20).returncode == 0
    except subprocess.TimeoutExpired:
        return False


needs_docker = pytest.mark.skipif(not docker_ready(), reason="needs Docker and the reqverdict-runner image")


def contained(tmp_path, source=None):
    project = make_project(tmp_path / "p")
    if source:
        (project.root / "services/discount.py").write_text(source)
    draft = project.draft()
    draft.data["bindings"]["bindings"].append({"criterion": "BR-004/AC-01", "node_id": "tests/test_discount.py::test_large_order_gets_ten_percent"})
    draft.data["policy"] = draft.policy | {"require_isolation": True, "test_timeout_seconds": 20}
    draft.save("bindings", "policy")
    approve(project)
    profiles.review(project, Answers("Quinn", "yes").ui, "acceptance", None, None, None)
    return project


@needs_docker
@pytest.mark.docker
def test_container_run_matches_local_logic(tmp_path):
    project = contained(tmp_path)
    result = execute.run(project, "acceptance")
    assert result["isolated"] and result["exit_code"] == 1 and result["counts"]["fail"] == 2
    path = project.root / "services/discount.py"
    path.write_text(path.read_text().replace("15000", "10000"))
    assert execute.run(project, "acceptance")["exit_code"] == 0
    with project.store() as store:
        assert evaluate(project, store, release=True)["verdict"] == "PASSED"


@needs_docker
@pytest.mark.docker
def test_container_denies_network_writes_and_host_files(tmp_path):
    """The bound function raises unless every escape attempt fails, so a pass proves the containment."""
    project = contained(tmp_path, """
import os, pathlib, socket
# @requirement BR-004
def calculate_discount(amount_cents):
    if amount_cents == 0:
        for address in (("1.1.1.1", 443), ("172.17.0.1", 80), ("example.com", 80)):
            try:
                socket.create_connection(address, 2)
                raise RuntimeError("network")
            except OSError:
                pass
        for target in ("/candidate/x", "/job/x", "/etc/x", "/usr/x"):
            try:
                pathlib.Path(target).write_text("x")
                raise RuntimeError(target)
            except OSError:
                pass
        if os.getuid() == 0 or os.path.exists("/var/run/docker.sock"):
            raise RuntimeError("privilege")
    return amount_cents * 10 // 100 if amount_cents > 10000 else 0
""")
    assert execute.run(project, "acceptance")["exit_code"] == 0


@needs_docker
@pytest.mark.docker
def test_container_timeout_removes_the_container(tmp_path):
    project = contained(tmp_path, "import time\n# @requirement BR-004\ndef calculate_discount(amount_cents):\n    time.sleep(100)\n")
    draft = project.draft()
    draft.data["policy"] = draft.policy | {"test_timeout_seconds": 1}
    draft.data["bindings"]["bindings"].clear()
    draft.save("policy", "bindings")
    approve(project)
    result = execute.run(project, "acceptance")
    assert result["counts"]["timeout"] == 1 and result["exit_code"] == 3
    names = subprocess.run(["docker", "ps", "-a", "--format", "{{.Names}}"], capture_output=True, text=True).stdout
    assert result["run"].lower() not in names


def test_missing_containment_is_refused_without_fallback(tmp_path, monkeypatch):
    project = make_project(tmp_path / "p")
    approve(project)
    record = {"runner": "container", "image": "sha256:" + "0" * 64, "image_name": "x", "reviewer": "Q", "reviewed_utc": "2026-01-01T00:00:00Z"}
    (project.folder / "profiles.json").write_text(json.dumps({"schema_version": 1, "profiles": {"acceptance": record}}))
    monkeypatch.setattr(profiles.shutil, "which", lambda name: None)
    with pytest.raises(Internal) as caught:
        execute.run(project, "acceptance")
    assert caught.value.code == "CONTAINMENT_UNAVAILABLE" and caught.value.exit_code == 4
    with project.store() as store:
        assert store.runs() == []


def test_interpreter_in_a_virtual_environment_keeps_its_packages(tmp_path):
    """The Windows launcher bypass must not lose the environment that the profile names."""
    project = make_project(tmp_path / "p")
    (project.root / "services/discount.py").write_text(
        "import openpyxl, sys\n# @requirement BR-004\ndef calculate_discount(amount_cents):\n"
        f"    assert sys.prefix.lower() == {sys.prefix!r}.lower()\n    return amount_cents * 10 // 100 if amount_cents > 10000 else 0\n")
    approve(project)
    profiles.review(project, Answers("Quinn", "yes").ui, "local", None, sys.executable, None)
    assert execute.run(project, "local")["exit_code"] == 0
