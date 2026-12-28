import json
import subprocess
import sys
import threading

import pytest

from helpers import Answers, approve, make_project
from reqverdict.runner import profiles


class Client:
    def __init__(self):
        self.process = subprocess.Popen([sys.executable, "-m", "reqverdict", "rpc"], stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE)
        self.number, self.events = 0, []
        self.timer = threading.Timer(60, self.process.kill)
        self.timer.start()

    def raw(self, data: bytes):
        self.process.stdin.write(data + b"\n")
        self.process.stdin.flush()
        return self.read()

    def read(self):
        line = self.process.stdout.readline()
        assert line, self.process.stderr.read()
        return json.loads(line)

    def call(self, method, **params):
        self.number += 1
        message = self.raw(json.dumps({"jsonrpc": "2.0", "id": self.number, "method": method, "params": params}).encode())
        while "id" not in message:
            self.events.append(message)
            message = self.read()
        assert message["id"] == self.number
        return message.get("result") if "result" in message else message["error"]

    def finished(self):
        while True:
            message = self.events.pop(0) if self.events else self.read()
            if message["method"] == "run.finished":
                return message["params"]

    def close(self):
        self.process.stdin.close()
        code = self.process.wait(30)
        self.timer.cancel()
        self.process.stdout.close()
        self.process.stderr.close()
        return code


@pytest.fixture
def client():
    c = Client()
    yield c
    if c.process.poll() is None:
        c.close()


@pytest.fixture
def ready(tmp_path, client):
    project = make_project(tmp_path / "p")
    approve(project)
    profiles.review(project, Answers("Q", "yes").ui, "local", None, sys.executable, None)
    client.call("initialize", protocol_version=1, client="test")
    client.call("project.open", root=str(project.root))
    return project


def test_handshake_and_envelope(client):
    assert client.call("project.open", root="C:/")["code"] == -32600
    assert client.call("initialize", protocol_version=2)["data"]["code"] == "PROTOCOL_MISMATCH"
    assert client.raw(b"{nope")["error"]["code"] == -32700
    assert client.raw(b"[]")["error"]["code"] == -32600
    assert client.raw(b'{"jsonrpc":"2.0","id":true,"method":"initialize"}')["error"]["code"] == -32600
    assert client.raw(b'{"jsonrpc":"2.0","id":1,"id":2,"method":"initialize"}')["error"]["code"] == -32700
    assert client.raw(b'"' + b"x" * (1024 * 1024 + 5) + b'"')["error"]["message"].endswith("1 MiB.")
    hello = client.call("initialize", protocol_version=1)
    assert hello["protocol_version"] == 1
    assert {"project.open", "rules.analyze", "cases.preview", "run.start", "run.cancel", "evidence.verify", "report.export"} <= set(hello["methods"])
    assert not [m for m in hello["methods"] if any(w in m for w in ("approve", "shell", "exec", "decision", "manual", "profile"))]
    assert client.call("shell.run")["code"] == -32601
    assert client.call("run.cancel", token=5)["code"] == -32602 and client.call("run.cancel", token="x", extra=1)["code"] == -32602
    assert client.call("rules.analyze")["code"] == -32600
    assert client.close() == 0


def test_run_and_verify(ready, client):
    assert client.call("cases.preview", limit=3)["total"] == 10
    token = client.call("run.start", profile="local")["token"]
    done = client.finished()
    assert done["token"] == token and done["result"]["exit_code"] == 1
    state = client.call("project.state")
    assert state["evaluation"]["verdict"] == "FAILED" and state["symbols"]["services.discount:calculate_discount"]["line"] > 1
    assert client.call("evidence.verify", summary_only=True)["codes"] == ["RULE_MISMATCH"]
    path = ready.root / "reports" / "r.json"
    assert client.call("report.export", format="json", path=str(path))["values_included"] is False
    assert client.call("report.export", format="json", path=str(path))["data"]["code"] == "FILE_EXISTS"
    assert client.call("report.export", format="json", path=str(ready.root / "r.json"))["data"]["code"] == "UNAPPROVED_PATH"
    assert client.call("run.start", profile="acceptance")["data"]["exit_code"] in (2, 3, 4)


def slow(project):
    (project.root / "services/discount.py").write_text("import time\n# @requirement BR-004\ndef calculate_discount(amount_cents):\n    time.sleep(100)\n")


def test_cancel_and_single_run(ready, client):
    slow(ready)
    token = client.call("run.start", profile="local")["token"]
    assert client.call("run.start", profile="local")["data"]["code"] == "RUN_IN_PROGRESS"
    assert client.call("project.open", root=str(ready.root))["data"]["code"] == "RUN_IN_PROGRESS"
    assert client.call("rules.analyze")["blocking"] == 0  # Still responsive.
    assert client.call("run.cancel", token=token) == {"cancelling": True}
    done = client.finished()
    assert done.get("cancelled") or done["result"]["exit_code"] == 130, done
    assert client.call("evidence.verify")["verdict"] == "INCOMPLETE"


def test_closing_the_editor_stops_the_run(ready, client):
    slow(ready)
    client.call("run.start", profile="local")
    assert client.close() == 0
    from reqverdict.evidence.evaluate import evaluate
    with ready.store() as store:
        assert store.runs()[-1]["status"] != "running" and evaluate(ready, store)["verdict"] == "INCOMPLETE"


def test_import_preview_tokens_and_source_rows(ready, client):
    book = str(ready.root / "BRD.xlsx")
    first = client.call("import.preview", path=book, sheets=["Shipping"])
    second = client.call("import.preview", path=book, sheets=["Shipping", "Discounts"])
    assert client.call("import.apply", token=first["token"] + "x")["data"]["code"] == "PREVIEW_EXPIRED"
    assert client.call("import.apply", token=second["token"])["requirements"] == 2
    assert client.call("import.apply", token=second["token"])["data"]["code"] == "PREVIEW_EXPIRED"
    shown = client.call("source.preview", file="BRD.xlsx", sheet="Shipping", row=3)
    assert shown["current"] and [r["row"] for r in shown["rows"]][:3] == [1, 2, 3]
    assert client.call("source.preview", file="../secret.xlsx", sheet="A", row=1)["data"]["code"] == "UNKNOWN_SOURCE"
    assert client.call("mapping.set", criterion="BR-005/AC-01", symbol="services.shipping:shipping_fee") == {"mapped": True}
    assert client.call("mapping.set", criterion="BR-005/AC-01", symbol="os:system")["data"]["code"]


def test_parent_folders_are_not_opened(ready, client):
    assert client.call("project.open", root=str(ready.root / "services"))["data"]["code"] == "NOT_A_PROJECT"


def test_large_states_lose_detail_but_never_a_count():
    from reqverdict.interfaces import rpc
    cases = [{"id": f"C-{i}", "status": "fail" if i == 1900 else "pass", "pad": "x" * 300} for i in range(2000)]
    criteria = [{"id": "AC-01", "cases": cases, "rules": [{"id": "R-01"}]}]
    evaluation = {"verdict": "FAILED", "requirements": [{"id": f"BR-{n}", "text": "t", "reasons": [], "criteria": criteria} for n in range(300)]}
    shown = rpc._fit(evaluation, {"network": "off"})["evaluation"]
    assert len(json.dumps(shown)) < rpc.LIMIT and len(shown["requirements"]) == 300
    first = shown["requirements"][0]["criteria"][0]
    assert first["cases_total"] == 2000 and first["cases"][-1]["id"] == "C-1900"
    assert len(evaluation["requirements"][0]["criteria"][0]["cases"]) == 2000
