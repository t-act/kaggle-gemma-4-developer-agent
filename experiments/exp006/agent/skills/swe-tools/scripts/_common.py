"""Shared helpers for the swe-tools scripts. Standard library only (the sandbox has no extra packages)."""

import os
import re
import subprocess
from pathlib import Path

MAX_OUTPUT_CHARS = 4500
TEST_PATH_HINTS = ("tests/", "test/", "testing/")


def workspace():
    """The repository root. Skill scripts run from a temporary directory, so find the workspace explicitly."""
    for candidate in (os.environ.get("SWE_WORKSPACE"), "/workspace", os.environ.get("PWD"), os.getcwd()):
        if candidate and (Path(candidate) / ".git").exists():
            return Path(candidate)
    if Path("/workspace").is_dir():
        return Path("/workspace")
    return Path(os.environ.get("PWD") or os.getcwd())


_ANSI = re.compile(r"\x1b\[[0-9;]*m")
# Python 3.13 以降はトレースバックに色を付け、行の位置を読み取れなくなるため切る
_ENV = {**os.environ, "PYTHON_COLORS": "0", "NO_COLOR": "1", "TERM": "dumb"}


def run(cmd, cwd, timeout=60):
    try:
        res = subprocess.run(cmd, cwd=cwd, capture_output=True, text=True, timeout=timeout, env=_ENV)
    except subprocess.TimeoutExpired:
        return 124, "", f"timed out after {timeout}s"
    return res.returncode, _ANSI.sub("", res.stdout), _ANSI.sub("", res.stderr)


def is_test_path(path):
    name = path.rsplit("/", 1)[-1]
    return path.startswith(TEST_PATH_HINTS) or "/tests/" in path or name.startswith("test_") or name.endswith("_test.py")


def read_lines(root, rel):
    try:
        return (root / rel).read_text(errors="replace").splitlines()
    except OSError:
        return []


def excerpt(lines, start, end, mark=None):
    """1-indexed inclusive excerpt with line numbers; `mark` is highlighted with '>'."""
    start, end = max(1, start), min(len(lines), end)
    return "\n".join(f"{'>' if i == mark else ' '}{i:5d}| {lines[i - 1]}" for i in range(start, end + 1))


def emit(parts):
    text = "\n".join(parts).rstrip()
    if len(text) > MAX_OUTPUT_CHARS:
        text = text[:MAX_OUTPUT_CHARS] + "\n... (output truncated; narrow the query)"
    print(text)
