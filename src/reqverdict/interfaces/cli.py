"""Command line. Machine mode prints exactly one JSON object on stdout. Everything else goes to stderr (IF-04)."""

from __future__ import annotations

import argparse
import json
import pathlib
import signal
import sys
import threading
import time

from .. import __version__
from ..codemap import bindings as binding_rules
from ..codemap import generated
from ..core.canonical import canonical, pretty
from ..core.errors import (EXIT_CANCELLED, EXIT_ERROR, EXIT_FAILED, EXIT_INCOMPLETE, EXIT_INVALID, EXIT_OK, Cancelled, Incomplete, Internal, Invalid,
                           RVError)
from ..core.interaction import Interaction
from ..core.text import one_line, plain
from ..evidence import records, retention
from ..evidence.evaluate import evaluate, exit_code, summary
from ..importers import import_file
from ..importers.staging import where_text
from ..project import approvals
from ..project.draft import Project, diff
from ..reports.export import export
from ..reports.render import FORMATS
from ..reports.tables import outcome_text, source_text
from ..rules import analysis, cases, model
from ..runner import execute, profiles

STATE_WIDTH = 9


class _Parser(argparse.ArgumentParser):
    def error(self, message: str):  # Machine mode still gets one JSON object.
        raise Invalid("INVALID_COMMAND", message, f"Run '{self.prog} --help'.")


class Context:
    def __init__(self, options: argparse.Namespace, ui: Interaction | None = None):
        self.options = options
        self.json = getattr(options, "format", None) == "json" and options.command != "report"
        self.ui = ui or Interaction()

    def project(self) -> Project:
        return Project.find(pathlib.Path(self.options.project or "."))

    def say(self, text: str = "") -> None:
        print(plain(text, 10_000_000), file=sys.stderr if self.json else sys.stdout)

    def confirmed(self, question: str) -> bool:
        """Writes need --yes or an interactive yes. Approvals never come through here."""
        if self.options.yes:
            return True
        try:
            self.ui.require_human("Confirmation")
        except Incomplete:
            raise Incomplete("CONFIRMATION_REQUIRED", "Nothing was written.", "Check the preview, then repeat the command with --yes.") from None
        return self.ui.confirm(question)


# Commands. Each returns (exit code, machine result). ------------------------------------------------------------------

def cmd_init(ctx: Context):
    root = pathlib.Path(ctx.options.project or ".").resolve()
    files = Project.plan(root, ctx.options.name)
    ctx.say(f"ReqVerdict will create these files in {root}:")
    for name, content in files.items():
        ctx.say(f"\n{name}\n{content}")
    if not ctx.confirmed("Create this project?"):
        return EXIT_INCOMPLETE, {"created": []}
    Project.create(root, files)
    ctx.say("Created. Next: reqverdict import <document>")
    return EXIT_OK, {"created": list(files)}


def cmd_import(ctx: Context):
    o = ctx.options
    project, path = ctx.project(), pathlib.Path(o.file)
    resolved = path.resolve()
    name = resolved.relative_to(project.root).as_posix() if resolved.is_relative_to(project.root) else path.name
    columns = {}
    for item in o.map or []:
        field, sep, title = item.partition("=")
        if not sep:
            raise Invalid("INVALID_COMMAND", f"--map {item!r} has no '='.", "Use --map field=\"Column title\".")
        columns[field.strip()] = title.strip()
    draft = project.draft()
    if sys.stderr.isatty():
        print(f"Reading {plain(path.name)} ...", file=sys.stderr, flush=True)
    staged = import_file(resolved, name=name, sheets=o.sheet, columns=columns, saved_columns=None if o.remap else draft.saved_columns(o.replaces or name))
    plan = draft.stage(staged, replaces=o.replaces)
    with project.store() as store:
        baseline = store.baseline()
    changes = diff(baseline["requirements"] if baseline else [], plan["requirements"])
    now = diff(draft.requirements, plan["requirements"])
    found = analysis.analyze(plan["requirements"])
    ctx.say(f"{name}: {staged.accepted} rows accepted, {len(staged.rejected)} rejected, {len(staged.ignored)} ignored, "
            f"{len(staged.unresolved)} passages left unapproved.")
    for title, items, key in (("Rejected", staged.rejected, "message"), ("Warning", staged.warnings, "message"), ("Ignored", staged.ignored, "reason"),
                              ("Unapproved text", staged.unresolved, "text")):
        for item in items[:50]:
            ctx.say(f"  {title} {where_text(item['where'])}: {one_line(item[key])}")
        if len(items) > 50:
            ctx.say(f"  {len(items) - 50} more. Use --format json to see all of them.")
    ctx.say(f"Compared with {'baseline ' + baseline['baseline_id'] if baseline else 'an empty baseline'}:")
    for kind in ("added", "revised", "deleted", "moved"):
        if changes[kind]:
            ctx.say(f"  {kind}: {', '.join(changes[kind])}")
    _say_findings(ctx, found)
    result = {"staged": staged.summary(), "changes": changes, "draft_changes": now, "analysis": found, "applied": False}
    if o.preview:
        return EXIT_OK, result
    if not ctx.confirmed(f"Save {len(plan['requirements'])} requirements to the draft in {project.root.name}/.reqverdict?"):
        return EXIT_INCOMPLETE, result
    draft.apply(staged, plan, baseline, allow_rejected=o.allow_rejected)
    ctx.say("Saved to the draft. Next: reqverdict analyze")
    return EXIT_OK, result | {"applied": True}


def _say_findings(ctx: Context, found: dict) -> None:
    for f in found["findings"]:
        place = ", ".join(where_text(s) for s in f["sources"][:4])
        ctx.say(f"  {f['severity'].upper()} {f['code']} {f['requirement']}{'/' + f['criterion'] if f['criterion'] else ''}: {f['message']}{f' ({place})' if place else ''}")


def cmd_analyze(ctx: Context):
    draft = ctx.project().draft()
    found = analysis.analyze(draft.requirements)
    _say_findings(ctx, found)
    ctx.say(f"{found['blocking']} blocking findings and {found['suggestions']} suggestions in {len(draft.requirements)} requirements.")
    if not draft.requirements:
        ctx.say("The draft is empty. Next: reqverdict import <document>")
    return (EXIT_INCOMPLETE if found["blocking"] or not draft.requirements else EXIT_OK), found


def cmd_consolidate(ctx: Context):
    o = ctx.options
    draft = ctx.project().draft()
    rid, _, cid = o.criterion.partition("/")
    requirement = draft.requirement(rid)
    index = next((i for i, c in enumerate(requirement["criteria"]) if c["id"] == cid and c["kind"] == "table"), None)
    if index is None:
        raise Invalid("UNKNOWN_CRITERION", f"{o.criterion} is not a decision table in the draft.", "Use a key such as BR-004/AC-01.")
    merged = analysis.consolidate(requirement["criteria"][index], o.keep, o.drop)
    row = next(r for r in merged["rows"] if r["id"] == o.keep)
    ctx.say(f"{o.keep} becomes: {model.describe_condition(row)} -> {model.describe_expected(row['expected'])}\n{o.drop} is removed from the draft. "
            "The source document is not changed.")
    if not ctx.confirmed("Save this consolidation?"):
        return EXIT_INCOMPLETE, {"applied": False}
    requirement["criteria"][index] = merged
    draft.save("requirements")
    return EXIT_OK, {"applied": True}


def _keys(draft, name: str) -> list[str]:
    keys = [model.key_of(r, c) for r, c in model.criteria_of(draft.requirements) if c["kind"] == "table" and name in (r["id"], model.key_of(r, c))]
    if not keys:
        raise Invalid("UNKNOWN_CRITERION", f"{name} has no decision table in the draft.", "Run 'reqverdict status' to list requirements.")
    return keys


def cmd_map(ctx: Context):
    o = ctx.options
    draft = ctx.project().draft()
    if o.suggest or not o.requirement:
        ranked = [s for s in binding_rules.suggest(draft.requirements, draft.index()) if not o.requirement or s["criterion"].startswith(o.requirement)]
        for item in ranked:
            ctx.say(f"{item['criterion']}:")
            for c in item["candidates"]:
                ctx.say(f"  suggestion {c['symbol']} ({c['path']}:{c['line']}), {c['reason']}")
        ctx.say("Suggestions have no authority. Add one with: reqverdict map <criterion> --symbol <symbol>")
        return EXIT_OK, {"suggestions": ranked}
    if not o.symbol and not o.test:
        raise Invalid("INVALID_COMMAND", "Give --symbol, --test or --suggest.", "Example: reqverdict map BR-004 --symbol services.discount:calculate_discount")
    arguments = dict(a.split("=", 1) if "=" in a else (a, a) for a in o.arg or [])
    manifest = draft.data["bindings"]["bindings"]
    by_key = {model.key_of(r, c): c for r, c in model.criteria_of(draft.requirements)}
    added = []
    for key in _keys(draft, o.requirement):
        if o.symbol:
            binding_rules.validate_symbol(draft.index(), by_key[key], o.symbol, arguments)
            entry = {"criterion": key, "symbol": o.symbol} | ({"args": arguments} if arguments else {})
            manifest[:] = [b for b in manifest if not (b["criterion"] == key and b.get("symbol") == o.symbol)]
            manifest.append(entry)
            added.append(entry)
        for node in o.test or []:
            if node.split("[", 1)[0] not in draft.index()["tests"]:
                raise Invalid("UNKNOWN_TEST", f"{node} is not a test in the project.", "Use a pytest node ID such as tests/test_a.py::test_b.")
            entry = {"criterion": key, "node_id": node}
            if entry not in manifest:
                manifest.append(entry)
            added.append(entry)
    draft.save("bindings")
    for entry in added:
        ctx.say(f"Mapped {entry['criterion']} to {entry.get('symbol') or entry['node_id']}. It takes effect after plan approval.")
    return EXIT_OK, {"added": added}


def cmd_unmap(ctx: Context):
    o = ctx.options
    draft = ctx.project().draft()
    manifest = draft.data["bindings"]["bindings"]
    kept = [b for b in manifest if not (b["criterion"].split("/")[0] == o.requirement or b["criterion"] == o.requirement)
            or (o.target and o.target not in (b.get("symbol"), b.get("node_id")))]
    removed = len(manifest) - len(kept)
    manifest[:] = kept
    draft.save("bindings")
    ctx.say(f"Removed {removed} manifest entries. Tags in source files are not changed.")
    return EXIT_OK, {"removed": removed}


def cmd_index(ctx: Context):
    draft = ctx.project().draft()
    index = draft.index()
    resolved = draft.bindings()
    ctx.say(f"{index['files']} Python files, {len(index['symbols'])} functions, {len(index['tests'])} tests.")
    for issue in index["issues"]:
        ctx.say(f"  {issue['code']} {issue['path']}:{issue['line']}: {issue['message']}")
    for b in resolved["symbols"]:
        ctx.say(f"  {b['criterion']} -> {b['symbol']} ({', '.join(b['origins'])})")
    for t in resolved["tests"]:
        ctx.say(f"  {t['criterion']} -> {t['node_id']} ({', '.join(t['origins'])})")
    for p in resolved["problems"]:
        ctx.say(f"  PROBLEM {p['code']}: {p['message']}")
    for key in resolved["unmapped"]:
        ctx.say(f"  UNMAPPED {key}")
    return EXIT_OK, {"index": index, "bindings": resolved}


def cmd_cases(ctx: Context):
    project = ctx.project()
    draft = project.draft()
    made = cases.generate(draft.requirements)
    for c in made:
        ctx.say(f"{c['criterion']} {c['id']} {canonical(c['input'])} -> {outcome_text(c['expected'])}  [{', '.join(c['rules'] + c['examples'])}: {', '.join(c['reasons'])}]")
    ctx.say(f"{len(made)} cases. Expected outcomes come from the approved table only.")
    result: dict = {"cases": made}
    if ctx.options.write:
        files = generated.render(draft.bindings(), made)
        folder = draft.policy["generated_tests"]
        for name, content in files.items():
            ctx.say(f"\n{folder}/{name}\n{content}")
        if not files:
            raise Incomplete("UNMAPPED", "No criterion is mapped to code.", "Run 'reqverdict map' first.")
        if not ctx.confirmed(f"Write {len(files)} files to {folder}?"):
            return EXIT_INCOMPLETE, result
        result["written"] = generated.write(project.root, folder, files)
        ctx.say("Written. New files change the project content, so recorded evidence becomes stale.")
    return EXIT_OK, result


def cmd_exclude(ctx: Context):
    o = ctx.options
    draft = ctx.project().draft()
    draft.requirement(o.requirement)
    entries = draft.data["exclusions"]["exclusions"]
    entries[:] = [e for e in entries if e["requirement"] != o.requirement]
    if not o.withdraw:
        if not o.reason:
            raise Invalid("INVALID_COMMAND", "An exclusion needs --reason.", "State why the requirement does not apply.")
        entries.append({"requirement": o.requirement, "reason": o.reason})
    draft.save("exclusions")
    ctx.say("Exclusion withdrawn." if o.withdraw else f"Proposed. It has no effect until: reqverdict approve exclusion {o.requirement}")
    return EXIT_OK, {"requirement": o.requirement, "proposed": not o.withdraw}


def cmd_approve(ctx: Context):
    o = ctx.options
    ctx.ui.require_human("Approval")
    project = ctx.project()
    if o.what == "rules":
        result = approvals.approve_rules(project, ctx.ui)
    elif o.what == "plan":
        result = approvals.approve_plan(project, ctx.ui)
    elif not o.id:
        raise Invalid("INVALID_COMMAND", f"'approve {o.what}' needs an ID.", "Run 'reqverdict verify' to see it.")
    elif o.what == "exclusion":
        result = approvals.approve_exclusion(project, ctx.ui, o.id)
    else:
        with project.store() as store:
            finding = next((f for f in evaluate(project, store)["findings"] if f["id"] == o.id), None)
        if finding is None:
            raise Invalid("UNKNOWN_FINDING", f"There is no open finding {o.id}.", "Run 'reqverdict verify' to list findings.")
        result = records.approve_finding(project, ctx.ui, finding)
    ctx.say(f"Recorded: {result['decision']}." + (f" Baseline {result['baseline']} with {result['cases']} cases." if "baseline" in result else ""))
    return (EXIT_OK if result["decision"] == "approved" else EXIT_INCOMPLETE), result


def cmd_profile(ctx: Context):
    o = ctx.options
    project = ctx.project()
    if o.action == "review":
        profile = profiles.review(project, ctx.ui, o.name or "acceptance", o.runner, o.python, o.image)
        ctx.say("Profile saved.")
        return EXIT_OK, {"profile": profile}
    status = profiles.container_status(project)
    everything = profiles.load_all(project)
    ctx.say(f"Isolated runner: {'supported' if status['supported'] else 'UNSUPPORTED'}. {status['reason']}")
    for name, p in everything.items():
        ctx.say(f"  {name}: {p['runner']} {p.get('image_name') or p.get('python')}, reviewed by {p['reviewer']}")
    if not everything:
        ctx.say("No profile has been reviewed. Next: reqverdict profile review acceptance")
    return EXIT_OK, {"containment": status, "profiles": everything}


def cmd_run(ctx: Context):
    o = ctx.options
    cancel = threading.Event()
    previous = signal.signal(signal.SIGINT, lambda *_: cancel.set())
    shown = [time.monotonic()]

    def progress(event: dict) -> None:
        if time.monotonic() - shown[0] > 1:  # Progress appears only when work takes longer than a second.
            shown[0] = time.monotonic()
            print(f"{event['phase']}: {event['done']} of {event['total']}", file=sys.stderr)
    try:
        result = execute.run(ctx.project(), o.profile, wanted=o.select, cancel=cancel, progress=progress)
    finally:
        signal.signal(signal.SIGINT, previous)
    counts = result["counts"]
    rest = counts["total"] - counts["pass"] - counts["fail"]
    ctx.say(f"{result['run']}: {counts['pass']} passed, {counts['fail']} failed, {rest} without a result. "
            f"{'Full' if result['full'] else 'PARTIAL'} scope, trust {result['trust']}, {'isolated' if result['isolated'] else 'NOT isolated'}.")
    ctx.say("Next: reqverdict verify")
    return result["exit_code"], result


def cmd_verify(ctx: Context):
    o = ctx.options
    project = ctx.project()
    with project.store() as store:
        evaluation = evaluate(project, store, release=o.command == "release-check", select=getattr(o, "select", None))
    if o.summary_only:
        result = summary(evaluation)
        ctx.say(f"{result['verdict']}: {result['verified']} verified, {result['failed']} failed, {result['unresolved']} unresolved of {result['applicable']}. "
                + " ".join(result["codes"]))
        return exit_code(evaluation), result
    say_evaluation(ctx, evaluation)
    return exit_code(evaluation), evaluation


def say_evaluation(ctx: Context, e: dict) -> None:
    ctx.say(f"{e['verdict']}: {e['verified']} verified, {e['failed']} failed, {e['unresolved']} unresolved of {e['applicable']} applicable. Scope: {e['scope']}. "
            f"Baseline: {e['baseline'] or 'none'}.")
    for r in e["requirements"]:
        ctx.say(f"\n{r['state']:<{STATE_WIDTH}} {r['id']} [{r['priority'] or 'no priority'}] {one_line(r['text'], 160)}")
        grouped: dict[tuple, list[dict]] = {}
        for x in r["reasons"]:
            grouped.setdefault((x.get("criterion", r["id"]), x["code"]), []).append(x)
        for (key, code), items in grouped.items():
            ctx.say(f"  {code} {key}{f' ({len(items)} items)' if len(items) > 1 else ''}: {items[0]['message']} {items[0]['action']}")
            for x in items[:10]:
                if x.get("finding"):
                    ctx.say(f"    {x['finding']}: {x['detail']}")
        for c in r["criteria"]:
            by_rule = {x["id"]: x for x in c["rules"]}
            for x in [x for x in c["cases"] if x["status"] == "fail"][:20]:
                places = [p for rule in x["rules"] for p in (by_rule.get(rule, {}).get("source") or [])]
                ctx.say(f"    {'' if x['current'] else 'HISTORICAL '}{x['id']} {c['key']} {', '.join(x['rules'])} at {source_text(r, places)}: "
                        f"{canonical(x['input'])} expected {outcome_text(x['expected'])}, observed {outcome_text(x['observed'])} from {x['symbol']}")
    for x in e["excluded"]:
        ctx.say(f"\nEXCLUDED  {x['requirement']}: {x['reason']} (approved by {x['reviewer']})")
    for b in e["blockers"]:
        ctx.say(f"\nBLOCKED   {b['code']}: {b['message']} {b['action']}")
    for x in e["removed"]:
        ctx.say(f"\nHISTORICAL {x['id']} left the scope after {x['baseline']}. Last result: {x['last_result']}.")


def cmd_report(ctx: Context):
    o = ctx.options
    project = ctx.project()
    with project.store() as store:
        evaluation = evaluate(project, store, release=True)
    if o.include_values and not evaluation["policy"]["share_values"]:
        ctx.ui.require_human("Including example values")
        if not ctx.ui.confirm("The report will show inputs, expected and observed values. Have you checked that they are safe to share?"):
            raise Incomplete("NOT_CONFIRMED", "No report was written.")
    result = export(project, evaluation, o.format, pathlib.Path(o.out), include_values=o.include_values, replace=o.force)
    ctx.say(f"Wrote {result['path']} ({result['verdict']}). Values are {'included' if result['values_included'] else 'masked'}.")
    return EXIT_OK, result


def cmd_integrity(ctx: Context):
    project = ctx.project()
    with project.store() as store:
        evaluation = evaluate(project, store)
    for f in evaluation["findings"]:
        ctx.say(f"{f['id']} {f['code']} {f['path']} old line {f['old_line'] or '-'}, new line {f['new_line'] or '-'}: {f['message']}")
    ctx.say(f"{len(evaluation['findings'])} open findings.")
    return (EXIT_INCOMPLETE if evaluation["findings"] else EXIT_OK), {"findings": evaluation["findings"]}


def cmd_status(ctx: Context):
    project = ctx.project()
    draft = project.draft()
    with project.store() as store:
        baseline = store.baseline()
        rules = approvals.rules_digest(draft.requirements, approvals.approved_exclusions(draft, store))
        approved = store.approval("rules", rules) is not None
        pending = approvals.pending(draft, store, baseline) if baseline else None
        runs = store.runs()
    ctx.say(f"Project {project.config['name']}\nBaseline {baseline['baseline_id'] if baseline else 'none'}\nRules approved: {'yes' if approved else 'no'}")
    for r in draft.requirements:
        ctx.say(f"  {r['id']} [{r['priority'] or 'no priority'}] {', '.join(c['id'] + ' ' + c['kind'] for c in r['criteria'])}: {one_line(r['text'], 100)}")
    if pending and (pending["requirements"] or pending["policy"]):
        ctx.say("Waiting for approval: " + ", ".join([*pending["requirements"], *(["policy"] if pending["policy"] else [])]))
    ctx.say(f"{len(runs)} recorded runs.")
    return EXIT_OK, {"project": project.config, "baseline": baseline["baseline_id"] if baseline else None, "rules_approved": approved, "pending": pending,
                     "requirements": draft.requirements, "runs": len(runs)}


def cmd_history(ctx: Context):
    project = ctx.project()
    with project.store() as store:
        runs = [{k: r[k] for k in ("id", "baseline", "profile", "trust", "full", "status", "reason", "started_utc", "ended_utc", "counts")} for r in store.runs()]
        decided = store.rows("SELECT id, baseline, verdict, decision, reviewer, utc, rationale FROM decisions ORDER BY seq")
        approved = store.rows("SELECT kind, subject, decision, reviewer, role, utc, rationale FROM approvals ORDER BY id")
        baselines = store.baseline_ids()
    for a in approved:
        ctx.say(f"{a['utc']} {a['kind']} {a['decision']} by {a['reviewer']} ({a['role']}): {one_line(a['rationale'])}")
    for r in runs:
        ctx.say(f"{r['started_utc']} {r['id']} {r['status']} {r['profile']} {json.dumps(r['counts']) if r['counts'] else r['reason'] or ''}")
    for d in decided:
        ctx.say(f"{d['utc']} {d['id']} {d['decision']} by {d['reviewer']} with verdict {d['verdict']}: {one_line(d['rationale'])}")
    return EXIT_OK, {"approvals": approved, "baselines": baselines, "runs": runs, "decisions": decided}


def cmd_manual(ctx: Context):
    o = ctx.options
    record = records.record_manual(ctx.project(), ctx.ui, o.criterion, o.outcome, o.observation, o.expires, o.artifact)
    ctx.say(f"Recorded {record['id']}.")
    return EXIT_OK, record


def cmd_decision(ctx: Context):
    project = ctx.project()
    with project.store() as store:
        evaluation = evaluate(project, store, release=True)
    result = records.record_decision(project, ctx.ui, evaluation)
    ctx.say(f"Recorded {result['id']}: {result['decision']} with verdict {result['verdict']}.")
    return EXIT_OK, result


def cmd_store(ctx: Context):
    o = ctx.options
    project = ctx.project()
    if o.action == "backup":
        result = retention.backup(project, pathlib.Path(o.file or f"{project.config['name']}-reqverdict-backup.zip").absolute())
        ctx.say(f"Wrote {result['file']}.")
    elif o.action == "restore":
        if not o.file:
            raise Invalid("INVALID_COMMAND", "Name the backup file to restore.")
        result = retention.restore(project, ctx.ui, pathlib.Path(o.file))
        ctx.say(f"Restored {result['baselines']} baselines and {result['runs']} runs.")
    elif o.action == "upgrade":
        project.store(write=True).close()
        result = {"upgraded": True}
        ctx.say("The store is up to date.")
    else:
        with project.store() as store:
            result = retention.purge_plan(project, store)
        if not o.preview:
            result = retention.purge(project, ctx.ui)
        ctx.say(f"{len(result['runs'])} runs and {len(result['manual'])} manual checks {'would be' if o.preview else 'were'} removed. "
                f"{len(result['protected'])} older runs are protected by a decision.")
    return EXIT_OK, result


def cmd_diagnostics(ctx: Context):
    try:
        project = ctx.project()
    except RVError:
        project = None
    status = profiles.container_status(project) if project else {"supported": False}
    bundle = retention.diagnostics(project, status)
    if not ctx.json:
        ctx.say(pretty(bundle))
        ctx.say("This is the complete bundle. Nothing was sent. Save it with: reqverdict diagnostics --format json > diagnostics.json")
    return EXIT_OK, bundle


def cmd_skills(ctx: Context):
    from ..skills import install as skills
    o = ctx.options
    project = ctx.project()
    planned = skills.plan(project, [o.host] if o.host else list(skills.HOSTS))
    for f in planned["files"]:
        ctx.say(f"{f['state']}: {f['path']}")
        if f["diff"]:
            ctx.say(f["diff"])
    if planned["problem"]:
        ctx.say(f"WARNING {planned['problem']}")
    result = {"files": [{k: f[k] for k in ("path", "state")} for f in planned["files"]], "problem": planned["problem"], "written": []}
    if o.preview or all(f["state"] == "same" for f in planned["files"]):
        ctx.say("Nothing was written.")
        return EXIT_OK, result
    if any(f["state"] == "modified" for f in planned["files"]) and not o.force:
        skills.install(project, planned, force=False)
    if not ctx.confirmed(f"Copy these files into {project.root}?"):
        return EXIT_INCOMPLETE, result
    result["written"] = skills.install(project, planned, force=o.force)
    ctx.say(f"Wrote {len(result['written'])} files. A skill grants no permission and changes no agent settings.")
    return EXIT_OK, result


def cmd_ai(ctx: Context):
    from ..ai import assist, ledger, settings
    o = ctx.options
    if o.action == "status":
        now = settings.load()
        ctx.say(f"Network mode: {settings.network_mode()}")
        for name, p in now["profiles"].items():
            ctx.say(f"  {name}: {p['provider']} {p['model']}")
        ctx.say(f"Limits: {json.dumps(now['limits'])}")
        return EXIT_OK, {"network": settings.network_mode(), **now}
    if o.action == "usage":
        rows = ledger.entries()
        for r in rows:
            ctx.say(f"{r['utc']} {r['adapter']} {r['model']} {r['action']} {r['outcome']} in {r['input_tokens'] if r['input_tokens'] is not None else 'unknown'} "
                    f"out {r['output_tokens'] if r['output_tokens'] is not None else 'unknown'}")
        ctx.say(f"{len(rows)} requests in the last {ledger.RETENTION_DAYS} days. No prompts or answers are kept.")
        return EXIT_OK, {"usage": rows}
    ctx.ui.require_human("AI setup and use")
    if not o.name:
        raise Invalid("INVALID_COMMAND", f"'ai {o.action}' needs a name.", "Run 'reqverdict ai --help'.")
    if o.action == "remove":
        settings.remove(o.name)
        ctx.say(f"Removed the AI profile {o.name}.")
        return EXIT_OK, {"removed": o.name}
    if o.action == "configure":
        if not o.provider or not o.model:
            raise Invalid("INVALID_COMMAND", "Choose --provider and --model yourself. There is no default.")
        values = {k: v for k, v in (("provider", o.provider), ("model", o.model), ("endpoint", o.endpoint), ("effort", o.effort)) if v}
        if (o.input_price is None) != (o.output_price is None):
            raise Invalid("INVALID_COMMAND", "Give both --input-price and --output-price.")
        if o.input_price is not None:
            values["pricing"] = {"input_per_million": o.input_price, "output_per_million": o.output_price}
        limits = {k: v for k, v in (("daily_requests", o.daily_requests), ("daily_cost", o.daily_cost), ("input_tokens", o.max_input), ("output_tokens", o.max_output),
                                    ("timeout_seconds", o.timeout)) if v is not None}
        ctx.say(f"AI profile {o.name}: {json.dumps(values)}\nLimits: {json.dumps(settings.load()['limits'] | limits)}")
        ctx.say("Requests leave this computer only after you confirm each one. Your provider account is charged." if o.provider != "local" else
                "Requests go to a server on this computer. ReqVerdict cannot check whether that server uses the network. Deny its external traffic yourself.")
        if not ctx.ui.confirm("Save this profile?"):
            return EXIT_INCOMPLETE, {"saved": False}
        settings.configure(o.name, values, limits)
        return EXIT_OK, {"saved": True}
    if o.action == "test":
        prepared = assist.prepare_test(o.name)
        project = None
    else:
        if not o.profile:
            raise Invalid("INVALID_COMMAND", f"'ai {o.action}' needs --profile.", "Example: reqverdict ai suggest-examples BR-004/AC-01 --profile work")
        project = ctx.project()
        evaluation = None
        if o.action == "explain-finding":
            with project.store() as store:
                evaluation = evaluate(project, store)
        prepared = assist.prepare(project, o.action, o.name, o.profile, evaluation=evaluation, include_code=o.include_code)
    shown = prepared.preview()
    ctx.ui.show(f"Provider: {shown['provider']}\nModel: {shown['model']}\nDestination: {shown['destination']}\nHeaders, without authentication: {json.dumps(shown['headers'])}\n"
                f"Data categories: {', '.join(shown['data_categories'])}\nPayload:\n{shown['payload'] or '(empty)'}\n\nSize: {shown['input_bytes']} bytes, at most about "
                f"{shown['input_tokens_estimate']} input tokens. Maximum output: {shown['max_output_tokens']} tokens."
                + (f" Estimated maximum cost: {shown['cost_estimate']}." if shown["cost_estimate"] is not None else "") + f"\n{shown['note']}")
    if not ctx.ui.confirm("Send exactly this request?"):
        raise Cancelled("Nothing was sent.")
    key = None if shown["provider"] == "local" else ctx.ui.ask_secret(f"API key for {shown['provider']} (hidden, used once, not stored): ")
    cancel = threading.Event()
    previous = signal.signal(signal.SIGINT, lambda *_: cancel.set())
    try:
        result = assist.send(prepared, shown["token"], key, cancel)
    finally:
        del key
        signal.signal(signal.SIGINT, previous)
    if project is None:
        ctx.say(result["message"])
        return EXIT_OK, result
    origin = result["provenance"]
    ctx.say(f"Suggestion from {origin['provider']} {origin['model']}. It is not verified and has no authority.")
    if o.action == "explain-finding":
        ctx.say(result["answer"]["explanation"])
        for check in result["answer"]["checks"]:
            ctx.say(f"  check: {check}")
        return EXIT_OK, result
    offered = assist.choices(project, result)
    for number, c in enumerate(offered, 1):
        ctx.say(f"{number}. {c['change']}{'  UNUSABLE: ' + c['problem'] if c['problem'] else ''}")
    picked = ctx.ui.ask("Numbers to add to the draft, separated by commas (empty for none): ") if any(not c["problem"] for c in offered) else ""
    accepted = []
    if picked:
        try:
            numbers = [int(n) for n in picked.split(",")]
        except ValueError:
            raise Invalid("INVALID_CHOICE", "Enter numbers separated by commas.") from None
        accepted = assist.accept(project, result, numbers)
        ctx.say(f"Added {len(accepted)} to the draft. They need the normal approvals. A new import of the same document replaces them.")
    return EXIT_OK, result | {"accepted": accepted}


def cmd_rpc(ctx: Context):
    from . import rpc  # Only the editor needs it.
    return rpc.serve(), {}


def build_parser() -> argparse.ArgumentParser:
    parser = _Parser(prog="reqverdict", description="Verify code against approved business rules, offline.")
    parser.add_argument("--version", action="version", version=f"reqverdict {__version__}")
    parser.add_argument("--project", help="project folder (default: search upward from the current folder)")
    commands = parser.add_subparsers(dest="command", required=True, metavar="command", parser_class=_Parser)

    def add(name: str, run, help_: str, *, writes: bool = False) -> argparse.ArgumentParser:
        p = commands.add_parser(name, help=help_, description=help_)
        p.set_defaults(run=run, yes=False)
        p.add_argument("--project", default=argparse.SUPPRESS, help="project folder")
        if name != "report":
            p.add_argument("--format", choices=("text", "json"), default="text", help="json prints one object on stdout")
        if writes:
            p.add_argument("--yes", action="store_true", help="write after showing the preview, without asking")
        return p

    p = add("init", cmd_init, "Preview and create a project.", writes=True)
    p.add_argument("--name")
    p = add("import", cmd_import, "Stage an XLSX, CSV, Markdown or JSON document and save it to the draft.", writes=True)
    p.add_argument("file")
    p.add_argument("--sheet", action="append", help="worksheet to import (repeat for several)")
    p.add_argument("--map", action="append", metavar="FIELD=COLUMN", help="map a field to a column title")
    p.add_argument("--remap", action="store_true", help="accept a changed header row")
    p.add_argument("--replaces", metavar="FILE", help="earlier source file that this one supersedes")
    p.add_argument("--allow-rejected", action="store_true", help="save the accepted rows although others were rejected")
    p.add_argument("--preview", action="store_true", help="show the result without saving")
    add("analyze", cmd_analyze, "Check the draft rules for gaps, overlaps and unclear wording.")
    p = add("consolidate", cmd_consolidate, "Merge a redundant rule into an equivalent one.", writes=True)
    p.add_argument("criterion")
    p.add_argument("keep")
    p.add_argument("drop")
    p = add("map", cmd_map, "Bind a requirement to a Python function or a pytest test.")
    p.add_argument("requirement", nargs="?")
    p.add_argument("--symbol", help="package.module:function")
    p.add_argument("--arg", action="append", metavar="INPUT=PARAMETER", help="parameter that receives an input")
    p.add_argument("--test", action="append", metavar="NODE_ID", help="pytest node ID that must also pass")
    p.add_argument("--suggest", action="store_true", help="list likely functions without saving")
    p = add("unmap", cmd_unmap, "Remove bindings from the project manifest.")
    p.add_argument("requirement")
    p.add_argument("target", nargs="?", help="only this symbol or node ID")
    add("index", cmd_index, "Show the static code index and all bindings.")
    p = add("cases", cmd_cases, "Show the generated cases, and optionally write them as pytest files.", writes=True)
    p.add_argument("--preview", action="store_true", help="show only (default)")
    p.add_argument("--write", action="store_true", help="write pytest files to the generated tests folder")
    p = add("exclude", cmd_exclude, "Propose that a requirement does not apply.")
    p.add_argument("requirement")
    p.add_argument("--reason")
    p.add_argument("--withdraw", action="store_true")
    p = add("approve", cmd_approve, "Review and approve in an interactive terminal.")
    p.add_argument("what", choices=("rules", "plan", "exclusion", "finding"))
    p.add_argument("id", nargs="?")
    p = add("profile", cmd_profile, "List or review execution profiles.")
    p.add_argument("action", choices=("list", "review"))
    p.add_argument("name", nargs="?")
    p.add_argument("--runner", choices=("local", "container"))
    p.add_argument("--python", help="absolute path to the interpreter of a local profile")
    p.add_argument("--image", help="local image name of a container profile")
    p = add("run", cmd_run, "Execute the approved cases and mapped tests.")
    p.add_argument("--profile", default="acceptance")
    p.add_argument("--select", action="append", metavar="ID", help="only this requirement or criterion")
    for name, text in (("verify", "Recompute freshness and evaluate the recorded evidence."),
                       ("release-check", "Evaluate the full release scope, trust and isolation.")):
        p = add(name, cmd_verify, text)
        p.add_argument("--summary-only", action="store_true", help="counts and fixed codes only")
        if name == "verify":
            p.add_argument("--select", action="append", metavar="ID", help="only this requirement")
    p = add("report", cmd_report, "Export the traceability matrix.")
    p.add_argument("--format", choices=tuple(FORMATS), default="xlsx")
    p.add_argument("--out", required=True)
    p.add_argument("--include-values", action="store_true", help="show example values after a local review")
    p.add_argument("--force", action="store_true", help="replace an existing report")
    add("integrity", cmd_integrity, "Compare protected tests with the current ones.")
    add("status", cmd_status, "Show the draft, the baseline and pending approvals.")
    add("history", cmd_history, "List approvals, runs and decisions.")
    p = add("manual", cmd_manual, "Record a manual check.")
    p.add_argument("action", choices=("record",))
    p.add_argument("criterion")
    p.add_argument("--outcome", required=True, choices=("pass", "fail"))
    p.add_argument("--observation", required=True)
    p.add_argument("--expires", required=True, metavar="UTC")
    p.add_argument("--artifact", help="project file or URL")
    p = add("decision", cmd_decision, "Record an external release decision.")
    p.add_argument("action", choices=("record",))
    p = add("store", cmd_store, "Back up, restore, upgrade or purge the protected store.")
    p.add_argument("action", choices=("backup", "restore", "upgrade", "purge"))
    p.add_argument("file", nargs="?")
    p.add_argument("--preview", action="store_true", help="list what purge would remove")
    add("diagnostics", cmd_diagnostics, "Show a diagnostic bundle without project content.")
    p = add("skills", cmd_skills, "Install the Claude Code and Codex skills in this project.", writes=True)
    p.add_argument("action", choices=("install",))
    p.add_argument("--host", choices=("claude", "codex"))
    p.add_argument("--preview", action="store_true")
    p.add_argument("--force", action="store_true", help="replace modified skill files")
    p = add("ai", cmd_ai, "Optional AI assistance. It is off until you configure a profile, and each request is previewed.")
    p.add_argument("action", choices=("status", "configure", "remove", "test", "usage", "draft-criteria", "suggest-mapping", "suggest-examples", "explain-finding"))
    p.add_argument("name", nargs="?", metavar="NAME", help="AI profile, or the requirement or criterion for an assisted action")
    p.add_argument("--profile", help="AI profile for an assisted action")
    p.add_argument("--include-code", action="store_true", help="add the source code of the bound functions to explain-finding")
    p.add_argument("--provider", choices=("openai", "anthropic", "local"))
    p.add_argument("--model")
    p.add_argument("--endpoint", help="loopback address of a local model server")
    p.add_argument("--effort", choices=("low", "medium", "high"))
    p.add_argument("--daily-requests", type=int)
    p.add_argument("--daily-cost", type=float)
    p.add_argument("--input-price", type=float, help="price of one million input tokens")
    p.add_argument("--output-price", type=float, help="price of one million output tokens")
    p.add_argument("--max-input", type=int)
    p.add_argument("--max-output", type=int)
    p.add_argument("--timeout", type=int)
    add("rpc", cmd_rpc, "Serve JSON-RPC 2.0 on standard input and output for an editor.")
    return parser


def _failure(exc: RVError, argv: list[str]) -> dict:
    """The one JSON object of a failed machine-mode command."""
    if "--summary-only" not in argv:
        return {"schema_version": 1, "kind": "error", "error": exc.as_dict()}
    verdict, code = {EXIT_CANCELLED: ("CANCELLED", "CANCELLED"), EXIT_INVALID: ("INVALID", "INVALID_INPUT"), EXIT_INCOMPLETE: ("INCOMPLETE", "INVALID_INPUT")}.get(
        exc.exit_code, ("ERROR", "INTERNAL_ERROR"))
    release = "release-check" in argv
    return {"schema_version": 1, "operation": "release-check" if release else "verify", "scope": "release" if release else "baseline", "verdict": verdict,
            "applicable": 0, "verified": 0, "failed": 0, "unresolved": 0, "codes": [code]}


def main(argv: list[str] | None = None, ui: Interaction | None = None) -> int:
    argv = sys.argv[1:] if argv is None else argv
    for stream in (sys.stdout, sys.stderr):
        if hasattr(stream, "reconfigure"):
            stream.reconfigure(encoding="utf-8", errors="replace")
    machine = "--format=json" in argv or any(a == "--format" and b == "json" for a, b in zip(argv, argv[1:])) and "report" not in argv
    try:
        options = build_parser().parse_args(argv)
        ctx = Context(options, ui)
        # Only commands that ask nothing. A notice must not appear in the middle of a prompt.
        notice = threading.Timer(1, lambda: print(f"Working on '{options.command}' ...", file=sys.stderr, flush=True))
        notice.daemon = True
        silent = options.command in ("verify", "release-check", "analyze", "index", "integrity", "status", "history", "diagnostics")
        if sys.stderr.isatty() and (silent or options.command == "report" and not options.include_values):
            notice.start()
        try:
            code, result = options.run(ctx)
        finally:
            notice.cancel()
        if ctx.json:
            print(json.dumps(result if "schema_version" in result else {"schema_version": 1, **result}, ensure_ascii=False))
        return code
    except RVError as exc:
        error = exc
    except KeyboardInterrupt:
        error = Cancelled()
    except BrokenPipeError:
        return EXIT_ERROR
    except Exception as exc:  # A defect must never look like a pass, and its text may contain project data.
        error = Internal("INTERNAL_ERROR", f"Unexpected {type(exc).__name__}.", "Report it with the output of 'reqverdict diagnostics'.")
    if machine:
        print(json.dumps(_failure(error, argv), ensure_ascii=False))
    if "--summary-only" in argv:
        print(f"error: {error.code}", file=sys.stderr)
    else:
        print(plain(f"{error.code}: {error.message} {error.action}".strip()), file=sys.stderr)
    return error.exit_code


__all__ = ["main", "build_parser", "EXIT_FAILED"]
