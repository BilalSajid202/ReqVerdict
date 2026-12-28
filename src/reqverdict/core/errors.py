"""Errors carry a fixed code, an exit code and the next action for the user."""

from __future__ import annotations

EXIT_OK = 0
EXIT_FAILED = 1
EXIT_INVALID = 2
EXIT_INCOMPLETE = 3
EXIT_ERROR = 4
EXIT_CANCELLED = 130


class RVError(Exception):
    exit_code = EXIT_INVALID

    def __init__(self, code: str, message: str, action: str = "", *, exit_code: int | None = None,
                 details: list | dict | None = None):
        super().__init__(message)
        self.code = code
        self.message = message
        self.action = action
        self.details = details
        if exit_code is not None:
            self.exit_code = exit_code

    def as_dict(self) -> dict:
        out = {"code": self.code, "message": self.message, "action": self.action}
        if self.details is not None:
            out["details"] = self.details
        return out


class Invalid(RVError):
    """Bad command, profile or document."""


class Incomplete(RVError):
    """Required review, mapping or evidence is missing."""

    exit_code = EXIT_INCOMPLETE


class Internal(RVError):
    """Unavailable execution environment or corrupt evidence."""

    exit_code = EXIT_ERROR


class Cancelled(RVError):
    exit_code = EXIT_CANCELLED

    def __init__(self, message: str = "Cancelled."):
        super().__init__("CANCELLED", message, "Start the operation again when ready.")
