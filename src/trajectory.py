"""swegemma の trace（runs/<run_id>/traces/trace_<id>.json）から、ツール呼び出しの繰り返しを数える。"""

import json
from pathlib import Path

from src.paths import RUNS_DIR

TRACES_DIR = "traces"


def tool_calls(trace_path):
    """trace のツール呼び出しを (agent, ツール名, 引数) の列で返す。"""
    from adk_eval_core.tracing.trace import SessionTrace

    trace = SessionTrace.from_dict(json.loads(Path(trace_path).read_text()))
    return [
        (e.author, e.tool_name, json.dumps(e.tool_args or {}, ensure_ascii=False, sort_keys=True))
        for e in trace.entries
        if e.event_type == "tool_call"
    ]


def repeat_stats(calls):
    """同じ agent・ツール・引数の呼び出しの重複を数える。

    duplicates は 2 回目以降の同一呼び出しの数、max_streak は同一呼び出しが連続した最長の回数、
    top は最も多く繰り返された呼び出しとその回数。
    """
    seen, counts = set(), {}
    duplicates, streak, max_streak, prev = 0, 0, 0, None
    for call in calls:
        duplicates += call in seen
        seen.add(call)
        counts[call] = counts.get(call, 0) + 1
        streak = streak + 1 if call == prev else 1
        max_streak = max(max_streak, streak)
        prev = call
    top = max(counts.items(), key=lambda kv: kv[1], default=(None, 0))
    return {
        "calls": len(calls),
        "duplicates": duplicates,
        "max_streak": max_streak,
        "top": {"agent": top[0][0], "tool": top[0][1], "args": top[0][2], "count": top[1]} if top[0] else None,
    }


def run_traces(exp_dir, run_id):
    """{instance_id: trace のパス}。trace は Colab の VM から持ち帰ったときだけ手元にある。"""
    d = Path(exp_dir) / RUNS_DIR / run_id / TRACES_DIR
    return {p.stem.removeprefix("trace_"): p for p in sorted(d.glob("trace_*.json"))}
