"""The single evaluator behind the command line, the editor, reports and skills (IF-01, EV-02 to EV-07)."""

from __future__ import annotations

import datetime as dt

from ..codemap import integrity
from ..core.canonical import canonical, digest, iso, parse_iso, utc_now
from ..core.errors import EXIT_FAILED, EXIT_INCOMPLETE, EXIT_OK, Invalid
from ..core.files import FileLock, inside
from ..project import approvals
from ..project.draft import Draft, Project
from ..project.store import Store
from ..rules.model import describe_condition, describe_expected, key_of, meaning_digest
from ..runner.identity import Current
from .records import artifact_intact
from .codes import CODES, STATES, item_code, reason

SCHEMA_VERSION = 1
_CLOCK_SKEW = dt.timedelta(minutes=5)


def evaluate(project: Project, store: Store, *, release: bool = False, select: list[str] | None = None, now: dt.datetime | None = None) -> dict:
    """Read-only. Recomputes freshness and gives every applicable requirement one state with all of its reasons."""
    now = now or utc_now()
    draft = project.draft()
    baseline = store.baseline()
    view = _Evaluator(project, store, draft, baseline, now)
    requirements = view.requirements()
    if select:
        known = {r["id"] for r in requirements} | {e["requirement"] for e in view.excluded}
        unknown = [s for s in select if s.split("/")[0] not in known]
        if unknown:
            raise Invalid("UNKNOWN_REQUIREMENT", f"{unknown[0]} is not in the baseline or the draft.", "Run 'reqverdict status' to list requirements.")
        requirements = [r for r in requirements if r["id"] in {s.split("/")[0] for s in select}]
    counts = {"applicable": len(requirements), "verified": sum(r["state"] == "VERIFIED" for r in requirements),
              "failed": sum(r["state"] == "FAILED" for r in requirements)}
    counts["unresolved"] = counts["applicable"] - counts["verified"] - counts["failed"]
    blockers = view.release_blockers(requirements) if release else []
    if not requirements:
        blockers.append(reason("EMPTY_SCOPE"))
    codes = {x["code"] for r in requirements for x in r["reasons"]} | {b["code"] for b in blockers}
    verdict = "FAILED" if counts["failed"] else "INCOMPLETE" if counts["unresolved"] or blockers else "PASSED"
    return {
        "schema_version": SCHEMA_VERSION, "kind": "evaluation", "operation": "release-check" if release else "verify",
        "scope": "selection" if select else "release" if release else "baseline", "generated_utc": iso(now),
        "project": project.config["name"], "baseline": baseline["baseline_id"] if baseline else None, "verdict": verdict, **counts,
        "codes": [c for c in CODES if c in codes], "blockers": blockers,
        "critical_failures": [r["id"] for r in requirements if r["state"] == "FAILED" and r["priority"] == "critical"],
        "requirements": requirements, "excluded": view.excluded, "metrics": metrics(requirements, view.excluded),
        "identity": view.identity(), "findings": view.open_findings, "removed": view.removed(), "policy": baseline["policy"] if baseline else draft.policy,
    }


def exit_code(evaluation: dict) -> int:
    return {"PASSED": EXIT_OK, "FAILED": EXIT_FAILED, "INCOMPLETE": EXIT_INCOMPLETE}[evaluation["verdict"]]


def summary(evaluation: dict) -> dict:
    """The restricted result for agents: counts and fixed codes only (section 7.2)."""
    return {"schema_version": 1} | {k: evaluation[k] for k in ("operation", "scope", "verdict", "applicable", "verified", "failed", "unresolved", "codes")}


def metrics(requirements: list[dict], excluded: list[dict]) -> dict:
    """Separate measures over distinct requirement IDs. An empty denominator gives no percentage (EV-07)."""
    automated = [r for r in requirements if any(c["kind"] == "table" for c in r["criteria"])]
    manual = [r for r in requirements if any(c["kind"] == "manual" for c in r["criteria"])]

    def measure(label: str, scope: list[dict], hits: list[dict]) -> dict:
        return {"label": label, "numerator": len(hits), "denominator": len(scope), "percent": round(100 * len(hits) / len(scope), 1) if scope else None}
    return {
        "mapped": measure("Requirements whose decision tables all have an approved binding", automated,
                          [r for r in automated if all(c["bound"] for c in r["criteria"] if c["kind"] == "table")]),
        "automated": measure("Requirements whose decision tables all have approved cases", automated,
                             [r for r in automated if all(c["bound"] and c["cases"] for c in r["criteria"] if c["kind"] == "table")]),
        "verified": measure("Requirements with complete, current, passing evidence", requirements, [r for r in requirements if r["state"] == "VERIFIED"]),
        "manual": measure("Requirements whose manual checks are current and passed", manual,
                          [r for r in manual if all(c["state"] == "VERIFIED" for c in r["criteria"] if c["kind"] == "manual")]),
        "exclusions": len(excluded),
    }


class _Evaluator:
    def __init__(self, project: Project, store: Store, draft: Draft, baseline: dict | None, now: dt.datetime):
        self.project, self.store, self.draft, self.baseline, self.now = project, store, draft, baseline, now
        self.open_findings: list[dict] = []
        self.excluded: list[dict] = []
        self.runs = store.runs() if baseline else []
        self._observations: dict[str, list[dict]] = {}
        self._grouped: dict[str, dict[str, list[dict]]] = {}
        self._stale: dict[str, list[str]] = {}
        self._unstable: dict[str, dict[tuple, dict[str, str]]] = {}
        if not baseline:
            return
        self.current = Current(project, baseline)
        self.pending = approvals.pending(draft, store, baseline)
        self.integrity = self._integrity()
        self.manual = store.rows("SELECT * FROM manual ORDER BY seq")
        self.cases: dict[str, list[dict]] = {}
        for case in baseline["cases"]:
            self.cases.setdefault(case["criterion"], []).append(case)
        self.latest: dict[str, dict] = {}
        for run in self.runs:  # The newest attempt wins, whatever its outcome (EV-03).
            for key in run["scope"]["criteria"]:
                self.latest[key] = run
        self.alive = any(r["status"] == "running" for r in self.runs) and self._run_is_alive()

    def _run_is_alive(self) -> bool:
        lock = FileLock(self.store.folder / "run.lock")
        if lock.try_acquire():
            lock.release()
            return False
        return True

    def _integrity(self) -> list[dict]:
        original = self.baseline["tests"]
        if not original:
            return []
        paths = approvals.protected_paths(list(self.current.files), self.baseline["bindings"]["tests"], self.baseline["policy"])
        now = {p: self.current.files[p] for p in paths}
        if now == original:
            return []
        old = {p: self.store.blob(h) for p, h in original.items() if now.get(p) != h}
        new = {p: inside(self.project.root, p).read_bytes() for p, h in now.items() if original.get(p) != h}
        return integrity.compare(old, new)

    # Scope -------------------------------------------------------------------------------------------------------------

    def requirements(self) -> list[dict]:
        """The union of approved and proposed requirements, so neither a pending addition nor a deletion can disappear."""
        drafted = {r["id"]: r for r in self.draft.requirements}
        if self.baseline is None:
            return [self._unapproved(r, "NO_BASELINE") for r in self.draft.requirements]
        approved = {r["id"]: r for r in self.baseline["requirements"]}
        waived = {e["requirement"]: e for e in self.baseline["exclusions"]}
        out = []
        for rid in sorted(set(approved) | set(drafted)):
            changed = self.pending["requirements"].get(rid, [])
            if rid in waived and not changed:
                self.excluded.append(waived[rid] | {"state": "EXCLUDED", "text": approved[rid]["text"], "priority": approved[rid]["priority"]})
            elif rid not in approved:
                out.append(self._unapproved(drafted[rid], "NOT_APPROVED"))
            else:
                requirement = approved[rid]
                if rid in drafted and meaning_digest(drafted[rid]) == meaning_digest(requirement):
                    requirement = drafted[rid]  # Same meaning, but with the current source location.
                out.append(self._requirement(requirement, changed))
        return out

    def _unapproved(self, requirement: dict, code: str) -> dict:
        criteria = [{"id": c["id"], "key": key_of(requirement, c), "kind": c["kind"], "text": c["text"], "state": "REVIEW", "bound": False, "cases": [],
                     "tests": [], "manual": None, "rules": _rules(c)} for c in requirement["criteria"]]
        return _public(requirement) | {"state": "REVIEW", "reasons": [reason(code)], "criteria": criteria}

    def _requirement(self, requirement: dict, changed: list[str]) -> dict:
        reasons = [reason(code) for code in changed]
        if self.pending["policy"]:
            reasons.append(reason("POLICY_CHANGED"))
        criteria = []
        evidence = False
        for criterion in requirement["criteria"]:
            key = key_of(requirement, criterion)
            found = self._manual(key) if criterion["kind"] == "manual" else self._table(key)
            state = _state(found["reasons"], found["passes"])
            evidence = evidence or found["passes"] > 0
            reasons += [r | {"criterion": key} for r in found["reasons"]]
            criteria.append({"id": criterion["id"], "key": key, "kind": criterion["kind"], "text": criterion["text"], "state": state, "bound": found["bound"],
                             "cases": found["cases"], "tests": found["tests"], "manual": found["manual"], "rules": _rules(criterion)})
        order = list(CODES)
        reasons.sort(key=lambda r: (order.index(r["code"]), r.get("criterion", ""), r.get("item", "")))
        return _public(requirement) | {"state": _state(reasons, evidence), "reasons": reasons, "criteria": criteria}

    # Automated criteria ------------------------------------------------------------------------------------------------

    def _table(self, key: str) -> dict:
        baseline = self.baseline
        bindings = [b for b in baseline["bindings"]["symbols"] if b["criterion"] == key]
        tests = [t for t in baseline["bindings"]["tests"] if t["criterion"] == key]
        out: dict = {"reasons": [], "passes": 0, "bound": bool(bindings), "cases": [], "tests": [], "manual": None}
        if not bindings:
            out["reasons"].append(reason("UNMAPPED"))
        run = self.latest.get(key)
        stale = self._staleness(run) if run and run["status"] == "complete" else []
        usable = bool(run) and run["status"] == "complete" and not stale
        for code in stale:
            extra = {"files": self.current.changed_files(run)} if code == "CONTENT_CHANGED" else {}
            out["reasons"].append(reason(code, run=run["id"], **extra))
        if run and run["status"] != "complete":
            code = "IN_PROGRESS" if run["status"] == "running" and self.alive else "INTERRUPTED"
            out["reasons"].append(reason(code, run=run["id"]))
        elif not run and (bindings or tests):
            out["reasons"].append(reason("UNTESTED"))
        rows = self._by_criterion(run).get(key, []) if run else []
        self._cases(key, bindings, rows, run, usable, out)
        self._tests(key, tests, rows, run, usable, out)
        for finding in self.integrity:
            if finding["material"] and (finding["path"] in {t["path"] for t in tests} or (tests and not finding["path"].rsplit("/", 1)[-1].startswith("test_"))):
                self._finding(finding | {"criterion": key}, "TEST_WEAKENED", out, item=finding["test"] or finding["path"])
        return out

    def _cases(self, key: str, bindings: list[dict], rows: list[dict], run: dict | None, usable: bool, out: dict) -> None:
        seen = {(o["binding"], o["item"]): o for o in rows if o["layer"] == "case"}
        for binding in bindings:
            for case in self.cases.get(key, []):
                record = seen.get((binding["id"], case["id"]))
                item = {"id": case["id"], "binding": binding["id"], "symbol": binding["symbol"], "path": binding["path"], "input": case["input"],
                        "expected": case["expected"], "tolerance": case["tolerance"], "rules": case["rules"], "examples": case["examples"],
                        "reasons": case["reasons"], "status": record["status"] if record else "untested", "code": record["code"] if record else None,
                        "observed": record["observed"] if record else None, "current": usable and record is not None,
                        "duration_ms": record["duration_ms"] if record else None, "run": run["id"] if record else None,
                        "utc": run["ended_utc"] if record else None}
                out["cases"].append(item)
                if usable:
                    self._judge(item, "case", binding["id"], case["id"], key, run, out)

    def _tests(self, key: str, tests: list[dict], rows: list[dict], run: dict | None, usable: bool, out: dict) -> None:
        for test in tests:
            node = test["node_id"]
            mapped = {o["item"]: o for o in rows if o["layer"] == "mapped" and o["binding"] == node}
            original = {o["item"]: o for o in rows if o["layer"] == "protected" and o["binding"] == node}
            for name in sorted(set(mapped) | set(original)) or [node]:
                a, b = mapped.get(name), original.get(name)
                item = {"id": name, "node_id": node, "path": test["path"], "status": a["status"] if a else "missing" if original else "untested",
                        "code": a["code"] if a else None, "original": b["status"] if b else None, "original_code": b["code"] if b else None,
                        "current": usable and bool(a or b), "duration_ms": a["duration_ms"] if a else None, "run": run["id"] if a or b else None,
                        "utc": run["ended_utc"] if a or b else None}
                out["tests"].append(item)
                if not usable:
                    continue
                if a:
                    self._judge(item, "mapped", node, name, key, run, out)
                elif not b:
                    out["reasons"].append(reason("NOT_COLLECTED", item=name))
                if b and (a is None or (b["status"] != "pass" and a["status"] != "fail")):
                    self._decide_original(name, item, key, run, out)

    def _decide_original(self, name: str, item: dict, key: str, run: dict, out: dict) -> None:
        """The approved test and its replacement disagree. Show both and wait for a reviewer (TS-08)."""
        finding = {"id": "O-" + digest([run["identity"]["content"], name, item["original"], item["status"]])[:12], "code": "OLD_SUITE_DIFFERS",
                   "path": item["path"], "test": name, "criterion": key, "material": True, "old_line": None, "new_line": None,
                   "message": f"{name}: the approved version gives '{item['original'] or 'no result'}', the current version gives '{item['status']}'."}
        self._finding(finding, "OLD_SUITE_DIFFERS", out, item=name)

    def _judge(self, item: dict, layer: str, binding: str, name: str, key: str, run: dict, out: dict) -> None:
        """Count one current observation, unless identical inputs gave a different result in another run."""
        if run["identity_digest"] not in self._unstable:
            self._unstable[run["identity_digest"]] = self.store.unstable(run["identity_digest"])
        statuses = self._unstable[run["identity_digest"]].get((layer, binding, name, key))
        if statuses:
            finding = {"id": "U-" + digest([layer, binding, name, key, sorted(statuses.items())])[:12], "code": "UNSTABLE", "path": item["path"], "test": name,
                       "criterion": key, "material": True, "old_line": None, "new_line": None,
                       "message": f"{name} gave {', '.join(sorted(set(statuses.values())))} for identical inputs."}
            if not self._finding(finding, "UNSTABLE", out, item=name):
                item["unstable"] = True
                return
        if item["status"] == "pass":
            out["passes"] += 1
        else:
            out["reasons"].append(reason(item_code(layer, item["status"], item["code"]), item=name, detail=item["code"]))

    def _finding(self, finding: dict, code: str, out: dict, item: str) -> bool:
        """Return True when a reviewer accepted this exact finding."""
        approval = self.store.approval("finding", finding["id"])
        if approval:
            return True
        if finding["id"] not in {f["id"] for f in self.open_findings}:
            self.open_findings.append(finding)
        out["reasons"].append(reason(code, item=item, finding=finding["id"], detail=finding["message"]))
        return False

    def _rows(self, run: dict) -> list[dict]:
        if run["id"] not in self._observations:
            self._observations[run["id"]] = self.store.observations(run) if run["status"] == "complete" else []
        return self._observations[run["id"]]

    def _by_criterion(self, run: dict) -> dict[str, list[dict]]:
        if run["id"] not in self._grouped:
            grouped = self._grouped[run["id"]] = {}
            for row in self._rows(run):
                grouped.setdefault(row["criterion"], []).append(row)
        return self._grouped[run["id"]]

    def _staleness(self, run: dict) -> list[str]:
        if run["id"] not in self._stale:
            codes = self.current.changes(run)
            if self._expired(run["ended_utc"]):
                codes.append("EXPIRED")
            self._stale[run["id"]] = codes
        return self._stale[run["id"]]

    def _expired(self, recorded: str) -> bool:
        age = self.now - parse_iso(recorded)
        # Evidence from the future means that a clock moved, so its age is unknown.
        return age > dt.timedelta(hours=self.baseline["policy"]["max_evidence_age_hours"]) or age < -_CLOCK_SKEW

    # Manual criteria ---------------------------------------------------------------------------------------------------

    def _manual(self, key: str) -> dict:
        out: dict = {"reasons": [], "passes": 0, "bound": False, "cases": [], "tests": [], "manual": None}
        record = next((m for m in reversed(self.manual) if m["criterion"] == key), None)
        if record is None:
            out["reasons"].append(reason("MANUAL_MISSING"))
            return out
        stale = []
        if record["baseline"] != self.baseline["baseline_id"]:
            stale.append("BASELINE_CHANGED")
        if record["content_digest"] != self.current.content or not artifact_intact(self.project.root, record):
            stale.append("CONTENT_CHANGED")
        if self.now >= parse_iso(record["expires_utc"]) or parse_iso(record["recorded_utc"]) - self.now > _CLOCK_SKEW:
            stale.append("EXPIRED")
        out["manual"] = {k: record[k] for k in ("id", "outcome", "reviewer", "role", "observation", "artifact", "artifact_digest", "recorded_utc",
                                                "expires_utc")} | {"current": not stale}
        out["reasons"] += [reason(c) for c in stale]
        if not stale:
            if record["outcome"] == "pass":
                out["passes"] = 1
            else:
                out["reasons"].append(reason("MANUAL_FAILED"))
        return out

    # Release -----------------------------------------------------------------------------------------------------------

    def release_blockers(self, requirements: list[dict]) -> list[dict]:
        """Conditions beyond requirement states: scope, trust and isolation (IF-02, EV-05)."""
        if self.baseline is None:
            return []
        out = []
        policy = self.baseline["policy"]
        used = [self.latest[c["key"]] for r in requirements for c in r["criteria"] if c["kind"] == "table" and c["key"] in self.latest]
        if any(c["kind"] == "table" for r in requirements for c in r["criteria"]) and not any(
                r["full"] and r["status"] == "complete" and r["baseline"] == self.baseline["baseline_id"] and not self._staleness(r) for r in reversed(self.runs)):
            out.append(reason("PARTIAL_SCOPE"))
        if policy["required_trust"] == "reviewed-runner" and (any(r["trust"] != "reviewed-runner" for r in used)):
            out.append(reason("TRUST_LEVEL"))
        if policy["require_isolation"] and any(not r["isolated"] for r in used):
            out.append(reason("ISOLATION_REQUIRED"))
        return out

    def identity(self) -> dict:
        if not self.baseline:
            return {"content": None, "runs": []}
        used = {r["id"]: r for r in self.latest.values()}
        return {"content": self.current.content, "policy": digest(self.baseline["policy"]), "runner": self.current.runner, "runs": [
            {"id": r["id"], "status": "interrupted" if r["status"] == "running" and not self.alive else r["status"], "profile": r["profile"], "trust": r["trust"],
             "isolated": bool(r["isolated"]), "full": bool(r["full"]), "started_utc": r["started_utc"], "ended_utc": r["ended_utc"],
             "git": r["identity"].get("git"), "identity": r["identity_digest"], "counts": r["counts"], "stale": self._staleness(r) if r["status"] == "complete" else []}
            for r in sorted(used.values(), key=lambda r: r["seq"])]}

    def removed(self) -> list[dict]:
        """Requirements from earlier baselines that are no longer in scope, with their last recorded result (IN-05)."""
        if not self.baseline:
            return []
        now = {r["id"] for r in self.baseline["requirements"]} | {r["id"] for r in self.draft.requirements}
        out: dict[str, dict] = {}
        for baseline_id in self.store.baseline_ids():
            if baseline_id == self.baseline["baseline_id"]:
                continue
            for requirement in self.store.baseline(baseline_id)["requirements"]:
                if requirement["id"] not in now:
                    out[requirement["id"]] = {"id": requirement["id"], "text": requirement["text"], "baseline": baseline_id, "last_result": "none"}
        missing = set(out)
        for run in reversed(self.runs):
            found = {k.split("/")[0] for k in run["scope"]["criteria"]} & missing if run["status"] == "complete" else set()
            for rid in found:
                statuses = {o["status"] for o in self._rows(run) if o["criterion"].split("/")[0] == rid}
                out[rid] |= {"last_result": "failed" if "fail" in statuses else "passed" if statuses == {"pass"} else "incomplete", "run": run["id"]}
            missing -= found
            if not missing:
                break
        return sorted(out.values(), key=lambda r: r["id"])


def _state(reasons: list[dict], evidence: object) -> str:
    """First match in the precedence of section 5.1."""
    implied = {r["state"] for r in reasons}
    for state in STATES[:4]:
        if state in implied:
            return state
    if "MISSING" in implied:
        return "PARTIAL" if evidence else "UNTESTED"
    return "VERIFIED" if evidence else "UNTESTED"


def _public(requirement: dict) -> dict:
    return {k: requirement[k] for k in ("id", "revision", "priority", "title", "text", "source")}


def _rules(criterion: dict) -> list[dict]:
    return [{"id": r["id"], "condition": describe_condition(r), "expected": describe_expected(r["expected"]), "source": r.get("source")} for r in criterion.get("rows", [])]


def fingerprint(evaluation: dict) -> str:
    """Everything that must repeat between identical runs: no timestamps, durations or run IDs (NF-03)."""
    def strip(node):
        if isinstance(node, dict):
            return {k: strip(v) for k, v in node.items() if k not in ("generated_utc", "utc", "run", "runs", "duration_ms", "started_utc", "ended_utc")}
        return [strip(v) for v in node] if isinstance(node, list) else node
    return digest(canonical(strip(evaluation)))
