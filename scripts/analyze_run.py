"""run の trace と records から、タスクごとのエージェントの振る舞いを要約する。プロンプトや予算の改善点を探すため。

正解パッチは比較のためだけに読み、エージェントに渡すものには使わない（合わせ込みを避ける。CLAUDE.md のルール 6）。
"""

import argparse
import json
import re
from collections import Counter
from pathlib import Path

from src.paths import EXPERIMENTS_DIR, RUNS_DIR
from src.results import load_records
from src.tasks import tasks_by_id

EDIT_TOOLS = {"edit_file", "write_file"}
_DIFF_FILE = re.compile(r"^\+\+\+ b/(\S+)", re.MULTILINE)


def patch_files(patch):
    return sorted(set(_DIFF_FILE.findall(patch or "")))


def end_reason(record):
    error = record["error"] or ""
    if "ContextWindow" in error:
        return "ctx"
    if "timeout" in error:
        return "timeout"
    if (record["tool_calls"] or 0) >= 40:
        return "tools"
    if not record["patch"]:
        return "no_patch"
    return "patch"


def summarize(trace, record, task):
    steps = trace["steps"]
    agent_steps = [s for s in steps if s.get("source") == "agent"]
    calls = [(s, tc) for s in agent_steps for tc in s.get("tool_calls") or []]
    tool_counts = Counter(tc["function_name"] for _, tc in calls)
    # elapsed_s はセッション開始からの経過秒。差分を 1 回の生成とツールにかかった時間とみなす
    times = [(s.get("extra") or {}).get("elapsed_s") or 0 for s in agent_steps]
    gaps = [b - a for a, b in zip([0, *times], times, strict=False)]
    completions = [(s.get("metrics") or {}).get("completion_tokens") or 0 for s in agent_steps]
    prompts = [(s.get("metrics") or {}).get("prompt_tokens") or 0 for s in agent_steps]
    first_edit = next(
        ((s.get("extra") or {}).get("elapsed_s") for s, tc in calls if tc["function_name"] in EDIT_TOOLS), None
    )
    commands = [tc["arguments"].get("command", "") for _, tc in calls if tc["function_name"] == "run_command"]
    gold = set(patch_files(task.patch))
    edited = set(patch_files(record["patch"]))
    src_edited = {f for f in edited if not re.search(r"(^|/)tests?/|test_[^/]*\.py$", f)}
    return {
        "id": record["instance_id"],
        "resolved": bool(record["regrade_resolved"]),
        "end": end_reason(record),
        "secs": round(record["duration_seconds"] or 0),
        "llm_calls": len(agent_steps),
        "tools": sum(tool_counts.values()),
        "tool_mix": dict(tool_counts.most_common()),
        "out_tokens": sum(completions),
        "max_out": max(completions, default=0),
        "max_gap": round(max(gaps, default=0)),
        "ctx_tokens": max(prompts, default=0),
        "first_edit": round(first_edit) if first_edit is not None else None,
        "pytest_runs": sum("pytest" in c for c in commands),
        "grep_find": sum(bool(re.match(r"\s*(grep|find|ls|cat|sed)\b", c)) for c in commands),
        "graph_tools": sum(tool_counts[t] for t in ("search_similar_code", "get_code_neighbors", "get_code_subgraph")),
        "gold_files": sorted(gold),
        "hit_gold": bool(gold & src_edited),
        "extra_files": sorted(edited - gold),
        "submitted": tool_counts["submit_patch"] > 0,
        "problem_chars": len(task.problem_statement),
        "gold_lines": sum(1 for line in task.patch.splitlines() if line[:1] in "+-" and line[:3] not in ("+++", "---")),
    }


def mean(rows, key):
    values = [r[key] for r in rows if r[key] is not None]
    return round(sum(values) / len(values), 1) if values else None


def main():
    parser = argparse.ArgumentParser(description="run の trace から、タスクごとの振る舞いを要約する")
    parser.add_argument("--exp", required=True)
    parser.add_argument("--run-id", required=True)
    parser.add_argument("--json", type=Path, help="タスクごとの要約を書き出す先")
    args = parser.parse_args()

    exp_dir = EXPERIMENTS_DIR / args.exp
    traces_dir = exp_dir / RUNS_DIR / args.run_id / "traces"
    tasks = tasks_by_id()
    rows = []
    for record in load_records(exp_dir, args.run_id):
        path = traces_dir / f"trace_{record['instance_id']}.json"
        if path.exists():
            rows.append(summarize(json.loads(path.read_text()), record, tasks[record["instance_id"]]))

    keys = ["secs", "llm_calls", "tools", "out_tokens", "max_out", "max_gap", "ctx_tokens", "first_edit", "pytest_runs",
            "grep_find", "graph_tools", "problem_chars", "gold_lines"]
    groups = {"解決": [r for r in rows if r["resolved"]], "未解決": [r for r in rows if not r["resolved"]]}
    print(f"{args.exp} {args.run_id}: trace {len(rows)} 件")
    print("指標".ljust(14) + "".join(g.rjust(10) for g in groups))
    for k in keys:
        print(k.ljust(14) + "".join(str(mean(rs, k)).rjust(10) for rs in groups.values()))
    for g, rs in groups.items():
        print(f"{g}: 正解のファイルを直した {sum(r['hit_gold'] for r in rs)}/{len(rs)}、submit_patch {sum(r['submitted'] for r in rs)}/{len(rs)}、"
              f"終わり方 {dict(Counter(r['end'] for r in rs))}")
    print()
    for r in sorted(rows, key=lambda r: (not r["resolved"], r["id"])):
        print(f"{'○' if r['resolved'] else '×'} {r['id']:15} {r['end']:8} {r['secs']:4}s 初編集 {str(r['first_edit']):>4}s "
              f"tools {r['tools']:2} pytest {r['pytest_runs']} 最長生成 {r['max_gap']:3}s 正解ファイル {'○' if r['hit_gold'] else '×'} "
              f"gold行 {r['gold_lines']:3} 余計 {r['extra_files'][:2]}")
    if args.json:
        args.json.write_text(json.dumps(rows, ensure_ascii=False, indent=1))


if __name__ == "__main__":
    main()
