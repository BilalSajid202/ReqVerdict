"""Turn one evaluation into plain tables. Every export format is rendered from these same rows (EV-06)."""

from __future__ import annotations

from ..core.canonical import canonical
from ..importers.staging import where_text

MASKED = "(masked)"


def source_text(requirement: dict, rule_source: list | None = None) -> str:
    file = (requirement["source"] or {}).get("file", "unknown source")
    places = rule_source if rule_source is not None else (requirement["source"] or {}).get("locations", [])
    shown = [where_text(p) for p in places]
    return f"{file} {', '.join(dict.fromkeys(shown[:5]))}{' and more' if len(shown) > 5 else ''}".strip()


def outcome_text(value: dict | None) -> object:
    if value is None:
        return ""
    if value["type"] == "integer":
        return value["value"]
    if value["type"] == "raises":
        return f"raises {value['value']}"
    if value["type"] in ("none", "other"):
        return value.get("name", "None")
    return str(value["value"])


def build(evaluation: dict, *, include_values: bool) -> dict:
    """include_values must come from the approved policy or from a person at a terminal (OP-06)."""

    def private(value: object) -> object:
        return value if include_values or value in ("", None) else MASKED

    def because(reasons: list[dict]) -> str:
        return " ".join(dict.fromkeys(r["message"] for r in reasons))

    def action(reasons: list[dict]) -> str:
        return " ".join(dict.fromkeys(r["action"] for r in reasons))

    summary = [["Project", evaluation["project"]], ["Verdict", evaluation["verdict"]], ["Scope", evaluation["scope"]],
               ["Baseline", evaluation["baseline"] or "none"], ["Generated (UTC)", evaluation["generated_utc"]]]
    summary += [[k.capitalize(), evaluation[k]] for k in ("applicable", "verified", "failed", "unresolved")]
    summary.append(["Excluded", len(evaluation["excluded"])])
    for key in ("mapped", "automated", "verified", "manual"):
        m = evaluation["metrics"][key]
        summary.append([m["label"], f"{m['numerator']} of {m['denominator']}" + (f" ({m['percent']}%)" if m["percent"] is not None else " (undefined, empty scope)")])
    for run in evaluation["identity"]["runs"]:
        summary.append(["Evidence run", f"{run['id']}, {run['status']}{', stale' if run['stale'] else ''}, trust {run['trust']}, "
                        f"{'isolated' if run['isolated'] else 'not isolated'}, {'full' if run['full'] else 'partial'} scope, ended {run['ended_utc'] or 'never'}, "
                        f"identity {run['identity'][:16]}, commit {(run['git'] or 'none')[:12]}"])
    summary.append(["Values", "Shown by approved policy or local review" if include_values else "Inputs, outcomes and observations are masked"])
    summary.append(["Limits", "Verified means that the declared cases passed and the table covers its domain. It does not prove every code path."])

    requirements, criteria, rules, cases, tests, manual = [], [], [], [], [], []
    for r in evaluation["requirements"]:
        requirements.append([r["id"], r["revision"], r["priority"] or "", r["text"], r["state"], because(r["reasons"]), action(r["reasons"]), source_text(r)])
        for c in r["criteria"]:
            mine = [x for x in r["reasons"] if x.get("criterion") == c["key"]] or (r["reasons"] if r["state"] == "REVIEW" and c["state"] == "REVIEW" else [])
            passed = sum(x["current"] and x["status"] == "pass" for x in c["cases"])
            criteria.append([r["id"], c["id"], c["kind"], c["text"], c["state"], passed, len(c["cases"]),
                             sum(x["current"] and x["status"] == "pass" for x in c["tests"]), len(c["tests"]), because(mine)])
            by_rule = {x["id"]: x for x in c["rules"]}
            for x in c["rules"]:
                rules.append([r["id"], c["id"], x["id"], x["condition"], x["expected"], source_text(r, x["source"] or [])])
            for x in c["cases"]:
                places = [p for rule in x["rules"] if rule in by_rule for p in (by_rule[rule]["source"] or [])]
                cases.append([r["id"], c["id"], ", ".join(x["rules"]), source_text(r, places), x["id"], x["symbol"],
                              private(", ".join(f"{k} = {canonical(v) if isinstance(v, bool) else v}" for k, v in x["input"].items())),
                              private(outcome_text(x["expected"])), private(outcome_text(x["observed"])), x["status"], x["code"] or "",
                              _age(x), x["run"] or "", x["utc"] or ""])
            for x in c["tests"]:
                tests.append([r["id"], c["id"], x["id"], x["status"], x["code"] or "", x["original"] or "same as current", _age(x), x["run"] or "", x["utc"] or ""])
            if c["manual"]:
                m = c["manual"]
                manual.append([r["id"], c["id"], m["outcome"], m["reviewer"], m["role"], private(m["observation"]), private(m["artifact"] or ""), m["recorded_utc"],
                               m["expires_utc"], "current" if m["current"] else "historical"])
    exceptions = [["Release blocker", "", b["code"], b["message"], b["action"], ""] for b in evaluation["blockers"]]
    exceptions += [["Excluded requirement", e["requirement"], "EXCLUDED", e["reason"], f"Approved by {e['reviewer']}", e["utc"]] for e in evaluation["excluded"]]
    exceptions += [["Open finding", f["id"], f["code"], f["message"], f["path"], f"old line {f['old_line'] or '-'}, new line {f['new_line'] or '-'}"] for f in evaluation["findings"]]
    exceptions += [["Removed requirement", e["id"], "HISTORICAL", f"Last recorded result: {e['last_result']}.", f"Last in {e['baseline']}", ""] for e in evaluation["removed"]]
    return {
        "Summary": (["Item", "Value"], summary),
        "Requirements": (["Requirement", "Revision", "Priority", "Text", "State", "Reason", "Next action", "Source"], requirements),
        "Criteria": (["Requirement", "Criterion", "Kind", "Text", "State", "Cases passed", "Cases", "Tests passed", "Tests", "Reason"], criteria),
        "Rules": (["Requirement", "Criterion", "Rule", "Condition", "Expected outcome", "Source"], rules),
        "Cases": (["Requirement", "Criterion", "Rule", "Source", "Case", "Code symbol", "Input", "Expected", "Observed", "Status", "Reason code", "Evidence", "Run",
                   "Recorded (UTC)"], cases),
        "Tests": (["Requirement", "Criterion", "Test", "Status", "Reason code", "Approved version", "Evidence", "Run", "Recorded (UTC)"], tests),
        "Manual": (["Requirement", "Criterion", "Outcome", "Reviewer", "Role", "Observation", "Artifact", "Recorded (UTC)", "Expires (UTC)", "Evidence"], manual),
        "Exceptions": (["Type", "ID", "Code", "Detail", "Action or owner", "When or where"], exceptions),
    }


def _age(item: dict) -> str:
    return "current" if item["current"] else "historical" if item["run"] else "none"
