"""Machine-wide administrator settings. Project files, user settings and skills can never relax them (AI-05)."""

from __future__ import annotations

import os
import pathlib

from . import schema
from .canonical import loads_strict
from .errors import RVError


def system_file() -> pathlib.Path:
    if os.name != "nt":
        return pathlib.Path("/etc/reqverdict/admin.json")
    import ctypes
    buffer = ctypes.create_unicode_buffer(260)
    ctypes.windll.shell32.SHGetFolderPathW(None, 0x23, None, 0, buffer)  # Not an environment variable, which a user could redirect.
    return pathlib.Path(buffer.value or r"C:\ProgramData") / "ReqVerdict" / "admin.json"


def _load(path: pathlib.Path) -> dict | None:
    """None when absent. An unreadable or invalid file locks external access instead of being ignored."""
    try:
        return schema.check(loads_strict(path.read_bytes(), "administrator file"), "admin.v1", "administrator file")
    except FileNotFoundError:
        return None
    except (OSError, RVError):
        return {"schema_version": 1, "offline_lock": True, "managed_runner": False}


def offline_locked() -> bool:
    """REQVERDICT_OFFLINE and REQVERDICT_ADMIN_FILE can add a lock. Neither can remove the system one."""
    extra = os.environ.get("REQVERDICT_ADMIN_FILE")
    files = [_load(system_file())] + ([_load(pathlib.Path(extra)) or {"offline_lock": True}] if extra else [])
    return os.environ.get("REQVERDICT_OFFLINE", "0") != "0" or any(f and f.get("offline_lock") for f in files)


def managed_runner() -> bool:
    """True only when the system file says so and the current account cannot rewrite it (section 5.2)."""
    path = system_file()
    config = _load(path)
    if not config or not config.get("managed_runner"):
        return False
    try:
        with path.open("r+b"):
            return False
    except OSError:
        return True
