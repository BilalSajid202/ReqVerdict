"""Performance and repeatability qualification (NF-01 to NF-03).

    python scripts/qualify.py --out docs/qualification.json [--trials 30]

Five warm-up trials are discarded. All data is synthetic and lives in a temporary folder.
"""

from __future__ import annotations

import argparse
import json
import math
import os
import pathlib
import platform
import statistics
import subprocess
import sys
import tempfile
import threading
import time

ROOT = pathlib.Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT / "src"), str(ROOT / "tests")]
HOME = tempfile.TemporaryDirectory(prefix="rv-qualify-", ignore_cleanup_errors=True)
os.environ["REQVERDICT_HOME"] = str(pathlib.Path(HOME.name) / "home")

from helpers import Answers, approve, make_project, row, xlsx  # noqa: E402
from reqverdict.codemap import index  # noqa: E402
from reqverdict.core.errors import Cancelled  # noqa: E402
from reqverdict.evidence.evaluate import evaluate, fingerprint  # noqa: E402
from reqverdict.project.draft import Project  # noqa: E402
from reqverdict.runner import execute, profiles  # noqa: E402

LIMITS = {"import": 10.0, "index": 15.0, "stale": 2.0, "cancel": 10.0}


def requirement_rows(requirements: int = 1000, rows: int = 5):
    step = 1000
    for r in range(requirements):
        for n in range(rows):
            low, high = n * step + (1 if n else 0), (n + 1) * step
            yield row(f"R-{n + 1:02}", low, high, f"{n * 5}% floor", requirement_id=f"BR-{r + 1:04}", domain=f"0..{rows * step}", requirement_text=f"Synthetic discount rule number {r + 1}.")


def big_module(number: int) -> str:
    """About 10.5 KiB of ordinary code."""
    parts = [f'"""Synthetic module {number}."""\nimport math\n']
    for n in range(42):
        parts.append(f"\ndef calculate_{number}_{n}(amount: int, rate: int = {n}) -> int:\n    \"\"\"Return a synthetic amount.\"\"\"\n    if amount > {n * 100}:\n"
                     f"        total = amount * rate // 100\n        return math.floor(total)\n    return helper_{n}(amount)\n\n\ndef helper_{n}(amount):\n    return amount + {n}\n")
    return "".join(parts)


def write_modules(root: pathlib.Path) -> None:
    for n in range(1000):
        path = root / f"pkg{n // 100}" / f"mod_{n}.py"
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(big_module(n), "utf-8")


def p95(values: list[float]) -> float:
    return sorted(values)[math.ceil(0.95 * len(values)) - 1]


def measure(name: str, trials: int, warmups: int, action) -> dict:
    values = []
    for n in range(warmups + trials):
        seconds = action(n)
        if n >= warmups:
            values.append(seconds)
    result = {"trials": trials, "warmups": warmups, "median_seconds": round(statistics.median(values), 3), "p95_seconds": round(p95(values), 3), "max_seconds": round(max(values), 3),
              "limit_seconds": LIMITS[name], "passed": p95(values) <= LIMITS[name]}
    print(name, json.dumps(result), flush=True)
    return result


def timed(action) -> float:
    start = time.perf_counter()
    action()
    return time.perf_counter() - start


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--out")
    parser.add_argument("--trials", type=int, default=30)
    parser.add_argument("--warmups", type=int, default=5)
    parser.add_argument("--only", choices=("import", "index", "stale", "cancel", "repeat"), action="append")
    o = parser.parse_args()
    wanted = o.only or ["import", "index", "stale", "cancel", "repeat"]
    base = pathlib.Path(HOME.name)
    results = {}

    if "import" in wanted:
        source = xlsx(base / "large.xlsx", list(requirement_rows()))

        def do_import(n: int) -> float:
            """The complete command in a new process, from start to the saved draft."""
            root = base / "imports" / str(n)
            root.mkdir(parents=True)
            project = Project.create(root, Project.plan(root))
            command = [sys.executable, "-m", "reqverdict", "import", str(source), "--yes", "--format", "json"]
            done = []
            seconds = timed(lambda: done.append(subprocess.run(command, cwd=root, capture_output=True, text=True, env=os.environ | {"PYTHONPATH": str(ROOT / "src")})))
            requirements = project.draft().requirements
            assert done[0].returncode == 0 and len(requirements) == 1000 and sum(len(c["rows"]) for r in requirements for c in r["criteria"]) == 5000, done[0].stderr[-500:]
            return seconds
        results["import"] = measure("import", o.trials, o.warmups, do_import) | {"fixture": "1,000 requirements, 5,000 rule rows, one XLSX sheet"}

    if "index" in wanted:
        root = base / "code"
        write_modules(root)
        size = sum(p.stat().st_size for p in root.rglob("*.py"))
        assert size >= 10 * 1024 * 1024, size
        code = Project.create(root, Project.plan(root))

        def do_index(_: int) -> float:
            found = []
            index._CACHE.clear()  # Measure a cold index.
            seconds = timed(lambda: found.append(code.draft().index()))
            assert len(found[0]["symbols"]) == 84_000, len(found[0]["symbols"])
            return seconds
        results["index"] = measure("index", o.trials, o.warmups, do_index) | {"fixture": f"1,000 Python files, {size} bytes"}

    if {"stale", "cancel", "repeat"} & set(wanted):
        project = make_project(base / "small")
        if "stale" in wanted:  # A saved change must be noticed in a large project too.
            write_modules(project.root)
        approve(project)
        profiles.review(project, Answers("Quinn", "yes").ui, "local", None, sys.executable, None)
        target = project.root / "services/discount.py"
        good = target.read_text().replace("15000", "10000")
        target.write_text(good)
        states = set()
        for n in range(10 if "repeat" in wanted else 1):
            execute.run(project, "local")
            with project.store() as store:
                evaluation = evaluate(project, store)
            assert evaluation["verdict"] == "PASSED", (evaluation["codes"], [r.get("files") for r in evaluation["requirements"][0]["reasons"]])
            states.add(fingerprint(evaluation))
        if "repeat" in wanted:
            defects = {"threshold": ("= 10000", "= 15000"), "off by one": ("= 10000", "= 9999"), "operator": ("amount_cents > ", "amount_cents >= "), "rate": ("* 10 ", "* 11 "), "rounding": ("* 10 // 100", "* 10 / 100"),
                       "ceiling": ("amount_cents * 10 // 100", "-(-amount_cents * 10 // 100)"), "default": ("return 0", "return -1"), "upper limit": ("return amount", "return 0 if amount_cents == 1000000 else amount")}
            missed = []
            for name, (old, new) in defects.items():
                assert old in good, name
                target.write_text(good.replace(old, new, 1))
                execute.run(project, "local")
                with project.store() as store:
                    if evaluate(project, store)["verdict"] == "PASSED":
                        missed.append(name)
            target.write_text(good)
            execute.run(project, "local")
            results["repeat"] = {"runs": 10, "distinct_results": len(states), "seeded_defects": len(defects), "false_passes": len(missed), "passed": len(states) == 1 and not missed}
            print("repeat", json.dumps(results["repeat"]), flush=True)

        if "stale" in wanted:
            def do_stale(n: int) -> float:
                target.write_text(good + f"# {n}\n")

                def go():
                    with project.store() as store:
                        assert evaluate(project, store)["verdict"] != "PASSED"
                return timed(go)
            results["stale"] = measure("stale", o.trials, o.warmups, do_stale) | {"fixture": "1,000 Python files with 10 MiB, one saved change until the new evaluation, in the running core"}

        if "cancel" in wanted:
            marker = base / "running"
            target.write_text(f"import pathlib\nimport time\n\n\ndef calculate_discount(amount_cents):\n    pathlib.Path({str(marker)!r}).touch()\n    time.sleep(600)\n")

            def do_cancel(_: int) -> float:
                cancel, begun = threading.Event(), threading.Event()
                marker.unlink(missing_ok=True)

                def work() -> None:
                    try:
                        execute.run(project, "local", cancel=cancel)
                    except Cancelled:
                        begun.set()
                worker = threading.Thread(target=work)
                worker.start()
                while not marker.exists():  # The project function itself is running now.
                    time.sleep(0.01)
                start = time.perf_counter()
                cancel.set()
                worker.join(60)
                assert not worker.is_alive() and begun.is_set()
                return time.perf_counter() - start
            results["cancel"] = measure("cancel", o.trials, o.warmups, do_cancel) | {"fixture": "a running function in the same large project, until every owned process ended and the copy was deleted"}

    if o.only and o.out and pathlib.Path(o.out).exists():  # A partial run updates its own rows.
        results = json.loads(pathlib.Path(o.out).read_text("utf-8"))["results"] | results
    report = {"schema_version": 1, "fixture_version": 1, "storage": "local SSD", "os": platform.platform(), "machine": platform.machine(), "cores": os.cpu_count(), "python": platform.python_version(), "results": results}
    if o.out:
        pathlib.Path(o.out).write_text(json.dumps(report, indent=2) + "\n", "utf-8", newline="\n")
    return 0 if all(r["passed"] for r in results.values()) else 1


if __name__ == "__main__":
    raise SystemExit(main())
