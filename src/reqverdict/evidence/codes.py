"""Fixed codes with the reason and next action that accompany every nonpassing state (EV-04)."""

from __future__ import annotations

# code: (state it implies, reason, next action)
CODES: dict[str, tuple[str, str, str]] = {
    "RULE_MISMATCH": ("FAILED", "The code returned an outcome that the approved rule does not allow.", "Compare the code with the cited rule, then run again."),
    "TEST_FAILED": ("FAILED", "A mapped test failed.", "Fix the code or the test, then run again."),
    "MANUAL_FAILED": ("FAILED", "A reviewer recorded a failed manual check.", "Correct the behavior and record a new check."),
    "NO_BASELINE": ("REVIEW", "Nothing has been approved yet.", "Approve the rules and the plan."),
    "NOT_APPROVED": ("REVIEW", "The requirement is new and has no approval.", "Approve the rules and the plan."),
    "RULES_CHANGED": ("REVIEW", "The requirement changed after approval.", "Review and approve the new revision, or import the approved one."),
    "DELETION_PENDING": ("REVIEW", "The requirement was deleted from the source but is still approved.", "Approve the deletion, or restore the source."),
    "EXCLUSION_PENDING": ("REVIEW", "The exclusion of this requirement changed without approval.", "Approve the exclusion and the plan, or withdraw it."),
    "BINDING_CHANGED": ("REVIEW", "The code or test mapping changed after approval.", "Approve the plan again, or restore the mapping."),
    "POLICY_CHANGED": ("REVIEW", "The verification policy changed after approval.", "Approve the plan again, or restore the policy."),
    "UNSTABLE": ("REVIEW", "Identical inputs gave different results in different runs.", "Find the cause, or record a decision with 'reqverdict approve finding'."),
    "TEST_WEAKENED": ("REVIEW", "A protected test changed in a way that can hide a failure.", "Restore the test, or record a decision with 'reqverdict approve finding'."),
    "OLD_SUITE_DIFFERS": ("REVIEW", "The approved original test does not pass, although its replacement was changed.",
                          "Compare both versions, then record a decision with 'reqverdict approve finding'."),
    "UNMAPPED": ("UNMAPPED", "No approved binding connects this criterion to code.", "Map it with 'reqverdict map', then approve the plan."),
    "CONTENT_CHANGED": ("STALE", "Project files changed since the evidence was recorded.", "Run again."),
    "INTERPRETER_CHANGED": ("STALE", "The Python interpreter changed since the evidence was recorded.", "Run again."),
    "DEPENDENCIES_CHANGED": ("STALE", "Installed packages changed since the evidence was recorded.", "Run again."),
    "RUNNER_CHANGED": ("STALE", "ReqVerdict changed since the evidence was recorded.", "Run again."),
    "PROFILE_CHANGED": ("STALE", "The execution profile changed since the evidence was recorded.", "Run again."),
    "BASELINE_CHANGED": ("STALE", "The evidence belongs to an earlier baseline.", "Run again."),
    "EXPIRED": ("STALE", "The evidence is older than the policy allows.", "Run or review again."),
    "UNTESTED": ("MISSING", "There is no result for this item.", "Run the approved cases."),
    "INTERRUPTED": ("MISSING", "The latest run did not finish.", "Run again."),
    "IN_PROGRESS": ("MISSING", "A run is in progress.", "Wait for it to finish."),
    "MANUAL_MISSING": ("MISSING", "No reviewer has recorded this manual check.", "Record it with 'reqverdict manual record'."),
    "SKIPPED": ("MISSING", "The test was skipped.", "Remove the skip, then run again."),
    "EXPECTED_FAILURE": ("MISSING", "The test is marked as an expected failure.", "Remove the marker, then run again."),
    "UNEXPECTED_PASS": ("MISSING", "The test passed although it is marked as an expected failure.", "Remove the marker, then run again."),
    "NOT_COLLECTED": ("MISSING", "Pytest did not find the approved test.", "Restore the test or its discovery settings, then run again."),
    "FIXTURE_ERROR": ("MISSING", "The test's setup or teardown failed, so it proved nothing.", "Repair the fixture, then run again."),
    "IMPORT_FAILED": ("MISSING", "The bound module could not be imported.", "Check its dependencies in the execution profile."),
    "INTERFACE_MISMATCH": ("MISSING", "The bound function is missing or no longer accepts the approved inputs.", "Restore its signature, or approve a new mapping."),
    "WRONG_MODULE": ("MISSING", "Python imported a different module than the approved one.", "Check the source roots in the policy."),
    "TIMEOUT": ("MISSING", "A time limit stopped the run.", "Find the slow case, or approve a longer limit."),
    "TERMINATED": ("MISSING", "The project code ended the runner process.", "Remove the forced exit or crash, then run again."),
    "EMPTY_SCOPE": ("RELEASE", "There are no applicable requirements, so there is nothing to verify.", "Import and approve requirements."),
    "PARTIAL_SCOPE": ("RELEASE", "No complete run covers the full approved scope for the current files.", "Run without a selection."),
    "TRUST_LEVEL": ("RELEASE", "The policy requires evidence from an independently managed runner.", "Run on the managed runner."),
    "ISOLATION_REQUIRED": ("RELEASE", "The policy requires isolated runs.", "Run with a container profile."),
}
STATES = ("FAILED", "REVIEW", "UNMAPPED", "STALE", "UNTESTED", "PARTIAL", "VERIFIED")
_ITEM = {"error": {"FIXTURE_ERROR", "IMPORT_FAILED", "INTERFACE_MISMATCH", "WRONG_MODULE"}, "skip": "SKIPPED", "xfail": "EXPECTED_FAILURE",
         "xpass": "UNEXPECTED_PASS", "missing": "NOT_COLLECTED", "timeout": "TIMEOUT"}


def item_code(layer: str, status: str, code: str | None) -> str:
    """Map one nonpassing observation to its public code."""
    if status == "fail":
        return "RULE_MISMATCH" if layer == "case" else "TEST_FAILED"
    if status == "error":
        return code if code in _ITEM["error"] else "TIMEOUT" if code == "RUN_TIMEOUT" else "TERMINATED"
    if status == "not_run":
        return "TIMEOUT" if code in ("TIMEOUT", "RUN_TIMEOUT") else "TERMINATED"
    return _ITEM[status]


def reason(code: str, **extra: object) -> dict:
    state, message, action = CODES[code]
    return {"code": code, "state": state, "message": message, "action": action, **extra}
