"""Run a reproduction snippet and show where it fails inside the repository, with code around each frame.

Usage: run_repro.py "PYTHON CODE" [--timeout SECONDS]
The code runs with the repository root as the working directory and on sys.path.
"""

import argparse
import re
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from _common import emit, excerpt, read_lines, run, workspace  # noqa: E402

FRAME = re.compile(r'^\s*File "([^"]+)", line (\d+), in (\S+)', re.MULTILINE)
CONTEXT = 4
MAX_FRAMES = 4


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("code")
    parser.add_argument("--timeout", type=int, default=60)
    args = parser.parse_args()
    root = workspace()
    code, stdout, stderr = run([sys.executable, "-c", args.code], cwd=root, timeout=args.timeout)
    out = [f"exit code: {code}"]
    if stdout.strip():
        out.append("--- stdout (last 25 lines):")
        out.extend(stdout.strip().splitlines()[-25:])
    frames = []
    for path, lineno, func in FRAME.findall(stderr):
        p = Path(path)
        try:
            rel = p.resolve().relative_to(root.resolve()).as_posix() if p.is_absolute() else path
        except ValueError:
            continue
        if (root / rel).exists():
            frames.append((rel, int(lineno), func))
    if frames:
        out.append(f"--- traceback frames inside the repository (innermost last, showing {min(len(frames), MAX_FRAMES)}):")
        for rel, lineno, func in frames[-MAX_FRAMES:]:
            out.append(f"{rel}:{lineno} in {func}")
            out.append(excerpt(read_lines(root, rel), lineno - CONTEXT, lineno + CONTEXT, mark=lineno))
    if stderr.strip():
        tail = [line for line in stderr.strip().splitlines() if line.strip()][-6:]
        out.append("--- stderr (last lines):")
        out.extend(tail)
    if code == 0 and not stderr.strip():
        out.append("no error raised; compare the stdout above with the behavior the issue expects")
    emit(out)


if __name__ == "__main__":
    main()
