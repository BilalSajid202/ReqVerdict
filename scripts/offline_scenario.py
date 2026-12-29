"""Install the release bundle and run the complete approved scenario with the network denied (AT-13).

    docker run --rm --network none --read-only --tmpfs /work:exec -v <bundle>:/bundle:ro -v <repo>/scripts:/scripts:ro python:3.12-slim python /scripts/offline_scenario.py /bundle /work

Needs a POSIX terminal. Every socket use of the installed programs is recorded by an audit hook, and one record is a failure.
"""

from __future__ import annotations

import hashlib
import json
import os
import pathlib
import platform
import pty
import re
import select
import shutil
import subprocess
import sys
import time

HOOK = """import os, sys
def _hook(event, args):
    if event in ("socket.connect", "socket.getaddrinfo", "socket.gethostbyname", "socket.sendto"):
        with open(@LOG@, "a") as f:
            f.write(event + " " + repr(args[-1]) + "\\n")
sys.addaudithook(_hook)
"""


def main() -> int:
    bundle, work = (pathlib.Path(a).resolve() for a in sys.argv[1:3])
    env = {"PATH": f"{work}/venv/bin:/usr/bin:/bin", "HOME": str(work), "REQVERDICT_HOME": str(work / "home"), "LANG": "C.UTF-8", "TMPDIR": str(work), "PIP_DISABLE_PIP_VERSION_CHECK": "1"}
    log = work / "network.log"

    def sh(*argv: str, expect: int = 0) -> str:
        done = subprocess.run(argv, cwd=work / "p" if (work / "p").exists() else work, env=env, capture_output=True, text=True, timeout=300)
        assert done.returncode == expect, f"{argv}: exit {done.returncode}, expected {expect}\n{done.stdout[-1500:]}\n{done.stderr[-1500:]}"
        return done.stdout

    def terminal(argv: list[str], script: list[tuple]) -> None:
        pid, handle = pty.fork()
        if pid == 0:
            os.chdir(work / "p")
            os.execve(f"{work}/venv/bin/reqverdict", ["reqverdict", *argv], env)
        screen, end = "", time.time() + 60
        while time.time() < end:
            if not select.select([handle], [], [], 1)[0]:
                continue
            try:
                data = os.read(handle, 65536)
            except OSError:  # Linux reports a closed terminal as an error, macOS as an empty read.
                break
            if not data:
                break
            screen += data.decode(errors="replace")
            if script and re.search(script[0][0], screen.splitlines()[-1] if screen else ""):
                answer = script.pop(0)[1]
                os.write(handle, ((re.findall(r"'(approve \w+)'", screen)[-1] if answer == "@" else answer) + "\n").encode())
                screen += "\n"
        else:
            os.kill(pid, 9)
        code = os.waitstatus_to_exitcode(os.waitpid(pid, 0)[1])
        assert code == 0, f"{argv}: exit {code}\n{screen}"

    for line in (bundle / "SHA256SUMS").read_text().splitlines():
        digest, name = line.split("  ", 1)
        assert hashlib.sha256((bundle / name).read_bytes()).hexdigest() == digest, name
    sh(sys.executable, "-m", "venv", str(work / "venv"))
    sh(f"{work}/venv/bin/python", "-m", "pip", "install", "-q", "--no-index", "--find-links", str(bundle / "wheels"), "--require-hashes", "-r", str(bundle / "requirements.lock"))
    site = pathlib.Path(sh(f"{work}/venv/bin/python", "-c", "import sysconfig; print(sysconfig.get_path('purelib'))").strip())
    (site / "sitecustomize.py").write_text(HOOK.replace("@LOG@", repr(str(log))))
    sh(f"{work}/venv/bin/python", "-c", "import socket\ntry: socket.create_connection(('192.0.2.1', 9), 1)\nexcept OSError: pass")
    assert log.read_text().count("socket.connect") == 1  # The hook works.
    log.unlink()

    shutil.copytree(bundle / "examples/discount", work / "p")
    for path in (work / "p").rglob("*"):
        path.chmod(0o755 if path.is_dir() else 0o644)
    sh("reqverdict", "init", "--yes")
    sh("reqverdict", "import", "./BRD.xlsx", "--sheet", "Discounts", "--yes")
    sh("reqverdict", "map", "BR-004", "--symbol", "services.discount:calculate_discount")
    sh("reqverdict", "analyze")
    sh("reqverdict", "approve", "rules", expect=3)  # Not a terminal.
    terminal(["approve", "rules"], [("name or label", "Ana"), ("role", "business-analyst"), ("Rationale", "matches"), ("Type 'approve", "@")])
    terminal(["approve", "plan"], [("name or label", "Quinn"), ("role", "qa-reviewer"), ("Rationale", "matches"), ("Type 'approve", "@")])
    terminal(["profile", "review", "local", "--python", f"{work}/venv/bin/python"], [("name or label", "Quinn"), ("Allow", "yes")])
    sh("reqverdict", "run", "--profile", "local", expect=1)
    source = work / "p/services/discount.py"
    source.write_text(source.read_text().replace("15000", "10000"))
    sh("reqverdict", "verify", expect=3)
    sh("reqverdict", "run", "--profile", "local")
    assert json.loads(sh("reqverdict", "verify", "--summary-only", "--format", "json"))["verdict"] == "PASSED"
    sh("reqverdict", "release-check")
    for kind in ("xlsx", "csv", "json", "markdown", "html"):
        sh("reqverdict", "report", "--format", kind, "--out", f"./reports/rtm-{kind}.{ {'markdown': 'md'}.get(kind, kind)}")
    sh("reqverdict", "skills", "install", "--yes")
    sh("reqverdict", "diagnostics")
    done = subprocess.run(["reqverdict", "profile", "review", "acceptance"], cwd=work / "p", env=env, capture_output=True, text=True)
    assert done.returncode != 0
    done = subprocess.run(["reqverdict", "run"], cwd=work / "p", env=env, capture_output=True, text=True)
    assert done.returncode != 0 and "PASSED" not in done.stdout, "An isolated run without containment must be refused."
    assert not log.exists(), log.read_text()
    print(f"offline scenario passed on Python {platform.python_version()}, {platform.system()} {platform.machine()}, 0 network attempts")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
