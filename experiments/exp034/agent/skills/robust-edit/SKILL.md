---
name: robust-edit
description: A forgiving file editor used through run_command. Run its setup once at the start; then edit files with SEARCH/REPLACE blocks in a heredoc. Repairs escapes copied from tool output, never breaks Python syntax, and shows the closest lines when the old text does not match.
---

# robust-edit

Setup (once, first): `run_skill_script` with skill_name `robust-edit` and file_path `scripts/setup_protect_tests.py`, with no other arguments.

Edit a file with one `run_command` (a quoted heredoc; `EOF` only on the last line):

    python3 .git/agent/edit.py path/to/file.py <<'EOF'
    <<<<<<< SEARCH
    lines currently in the file
    =======
    new lines
    >>>>>>> REPLACE
    EOF

- SEARCH must match one place in the file. A few distinctive lines are enough. Several blocks may follow each other.
- Write plain source code. Escapes copied from tool output (`\n`, `\"`, a backslash at line ends) are undone automatically.
- `--show 120-160` prints numbered lines. `--lines 120-135` replaces those lines with the heredoc. `--create` makes a new file from the heredoc.
- Results start with `APPLIED` (with a diff) or `NOT APPLIED` (with the reason and, if the old text was not found, the closest lines with line numbers). Do not repeat a failed edit unchanged.
- A Python file is never left with a syntax error: such an edit is refused and the error is shown.
