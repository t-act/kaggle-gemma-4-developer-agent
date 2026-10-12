---
name: agent-setup
description: One-call setup before solving an issue. Installs the robust-edit editor (.git/agent/edit.py), keeps test and config edits out of the patch, and prints candidate files, existing tests, and definitions for the issue's words.
---

# agent-setup

Run `scripts/run_all.py` once, with the issue title as the first argument and then each code name from the issue as a separate argument.
It installs the editor used as `python3 .git/agent/edit.py <file> <<'EOF' ... EOF` (from robust-edit, Apache 2.0), protects test and config files, and prints at most 3200 characters of context: candidate files ranked by how many issue words they contain, existing tests that use the names, past commits that changed the names or match the title, and the first matching definitions with their neighbors.
