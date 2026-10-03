"""swegemma の trace（runs/<run_id>/traces/trace_<id>.json）から、ツール呼び出しの繰り返しを数える。"""

import json
import re
from collections import Counter
from itertools import pairwise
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


# 失敗の原因の判定。名前と、ダッシュボードに出す説明
CAUSES = {
    "large_fix": ("大きい修正", "正解のパッチが 30 行以上"),
    "wrong_file": ("ファイル外し", "正解のパッチが触るソースファイルを 1 つも直していない"),
    "lost_after_compaction": ("要約後に迷走", "文脈が 4 割以上縮んだ（要約が起きた）うえで、同じ検索を繰り返した"),
    "repeated_search": ("検索の繰り返し", "同じ引数の検索を 2 回以上やり直した"),
    "fragmented_reads": ("細切れ読み", "同じファイルを read_file で 4 回以上読んだ"),
    "long_stall": ("長い停止", "1 回の応答に 120 秒以上かかった"),
    "scratch_in_patch": ("スクリプト混入", "ルート直下の .py（再現スクリプトなど）がパッチに入った"),
    "edited_tests": ("テスト編集", "テストファイルを編集した"),
}
LARGE_FIX_LINES = 30
SEARCH_TOOLS = {"run_command", "search_similar_code"}
_DIFF_FILE = re.compile(r"^\+\+\+ b/(\S+)", re.MULTILINE)
_TEST_PATH = re.compile(r"(^|/)tests?/|(^|/)test_[^/]*\.py$")


def changed_lines(patch):
    return sum(1 for line in (patch or "").splitlines() if line[:1] in "+-" and line[:3] not in ("+++", "---"))


def failure_causes(trace_path, record, task):
    """1 タスクの trace・記録・正解パッチから、CAUSES の各原因に当たるかを判定する。正解パッチは比較にだけ使う。"""
    steps = [s for s in json.loads(Path(trace_path).read_text())["steps"] if s.get("source") == "agent"]
    calls = [tc for s in steps for tc in s.get("tool_calls") or []]
    prompts = [(s.get("metrics") or {}).get("prompt_tokens") or 0 for s in steps]
    times = [(s.get("extra") or {}).get("elapsed_s") or 0 for s in steps]
    searches = [json.dumps(tc["arguments"], sort_keys=True) for tc in calls if tc["function_name"] in SEARCH_TOOLS]
    repeats = len(searches) - len(set(searches))
    reads = Counter(tc["arguments"].get("filepath") for tc in calls if tc["function_name"] == "read_file")
    files = _DIFF_FILE.findall(record["patch"] or "")
    scratch = [f for f in files if "/" not in f and f.endswith(".py")]
    gold = set(_DIFF_FILE.findall(task.patch))
    sources = {f for f in files if not _TEST_PATH.search(f) and f not in scratch}
    compacted = any(b and a and b < a * 0.6 for a, b in pairwise(prompts))
    return {
        "large_fix": changed_lines(task.patch) >= LARGE_FIX_LINES,
        "wrong_file": not (gold & sources),
        "lost_after_compaction": compacted and repeats > 0,
        "repeated_search": repeats >= 2,
        "fragmented_reads": max(reads.values(), default=0) >= 4,
        "long_stall": max((b - a for a, b in pairwise([0, *times])), default=0) >= 120,
        "scratch_in_patch": bool(scratch),
        "edited_tests": any(_TEST_PATH.search(f) and f not in scratch for f in files),
    }


def end_reason(record):
    error = record["error"] or ""
    if "ContextWindow" in error:
        return "文脈長超過"
    if "timeout" in error:
        return "時間切れ"
    if (record["tool_calls"] or 0) >= 40:
        return "ツール上限"
    return "パッチ提出" if record["patch"] else "空パッチ"
