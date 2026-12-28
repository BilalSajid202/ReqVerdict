"""Child process that runs candidate code. Standard library only, because it also runs in containers and other interpreters.

It receives case IDs and inputs, never expected outcomes, and writes one JSON record per line for the trusted parent.
"""

import enum
import importlib
import inspect
import json
import os
import sys
import time
from decimal import Decimal


class Output:
    def __init__(self, path, nonce):
        self.handle = open(path, "a", encoding="utf-8", newline="\n")  # Append, so foreign writes stay visible to the parent.
        self.nonce = nonce
        self.dumps = json.dumps  # Bound early, before any candidate code can replace it.

    def write(self, kind, **fields):
        self.handle.write(self.dumps({"n": self.nonce, "t": kind, **fields}) + "\n")
        self.handle.flush()

    def end(self):
        self.write("end")
        os.fsync(self.handle.fileno())


def encode(value):
    """Describe a result by type. Unsupported types are named, never printed."""
    if isinstance(value, enum.Enum):
        value = value.value
    if isinstance(value, bool):
        return {"type": "boolean", "value": value}
    if isinstance(value, int):
        number = int(value)
        return {"type": "integer", "value": number} if abs(number) < 10**30 else {"type": "other", "name": "integer out of range"}
    if isinstance(value, str):
        text = str.__str__(value)
        return {"type": "string", "value": text.encode("utf-8", "replace").decode()} if len(text) <= 4096 else {"type": "other", "name": "long string"}
    if isinstance(value, Decimal):
        return {"type": "decimal", "value": format(value, "f")} if value.is_finite() and abs(value.adjusted()) < 60 else {"type": "other", "name": "Decimal"}
    if isinstance(value, float):
        return {"type": "float", "value": repr(float(value))}
    if value is None:
        return {"type": "none"}
    return {"type": "other", "name": type(value).__name__[:80]}


def encode_error(error):
    names = []
    for kind in type(error).__mro__:
        if kind not in (Exception, BaseException, object):
            names += [kind.__name__, kind.__module__ + "." + kind.__qualname__]
    return {"type": "raises", "value": type(error).__name__[:200], "names": names[:40]}


def no_routes():
    """True when this network namespace has no IPv4 or external IPv6 route. Opens no socket."""
    try:
        with open("/proc/net/route") as handle:
            if len(handle.read().strip().splitlines()) > 1:
                return False
        if os.path.exists("/proc/net/ipv6_route"):
            with open("/proc/net/ipv6_route") as handle:
                return all(line.split()[-1] == "lo" for line in handle if line.strip())
        return True
    except OSError:
        return False


def load(binding, root):
    module_name, _, qualname = binding["symbol"].partition(":")
    module = importlib.import_module(module_name)
    actual = os.path.normcase(os.path.realpath(getattr(module, "__file__", None) or ""))
    wanted = os.path.normcase(os.path.realpath(os.path.join(root, *binding["path"].split("/"))))
    if actual != wanted:
        return None, "WRONG_MODULE"
    target = module
    for part in qualname.split("."):
        target = getattr(target, part)
    if not callable(target) or inspect.iscoroutinefunction(target):
        return None, "INTERFACE_MISMATCH"
    return target, None


def arguments(binding, values):
    positional = [values[c["input"]] for c in binding["call"] if c["positional"]]
    return positional, {c["param"]: values[c["input"]] for c in binding["call"] if not c["positional"]}


def run_cases(job, out):
    for binding in job["bindings"]:
        code = None
        out.write("loading", b=binding["id"])
        try:
            target, code = load(binding, job["root"])
            if target is not None and binding["cases"]:
                args, kwargs = arguments(binding, binding["cases"][0]["input"])
                try:
                    signature = inspect.signature(target)
                except ValueError:
                    signature = None
                if signature is not None:
                    try:
                        signature.bind(*args, **kwargs)
                    except TypeError:
                        code = "INTERFACE_MISMATCH"
        except AttributeError:
            code = code or "INTERFACE_MISMATCH"
        except KeyboardInterrupt:
            raise
        except BaseException:
            code = "IMPORT_FAILED"
        out.write("binding", b=binding["id"], code=code)
        if code:
            continue
        for case in binding["cases"]:
            out.write("start", b=binding["id"], i=case["id"])
            args, kwargs = arguments(binding, case["input"])
            began = time.perf_counter()
            try:
                observed = encode(target(*args, **kwargs))
            except KeyboardInterrupt:
                raise
            except BaseException as error:
                observed = encode_error(error)
            out.write("case", b=binding["id"], i=case["id"], o=observed, ms=int((time.perf_counter() - began) * 1000))


class Recorder:
    """Pytest plugin that judges tests from the raw exception, so a changed report cannot hide a failure."""

    def __init__(self, out, pytest):
        self.out, self.pytest = out, pytest
        self.phases = {}

        class Hooks:
            @pytest.hookimpl(wrapper=True, tryfirst=True)
            def pytest_runtest_makereport(hooks, item, call):
                report = yield
                self.note(item.nodeid, call, report)
                return report

        self.hooks = Hooks()

    def note(self, nodeid, call, report):
        status, code = "pass", None
        if call.excinfo is not None:
            kind = call.excinfo.type
            if hasattr(report, "wasxfail"):
                status, code = "xfail", "EXPECTED_FAILURE"
            elif issubclass(kind, self.pytest.skip.Exception):
                status, code = "skip", "SKIPPED"
            elif call.when != "call":
                status, code = "error", "FIXTURE_ERROR"
            elif issubclass(kind, (AssertionError, self.pytest.fail.Exception)):
                status, code = "fail", "ASSERTION"
            elif issubclass(kind, (TypeError, AttributeError, ImportError, NameError)):
                status, code = "fail", "INTERFACE_ERROR"
            else:
                status, code = "fail", "EXCEPTION"
        elif report.failed:
            status, code = "fail", "ASSERTION"
        elif hasattr(report, "wasxfail"):
            status, code = "xpass", "UNEXPECTED_PASS"
        self.phases.setdefault(nodeid, []).append((status, code, call.duration))

    def pytest_collection_finish(self, session):
        self.out.write("collected", nodes=[i.nodeid for i in session.items])

    def pytest_deselected(self, items):
        self.out.write("deselected", nodes=[i.nodeid for i in items])

    def pytest_collectreport(self, report):
        if report.failed:
            self.out.write("collect_error", node=report.nodeid)
        elif report.skipped:
            self.out.write("collect_skip", node=report.nodeid)

    def pytest_runtest_logstart(self, nodeid, location):
        self.out.write("start", b="", i=nodeid)

    def pytest_runtest_logreport(self, report):
        if report.failed and all(p[0] == "pass" for p in self.phases.get(report.nodeid, [])):
            self.phases.setdefault(report.nodeid, []).append(("fail", "ASSERTION", 0))

    def pytest_runtest_logfinish(self, nodeid, location):
        phases = self.phases.pop(nodeid, [("error", "FIXTURE_ERROR", 0)])
        order = ["fail", "error", "xpass", "xfail", "skip", "pass"]
        status, code, _ = min(phases, key=lambda p: order.index(p[0]))
        self.out.write("test", i=nodeid, s=status, c=code, ms=int(sum(p[2] for p in phases) * 1000))


def run_pytest(job, out):
    import pytest
    recorder = Recorder(out, pytest)
    result = pytest.main([*job["nodes"], "-c", job["config"], "--rootdir", job["root"], "-p", "no:cacheprovider", "--tb=no", "-q"],
                         plugins=[recorder, recorder.hooks])
    out.write("pytest_exit", code=int(result))


def versions():
    from importlib import metadata
    try:
        return metadata.version("pytest")
    except metadata.PackageNotFoundError:
        return None


def main():
    with open(sys.argv[1], encoding="utf-8") as handle:
        job = json.load(handle)
    out = Output(job["output"], job["nonce"])
    out.write("environment", python="%d.%d.%d" % sys.version_info[:3], implementation=sys.implementation.name, platform=sys.platform,
              pytest=versions(), no_routes=no_routes())
    root = job["root"]
    os.chdir(root)
    sys.path[:0] = [os.path.normpath(os.path.join(root, *r.split("/"))) for r in job["source_roots"]]
    if job["mode"] == "cases":
        run_cases(job, out)
    elif job["mode"] == "pytest":
        run_pytest(job, out)
    out.end()
    os._exit(0)  # Candidate exit handlers and threads get no chance to hang the runner or edit the records.


if __name__ == "__main__":
    main()
