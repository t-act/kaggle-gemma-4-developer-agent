"""Check your edit in one call: run the reproduction and the related tests on the original code and on your edited code, and show the difference.

Usage: check_fix.py [--repro "PYTHON CODE"] [NAME_OR_FILE ...] [--timeout SECONDS]
NAME_OR_FILE selects the related test files (as in related_tests.py); usually the function you changed and its file.
The original code is checked by temporarily stashing your edit with git; the edit is always restored.
"""

import argparse
import re
import sys
from collections import Counter
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from _common import emit, is_test_path, run, workspace  # noqa: E402

MAX_FILES = 3
RESULT = re.compile(r"^(PASSED|FAILED|ERROR)\s+(\S+)", re.MULTILINE)


def test_files(root, names):
    terms = [Path(n).stem if n.endswith(".py") else n.rpartition(".")[2] for n in names]
    counts = Counter()
    for term in terms:
        _, out, _ = run(["git", "grep", "-c", "-w", "-E", re.escape(term), "--", "*.py"], cwd=root)
        for line in out.splitlines():
            path, n = line.rsplit(":", 1)
            if is_test_path(path):
                counts[path] += int(n)
    return [p for p, _ in counts.most_common(MAX_FILES)], terms


def run_tests(root, files, terms, timeout):
    cmd = [sys.executable, "-m", "pytest", "-q", "-rA", "--no-header", "-p", "no:cacheprovider", *files, "-k", " or ".join(terms)]
    code, out, err = run(cmd, cwd=root, timeout=timeout)
    if code == 5:  # -k で 1 件も選ばれなかった
        code, out, err = run(cmd[:-2], cwd=root, timeout=timeout)
    results = dict((name, status) for status, name in RESULT.findall(out))
    summary = (out.strip().splitlines() or [err.strip()[-200:]])[-1]
    return code, results, summary


def run_repro(root, code_text, timeout):
    code, out, err = run([sys.executable, "-c", code_text], cwd=root, timeout=timeout)
    tail = [line for line in (out + "\n" + err).strip().splitlines() if line.strip()][-4:]
    return code, tail


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("names", nargs="*")
    parser.add_argument("--repro")
    parser.add_argument("--timeout", type=int, default=40)
    args = parser.parse_args()
    root = workspace()
    _, diff, _ = run(["git", "diff"], cwd=root)
    if not diff.strip():
        emit(["no edit found (git diff is empty); edit the code first, then call check_fix"])
        return
    files, terms = test_files(root, args.names) if args.names else ([], [])
    Path("/tmp/check_fix_edit.patch").write_text(diff)

    after = {}
    if args.repro:
        after["repro"] = run_repro(root, args.repro, args.timeout)
    if files:
        after["tests"] = run_tests(root, files, terms, args.timeout * 2)

    before = {}
    code, _, err = run(["git", "stash", "push", "--quiet"], cwd=root)
    if code != 0:
        emit([f"could not stash the edit to check the original code: {err.strip()[-200:]}"])
        return
    try:
        if args.repro:
            before["repro"] = run_repro(root, args.repro, args.timeout)
        if files:
            before["tests"] = run_tests(root, files, terms, args.timeout * 2)
    finally:
        code, _, err = run(["git", "stash", "pop", "--quiet"], cwd=root)
        if code != 0:
            # pop に失敗しても編集を失わないよう、先に保存した差分を当て直す
            run(["git", "checkout", "--", "."], cwd=root)
            run(["git", "apply", "/tmp/check_fix_edit.patch"], cwd=root)

    out = []
    if args.repro:
        (bc, bt), (ac, at) = before["repro"], after["repro"]
        out.append(f"=== reproduction: exit code {bc} before -> {ac} after")
        out.append("before: " + " | ".join(bt)[:400])
        out.append("after:  " + " | ".join(at)[:400])
    if files:
        (bcode, bres, bsum), (acode, ares, asum) = before["tests"], after["tests"]
        out.append(f"=== related tests ({', '.join(files)})")
        out.append(f"before: {bsum}")
        out.append(f"after:  {asum}")
        fixed = sorted(n for n, s in ares.items() if s == "PASSED" and bres.get(n) in ("FAILED", "ERROR"))
        broken = sorted(n for n, s in ares.items() if s in ("FAILED", "ERROR") and bres.get(n) == "PASSED")
        still = sorted(n for n, s in ares.items() if s in ("FAILED", "ERROR") and bres.get(n) in ("FAILED", "ERROR"))
        if fixed:
            out.append("now passing: " + ", ".join(fixed[:8]))
        if broken:
            out.append("NEWLY FAILING (your edit broke these): " + ", ".join(broken[:8]))
        if still:
            out.append("still failing: " + ", ".join(still[:8]))
        if not (fixed or broken or still):
            out.append("no change in test results")
    if not out:
        out.append("nothing to check: pass --repro and/or the changed function or file")
    emit(out)


if __name__ == "__main__":
    main()
