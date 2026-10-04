---
name: swe-tools
description: Fast repository navigation for fixing an issue. One script call replaces many grep/read_file calls - find definitions with code and callers, reproduce an error and see the failing lines, run only the related tests.
---

# swe-tools

Each script runs inside the repository and prints a compact result (at most ~4500 characters). Call the tool `run_skill_script` with three arguments: skill_name: swe-tools, file_path: scripts/<name>.py, args: a list of strings.

## scripts/find_code.py — where is it defined, and who uses it?
args: ["NAME", ...] with one or more function, class, method (`Class.method`), or constant names from the issue.
Prints each definition with its file, line numbers and body (up to 40 lines), then up to 8 places that use it. Tests are excluded unless you add `"--include-tests"`. Use `"--context", "80"` to see a longer body.

## scripts/run_repro.py — where does it fail?
args: ["PYTHON CODE"]: a short snippet that triggers the issue, e.g. `"from pkg.mod import f; print(f(1))"`.
Runs it from the repository root and prints the exit code, stdout, and each traceback frame inside the repository with the surrounding code (innermost last). The innermost repository frame is usually where to fix. If nothing is raised, compare the printed output with what the issue expects.

## scripts/related_tests.py — run only the relevant tests
args: ["NAME_OR_FILE", ...]: the function you changed or its source file.
Finds the test files that mention it and runs only those (filtered with `-k` when possible), printing the pytest summary. Add `"--no-run"` to just list the files.

## scripts/check_fix.py — did my edit fix it without breaking anything?
args: ["--repro", "PYTHON CODE", "CHANGED_FUNCTION", "CHANGED_FILE"] (either part may be omitted).
Runs the reproduction and the related tests on the original code and on your edited code (the edit is stashed with git and always restored) and prints the difference: exit codes and output before/after, tests now passing, tests newly failing, tests still failing.
