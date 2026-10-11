"""robust-edit setup + test protection. Run once at the start instead of setup.py, with no arguments.

Installs the editor (see setup.py) and keeps test/configuration changes out of the submitted patch:
  1. every tracked test/config file gets `git update-index --skip-worktree`, so edits to it do not appear
     in the harness's `git diff`;
  2. .git/info/exclude gets patterns for new test files and scratch files in the repository root, so
     `git add -N .` does not pick them up.
The agent can still edit and run tests locally; those edits just never reach the patch.

Why: the harness should reset agent-modified test files before applying the hidden test_patch, but in
swegemma 0.2.7 the reset is a no-op (one `git checkout` that includes paths missing from the repository
aborts, and the error is hidden). An edited existing test file then makes test_patch fail to apply, and the
task is scored unresolved even when the source fix is right. Discussion 744825.
Safe to run more than once.
"""
from __future__ import annotations

import runpy
import subprocess
from pathlib import Path

setup = runpy.run_path("scripts/setup.py")  # defines find_workspace / install without running main()

TEST_DIRS = {"tests", "test", "testing"}
CONFIG_FILES = {"conftest.py", "pytest.ini", "tox.ini", "setup.cfg", "pyproject.toml", "noxfile.py"}
EXCLUDE_MARKER = "# robust-edit: protect tests"
EXCLUDE_PATTERNS = [
    "**/tests/**", "**/test/**", "**/testing/**", "test_*.py", "*_test.py", "conftest.py",
    "/*.py", "/*.txt", "/*.log", "/*.json", "/*.sh", "/*.md", "/*.out", "/*.patch", "/*.diff", "/*.orig", "/*.rej",
]


def is_protected(path: str) -> bool:
    parts = Path(path).parts
    name = parts[-1]
    return (any(p in TEST_DIRS for p in parts[:-1]) or name in CONFIG_FILES
            or (name.startswith("test_") and name.endswith(".py")) or name.endswith("_test.py"))


def protect(repo: Path) -> int:
    def git(*args: str, stdin: str | None = None) -> subprocess.CompletedProcess:
        return subprocess.run(["git", "-c", "safe.directory=*", *args], cwd=repo, input=stdin,
                              capture_output=True, text=True)

    protected = [p for p in git("ls-files", "-z").stdout.split("\0") if p and is_protected(p)]
    if protected:
        res = git("update-index", "--skip-worktree", "-z", "--stdin", stdin="\0".join(protected) + "\0")
        if res.returncode != 0:
            print(f"Warning: git update-index failed: {res.stderr.strip()[-300:]}")
    exclude = repo / ".git" / "info" / "exclude"
    exclude.parent.mkdir(parents=True, exist_ok=True)
    current = exclude.read_text() if exclude.exists() else ""
    if EXCLUDE_MARKER not in current:
        exclude.write_text(current.rstrip("\n") + f"\n{EXCLUDE_MARKER}\n" + "\n".join(EXCLUDE_PATTERNS) + "\n")
    return len(protected)


def main() -> None:
    repo = setup["find_workspace"]()
    if repo is None:
        print("robust-edit: could not find the repository; nothing was installed or protected. "
              "Use edit_file instead.")
        return
    setup["install"](repo)
    n = protect(repo)
    print(f"Tests protected: {n} test/config files and any new test or scratch files stay out of the patch "
          "(you can still edit and run them).")
    setup["main"]()


if __name__ == "__main__":
    main()
