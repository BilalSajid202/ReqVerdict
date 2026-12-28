"""Confined file access: safe paths, deterministic walks, atomic writes and OS locks."""

from __future__ import annotations

import contextlib
import fnmatch
import hashlib
import os
import pathlib
import stat
import tempfile
import time

from .errors import Internal, Invalid

_RESERVED = {"con", "prn", "aux", "nul", *(f"{d}{n}" for d in ("com", "lpt") for n in range(1, 10))}


def relative_parts(text: str) -> tuple[str, ...]:
    """Validate a project-relative POSIX path on every platform, including Windows special names."""
    parts = tuple(p for p in text.replace("\\", "/").split("/") if p not in ("", "."))
    bad = (text.startswith(("/", "\\")) or not parts or ".." in parts or any(ord(c) < 32 for c in text)
           or any(":" in p or p != p.rstrip(" .") or p.split(".")[0].lower() in _RESERVED for p in parts))
    if bad:
        raise Invalid("UNSAFE_PATH", f"{text!r} is not a safe path inside the project.", "Use a plain relative path.")
    return parts


def inside(root: pathlib.Path, text: str) -> pathlib.Path:
    """Resolve a relative path and refuse any link that leaves the project."""
    path = root.joinpath(*relative_parts(text))
    if not path.resolve().is_relative_to(root.resolve()):
        raise Invalid("UNSAFE_PATH", f"{text!r} leaves the project through a link.", "Use a path inside the project.")
    return path


def is_link(entry: os.DirEntry | pathlib.Path) -> bool:
    if entry.is_symlink():
        return True
    if os.name == "nt":
        info = entry.stat(follow_symlinks=False)
        # Directory junctions are not symlinks. Cloud placeholders are also reparse points, but harmless.
        return getattr(info, "st_reparse_tag", 0) == stat.IO_REPARSE_TAG_MOUNT_POINT
    return False


class Excludes:
    """Reviewer-approved exclusions. A bare name matches at any depth. A path with '/' matches from the root."""

    def __init__(self, patterns: list[str]):
        self.names = [p for p in patterns if "/" not in p.rstrip("/")]
        self.paths = [p.strip("/") for p in patterns if "/" in p.rstrip("/")]

    def match(self, rel: str) -> bool:
        name = rel.rsplit("/", 1)[-1]
        return any(fnmatch.fnmatchcase(name, n.rstrip("/")) for n in self.names) or \
            any(rel == p or rel.startswith(p + "/") for p in self.paths)


def walk(root: pathlib.Path, excludes: Excludes) -> list[str]:
    """Sorted relative paths of all in-scope files. Links and special files are refused because their target can change unseen."""
    found: list[str] = []
    stack = [("", root)]
    while stack:
        prefix, folder = stack.pop()
        try:
            entries = list(os.scandir(folder))
        except OSError as exc:
            raise Internal("UNREADABLE_INPUT", f"{prefix or 'The project folder'} cannot be read: {exc.strerror}.",
                           "Fix the permissions or exclude it in the policy.") from None
        for entry in entries:
            rel = f"{prefix}{entry.name}"
            if excludes.match(rel):
                continue
            if is_link(entry):
                raise Invalid("UNSAFE_LINK", f"{rel} is a link. Its target cannot be bound to evidence.",
                              "Replace the link with a file, or exclude it in the policy.")
            if entry.is_dir(follow_symlinks=False):
                stack.append((rel + "/", pathlib.Path(entry.path)))
            elif entry.is_file(follow_symlinks=False):
                found.append(rel)
            else:
                raise Invalid("UNSAFE_LINK", f"{rel} is not a regular file.", "Remove it or exclude it in the policy.")
    return sorted(found)


def hash_file(path: pathlib.Path) -> str:
    try:
        with path.open("rb") as handle:
            return hashlib.file_digest(handle, "sha256").hexdigest()
    except OSError as exc:
        raise Internal("UNREADABLE_INPUT", f"{path.name} cannot be read: {exc.strerror}.",
                       "Close other programs that lock it, then try again.") from None


def atomic_write(path: pathlib.Path, data: bytes | str) -> None:
    if isinstance(data, str):
        data = data.encode("utf-8")
    path.parent.mkdir(parents=True, exist_ok=True)
    handle, temporary = tempfile.mkstemp(dir=path.parent, prefix=".rv-", suffix=".tmp")
    try:
        with os.fdopen(handle, "wb") as stream:
            stream.write(data)
            stream.flush()
            os.fsync(stream.fileno())
        for attempt in range(20):
            try:
                os.replace(temporary, path)
                return
            except PermissionError:
                if attempt == 19:  # Windows refuses to replace a file that another program has open.
                    raise Internal("FILE_LOCKED", f"{path.name} is open in another program.", "Close it and try again.") from None
                time.sleep(0.05)
    finally:
        with contextlib.suppress(FileNotFoundError):
            os.unlink(temporary)


class FileLock:
    """An advisory lock that the operating system releases when its owner dies."""

    def __init__(self, path: pathlib.Path, code: str = "BUSY", message: str = "Another ReqVerdict process is using this project."):
        self.path, self.code, self.message = path, code, message
        self._handle = None

    def try_acquire(self) -> bool:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        handle = open(self.path, "a+b")
        try:
            if os.name == "nt":
                import msvcrt
                handle.seek(0)
                msvcrt.locking(handle.fileno(), msvcrt.LK_NBLCK, 1)
            else:
                import fcntl
                fcntl.flock(handle, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except OSError:
            handle.close()
            return False
        self._handle = handle
        return True

    def acquire(self, timeout: float = 5.0) -> "FileLock":
        deadline = time.monotonic() + timeout
        while not self.try_acquire():
            if time.monotonic() > deadline:
                raise Internal(self.code, self.message, "Wait for it to finish, then try again.")
            time.sleep(0.05)
        return self

    def release(self) -> None:
        if self._handle:
            if os.name == "nt":
                import msvcrt
                self._handle.seek(0)
                msvcrt.locking(self._handle.fileno(), msvcrt.LK_UNLCK, 1)
            self._handle.close()
            self._handle = None

    def __enter__(self) -> "FileLock":
        return self if self._handle else self.acquire()

    def __exit__(self, *_: object) -> None:
        self.release()
