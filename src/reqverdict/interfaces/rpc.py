"""JSON-RPC 2.0 over standard input and output, one UTF-8 object per line (IF-03).

The server has no approval method and no shell method. Approvals happen only in a terminal.
"""

from __future__ import annotations

import json
import pathlib
import secrets
import sys
import threading
import time
from typing import Any, Callable

from .. import __version__
from ..core.canonical import digest, loads_strict
from ..core.errors import Cancelled, Invalid, RVError
from ..core.files import inside
from ..evidence.evaluate import evaluate, exit_code, summary
from ..importers import import_file, read_source
from ..project.draft import Project, diff
from ..reports.export import export
from ..rules import analysis, cases, model
from ..ai import assist
from ..ai import settings as ai_settings
from ..codemap import bindings as binding_rules
from ..runner import execute, profiles

PROTOCOL = 1
LIMIT = 1024 * 1024
PARSE_ERROR, INVALID_REQUEST, METHOD_NOT_FOUND, INVALID_PARAMS, SERVER_ERROR = -32700, -32600, -32601, -32602, -32000


class _Problem(Exception):
    def __init__(self, code: int, message: str):
        super().__init__(message)
        self.code, self.message = code, message


def _params(params: Any, required: dict[str, type], optional: dict[str, type] | None = None) -> dict:
    """Every parameter is checked by name and type. Unknown names are refused."""
    optional = optional or {}
    if params is None:
        params = {}
    if not isinstance(params, dict):
        raise _Problem(INVALID_PARAMS, "Parameters must be an object.")
    unknown = set(params) - set(required) - set(optional)
    missing = set(required) - set(params)
    if unknown or missing:
        raise _Problem(INVALID_PARAMS, f"{'Unknown' if unknown else 'Missing'} parameter: {sorted(unknown or missing)[0][:60]}.")
    for name, value in params.items():
        wanted = (required | optional)[name]
        if type(value) is not wanted or (wanted is str and len(value) > 4096) or (
                wanted is list and (len(value) > 1000 or not all(isinstance(v, str) and len(v) <= 1000 for v in value))):
            raise _Problem(INVALID_PARAMS, f"Parameter {name} has the wrong type or size.")
    return params


class Server:
    def __init__(self, source, sink):
        self.source, self.sink = source, sink
        self.ready = False
        self.project: Project | None = None
        self._write = threading.Lock()
        self._runs: dict[str, threading.Event] = {}
        self._staged: dict[str, tuple] = {}
        self._run_thread: threading.Thread | None = None
        self._prepared: Any = None
        self._answer: tuple[str, dict] | None = None
        self._ai_cancel: threading.Event | None = None
        self.methods: dict[str, Callable[[Any], Any]] = {
            "initialize": self.initialize, "project.open": self.project_open, "project.state": self.state, "rules.analyze": self.analyze,
            "import.preview": self.import_preview, "import.apply": self.import_apply, "mapping.suggest": self.mapping_suggest, "mapping.set": self.mapping_set,
            "cases.preview": self.cases_preview, "run.start": self.run_start, "run.cancel": self.run_cancel, "evidence.verify": self.verify,
            "report.export": self.report, "ai.status": self.ai_status, "ai.configure": self.ai_configure,
            "ai.remove": self.ai_remove, "ai.prepare": self.ai_prepare, "ai.send": self.ai_send, "ai.cancel": self.ai_cancel, "ai.accept": self.ai_accept, "source.preview": self.source_preview, "shutdown": self.shutdown,
        }

    # Transport ---------------------------------------------------------------------------------------------------------

    def send(self, message: dict) -> None:
        data = json.dumps({"jsonrpc": "2.0", **message}, ensure_ascii=False).encode("utf-8", "replace") + b"\n"
        if len(data) > LIMIT:
            data = json.dumps({"jsonrpc": "2.0", "id": message.get("id"), "error": {
                "code": SERVER_ERROR, "message": "The result is larger than 1 MiB.",
                "data": {"code": "RESULT_TOO_LARGE", "action": "Use the command line, or select fewer requirements."}}}).encode() + b"\n"
        with self._write:
            self.sink.write(data)
            self.sink.flush()

    def serve(self) -> int:
        while True:
            line = self.source.readline(LIMIT + 1)
            if not line:
                break
            if len(line) > LIMIT:
                while line and not line.endswith(b"\n"):  # Skip the rest without storing it.
                    line = self.source.readline(LIMIT)
                self.send({"id": None, "error": {"code": INVALID_REQUEST, "message": "The message is larger than 1 MiB."}})
                continue
            if line.strip() and self.handle(line) is False:
                break
        if self._ai_cancel:
            self._ai_cancel.set()
        for event in list(self._runs.values()):  # The editor closed. Stop our own children before leaving.
            event.set()
        if self._run_thread:
            self._run_thread.join(15)
        return 0

    def handle(self, line: bytes) -> bool:
        ident: Any = None
        reply = True
        try:
            try:
                message = loads_strict(line, "message")
            except Invalid:
                raise _Problem(PARSE_ERROR, "The message is not valid JSON.") from None
            if not isinstance(message, dict) or message.get("jsonrpc") != "2.0" or not isinstance(message.get("method"), str) or \
                    set(message) - {"jsonrpc", "id", "method", "params"}:
                raise _Problem(INVALID_REQUEST, "The message is not a JSON-RPC 2.0 request.")
            reply = "id" in message
            if reply and (isinstance(message["id"], bool) or not isinstance(message["id"], (int, str)) or len(str(message["id"])) > 100):
                raise _Problem(INVALID_REQUEST, "The request ID must be a string or an integer.")
            ident = message.get("id")
            method = self.methods.get(message["method"])
            if method is None:
                raise _Problem(METHOD_NOT_FOUND, "There is no such method.")
            if not self.ready and message["method"] != "initialize":
                raise _Problem(INVALID_REQUEST, "Send initialize first.")
            result = method(message.get("params"))
            if reply:
                self.send({"id": ident, "result": result})
            return message["method"] != "shutdown"
        except _Problem as exc:
            error = {"code": exc.code, "message": exc.message}
        except RVError as exc:
            error = {"code": SERVER_ERROR, "message": exc.message, "data": exc.as_dict() | {"exit_code": exc.exit_code}}
        except Exception as exc:
            error = {"code": SERVER_ERROR, "message": "Internal error.", "data": {"code": "INTERNAL_ERROR", "detail": type(exc).__name__, "exit_code": 4,
                                                                                 "action": "Restart the ReqVerdict core."}}
        if reply or ident is None and error["code"] in (PARSE_ERROR, INVALID_REQUEST):
            self.send({"id": ident, "error": error})
        return True

    def opened(self) -> Project:
        if self.project is None:
            raise _Problem(INVALID_REQUEST, "Open a project first.")
        return self.project

    # Methods -----------------------------------------------------------------------------------------------------------

    def initialize(self, params: Any) -> dict:
        given = _params(params, {"protocol_version": int}, {"client": str})
        if self.ready:
            raise _Problem(INVALID_REQUEST, "The session is already initialized.")
        if given["protocol_version"] != PROTOCOL:
            raise Invalid("PROTOCOL_MISMATCH", f"This core uses protocol {PROTOCOL}. The client asked for {given['protocol_version']}.",
                          "Install matching versions of the extension and the core.")
        self.ready = True
        return {"protocol_version": PROTOCOL, "core_version": __version__, "methods": sorted(self.methods)}

    def shutdown(self, params: Any) -> None:
        _params(params, {})

    def project_open(self, params: Any) -> dict:
        given = _params(params, {"root": str})
        root = pathlib.Path(given["root"])
        if not root.is_absolute() or not root.is_dir():
            raise Invalid("INVALID_ROOT", "The project root must be an absolute path to a folder.")
        if any(self._runs.values()):
            raise Invalid("RUN_IN_PROGRESS", "A run is in progress.", "Cancel it before opening another project.")
        self.project = Project(root)  # Exactly this folder. Parent folders are never searched, which keeps workspaces apart.
        self._staged.clear()
        return {"name": self.project.config["name"], "root": str(self.project.root), "profiles": sorted(profiles.load_all(self.project))}

    def state(self, params: Any) -> dict:
        """Everything that the sidebar shows, from one evaluation."""
        _params(params, {})
        project = self.opened()
        with project.store() as store:
            evaluation = evaluate(project, store, release=True)
        draft = project.draft()
        found = analysis.analyze(draft.requirements)
        listed = profiles.load_all(project)
        index = draft.index()
        symbols = {s: {"path": e["path"], "line": e["line"]} for s, e in index["symbols"].items()}
        used = {c["symbol"] for r in evaluation["requirements"] for k in r["criteria"] for c in k["cases"]} | {b["symbol"] for b in draft.bindings()["symbols"]}
        tests = {t["id"] for r in evaluation["requirements"] for k in r["criteria"] for t in k["tests"]}
        nodes = {n: {"path": e["path"], "line": e["line"]} for n, e in index["tests"].items() if any(t == n or t.startswith(n + "[") for t in tests)}
        fixed = {"exit_code": exit_code(evaluation), "analysis": found,
                "profiles": {n: {"runner": p["runner"]} for n, p in listed.items()}, "symbols": {s: symbols[s] for s in used if s in symbols}, "tests": nodes,
                "problems": draft.bindings()["problems"], "unresolved": len(draft.data["requirements"]["unresolved"]), "network": ai_settings.network_mode(),
                "draft": [{"id": r["id"], "text": r["text"][:300], "source": r["source"], "criteria": [model.key_of(r, c) for c in r["criteria"] if c["kind"] == "table"]}
                          for r in draft.requirements]}
        return _fit(evaluation, fixed)

    def analyze(self, params: Any) -> dict:
        _params(params, {})
        return analysis.analyze(self.opened().draft().requirements)

    def import_preview(self, params: Any) -> dict:
        given = _params(params, {"path": str}, {"sheets": list, "columns": dict, "remap": bool, "replaces": str})
        project = self.opened()
        path = pathlib.Path(given["path"])
        if not path.is_absolute():
            raise Invalid("INVALID_PATH", "The import path must be absolute.")
        resolved = path.resolve()
        name = resolved.relative_to(project.root).as_posix() if resolved.is_relative_to(project.root) else path.name
        columns = given.get("columns", {})
        if not all(isinstance(v, str) for v in columns.values()):
            raise _Problem(INVALID_PARAMS, "Column titles must be strings.")
        draft = project.draft()
        saved = None if given.get("remap") else draft.saved_columns(given.get("replaces") or name)
        staged = import_file(resolved, name=name, sheets=given.get("sheets"), columns=columns, saved_columns=saved)
        plan = draft.stage(staged, replaces=given.get("replaces"))
        with project.store() as store:
            baseline = store.baseline()
        token = digest([staged.source["digest"], [model.meaning(r) for r in plan["requirements"]]])
        self._staged = {token: (draft, staged, plan, baseline)}  # Only the latest preview can be applied.
        info = staged.summary()
        for key in ("rejected", "ignored", "warnings", "unresolved"):
            info[key + "_count"], info[key] = len(info[key]), info[key][:200]
        return {"token": token, "staged": info, "changes": diff(baseline["requirements"] if baseline else [], plan["requirements"])}

    def import_apply(self, params: Any) -> dict:
        given = _params(params, {"token": str}, {"allow_rejected": bool})
        found = self._staged.get(given["token"])
        if found is None:
            raise Invalid("PREVIEW_EXPIRED", "This preview is no longer current.", "Preview the import again.")
        draft, staged, plan, baseline = found
        draft.apply(staged, plan, baseline, allow_rejected=given.get("allow_rejected", False))
        self._staged.clear()
        return {"requirements": len(plan["requirements"])}

    def mapping_suggest(self, params: Any) -> list:
        _params(params, {})
        draft = self.opened().draft()
        return binding_rules.suggest(draft.requirements, draft.index())

    def mapping_set(self, params: Any) -> dict:
        given = _params(params, {"criterion": str, "symbol": str}, {"args": dict})
        draft = self.opened().draft()
        criterion = next((c for r, c in model.criteria_of(draft.requirements) if model.key_of(r, c) == given["criterion"] and c["kind"] == "table"), None)
        if criterion is None:
            raise Invalid("UNKNOWN_CRITERION", "The draft has no such decision table.")
        arguments = given.get("args", {})
        if not all(isinstance(v, str) for v in arguments.values()):
            raise _Problem(INVALID_PARAMS, "Argument names must be strings.")
        binding_rules.validate_symbol(draft.index(), criterion, given["symbol"], arguments)
        manifest = draft.data["bindings"]["bindings"]
        manifest[:] = [b for b in manifest if not (b["criterion"] == given["criterion"] and b.get("symbol") == given["symbol"])]
        manifest.append({"criterion": given["criterion"], "symbol": given["symbol"]} | ({"args": arguments} if arguments else {}))
        draft.save("bindings")
        return {"mapped": True}

    def cases_preview(self, params: Any) -> dict:
        given = _params(params, {}, {"offset": int, "limit": int})
        offset, limit = max(0, given.get("offset", 0)), min(1000, max(1, given.get("limit", 500)))
        made = cases.generate(self.opened().draft().requirements)
        return {"total": len(made), "offset": offset, "cases": made[offset: offset + limit]}

    def run_start(self, params: Any) -> dict:
        given = _params(params, {"profile": str}, {"select": list})
        project = self.opened()
        if self._runs:
            raise Invalid("RUN_IN_PROGRESS", "A run is in progress.", "Wait for it, or cancel it.")
        profiles.load(project, given["profile"])  # Fail in the reply rather than in a later event.
        token = secrets.token_hex(8)
        cancel = threading.Event()
        self._runs[token] = cancel
        last: list = [None, 0.0]

        def progress(event: dict) -> None:
            """At most ten notifications each second, so a large run cannot flood the editor."""
            now = time.monotonic()
            if event["phase"] != last[0] or event["done"] == event["total"] or now - last[1] > 0.1:
                last[:] = [event["phase"], now]
                self.send({"method": "run.progress", "params": {"token": token, **{k: event[k] for k in ("phase", "done", "total")}}})

        def work() -> None:
            try:
                outcome = {"result": execute.run(project, given["profile"], wanted=given.get("select") or None, cancel=cancel, progress=progress)}
            except Cancelled as exc:
                outcome = {"cancelled": True, "error": exc.as_dict()}
            except RVError as exc:
                outcome = {"error": exc.as_dict() | {"exit_code": exc.exit_code}}
            except Exception as exc:
                outcome = {"error": {"code": "INTERNAL_ERROR", "message": f"Unexpected {type(exc).__name__}.", "action": "Restart the ReqVerdict core.", "exit_code": 4}}
            self._runs.pop(token, None)
            self.send({"method": "run.finished", "params": {"token": token, **outcome}})
        self._run_thread = threading.Thread(target=work, daemon=True)
        self._run_thread.start()
        return {"token": token}

    def run_cancel(self, params: Any) -> dict:
        event = self._runs.get(_params(params, {"token": str})["token"])
        if event:
            event.set()
        return {"cancelling": event is not None}

    def verify(self, params: Any) -> dict:
        given = _params(params, {}, {"release": bool, "select": list, "summary_only": bool})
        project = self.opened()
        with project.store() as store:
            evaluation = evaluate(project, store, release=given.get("release", False), select=given.get("select") or None)
        return summary(evaluation) if given.get("summary_only") else _fit(evaluation)

    def report(self, params: Any) -> dict:
        """Values follow the approved policy only. Showing more needs a person at the command line."""
        given = _params(params, {"format": str, "path": str}, {"replace": bool})
        path = pathlib.Path(given["path"])
        if not path.is_absolute():
            raise Invalid("INVALID_PATH", "The report path must be absolute.")
        project = self.opened()
        with project.store() as store:
            evaluation = evaluate(project, store, release=True)
        return export(project, evaluation, given["format"], path, replace=given.get("replace", False))

    # Optional assistance. The editor shows the preview, asks the user, and passes the key for one request only. ---------------

    def ai_status(self, params: Any) -> dict:
        _params(params, {})
        now = ai_settings.load()
        return {"network": ai_settings.network_mode(), "profiles": now["profiles"], "limits": now["limits"], "actions": assist.ACTIONS}

    def ai_configure(self, params: Any) -> dict:
        given = _params(params, {"name": str, "provider": str, "model": str}, {"endpoint": str, "effort": str})
        ai_settings.configure(given["name"], {k: given[k] for k in ("provider", "model", "endpoint", "effort") if given.get(k)}, {})
        return self.ai_status({})

    def ai_remove(self, params: Any) -> dict:
        ai_settings.remove(_params(params, {"name": str})["name"])
        return self.ai_status({})

    def ai_prepare(self, params: Any) -> dict:
        given = _params(params, {"action": str, "profile": str}, {"target": str, "include_code": bool})
        if given["action"] == "test-connection":
            self._prepared = assist.prepare_test(given["profile"])
        else:
            project = self.opened()
            with project.store() as store:
                evaluation = evaluate(project, store) if given["action"] == "explain-finding" else None
            self._prepared = assist.prepare(project, given["action"], given.get("target", ""), given["profile"], evaluation=evaluation, include_code=given.get("include_code", False))
        return self._prepared.preview()

    def ai_send(self, params: Any) -> dict:
        given = _params(params, {"token": str}, {"key": str})
        prepared, self._prepared = self._prepared, None  # One confirmation allows one request.
        if prepared is None:
            raise Invalid("NOT_CONFIRMED", "There is no prepared request.", "Prepare it again.")
        if self._ai_cancel:
            raise Invalid("AI_BUSY", "Another AI request is in progress.", "Wait for it, or cancel it.")
        cancel = self._ai_cancel = threading.Event()
        project = self.project

        def work() -> None:
            try:
                result = assist.send(prepared, given["token"], given.pop("key", None), cancel)
                offered = assist.choices(project, result) if project and "answer" in result and prepared.action != "explain-finding" else []
                self._answer = (prepared.token, result)
                outcome = {"result": result, "choices": [{k: c[k] for k in ("change", "problem")} for c in offered]}
            except RVError as exc:
                outcome = {"error": exc.as_dict()}
            except Exception as exc:
                outcome = {"error": {"code": "INTERNAL_ERROR", "message": f"Unexpected {type(exc).__name__}.", "action": "Your draft and evidence are unchanged."}}
            self._ai_cancel = None
            self.send({"method": "ai.finished", "params": {"token": prepared.token, **outcome}})
        threading.Thread(target=work, daemon=True).start()
        return {"sending": True}

    def ai_cancel(self, params: Any) -> dict:
        _params(params, {})
        if self._ai_cancel:
            self._ai_cancel.set()
        return {"cancelling": self._ai_cancel is not None}

    def ai_accept(self, params: Any) -> dict:
        given = _params(params, {"token": str, "numbers": list})
        if self._answer is None or self._answer[0] != given["token"]:
            raise Invalid("PREVIEW_EXPIRED", "This suggestion is no longer current.", "Ask for it again.")
        numbers = [int(n) if n.isdecimal() else 0 for n in given["numbers"]]
        accepted = assist.accept(self.opened(), self._answer[1], numbers)
        self._answer = None
        return {"accepted": accepted}

    def source_preview(self, params: Any) -> dict:
        """Read-only worksheet rows around one source row (VS-05)."""
        given = _params(params, {"file": str, "sheet": str, "row": int})
        project = self.opened()
        known = {(r["source"] or {}).get("file") for r in project.draft().requirements}
        with project.store() as store:
            baseline = store.baseline()
        known |= {(r["source"] or {}).get("file") for r in (baseline["requirements"] if baseline else [])}
        if given["file"] not in known:
            raise Invalid("UNKNOWN_SOURCE", "The file is not a source of this project.")
        path = inside(project.root, given["file"])
        from ..importers import workbook
        book = workbook.load(read_source(path))
        try:
            if given["sheet"] not in book.sheetnames:
                raise Invalid("UNKNOWN_SHEET", "The worksheet no longer exists in the source file.")
            sheet = book[given["sheet"]]
            first = max(1, given["row"] - 5)
            numbers = sorted({1, *range(first, min(sheet.max_row, given["row"] + 5) + 1)})
            rows = [{"row": n, "cells": ["" if c.value is None else str(c.value)[:500] for c in sheet[n][:40]]} for n in numbers]
            return {"file": given["file"], "sheet": given["sheet"], "row": given["row"], "rows": rows,
                    "current": any((r["source"] or {}).get("file") == given["file"] and r["source"]["digest"] == _digest(path)
                                   for r in project.draft().requirements)}
        finally:
            book.close()


def _digest(path: pathlib.Path) -> str:
    from ..core.files import hash_file
    return hash_file(path)


def _compact(evaluation: dict, cap: int) -> dict:
    """At most `cap` cases for each criterion, failures first. `cases_total` always gives the true number."""
    out = dict(evaluation)
    out["requirements"] = []
    for requirement in evaluation["requirements"]:
        criteria = []
        for criterion in requirement["criteria"]:
            order = sorted(range(len(criterion["cases"])), key=lambda i: criterion["cases"][i]["status"] == "pass")[:cap]
            criteria.append(criterion | {"cases": [criterion["cases"][i] for i in sorted(order)], "cases_total": len(criterion["cases"]),
                                         "rules": criterion["rules"] if cap else []})
        out["requirements"].append(requirement | {"criteria": criteria, "reasons": requirement["reasons"][:cap or 1],
                                                  "text": requirement["text"] if cap else requirement["text"][:120]})
    return out


def _fit(evaluation: dict, around: dict | None = None) -> dict:
    """Large projects lose case detail in the editor, never a verdict, a count or a requirement."""
    for cap in (200, 25, 5, 1, 0):
        shown = _compact(evaluation, cap)
        out = {**around, "evaluation": shown} if around is not None else shown
        if len(json.dumps(out, ensure_ascii=False).encode("utf-8", "replace")) < LIMIT - 4096:
            break
    return out


def serve() -> int:
    source, sink = sys.stdin.buffer, sys.stdout.buffer
    sys.stdout = sys.stderr  # A stray print must never corrupt the protocol.
    return Server(source, sink).serve()
