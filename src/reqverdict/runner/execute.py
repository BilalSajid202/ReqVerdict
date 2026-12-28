"""Run approved cases and mapped tests against a pinned snapshot, and record the evidence (TS-06, TS-08, TS-09)."""

from __future__ import annotations

import contextlib
import json
import os
import pathlib
import secrets
import shutil
import subprocess
import threading
import time
import uuid
from concurrent.futures import ThreadPoolExecutor
from typing import Callable

from ..codemap import integrity
from ..core import admin
from ..core.canonical import digest, digest_bytes, iso
from ..core.errors import EXIT_ERROR, EXIT_FAILED, EXIT_INCOMPLETE, EXIT_OK, Cancelled, Incomplete, Internal, Invalid
from ..core.files import hash_file, walk
from ..project import policy as policies
from ..project.approvals import in_scope, protected_paths
from ..project.draft import Project
from ..project.store import Store
from ..rules.model import criteria_of, key_of
from . import environment, identity, process, profiles
from .judge import judge


def select(baseline: dict, wanted: list[str] | None) -> tuple[list[str], bool]:
    """Criterion keys to run and whether they are the full automated scope."""
    keys = [key_of(r, c) for r, c in criteria_of(in_scope(baseline["requirements"], baseline["exclusions"])) if c["kind"] == "table"]
    if not wanted:
        return keys, True
    chosen = [k for k in keys if k in wanted or k.split("/")[0] in wanted]
    unknown = [w for w in wanted if not any(k == w or k.split("/")[0] == w for k in keys)]
    if unknown:
        raise Invalid("UNKNOWN_CRITERION", f"{unknown[0]} is not an automated criterion in the baseline.", "Run 'reqverdict status' to list them.")
    return chosen, set(chosen) == set(keys)


def run(project: Project, profile_name: str, *, wanted: list[str] | None = None, cancel: threading.Event | None = None,
        progress: Callable[[dict], None] | None = None) -> dict:
    cancel = cancel or threading.Event()
    report = progress or (lambda event: None)
    profile = profiles.load(project, profile_name)
    with project.store(write=True) as store, store.run_lock():
        baseline = store.baseline()
        if baseline is None:
            raise Incomplete("NO_BASELINE", "There is no approved baseline to run.", "Approve the rules and the plan first.")
        keys, full = select(baseline, wanted)
        bindings = [b for b in baseline["bindings"]["symbols"] if b["criterion"] in keys]
        tests = [t for t in baseline["bindings"]["tests"] if t["criterion"] in keys]
        if not bindings and not tests:
            raise Incomplete("NOTHING_TO_RUN", "The selected scope has no approved binding.", "Map the criteria and approve the plan.")
        policy = baseline["policy"]
        isolated = profile["runner"] == "container"
        if policy["require_isolation"] and not isolated:
            raise Internal("ISOLATION_REQUIRED", f"The policy requires isolation, and profile {profile_name!r} is not contained.",
                           "Use a container profile. Nothing was run.")
        if isolated:
            status = profiles.container_status(project)
            if not status["supported"]:
                raise Internal("CONTAINMENT_UNAVAILABLE", f"{status['reason']} The isolated run was refused.",
                               "Start the container engine. ReqVerdict never falls back to an uncontained runner.")
            profiles.image_id(project, profile["image"])
        run_id = f"RUN-{uuid.uuid4().hex[:16]}"
        folder = project.folder / "runs" / run_id
        for old in folder.parent.glob("RUN-*"):  # Copies left by a crash. The lock proves that no run is using them.
            _remove(old)
        trust = "reviewed-runner" if isolated and admin.managed_runner() else "local"
        # Recorded before the copy starts, so a crash or a cancel at any point replaces earlier evidence (EV-03).
        store.begin_run({"id": run_id, "baseline": baseline["baseline_id"], "profile": profile_name, "trust": trust, "isolated": int(isolated),
                         "identity": {}, "identity_digest": "", "scope": {"criteria": keys}, "full": int(full), "started_utc": iso()})
        try:
            try:
                folder.mkdir(parents=True)
                report({"phase": "snapshot", "run": run_id, "done": 0, "total": 0})
                files = _snapshot(project.root, folder / "candidate", policy, cancel)
                who = _identity(profile, baseline, files, folder, project.root)
                who["git"] = identity.git_revision(project.root)
                store.identify_run(run_id, who, identity.compared(who))
                session = _Session(project, store, baseline, profile, folder, files, cancel, report, run_id, who["facts"].get("base", ""))
                observations = session.execute(bindings, tests)
                counts = _counts(observations)
                store.finish_run(run_id, "complete", None, counts, observations)
            except (KeyboardInterrupt, Cancelled):
                store.finish_run(run_id, "cancelled", "Cancelled by the user.", {}, [])
                raise Cancelled("The run was cancelled. It replaces earlier evidence for the same criteria.") from None
            except BaseException as exc:
                store.finish_run(run_id, "failed", getattr(exc, "code", "INTERNAL_ERROR"), {}, [])
                raise
        finally:
            _remove(folder)
    exit_code = EXIT_FAILED if counts["fail"] else EXIT_OK if counts["pass"] == counts["total"] else EXIT_INCOMPLETE
    return {"run": run_id, "baseline": baseline["baseline_id"], "profile": profile_name, "trust": trust, "isolated": isolated, "full": full,
            "criteria": keys, "counts": counts, "exit_code": exit_code}


def _counts(observations: list[dict]) -> dict:
    out = {"total": len(observations), "pass": 0, "fail": 0}
    for item in observations:
        out[item["status"]] = out.get(item["status"], 0) + 1
    return out


def _snapshot(root: pathlib.Path, target: pathlib.Path, policy: dict, cancel: threading.Event) -> dict[str, str]:
    """Copy in-scope files and hash the copied bytes, so the identity always describes exactly what runs."""
    names = walk(root, policies.excludes(policy))
    for folder in {(target / rel).parent for rel in names} | {target}:
        folder.mkdir(parents=True, exist_ok=True)

    def copy(rel: str) -> str:
        if cancel.is_set():
            raise Cancelled()
        try:
            data = (root / rel).read_bytes()
        except OSError as exc:
            raise Internal("UNREADABLE_INPUT", f"{rel} cannot be read: {exc.strerror}.", "Close programs that lock it, then run again.") from None
        (target / rel).write_bytes(data)
        return digest_bytes(data)
    with ThreadPoolExecutor(8) as pool:  # Virus scanners make each new file slow, so waiting in parallel helps.
        return dict(zip(names, pool.map(copy, names)))


def _identity(profile: dict, baseline: dict, files: dict[str, str], folder: pathlib.Path, root: pathlib.Path) -> dict:
    out = {"baseline": baseline["baseline_id"], "content": digest(files), "files": files, "runner": identity.runner_identity(),
           "profile": profiles.profile_digest(profile)}
    if profile["runner"] == "container":
        facts = {"runner": "container", "image": profile["image"]}
        return out | {"facts": facts, "interpreter": profile["image"], "dependencies": profile["image"]}
    facts = environment.probe(profile["python"], folder) | {"runner": "local", "python": profile["python"]}
    return out | {"facts": facts} | environment.local_identity(facts, profile["python"], root, files)


def _remove(folder: pathlib.Path) -> None:
    for _ in range(20):
        shutil.rmtree(folder, ignore_errors=True)
        if not folder.exists():
            return
        time.sleep(0.1)


class _Session:
    def __init__(self, project: Project, store: Store, baseline: dict, profile: dict, folder: pathlib.Path, files: dict[str, str],
                 cancel: threading.Event, report: Callable[[dict], None], run_id: str, base: str):
        self.project, self.store, self.baseline, self.profile = project, store, baseline, profile
        self.folder, self.files, self.cancel, self.report, self.run_id, self.base = folder, files, cancel, report, run_id, base
        self.policy = baseline["policy"]
        self.deadline = time.monotonic() + self.policy["run_timeout_seconds"]
        self.total = self.done = 0

    def execute(self, bindings: list[dict], tests: list[dict]) -> list[dict]:
        by_criterion: dict[str, list[dict]] = {}
        for case in self.baseline["cases"]:
            by_criterion.setdefault(case["criterion"], []).append(case)
        self.total = sum(len(by_criterion.get(b["criterion"], [])) for b in bindings) + len({t["node_id"] for t in tests})
        observations = self._cases(bindings, by_criterion) if bindings else []
        if tests:
            observations += self._tests("mapped", self.folder / "candidate", tests)
            if self._tests_changed():
                original = self.folder / "protected"
                self._overlay(original)
                observations += self._tests("protected", original, tests)
        return observations

    # Approved cases ----------------------------------------------------------------------------------------------------

    def _cases(self, bindings: list[dict], by_criterion: dict[str, list[dict]]) -> list[dict]:
        job = {"mode": "cases", "bindings": [
            {k: b[k] for k in ("id", "symbol", "path", "call")} | {"cases": [{"id": c["id"], "input": c["input"]} for c in by_criterion.get(b["criterion"], [])]}
            for b in bindings]}
        result = self._launch("cases", self.folder / "candidate", job)
        problems = {r["b"]: r["code"] for r in result.of("binding") if r["code"]}
        observed = {(r["b"], r["i"]): r for r in result.of("case")}
        out = []
        for binding in bindings:
            for case in by_criterion.get(binding["criterion"], []):
                base = {"layer": "case", "binding": binding["id"], "item": case["id"], "criterion": binding["criterion"]}
                record = observed.get((binding["id"], case["id"]))
                if record:
                    status, code = judge(case["expected"], record["o"], case["tolerance"])
                    seen = {k: v for k, v in record["o"].items() if k != "names"}
                    out.append(base | {"status": status, "code": code, "observed": seen, "duration_ms": record["ms"]})
                elif binding["id"] in problems:
                    out.append(base | {"status": "error", "code": problems[binding["id"]]})
                else:
                    out.append(base | _unfinished(result, binding["id"], case["id"]))
        return out

    # Mapped tests ------------------------------------------------------------------------------------------------------

    def _tests(self, layer: str, root: pathlib.Path, tests: list[dict]) -> list[dict]:
        nodes = sorted({t["node_id"] for t in tests})
        result = self._launch(layer, root, {"mode": "pytest", "nodes": nodes, "config": self._config(root)})
        collected = [n for r in result.of("collected") for n in r["nodes"]]
        deselected = {n for r in result.of("deselected") for n in r["nodes"]}
        skipped = {r["node"] for r in result.of("collect_skip")}
        broken = bool(result.of("collect_error"))
        outcomes = {r["i"]: r for r in result.of("test")}
        out = []
        for test in tests:
            wanted = test["node_id"]
            matches = [n for n in collected if n == wanted or n.startswith((wanted + "[", wanted + "::"))]
            base = {"layer": layer, "binding": wanted, "criterion": test["criterion"]}
            for node in matches:
                record = outcomes.get(node)
                if record:
                    out.append(base | {"item": node, "status": record["s"], "code": record["c"], "duration_ms": record["ms"]})
                else:
                    out.append(base | {"item": node} | _unfinished(result, "", node))
            if not matches:
                hidden = any(n == wanted or n.startswith(wanted + "[") for n in deselected)
                if result.stopped or not result.finished:
                    found = _unfinished(result, "", wanted)
                elif hidden:
                    found = {"status": "missing", "code": "DESELECTED"}
                elif wanted.split("::")[0] in skipped:
                    found = {"status": "skip", "code": "SKIPPED"}
                else:
                    found = {"status": "missing", "code": "COLLECTION_FAILED" if broken else "NOT_COLLECTED"}
                out.append(base | {"item": wanted} | found)
        return out

    def _config(self, root: pathlib.Path) -> str:
        """Pin the configuration file. Pytest would otherwise search the parent folders of the snapshot."""
        for name in ("pytest.toml", ".pytest.toml", "pytest.ini", ".pytest.ini"):
            if (root / name).is_file():
                return name
        for name in ("pyproject.toml", "tox.ini", "setup.cfg"):
            if (root / name).is_file() and integrity.pytest_settings(name, (root / name).read_bytes()):
                return name
        return ""

    def _tests_changed(self) -> bool:
        current = {p: self.files[p] for p in protected_paths(list(self.files), self.baseline["bindings"]["tests"], self.policy)}
        return current != self.baseline["tests"]

    def _overlay(self, target: pathlib.Path) -> None:
        """The candidate's code with the approved tests, configuration and fixtures."""
        shutil.copytree(self.folder / "candidate", target)
        current = protected_paths(list(self.files), self.baseline["bindings"]["tests"], self.policy)
        for rel in set(current) - set(self.baseline["tests"]):
            (target / rel).unlink()
        for rel, name in self.baseline["tests"].items():
            path = target / rel
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_bytes(self.store.blob(name))

    # Launch ------------------------------------------------------------------------------------------------------------

    def _launch(self, label: str, root: pathlib.Path, job: dict) -> process.Result:
        if self.cancel.is_set():
            raise Cancelled()
        before = {str(root / rel): name for rel, name in self.files.items()} if root.name == "candidate" else _tree(root)
        work, out = self.folder / f"job-{label}", self.folder / f"out-{label}"
        work.mkdir()
        out.mkdir()
        shutil.copyfile(identity.HARNESS, work / "harness.py")
        (work / "empty.ini").write_text("[pytest]\n", "utf-8")
        nonce = secrets.token_hex(16)
        container = self.profile["runner"] == "container"
        shown = ("/candidate", "/job", "/out") if container else (str(root), str(work), str(out))
        join = "/".join if container else os.sep.join
        job = job | {"nonce": nonce, "root": shown[0], "output": join([shown[2], "records.jsonl"]), "source_roots": self.policy["source_roots"]}
        if job["mode"] == "pytest":
            job["config"] = join([shown[0], job["config"]]) if job["config"] else join([shown[1], "empty.ini"])
        (work / "job.json").write_text(json.dumps(job), "utf-8")
        child = self._container(root, work, out, label) if container else self._local(root, work)
        base = self.done

        def progress(count: int) -> None:
            self.done = base + count
            self.report({"phase": label, "run": self.run_id, "done": self.done, "total": self.total})

        progress(0)
        result = process.watch(child, out / "records.jsonl", nonce, item_timeout=self.policy["test_timeout_seconds"], deadline=self.deadline,
                               cancel=self.cancel, progress=progress)
        if result.stopped == "cancelled":
            raise Cancelled()
        facts = result.of("environment")
        if not facts and not result.stopped:
            raise Internal("RUNNER_FAILED", "The runner stopped before it reported anything.", "Check the interpreter or image in the profile.")
        if container and facts and not facts[0]["no_routes"]:
            raise Internal("CONTAINMENT_FAILED", "The container had a network route, so its results were discarded.", "Check the container engine settings.")
        if job["mode"] == "pytest" and facts and not facts[0]["pytest"]:
            raise Internal("PYTEST_MISSING", "The profile's environment has no pytest.", "Install the pinned pytest version there.")
        after = _tree(root)
        if any(after.get(p) != h for p, h in before.items()):
            raise Internal("SNAPSHOT_MODIFIED", "The project changed its own source files while running, so the results were discarded.",
                           "Make the code and tests write to a temporary folder.")
        return result

    def _local(self, root: pathlib.Path, work: pathlib.Path) -> process.Child:
        temporary = self.folder / "tmp"
        temporary.mkdir(exist_ok=True)
        env = environment.child_env(temporary)
        python = self.profile["python"]
        if os.name == "nt" and os.path.normcase(self.base) != os.path.normcase(python):
            # Skip the virtual environment launcher, as multiprocessing does, so the interpreter stays in our job.
            env["__PYVENV_LAUNCHER__"] = python
            python = self.base
        return process.Child([python, "-P", "-s", "-B", str(work / "harness.py"), str(work / "job.json")], cwd=root, env=env)

    def _container(self, root: pathlib.Path, work: pathlib.Path, out: pathlib.Path, label: str) -> process.Child:
        docker = profiles.docker_path(self.project)
        assert docker
        name = f"{self.run_id.lower()}-{label}"
        user = "65534:65534"
        if os.name != "nt":
            if os.getuid():
                user = f"{os.getuid()}:{os.getgid()}"
            else:
                out.chmod(0o777)
        env = {k: v for k, v in environment.child_env(pathlib.PurePosixPath("/tmp")).items() if k in (
            "PYTHONDONTWRITEBYTECODE", "PYTHONHASHSEED", "PYTHONNOUSERSITE", "PYTHONUTF8", "TZ", "LANG", "HOME", "TMPDIR")}
        command = [docker, "run", "--rm", "--name", name, "--pull", "never", "--network", "none", "--read-only", "--cap-drop", "ALL",
                   "--security-opt", "no-new-privileges", "--pids-limit", "256", "--memory", "1g", "--memory-swap", "1g", "--cpus", "2", "--user", user,
                   "--tmpfs", "/tmp:rw,noexec,nosuid,size=256m", "--mount", f"type=bind,source={root},target=/candidate,readonly",
                   "--mount", f"type=bind,source={work},target=/job,readonly", "--mount", f"type=bind,source={out},target=/out",
                   *(x for k, v in env.items() for x in ("--env", f"{k}={v}")), "--workdir", "/candidate", "--entrypoint", "python",
                   self.profile["image"], "-P", "-s", "-B", "/job/harness.py", "/job/job.json"]

        def stop() -> None:
            with contextlib.suppress(OSError, subprocess.TimeoutExpired):
                subprocess.run([docker, "kill", name], capture_output=True, timeout=10, stdin=subprocess.DEVNULL,
                               creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
        keep = {k: v for k, v in os.environ.items() if k.upper() in (
            "PATH", "SYSTEMROOT", "HOME", "USERPROFILE", "APPDATA", "LOCALAPPDATA", "PROGRAMDATA", "PROGRAMFILES", "TEMP", "TMP",
            "DOCKER_HOST", "DOCKER_CONTEXT", "DOCKER_CONFIG", "XDG_RUNTIME_DIR")}
        return process.Child(command, cwd=self.folder, env=keep, stop=stop)


def _unfinished(result: process.Result, binding: str, item: str) -> dict:
    if result.in_flight and result.in_flight[0] == binding and result.in_flight[1] in (item, ""):
        if result.stopped == "timeout":
            return {"status": "timeout", "code": "TIMEOUT"}
        return {"status": "error", "code": "RUN_TIMEOUT" if result.stopped else "TERMINATED"}
    return {"status": "not_run", "code": {"timeout": "TIMEOUT", "run_timeout": "RUN_TIMEOUT"}.get(result.stopped or "", "TERMINATED")}


def _tree(root: pathlib.Path) -> dict[str, str]:
    paths = [pathlib.Path(folder) / name for folder, _, names in os.walk(root) for name in names]
    with ThreadPoolExecutor(8) as pool:
        return dict(zip(map(str, paths), pool.map(hash_file, paths)))
