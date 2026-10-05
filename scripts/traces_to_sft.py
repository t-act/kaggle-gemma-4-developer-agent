"""自分のエージェントの成功記録（Docker で採点し直して解けたもの）を、LoRA の学習データ（JSONL）にする。

入力: experiments/<exp>/runs/<run_id>/traces/trace_<task>.json と records/<run_id>.jsonl の regrade_resolved
出力: 1 行 1 記録の {"instance_id", "repo", "source": "self", "messages": [...], "tools": [...]}（convert_trajectories.py と同じ形）

trace は採点時と同じプロンプト（system と依頼文）とツールの結果をそのまま持つので、形を直すだけで手を加えない。
応答の本文は採点時の思考の欄として reasoning_content に入れる（B' と同じ扱い）。1 タスクあたり --max-per-task 件までに絞る。
"""

import argparse
import json
import random
import re
from collections import defaultdict

from src.paths import EXPERIMENTS_DIR, PROJECT_ROOT, RUNS_DIR
from src.results import load_records, load_results

SKILL_TOOL = {
    "type": "function",
    "function": {
        "name": "run_skill_script",
        "description": "Executes a script from a skill's scripts/ directory.",
        "parameters": {
            "type": "object",
            "properties": {
                "skill_name": {"type": "string"},
                "file_path": {"type": "string"},
                "args": {"type": "array", "items": {"type": "string"}},
            },
            "required": ["skill_name", "file_path"],
        },
    },
}


def tool_declarations():
    """採点側の 9 ツールと skill のツールの宣言。ctx は採点側が差し込むので除く（convert_trajectories.py と同じ作り）。"""
    import re

    from google.adk.tools import FunctionTool
    from swegemma.tools import execution, graph, workspace

    out = []
    for f in (
        execution.run_command,
        workspace.read_file,
        workspace.edit_file,
        workspace.write_file,
        execution.get_status,
        execution.submit_patch,
        graph.get_code_neighbors,
        graph.search_similar_code,
        graph.get_code_subgraph,
    ):
        d = FunctionTool(f)._get_declaration().model_dump(exclude_none=True)
        params = d["parameters"]
        params["properties"].pop("ctx", None)
        params["required"] = [r for r in params.get("required", []) if r != "ctx"]

        def lower(schema):
            if isinstance(schema, dict):
                return {k: (v.lower() if k == "type" else lower(v)) for k, v in schema.items()}
            return schema

        desc = re.sub(r"\n\s*ctx: Context instance\.", "", d["description"])
        out.append(
            {"type": "function", "function": {"name": d["name"], "description": desc, "parameters": lower(params)}}
        )
    return [*out, SKILL_TOOL]


# trace は採点時の要約の前のやり取りをすべて持ち、そのままだと 1 万〜2.6 万 tokens になって bf16 の学習の上限（1.6 万）を超える。
# B' と同じく、ツールの結果だけを切り詰めて長さを抑える
TOOL_CHARS = 800


def clip(text, limit):
    if len(text) <= limit:
        return text
    head = int(limit * 0.7)
    return text[:head] + f"\n... [{len(text) - limit} characters truncated] ...\n" + text[-(limit - head) :]


def convert(trace):
    steps = trace["steps"]
    system = next((s["message"] for s in steps if s.get("source") == "system"), None)
    user = next((s["message"] for s in steps if s.get("source") == "user"), None)
    if not (system and user):
        return None
    # 依頼文の Workspace Layout（約 2,500 tokens）は落とす。150 行で切れてソースのディレクトリが載らない（フォーラム 745220）うえ、
    # 学習の長さの上限（1.6 万 tokens）を圧迫する。B' の依頼文にもない
    user = re.sub(r"\n## Workspace Layout\n.*?(?=\n## |\Z)", "", user, flags=re.DOTALL)
    messages = [{"role": "system", "content": system}, {"role": "user", "content": user}]
    for s in steps:
        if s.get("source") != "agent":
            continue
        calls = s.get("tool_calls") or []
        text = (s.get("message") or "").strip()
        if not calls:
            messages.append({"role": "assistant", "content": text})
            continue
        messages.append(
            {
                "role": "assistant",
                "content": "",
                "reasoning_content": text,
                "tool_calls": [
                    {
                        "id": tc["tool_call_id"],
                        "type": "function",
                        "function": {"name": tc["function_name"], "arguments": tc.get("arguments") or {}},
                    }
                    for tc in calls
                ],
            }
        )
        obs = s.get("observation") or {}
        content = clip(obs.get("content", "") if isinstance(obs, dict) else "", TOOL_CHARS)
        tc = calls[0]
        messages.append(
            {"role": "tool", "tool_call_id": tc["tool_call_id"], "name": tc["function_name"], "content": content}
        )
    # 最後が assistant の文章で終わっていない記録（時間切れで止まったもの）は、提出の締めがないので使わない
    if messages[-1]["role"] != "assistant" or messages[-1].get("tool_calls"):
        return None
    return messages


def main():
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--exps", nargs="+", required=True)
    parser.add_argument("--evalset-prefixes", nargs="+", default=["train51_v1", "train33_v1"])
    parser.add_argument("--max-per-task", type=int, default=5)
    parser.add_argument("--output", default="data/self/sft_self_v1.jsonl")
    parser.add_argument("--seed", type=int, default=0)
    args = parser.parse_args()

    tools = tool_declarations()
    by_task = defaultdict(list)
    skipped = defaultdict(int)
    for exp in args.exps:
        exp_dir = EXPERIMENTS_DIR / exp
        for run in load_results(exp_dir)["runs"]:
            if not run["run_id"].startswith(tuple(args.evalset_prefixes)) or not run.get("regrade"):
                continue
            for r in load_records(exp_dir, run["run_id"]):
                if not r.get("regrade_resolved"):
                    continue
                path = exp_dir / RUNS_DIR / run["run_id"] / "traces" / f"trace_{r['instance_id']}.json"
                if not path.exists():
                    skipped["no_trace"] += 1
                    continue
                messages = convert(json.loads(path.read_text()))
                if messages is None:
                    skipped["unfinished"] += 1
                    continue
                by_task[r["instance_id"]].append(
                    {"instance_id": r["instance_id"], "repo": r["repo"], "messages": messages}
                )

    random.seed(args.seed)
    out = PROJECT_ROOT / args.output
    out.parent.mkdir(parents=True, exist_ok=True)
    kept = 0
    with out.open("w") as f:
        for _, items in sorted(by_task.items()):
            random.shuffle(items)
            for item in items[: args.max_per_task]:
                f.write(json.dumps({**item, "source": "self", "tools": tools}, ensure_ascii=False) + "\n")
                kept += 1
    print(f"成功記録 {sum(len(v) for v in by_task.values())} 件（{len(by_task)} タスク）、書き出し {kept} 件 → {out}")
    print("使わなかった記録:", dict(skipped))


if __name__ == "__main__":
    main()
