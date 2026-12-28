"""Human confirmation. Approval needs a real terminal and is refused inside an agent session (RU-05, IF-01, SK-02)."""

from __future__ import annotations

import getpass
import os
import sys
from typing import Callable

from .errors import Cancelled, Incomplete
from .text import plain

_AGENT_VARIABLES = ("CLAUDECODE", "CLAUDE_CODE_ENTRYPOINT", "CODEX_SANDBOX", "CODEX_SANDBOX_NETWORK_DISABLED", "CODEX_THREAD_ID",
                    "CURSOR_AGENT", "GEMINI_CLI", "AI_AGENT", "REQVERDICT_UNATTENDED")


class Interaction:
    """Terminal prompts. Tests replace `ask` and `show` but not the checks in `require_human`."""

    def __init__(self, ask: Callable[[str], str] = input, show: Callable[[str], None] | None = None,
                 interactive: Callable[[], bool] | None = None, environment: dict | None = None):
        self._ask = ask
        self._show = show or (lambda text: print(text, file=sys.stderr))
        self._interactive = interactive or (lambda: sys.stdin.isatty() and sys.stderr.isatty())
        self._environment = os.environ if environment is None else environment

    def require_human(self, what: str) -> None:
        if any(self._environment.get(name) for name in _AGENT_VARIABLES):
            raise Incomplete("AGENT_NOT_ALLOWED", f"{what} cannot run inside an agent or unattended session.",
                             "Ask a reviewer to run the command in their own terminal.")
        if not self._interactive():
            raise Incomplete("INTERACTIVE_REQUIRED", f"{what} needs an interactive terminal.",
                             "Run the command directly in a terminal. There is no unattended option.")

    def show(self, text: str) -> None:
        self._show(plain(text, 10_000_000))

    def ask(self, prompt: str) -> str:
        try:
            return self._ask(prompt).strip()
        except (EOFError, KeyboardInterrupt):
            raise Cancelled() from None

    def ask_secret(self, prompt: str) -> str:
        """Hidden input. The value is used for one operation and never shown, logged or stored."""
        try:
            return (self._ask if self._ask is not input else getpass.getpass)(prompt).strip()
        except (EOFError, KeyboardInterrupt):
            raise Cancelled() from None

    def ask_required(self, prompt: str, minimum: int = 1) -> str:
        for _ in range(3):
            answer = self.ask(prompt)
            if len(answer) >= minimum:
                return plain(answer, 2000)
            self.show(f"Enter at least {minimum} character(s).")
        raise Cancelled("No answer was given.")

    def confirm(self, prompt: str) -> bool:
        return self.ask(f"{prompt} [yes/no] ").lower() == "yes"
