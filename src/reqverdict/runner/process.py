"""Start, watch and stop owned child processes. Unrelated processes are never touched (OP-05)."""

from __future__ import annotations

import json
import os
import pathlib
import signal
import subprocess
import threading
import time
from dataclasses import dataclass, field
from typing import Callable

from ..core.errors import Internal

_STARTUP = 60  # Seconds a cold interpreter or container may take before its first record.
_MAX_OUTPUT = 512 * 1024 * 1024


class _WindowsJob:
    """A job object that ends every process in it when closed, even if this process crashes."""

    def __init__(self) -> None:
        import ctypes
        from ctypes import wintypes

        class Basic(ctypes.Structure):
            _fields_ = [("a", ctypes.c_int64), ("b", ctypes.c_int64), ("LimitFlags", wintypes.DWORD), ("c", ctypes.c_size_t), ("d", ctypes.c_size_t),
                        ("e", wintypes.DWORD), ("f", ctypes.c_size_t), ("g", wintypes.DWORD), ("h", wintypes.DWORD)]

        class Extended(ctypes.Structure):
            _fields_ = [("Basic", Basic), ("io", ctypes.c_uint64 * 6), ("i", ctypes.c_size_t), ("j", ctypes.c_size_t), ("k", ctypes.c_size_t), ("l", ctypes.c_size_t)]

        self.api = ctypes.WinDLL("kernel32", use_last_error=True)
        self.api.CreateJobObjectW.restype = wintypes.HANDLE
        self.api.SetInformationJobObject.argtypes = [wintypes.HANDLE, ctypes.c_int, ctypes.c_void_p, wintypes.DWORD]
        self.api.AssignProcessToJobObject.argtypes = [wintypes.HANDLE, wintypes.HANDLE]
        self.api.TerminateJobObject.argtypes = [wintypes.HANDLE, wintypes.UINT]
        self.api.CloseHandle.argtypes = [wintypes.HANDLE]
        self.handle = self.api.CreateJobObjectW(None, None)
        info = Extended()
        info.Basic.LimitFlags = 0x2000  # JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE
        self.ready = bool(self.handle and self.api.SetInformationJobObject(self.handle, 9, ctypes.byref(info), ctypes.sizeof(info)))

    def add(self, process: subprocess.Popen) -> bool:
        """Supervise a suspended process, then let it run. Otherwise it could start children before joining the job."""
        import ctypes
        from ctypes import wintypes
        handle = int(process._handle)
        resume = ctypes.WinDLL("ntdll").NtResumeProcess
        resume.argtypes = [wintypes.HANDLE]
        return self.ready and bool(self.api.AssignProcessToJobObject(self.handle, handle)) and resume(handle) == 0

    def end(self) -> None:
        if self.handle:
            self.api.TerminateJobObject(self.handle, 1)
            self.api.CloseHandle(self.handle)
            self.handle = None


def _end_descendants(root: int) -> None:
    """Stop processes started below `root`. Virtual environment launchers on Windows let their children leave our job.

    Windows reuses process IDs. A child is only trusted as such when it is younger than its parent and older than the process list,
    because its ID may have passed to an unrelated new process since the list was made.
    """
    import ctypes
    from ctypes import wintypes

    class Entry(ctypes.Structure):
        _fields_ = [("dwSize", wintypes.DWORD), ("cntUsage", wintypes.DWORD), ("pid", wintypes.DWORD), ("heap", ctypes.c_size_t), ("module", wintypes.DWORD),
                    ("threads", wintypes.DWORD), ("parent", wintypes.DWORD), ("priority", wintypes.LONG), ("flags", wintypes.DWORD), ("name", wintypes.WCHAR * 260)]

    api = ctypes.WinDLL("kernel32", use_last_error=True)
    api.CreateToolhelp32Snapshot.restype = api.OpenProcess.restype = wintypes.HANDLE
    api.Process32FirstW.argtypes = api.Process32NextW.argtypes = [wintypes.HANDLE, ctypes.POINTER(Entry)]
    api.CloseHandle.argtypes = [wintypes.HANDLE]
    api.TerminateProcess.argtypes = [wintypes.HANDLE, wintypes.UINT]
    api.GetProcessTimes.argtypes = [wintypes.HANDLE] + [ctypes.POINTER(wintypes.FILETIME)] * 4

    def born(handle: int) -> int | None:
        times = [wintypes.FILETIME() for _ in range(4)]
        if not handle or not api.GetProcessTimes(handle, *(ctypes.byref(t) for t in times)):
            return None
        return (times[0].dwHighDateTime << 32) | times[0].dwLowDateTime

    now = wintypes.FILETIME()
    api.GetSystemTimePreciseAsFileTime(ctypes.byref(now))
    listed = (now.dwHighDateTime << 32) | now.dwLowDateTime
    snapshot = api.CreateToolhelp32Snapshot(0x2, 0)
    entry = Entry(dwSize=ctypes.sizeof(Entry))
    children: dict[int, list[int]] = {}
    more = api.Process32FirstW(snapshot, ctypes.byref(entry))
    while more:
        children.setdefault(entry.parent, []).append(entry.pid)
        more = api.Process32NextW(snapshot, ctypes.byref(entry))
    api.CloseHandle(snapshot)
    first = api.OpenProcess(0x1000, False, root)
    pending = [(root, born(first))]
    api.CloseHandle(first)
    while pending:
        parent, since = pending.pop()
        for pid in children.get(parent, []) if since is not None else []:
            handle = api.OpenProcess(0x1001, False, pid)  # PROCESS_TERMINATE and PROCESS_QUERY_LIMITED_INFORMATION
            started = born(handle)
            if started is not None and since <= started <= listed:
                pending.append((pid, started))
                api.TerminateProcess(handle, 1)
            if handle:
                api.CloseHandle(handle)


class Child:
    def __init__(self, command: list[str], *, cwd: pathlib.Path, env: dict[str, str], stop: Callable[[], None] | None = None):
        self._stop = stop
        self._job = _WindowsJob() if os.name == "nt" else None
        suspended = 0x4
        flags = {"creationflags": subprocess.CREATE_NO_WINDOW | subprocess.CREATE_NEW_PROCESS_GROUP | suspended} if os.name == "nt" else {"start_new_session": True}
        try:
            self.process = subprocess.Popen(command, cwd=cwd, env=env, stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, **flags)
        except OSError as exc:
            raise Internal("RUNNER_FAILED", f"The runner could not start: {exc.strerror}.", "Review the execution profile.") from None
        if self._job and not self._job.add(self.process):
            self.process.kill()
            raise Internal("RUNNER_FAILED", "The runner process could not be supervised.", "Run ReqVerdict outside a restricted job.")

    def end(self) -> None:
        """Stop the whole owned process tree."""
        if self._stop:
            self._stop()
        if self._job:
            _end_descendants(self.process.pid)
            self._job.end()
        else:
            try:
                os.killpg(self.process.pid, signal.SIGKILL)
            except (ProcessLookupError, PermissionError):
                pass
        try:
            self.process.wait(10)
        except subprocess.TimeoutExpired:
            self.process.kill()


@dataclass
class Result:
    records: list[dict] = field(default_factory=list)
    finished: bool = False
    stopped: str | None = None  # "timeout", "run_timeout" or "cancelled"
    in_flight: tuple[str, str] | None = None

    def of(self, kind: str) -> list[dict]:
        return [r for r in self.records if r["t"] == kind]


def watch(child: Child, output: pathlib.Path, nonce: str, *, item_timeout: float, deadline: float, cancel: threading.Event,
          progress: Callable[[int], None]) -> Result:
    """Follow the structured output. Console text is never read, so it can never look like a result (EV-03)."""
    result = Result()
    offset, rest, done = 0, b"", 0
    last = time.monotonic()
    try:
        while True:
            ended = child.process.poll() is not None
            chunk = b""
            if output.exists():
                with output.open("rb") as handle:
                    handle.seek(offset)
                    chunk = handle.read(8 << 20)
            offset += len(chunk)
            if offset > _MAX_OUTPUT:
                raise Internal("RUNNER_FAILED", "The runner produced too much output.", "Reduce the number of cases.")
            *lines, rest = (rest + chunk).split(b"\n")
            for line in lines:
                try:
                    record = json.loads(line)
                    valid = record["n"] == nonce and isinstance(record["t"], str) and not result.finished
                except (ValueError, KeyError, TypeError):
                    valid = False
                if not valid:
                    raise Internal("RUNNER_OUTPUT_INVALID", "The runner output is malformed.", "The run was discarded. Check whether project code writes to it.")
                result.records.append(record)
                last = time.monotonic()
                if record["t"] in ("start", "loading"):
                    result.in_flight = (record["b"], record.get("i", ""))
                elif record["t"] in ("case", "test", "binding"):
                    result.in_flight = None
                    done += record["t"] != "binding"
                elif record["t"] == "end":
                    result.finished = True
            if lines:
                progress(done)
            if chunk:
                continue
            if ended or result.finished:
                return result
            now = time.monotonic()
            if cancel.is_set():
                result.stopped = "cancelled"
            elif now > deadline:
                result.stopped = "run_timeout"
            elif now - last > (item_timeout if result.records else max(item_timeout, _STARTUP)):
                result.stopped = "timeout"
            if result.stopped:
                return result
            cancel.wait(0.05)
    finally:
        child.end()
