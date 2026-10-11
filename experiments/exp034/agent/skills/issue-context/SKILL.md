---
name: issue-context
description: Searches the repository for the words of an issue and prints candidate files, the definitions of the named functions or classes, their neighbors, and existing tests that use them.
---

# issue-context

Run `scripts/gather.py` with the issue title as the first argument, then each code name from the issue as a separate argument.
The output is short (at most 2500 characters): candidate files ranked by how many issue words they contain, existing tests that use the names, and the body of the first matching definitions with their neighboring functions.
