"""Human review of rules and plans, and the immutable baseline that both approvals produce (RU-05, RU-06)."""

from __future__ import annotations

import difflib

from ..codemap import bindings as binding_rules
from ..codemap import integrity
from ..core.canonical import canonical, digest, digest_bytes, iso
from ..core.errors import Incomplete, Invalid
from ..core.files import inside
from ..core.interaction import Interaction
from ..importers.staging import where_text
from ..rules import analysis, cases, model
from . import draft as drafts
from .draft import Draft, Project
from .store import Store

ROLES = {"rules": "business-analyst", "exclusion": "business-analyst", "plan": "qa-reviewer", "finding": "qa-reviewer", "manual": "qa-reviewer",
         "decision": "release-manager"}
_SHOWN = 100


def exclusion_subject(requirement: dict, reason: str) -> str:
    return digest({"requirement": model.meaning(requirement), "reason": reason})


def approved_exclusions(draft: Draft, store: Store) -> list[dict]:
    out = []
    for item in draft.exclusions:
        requirement = next((r for r in draft.requirements if r["id"] == item["requirement"]), None)
        approval = requirement and store.approval("exclusion", exclusion_subject(requirement, item["reason"]))
        if approval:
            out.append({"requirement": item["requirement"], "reason": item["reason"], "reviewer": approval["reviewer"], "utc": approval["utc"]})
    return sorted(out, key=lambda e: e["requirement"])


def rules_digest(requirements: list[dict], exclusions: list[dict]) -> str:
    return digest({"requirements": sorted((model.meaning(r) for r in requirements), key=lambda r: r["id"]),
                   "exclusions": sorted([e["requirement"], e["reason"]] for e in exclusions)})


def in_scope(requirements: list[dict], exclusions: list[dict]) -> list[dict]:
    skipped = {e["requirement"] for e in exclusions}
    return [r for r in requirements if r["id"] not in skipped]


# Rules -----------------------------------------------------------------------------------------------------------------

def review_rules(project: Project, store: Store) -> dict:
    draft = project.draft()
    baseline = store.baseline()
    exclusions = approved_exclusions(draft, store)
    found = analysis.analyze(in_scope(draft.requirements, exclusions))
    old = baseline["requirements"] if baseline else []
    changes = drafts.diff(old, draft.requirements)
    before = [line for r in sorted(old, key=lambda r: r["id"]) for line in drafts.describe_requirement(r)]
    after = [line for r in sorted(draft.requirements, key=lambda r: r["id"]) for line in drafts.describe_requirement(r)]
    text = list(difflib.unified_diff(before, after, "approved", "draft", lineterm="", n=2)) if baseline else after
    return {"digest": rules_digest(draft.requirements, exclusions), "changes": changes, "analysis": found, "exclusions": exclusions,
            "text": text, "requirements": draft.requirements, "unresolved": draft.data["requirements"]["unresolved"],
            "sources": sorted({(r["source"] or {}).get("file", "unknown") for r in draft.requirements})}


def _reviewer(ui: Interaction, kind: str, value: str, what: str) -> tuple[dict, str]:
    """Collect the reviewer, role, rationale and an explicit decision. No answer is preselected."""
    role = ROLES[kind]
    reviewer = ui.ask_required("Your name or label: ")
    stated = ui.ask_required(f"Your role (this approval needs '{role}'): ").lower()
    if stated != role:
        raise Incomplete("WRONG_ROLE", f"This decision needs the role {role}.", "Ask the responsible reviewer.")
    rationale = ui.ask_required("Rationale: ", 3)
    decision = ui.ask(f"Type 'approve {value[:8]}' to approve {what}, or 'reject': ").lower()
    if decision == "reject":
        verdict = "rejected"
    elif decision == f"approve {value[:8]}":
        verdict = "approved"
    else:
        raise Incomplete("NOT_CONFIRMED", "The confirmation did not match, so nothing was recorded.", "Repeat the command to try again.")
    return {"reviewer": reviewer, "role": role, "rationale": rationale}, verdict


def approve_rules(project: Project, ui: Interaction) -> dict:
    ui.require_human("Rule approval")
    with project.store(write=True) as store:
        review = review_rules(project, store)
        if not review["requirements"]:
            raise Incomplete("EMPTY_SCOPE", "The draft has no requirements.", "Import a document first.")
        ui.show("Sources: " + ", ".join(review["sources"]))
        ui.show("\n".join(review["text"]) or "The rules match the approved baseline.")
        for name in ("added", "revised", "deleted", "moved"):
            if review["changes"][name]:
                ui.show(f"{name.capitalize()}: {', '.join(review['changes'][name])}")
        for item in review["exclusions"]:
            ui.show(f"Excluded: {item['requirement']} ({item['reason']})")
        for item in project.draft().data["suggestions"]["suggestions"][-_SHOWN:]:
            ui.show(f"Accepted from {item['provider']} {item['model']} on {item['utc']}: {item['change']}")
        if review["unresolved"]:
            ui.show(f"\n{len(review['unresolved'])} passages were not read as rules and stay unapproved:")
            for item in review["unresolved"][:_SHOWN]:
                ui.show(f"  {item['file']} {where_text(item['where'])}: {item['text'][:200]}")
        findings = review["analysis"]["findings"]
        for finding in findings:
            ui.show(f"{finding['severity'].upper()} {finding['code']} {finding['requirement']}: {finding['message']}")
        if review["analysis"]["blocking"]:
            raise Incomplete("RULES_BLOCKED", f"{review['analysis']['blocking']} findings must be corrected before approval.",
                             "Correct the source and import it again.")
        who, verdict = _reviewer(ui, "rules", review["digest"], "these rules")
        with project.lock():
            if review_rules(project, store)["digest"] != review["digest"]:
                raise Invalid("DRAFT_CHANGED", "The rules changed during the review, so nothing was recorded.", "Review them again.")
            store.approve("rules", review["digest"], who, verdict, {"suggestions": [f["code"] for f in findings]})
    return {"decision": verdict, "digest": review["digest"]}


def approve_exclusion(project: Project, ui: Interaction, rid: str) -> dict:
    ui.require_human("Exclusion approval")
    draft = project.draft()
    requirement = draft.requirement(rid)
    item = next((e for e in draft.exclusions if e["requirement"] == rid), None)
    if item is None:
        raise Invalid("NOT_PROPOSED", f"No exclusion is proposed for {rid}.", f"Run 'reqverdict exclude {rid} --reason \"...\"' first.")
    ui.show("\n".join(drafts.describe_requirement(requirement)))
    ui.show(f"\nProposed reason for exclusion: {item['reason']}\nAn excluded requirement is removed from the verified scope.")
    subject = exclusion_subject(requirement, item["reason"])
    who, verdict = _reviewer(ui, "exclusion", subject, "this exclusion")
    with project.store(write=True) as store:
        store.approve("exclusion", subject, who, verdict, {"requirement": rid})
    return {"decision": verdict, "requirement": rid}


# Plan ------------------------------------------------------------------------------------------------------------------

def protected_paths(files: list[str], tests: list[dict], policy: dict) -> list[str]:
    """Mapped test files plus everything that can change how they run: configuration, conftest files and test data."""
    if not tests:
        return []
    wanted: set[str] = {n for n in integrity.CONFIG_FILES if n in files}
    generated = policy["generated_tests"].strip("/") + "/"
    for path in {t["path"] for t in tests}:
        wanted.add(path)
        folders = path.split("/")[:-1]
        wanted |= {"/".join([*folders[:i], "conftest.py"]) for i in range(len(folders) + 1)} & set(files)
        top = next((i for i, f in enumerate(folders) if f in ("tests", "test")), None)
        base = "/".join(folders[: top + 1]) + "/" if top is not None else None
        if base:
            wanted |= {f for f in files if f.startswith(base) and not f.startswith(generated)}
    return sorted(wanted)


def build_plan(project: Project, draft: Draft, exclusions: list[dict]) -> dict:
    scope = in_scope(draft.requirements, exclusions)
    resolved = binding_rules.resolve(scope, _scoped_manifest(draft, scope), draft.index())
    generated = cases.generate(scope)
    paths = protected_paths(project.files(draft.policy), resolved["tests"], draft.policy)
    contents = {p: inside(project.root, p).read_bytes() for p in paths}
    return {"bindings": resolved, "cases": generated, "policy": draft.policy, "tests": contents}


def _scoped_manifest(draft: Draft, scope: list[dict]) -> dict:
    known, kept = {r["id"] for r in draft.requirements}, {r["id"] for r in scope}
    manifest = draft.data["bindings"]
    return manifest | {"bindings": [b for b in manifest["bindings"] if (rid := b["criterion"].split("/")[0]) in kept or rid not in known]}


def plan_digest(plan: dict, rules: str) -> str:
    return digest({"rules": rules, "bindings": binding_rules.binding_meaning(plan["bindings"]), "cases": plan["cases"], "policy": plan["policy"],
                   "tests": {p: digest_bytes(b) for p, b in plan["tests"].items()}})


def approve_plan(project: Project, ui: Interaction) -> dict:
    ui.require_human("Plan approval")
    with project.store(write=True) as store:
        draft = project.draft()
        exclusions = approved_exclusions(draft, store)
        rules = rules_digest(draft.requirements, exclusions)
        rule_approval = store.approval("rules", rules)
        if rule_approval is None:
            raise Incomplete("RULES_NOT_APPROVED", "The current rules have no approval.", "Run 'reqverdict approve rules' first.")
        plan = build_plan(project, draft, exclusions)
        manifest_problems = [p for p in plan["bindings"]["problems"] if "line" not in p]
        previous = store.baseline()
        value = plan_digest(plan, rules)
        _show_plan(ui, plan, previous, store)
        if manifest_problems:
            raise Incomplete("BINDING_PROBLEMS", manifest_problems[0]["message"], "Correct the mapping with 'reqverdict map' or 'reqverdict unmap'.")
        if rule_approval["reviewer"]:
            ui.show(f"\nThe rules were approved by {rule_approval['reviewer']}. A label does not prove an independent identity.")
        who, verdict = _reviewer(ui, "plan", value, "this plan and issue a baseline")
        with project.lock():
            again = project.draft()
            if plan_digest(build_plan(project, again, approved_exclusions(again, store)),
                           rules_digest(again.requirements, approved_exclusions(again, store))) != value:
                raise Invalid("DRAFT_CHANGED", "The project changed during the review, so nothing was recorded.", "Review the plan again.")
            record = store.approve("plan", value, who, verdict)
            if verdict != "approved":
                return {"decision": verdict, "digest": value}
            baseline = store.issue_baseline({
                "schema_version": 1, "project_id": project.config["project_id"], "parent": previous["baseline_id"] if previous else None,
                "created_utc": iso(), "requirements": draft.requirements, "exclusions": exclusions,
                "bindings": {"symbols": plan["bindings"]["symbols"], "tests": plan["bindings"]["tests"]},
                "cases": plan["cases"], "policy": plan["policy"],
                "tests": {p: store.put_blob(b) for p, b in plan["tests"].items()},
                "digests": {"rules": rules, "plan": value}, "approvals": {"rules": _public(rule_approval), "plan": _public(record)},
            })
    return {"decision": verdict, "digest": value, "baseline": baseline["baseline_id"], "cases": len(plan["cases"])}


def _public(record: dict) -> dict:
    return {k: record[k] for k in ("reviewer", "role", "utc", "rationale", "subject")}


def _show_plan(ui: Interaction, plan: dict, previous: dict | None, store: Store) -> None:
    ui.show("Bindings:")
    old = {b["id"] for b in previous["bindings"]["symbols"]} if previous else set()
    for binding in plan["bindings"]["symbols"]:
        arguments = ", ".join(f"{c['param']}={c['input']}" for c in binding["call"])
        ui.show(f"  {' ' if binding['id'] in old else '+'} {binding['criterion']} -> {binding['symbol']}({arguments}) from {', '.join(binding['origins'])}")
    if previous:
        for binding in previous["bindings"]["symbols"]:
            if binding["id"] not in {b["id"] for b in plan["bindings"]["symbols"]}:
                ui.show(f"  - {binding['criterion']} -> {binding['symbol']}")
    for test in plan["bindings"]["tests"]:
        ui.show(f"    {test['criterion']} also requires {test['node_id']}")
    for key in plan["bindings"]["unmapped"]:
        ui.show(f"  WARNING {key} has no binding, so it stays UNMAPPED.")
    for problem in plan["bindings"]["problems"]:
        ui.show(f"  WARNING {problem['code']}: {problem['message']}")
    known = {canonical([c["id"], c["criterion"]]) for c in previous["cases"]} if previous else set()
    new = [c for c in plan["cases"] if canonical([c["id"], c["criterion"]]) not in known]
    removed = len(known - {canonical([c["id"], c["criterion"]]) for c in plan["cases"]})
    ui.show(f"\nCases: {len(plan['cases'])} in total, {len(new)} new, {removed} removed.")
    for case in new[:_SHOWN]:
        ui.show(f"  + {case['criterion']} {case['id']} {canonical(case['input'])} -> {case['expected']['type']} {case['expected']['value']}"
                f" ({', '.join(case['rules'] + case['examples'])}: {', '.join(case['reasons'])})")
    if len(new) > _SHOWN:
        ui.show(f"  {len(new) - _SHOWN} more. Run 'reqverdict cases --preview' to see all of them.")
    before = previous["policy"] if previous else {}
    ui.show("\nPolicy:")
    for key, value in plan["policy"].items():
        if key != "schema_version" and before.get(key) != value:
            ui.show(f"  {key}: " + (f"{before[key]} -> " if key in before else "") + f"{value}")
    if previous:
        findings = integrity.compare({p: store.blob(s) for p, s in previous["tests"].items()}, plan["tests"])
        dropped = [p for p in previous["tests"] if p not in plan["tests"]]
        if dropped:
            ui.show("\nTest files that lose protection: " + ", ".join(dropped))
        if findings:
            ui.show("\nChanges to protected tests:")
        for finding in findings:
            ui.show(f"  {'MATERIAL' if finding['material'] else 'minor'} {finding['code']} {finding['path']}: {finding['message']}")
    ui.show(f"\nProtected test files: {len(plan['tests'])}")


# Pending changes -------------------------------------------------------------------------------------------------------

def pending(draft: Draft, store: Store, baseline: dict) -> dict:
    """Differences between the editable draft and the baseline. Any of them blocks a release (RU-06)."""
    changes = drafts.diff(baseline["requirements"], draft.requirements)
    out: dict[str, set[str]] = {}

    def mark(rid: str, code: str) -> None:
        out.setdefault(rid, set()).add(code)

    for kind, code in (("added", "NOT_APPROVED"), ("revised", "RULES_CHANGED"), ("deleted", "DELETION_PENDING")):
        for rid in changes[kind]:
            mark(rid, code)
    before = {e["requirement"]: e["reason"] for e in baseline["exclusions"]}
    after = {e["requirement"]: e["reason"] for e in draft.exclusions}
    for rid in set(before) | set(after):
        if before.get(rid) != after.get(rid):
            mark(rid, "EXCLUSION_PENDING")
    scope = [r for r in draft.requirements if r["id"] not in before]
    now = binding_rules.binding_meaning(binding_rules.resolve(scope, _scoped_manifest(draft, scope), draft.index()))
    then = binding_rules.binding_meaning(baseline["bindings"])
    for kind in ("symbols", "tests"):
        a, b = ({canonical(x): x["criterion"] for x in side[kind]} for side in (then, now))
        for key in set(a) ^ set(b):
            mark((a.get(key) or b[key]).split("/")[0], "BINDING_CHANGED")
    return {"requirements": {k: sorted(v) for k, v in out.items()}, "policy": draft.policy != baseline["policy"], "changes": changes}
