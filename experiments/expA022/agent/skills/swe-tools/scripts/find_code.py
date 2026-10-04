"""Find where Python symbols are defined and used, with code excerpts, in one call.

Usage: find_code.py NAME [NAME ...] [--context N] [--include-tests]
NAME may be a function, class, method (`Class.method` or `method`), or attribute/constant.
"""

import argparse
import re
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from _common import emit, excerpt, is_test_path, read_lines, run, workspace  # noqa: E402

MAX_DEFS = 4
MAX_USES = 8


def body_end(lines, start, limit):
    """Last line of the block that starts at `start` (stops at the next line indented at or above the def)."""
    indent = len(lines[start - 1]) - len(lines[start - 1].lstrip())
    end = start
    for i in range(start + 1, min(len(lines), start + limit) + 1):
        text = lines[i - 1]
        if text.strip() and len(text) - len(text.lstrip()) <= indent and not text.lstrip().startswith((")", "]", "}")):
            break
        end = i
    return end


def git_grep(root, pattern, include_tests, word=False):
    # POSIX の拡張正規表現で書く。git grep -E は \s や \b を解釈せず、-P は環境によって使えないため
    flags = ["-w"] if word else []
    _, out, _ = run(["git", "grep", "-n", "-E", *flags, pattern, "--", "*.py"], cwd=root)
    hits = []
    for line in out.splitlines():
        path, lineno, text = line.split(":", 2)
        if include_tests or not is_test_path(path):
            hits.append((path, int(lineno), text))
    return hits


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("names", nargs="+")
    parser.add_argument("--context", type=int, default=40, help="max lines of each definition to show")
    parser.add_argument("--include-tests", action="store_true")
    args = parser.parse_args()
    root = workspace()
    out = [f"workspace: {root}"]
    for raw in args.names:
        owner, _, name = raw.rpartition(".")
        name = re.escape(name)
        defs = git_grep(root, rf"^[[:space:]]*(async[[:space:]]+def|def|class)[[:space:]]+{name}([^A-Za-z0-9_]|$)", args.include_tests)
        if owner:
            # 同名の定義が複数あるとき、クラス名も定義しているファイルを先に出す
            owners = {p for p, _, _ in git_grep(root, rf"^[[:space:]]*class[[:space:]]+{re.escape(owner)}([^A-Za-z0-9_]|$)", args.include_tests)}
            defs = sorted(defs, key=lambda h: h[0] not in owners)
        if not defs:
            defs = git_grep(root, rf"^[[:space:]]*{name}[[:space:]]*(:[^=]*)?=", args.include_tests)
        out.append(f"\n=== {raw}: {len(defs)} definition(s)")
        for path, lineno, _ in defs[:MAX_DEFS]:
            lines = read_lines(root, path)
            end = body_end(lines, lineno, args.context)
            out.append(f"--- {path}:{lineno}-{end}")
            out.append(excerpt(lines, lineno, end, mark=lineno))
        if len(defs) > MAX_DEFS:
            out.append("more definitions: " + ", ".join(f"{p}:{n}" for p, n, _ in defs[MAX_DEFS:MAX_DEFS + 6]))
        uses = [h for h in git_grep(root, name, args.include_tests, word=True) if (h[0], h[1]) not in {(p, n) for p, n, _ in defs}]
        if uses:
            out.append(f"--- uses ({len(uses)} total, showing {min(len(uses), MAX_USES)}):")
            out.extend(f"{p}:{n}: {t.strip()[:120]}" for p, n, t in uses[:MAX_USES])
        if not defs and not uses:
            out.append("not found (try a shorter name, another spelling, or a word from the error message)")
    emit(out)


if __name__ == "__main__":
    main()
