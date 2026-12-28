"""Bindings between criteria, callables and pytest nodes (TS-02). Everything here is a draft until a reviewer approves it."""

from __future__ import annotations

import re

from ..core.canonical import digest
from ..core.errors import Invalid
from ..rules.model import criteria_of, key_of


def validate_symbol(index: dict, criterion: dict, symbol: str, args: dict[str, str] | None) -> dict:
    """Check that the approved inputs can be passed to the callable. Returns the call description."""
    entry = index["symbols"].get(symbol)
    if entry is None:
        if ":" not in symbol:
            raise Invalid("INVALID_SYMBOL", f"{symbol!r} is not a symbol.", "Use package.module:function.")
        raise Invalid("UNKNOWN_SYMBOL", f"{symbol} is not defined in the project.", "Name the module that defines it, not one that re-exports it.")
    if entry["async"] or entry["generator"]:
        raise Invalid("UNSUPPORTED_CALLABLE", f"{symbol} is not a synchronous function.", "Bind a synchronous wrapper.")
    if entry["kind"] not in ("function", "staticmethod", "classmethod"):
        raise Invalid("UNSUPPORTED_CALLABLE", f"{symbol} is a {entry['kind']}.", "Bind a module function, static method or class method.")
    names = {p["name"]: p for p in entry["params"]["names"]}
    inputs = [i["name"] for i in criterion["inputs"]]
    unknown = set(args or {}) - set(inputs)
    if unknown:
        raise Invalid("UNKNOWN_INPUT", f"{sorted(unknown)[0]} is not an input of this criterion.", "Inputs: " + ", ".join(inputs))
    call = []
    for name in inputs:
        parameter = (args or {}).get(name, name)
        if parameter not in names and not entry["params"]["kwargs"]:
            raise Invalid("ARGUMENT_MISMATCH", f"{symbol} has no parameter {parameter!r} for the input {name}.",
                          f"Map it with --arg {name}=<parameter>. Parameters: {', '.join(names) or 'none'}.")
        call.append({"input": name, "param": parameter, "positional": names.get(parameter, {}).get("positional", False)})
    used = [c["param"] for c in call]
    if len(set(used)) != len(used):
        raise Invalid("ARGUMENT_MISMATCH", "Two inputs use the same parameter.", "Map each input to its own parameter.")
    unfilled = [p["name"] for p in names.values() if p["required"] and p["name"] not in used]
    if unfilled:
        raise Invalid("ARGUMENT_MISMATCH", f"{symbol} also requires {', '.join(unfilled)}.", "Bind a wrapper that takes only the approved inputs.")
    order = [p["name"] for p in entry["params"]["names"]]
    return {"path": entry["path"], "call": sorted(call, key=lambda c: order.index(c["param"]) if c["param"] in order else len(order))}


def resolve(requirements: list[dict], manifest: dict, index: dict) -> dict:
    """Combine the manifest and source tags. Anything that cannot be resolved is a problem, never a guess."""
    by_key = {key_of(r, c): c for r, c in criteria_of(requirements)}
    symbols: dict[tuple, dict] = {}
    tests: dict[tuple, dict] = {}
    problems: list[dict] = []

    def problem(code: str, message: str, criterion: str | None = None, **extra) -> None:
        problems.append({"code": code, "message": message, "criterion": criterion, **extra})

    def bind_symbol(key: str, symbol: str, args: dict | None, origin: str) -> None:
        found = validate_symbol(index, by_key[key], symbol, args)
        record = {"criterion": key, "symbol": symbol, "path": found["path"], "call": found["call"]}
        item = symbols.setdefault((key, symbol), {"id": "B-" + digest(record)[:12], **record, "origins": []})
        if item["call"] != record["call"]:
            raise Invalid("CONFLICTING_BINDING", f"{symbol} is bound to {key} with two different argument maps.", "Remove one binding.")
        item["origins"].append(origin)

    def bind_test(key: str, node_id: str, origin: str) -> None:
        base = node_id.split("[", 1)[0]
        if base not in index["tests"]:
            raise Invalid("UNKNOWN_TEST", f"{node_id} is not a test in the project.", "Use a pytest node ID such as tests/test_a.py::test_b.")
        item = tests.setdefault((key, node_id), {"criterion": key, "node_id": node_id, "path": index["tests"][base]["path"], "origins": []})
        item["origins"].append(origin)

    for entry in manifest["bindings"]:
        key = entry["criterion"]
        if key not in by_key:
            problem("UNKNOWN_CRITERION", f"The manifest binds {key}, which is not in the draft.", key)
        elif by_key[key]["kind"] != "table":
            problem("NOT_AUTOMATED", f"{key} is {by_key[key]['kind']} and cannot be bound to code.", key)
        else:
            try:
                if "symbol" in entry:
                    bind_symbol(key, entry["symbol"], entry.get("args"), "manifest")
                else:
                    bind_test(key, entry["node_id"], "manifest")
            except Invalid as exc:
                problem(exc.code, exc.message, key)
    manual = {(k, s) for (k, s) in symbols}
    for tag in index["tags"]:
        name = tag["requirement"]
        keys = [k for k in by_key if (k == name or k.split("/")[0] == name) and by_key[k]["kind"] == "table"]
        if not keys:
            problem("UNKNOWN_CRITERION", f"The tag names {name}, which has no decision table in the draft.", None, path=tag["path"], line=tag["line"])
        for key in keys:
            origin = f"{tag['path']}:{tag['line']}"
            try:
                if "node_id" in tag:
                    bind_test(key, tag["node_id"], "tag")
                elif (key, tag["symbol"]) in manual:
                    symbols[(key, tag["symbol"])]["origins"].append("tag")  # The manifest already gives the argument map.
                else:
                    bind_symbol(key, tag["symbol"], None, "tag")
            except Invalid as exc:
                problem(exc.code, f"{exc.message} (tag at {origin})", key, path=tag["path"], line=tag["line"])
    bound = {k for k, _ in symbols}
    return {
        "symbols": sorted(symbols.values(), key=lambda b: b["id"]),
        "tests": sorted(tests.values(), key=lambda t: (t["criterion"], t["node_id"])),
        "problems": problems,
        "unmapped": [k for k, c in by_key.items() if c["kind"] == "table" and k not in bound],
    }


def binding_meaning(resolved: dict) -> dict:
    """The approved part of the bindings. Line numbers and origins may change without a new review."""
    return {"symbols": [{k: b[k] for k in ("id", "criterion", "symbol", "path", "call")} for b in resolved["symbols"]],
            "tests": [{k: t[k] for k in ("criterion", "node_id", "path")} for t in resolved["tests"]]}


_STOP = {"the", "a", "an", "of", "to", "and", "or", "is", "are", "for", "in", "on", "with", "get", "set", "that", "receive", "usd"}


def _words(text: str) -> set[str]:
    parts = re.findall(r"[A-Z]+(?![a-z])|[A-Z]?[a-z]+", text.replace("_", " "))
    return {re.sub(r"(?<!s)s$", "", p.lower()) for p in parts if len(p) > 2} - _STOP


def suggest(requirements: list[dict], index: dict, limit: int = 5) -> list[dict]:
    """Rank callables by shared words. Suggestions are never added to the manifest automatically."""
    out = []
    for requirement, criterion in criteria_of(requirements):
        if criterion["kind"] != "table":
            continue
        inputs = {i["name"] for i in criterion["inputs"]}
        wanted = _words(f"{requirement['title']} {requirement['text']} {criterion['text']}") | {w for i in inputs for w in _words(i)}
        ranked = []
        for symbol, entry in index["symbols"].items():
            if entry["path"].startswith("tests/") or entry["kind"] == "nested" or entry["async"]:
                continue
            params = {p["name"] for p in entry["params"]["names"]}
            shared = wanted & (_words(symbol) | {w for p in params for w in _words(p)})
            score = len(shared) + 3 * len(inputs & params)
            if score:
                ranked.append({"symbol": symbol, "path": entry["path"], "line": entry["line"], "score": score,
                               "reason": "shares " + ", ".join(sorted(shared | (inputs & params)))})
        ranked.sort(key=lambda r: (-r["score"], r["symbol"]))
        out.append({"criterion": key_of(requirement, criterion), "candidates": ranked[:limit]})
    return out
