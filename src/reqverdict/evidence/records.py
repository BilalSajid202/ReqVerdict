"""Records made by people: manual checks, finding decisions and release decisions (TS-10, TS-07, EV-05)."""

from __future__ import annotations

import datetime as dt
import pathlib
import uuid

from ..core.canonical import canonical, digest, iso, parse_iso, utc_now
from ..core.errors import Incomplete, Invalid
from ..core.files import hash_file, inside
from ..core.interaction import Interaction
from ..project.approvals import ROLES, in_scope
from ..project.draft import Project
from ..rules.model import criteria_of, key_of
from ..runner.identity import content


def artifact_intact(root: pathlib.Path, record: dict) -> bool:
    if not record["artifact_digest"]:
        return True
    path = inside(root, record["artifact"])
    return path.is_file() and hash_file(path) == record["artifact_digest"]


def _who(ui: Interaction, kind: str) -> dict:
    role = ROLES[kind]
    reviewer = ui.ask_required("Your name or label: ")
    if ui.ask_required(f"Your role (this record needs '{role}'): ").lower() != role:
        raise Incomplete("WRONG_ROLE", f"This record needs the role {role}.", "Ask the responsible reviewer.")
    return {"reviewer": reviewer, "role": role}


def record_manual(project: Project, ui: Interaction, key: str, outcome: str, observation: str, expires: str, artifact: str | None = None) -> dict:
    ui.require_human("Recording a manual check")
    if outcome not in ("pass", "fail"):
        raise Invalid("INVALID_OUTCOME", "The outcome must be pass or fail.")
    if len(observation.strip()) < 3:
        raise Invalid("MISSING_OBSERVATION", "Describe what you observed.", "Use --observation \"...\".")
    until = parse_iso(expires)
    if until <= utc_now():
        raise Invalid("INVALID_EXPIRY", "The expiry is in the past.", "Give a future time.")
    if until > utc_now() + dt.timedelta(days=366):
        raise Invalid("INVALID_EXPIRY", "The expiry is more than a year away.", "Give an earlier time.")
    with project.store(write=True) as store:
        baseline = store.baseline()
        if baseline is None:
            raise Incomplete("NO_BASELINE", "There is no approved baseline.", "Approve the rules and the plan first.")
        found = next(((r, c) for r, c in criteria_of(in_scope(baseline["requirements"], baseline["exclusions"])) if key_of(r, c) == key), None)
        if found is None:
            raise Invalid("UNKNOWN_CRITERION", f"{key} is not in the approved scope.", "Use a key such as BR-007/AC-01.")
        if found[1]["kind"] != "manual":
            raise Invalid("NOT_MANUAL", f"{key} is verified automatically. A manual entry cannot replace its result.", "Run the approved cases.")
        proof = None
        if artifact and "://" not in artifact:
            path = inside(project.root, artifact)
            if not path.is_file():
                raise Invalid("FILE_NOT_FOUND", f"The artifact {artifact} does not exist in the project.", "Check the path, or give a URL.")
            proof = hash_file(path)
        snapshot = digest(content(project.root, baseline["policy"]))
        ui.show(f"{found[0]['id']}: {found[0]['text']}\n{key}: {found[1]['text']}\n\nOutcome: {outcome}\nObservation: {observation}\n"
                f"Artifact: {artifact or 'none'}\nExpires: {iso(until)}\nProject snapshot: {snapshot[:16]}")
        who = _who(ui, "manual")
        if not ui.confirm("Record this check?"):
            raise Incomplete("NOT_CONFIRMED", "Nothing was recorded.")
        if digest(content(project.root, baseline["policy"])) != snapshot:
            raise Invalid("DRAFT_CHANGED", "The project changed while you were reviewing, so nothing was recorded.", "Check it again.")
        record = {"id": f"M-{uuid.uuid4().hex[:12]}", "baseline": baseline["baseline_id"], "criterion": key, "content_digest": snapshot, "outcome": outcome,
                  "observation": observation, "artifact": artifact, "artifact_digest": proof, "recorded_utc": iso(), "expires_utc": iso(until), **who}
        with store.transaction() as db:
            names = ", ".join(record)
            db.execute(f"INSERT INTO manual ({names}) VALUES ({', '.join(':' + n for n in record)})", record)
    return record


def approve_finding(project: Project, ui: Interaction, finding: dict) -> dict:
    """Accept one exact difference. The ID covers both versions, so any further change needs a new decision."""
    ui.require_human("A finding decision")
    ui.show(f"{finding['code']} {finding['path']}\n{finding['message']}")
    if finding["old_line"] or finding["new_line"]:
        ui.show(f"Approved version line {finding['old_line'] or '-'}, current version line {finding['new_line'] or '-'}")
    ui.show("Accepting it does not change any recorded result.")
    who = _who(ui, "finding") | {"rationale": ui.ask_required("Rationale: ", 3)}
    answer = ui.ask(f"Type 'approve {finding['id'][2:10]}' to accept this difference, or 'reject': ").lower()
    if answer not in ("reject", f"approve {finding['id'][2:10]}"):
        raise Incomplete("NOT_CONFIRMED", "The confirmation did not match, so nothing was recorded.")
    verdict = "rejected" if answer == "reject" else "approved"
    with project.store(write=True) as store:
        store.approve("finding", finding["id"], who, verdict, finding)
    return {"decision": verdict, "finding": finding["id"]}


def record_decision(project: Project, ui: Interaction, evaluation: dict) -> dict:
    """An external decision is recorded next to the verdict and never alters it."""
    ui.require_human("A release decision")
    if evaluation["baseline"] is None:
        raise Incomplete("NO_BASELINE", "There is no baseline to decide on.", "Approve the rules and the plan first.")
    ui.show(f"Baseline {evaluation['baseline']}\nVerdict {evaluation['verdict']}: {evaluation['verified']} verified, {evaluation['failed']} failed, "
            f"{evaluation['unresolved']} unresolved of {evaluation['applicable']}.")
    for item in evaluation["excluded"]:
        ui.show(f"Excluded {item['requirement']}: {item['reason']} ({item['reviewer']})")
    if evaluation["verdict"] != "PASSED":
        ui.show("Your decision is recorded as external. The verdict stays as it is.")
    who = _who(ui, "decision")
    decision = ui.ask("Decision [release/hold]: ").lower()
    if decision not in ("release", "hold"):
        raise Incomplete("NOT_CONFIRMED", "Nothing was recorded.")
    record = {"id": f"D-{uuid.uuid4().hex[:12]}", "baseline": evaluation["baseline"], "verdict": evaluation["verdict"], "decision": decision, "utc": iso(),
              "rationale": ui.ask_required("Rationale: ", 3), "runs": canonical([r["id"] for r in evaluation["identity"]["runs"]]),
              "evaluation": canonical(evaluation), **who}
    with project.store(write=True) as store, store.transaction() as db:
        db.execute(f"INSERT INTO decisions ({', '.join(record)}) VALUES ({', '.join(':' + n for n in record)})", record)
    return {k: record[k] for k in ("id", "baseline", "verdict", "decision")}
