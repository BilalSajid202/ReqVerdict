"""Pure request builders and response readers. This module opens no connection.

The wire formats were checked against the provider documentation in December 2026:
Anthropic Messages API, version 2026-10-21, with output_config.format. OpenAI Responses API with text.format. The local
adapter uses the chat completions shape that same-host model servers offer.
"""

from __future__ import annotations

import dataclasses
import json
import urllib.parse

from ..core.canonical import MAX_SAFE_INT
from ..core.errors import Internal

ANTHROPIC_VERSION = "2026-10-21"
HOSTS = {"openai": "api.openai.com", "anthropic": "api.anthropic.com"}  # The only external destinations that exist.
_LOCAL_ONLY = {"minLength", "maxLength", "minItems", "maxItems", "pattern", "minimum", "maximum", "uniqueItems"}


@dataclasses.dataclass(frozen=True)
class Request:
    provider: str
    method: str
    host: str
    port: int
    path: str
    headers: tuple[tuple[str, str], ...]  # Never contains authentication.
    body: bytes

    @property
    def url(self) -> str:
        return f"{'http' if self.provider == 'local' else 'https'}://{self.host}{'' if self.port == 443 else f':{self.port}'}{self.path}"


@dataclasses.dataclass(frozen=True)
class Reply:
    outcome: str  # ok, truncated, refused or malformed
    text: str
    usage: dict


def wire_schema(schema: dict) -> dict:
    """Limits that providers do not all enforce are checked locally and are not sent."""
    if isinstance(schema, dict):
        # The keys below "properties" are field names, and a field may be called "minimum".
        return {k: {n: wire_schema(f) for n, f in v.items()} if k == "properties" else wire_schema(v) for k, v in schema.items() if k not in _LOCAL_ONLY}
    return [wire_schema(v) for v in schema] if isinstance(schema, list) else schema


def _address(profile: dict) -> tuple[str, int, str]:
    if profile["provider"] in HOSTS:
        return HOSTS[profile["provider"]], 443, ""
    parts = urllib.parse.urlsplit(profile["endpoint"])
    return parts.hostname, parts.port, parts.path or "/v1/chat/completions"


def completion(profile: dict, instructions: str, text: str, schema: dict, max_output: int) -> Request:
    provider, model, shape = profile["provider"], profile["model"], wire_schema(schema)
    host, port, path = _address(profile)
    headers = [("content-type", "application/json"), ("accept", "application/json"), ("user-agent", "reqverdict")]
    if provider == "anthropic":
        path = "/v1/messages"
        headers.append(("anthropic-version", ANTHROPIC_VERSION))
        body = {"model": model, "max_tokens": max_output, "system": instructions, "messages": [{"role": "user", "content": text}],
                "output_config": {"format": {"type": "json_schema", "schema": shape}} | ({"effort": profile["effort"]} if "effort" in profile else {})}
    elif provider == "openai":
        path = "/v1/responses"
        body = {"model": model, "store": False, "max_output_tokens": max_output, "instructions": instructions, "input": [{"role": "user", "content": text}],
                "text": {"format": {"type": "json_schema", "name": "suggestion", "strict": True, "schema": shape}}}
        if "effort" in profile:
            body["reasoning"] = {"effort": profile["effort"]}
    else:
        body = {"model": model, "stream": False, "max_tokens": max_output, "messages": [{"role": "system", "content": instructions}, {"role": "user", "content": text}],
                "response_format": {"type": "json_schema", "json_schema": {"name": "suggestion", "strict": True, "schema": shape}}}
    return Request(provider, "POST", host, port, path, tuple(headers), json.dumps(body, ensure_ascii=False, indent=1).encode())


def connection_test(profile: dict) -> Request:
    """Hosted providers offer a model lookup that generates nothing."""
    host, port, _ = _address(profile)
    headers = [("accept", "application/json"), ("user-agent", "reqverdict")]
    if profile["provider"] == "anthropic":
        headers.append(("anthropic-version", ANTHROPIC_VERSION))
    path = "/v1/models" if profile["provider"] == "local" else "/v1/models/" + urllib.parse.quote(profile["model"], safe="")
    return Request(profile["provider"], "GET", host, port, path, tuple(headers), b"")


def authentication(provider: str, key: str | None) -> tuple[str, str] | None:
    if provider == "local":
        return None
    if provider not in HOSTS or not key:
        raise Internal("INTERNAL_ERROR", "A hosted request has no key.")
    return ("x-api-key", key) if provider == "anthropic" else ("authorization", f"Bearer {key}")


def read(provider: str, data: dict) -> Reply:
    """Read by field and ignore unknown additions. Anything that is not a finished answer is never parsed as one."""
    try:
        if provider == "anthropic":
            usage = _usage(data.get("usage"), "input_tokens", "output_tokens")
            stop = data["stop_reason"]
            texts = [b["text"] for b in data["content"] if b.get("type") == "text"]
            outcome = {"end_turn": "ok", "max_tokens": "truncated", "refusal": "refused"}.get(stop, "malformed")
        elif provider == "openai":
            usage = _usage(data.get("usage"), "input_tokens", "output_tokens")
            parts = [p for item in data["output"] if item.get("type") == "message" for p in item["content"]]
            texts = [p["text"] for p in parts if p.get("type") == "output_text"]
            reason = (data.get("incomplete_details") or {}).get("reason")
            outcome = "refused" if any(p.get("type") == "refusal" for p in parts) or reason == "content_filter" else \
                "ok" if data["status"] == "completed" else "truncated" if reason == "max_output_tokens" else "malformed"
        else:
            usage = _usage(data.get("usage"), "prompt_tokens", "completion_tokens")
            choice = data["choices"][0]
            texts = [choice["message"]["content"]]
            outcome = {"stop": "ok", "length": "truncated", "content_filter": "refused"}.get(choice["finish_reason"], "malformed")
        if outcome == "ok" and (not texts or not isinstance(texts[-1], str)):
            outcome = "malformed"
        return Reply(outcome, texts[-1] if outcome == "ok" else "", usage)
    except (KeyError, IndexError, TypeError, AttributeError):
        return Reply("malformed", "", {})


def _usage(value: object, input_name: str, output_name: str) -> dict:
    out = {}
    if isinstance(value, dict):
        for name, field in (("input", input_name), ("output", output_name)):
            n = value.get(field)
            if type(n) is int and 0 <= n <= MAX_SAFE_INT:
                out[name] = n
    return out
