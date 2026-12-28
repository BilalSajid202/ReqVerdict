"""Verification policy. The effective policy is always the approved copy inside the baseline."""

from __future__ import annotations

from ..core import schema
from ..core.errors import Invalid
from ..core.files import Excludes, relative_parts

DEFAULT = {
    "schema_version": 1,
    "max_evidence_age_hours": 24,
    "required_trust": "local",
    "require_isolation": False,
    "share_values": False,
    "exclude_paths": [".git", ".hg", ".svn", ".venv", "venv", "node_modules", "__pycache__", "*.pyc", ".pytest_cache", ".mypy_cache",
                      ".ruff_cache", ".idea", ".vscode", "*.egg-info"],
    "output_paths": ["reports"],
    "source_roots": [".", "src"],
    "generated_tests": "tests/reqverdict_generated",
    "test_timeout_seconds": 300,
    "run_timeout_seconds": 1800,
    "retention_days": 90,
}


def check(policy: dict) -> dict:
    schema.check(policy, "policy.v1", "policy")
    for field in ("output_paths", "source_roots"):
        for path in policy[field]:
            if path != ".":
                relative_parts(path)
    if "." in policy["output_paths"]:
        raise Invalid("INVALID_POLICY", "The project root cannot be an output path.", "Name a dedicated folder such as reports.")
    relative_parts(policy["generated_tests"])
    outputs = [p.strip("/") for p in policy["output_paths"]]
    sources = [p.strip("/") for p in policy["source_roots"] if p != "."]
    if any(s == o or s.startswith(o + "/") for o in outputs for s in [*sources, policy["generated_tests"]]):
        raise Invalid("INVALID_POLICY", "An output path contains source files.", "Choose a separate output folder.")
    for pattern in policy["exclude_paths"]:
        if pattern.strip("/*. ") == "" or pattern in ("*.py", "**"):
            raise Invalid("INVALID_POLICY", f"The exclusion {pattern!r} is too broad.", "Name a specific folder or file.")
    return policy


def excludes(policy: dict) -> Excludes:
    """Files outside the evidence identity. They are also left out of the execution snapshot, so they cannot affect a result."""
    return Excludes([*policy["exclude_paths"], ".reqverdict", *(f"/{p.strip('/')}" for p in policy["output_paths"])])
