"""Show how the surrounding code already handles the kind of change you are about to make, so the fix follows local conventions.

Usage: show_patterns.py FILE [NAME ...]
FILE is the source file you will edit. NAME is a parameter, attribute, or function involved in the fix (optional).
Prints: how FILE reports errors (raise/assert/warnings), which exception types it imports, and how NAME is
handled elsewhere in the package (other functions taking the same parameter, other places setting the attribute).
"""

import argparse
import re
import sys
from collections import Counter
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from _common import emit, is_test_path, read_lines, run, workspace  # noqa: E402

ERROR_LINE = re.compile(r"^\s*(raise\s+\w|assert\s|warnings\.warn\(|log(ger)?\.(warning|error)\()")
MAX_ERRORS = 12
MAX_USES = 10


def error_handling(lines):
    hits = [(i, text.strip()) for i, text in enumerate(lines, 1) if ERROR_LINE.match(text)]
    kinds = Counter(
        "assert" if t.startswith("assert") else re.sub(r"^raise\s+([\w\.]+).*", r"raise \1", t).split("(")[0]
        for _, t in hits
    )
    return hits, kinds


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("file")
    parser.add_argument("names", nargs="*")
    args = parser.parse_args()
    root = workspace()
    rel = args.file.removeprefix(str(root)).lstrip("/")
    lines = read_lines(root, rel)
    if not lines:
        emit([f"cannot read {rel}; pass a path relative to the repository root"])
        return
    out = [f"=== conventions in {rel}"]
    hits, kinds = error_handling(lines)
    if hits:
        out.append("error handling used here (most common first): " + ", ".join(f"{k} x{n}" for k, n in kinds.most_common(6)))
        out.extend(f"  {i:5d}| {t[:110]}" for i, t in hits[:MAX_ERRORS])
        if len(hits) > MAX_ERRORS:
            out.append(f"  ... {len(hits) - MAX_ERRORS} more")
    else:
        out.append("no raise/assert/warning in this file")
    imports = [t.strip() for t in lines if re.match(r"^\s*(from|import)\s.*(Error|Exception|Warning)", t)]
    if imports:
        out.append("exception imports: " + " | ".join(i[:100] for i in imports[:6]))
    package = rel.split("/")[0] if "/" in rel else "."
    for name in args.names:
        word = re.escape(name.rpartition(".")[2])
        _, found, _ = run(["git", "grep", "-n", "-E", "-w", word, "--", f"{package}/*.py" if package != "." else "*.py"], cwd=root)
        uses = []
        for line in found.splitlines():
            path, lineno, text = line.split(":", 2)
            if is_test_path(path) or (path == rel):
                continue
            uses.append((path, int(lineno), text.strip()))
        params = [u for u in uses if re.search(rf"def \w+\(.*\b{word}\b", u[2])]
        sets = [u for u in uses if re.search(rf"\.{word}\s*=|\b{word}\s*=", u[2]) and u not in params]
        out.append(f"\n=== how `{name}` is handled elsewhere in {package}/ ({len(uses)} uses outside this file)")
        for title, group in (("functions taking it as a parameter", params), ("assignments / defaults", sets)):
            if group:
                out.append(f"{title}:")
                out.extend(f"  {p}:{n}: {t[:110]}" for p, n, t in group[:MAX_USES])
        rest = [u for u in uses if u not in params and u not in sets]
        if rest and not (params or sets):
            out.extend(f"  {p}:{n}: {t[:110]}" for p, n, t in rest[:MAX_USES])
    out.append("\nMatch these conventions: reuse the same exception type or assert style, helper functions, and naming.")
    emit(out)


if __name__ == "__main__":
    main()
