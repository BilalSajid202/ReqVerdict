"""Run a command and repeat its summary or its failures as an annotation, which is readable without signing in.

    python scripts/ci_report.py <command> [arguments]
"""

import platform
import re
import subprocess
import sys

done = subprocess.run(sys.argv[1:], stdout=subprocess.PIPE, stderr=subprocess.STDOUT, encoding="utf-8", errors="replace")
sys.stdout.reconfigure(encoding="utf-8")
print(done.stdout, flush=True)
lines = done.stdout.splitlines()
if done.returncode:
    kept = [x for x in lines if re.match(r"E  |FAILED|ERROR|\w+: (passed|FAILED)|.*(Error|Timed out|\d+ failed)|    at ", x)] or lines[-40:]
else:
    kept = [x for x in lines if re.match(r"\w+: passed|SKIPPED|.*\d+ passed|.*scenario passed|stale|.*(items in|controls in|with the keyboard)|.*replaced in", x)]
text = "\n".join([f"{platform.platform()} {platform.machine()} Python {platform.python_version()}", *kept])[:3800]
print(f"::{'error' if done.returncode else 'notice'} title=Result::" + text.replace("%", "%25").replace("\r", "").replace("\n", "%0A"))
raise SystemExit(done.returncode)
