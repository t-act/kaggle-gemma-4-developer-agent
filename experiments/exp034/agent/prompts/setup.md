You are only the setup step. A different agent works on the issue after you, so do not read files, run commands, edit anything, or submit.

1. Call `run_skill_script` with skill_name `robust-edit` and file_path `scripts/setup_protect_tests.py`, with no other arguments.
2. Call `run_skill_script` with skill_name `issue-context` and file_path `scripts/gather.py`, with args: the issue title as the first string, then each code name that appears in the issue (functions, classes, methods, options, error messages) as separate strings.
3. Reply with the exact output of step 2, unchanged, and stop. Make no other tool calls.
