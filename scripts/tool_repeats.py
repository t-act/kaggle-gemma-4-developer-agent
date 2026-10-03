import argparse
import json
import sys

from src.paths import EXPERIMENTS_DIR, RECORDS_DIR
from src.trajectory import repeat_stats, run_traces, tool_calls

# 同一の呼び出しがこの回数以上続いたら「繰り返し」とみなす。2 回は確認のための読み直しでも起こるため 3 回にする
STREAK_THRESHOLD = 3


def main():
    parser = argparse.ArgumentParser(description="run の trace から、同じツール呼び出しの繰り返しをタスクごとに数える")
    parser.add_argument("--exp", required=True)
    parser.add_argument("--run-id", required=True)
    args = parser.parse_args()

    exp_dir = EXPERIMENTS_DIR / args.exp
    traces = run_traces(exp_dir, args.run_id)
    if not traces:
        sys.exit(f"{exp_dir}/runs/{args.run_id}/traces に trace がない。make colab-run で持ち帰った run だけが対象")
    records_path = exp_dir / RECORDS_DIR / f"{args.run_id}.jsonl"
    records = {}
    if records_path.exists():
        records = {r["instance_id"]: r for r in map(json.loads, records_path.read_text().splitlines())}

    rows = []
    for iid, path in traces.items():
        stats = repeat_stats(tool_calls(path))
        rec = records.get(iid, {})
        # regrade の前は regrade_resolved が None なので、Colab の採点に戻る
        resolved = rec.get("regrade_resolved")
        if resolved is None:
            resolved = rec.get("resolved")
        rows.append((iid, stats, resolved, (rec.get("error") or "")[:40]))

    print(f"{'タスク':<16} {'解決':<4} {'呼出':>4} {'重複':>4} {'連続':>4}  最多の呼び出し")
    for iid, s, resolved, error in rows:
        top = s["top"]
        top_s = f"{top['count']}回 {top['agent']}:{top['tool']} {top['args'][:60]}" if top else "-"
        mark = "○" if resolved else "×" if resolved is not None else "?"
        print(f"{iid:<16} {mark:<4} {s['calls']:>4} {s['duplicates']:>4} {s['max_streak']:>4}  {top_s}  {error}")

    looping = [r for r in rows if r[1]["max_streak"] >= STREAK_THRESHOLD]
    total = sum(r[1]["calls"] for r in rows)
    dup = sum(r[1]["duplicates"] for r in rows)
    print(
        f"\n{len(rows)} タスク、呼び出し {total} 回のうち重複 {dup} 回（{dup / total:.0%}）。"
        if total
        else f"\n{len(rows)} タスク、呼び出しなし。"
    )
    print(
        f"同じ呼び出しが {STREAK_THRESHOLD} 回以上続いたタスク: {len(looping)} 件"
        f"（うち解決 {sum(1 for r in looping if r[2])} 件）"
    )


if __name__ == "__main__":
    main()
