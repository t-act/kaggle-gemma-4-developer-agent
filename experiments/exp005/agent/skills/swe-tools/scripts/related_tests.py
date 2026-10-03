"""Find the existing tests that exercise a function or file, and run only those.

Usage: related_tests.py NAME [NAME ...] [--no-run] [--timeout SECONDS]
NAME is a function/class name or a source file path (e.g. pkg/module.py).
"""

import argparse
import re
import sys
from collections import Counter
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from _common import emit, is_test_path, run, workspace  # noqa: E402

MAX_FILES = 3


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("names", nargs="+")
    parser.add_argument("--no-run", action="store_true")
    parser.add_argument("--timeout", type=int, default=90)
    args = parser.parse_args()
    root = workspace()
    terms = [Path(n).stem if n.endswith(".py") else n.rpartition(".")[2] for n in args.names]
    counts = Counter()
    for term in terms:
        _, out, _ = run(["git", "grep", "-c", "-w", "-E", re.escape(term), "--", "*.py"], cwd=root)
        for line in out.splitlines():
            path, n = line.rsplit(":", 1)
            if is_test_path(path):
                counts[path] += int(n)
    files = [p for p, _ in counts.most_common(MAX_FILES)]
    out = [f"test files mentioning {terms}: " + (", ".join(f"{p} ({counts[p]})" for p in files) or "none")]
    if files and not args.no_run:
        k = " or ".join(terms)
        cmd = [sys.executable, "-m", "pytest", "-q", "-x", "--no-header", "-p", "no:cacheprovider", *files, "-k", k]
        code, stdout, stderr = run(cmd, cwd=root, timeout=args.timeout)
        if "no tests ran" in stdout or code == 5:
            cmd = cmd[:-2]
            code, stdout, stderr = run(cmd, cwd=root, timeout=args.timeout)
        out.append("$ " + " ".join(cmd[1:]))
        lines = (stdout + "\n" + stderr).strip().splitlines()
        out.append(f"exit code: {code}")
        out.extend(lines[-30:])
    emit(out)


if __name__ == "__main__":
    main()
