"""Approval through a real pseudo-terminal. Runs on Linux and macOS."""

import os
import re
import sys
import time

import pytest

from helpers import make_project

pty = pytest.importorskip("pty", reason="needs a POSIX pseudo-terminal")


def talk(argv, answers, cwd, env):
    pid, handle = pty.fork()
    if pid == 0:
        os.chdir(cwd)
        os.execve(sys.executable, [sys.executable, "-m", "reqverdict", *argv], env)
    screen = ""
    deadline = time.time() + 30
    left = list(answers)
    while time.time() < deadline:
        try:
            screen += os.read(handle, 65536).decode()
        except OSError:
            break
        if left and re.search(left[0][0], screen.splitlines()[-1] if screen else ""):
            answer = left.pop(0)[1]
            if callable(answer):
                answer = answer(screen)
            os.write(handle, (answer + "\n").encode())
            screen += "\n"
    return os.waitstatus_to_exitcode(os.waitpid(pid, 0)[1]), screen


def phrase(screen):
    return re.findall(r"'(approve \w+)'", screen)[-1]


def test_real_terminal_approval(tmp_path):
    project = make_project(tmp_path / "p")
    env = {k: v for k, v in os.environ.items() if not re.match(r"CLAUDE|CODEX|AI_AGENT|CURSOR|GEMINI", k)}
    script = [("name or label", "Ana"), ("role", "business-analyst"), ("Rationale", "matches"), ("Type 'approve", phrase)]
    code, screen = talk(["approve", "rules"], script, project.root, env)
    assert code == 0, screen
    script[1] = ("role", "qa-reviewer")
    code, screen = talk(["approve", "plan"], script, project.root, env)
    assert code == 0 and "Baseline BL-" in screen, screen
    code, screen = talk(["approve", "rules"], script, project.root, env | {"CLAUDECODE": "1"})
    assert code == 3 and "AGENT_NOT_ALLOWED" in screen
