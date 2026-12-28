"""Identity of the interpreter and its installed packages, recomputed without running anything (EV-01, EV-02)."""

from __future__ import annotations

import json
import os
import pathlib
import subprocess

from ..core.canonical import digest, digest_bytes
from ..core.errors import Internal
from ..core.files import hash_file

_PROBE = ("import sys, json, site, sysconfig; print(json.dumps({'version': sys.version, 'implementation': sys.implementation.name, "
          "'platform': sysconfig.get_platform(), 'base': getattr(sys, '_base_executable', sys.executable), "
          "'stdlib': sysconfig.get_path('stdlib'), 'path': [p for p in sys.path if p]}))")


def child_env(folder: pathlib.Path) -> dict[str, str]:
    """A minimal environment. Host secrets, proxies and Python settings are not inherited."""
    env = {"PYTHONDONTWRITEBYTECODE": "1", "PYTHONHASHSEED": "0", "PYTHONNOUSERSITE": "1", "PYTHONUTF8": "1", "TZ": "UTC", "LANG": "C.UTF-8"}
    for name in ("HOME", "USERPROFILE", "TMP", "TEMP", "TMPDIR", "APPDATA", "LOCALAPPDATA"):
        env[name] = str(folder)
    if os.name == "nt":
        system = os.environ.get("SYSTEMROOT", r"C:\Windows")
        env |= {"SYSTEMROOT": system, "PATH": rf"{system}\System32;{system}", "COMSPEC": rf"{system}\System32\cmd.exe"}
    else:
        env["PATH"] = "/usr/local/bin:/usr/bin:/bin"
    return env


def probe(python: str, folder: pathlib.Path) -> dict:
    try:
        result = subprocess.run([python, "-P", "-s", "-B", "-c", _PROBE], capture_output=True, timeout=60, cwd=folder, env=child_env(folder),
                                stdin=subprocess.DEVNULL, creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
        found = json.loads(result.stdout)
    except (OSError, ValueError, subprocess.TimeoutExpired):
        raise Internal("RUNNER_FAILED", "The interpreter in the profile could not be started. ReqVerdict needs Python 3.11 or later.",
                       "Review the execution profile.") from None
    stdlib = os.path.normcase(found["stdlib"])
    found["sites"] = [p for p in found.pop("path") if os.path.isdir(p) and os.path.normcase(p) != stdlib
                      and os.path.basename(p).lower() not in ("lib-dynload", "dlls") and os.path.normcase(p) != os.path.normcase(os.path.dirname(found["base"]))]
    return found


def installed(sites: list[str]) -> list[str]:
    """Every distribution, path file and loose module, with a digest of its installation record."""
    out = []
    for number, site in enumerate(sites):
        try:
            entries = sorted(os.scandir(site), key=lambda e: e.name)
        except OSError:
            out.append(f"{number}:missing")
            continue
        for entry in entries:
            path = pathlib.Path(entry.path)
            if entry.name.endswith((".dist-info", ".egg-info")):
                record = next((path / n for n in ("RECORD", "METADATA", "PKG-INFO") if (path / n).is_file()), path if path.is_file() else None)
                out.append(f"{number}:{entry.name}:{hash_file(record) if record else 'no record'}")
            elif entry.name.endswith((".pth", ".egg-link", ".py")) and entry.is_file():
                out.append(f"{number}:{entry.name}:{hash_file(path)}")
    return out


def _executable(path: str) -> str:
    try:
        return hash_file(pathlib.Path(path))
    except Internal:
        info = os.stat(path) if os.path.exists(path) else None  # Store-packaged interpreters cannot be read, but they have versioned paths.
        return digest([os.path.realpath(path), info.st_size if info else None])


def local_identity(facts: dict, python: str) -> dict:
    """Combine recorded facts with the current state on disk. The same function serves the run and every later check."""
    config = pathlib.Path(python).parent.parent / "pyvenv.cfg"
    return {
        "interpreter": digest([facts["version"], facts["implementation"], facts["platform"], _executable(python), _executable(facts["base"]),
                               digest_bytes(config.read_bytes()) if config.is_file() else None]),
        "dependencies": digest(installed(facts["sites"])),
    }
